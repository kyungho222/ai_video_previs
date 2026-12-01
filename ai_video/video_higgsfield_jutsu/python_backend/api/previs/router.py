"""Previs HTTP endpoints; registered by api/router.py."""

import asyncio
import logging
import re
import sqlite3
import time
from ai_video.ai_trace import merge_exchanges
from ai_video.model_gateway import canonical_model, model_options
from fastapi import APIRouter, HTTPException, Request, Query
from fastapi.responses import Response
from ai_video.video_higgsfield_jutsu.python_backend.usage.ai_usage import report_usage
from ai_video.video_higgsfield_jutsu.python_backend.previs.validation.previs_diagnostics import build_previs_diagnostics
from ai_video.video_higgsfield_jutsu.python_backend.storage.store import revision_instruction
from ai_video.video_higgsfield_jutsu.python_backend.usage.usage_registration import prepare_previs_usage
from ai_video.video_higgsfield_jutsu.python_backend.storage.repositories import runtime_base
from ai_video.video_higgsfield_jutsu.python_backend.previs.execution.remote_execution_checkpoint import load_execution_checkpoint
from ai_video.video_higgsfield_jutsu.python_backend.shared.pipeline_log import (
    log_request,
    logger as pipeline_logger,
)
from ai_video.video_higgsfield_jutsu.python_backend.safety.prompt_filter import (
    filter_user_prompts,
    PromptFilterError,
)
from ai_video.video_higgsfield_jutsu.python_backend.scenario.scenario_session import scenario_prompt, scenario_production_context
from ai_video.video_higgsfield_jutsu.python_backend.shared.work_settings import (
    request_work_metadata,
    effective_chat_model,
)
from ai_video.video_higgsfield_jutsu.python_backend.video.prompts.video_prompt import timeline_duration
from ai_video.video_higgsfield_jutsu.python_backend.shared.settings import UUID


