"""Private SQLite credentials, callback state, audit events and worker locks."""
import asyncio
import contextlib
import json
import logging
import os
from pathlib import Path
import re
import sqlite3
import time
from uuid import uuid4


class OAuthStorage:
    """Private SQLite storage; callbacks may be served by a different worker."""

    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            # Serialize schema migration across workers sharing this OAuth file.
            db.execute('BEGIN IMMEDIATE')
            db.execute(
                "CREATE TABLE IF NOT EXISTS credentials (name TEXT PRIMARY KEY, value TEXT NOT NULL)"
            )
            db.execute(
                "CREATE TABLE IF NOT EXISTS pending (state TEXT PRIMARY KEY, expires REAL, code TEXT, answered INTEGER DEFAULT 0)"
            )
            db.execute('CREATE TABLE IF NOT EXISTS auth_events (id TEXT PRIMARY KEY, completed REAL, value TEXT)')
            columns={row[1] for row in db.execute('PRAGMA table_info(auth_events)')}
            legacy={'id','event','started','completed','duration','success','reason'}
            if 'value' not in columns and legacy <= columns:
                backup='auth_events_legacy_'+uuid4().hex
                db.execute('ALTER TABLE auth_events RENAME TO '+backup)
                db.execute('CREATE TABLE auth_events (id TEXT PRIMARY KEY, completed REAL, value TEXT)')
                rows=db.execute('SELECT id,event,started,completed,duration,success,reason FROM '+backup).fetchall()
                for ident,event,started,completed,duration,success,reason in rows:
                    value={'event':event,'startedAt':started,'completedAt':completed,
                           'durationMs':round((completed-started)*1000),'success':bool(success),'reason':reason}
                    db.execute('INSERT INTO auth_events(id,completed,value) VALUES (?,?,?)',
                               (ident,completed,json.dumps(value)))
                logging.getLogger('uvicorn.error').info('[previs-auth] 인증 이벤트 저장 형식 이관 완료 · %s건 · 토큰 유지',len(rows))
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
        expiry = time.time() + tokens.expires_in if tokens.expires_in is not None else None
        with self.connect() as db:
            db.executemany('INSERT OR REPLACE INTO credentials VALUES (?,?)', [
                ('tokens', json.dumps(tokens.model_dump(mode='json'))),
                ('token_expiry', json.dumps(expiry))])
        self.record_event('token_saved', success=True)

    def token_expiry(self):
        return self.load('token_expiry')

    def record_event(self, event, *, success, reason=None, started=None):
        completed = time.time()
        started = completed if started is None else started
        value = {'event':event, 'success':success, 'reason':reason,
                 'startedAt':started, 'completedAt':completed, 'durationMs':round((completed-started)*1000)}
        with self.connect() as db:
            db.execute('INSERT INTO auth_events VALUES (?,?,?)', (uuid4().hex, completed, json.dumps(value)))
            db.execute('DELETE FROM auth_events WHERE id NOT IN (SELECT id FROM auth_events ORDER BY completed DESC LIMIT 1000)')
        # Keep every audit event in SQLite; routine bookkeeping is debug-only.
        level = logging.WARNING if not success else (
            logging.DEBUG if event in {'token_reused', 'token_saved', 'tools_verified', 'callback'}
            else logging.INFO)
        logging.getLogger('uvicorn.error').log(level, '[previs-auth] event=%s success=%s reason=%s durationMs=%s',
            event, success, reason, value['durationMs'])

    def events(self, limit=100):
        with self.connect() as db:
            return [json.loads(row[0]) for row in db.execute('SELECT value FROM auth_events ORDER BY completed DESC LIMIT ?', (limit,))]

    @contextlib.asynccontextmanager
    async def exclusive(self, name, *, timeout=600):
        # OS lock is shared by workers on this host and released after a crash.
        if not re.fullmatch(r'[a-z_]+', name):
            raise ValueError('Invalid lock name')
        path = self.path.with_name(self.path.name + '.' + name + '.lock')
        with path.open('a+b') as handle:
            if path.stat().st_size == 0:
                handle.write(b'0'); handle.flush()
            if os.name != 'nt':
                path.chmod(0o600)
            deadline = time.monotonic() + timeout
            while True:
                try:
                    handle.seek(0)
                    if os.name == 'nt':
                        import msvcrt
                        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                    else:
                        import fcntl
                        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except (BlockingIOError, PermissionError, OSError):
                    if time.monotonic() >= deadline:
                        raise TimeoutError('OAuth recovery lock timeout') from None
                    await asyncio.sleep(.05)
            try:
                yield
            finally:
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
        if not code or not state:
            self.record_event('callback', success=False, reason='rejected')
            raise ValueError("인증 code와 state가 필요합니다. 다시 연결하세요.")
        with self.connect() as db:
            changed = db.execute(
                "UPDATE pending SET code=?, answered=1 WHERE state=? AND expires>? AND answered=0",
                (code, state, time.time()),
            ).rowcount
            if changed != 1:
                # Record outside this write transaction below.
                rejected = True
            else:
                rejected = False
        self.record_event('callback', success=not rejected, reason='rejected' if rejected else None)
        if rejected:
            raise ValueError(
                "인증 state가 일치하지 않거나 만료·사용되었습니다. 다시 연결하세요."
            )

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
