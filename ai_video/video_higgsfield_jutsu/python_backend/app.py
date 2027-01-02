"""Application composition, shared usage history and static console serving."""
import asyncio
from contextlib import asynccontextmanager
import logging
import os
from pathlib import Path
import re
import sqlite3
import time
from urllib.parse import urlparse

from dotenv import dotenv_values
from ai_video.jutsu_auth import AuthenticationManager, create_auth_router
from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request, Query
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel

from .previs.routes import create_previs_router
from .previs.workflow import execute_job
from .previs.agent import JutsuAgent
from .policy.work_settings import shortform_text_model
from .storage.job_repository import VIDEO_QUEUE_LIMIT
from .storage.history_deletion import HistoryDeletionQueue
from .storage.runtime_cleanup import IDENTIFIER, RuntimeCleanup
from .usage.usage_database import UsageDatabase
from .usage.video_create_log_images import save_guide_image_sample
from .storage.repositories import FEATURE_ROOT, local_repositories, runtime_base
from .service.pipeline_log import logger as pipeline_logger
from .service.console_job_logs import ConsoleJobLogs, JOB_ID, console_job_logs_enabled, local_log_request
from .scenario.routes import create_shortform_router
from .scenario.sessions import ScenarioSessions
from .storage.media_archive import ArchiveError, CLEANUP_INTERVAL

DEFAULT_ROOT = FEATURE_ROOT
UUID = r"[a-f0-9-]{36}"
MOVIE_ASSETS = ("movie-creator.html", "movie-creator.css", "movie-creator.js")
VOICE_ASSETS = ("voice-creator.html", "voice-creator.css", "voice-creator.js")

CONSOLE_ASSETS = (
    "workspace-shortcuts.css",
    "workspace-shortcuts.js",
    "previs-design-inspector.html",
    "previs-design-inspector.css",
    "previs-design-inspector.js",
    "api-client.js",
    "video-validation.js",
    "usage-history.js",
    "previs-console.js",
    "stylesheet-picker.js",
    "shortform.js",
)

DEFAULT_CORS_ORIGINS = (
    "http://127.0.0.1:9000",
    "http://localhost:9000",
    "http://[::1]:9000",
    "http://127.0.0.1:4180",
    "http://localhost:4180",
)
DEFAULT_CORS_ORIGIN_REGEX = r"https://(?:[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.)*han\.kr"


class JobSlots(asyncio.Semaphore):
    """Count jobs holding a shared execution slot, excluding waiters."""

    def __init__(self, capacity):
        super().__init__(capacity)
        self.running = 0

    async def acquire(self):
        acquired = await super().acquire()
        self.running += 1
        return acquired

    def release(self):
        super().release()
        self.running -= 1


class HistoryDeleteRequest(BaseModel):
    jobIds: list[str]


class SpatialGuideDirectoryRequest(BaseModel):
    db_name: str
    chatbotid: str


