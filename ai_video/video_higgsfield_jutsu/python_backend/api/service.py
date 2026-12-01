"""API service dependencies and task lifecycle."""

import asyncio
import logging
import os
from pathlib import Path
import re
import sqlite3
import time
from urllib.parse import urlparse
from dotenv import dotenv_values
from ai_video.ai_trace import AI_TRACE_SINK
from ai_video.jutsu_auth import AuthenticationManager
from ai_video.model_gateway import available_models
from ai_video.video_higgsfield_jutsu.python_backend.previs.agent import JutsuAgent
from ai_video.video_higgsfield_jutsu.python_backend.previs.validation.previs_diagnostics import build_previs_diagnostics
from ai_video.video_higgsfield_jutsu.python_backend.usage.usage_database import UsageDatabase
from ai_video.video_higgsfield_jutsu.python_backend.usage.usage_registration import record_previs_usage
from ai_video.video_higgsfield_jutsu.python_backend.storage.repositories import (
    local_repositories,
    runtime_base,
)
from ai_video.video_higgsfield_jutsu.python_backend.previs.execution.remote_execution_checkpoint import save_execution_checkpoint
from ai_video.video_higgsfield_jutsu.python_backend.shared.pipeline_log import log_message
from ai_video.video_higgsfield_jutsu.python_backend.scenario.repository import ScenarioSessions
from ai_video.video_higgsfield_jutsu.python_backend.storage.media_archive import (
    ArchiveError,
    CLEANUP_INTERVAL,
)
from ai_video.video_higgsfield_jutsu.python_backend.shared.settings import (
    DEFAULT_CORS_ORIGINS,
    DEFAULT_CORS_ORIGIN_REGEX,
)


def has_recoverable_scene(job):
    """Persist AI designs even when failure precedes the first remote mutation."""
    from ai_video.video_higgsfield_jutsu.python_backend.previs.planning.scene_adapter_recovery import has_saved_candidate
    return has_saved_candidate(job)


