"""Previs input, job status, revision and media HTTP endpoints."""
import asyncio
from hashlib import sha256
from datetime import datetime
import json
import logging
from pathlib import Path
import re
import sqlite3
import time
from uuid import uuid4
from ai_video.model_gateway import available_models, canonical_model, model_options
from ai_video.korean_time import KST
from fastapi import APIRouter, HTTPException, Request, Query
from fastapi.responses import FileResponse, Response
from ..usage.ai_usage import report_usage
from .previs_diagnostics import build_previs_diagnostics
from ..storage.store import revision_instruction
from ..usage.ai_usage import MOVIE_CLIP, PREVIS
from ..usage.usage_registration import (bind_usage_tenant, registration_options,
                                       prepare_previs_usage, record_request_usage, same_usage_scope)
from ..storage.repositories import runtime_base
from ..service.pipeline_log import log_request, logger as pipeline_logger
from ..movie_jobs import CLIP_HEADER, track_movie_job
from ..policy.prompt_filter import filter_user_prompts, PromptFilterError
from ..integrations.openai_accounts import ACCOUNT_DB_FIELD, AccountRoutingError, openai_accounts, request_account_db
from ..scenario.sessions import MAX_PRODUCTION_CHARS, deduplicate_scenario_echo, scenario_previs_input, strip_previs_overview
from ..policy.work_settings import request_work_metadata, shortform_text_model
from ..storage.media_archive import MediaExpired, ArchiveError
from ..storage.retention_policy import is_expired
from ..blender_previs.generation import MODE as DIRECT_BLENDER
from .policy import GEMMA_JSON_MODE
UUID = r"[a-f0-9-]{36}"


def _production_job_id(job, execution_id):
    return job.get("productionJobId") or job.get("usageJobId") or execution_id


def _submission_response(job, session, *, reused=False):
    response={"jobId":job["id"],"sessionId":session,"duration":job["duration"],
              "sceneId":job["sceneId"],"version":job["version"],"baseVersion":job["baseVersion"]}
    response["job_id"] = _production_job_id(job, job["id"])
    if job.get("previsMode"):
        response["previsMode"] = job["previsMode"]
    if job.get("previsExecution"):
        response["previsExecution"] = job["previsExecution"]
    if reused:
        response["reused"]=True
    return response


def _archived_submission(service, record, *, reuse_only=True):
    if not record or record.get('state') != 'completed':
        return None
    if reuse_only and (not record.get('previsRequestFingerprint') or record.get('completionStatus') == 'incomplete'):
        return None
    job_id = record['jobId']
    index = record.get('previsMediaIndex')
    if type(index) is not int:
        if reuse_only:
            return None
        # Older submissions saved media indices only for deduplicated requests.
        scene = service.archive.scene_reference(job_id)
        if not scene:
            return None
        indices = [int(key) for key in scene.get('mediaProjects', {}) if key.isdecimal()] or [0]
    else:
        indices = [index]
    for index in indices:
        try:
            archive = service.archive.previs(job_id, index)
        except (FileNotFoundError, MediaExpired, ArchiveError):
            continue
        break
    else:
        return None
    source={'jobId':job_id,'mediaIndex':index}
    media={'name':'previs.mp4','mediaType':'video/mp4','url':f'/api/jobs/{job_id}/media/{index}',
           'expiresAt':archive['expiresAt'],'videoSource':source,'wanSource':source,
           'scenePrompt':record.get('scenePrompt',''),'sourceDuration':record['duration']}
    if record.get('workSettings'):
        media['workSettings']=record['workSettings']
    return {**_submission_response({**record,'id':job_id},record['sessionId'],reused=True),'media':[media]}


def _reusable_submission(service,session_id,fingerprint):
    if not session_id:
        return None
    lookup=getattr(service.store,'latest_submission',None)
    match=lookup(session_id) if lookup else None
    if not match:
        history=getattr(service,'usage_history',None)
        historical=getattr(history,'latest_session_submission',None)
        record=historical(session_id) if historical else None
        if record and record.get('previsRequestFingerprint')==fingerprint:
            archived=_archived_submission(service,record)
            if archived:
                archived.pop('media')
                return archived
        return None
    data=match['data']
    if data.get('previsRequestFingerprint')!=fingerprint:
        return None
    if match['state']=='running':
        return _submission_response(data,session_id,reused=True)
    if match['state'] != 'completed' or data.get('completionStatus') == 'incomplete':
        return None
    for media in data.get('media',[]):
        archived=media.get('archive') or {}
        if media.get('mediaType')=='video/mp4' and archived.get('key'):
            try:
                service.archive.path(archived['key'])
            except (FileNotFoundError,MediaExpired,ArchiveError):
                continue
            return _submission_response(data,session_id,reused=True)
    return None