class Service:
    def __init__(self, root, python_client=None, agent=None, transport=None, repositories=None):
        self.started_at = time.time()
        self.root = Path(root)
        config = {
            **dotenv_values(self.root.parent.parent / ".env"),
            **dotenv_values(self.root / ".env"),
            **os.environ,
        }
        self.config = config
        self.console_job_logs = ConsoleJobLogs() if console_job_logs_enabled(config) else None
        try:
            self.max_concurrent_jobs = int(config.get("CONSOLE_MAX_CONCURRENT_JOBS", "10"))
        except (TypeError, ValueError):
            raise ValueError(
                "CONSOLE_MAX_CONCURRENT_JOBS must be an integer from 1 to 64."
            ) from None
        if not 1 <= self.max_concurrent_jobs <= 64:
            raise ValueError("CONSOLE_MAX_CONCURRENT_JOBS must be an integer from 1 to 64.")
        self.auth = AuthenticationManager.from_config(config, client=python_client)
        self.frontend = self.auth.frontend
        redirect = self.auth.redirect_url
        self.origins = {
            urlparse(url).scheme + "://" + urlparse(url).netloc
            for url in (self.frontend, redirect, config.get("PUBLIC_ORIGIN") or self.frontend)
        }
        self.origins.update(DEFAULT_CORS_ORIGINS)
        self.origins.update(
            origin.strip()
            for origin in config.get("CORS_ORIGINS", "").split(",")
            if origin.strip() and origin.strip() != "*"
        )
        self.origin_pattern = re.compile(
            "(?:"
            + DEFAULT_CORS_ORIGIN_REGEX
            + ")|(?:"
            + config.get("CORS_ORIGIN_REGEX", DEFAULT_CORS_ORIGIN_REGEX)
            + ")"
        )
        self.hosts = {urlparse(url).hostname for url in self.origins}
        self.client = python_client = self.auth.client
        self.default_model = shortform_text_model()
        self.agent = agent or JutsuAgent(
            python_client, config.get("OPENAI_API_KEY"), self.default_model, transport, authentication=self.auth,
        )
        self.repositories = repositories if repositories is not None else local_repositories(self.root, transport=transport)
        self.store = self.repositories.previs_jobs
        self.tasks = set()
        self.slots = JobSlots(self.max_concurrent_jobs)
        self.transport = transport
        self.archive = self.repositories.archive
        if isinstance(self.agent, JutsuAgent):
            self.agent.archive = self.archive
        self.usage_history = self.repositories.history
        outbox_root = config.get("PREVIS_HANDOFF_OUTBOX_DIR") if config.get("PREVIS_HANDOFF_EXPORT") == "1" else None
        self.outbox_root = Path(outbox_root) if outbox_root else runtime_base(self.root) / "runtime/data"
        self.usage_database = UsageDatabase(config, self.outbox_root / 'usage-db-outbox.sqlite3')
        self.scenarios = ScenarioSessions(runtime_base(self.root) / "runtime/data/scenario-sessions")

    async def maintain_media(self):
        while True:
            try:
                await asyncio.to_thread(self.archive.cleanup)
                if (handoff := getattr(self, 'history_handoff', None)) is not None and handoff.enabled:
                    await asyncio.to_thread(handoff.cleanup_acknowledged)
                manager = getattr(self, 'video_manager', None)
                if manager is not None and hasattr(manager.assets, 'cleanup_shared'):
                    from .storage.runtime_cleanup import RuntimeCleanup
                    result = await asyncio.to_thread(RuntimeCleanup(self, manager).cleanup_shared_assets)
                    if result['filesDeleted']:
                        logging.getLogger(__name__).info('[shared-assets] expired files=%s bytes=%s',
                            result['filesDeleted'], result['bytesDeleted'])
            except (OSError, sqlite3.Error, ArchiveError, ValueError, RuntimeError):
                logging.getLogger(__name__).exception("Console result retention cleanup failed")
            await asyncio.sleep(CLEANUP_INTERVAL)

    async def execute(self, job, history):
        if self.console_job_logs is not None:
            return await self.console_job_logs.run(job['id'], execute_job, self, job, history)
        return await execute_job(self, job, history)

    async def close(self):
        for task in list(self.tasks):
            task.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)
        await self.auth.close()


