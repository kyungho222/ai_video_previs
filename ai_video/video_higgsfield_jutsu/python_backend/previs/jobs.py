"""Previs task lease, events, archival and terminal usage handling."""
import asyncio
import logging
import httpx
import sqlite3
import time
from pathlib import Path
from traceback import extract_tb
from .previs_diagnostics import build_previs_diagnostics, previs_validation_signatures
from ..usage.usage_registration import record_previs_usage
from ..service.pipeline_log import log_message
from ..storage.media_archive import ArchiveError
from ..integrations.openai_accounts import ACCOUNT_DB_FIELD, openai_accounts


def _log_repeated_validation(history, job, emit):
    session_id = job.get('sessionId')
    signatures = previs_validation_signatures(job)
    lookup = getattr(history, 'recent_previs_validation_signatures', None)
    if not session_id or not signatures or lookup is None:
        return
    previous = lookup(session_id, job['id'])
    for signature, issue in signatures.items():
        if prior_job := previous.get(signature):
            subject = log_message(issue['subject'] or '-')
            actions = log_message(', '.join(issue['actions']) or '-')
            emit('log', f"[previs-validation] 동일 오류 재발 · 단계={issue['stage']} · 유형={issue['kind']} "
                        f"· 대상={subject} · 동작={actions} · 이전 작업={prior_job}")