def create_previs_router(service):
    router = APIRouter()

    @router.get("/api/chat/models")
    async def chat_models():
        return {"models": service.chat_models, "default": canonical_model(service.default_model),
                "options": model_options(service.config, default=service.default_model)}

    @router.post("/api/previs/generate", status_code=202)
    @router.post("/api/chat", status_code=202, include_in_schema=False)
    @log_request("프리비즈 생성")
    async def chat(request: Request):
        if len(await request.body()) > 16384:
            raise HTTPException(413, detail="입력이 너무 깁니다.")
        try:
            body = await request.json()
        except ValueError:
            raise HTTPException(400, detail="JSON 요청 형식이 올바르지 않습니다.") from None
        if not isinstance(body, dict):
            raise HTTPException(400, detail="장면 내용을 입력하세요.")
        header_session_id = request.headers.get("sessionId")
        body_session_id = body.get("sessionId")
        lowercase_session_id = body.get("sessionid")
        if body_session_id is not None and lowercase_session_id is not None and body_session_id != lowercase_session_id:
            raise HTTPException(400, detail="sessionId와 sessionid가 일치하지 않습니다.")
        if body_session_id is None:
            body_session_id = lowercase_session_id
        body = {**body, "sessionId": body_session_id}
        if header_session_id and body_session_id and header_session_id != body_session_id:
            raise HTTPException(400, detail="헤더와 본문의 sessionId가 일치하지 않습니다.")
        scenario_session_id = header_session_id or body_session_id
        message_value = body.get("message", "" if scenario_session_id else None)
        if not isinstance(message_value, str):
            raise HTTPException(400, detail="장면 내용을 입력하세요.")
        body = {**body, "message": message_value}
        scenario = None
        if scenario_session_id:
            if not isinstance(scenario_session_id, str) or not re.fullmatch(UUID, scenario_session_id):
                raise HTTPException(400, detail="sessionId 형식이 올바르지 않습니다.")
            try:
                scenario = service.scenarios.get(scenario_session_id)
            except ValueError:
                raise HTTPException(400, detail="sessionId 형식이 올바르지 않습니다.") from None
            except FileNotFoundError:
                if header_session_id:
                    raise HTTPException(404, detail="저장된 시나리오가 없습니다. 시나리오를 다시 생성하세요.") from None
                # A body sessionId may refer to the existing previs chat, not a scenario.
        if scenario is not None:
            requirements = body["message"].strip()
            requirements = re.sub(r"^추가\s*요청사항\s*[:：]\s*", "", requirements).strip()
            body = {
                **body,
                **{key: value for key, value in scenario["settings"].items() if key != "model"},
                "message": scenario_prompt(scenario) + ("\n\n추가 요청사항:\n" + requirements if requirements else ""),
                "scenarioTitles": [scene["title"] for scene in scenario["scenes"]],
                "sessionId": scenario_session_id,
            }
        message = body["message"].strip()
        if not message or len(message) > 8000:
            pipeline_logger.warning(
                "[요청 %s] 프리비즈 입력 검증 실패 · header_session=%s body_session=%s "
                "scenario_loaded=%s input_chars=%d resolved_chars=%d limit=8000",
                request.state.pipeline_id, bool(header_session_id), bool(body_session_id),
                scenario is not None, len(message_value.strip()), len(message),
            )
            if not message:
                detail = (
                    "저장된 시나리오를 불러오지 못했습니다. 시나리오를 다시 선택하거나 생성하세요."
                    if scenario_session_id else
                    "장면 내용이 비어 있습니다. 시나리오를 선택하거나 장면 내용을 입력하세요."
                )
            else:
                detail = (
                    f"시나리오와 추가 요청사항을 합친 내용이 {len(message):,}자로 8,000자를 초과했습니다. "
                    "제목·개요·장면 내용 또는 추가 요청사항을 줄여 주세요."
                    if scenario is not None else
                    f"장면 내용이 {len(message):,}자로 8,000자를 초과했습니다. 내용을 줄여 주세요."
                )
            raise HTTPException(400, detail=detail)
        model = effective_chat_model(service, body.get("model", service.default_model))
        if not isinstance(model, str) or model not in service.chat_models:
            raise HTTPException(400, detail="허용된 채팅 모델을 선택하세요.")
        try:
            work_metadata = request_work_metadata(body)
        except ValueError as error:
            raise HTTPException(400, detail=str(error)) from None
        session_id = body.get("sessionId")
        if session_id is not None and (
            not isinstance(session_id, str) or not re.fullmatch(UUID, session_id)
        ):
            raise HTTPException(400, detail="sessionId 형식이 올바르지 않습니다.")
        try:
            duration = int(body.get("duration", 5))
        except (ValueError, TypeError):
            duration = 5
        duration = duration if duration in (5, 10, 15, 30, 45, 60) else 5
        scenario_titles = body.get("scenarioTitles")
        if scenario_titles is not None:
            if (not isinstance(scenario_titles, list) or not 1 <= len(scenario_titles) <= 40
                    or not all(isinstance(title, str) and 1 <= len(title.strip()) <= 120
                               for title in scenario_titles)):
                raise HTTPException(400, detail="시나리오 씬 목록을 확인하세요.")
            scenario_titles = [title.strip() for title in scenario_titles]
        explicit_duration = timeline_duration(message) if scenario_titles is None else None
        if explicit_duration in (5, 10, 15, 30, 45, 60):
            duration = explicit_duration
        aspect = body.get("aspect", "16:9")
        aspect = aspect if aspect in ("1:1", "3:4", "4:3", "9:16", "16:9") else "16:9"
        inspection_usage = []
        try:
            new_scene = body.get("newScene", False)
            if type(new_scene) is not bool:
                raise HTTPException(400, detail="newScene은 boolean이어야 합니다.")
            new_scene = new_scene or bool(
                re.match(
                    r"^(?:새로운?\s*장면|새\s*장면|new\s+scene)\s*(?:생성|시작|만들|:|$)",
                    message,
                    re.I,
                )
            )
            baseline_prompt = service.store.prompt_context(session_id, new_scene=new_scene)
            revision_base=None
            revision_source=body.get('sourceJobId')
            if not revision_source and session_id and not baseline_prompt and not new_scene:
                previous_source=service.usage_history.latest_completed_session_job(session_id)
                if isinstance(previous_source,str):
                    revision_source=previous_source
            if revision_source and not new_scene:
                from ai_video.video_higgsfield_jutsu.python_backend.previs.planning.scene_revision import resolve_revision_baseline
                revision_base=resolve_revision_baseline(service,revision_source,session_id)
                session_id=session_id or revision_base.get('sessionId')
                baseline_prompt=revision_base.get('scenePrompt') or baseline_prompt
            pipeline_logger.info("[요청 %s] 프리비즈 프롬프트 검사 시작", request.state.pipeline_id)
            prompt_filter = await filter_user_prompts(
                baseline_prompt, message, model=model, api_key=service.config.get("OPENAI_API_KEY"),
                transport=service.transport, usage_sink=inspection_usage.append, allow_fallback=True, combined=True,
            )
            # The scenario is already in the completed baseline; persist only the
            # new correction so it stays distinct and receives priority.
            store_message = (revision_instruction(scenario_prompt(scenario), message)
                             if scenario is not None and baseline_prompt and requirements else
                             revision_instruction(baseline_prompt,message) if baseline_prompt else message)
            job, session, history = service.store.create(
                store_message, session_id, duration, aspect, new_scene=new_scene,
                **({"scenario_titles": scenario_titles} if scenario_titles else {}),
                **({"work_settings": {"model": model, **work_metadata}} if work_metadata else {}),
                baseline=revision_base,
            )
        except PromptFilterError as error:
            raise HTTPException(error.status_code, detail=str(error)) from None
        except ValueError as exc:
            raise HTTPException(409, detail=str(exc)) from None
        job["chatModel"] = model
        job["sessionId"] = session
        if scenario is not None:
            job['scenarioProduction'] = scenario_production_context(scenario)
            job['displayPrompt'] = scenario_prompt(scenario)
            if job['scenarioProduction'] is not None:
                job['generationRequest'] = requirements
        await prepare_previs_usage(service, job, body, scenario=scenario,
                                   metadata=work_metadata, request_id=request.state.pipeline_id)
        job["promptFilter"] = prompt_filter
        try:
            service.store.checkpoint(job)
            service.usage_history.save_previs(job, "running")
        except (OSError, ValueError, sqlite3.Error):
            logging.getLogger("uvicorn.error").warning("job=%s 사용기록 저장 지연", job["id"])

        def save_inspection_usage(value):
            service.store.emit(job["id"], "ai_usage", value)
            service.usage_history.record_usage(job["id"], value)

        for row in inspection_usage:
            report_usage(save_inspection_usage,
                         {**row, "job_id": job["id"], "session_id": session})
        pipeline_logger.info("[요청 %s] [작업 %s] 프리비즈 실행 대기 · 모델 %s",
                             request.state.pipeline_id, job["id"], model)
        task = asyncio.create_task(service.execute(job, history))
        tracker = getattr(service.store, "track_execution", None)
        if tracker is not None:
            tracker(job["id"], task)
        service.tasks.add(task)
        task.add_done_callback(service.tasks.discard)
        return {
            "jobId": job["id"],
            "sessionId": session,
            "duration": duration,
            "sceneId": job["sceneId"],
            "version": job["version"],
            "baseVersion": job["baseVersion"],
        }

    @router.post('/api/jobs/{job_id}/resume', status_code=202)
    @log_request('프리비즈 단계 재개')
    async def resume_execution(request: Request):
        job_id = request.path_params['job_id']
        if not re.fullmatch(UUID, job_id):
            raise HTTPException(400, detail='작업 ID 형식이 올바르지 않습니다.')
        saved = None
        if service.store.get(job_id) is None:
            try:
                saved = load_execution_checkpoint(runtime_base(service.root) / 'runtime/data/remote-executions', job_id)
            except FileNotFoundError:
                raise HTTPException(404, detail='재개할 실행 체크포인트가 없습니다.') from None
            except (ValueError, OSError) as error:
                raise HTTPException(409, detail=str(error)) from None
        resume = getattr(service.store, 'resume_execution', None)
        if resume is None:
            raise HTTPException(409, detail='현재 저장소는 단계 재개를 지원하지 않습니다.')
        try:
            job, history = resume(job_id, saved=saved)
        except ValueError as error:
            raise HTTPException(409, detail=str(error)) from None
        task = asyncio.create_task(service.execute(job, history))
        tracker = getattr(service.store, 'track_execution', None)
        if tracker:
            tracker(job_id, task)
        service.tasks.add(task)
        task.add_done_callback(service.tasks.discard)
        return {'jobId':job_id,'sessionId':job.get('sessionId'),'sceneId':job.get('sceneId'),
                'version':job.get('version'),'state':'running','resumed':True}

    @router.get("/api/sessions/{session_id}/versions")
    async def scene_versions(session_id: str):
        if not re.fullmatch(UUID, session_id):
            raise HTTPException(400, detail="세션 ID 형식이 올바르지 않습니다.")
        return {"versions": service.store.versions(session_id)}

    @router.get('/api/jobs/{job_id}/revision-context')
    async def revision_context(job_id: str):
        from ai_video.video_higgsfield_jutsu.python_backend.previs.planning.scene_revision import resolve_revision_baseline
        try:
            baseline=resolve_revision_baseline(service,job_id)
        except ValueError as error:
            raise HTTPException(409,detail=str(error)) from None
        return {'sourceJobId':baseline['id'], 'sessionId':baseline.get('sessionId'),
                'sceneId':baseline.get('sceneId'), 'version':baseline.get('version'),
                'scenePrompt':baseline.get('scenePrompt'), 'scenarioTitles':baseline.get('scenarioTitles'),
                'duration':baseline.get('duration'), 'aspect':baseline.get('aspect')}

    @router.get("/api/jobs/{job_id}/source")
    async def version_source(job_id: str):
        data = service.store.get(job_id)
        if data is None:
            raise HTTPException(404, detail="작업을 찾을 수 없습니다.")
        job = data["data"]
        result = {
            key: job.get(key)
            for key in (
                "sceneId",
                "version",
                "baseVersion",
                "request",
                "plan",
                "sceneDesign",
                "sceneExecutionDesign",
                "sceneDesignCandidate",
                "sceneState",
                "sceneAdapter",
                "sceneAdapterCompletion",
                "adapterRecovery",
                "executionFieldCompletion",
                "rawSemanticPlan",
                "composedSceneDirection",
                "scenarioProduction",
                "semanticConversion",
                "sceneDirection",
                "directionAdjustments",
                "rawSceneDirection",
                "rawSceneModelResponse",
                "normalizedSceneDirection",
                "normalizationChanges",
                "canonicalSceneStatus",
                "intentQuality",
                "requirementLedger",
                "requiredExecutionValidation",
                "pipeline",
                "remoteExecution",
                "spatialValidation",
                "spatialRepairBudget",
                "spatialRepairAttempts",
                "relationshipPreflight",
                "relationshipRepair",
                "relationshipValidation",
                "designValidation",
                "projectCreation",
                "workerDrafts",
                "directorAttempts",
                "unresolvedValidation",
                "repairHistory",
                "cameraScale",
                "cameraMetrics",
                "cameraQuality",
                "codeOperations",
                "codeValidation",
                "remoteProjects",
                "reviewBudget",
                "finalization",
                "spatialManifestRef",
            )
        }
        if job.get('sceneExecutionDesign'):
            result['sceneDesignCandidate']=job.get('sceneDesignCandidate') or job.get('sceneDesign')
            result['sceneDesign']=job['sceneExecutionDesign']
        return result

    @router.get("/api/jobs/{job_id}")
    async def job(job_id: str, request: Request, after: int = -1,
                  complete_only: bool = Query(True, alias="completeOnly"),
                  wait_seconds: float = Query(25, alias="waitSeconds", ge=0, le=25)):
        deadline = time.monotonic() + wait_seconds
        cursor = after
        while True:
            data = service.store.get(job_id, cursor)
            if data is None:
                raise HTTPException(404, detail="작업을 찾을 수 없습니다.")
            if not complete_only or data['state'] != 'running':
                if complete_only:
                    # Return the final output and complete usage, never progress snapshots.
                    data = service.store.get(job_id, -1)
                events = data['events']
                visible = ({'complete'} if data['state'] == 'completed' else {'error','complete'})
                return {"state":data['state'],
                        "events":[event for event in events if not complete_only or event['type'] in visible],
                        "ai_usage":[event['value'] for event in events if event['type'] == 'ai_usage'],
                        "aiExchanges": merge_exchanges([event['value'] for event in service.store.get(job_id, -1)['events'] if event['type'] == 'ai_exchange']),
                        "aiInput": {key: (data.get('data') or {}).get(key) for key in ('request', 'scenePrompt', 'duration', 'aspect')},
                        "previsDiagnostics": build_previs_diagnostics(data.get('data') or {})}
            if time.monotonic() >= deadline or await request.is_disconnected():
                return Response(status_code=204, headers={"Retry-After":"1", "Cache-Control":"no-store"})
            cursor = max((event['sequence'] for event in data['events']), default=cursor)
            await asyncio.sleep(min(0.5, max(0, deadline - time.monotonic())))

    return router