def create_api_router(*, root=DEFAULT_ROOT, python_client=None, agent=None, transport=None, repositories=None):
    service = Service(root, python_client, agent, transport, repositories)

    @asynccontextmanager
    async def lifespan(app):
        if service.console_job_logs is not None:
            pipeline_logger.addHandler(service.console_job_logs)
        maintenance = asyncio.create_task(service.maintain_media())
        service.tasks.add(maintenance)
        deletion_worker = asyncio.create_task(history_deletion.run())
        service.auth.start()
        usage_delivery = asyncio.create_task(service.usage_database.run())
        service.tasks.add(usage_delivery)
        voice_usage_delivery = asyncio.create_task(voice_usage_outbox.run())
        service.tasks.add(voice_usage_delivery)
        if handoff.source:
            service.tasks.add(asyncio.create_task(handoff.run()))
        for job in video_router.manager.store.unfinished():
            video_router.manager.ensure(job)
        try:
            yield
        finally:
            if service.console_job_logs is not None:
                pipeline_logger.removeHandler(service.console_job_logs)
            history_deletion.stop()
            try:
                await deletion_worker
            finally:
                await service.close()

    async def validate_origin(request: Request):
        if getattr(request.state, 'production_console_authenticated', False):
            return
        origin = request.headers.get("origin")
        request_origin = f"{request.url.scheme}://{request.url.netloc}"
        if (
            origin
            and origin != request_origin
            and origin not in service.origins
            and not service.origin_pattern.fullmatch(origin)
        ):
            raise HTTPException(403, detail="허용되지 않은 요청 출처입니다.")

    router = APIRouter(lifespan=lifespan, dependencies=[Depends(validate_origin)])
    router.service = service
    from ai_video.asset_creator.app import create_asset_router

    router.include_router(create_asset_router(
        output_root=runtime_base(service.root) / "runtime/data/design-assets",
        config=service.config, transport=service.transport, integrated=True,
    ))
    router.include_router(create_shortform_router(service))
    router.include_router(create_previs_router(service))
    from .video.manager import create_video_router

    video_router = create_video_router(service)
    router.include_router(video_router)
    router.video = video_router.manager
    router.wan = router.video
    from .storage.history_handoff import HistoryHandoff, handoff_router

    handoff = service.history_handoff = HistoryHandoff(service, router.video)
    if handoff.enabled:
        router.include_router(handoff_router(handoff))
    from ai_video.voice_creator.app import create_voice_router
    from .assets.character_profiles import load_character_profiles

    voice_usage_outbox = UsageDatabase(service.config, service.outbox_root / "voice-usage-outbox.sqlite3")
    voice_router = create_voice_router(
        runtime_base(service.root) / "runtime/data/voice-assets", video_assets=router.video.assets,
        character_profiles=load_character_profiles, server_mode=service.config.get("PREVIS_STORAGE_MODE") == "server",
        usage_outbox=voice_usage_outbox,
    )
    router.voice_authorize = voice_router.authorize
    router.include_router(voice_router)
    from .movie import create_movie_router

    router.include_router(create_movie_router(service, router.video))
    history_deletion = HistoryDeletionQueue(runtime_base(service.root) / 'runtime/data/history-deletion.sqlite3',
                                           RuntimeCleanup(service, router.video))

    router.include_router(create_auth_router(service.auth))

    @router.get('/api/console/workload')
    async def console_workload(request: Request, logJobId: str | None = Query(None, pattern=rf'^{JOB_ID}$')):
        data = {
            'runningJobs': service.slots.running,
            'maxConcurrentJobs': service.max_concurrent_jobs,
            'maxQueuedVideoJobs': VIDEO_QUEUE_LIMIT,
        }
        if service.console_job_logs is not None and local_log_request(request):
            data['jobLogsEnabled'] = True
            if logJobId:
                data['jobLogEvents'] = service.console_job_logs.recent(logJobId)
        return JSONResponse(data, headers={'Cache-Control': 'no-store'})

    @router.post('/api/console/spatial-guide-directory')
    async def provision_spatial_guide_directory(body: SpatialGuideDirectoryRequest):
        if service.config.get('PREVIS_STORAGE_MODE') != 'server':
            raise HTTPException(409, detail='운영 서버에서 공간 가이드 폴더를 생성할 수 있습니다.')
        try:
            return await asyncio.to_thread(save_guide_image_sample, service.config, body.db_name, body.chatbotid)
        except FileNotFoundError:
            raise HTTPException(409, detail='chatbotid의 업로드 상위 폴더 또는 컨테이너 마운트를 확인하세요.') from None
        except PermissionError:
            raise HTTPException(403, detail='영상 서비스의 업로드 폴더 쓰기 권한을 확인하세요.') from None
        except ValueError as error:
            raise HTTPException(409, detail=str(error)) from None
        except OSError:
            pipeline_logger.exception('공간 가이드 샘플 저장 실패')
            raise HTTPException(500, detail='공간 가이드 샘플을 저장하지 못했습니다.') from None

    @router.get("/api/usage-history")
    async def usage_history(offset: int = Query(0, ge=0), limit: int = Query(20, ge=1, le=100),
                            hidden: bool = False, without_completed_video: bool = False):
        return await asyncio.to_thread(service.usage_history.list_records, service, video_router.manager,
                                       offset=offset, limit=limit, hidden=hidden,
                                       without_completed_video=without_completed_video)

    @router.post('/api/usage-history/videos/delete')
    async def delete_generated_videos(body: HistoryDeleteRequest):
        if not body.jobIds or any(not IDENTIFIER.fullmatch(video_id) for video_id in body.jobIds):
            raise HTTPException(400, detail='삭제할 영상 작업 ID를 올바르게 입력하세요.')
        worker = RuntimeCleanup(service, video_router.manager)
        return await asyncio.to_thread(worker.delete_generated_videos, body.jobIds)

    @router.post('/api/usage-history/deletion-batches', status_code=202)
    async def enqueue_history_deletion(body: HistoryDeleteRequest):
        if not body.jobIds or any(not IDENTIFIER.fullmatch(job_id) for job_id in body.jobIds):
            raise HTTPException(400, detail='삭제할 작업 ID를 올바르게 입력하세요.')
        batch = await asyncio.to_thread(history_deletion.enqueue, body.jobIds)
        history_deletion.wake.set()
        return batch

    @router.get('/api/usage-history/deletion-batches/{batch_id}')
    async def history_deletion_status(batch_id: str):
        if not IDENTIFIER.fullmatch(batch_id):
            raise HTTPException(404, detail='삭제 요청을 찾을 수 없습니다.')
        batch = await asyncio.to_thread(history_deletion.status, batch_id)
        if batch is None:
            raise HTTPException(404, detail='삭제 요청을 찾을 수 없습니다.')
        return JSONResponse(batch, headers={'Cache-Control': 'no-store'})

    @router.post("/api/usage-history/retention/permanent")
    async def permanent_usage_history_media():
        def convert():
            stats = service.archive.make_permanent()
            count = video_router.manager.store.make_permanent()
            return {"ok":True, "permanent":True, **stats, "videoJobsUpdated":count}
        try:
            result = await asyncio.to_thread(convert)
        except ArchiveError as error:
            raise HTTPException(400, detail=str(error)) from None
        pipeline_logger.info("영구 보관 전환 완료 · 파일 %s개 · 영상 작업 %s개 · 파일 없음 %s개",
                             result['filesUpdated'],result['videoJobsUpdated'],result['missingFiles'])
        return result

    @router.get("/api/usage-history/production/{job_id}")
    async def production_usage_history(job_id: str, request: Request):
        if not re.fullmatch(UUID, job_id):
            raise HTTPException(404, detail="제작 기록을 찾을 수 없습니다.")
        data = await asyncio.to_thread(
            service.usage_history.production_details, job_id, service, video_router.manager,
            tenant=getattr(request.state, 'tenant_db_name', None),
        )
        if data is None:
            raise HTTPException(404, detail="제작 기록을 찾을 수 없습니다.")
        return data

    @router.get("/api/usage-history/{job_id}")
    async def usage_history_details(job_id: str):
        if not re.fullmatch(UUID, job_id):
            raise HTTPException(404, detail="사용기록을 찾을 수 없습니다.")
        data = await asyncio.to_thread(service.usage_history.details, job_id, service, video_router.manager)
        if data is None:
            raise HTTPException(404, detail="사용기록을 찾을 수 없습니다.")
        return data

    async def run_file_cleanup(action):
        from .storage.runtime_cleanup import CleanupBusy, CleanupChanged, CleanupFailed
        try:
            return await asyncio.to_thread(action)
        except (CleanupBusy, CleanupChanged) as error:
            raise HTTPException(409, detail=str(error)) from None
        except (CleanupFailed, OSError, ValueError) as error:
            pipeline_logger.warning('사용기록 파일 정리 중단 · %s', type(error).__name__)
            raise HTTPException(503, detail='파일 정리를 완료하지 못했습니다. 기존 기록은 유지됩니다.') from None

    @router.post('/api/usage-history/cleanup')
    async def cleanup_runtime(apply: bool = False):
        def clean():
            worker = RuntimeCleanup(service, video_router.manager)
            plan = worker.plan(grace_seconds=0)
            summary = {key:plan[key] for key in ('filesPlanned','bytesPlanned','historyRecordsKept')}
            return {'ok':True, 'applied':apply, **summary, **(worker.apply(plan) if apply else {})}
        return await run_file_cleanup(clean)

    @router.delete("/api/usage-history/{job_id}")
    async def delete_usage_history(job_id: str):
        if not re.fullmatch(UUID, job_id):
            raise HTTPException(404, detail="사용기록을 찾을 수 없습니다.")
        result = await run_file_cleanup(lambda: RuntimeCleanup(service, video_router.manager).delete_history(job_id))
        pipeline_logger.info("사용기록·파일 삭제완료 · Job %s · 파일 %s개", job_id, result['filesDeleted'])
        return {"ok": True, "jobId": job_id, **result}

    @router.post("/api/usage-history/{job_id}/note")
    async def usage_history_note(job_id: str, request: Request):
        if not re.fullmatch(UUID, job_id):
            raise HTTPException(404, detail="사용기록을 찾을 수 없습니다.")
        try:
            payload = await request.json()
        except ValueError:
            raise HTTPException(422, detail="메모를 JSON 문자열로 전달하세요.") from None
        note = payload.get("note") if isinstance(payload, dict) else None
        if not isinstance(note, str) or len(note) > 500 or any(char in note for char in "\r\n\u2028\u2029"):
            raise HTTPException(422, detail="메모는 최대 500자의 한 줄로 입력하세요.")
        note = note.strip()
        found = await asyncio.to_thread(service.usage_history.set_note, job_id, note)
        if not found:
            raise HTTPException(404, detail="사용기록을 찾을 수 없습니다.")
        return {"ok": True, "jobId": job_id, "note": note}

    @router.post("/api/usage-history/{job_id}/visibility")
    async def usage_history_visibility(job_id: str, request: Request):
        if not re.fullmatch(UUID, job_id):
            raise HTTPException(404, detail="사용기록을 찾을 수 없습니다.")
        try:
            payload = await request.json()
        except ValueError:
            raise HTTPException(422, detail="hidden 값을 true 또는 false로 전달하세요.")
        if not isinstance(payload, dict) or type(payload.get("hidden")) is not bool:
            raise HTTPException(422, detail="hidden 값을 true 또는 false로 전달하세요.")
        found = await asyncio.to_thread(service.usage_history.set_hidden, job_id, payload["hidden"])
        if not found:
            raise HTTPException(404, detail="사용기록을 찾을 수 없습니다.")
        return {"ok": True, "jobId": job_id, "hidden": payload["hidden"]}


    return router


