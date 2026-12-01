"""History HTTP endpoints; registered by api/router.py."""

import asyncio
import re
from fastapi import APIRouter, HTTPException, Request, Query
from ai_video.video_higgsfield_jutsu.python_backend.shared.pipeline_log import logger as pipeline_logger
from ai_video.video_higgsfield_jutsu.python_backend.storage.media_archive import ArchiveError
from ai_video.video_higgsfield_jutsu.python_backend.shared.settings import UUID
from ai_video.video_higgsfield_jutsu.python_backend.storage.runtime_cleanup import (
    RuntimeCleanup, CleanupBusy, CleanupChanged, CleanupFailed,
)


def create_history_router(service, video_manager):
    router = APIRouter()

    async def run_cleanup(action):
        try:
            return await asyncio.to_thread(action)
        except (CleanupBusy, CleanupChanged) as error:
            raise HTTPException(409, detail=str(error)) from None
        except CleanupFailed as error:
            raise HTTPException(503, detail=str(error)) from None
        except (OSError, ValueError) as error:
            pipeline_logger.warning('사용기록 파일 정리 중단 · %s', type(error).__name__)
            raise HTTPException(503, detail='저장 파일 참조를 확인할 수 없어 정리를 중단했습니다.') from None

    @router.post('/api/usage-history/cleanup')
    async def cleanup_history_media(apply: bool = False):
        def clean():
            worker = RuntimeCleanup(service, video_manager)
            plan = worker.plan()
            summary = {key:plan[key] for key in (
                'filesPlanned', 'bytesPlanned', 'historyRecordsKept', 'graceSeconds')}
            return {'ok':True, 'applied':apply, **summary, **(worker.apply(plan) if apply else {})}
        result = await run_cleanup(clean)
        if apply:
            pipeline_logger.info('미사용 파일 정리완료 · 파일 %s개 · %s바이트',
                                 result['filesDeleted'], result['bytesDeleted'])
        return result

    @router.get("/api/usage-history")
    async def usage_history(offset: int = Query(0, ge=0), limit: int = Query(20, ge=1, le=100), hidden: bool = False):
        return await asyncio.to_thread(service.usage_history.list_records, service, video_manager,
                                       offset=offset, limit=limit, hidden=hidden)

    @router.post("/api/usage-history/retention/permanent")
    async def permanent_usage_history_media():
        def convert():
            stats = service.archive.make_permanent()
            count = video_manager.store.make_permanent()
            return {"ok":True, "permanent":True, **stats, "videoJobsUpdated":count}
        try:
            result = await asyncio.to_thread(convert)
        except ArchiveError as error:
            raise HTTPException(400, detail=str(error)) from None
        pipeline_logger.info("영구 보관 전환 완료 · 파일 %s개 · 영상 작업 %s개 · 파일 없음 %s개",
                             result['filesUpdated'],result['videoJobsUpdated'],result['missingFiles'])
        return result

    @router.get("/api/usage-history/{job_id}")
    async def usage_history_details(job_id: str):
        if not re.fullmatch(UUID, job_id):
            raise HTTPException(404, detail="사용기록을 찾을 수 없습니다.")
        data = await asyncio.to_thread(service.usage_history.details, job_id, service, video_manager)
        if data is None:
            raise HTTPException(404, detail="사용기록을 찾을 수 없습니다.")
        return data

    @router.delete("/api/usage-history/{job_id}")
    async def delete_usage_history(job_id: str):
        if not re.fullmatch(UUID, job_id):
            raise HTTPException(404, detail="사용기록을 찾을 수 없습니다.")
        result = await run_cleanup(lambda: RuntimeCleanup(service, video_manager).delete_history(job_id))
        pipeline_logger.info("사용기록·연결 파일 삭제완료 · Job %s · 파일 %s개", job_id, result['filesDeleted'])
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
