"""Track film production operations without replacing provider or shortform job IDs."""

import logging
import sqlite3
from contextlib import closing, contextmanager
from functools import wraps
from pathlib import Path
from uuid import UUID, uuid4

from fastapi import HTTPException, Request
from starlette.concurrency import run_in_threadpool

from ai_video.korean_time import now_kst
from .storage.repositories import runtime_base


log = logging.getLogger(__name__)
PROJECT_JOB_HEADER = "X-Movie-Job-Id"
CLIP_HEADER = "X-Movie-Clip-Id"
CHILD_KEYS = {"scenario": "job_id", "previs": "jobId", "video": "id", "storyboard": "id"}
ASYNC_STAGES = {"previs", "video"}


def is_uuid(value):
    try:
        return isinstance(value, str) and str(UUID(value)) == value
    except ValueError:
        return False


class MovieJobs:
    def __init__(self, root):
        self.path = Path(root) / "projects.sqlite3"

    @contextmanager
    def connect(self):
        if not self.path.is_file():
            raise HTTPException(404, "영화 프로젝트가 없습니다.")
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS movie_operations (
                sequence INTEGER PRIMARY KEY, operation_id TEXT NOT NULL UNIQUE, project_id TEXT NOT NULL,
                stage TEXT NOT NULL, clip_id TEXT, state TEXT NOT NULL, child_id TEXT,
                http_status INTEGER, started_at TEXT NOT NULL, updated_at TEXT NOT NULL)""")
            db.execute("CREATE INDEX IF NOT EXISTS movie_operations_project ON movie_operations (project_id, sequence)")
            yield db

    def start(self, project_id, stage, clip_id):
        operation_id = str(uuid4())
        with self.connect() as db:
            started = now_kst().isoformat()
            db.execute("""INSERT INTO movie_operations
                (operation_id, project_id, stage, clip_id, state, started_at, updated_at)
                SELECT ?, id, ?, ?, 'running', ?, ? FROM projects WHERE id=?""",
                (operation_id, stage, clip_id, started, started, project_id))
            if not db.execute("SELECT changes()").fetchone()[0]:
                raise HTTPException(404, "영화 프로젝트가 없습니다.")
        return operation_id

    def finish(self, operation_id, state, child_id=None, http_status=None):
        with self.connect() as db:
            db.execute("""UPDATE movie_operations SET state=?, child_id=?, http_status=?, updated_at=?
                WHERE operation_id=?""", (state, child_id, http_status, now_kst().isoformat(), operation_id))

    def sync(self, updates):
        if updates:
            with self.connect() as db:
                db.executemany("""UPDATE movie_operations SET state=?, updated_at=?
                    WHERE operation_id=? AND state IN ('submitted', 'queued', 'preparing', 'running') AND child_id IS NOT NULL""", updates)

    def page(self, project_id, before=None):
        with self.connect() as db:
            rows = db.execute("""SELECT sequence, operation_id, stage, clip_id, state, child_id, http_status, started_at, updated_at
                FROM movie_operations WHERE project_id=? AND (? IS NULL OR sequence<?)
                ORDER BY sequence DESC LIMIT 41""", (project_id, before, before)).fetchall()
            children = set(db.execute("SELECT stage, child_id FROM movie_operations WHERE project_id=? AND child_id IS NOT NULL",
                                      (project_id,)))
        return rows[:40], rows[39][0] if len(rows) > 40 else None, children


def track_movie_job(stage, *, service=None, root=None):
    def decorate(handler):
        @wraps(handler)
        async def tracked(*args, **kwargs):
            request = kwargs.get("request") or next(value for value in args if isinstance(value, Request))
            project_id = request.path_params.get("project_id") if root is not None else request.headers.get(PROJECT_JOB_HEADER)
            if project_id is None:
                return await handler(*args, **kwargs)
            clip_id = request.headers.get(CLIP_HEADER)
            if not is_uuid(project_id) or (clip_id is not None and not is_uuid(clip_id)):
                raise HTTPException(422, "영화 작업 ID 또는 클립 ID 형식을 확인하세요.")
            ledger = MovieJobs(root if root is not None else runtime_base(service.root) / "runtime" / "movie")
            operation_id = await run_in_threadpool(ledger.start, project_id, stage, clip_id)
            request.state.movie_operation_id = operation_id
            log.info("[movie-job] project=%s operation=%s stage=%s", project_id, operation_id, stage)

            async def record(state, child_id=None, http_status=None):
                try:
                    await run_in_threadpool(ledger.finish, operation_id, state, child_id, http_status)
                except (OSError, sqlite3.Error, HTTPException):
                    log.exception("[movie-job] 결과 기록 실패 · project=%s operation=%s", project_id, operation_id)

            try:
                result = await handler(*args, **kwargs)
            except HTTPException as error:
                await record("failed", http_status=error.status_code)
                raise
            except Exception:
                await record("failed", http_status=500)
                raise
            child_id = result.get(CHILD_KEYS.get(stage)) if isinstance(result, dict) else None
            if stage == "export":
                child_id = result["url"].rsplit("/", 1)[-1]
            state = "completed"
            if stage in ASYNC_STAGES:
                state = result.get("state", "completed" if result.get("media") else "submitted")
            await record(state, child_id)
            log.info("[movie-job] project=%s operation=%s stage=%s child=%s state=%s",
                     project_id, operation_id, stage, child_id, state)
            return result
        return tracked
    return decorate