class Service:
    def __init__(self, root, python_client=None, agent=None, transport=None, repositories=None):
        self.root = Path(root)
        config = {
            **dotenv_values(self.root.parent.parent / ".env"),
            **dotenv_values(self.root / ".env"),
            **os.environ,
        }
        self.config = config
        try:
            self.max_concurrent_jobs = int(config.get("CONSOLE_MAX_CONCURRENT_JOBS", "2"))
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
        self.default_model = (
            config.get("PREVIS_DEFAULT_CHAT_MODEL", "gemma4-26b-a4b-it").strip() or "gemma4-26b-a4b-it"
        )
        configured_models = [
            model.strip()
            for model in config.get(
                "PREVIS_CHAT_MODELS", "gpt-6.1-terra,gpt-4.1,gpt-4.1-mini"
            ).split(",")
            if model.strip()
        ]
        self.chat_models = list(dict.fromkeys([self.default_model, *configured_models, *available_models()]))
        self.agent = agent or JutsuAgent(
            python_client, config.get("OPENAI_API_KEY"), self.default_model, transport, authentication=self.auth
        )
        self.repositories = repositories if repositories is not None else local_repositories(self.root, transport=transport)
        self.store = self.repositories.previs_jobs
        self.tasks = set()
        self.slots = asyncio.Semaphore(self.max_concurrent_jobs)
        self.transport = transport
        self.archive = self.repositories.archive
        if isinstance(self.agent, JutsuAgent):
            self.agent.archive = self.archive
        self.usage_history = self.repositories.history
        self.usage_database = UsageDatabase(config, runtime_base(self.root) / 'runtime/data/usage-db-outbox.sqlite3')
        self.scenarios = ScenarioSessions(runtime_base(self.root) / "runtime/data/scenario-sessions")

    async def maintain_media(self):
        while True:
            try:
                await asyncio.to_thread(self.archive.cleanup)
            except (OSError, sqlite3.Error, ArchiveError):
                logging.getLogger(__name__).exception("Console result retention cleanup failed")
            await asyncio.sleep(CLEANUP_INTERVAL)

    async def execute(self, job, history):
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
            logger.info("job=%s %s", job["id"], line)
            safe_event("log", line)

        def save_terminal_diagnostic(state, error=None):
            from ai_video.video_higgsfield_jutsu.python_backend.previs.validation.pipeline_diagnostic_file import write_pipeline_diagnostic
            if job.get('responseRecovery'):
                job['responseRecovery'].update(finalJobState=state,
                    executionStatus='rendered' if state=='completed' and job.get('media') else
                    'validation_or_render_failed' if job.get('remoteExecution',{}).get('status')=='completed' else 'not_completed',
                    finalError=error)
            try:
                snapshot = self.store.get(job['id']) or {}
                descriptor = write_pipeline_diagnostic(runtime_base(self.root), job,
                    snapshot.get('events', []), state=state, error=error)
                job['pipelineDiagnosticFile'] = descriptor
                safe_event('log', '[previs-diagnostics] ' + descriptor['relativePath'])
            except Exception as diagnostic_error:
                job['pipelineDiagnosticFile'] = {'status': 'failed', 'errorType': type(diagnostic_error).__name__}
                logger.exception('job=%s 프리비즈 진단 JSON 저장 실패', job['id'])
                safe_event('log', '[previs-diagnostics] JSON 저장 실패 · ' + type(diagnostic_error).__name__)
            return job['pipelineDiagnosticFile']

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
            async with self.slots:
                timing("실행 슬롯 대기", time.monotonic() - started)

                def emit(kind, value):
                    if kind == "checkpoint":
                        if has_recoverable_scene(job):
                            # Mutation receipts must be durable before sending the
                            # next remote request; a save failure must stop it.
                            save_execution_checkpoint(runtime_base(self.root) / 'runtime/data/remote-executions', job, history)
                        try:
                            self.store.checkpoint(job)
                        except Exception as error:
                            logger.warning(
                                "job=%s 진행 상태 저장 재시도 예정 (%s)",
                                job["id"],
                                type(error).__name__,
                            )
                        return
                    if (
                        kind == "log"
                        and isinstance(value, str)
                        and value.startswith(("[previs-timing]", "[previs-camera]", "[previs-adapter]",
                                              "[previs-stage]", "[previs-scene]"))
                    ):
                        logger.info("job=%s %s", job["id"], value)
                    safe_event(kind, value)

                agent_started = time.monotonic()
                logger.info("[작업 %s] 프리비즈 생성 시작", job["id"])
                trace_token = AI_TRACE_SINK.set(lambda entry: safe_event("ai_exchange", entry))
                try:
                    output = await self.agent.run(job, history, emit)
                finally:
                    AI_TRACE_SINK.reset(trace_token)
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
                        timing(f"결과 파일 {index + 1} 저장", time.monotonic() - save_started)
                job["media"] = archived
                job["media"] = self.archive.complete(job["id"], job["media"])
                try:
                    self.archive.save_scene_reference(job)
                except (OSError, ValueError, sqlite3.Error, ArchiveError):
                    safe_event("log", "3D 장면 연결 정보 보관을 완료하지 못했습니다. 프로젝트 주소를 함께 보관하세요.")
                output["media"] = job["media"]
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
            output.update(
                sceneId=job.get("sceneId"),
                version=job.get("version"),
                baseVersion=job.get("baseVersion"),
                previsDiagnostics=build_previs_diagnostics(job),
            )
            output['pipelineDiagnosticFile'] = save_terminal_diagnostic('completed')
            self.store.finish(job, output)
        except asyncio.CancelledError:
            logger.warning("[작업 %s] 프리비즈 생성 중단 · 서버 종료", job["id"])
            save_terminal_diagnostic('cancelled', '서버 종료 또는 작업 취소')
            self.store.finish(
                job,
                error="서버가 종료되어 작업을 중단했습니다. 마지막 operationId를 확인하세요. 자동 재요청하지 않습니다.",
            )
            raise
        except Exception as exc:
            message = str(exc).strip() or type(exc).__name__
            logger.error("[작업 %s] 프리비즈 생성 실패 · %s · %s",
                         job["id"], type(exc).__name__, log_message(message))
            save_terminal_diagnostic('failed', message)
            self.store.finish(job, error=message)
        finally:
            try:
                snapshot = self.store.get(job["id"])
                if snapshot:
                    if has_recoverable_scene(snapshot['data']):
                        save_execution_checkpoint(runtime_base(self.root) / 'runtime/data/remote-executions',
                            snapshot['data'], history, state=snapshot['state'])
                    if snapshot["state"] == "completed":
                        logger.info("[작업 %s] 프리비즈 생성 완료", job["id"])
                    self.usage_history.save_previs(snapshot["data"], snapshot["state"])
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

    async def close(self):
        for task in list(self.tasks):
            task.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)
        await self.auth.close()