def create_app(**options):
    router = create_api_router(**options)
    app = FastAPI()
    app.state.video = router.video
    app.state.wan = router.video
    app.include_router(router)

    @app.middleware("http")
    async def check_host(request: Request, call_next):
        if request.url.hostname not in router.service.hosts:
            return JSONResponse({"detail": "허용되지 않은 호스트입니다."}, status_code=403)
        return await call_next(request)

    public = router.service.root / "public"

    @app.get("/voice-creator.html", include_in_schema=False, dependencies=[Depends(router.voice_authorize)])
    async def voice_studio():
        return FileResponse(public / "voice-creator.html", headers={"Cache-Control": "no-store"})

    files = {
        "/": "previs-console01.html",
        "/previs-console01.html": "previs-console01.html",
        **{"/" + name: name for name in MOVIE_ASSETS},
        **{"/" + name: name for name in VOICE_ASSETS if name != "voice-creator.html"},
        **{"/" + name: name for name in CONSOLE_ASSETS},
        "/higgsfield-previs-console.html": "higgsfield-previs-console.html",
        "/higgsfield-previs-console.js": "higgsfield-previs-console.js",
        "/higgsfield-previs-console.css": "higgsfield-previs-console.css",
        "/higgsfield-previs-config.js": "higgsfield-previs-config.js",
    }

    @app.get("/{path:path}")
    async def static(path: str):
        filename = files.get("/" + path)
        if not filename or not (public / filename).is_file():
            raise HTTPException(404, detail="페이지를 찾을 수 없습니다.")
        return FileResponse(
            public / filename,
            headers={"cache-control": "no-store", "x-content-type-options": "nosniff"},
        )

    return app