async def execute_job(self, job, history):
    tracker = getattr(self.store, "track_execution", None)
    if tracker is not None:
        tracker(job["id"], asyncio.current_task())
    started = time.monotonic()
    logger = logging.getLogger("uvicorn.error")

    def safe_event(kind, value):
        try:
            self.store.emit(job["id"], kind, value)
            if kind == "ai_usage":
                self.usage_history.record_usage(job["id"], value)
            elif kind == "checkpoint":
                self.usage_history.save_previs(job, "running")
        except Exception as error:
            logger.warning("job=%s 진행 로그 저장 지연 (%s)", job["id"], type(error).__name__)

    def timing(label, seconds):
        line = f"[previs-timing] {label}: {seconds:.2f}초"
        logger.debug("job=%s %s", job["id"], line)
        safe_event("log", line)

    async def heartbeat():
        while True:
            try:
                self.store.heartbeat(job["id"])
            except Exception as error:
                logger.warning(
                    "job=%s 생존 신호 갱신 재시도 예정 (%s)", job["id"], type(error).__name__
                )
            await asyncio.sleep(15)

    pulse = asyncio.create_task(heartbeat())
    try:
        async with self.slots, openai_accounts.scope(job.get(ACCOUNT_DB_FIELD)):
            timing("실행 슬롯 대기", time.monotonic() - started)

            def emit(kind, value):
                if kind == "checkpoint":
                    try:
                        self.store.checkpoint(job)
                    except Exception as error:
                        logger.warning(
                            "job=%s 진행 상태 저장 재시도 예정 (%s)",
                            job["id"],
                            type(error).__name__,
                        )
                    return
                if kind == "log" and isinstance(value, str):
                    if value.startswith("[previs-timing]"):
                        logger.debug("job=%s %s", job["id"], value)
                    elif value.startswith(("[previs-event-trace]", "[previs-camera]", "[previs-adapter]", "[previs-registry]", "[previs-validation]", "[previs-fallback]", "[previs-recovery]", "[previs-regeneration]", "[previs-render]", "[previs-project]", "[previs-mode]", "[previs-blender-script]", "[previs-feedback]", "[previs-runtime-repair]", "[previs-visual-review]", "[previs-hybrid]", "[previs-shared-code]", "[previs-locomotion]", "[previs-model]")):
                        logger.info("job=%s %s", job["id"], value)
                safe_event(kind, value)

            agent_started = time.monotonic()
            logger.info("[작업 %s] 프리비즈 생성 시작", job["id"])
            try:
                output = await self.agent.run(job, history, emit)
            finally:
                timing("AI 및 원격 씬 작업 전체", time.monotonic() - agent_started)
            if job["media"]:
                logger.info("[작업 %s] 프리비즈 결과 저장 중 · 파일 %d개", job["id"], len(job["media"]))
                safe_event(
                    "log", "결과 파일을 서버에 저장합니다. 저장된 파일은 영구 보관됩니다."
                )
            archived = []
            for index, item in enumerate(job["media"]):
                save_started = time.monotonic()
                try:
                    archived.append(await self.archive.save(job["id"], index, item))
                finally:
                    elapsed=time.monotonic()-save_started
                    job.setdefault('pipelineTiming',{})['file_storage']=job.setdefault('pipelineTiming',{}).get('file_storage',0)+elapsed
                    timing(f"결과 파일 {index + 1} 저장", elapsed)
            job["media"] = archived
            job["media"] = self.archive.complete(job["id"], job["media"])
            try:
                self.archive.save_scene_reference(job)
            except (OSError, ValueError, sqlite3.Error, ArchiveError):
                safe_event("log", "3D 장면 연결 정보 보관을 완료하지 못했습니다. 프로젝트 주소를 함께 보관하세요.")
            output["media"] = job["media"]
        response_started=time.monotonic()
        output["media"] = [
            {
                "name": item["name"],
                "mediaType": item["mediaType"],
                "url": f"/api/jobs/{job['id']}/media/{index}",
                "expiresAt": item["archive"]["expiresAt"],
                **(
                    {
                        "videoSource": {"jobId": job["id"], "mediaIndex": index},
                        "wanSource": {"jobId": job["id"], "mediaIndex": index},
                        "scenePrompt": job.get("scenePrompt", ""),
                        "sourceDuration": job["duration"],
                        **({"workSettings": job["workSettings"]} if job.get("workSettings") else {}),
                    }
                    if item["mediaType"] == "video/mp4"
                    else {}
                ),
            }
            for index, item in enumerate(output["media"])
        ]
        job.setdefault('pipelineTiming',{})['response_preparation']=time.monotonic()-response_started
        output.update(
            sceneId=job.get("sceneId"),
            version=job.get("version"),
            baseVersion=job.get("baseVersion"),
            previsDiagnostics=build_previs_diagnostics(job),
        )
        self.store.finish(job, output)
    except asyncio.CancelledError:
        logger.warning("[작업 %s] 프리비즈 생성 중단 · 서버 종료", job["id"])
        self.store.finish(
            job,
            error="서버가 종료되어 작업을 중단했습니다. 마지막 operationId를 확인하세요. 자동 재요청하지 않습니다.",
        )
        raise
    except Exception as exc:
        from .projects import ExternalPrevisError
        job['executionFailure'] = {
            'category': 'storage' if isinstance(exc, ArchiveError) else
                        'external_service' if isinstance(exc, (ExternalPrevisError, httpx.HTTPError,
                                                               TimeoutError, ConnectionError)) else 'previs',
            'errorType': type(exc).__name__,
            'preparedExecutionRetained': 'preparedExecution' in job,
        }
        message = str(exc).strip() or type(exc).__name__
        logger.error("[작업 %s] 프리비즈 생성 실패 · %s · %s",
                     job["id"], type(exc).__name__, log_message(message))
        if isinstance(exc, (UnboundLocalError, TypeError, StopIteration)) or isinstance(exc.__cause__, StopIteration):
            cause = exc.__cause__ if isinstance(exc.__cause__, StopIteration) else exc
            frame = extract_tb(cause.__traceback__, limit=-1)[0]
            logger.error("[작업 %s] Python 실패 위치 · %s:%d · %s",
                         job["id"], Path(frame.filename).name, frame.lineno, frame.name)
        self.store.finish(job, error=message)
    finally:
        try:
            snapshot = self.store.get(job["id"])
            if snapshot:
                if snapshot["state"] == "completed":
                    logger.info("[작업 %s] 프리비즈 파일 처리 완료 · 연출=%s", job["id"],job.get('completionStatus','unverified'))
                self.usage_history.save_previs(snapshot["data"], snapshot["state"])
                def emit_repeated(kind, value):
                    logger.info("job=%s %s", job["id"], value)
                    safe_event(kind, value)

                _log_repeated_validation(self.usage_history, snapshot["data"], emit_repeated)
        except (OSError, ValueError, sqlite3.Error):
            logger.warning("job=%s 사용기록 저장을 완료하지 못했습니다.", job["id"])
        record_previs_usage(self, job["id"])
        logger.info(
            "job=%s [previs-timing] 전체 처리: %.2f초", job["id"], time.monotonic() - started
        )
        pulse.cancel()
        try:
            await pulse
        except asyncio.CancelledError:
            pass