def create_previs_router(service):
    router = APIRouter()

    @router.get("/api/chat/models")
    async def chat_models():
        model = shortform_text_model()
        return {"models": available_models(), "default": model,
                "options": model_options(service.config, default=model),
                "directBlenderModel": model, "executionModel": model}

    @router.post("/api/previs/design-inspector", status_code=202)
    @router.post("/api/previs/generate", status_code=202)
    @router.post("/api/chat", status_code=202, include_in_schema=False)
    @log_request("프리비즈 생성")
    @track_movie_job("previs", service=service)
    async def chat(request: Request):
        if len(await request.body()) > MAX_PRODUCTION_CHARS * 4 + 16384:
            raise HTTPException(413, detail="입력이 너무 깁니다.")
        try:
            body = await request.json()
        except ValueError:
            raise HTTPException(400, detail="JSON 요청 형식이 올바르지 않습니다.") from None
        if not isinstance(body, dict):
            raise HTTPException(400, detail="장면 내용을 입력하세요.")
        inspection = request.url.path.endswith("/api/previs/design-inspector")
        console_generation = inspection or request.url.path.endswith("/api/previs/generate")
        if inspection:
            allowed = ("message", "duration", "aspect", "contentFilterEnabled", "usageLogEnabled")
            body = {key: body[key] for key in allowed if key in body}
            body.update(newScene=True, previsMode=GEMMA_JSON_MODE, previsExecution="spatial_v1",
                        contentFilterEnabled=True, usageLogEnabled=False)
        else:
            body = bind_usage_tenant(request, body)
        requested_new_scene = body.get("newScene", True if console_generation else False)
        if type(requested_new_scene) is not bool:
            raise HTTPException(400, detail="newScene은 boolean이어야 합니다.")
        if console_generation and (requested_new_scene or not body.get("sourceJobId")):
            requested_new_scene = True
            body.pop("sourceJobId", None)
        default_mode = GEMMA_JSON_MODE if console_generation else "declarative"
        mode = body.get("previsMode", default_mode)
        if mode not in ("declarative", DIRECT_BLENDER, GEMMA_JSON_MODE):
            raise HTTPException(400, detail="지원하지 않는 프리비즈 방식입니다.")
        direct_script = mode == DIRECT_BLENDER
        default_execution = "spatial_v1" if console_generation and mode == GEMMA_JSON_MODE else "legacy"
        execution_path = body.get("previsExecution", default_execution)
        spatial_layout = body.get("spatialLayout")
        if (execution_path not in ("legacy", "spatial_v1")
                or execution_path == "spatial_v1" and mode != GEMMA_JSON_MODE
                or execution_path == "legacy" and spatial_layout is not None):
            raise HTTPException(400, detail="공통 공간 실행에는 Gemma JSON 설계가 필요합니다.")
        header_session_id = None if inspection else request.headers.get("sessionId")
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
        if not message_value.strip() and body.get('sourceJobId') and 'duration' in body:
            from ..policy.work_settings import resolve_previs_duration
            try:
                requested_seconds = resolve_previs_duration(body, '')
            except ValueError as error:
                raise HTTPException(400, detail=str(error)) from None
            message_value = (f'프리비즈 전체 길이를 {requested_seconds}초로 변경하세요. '
                             '기존 장면의 행동과 컷 순서를 유지하며 시간표를 재배분하세요.')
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
        saved_scenario = scenario
        if scenario is None and 'scenarioScenes' in body:
            from ..scenario.contract import validate_draft_cards
            title, summary = body.get('scenarioTitle', ''), body.get('scenarioSummary', '')
            if not isinstance(title, str) or len(title) > 120 or not isinstance(summary, str) or len(summary) > 4000:
                raise HTTPException(400, detail="시나리오 제목과 개요를 확인하세요.")
            try:
                cards = validate_draft_cards(body['scenarioScenes'])
            except ValueError as error:
                raise HTTPException(400, detail=str(error)) from None
            scenario = {'title': title.strip(), 'summary': summary.strip(), 'scenes': cards, 'settings': {}}
        has_direction = scenario is not None and any('direction' in card for card in scenario['scenes'])
        timing_mode = body.get('timingMode', 'event' if has_direction else None)
        if timing_mode not in (None, 'event', 'fixed') or (timing_mode == 'event' and scenario is None and not body.get('sourceJobId')):
            raise HTTPException(400, detail="시간 배분 방식과 시나리오 카드를 확인하세요.")
        if scenario is not None:
            merged_message, message_value = scenario_previs_input(scenario, body["message"])
            scenario_settings = scenario["settings"]
            inherited_identity = (scenario_settings if same_usage_scope(scenario_settings, body) else {})
            body = {
                **{key: value for key, value in inherited_identity.items() if key not in ("model", "duration")},
                **body,
                "message": merged_message,
                "scenarioTitles": [scene["title"] for scene in scenario["scenes"]],
                "sessionId": scenario_session_id,
            }
        message = deduplicate_scenario_echo(body["message"]).strip()
        limit = MAX_PRODUCTION_CHARS if has_direction or timing_mode == 'event' else 8000
        if not message or len(message) > limit:
            pipeline_logger.warning(
                "[요청 %s] 프리비즈 입력 검증 실패 · header_session=%s body_session=%s "
                "scenario_loaded=%s input_chars=%d resolved_chars=%d limit=%d",
                request.state.pipeline_id, bool(header_session_id), bool(body_session_id),
                scenario is not None, len(message_value.strip()), len(message), limit,
            )
            if not message:
                detail = (
                    "저장된 시나리오를 불러오지 못했습니다. 시나리오를 다시 선택하거나 생성하세요."
                    if scenario_session_id else
                    "장면 내용이 비어 있습니다. 시나리오를 선택하거나 장면 내용을 입력하세요."
                )
            else:
                detail = (
                    f"시나리오와 추가 요청사항을 합친 내용이 {len(message):,}자로 {limit:,}자를 초과했습니다. "
                    "제목·장면 내용 또는 추가 요청사항을 줄여 주세요."
                    if scenario is not None else
                    f"장면 내용이 {len(message):,}자로 8,000자를 초과했습니다. 내용을 줄여 주세요."
                )
            raise HTTPException(400, detail=detail)
        model = shortform_text_model()
        from ..movie_production import movie_clip_context, movie_previs_storyboard
        from ..scene.object_union import normalize_previs_cast
        planned_start = body.get('moviePrevisStart') == 'planned'
        movie_context = (await asyncio.to_thread(movie_clip_context, request, runtime_base(service.root),
                                                 previs=True, planned_start=planned_start)
                         if not inspection and request.headers.get(CLIP_HEADER) else None)
        movie_opening = movie_opening_image = movie_storyboard_image = None
        if movie_context and 'previousPrevis' in movie_context:
            from .movie_continuity import load_movie_opening
            from ..video.errors import VideoError
            try:
                movie_opening, movie_opening_image = await asyncio.to_thread(load_movie_opening, service.archive, movie_context)
            except VideoError as error:
                raise HTTPException(error.status_code or 409, detail=str(error)) from None
        try:
            declared_cast = movie_context['cast'] if movie_context is not None else body.get('previsCast')
            previs_cast = normalize_previs_cast(declared_cast) if declared_cast is not None else None
            work_metadata = request_work_metadata(body)
        except ValueError as error:
            raise HTTPException(400, detail=str(error)) from None
        session_id = body.get("sessionId")
        if session_id is not None and (
            not isinstance(session_id, str) or not re.fullmatch(UUID, session_id)
        ):
            raise HTTPException(400, detail="sessionId 형식이 올바르지 않습니다.")
        scenario_titles = body.get("scenarioTitles")
        if scenario_titles is not None:
            if (not isinstance(scenario_titles, list) or not 1 <= len(scenario_titles) <= 40
                    or not all(isinstance(title, str) and 1 <= len(title.strip()) <= 120
                               for title in scenario_titles)):
                raise HTTPException(400, detail="시나리오 씬 목록을 확인하세요.")
            scenario_titles = [title.strip() for title in scenario_titles]
        from ..policy.work_settings import resolve_previs_aspect
        try:
            aspect = resolve_previs_aspect(body,message)
        except ValueError as error:
            raise HTTPException(400,detail=str(error)) from None
        if planned_start and movie_context and movie_context.get('storyboardLayout'):
            try:
                movie_storyboard_image, frame_hash = await asyncio.to_thread(
                    movie_previs_storyboard, service.video_manager.root, movie_context, aspect)
                movie_context['storyboardLayout'] = {**movie_context['storyboardLayout'], 'sha256': frame_hash}
            except (OSError, ValueError, TypeError) as error:
                pipeline_logger.info('[요청 %s] 프리비즈 콘티 참조 생략 · clip=%s · %s',
                                     request.state.pipeline_id, movie_context['clipId'], type(error).__name__)
        inspection_usage = []
        admission_context = {**work_metadata, **registration_options(body)}
        admission_state = 'failed'
        admitted = False
        revision_base = None
        assets = []
        if 'assets' in body or 'category' in body:
            from ..assets.stylesheet_assets import normalize_stylesheet_selection, StylesheetError
            from ..video.errors import AssetError
            manager = service.video_manager
            try:
                selection = [row for row in normalize_stylesheet_selection(body) if row['type'] in ('character', 'object', 'background')]
                excluded = set((movie_context or {}).get('excludedAssetIds', ()))
                assets = [asset for asset in manager.assets.resolve(body.get('assets', []))
                          if asset['role'] in ('character', 'object', 'background') and asset['id'] not in excluded]
                if selection:
                    if len(assets) + len(selection) > manager.assets.max_images:
                        raise StylesheetError('참고 이미지와 디자인시트의 합계가 제한을 초과했습니다.')
                    sheets = manager.stylesheet_router
                    async with sheets.import_slots:
                        imported = await asyncio.to_thread(sheets.catalog.import_selection, selection)
                    assets = manager.assets.resolve(list(dict.fromkeys(
                        asset['id'] for asset in [*assets, *imported])))
            except FileNotFoundError:
                raise HTTPException(404, detail='선택한 에셋이 없습니다. 파일을 다시 선택하세요.') from None
            except StylesheetError as error:
                raise HTTPException(error.status, detail=str(error)) from None
            except AssetError as error:
                raise HTTPException(400, detail=str(error)) from None
        try:
            new_scene = requested_new_scene or bool(
                re.match(
                    r"^(?:새로운?\s*장면|새\s*장면|new\s+scene)\s*(?:생성|시작|만들|:|$)",
                    message,
                    re.I,
                )
            )
            if direct_script and not body.get('sourceJobId'):
                session_id, new_scene = None, True
            elif direct_script:
                new_scene = False
            if new_scene and console_generation:
                # The saved scenario remains linked through scenarioSessionId.
                session_id = None
            account_db = request_account_db(request, body, service.config)
            reuse_settings={
                'message':message,'aspect':aspect,'duration':body.get('duration'),
                'model':canonical_model(model),'sourceJobId':body.get('sourceJobId'),
                'scenarioTitles':scenario_titles,'work':work_metadata,
                'filter':body.get('contentFilterEnabled',True),
                'assets':[(asset.get('sha256') or asset.get('id'),asset.get('role')) for asset in assets],
                'selectedAssets':('assets' in body or 'category' in body),
                'executionAgentEnabled': True,
            }
            if mode == GEMMA_JSON_MODE:
                reuse_settings['previsMode'] = mode
            if execution_path != "legacy":
                from .full_space import FULL_SPACE_VERSION
                reuse_settings.update(previsExecution=execution_path, spatialLayout=spatial_layout,
                                      spatialContractVersion=FULL_SPACE_VERSION)
            if timing_mode:
                reuse_settings['timingMode'] = timing_mode
            if scenario is not None and has_direction:
                reuse_settings['scenarioCards'] = scenario['scenes']
            if movie_context:
                reuse_settings['movieProductionContext'] = movie_context
            if previs_cast is not None:
                reuse_settings['previsCast'] = previs_cast
            if account_db is not None:
                reuse_settings[ACCOUNT_DB_FIELD] = account_db
            fingerprint=None if new_scene else sha256(json.dumps(
                reuse_settings,ensure_ascii=False,sort_keys=True,separators=(',',':')).encode()).hexdigest()
            if fingerprint and (reused:=_reusable_submission(service,session_id,fingerprint)):
                pipeline_logger.info("[요청 %s] [작업 %s] 기존 프리비즈 재사용 · 제작 작업 %s",
                                     request.state.pipeline_id, reused['jobId'], reused['job_id'])
                return reused
            baseline_prompt = service.store.prompt_context(session_id, new_scene=new_scene)
            revision_source=body.get('sourceJobId')
            if not revision_source and session_id and not baseline_prompt and not new_scene:
                previous_source=service.usage_history.latest_completed_session_job(session_id)
                if isinstance(previous_source,str):
                    revision_source=previous_source
            if revision_source and not new_scene:
                from ..scene.scene_revision import resolve_revision_baseline
                revision_base=resolve_revision_baseline(service, revision_source, session_id, previs_mode=mode)
                session_id=session_id or revision_base.get('sessionId')
                baseline_prompt=revision_base.get('scenePrompt') or baseline_prompt
            if scenario is not None:
                baseline_prompt = strip_previs_overview(baseline_prompt, scenario)
                if revision_base and revision_base.get('scenePrompt'):
                    revision_base = {**revision_base, 'scenePrompt': baseline_prompt}
            from ..policy.work_settings import resolve_previs_duration
            try:
                # Resolve against the new user input, not the combined old scenario.
                duration_body = body
                if scenario and 'duration' not in body and scenario['settings'].get('duration') is not None:
                    duration_body = {**body, 'duration': scenario['settings']['duration']}
                duration = resolve_previs_duration(duration_body, message_value.strip(),
                    baseline_duration=(revision_base or {}).get('duration'))
            except ValueError as error:
                raise HTTPException(400, detail=str(error)) from None
            if spatial_layout is not None:
                from .spatial_execution import validate_layout
                try:
                    validate_layout(spatial_layout, duration)
                except (AttributeError, KeyError, TypeError, ValueError) as error:
                    raise HTTPException(400, detail=f"확정 공간 검증 실패: {error}") from None
            pipeline_logger.info('[요청 %s] 프리비즈 길이 · %d초 · 수정 기준 %s초',
                                 request.state.pipeline_id, duration,
                                 (revision_base or {}).get('duration', '-'))
            pipeline_logger.info("[요청 %s] 프리비즈 프롬프트 검사 시작", request.state.pipeline_id)
            inherited = scenario if scenario is not None else (revision_base or {})
            inherited_settings = inherited.get('settings') or inherited.get('workSettings') or {}
            if same_usage_scope(inherited_settings, work_metadata):
                for key in ('db_name', 'chatbotid'):
                    if inherited_settings.get(key):
                        admission_context.setdefault(key, inherited_settings[key])
                if inherited.get('usageDbName'):
                    admission_context.setdefault('db_name', inherited['usageDbName'])
            admission_context.update(registration_options(body, database=admission_context.get('db_name')))
            async with openai_accounts.scope(account_db):
                prompt_filter = await filter_user_prompts(
                    baseline_prompt, message,
                    content_filter_enabled=body.get("contentFilterEnabled", True), api_key=service.config.get("OPENAI_API_KEY"),
                    transport=service.transport, usage_sink=inspection_usage.append,
                )
            # The scenario is already in the completed baseline; persist only the
            # new correction so it stays distinct and receives priority.
            store_message = (message_value
                             if scenario is not None and baseline_prompt and message_value and not has_direction else
                             revision_instruction(baseline_prompt,message) if baseline_prompt else message)
            if fingerprint and (reused:=_reusable_submission(service,session_id,fingerprint)):
                admission_state = 'completed'
                pipeline_logger.info("[요청 %s] [작업 %s] 기존 프리비즈 재사용 · 제작 작업 %s",
                                     request.state.pipeline_id, reused['jobId'], reused['job_id'])
                return reused
            job, session, history = service.store.create(
                store_message, session_id, duration, aspect, new_scene=new_scene,
                **({"scenario_titles": scenario_titles} if scenario_titles else {}),
                **({"work_settings": {"model": model, **work_metadata}} if work_metadata else {}),
                baseline=revision_base,
                **({'request_fingerprint':fingerprint} if fingerprint else {}),
            )
            admitted = True
        except AccountRoutingError as error:
            raise HTTPException(503, detail=str(error)) from None
        except PromptFilterError as error:
            raise HTTPException(error.status_code, detail=str(error)) from None
        except ValueError as exc:
            raise HTTPException(409, detail=str(exc)) from None
        finally:
            if not admitted:
                studio_clip = movie_context or (revision_base or {}).get('movieProductionContext')
                record_request_usage(service, inspection_usage, admission_context,
                                     request_id=request.state.pipeline_id,
                                     job_type=MOVIE_CLIP if studio_clip else PREVIS, state=admission_state)
        previous_snapshot = job.get('baseSnapshot') or {}
        if scenario is not None and (has_direction or timing_mode == 'event'):
            from ..scenario.sessions import scenario_direction_snapshot
            job['scenarioDirection'] = scenario_direction_snapshot(scenario)
            job['timingMode'] = timing_mode
            # This revision replaces the cards. A concatenation with the old
            # script can resurrect removed actions, lines and camera directions.
            job['scenePrompt'] = message
            job['request'] = message
            history[-1:] = [{'role': 'user', 'content': message}]
        elif previous_snapshot.get('scenarioDirection'):
            job['scenarioDirection'] = previous_snapshot['scenarioDirection']
            job['timingMode'] = timing_mode or previous_snapshot.get('timingMode', 'event')
        if scenario is not None and (has_direction or not previous_snapshot):
            from ..scenario.sessions import scenario_source_cards
            job["scenarioSourceCards"] = scenario_source_cards(scenario)
        job["chatModel"] = model
        job["executionAgentEnabled"] = True
        if inspection:
            job["designInspection"] = True
        if mode != "declarative":
            job["previsMode"] = mode
        if execution_path != "legacy":
            job.update(previsExecution=execution_path, spatialLayout=spatial_layout)
        if account_db is not None:
            job[ACCOUNT_DB_FIELD] = account_db
        job["sessionId"] = session
        if saved_scenario is not None:
            job['scenarioSessionId'] = scenario_session_id
        elif (previous_snapshot or {}).get('scenarioSessionId'):
            job['scenarioSessionId'] = previous_snapshot['scenarioSessionId']
        if assets or 'assets' in body or 'category' in body:
            job['previsCharacterAssets'] = assets
        elif revision_base and 'previsCharacterAssets' in revision_base:
            job['previsCharacterAssets'] = revision_base['previsCharacterAssets']
        if execution_path == 'spatial_v1':
            background_paths = {}
            for asset in job.get('previsCharacterAssets', ()):
                if asset.get('role') != 'background':
                    continue
                try:
                    _, path = await asyncio.to_thread(service.video_manager.assets.get, asset['id'])
                except (OSError, ValueError):
                    continue
                background_paths[asset['id']] = str(path)
            if background_paths:
                job['previsBackgroundAssetPaths'] = background_paths
        if previs_cast is not None:
            job['previsCast'] = previs_cast
        elif previous_snapshot.get('previsCast'):
            job['previsCast'] = previous_snapshot['previsCast']
        if movie_context:
            job['movieProductionContext'] = movie_context
            if movie_storyboard_image:
                job['moviePrevisStoryboardImage'] = movie_storyboard_image
            if movie_opening:
                job['moviePrevisOpening'] = movie_opening
                job['moviePrevisOpeningImage'] = movie_opening_image
        elif (previous_snapshot or {}).get('movieProductionContext'):
            job['movieProductionContext'] = previous_snapshot['movieProductionContext']
        await prepare_previs_usage(service, job, body, scenario=saved_scenario,
                                   metadata=work_metadata, request_id=request.state.pipeline_id,
                                   revision=revision_base or previous_snapshot)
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
        pipeline_logger.info("[요청 %s] [작업 %s] 프리비즈 실행 대기 · 제작 작업 %s · 모델 %s",
                             request.state.pipeline_id, job["id"], _production_job_id(job, job["id"]), model)
        task = asyncio.create_task(service.execute(job, history))
        tracker = getattr(service.store, "track_execution", None)
        if tracker is not None:
            tracker(job["id"], task)
        service.tasks.add(task)
        task.add_done_callback(service.tasks.discard)
        return _submission_response(job, session)

    @router.get("/api/previs/design-inspector/{job_id}")
    def inspect_design(job_id: str, renderJobId: str | None = None):
        from .design_inspector_metrics import inspector_metrics

        if not re.fullmatch(UUID, job_id):
            raise HTTPException(404, "설계 작업을 찾을 수 없습니다.")
        snapshot = service.store.get(job_id)
        if not snapshot or not snapshot["data"].get("designInspection"):
            raise HTTPException(404, "설계 작업을 찾을 수 없습니다.")
        data = snapshot["data"]
        events = snapshot["events"]
        plan = data.get("sceneDesign") if data.get("inspectionExecutionPrepared") else None
        rendered = {}
        if renderJobId:
            child = service.store.get(renderJobId, after=2**63 - 1) if re.fullmatch(UUID, renderJobId) else None
            if not child or child["data"].get("inspectionRenderSource") != job_id:
                raise HTTPException(404, "이 설계의 렌더링 작업을 찾을 수 없습니다.")
            rendered = child["data"]
        metrics = inspector_metrics(
            data.get("inspectionModelInput"), data.get("inspectionInitialResponse"), plan,
            render_plan=(rendered or data).get("sceneDesign"), render_trace=(rendered or data).get("requiredEventTrace"),
        )
        return {
            "designMetrics": metrics,
            "jobId": job_id, "state": snapshot["state"],
            "logs": [event["value"] for event in events if event["type"] == "log"][-50:],
            "error": next((event["value"] for event in reversed(events) if event["type"] == "error"), None),
            "designInput": data.get("inspectionModelInput"),
            "initialResponse": data.get("inspectionInitialResponse"),
            "resolvedResponse": data.get("rawSceneModelResponse"),
            "pythonPlan": data.get("sceneDesign") if data.get("inspectionExecutionPrepared") else None,
            "checks": {key: data[key] for key in (
                "initialDesignAudit", "initialEventContractIssues", "semanticPropEvents", "authoredEventOrderIssues", "semanticFinalization", "designValidation", "designCoverage", "designExecutionValidation", "eventStateDesign", "requiredEventTrace",
                "directionAdjustments", "spatialImplementation", "previsValidationSkips", "modelCallTrace", "previsFallback",
                "executionPreparation", "eventReferenceRecovery", "laterSourcePlacements", "sceneSupportPlacements",
                "sceneInformationPreservation",
            ) if key in data},
        }

    @router.post("/api/previs/design-inspector/{job_id}/render", status_code=202)
    async def render_inspected_design(job_id: str):
        if not re.fullmatch(UUID, job_id):
            raise HTTPException(404, "설계 작업을 찾을 수 없습니다.")
        snapshot = service.store.get(job_id, after=2**63 - 1)
        if not snapshot or not snapshot["data"].get("designInspection"):
            raise HTTPException(404, "설계 작업을 찾을 수 없습니다.")
        design = snapshot["data"]
        if snapshot["state"] != "completed" or not design.get("inspectionExecutionPrepared") or not design.get("preparedExecution"):
            raise HTTPException(409, "설계가 완료된 뒤 렌더링하세요.")
        try:
            job, session, history = service.store.create(
                design["request"], design.get("sessionId"), design["duration"], design["aspect"], new_scene=True,
                work_settings=design.get("workSettings"), scenario_titles=design.get("scenarioTitles"),
            )
        except ValueError as error:
            raise HTTPException(409, str(error)) from None
        inherited_fields = (
            "scenarioDirection", "scenarioSourceCards", "sceneDesign", "sceneDirection", "rawSceneDirection",
            "preparedExecution", "previsMode", "previsExecution", "sceneAdapter", "sceneState", "serverSceneCorrection",
            "previsCharacterAssets", "previsAssetBindings", "executionStructure", "executionAgentEnabled",
            "spatialImplementation", "spatialNormalizedDesign", "spatialExecutionPlan", "spatialDesignForExecution",
            "designCoverage", "eventStateDesign", "requiredEventTrace", "requiredActionTrace", "sourceRequiredEvents",
            "chatModel", "initialDesignModel", "repairModel", "previsPartialExecution", "scopedExecutionQuality",
            "validationWarningsOnly", "objectRegistry", "previsPursuitGroups", "previsControlHolds", "previsDisplayChanges",
            "previsValidationSkips", "previsFallback", "sceneVersion", "timingMode", ACCOUNT_DB_FIELD,
            "sceneSupportPlacements", "eventReferenceRecovery", "sceneInformationPreservation",
        )
        job.update({key: design[key] for key in inherited_fields if key in design})
        job.update(sessionId=session, scenePrompt=design["scenePrompt"], inspectionRenderSource=job_id,
                   requestId=uuid4().hex, usageLogEnabled=False)
        pipeline_logger.info("[요청 %s] [작업 %s] 확인한 프리비즈 설계 렌더링 접수 · 설계 작업 %s",
                             job['requestId'], job["id"], job_id)
        service.store.checkpoint(job)
        task = asyncio.create_task(service.execute(job, history))
        tracker = getattr(service.store, "track_execution", None)
        if tracker is not None:
            tracker(job["id"], task)
        service.tasks.add(task)
        task.add_done_callback(service.tasks.discard)
        return _submission_response(job, session)

    @router.get("/api/sessions/{session_id}/versions")
    async def scene_versions(session_id: str):
        if not re.fullmatch(UUID, session_id):
            raise HTTPException(400, detail="세션 ID 형식이 올바르지 않습니다.")
        return {"versions": service.store.versions(session_id)}

    @router.get('/api/jobs/{job_id}/revision-context')
    async def revision_context(job_id: str):
        from ..scene.scene_revision import resolve_revision_baseline
        try:
            baseline=resolve_revision_baseline(service,job_id)
        except ValueError as error:
            raise HTTPException(409,detail=str(error)) from None
        return {'sourceJobId':baseline['id'], 'job_id':_production_job_id(baseline, baseline['id']),
                'sessionId':baseline.get('sessionId'),
                'sceneId':baseline.get('sceneId'), 'version':baseline.get('version'),
                'scenePrompt':baseline.get('scenePrompt'), 'scenarioTitles':baseline.get('scenarioTitles'),
                'duration':baseline.get('duration'), 'aspect':baseline.get('aspect'),
                'previsMode':baseline.get('previsMode') or 'declarative'}

    @router.get("/api/jobs/{job_id}/source")
    async def version_source(job_id: str):
        data = service.store.get(job_id)
        if data is None:
            raise HTTPException(404, detail="작업을 찾을 수 없습니다.")
        job = data["data"]
        return {
            key: job.get(key)
            for key in (
                "sceneId",
                "version",
                "baseVersion",
                "request",
                "previsMode", "previsExecution", "executionStructure", "requiredActionTrace", "modelCallTrace",
                "spatialRawDesign", "spatialRouteReferences", "spatialReferenceSkips", "previsValidationSkips", "executionFailure", "spatialEnvironmentIdBindings", "spatialNormalizedDesign", "spatialDesignIssues", "spatialExecutionError",
                "spatialQualityWarnings", "spatialShotDesign", "spatialArrivalMarkers",
                "spatialPartialExecution", "spatialImplementation", "spatialCapabilityReview",
                "spatialBackgroundImages",
                "scenePrompt",
                "plan",
                "sceneDesign",
                "sceneState",
                "sceneAdapter",
                "sceneAdapterCompletion",
                "sceneDirection",
                "directionAdjustments",
                "rawSceneDirection",
                "rawSceneModelResponse",
                "normalizedSceneDirection",
                "normalizationChanges",
                "objectRegistry",
                "objectRegistryValidation",
                "canonicalSceneStatus",
                "intentQuality",
                "generationOutcome",
                "completionStatus",
                "requestCompliance",
                "previsVisualDelegations",
                "pipeline",
                "designValidation",
                "designCoverage",
                "requiredEventTrace",
                "eventStateDesign",
                "requiredLocomotion",
                "previsRegeneration",
                "executionPreflight",
                "sceneRenderGate",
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

    @router.get("/api/jobs/{job_id}")
    async def job(job_id: str, request: Request, after: int = -1,
                  complete_only: bool = Query(True, alias="completeOnly"),
                  wait_seconds: float = Query(25, alias="waitSeconds", ge=0, le=25),
                  include_preview: bool = Query(False, alias="includePreview")):
        deadline = time.monotonic() + wait_seconds
        cursor = after
        while True:
            data = service.store.get(job_id, cursor)
            if data is None:
                record=service.usage_history.get(job_id)
                archived = _archived_submission(service, record, reuse_only=False)
                if archived:
                    value={'message':'보관된 프리비즈 MP4를 불러왔습니다.',
                           'media':archived['media'],'sceneId':archived['sceneId'],'version':archived['version'],
                           'baseVersion':archived['baseVersion'],
                           'completionStatus':record.get('completionStatus'),
                           'requestCompliance':record.get('requestCompliance'),
                           'previsModelHandoff':record.get('previsModelHandoff', False),
                           'previsFallbackMode':(record.get('previsFallback') or {}).get('mode')}
                    if value['previsFallbackMode'] == 'minimal':
                        value['completionStatus'] = 'incomplete'
                    event={'sequence':0,'type':'complete','value':value,
                           'time':datetime.fromtimestamp(record['createdAt'],KST).isoformat()}
                    return {'state':'completed','job_id':archived['job_id'],
                            'events':[event] if complete_only or after<0 else [],
                            'ai_usage':service.usage_history.usage(job_id),'previsDiagnostics':{}}
                if record:
                    state = record.get('state')
                    if state == 'running' and record['createdAt'] < getattr(service, 'started_at', 0):
                        message = '서버가 재시작되어 프리비즈 작업이 중단됐습니다. 이 클립의 프리비즈를 다시 생성하세요.'
                    elif state == 'failed':
                        message = '프리비즈 작업이 실패했습니다. 저장된 작업 이력을 확인하세요.'
                    elif state == 'completed':
                        message = '저장된 프리비즈 파일을 찾을 수 없거나 보관 기간이 지났습니다.'
                    else:
                        message = None
                    if message:
                        event = {'sequence': 0, 'type': 'error', 'value': {'message': message},
                                 'time': datetime.fromtimestamp(record['createdAt'], KST).isoformat()}
                        return {'state': 'expired' if state == 'completed' else 'failed',
                                'job_id': _production_job_id(record, job_id),
                                'events': [event] if complete_only or after < 0 else [],
                                'ai_usage': service.usage_history.usage(job_id), 'previsDiagnostics': {}}
                raise HTTPException(404, detail="작업을 찾을 수 없습니다.")
            if complete_only and include_preview and data['state'] == 'running':
                previews = [event for event in data['events'] if event['type'] == 'previs_preview']
                if previews:
                    return {'state': 'running', 'job_id': _production_job_id(data['data'], job_id),
                            'events': previews}
            if not complete_only or data['state'] != 'running':
                if complete_only:
                    # Return the final output and complete usage, never progress snapshots.
                    data = service.store.get(job_id, -1)
                events = data['events']
                visible = ({'complete'} if data['state'] == 'completed' else {'error','complete'})
                return {"state":data['state'], "job_id":_production_job_id(data['data'], job_id),
                        "events":[event for event in events if not complete_only or event['type'] in visible],
                        "ai_usage":[event['value'] for event in events if event['type'] == 'ai_usage'],
                        "previsDiagnostics": build_previs_diagnostics(data.get('data') or {})}
            if time.monotonic() >= deadline or await request.is_disconnected():
                return Response(status_code=204, headers={"Retry-After":"1", "Cache-Control":"no-store"})
            cursor = max((event['sequence'] for event in data['events']), default=cursor)
            await asyncio.sleep(min(0.5, max(0, deadline - time.monotonic())))

    @router.get("/api/recovered")
    async def recovered():
        results = []
        directory = runtime_base(service.root) / "runtime/recovered"
        for file in sorted(directory.glob("*.json")):
            if not re.fullmatch(UUID, file.stem):
                continue
            try:
                data = json.loads(file.read_text(encoding="utf-8-sig"))
            except (ValueError, OSError):
                continue
            media = []
            for ext, kind in (("mp4", "video/mp4"), ("blend", "application/x-blender")):
                path = directory / (file.stem + "." + ext)
                if path.is_symlink():
                    continue
                try:
                    asset = service.archive.track(
                        "recovered-" + file.stem + "-" + ext, path, created=path.stat().st_mtime
                    )
                    service.archive.path(asset["key"])
                except (MediaExpired, FileNotFoundError):
                    continue
                media.append(
                    {
                        "name": "previs." + ext,
                        "mediaType": kind,
                        "url": "/api/recovered/" + file.stem + "." + ext,
                        "expiresAt": asset["expiresAt"],
                        **(
                            {
                                "videoSource": {"recoveredId": file.stem},
                                "wanSource": {"recoveredId": file.stem},
                            }
                            if ext == "mp4"
                            else {}
                        ),
                    }
                )
                if ext == "mp4":
                    media[-1]["scenePrompt"] = (
                        data.get("scenePrompt", "")
                        if isinstance(data.get("scenePrompt", ""), str)
                        else ""
                    )
                    media[-1]["sourceDuration"] = data.get("durationSeconds", 5)
            if media:
                results.append(
                    {
                        "message": f"복구된 프리비즈가 준비되었습니다. {data.get('durationSeconds', '')}초 · {data.get('fps', 24)}fps",
                        "media": media,
                    }
                )
        return {"results": results}

    @router.get("/api/recovered/{filename}")
    async def recovered_file(filename: str, download: bool = False):
        if not re.fullmatch(UUID + r"\.(mp4|blend)", filename):
            raise HTTPException(404, detail="결과물이 없습니다.")
        file = runtime_base(service.root) / "runtime/recovered" / filename
        key = "recovered-" + filename.rsplit(".", 1)[0] + "-" + file.suffix[1:]
        record = service.archive.record(key)
        if record and is_expired(record["expiresAt"]):
            raise HTTPException(410, detail=str(MediaExpired()))
        if not file.is_file() or file.is_symlink():
            raise HTTPException(404, detail="결과물이 없습니다.")
        asset = service.archive.track(key, file, created=file.stat().st_mtime)
        try:
            file = service.archive.path(asset["key"])
        except MediaExpired as error:
            raise HTTPException(410, detail=str(error)) from None
        return FileResponse(
            file,
            media_type="video/mp4" if file.suffix == ".mp4" else "application/x-blender",
            filename=f"previs-{Path(filename).stem}{file.suffix}",
            content_disposition_type="attachment" if download else "inline",
            headers={"cache-control": "no-store"},
        )

    @router.get("/api/jobs/{job_id}/blender-script")
    async def blender_script(job_id: str):
        job = service.store.get(job_id)
        script = ((job or {}).get("data") or {}).get("blenderScript") or {}
        if not isinstance(script.get("code"), str) or job["state"] != "completed":
            raise HTTPException(404, detail="완료된 Blender 설계 코드가 없습니다.")
        return Response(script["code"], media_type="text/x-python", headers={
            "Content-Disposition": 'attachment; filename="previs.py"',
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
        })

    @router.get("/api/jobs/{job_id}/media/{index}")
    async def media(job_id: str, index: int, request: Request, download: bool = False):
        job = service.store.get(job_id)
        if job is None:
            try:
                archived = service.archive.previs(job_id, index)
            except MediaExpired as error:
                raise HTTPException(410, detail=str(error)) from None
            except FileNotFoundError:
                raise HTTPException(404, detail="저장된 결과 파일이 없습니다.") from None
            except ArchiveError as error:
                raise HTTPException(502, detail=str(error)) from None
            return FileResponse(
                archived["path"],
                media_type="video/mp4",
                filename=f"previs-{job_id}-{index}.mp4",
                content_disposition_type="attachment" if download else "inline",
                headers={"cache-control": "no-store"},
            )
        if index < 0 or index >= len(job["data"]["media"]):
            raise HTTPException(404, detail="결과물이 없습니다.")
        item = job["data"]["media"][index]
        try:
            if "archive" not in item:
                # Older jobs can be archived on first access, within their
                # original retention window. Reading never resets the clock.
                from datetime import datetime

                completed = next(
                    (
                        event["time"]
                        for event in reversed(job["events"])
                        if event["type"] == "complete"
                    ),
                    None,
                )
                created = datetime.fromisoformat(completed).timestamp() if completed else 0
                item = await service.archive.save(job_id, index, item, created=created)
                service.store.replace_media(job_id, index, item)
            path = service.archive.path(item["archive"]["key"])
        except MediaExpired as error:
            raise HTTPException(410, detail=str(error)) from None
        except FileNotFoundError:
            raise HTTPException(404, detail="저장된 결과 파일이 없습니다.") from None
        except ArchiveError as error:
            raise HTTPException(502, detail=str(error)) from None
        extension = ".mp4" if item["mediaType"] == "video/mp4" else ".blend"
        return FileResponse(
            path,
            media_type=item["mediaType"],
            filename=f"previs-{job_id}-{index}{extension}",
            content_disposition_type="attachment" if download else "inline",
            headers={"cache-control": "no-store"},
        )

    def inspector_render_job(job_id):
        snapshot = service.store.get(job_id) if re.fullmatch(UUID, job_id) else None
        if not snapshot or not snapshot["data"].get("inspectionRenderSource"):
            raise HTTPException(404, "Inspector 렌더링 작업을 찾을 수 없습니다.")
        return snapshot

    @router.get("/api/previs/design-inspector/rendered/{job_id}")
    def inspected_render_status(job_id: str):
        snapshot = inspector_render_job(job_id)
        return {"job_id": job_id, "state": snapshot["state"],
                "events": [event for event in snapshot["events"] if event['type'] in ('complete', 'error')]}

    @router.get("/api/previs/design-inspector/rendered/{job_id}/media/{index}")
    async def inspected_render_media(job_id: str, index: int, request: Request):
        inspector_render_job(job_id)
        return await media(job_id, index, request)

    return router
