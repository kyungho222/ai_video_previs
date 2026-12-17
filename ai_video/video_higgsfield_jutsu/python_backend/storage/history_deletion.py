"""Persist usage-history deletion requests and process them off the HTTP path."""

import asyncio
from contextlib import contextmanager
import json
import sqlite3
from uuid import uuid4

from ..service.pipeline_log import logger
from .runtime_cleanup import CleanupBusy, CleanupChanged, CleanupFailed, LIFECYCLE_LOCK


class HistoryDeletionQueue:
    def __init__(self, path, cleanup):
        self.path = path
        self.cleanup = cleanup
        self.wake = asyncio.Event()
        self.stopping = False
        path.parent.mkdir(parents=True, exist_ok=True)
        with self.db() as db:
            db.execute('''CREATE TABLE IF NOT EXISTS history_delete_batches (
                id TEXT PRIMARY KEY, job_ids TEXT NOT NULL, state TEXT NOT NULL, result TEXT
            )''')
            db.execute('CREATE INDEX IF NOT EXISTS history_delete_state ON history_delete_batches(state)')

    @contextmanager
    def db(self):
        db = sqlite3.connect(self.path, timeout=10)
        try:
            with db:
                yield db
        finally:
            db.close()

    def enqueue(self, job_ids):
        job_ids = sorted(set(job_ids))
        encoded = json.dumps(job_ids)
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            existing = db.execute("SELECT id FROM history_delete_batches WHERE job_ids=? AND state='queued'",
                                  (encoded,)).fetchone()
            batch_id = existing[0] if existing else str(uuid4())
            if not existing:
                db.execute("INSERT INTO history_delete_batches VALUES (?, ?, 'queued', NULL)", (batch_id, encoded))
        return {'batchId': batch_id, 'jobIds': job_ids, 'state': 'queued'}

    def status(self, batch_id):
        with self.db() as db:
            row = db.execute('SELECT job_ids, state, result FROM history_delete_batches WHERE id=?',
                             (batch_id,)).fetchone()
        if row is None:
            return None
        job_ids, state, result = row
        return {'batchId': batch_id, 'jobIds': json.loads(job_ids), 'state': state,
                **(json.loads(result) if result else {})}

    def process_next(self):
        # Keep selection and cleanup under the same lock as manual file cleanup.
        with LIFECYCLE_LOCK:
            with self.db() as db:
                row = db.execute("SELECT id, job_ids FROM history_delete_batches WHERE state='queued' "
                                 'ORDER BY rowid LIMIT 1').fetchone()
            if row is None:
                return False
            batch_id, encoded = row
            job_ids = json.loads(encoded)
            try:
                result = self.cleanup.delete_history_batch(job_ids)
            except CleanupBusy:
                return False  # Leave the batch pending for the next pass.
            except (CleanupChanged, CleanupFailed, OSError, ValueError, TypeError, KeyError) as error:
                logger.warning('사용기록 배치 삭제 중단 · batch=%s · %s', batch_id, type(error).__name__)
                state = 'failed'
                result = {'detail': '파일 정리를 완료하지 못했습니다. 기록을 확인한 뒤 다시 시도하세요.'}
            else:
                state = 'completed'
                logger.info('사용기록 배치 삭제 완료 · batch=%s · 기록 %d개 · 파일 %d개',
                            batch_id, len(job_ids), result['filesDeleted'])
            with self.db() as db:
                db.execute('UPDATE history_delete_batches SET state=?, result=? WHERE id=?',
                           (state, json.dumps(result, ensure_ascii=False), batch_id))
            return True

    async def run(self):
        while not self.stopping:
            self.wake.clear()
            try:
                if await asyncio.to_thread(self.process_next):
                    continue
            except sqlite3.Error:
                logger.exception('사용기록 배치 삭제 대기열 처리 실패')
            try:
                await asyncio.wait_for(self.wake.wait(), timeout=5)
            except TimeoutError:
                continue

    def stop(self):
        self.stopping = True
        self.wake.set()
