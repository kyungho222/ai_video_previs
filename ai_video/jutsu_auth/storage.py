"""Persistent OAuth credentials and one-time callback exchange, shared by workers."""
import contextlib
import asyncio
import errno
import hashlib
import json
import logging
import os
from pathlib import Path
import sqlite3
import time

logger = logging.getLogger('uvicorn.error')


class OAuthStorage:
    """Private SQLite storage; callbacks may be served by a different worker."""

    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS credentials (name TEXT PRIMARY KEY, value TEXT NOT NULL)"
            )
            db.execute(
                "CREATE TABLE IF NOT EXISTS pending (state TEXT PRIMARY KEY, expires REAL, code TEXT, answered INTEGER DEFAULT 0)"
            )
            db.execute('CREATE TABLE IF NOT EXISTS auth_events (id INTEGER PRIMARY KEY, event TEXT, started REAL, completed REAL, duration REAL, success INTEGER, reason TEXT)')
            db.execute('CREATE TABLE IF NOT EXISTS browser_attempts (fingerprint TEXT PRIMARY KEY, created REAL)')
        if os.name != "nt":
            self.path.chmod(0o600)

    @contextlib.contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=10)
        try:
            with db:
                yield db
        finally:
            db.close()

    def load(self, name):
        with self.connect() as db:
            row = db.execute("SELECT value FROM credentials WHERE name=?", (name,)).fetchone()
        return json.loads(row[0]) if row else None

    def save(self, name, value):
        with self.connect() as db:
            db.execute(
                "INSERT OR REPLACE INTO credentials VALUES (?, ?)", (name, json.dumps(value))
            )

    async def get_tokens(self):
        from mcp.shared.auth import OAuthToken

        data = self.load("tokens")
        return OAuthToken.model_validate(data) if data else None

    async def set_tokens(self, tokens):
        started = time.time()
        with self.connect() as db:
            for name, value in (
                ('tokens', tokens.model_dump(mode='json')),
                ('token_timing', {'expiresAt': started + tokens.expires_in if tokens.expires_in is not None else None}),
            ):
                db.execute('INSERT OR REPLACE INTO credentials VALUES (?, ?)', (name, json.dumps(value)))
        self.record_event('token_saved', started=started, success=True)
        logger.info('[previs-auth] 인증 토큰 교환·저장 완료')

    def token_expiry(self):
        return (self.load('token_timing') or {}).get('expiresAt')

    def record_event(self, event, *, started=None, success, reason=None):
        # All fields are controlled identifiers, never exception text or OAuth data.
        allowed = {'token_saved', 'token_reuse', 'token_refresh', 'browser_authorization',
                   'browser_approval', 'callback', 'connection', 'connection_check', 'tool_failure'}
        reasons = {'authentication_required', 'permission_denied', 'session_lost', 'network_error',
                   'service_unavailable', 'authentication_failed', 'timeout', 'unknown',
                   'cancelled', 'rejected', 'busy', 'not_ready'}
        if event not in allowed or (reason is not None and reason not in reasons):
            raise ValueError('Unsupported authentication event identifier')
        completed = time.time()
        started = completed if started is None else started
        duration = max(0., (completed - started) * 1000)
        with self.connect() as db:
            db.execute('INSERT INTO auth_events(event,started,completed,duration,success,reason) VALUES (?,?,?,?,?,?)',
                       (event, started, completed, duration, int(success), reason))
            db.execute('DELETE FROM auth_events WHERE id <= (SELECT COALESCE(MAX(id),0)-1000 FROM auth_events)')
        logger.info('[previs-auth-event] event=%s startedAt=%.3f completedAt=%.3f durationMs=%.1f success=%s reason=%s',
                    event, started, completed, duration, success, reason or 'none')

    def events(self, limit=50):
        with self.connect() as db:
            rows = db.execute('SELECT id,event,started,completed,duration,success,reason FROM auth_events ORDER BY id DESC LIMIT ?',
                              (max(1, min(int(limit), 200)),)).fetchall()
        return [dict(zip(('id','event','startedAt','completedAt','durationMs','success','reason'),
                         (*row[:5], bool(row[5]), row[6]))) for row in rows]

    def claim_browser(self, url):
        fingerprint = hashlib.sha256(url.encode()).hexdigest()
        with self.connect() as db:
            db.execute('DELETE FROM browser_attempts WHERE created < ?', (time.time() - 86400,))
            return db.execute('INSERT OR IGNORE INTO browser_attempts VALUES (?,?)',
                              (fingerprint, time.time())).rowcount == 1

    @contextlib.asynccontextmanager
    async def exclusive(self, purpose, timeout=360):
        """OS lock shared by processes using this store; a crash releases it."""
        if purpose not in ('oauth', 'browser'):
            raise ValueError('Unsupported authentication lock')
        path = self.path.with_name(self.path.name + '.' + purpose + '.lock')
        with path.open('a+b') as handle:
            if path.stat().st_size == 0:
                handle.write(b'0')
                handle.flush()
            acquired = False
            try:
                async with asyncio.timeout(timeout):
                    while not acquired:
                        handle.seek(0)
                        try:
                            if os.name == 'nt':
                                import msvcrt
                                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                            else:
                                import fcntl
                                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                            acquired = True
                        except OSError as error:
                            if error.errno not in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
                                raise
                            await asyncio.sleep(.05)
                yield
            finally:
                if acquired:
                    handle.seek(0)
                    if os.name == 'nt':
                        msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                    else:
                        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)

    async def get_client_info(self):
        from mcp.shared.auth import OAuthClientInformationFull

        data = self.load("client")
        return OAuthClientInformationFull.model_validate(data) if data else None

    async def set_client_info(self, client_info):
        self.save("client", client_info.model_dump(mode="json"))

    def begin(self, state, lifetime=300):
        if not state:
            raise ValueError("OAuth state가 없습니다.")
        with self.connect() as db:
            db.execute("DELETE FROM pending WHERE expires < ?", (time.time(),))
            db.execute(
                "INSERT INTO pending(state,expires) VALUES (?,?)", (state, time.time() + lifetime)
            )

    def answer(self, code, state):
        started = time.time()
        if not code or not state:
            self.record_event('callback', started=started, success=False, reason='rejected')
            raise ValueError("인증 code와 state가 필요합니다. 다시 연결하세요.")
        with self.connect() as db:
            changed = db.execute(
                "UPDATE pending SET code=?, answered=1 WHERE state=? AND expires>? AND answered=0",
                (code, state, time.time()),
            ).rowcount
        if changed != 1:
            self.record_event('callback', started=started, success=False, reason='rejected')
            raise ValueError(
                "인증 state가 일치하지 않거나 만료·사용되었습니다. 다시 연결하세요."
            )
        logger.info('[previs-auth] 인증 콜백 접수 완료')
        self.record_event('callback', started=started, success=True)

    def take(self, state):
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT code FROM pending WHERE state=? AND expires>? AND answered=1",
                (state, time.time()),
            ).fetchone()
            if row:
                db.execute("DELETE FROM pending WHERE state=?", (state,))
                return row[0], state
        return None
