"""Previs generation ordering and stable legacy pipeline entry points."""
import asyncio
import json
import time
import httpx
from copy import deepcopy
from ai_video.model_gateway.routing import FALLBACK_MODEL, model_provider
from ..integrations.model_client import request_openai
from ..policy.work_settings import shortform_text_model
from ..service.pipeline_log import log_message
from ..policy.prompt_filter import PROMPT_FILTER_FORMATS, apply_presentation_rules, filter_user_prompts, guard_model_request
from .policy import DESIGN_ATTEMPT_LIMIT, DESIGN_REPAIR_STAGE, PARTIAL_REPAIR_STAGE, PLAN_INSTRUCTIONS, INITIAL_DESIGN_STAGE, PREFLIGHT_REPAIR_STAGE, RUNTIME_CORRECTION_LIMIT
from .code_proposal import STAGE as SHARED_FIX_STAGE, propose_shared_fix
from .hybrid_motion import STAGE as HYBRID_MOTION_STAGE
from .planning import plan_scene, _record_validation_warning, reject_invalid_object_links, SceneObjectLinkError
from .rendering import RENDERABLE_SCENE_GATE_STATES, finalize_current_previs
from ..scene.scene_recovery import fallback_previs_scene
from ..integrations.remote_tools import operation_recovery_needed
from .execution import run_scene, SceneDesignError, SceneQualityGateError, execution_validation_issues, record_previs_validation_skip
from .projects import ExternalPrevisError, invoke, ensure_project
from .spatial_coverage import COVERAGE_REPAIR_STAGE
from .jobs import execute_job
from ..storage.media_archive import ArchiveError
from .quality_control import REPAIR_LIMIT, REPAIR_STAGE
from ..blender_previs.generation import MODE as DIRECT_BLENDER
from ..blender_previs.execution import execute_direct_previs
from .policy import DESIGN_REGENERATION_LIMIT, OBJECT_LINK_REGENERATION_LIMIT, GEMMA_JSON_MODE
from ..scene.scene_contract import SceneValidationError


def _rejected_candidate_summary(error):
    def labels(row, keys):
        return ', '.join(f'{key}={log_message(row[key])[:80]}' for key in keys
                         if row.get(key) not in (None, '', []))

    reasons = []
    for row in error.issues[:4]:
        identity = labels(row, ('path', 'kind', 'objectId', 'subject', 'target', 'channel',
                                'actions', 'missingCards', 'observedCards', 'maximumAngle', 'measuredSamples'))
        message = log_message(row.get('message') or row.get('reason') or row.get('status') or '검증 불일치')
        details = row.get('details')
        samples = (details.get('issues') or []) if isinstance(details, dict) else []
        nested = '; '.join(labels(item, ('kind', 'reason', 'subject', 'target', 'time', 'status'))
                           for item in samples[:2] if isinstance(item, dict))
        reasons.append(' · '.join(part for part in (identity, message, nested) if part))
    if len(error.issues) > 4:
        reasons.append(f'외 {len(error.issues) - 4}건')
    return ' | '.join(reasons) or log_message(error)


async def _build_with_regeneration(request, client, job, history, emit, *, warnings_only=False):
    original = deepcopy(job)
    attempts = []
    max_regenerations = (OBJECT_LINK_REGENERATION_LIMIT if warnings_only
                         else max(DESIGN_REGENERATION_LIMIT, OBJECT_LINK_REGENERATION_LIMIT))
    for attempt in range(1, max_regenerations + 2):
        job['previsRegeneration'] = {'attempt': attempt, 'maxRegenerations': max_regenerations,
                                     'rejectedAttempts': attempts}
        try:
            if warnings_only:
                return await _build_scene_attempt(request, client, job, history, emit)
            design = await plan_scene(request, job, history, emit)
            operations_before = len(job.get('codeOperations', []))
            try:
                output = await run_scene(client, job, design, history, emit, correction_request=request, review_request=request)
            except (RuntimeError, TimeoutError, ConnectionError, httpx.HTTPError) as error:
                if len(job.get('codeOperations', [])) != operations_before or not operation_recovery_needed(error):
                    raise
                emit('log', '[previs-recovery] 원격 실행 접수 전 연결 재개')
                output = await run_scene(client, job, job.get('sceneDesign') or design, history, emit,
                                         correction_request=request, review_request=request, resume_prepared='preparedExecution' in job)
            has_rendered_video = any(item.get('mediaType') == 'video/mp4' for item in (output.get('media') or ()))
            if output.get('completionStatus') == 'incomplete' and not (
                has_rendered_video and (job.get('validationWarningsOnly') or output.get('previsModelHandoff'))
            ):
                raise SceneDesignError('프리비즈 결과가 불완전합니다.',
                                       (output.get('requestCompliance') or {}).get('issues'),
                                       stage='render_result')
            return output
        except (SceneDesignError, SceneValidationError) as error:
            object_link_error = isinstance(error, SceneObjectLinkError)
            if warnings_only and not object_link_error:
                raise
            limit = OBJECT_LINK_REGENERATION_LIMIT if object_link_error else DESIGN_REGENERATION_LIMIT
            stage = getattr(error, 'stage', 'scene_design')
            model = job.get('initialDesignModel') or job.get('initialDesignRequestedModel') or job.get('chatModel')
            attempts.append({'attempt': attempt, 'stage': stage, 'model': model, 'issues': deepcopy(error.issues),
                             'designValidation': deepcopy(job.get('designValidation', [])),
                             'projectId': job.get('sceneProjectId'),
                             **({'reason': 'object_link_validation'} if object_link_error else {})})
            emit('checkpoint', None)
            summary = _rejected_candidate_summary(error)
            context = f'{attempt}/{limit + 1}차 · 단계={stage} · 모델={log_message(model or "-")}'
            if attempt > limit:
                outcome = '후보 거부 · 재생성 비활성' if limit == 0 else '최종 후보 거부'
                emit('log', f'[previs-regeneration] {outcome} · {context} · 원인 {len(error.issues)}건 · {summary}')
                raise RuntimeError('프리비즈가 연출 검증을 통과하지 못했습니다. ' + summary) from error
            operations = job.get('codeOperations', [])
            if (any(row.get('status') not in ('succeeded', 'failed') for row in operations)
                    or (job.get('projectCreation') or {}).get('state') in ('submitted', 'unconfirmed')):
                emit('log', f'[previs-regeneration] 원격 작업 상태 미확정 · 후보 폐기 보류 · {context} · 원인 {len(error.issues)}건 · {summary}')
                raise
            # The compiler rebuilds a settled project without reusing its design.
            remote = {key: job[key] for key in ('sceneProjectId', 'remoteProjects', 'projectCreation', 'codeOperations')
                      if key in job}
            job.clear()
            job.update(deepcopy(original), **remote)
            emit('log', f'[previs-regeneration] 기존 후보 폐기 · {context} · 원인 {len(error.issues)}건 · {summary} · 원래 요청으로 장면 재생성')


async def build_scene(request, client, job, history, emit):
    job['previsPartialExecution'] = True
    return await _build_scene_attempt(request, client, job, history, emit)


async def _build_scene_attempt(request, client, job, history, emit):
    budget = job.setdefault('runtimeCorrectionBudget', {'used': 0, 'limit': RUNTIME_CORRECTION_LIMIT})
    budget['limit'] = RUNTIME_CORRECTION_LIMIT
    recoverable=(ValueError,TypeError,KeyError,AttributeError,RuntimeError,TimeoutError,ConnectionError,httpx.HTTPError)
    def record(error,stage):
        _record_validation_warning(job,{'issues':[{'path':stage,'message':str(error),
            'errorType':type(error).__name__,'status':'unverified'}]},stage)
        emit('checkpoint',None)
    try:
        design = await plan_scene(request, job, history, emit)
    except SceneObjectLinkError as error:
        _record_validation_warning(job, {'issues': error.issues}, 'subject_handoff')
        record_previs_validation_skip(job, 'object_registration', error.issues, emit)
        if not job.get('previsPartialExecution'):
            raise
        design = fallback_previs_scene(job)
        emit('log', '[previs-validation] 객체 검증 미확정 · 최소 장면으로 렌더링 · 원문 연출은 영상에 위임')
    except recoverable as error:
        # A provider refusal is not a faulty execution contract to work around.
        response=job.get('rawSceneModelResponse') or {}
        if any(p.get('type')=='refusal' for o in response.get('output',[]) for p in o.get('content',[])):
            raise
        if not job.get('previsPartialExecution') and isinstance(error, SceneValidationError) and any(
                row.get('kind') == 'cast_capacity' for row in error.issues):
            record(error, 'planning')
            raise
        record(error,'planning')
        if not job.get('previsPartialExecution') or not isinstance(error, (SceneValidationError, SceneDesignError, ValueError, KeyError, TypeError, AttributeError)):
            raise
        record_previs_validation_skip(job, 'planning', getattr(error, 'issues', None) or [{'message': str(error)}], emit)
        design=fallback_previs_scene(job)
        emit('log',f"[previs-fallback] 설계 오류 기록 · 대체 방식={job['previsFallback']['mode']} · 추가 AI 호출 없음")
    resumed_before_submission = False
    prepared = False
    while True:
        before=len(job.get('codeOperations',[]))
        try:
            return await run_scene(client, job, design, history, emit, correction_request=request,
                                   **({'review_request': request} if request is not None else {}),
                                   resume_prepared=prepared)
        except (SceneQualityGateError, SceneObjectLinkError, ExternalPrevisError):
            raise
        except recoverable as error:
            if isinstance(error, SceneValidationError):
                reject_invalid_object_links(job, error.issues, 'execution_preparation')
            operations=job.get('codeOperations',[])[before:]
            if not operations and operation_recovery_needed(error):
                if resumed_before_submission:
                    record(error,'execution')
                    raise
                resumed_before_submission = True
                design = job.get('sceneDesign') or design
                prepared = 'preparedExecution' in job
                emit('log', '[previs-recovery] 연결 복구 후 직전 설계로 진행 · AI 재설계 없음')
                continue
            record(error,'execution')
            if any(op.get('status') not in ('succeeded','failed') for op in operations):
                # The operation may still be mutating/rendering remotely.
                raise
            if operations and operations[-1].get('status')=='succeeded':
                if (job.get('sceneRenderGate') or {}).get('status') not in RENDERABLE_SCENE_GATE_STATES:
                    emit('log','[previs-quality] 핵심 검증 결과 미확정 · MP4 렌더링 보류')
                    raise
                emit('log','[previs-fallback] 구성 완료 장면의 렌더링 상태 재확인')
                try:
                    return await finalize_current_previs(client,job,history,emit)
                except recoverable as final_error:
                    record(final_error,'finalization')
                    raise
            if (not job.get('previsPartialExecution') or job.get('previsFallback', {}).get('mode') == 'minimal'
                    or operations and not isinstance(error, SceneDesignError)
                    or not isinstance(error, (SceneDesignError, ValueError, TypeError, KeyError, AttributeError))):
                # Bounded recovery, no repeated or placeholder rebuilding on the same fault.
                raise
            if (job.get('projectCreation') or {}).get('state') in ('submitted','unconfirmed'):
                raise
            record_previs_validation_skip(job, 'execution_preparation',
                                         getattr(error, 'issues', None) or [{'message': str(error)}], emit)
            design=fallback_previs_scene(job,prefer_existing=False)
            prepared = False
            emit('log','[previs-fallback] 실행 오류 기록 · 최소 구성으로 대체 후 렌더링 계속 · 대체 최대 1회')

INITIAL_DESIGN_TIMEOUT = 110
INITIAL_GEMMA_ATTEMPT_TIMEOUT = 90
INITIAL_GEMMA_MAX_ATTEMPTS = 2


async def _request_gemma_design(http, api_key, path, body, emit, *, usage_sink, job_id, session_id):
    for attempt in range(1, INITIAL_GEMMA_MAX_ATTEMPTS + 1):
        emit('log', f'[previs-design] Gemma 최초 설계 시도 {attempt}/{INITIAL_GEMMA_MAX_ATTEMPTS} '
                    f'· 시간 한도 {INITIAL_GEMMA_ATTEMPT_TIMEOUT}초')
        try:
            response = await request_openai(
                http, api_key, path, body, emit, stage_label=INITIAL_DESIGN_STAGE,
                usage_sink=usage_sink, job_id=job_id, session_id=session_id,
                shortform=False, allow_fallback=False, max_attempts=1,
                gemma_attempt_timeout=INITIAL_GEMMA_ATTEMPT_TIMEOUT,
            )
        except RuntimeError as error:
            if not isinstance(error.__cause__, httpx.TimeoutException) or attempt == INITIAL_GEMMA_MAX_ATTEMPTS:
                raise
            emit('log', f'[previs-design] Gemma {attempt}차 시간 초과 '
                        f'({type(error.__cause__).__name__}) · 동일 모델 재시도')
        else:
            return response, attempt


async def _request_design_alternative(model, http, api_key, path, body, emit, *, usage_sink, job_id, session_id):
    fallback_body = {**body, 'model': model}
    if (response_format := body.get('text', {}).get('format', {})).get('type') == 'json_schema':
        # The compact contract permits optional fields. Python still validates the result.
        fallback_body['text'] = {**body['text'], 'format': {**response_format, 'strict': False}}
    async with asyncio.timeout(INITIAL_DESIGN_TIMEOUT):
        return await request_openai(
            http, api_key, path, fallback_body, emit, stage_label=INITIAL_DESIGN_STAGE,
            usage_sink=usage_sink, job_id=job_id, session_id=session_id,
            shortform=False, allow_fallback=False, max_attempts=1,
        )


def _design_hit_output_limit(response):
    return (
        response.get('status') == 'incomplete'
        and (response.get('incomplete_details') or {}).get('reason') in ('length', 'max_output_tokens')
        and not any(part.get('type') == 'refusal' for item in response.get('output') or ()
                    for part in item.get('content') or ())
    )


def _recover_compact_design(response, schema, emit):
    if 'eventStates' not in schema.get('properties', {}) or 'flow' in schema.get('required', ()):
        return False
    from .spatial_phases import extract_compact_event_response

    normalization = {}
    try:
        extract_compact_event_response(response, schema, normalization, lambda *_: None)
    except ValueError:
        details = normalization.get('spatialDesignOutputLimit', {})
        emit('log', '[previs-design] 출력 JSON 복구 불가 '
                    f"· 끝 공백 {details.get('trailingWhitespaceCharacters', 0)}자 "
                    f"· 검증 불일치 경로 {details.get('invalidFields', [])}")
        return False
    return True


async def _recover_truncated_design(response, http, api_key, path, body, emit, *,
                                    usage_sink, fallback_usage_sink, job_id, session_id, attempts_used):
    if not _design_hit_output_limit(response):
        return response
    schema = body.get('text', {}).get('format', {}).get('schema', {})
    if _recover_compact_design(response, schema, emit):
        return response
    text = response.get('output_text') or ''
    if attempts_used < INITIAL_GEMMA_MAX_ATTEMPTS and isinstance(text, str):
        trailing = len(text) - len(text.rstrip())
        if trailing >= 2048 and trailing * 2 >= len(text):
            emit('log', f'[previs-design] 미완성 JSON 뒤 공백 반복 · {trailing}자 · 동일 Gemma 1회 재시도')
            retry = {**body, 'max_output_tokens': min(body.get('max_output_tokens') or 8192, 8192)}
            try:
                repeated = await request_openai(
                    http, api_key, path, retry, emit, stage_label=INITIAL_DESIGN_STAGE,
                    usage_sink=usage_sink, job_id=job_id, session_id=session_id,
                    shortform=False, allow_fallback=False, max_attempts=1,
                    gemma_attempt_timeout=INITIAL_GEMMA_ATTEMPT_TIMEOUT)
            except (TimeoutError, RuntimeError, httpx.TransportError) as error:
                emit('log', f'[previs-design] 동일 Gemma 재시도 실패 · {type(error).__name__}')
            else:
                if not _design_hit_output_limit(repeated) or _recover_compact_design(repeated, schema, emit):
                    return repeated
                emit('log', '[previs-design] 동일 Gemma 재시도도 출력 상한에 도달 · Luna로 전환')
    emit('log', f'[previs-design] Gemma 최초 설계 출력 상한 · {FALLBACK_MODEL}로 원문 재설계 1회 '
                f'· 별도 시간 한도 {INITIAL_DESIGN_TIMEOUT}초')
    try:
        return await _request_design_alternative(FALLBACK_MODEL, http, api_key, path, body, emit,
                                                usage_sink=fallback_usage_sink, job_id=job_id, session_id=session_id)
    except (TimeoutError, httpx.TransportError) as error:
        emit('log', f'[previs-design] 최초 설계 출력 상한 복구 실패 · {type(error).__name__}')
        return response

async def run(agent, job, history, emit):
    started = time.monotonic()
    if job.get('inspectionRenderSource'):
        from .projects import DeferredPrevisConnection
        return await run_scene(DeferredPrevisConnection(agent), job, job['sceneDesign'],
                               history, emit, resume_prepared=True)
    direct_script = job.get('previsMode') == DIRECT_BLENDER
    gemma_json = job.get('previsMode') == GEMMA_JSON_MODE
    spatial = job.get('previsExecution') == 'spatial_v1'
    supplied_spatial = spatial and job.get('spatialLayout') is not None
    deferred_remote = spatial and not supplied_spatial and not direct_script
    if not deferred_remote:
        await agent._connect(job, emit)
    model = shortform_text_model()
    job.update(chatModel=model, initialDesignRequestedModel=model, repairModel=model)
    if job.get('workSettings'):
        job['workSettings'] = {**job['workSettings'], 'model': model}
    job['designBudget'] = {'used': 0, 'limit': DESIGN_ATTEMPT_LIMIT}
    # Keep the current scene pipeline and record quality findings without blocking the render.
    repair_budget = None
    job['previsPartialExecution'] = True
    if not direct_script and not supplied_spatial:
        job['regenerateIncomplete'] = True
        job['validationWarningsOnly'] = True
        job['scopedExecutionQuality'] = True
        repair_budget = job.setdefault('aiRepairBudget', {'used': 0, 'limit': REPAIR_LIMIT, 'attempts': []})
        repair_budget['limit'] = REPAIR_LIMIT
    async with httpx.AsyncClient(timeout=httpx.Timeout(180, connect=15), transport=agent.transport,
                                 follow_redirects=False) as http:
        async def request(path, body, *, stage_label=None):
            response_format = body.get('text', {}).get('format', {}).get('name')
            admission = path == 'responses' and response_format in PROMPT_FILTER_FORMATS
            if path == 'responses':
                body = {**body, 'model': model}
            execution_review = stage_label in ('프리비즈 실행 전 AI 검증', '프리비즈 요청·영상 일치 검증')
            repair_stage = stage_label in (
                REPAIR_STAGE, PARTIAL_REPAIR_STAGE, DESIGN_REPAIR_STAGE, PREFLIGHT_REPAIR_STAGE, HYBRID_MOTION_STAGE,
                '프리비즈 손 점유 설계 보정', '프리비즈 자세 지지 보정', COVERAGE_REPAIR_STAGE,
            )
            if repair_stage and repair_budget is not None:
                job['aiRepairBudget'] = repair_budget
                if repair_budget['used'] >= REPAIR_LIMIT:
                    raise RuntimeError('작업당 AI 설계 보정 한도 2회 도달')
                repair_budget['used'] += 1
                repair_budget['attempts'].append({'stage': stage_label, 'model': body['model']})
                emit('log', f"[previs-feedback] AI 보정 {repair_budget['used']}/{REPAIR_LIMIT}회 · {stage_label}")
                emit('checkpoint', None)
            repair_record = {
                PARTIAL_REPAIR_STAGE: 'sceneAdapterCompletion',
                DESIGN_REPAIR_STAGE: 'runtimeRepairDesignBudget',
                '프리비즈 손 점유 설계 보정': 'ownershipDesignRepair',
                '프리비즈 자세 지지 보정': 'postureSupportRepairs',
                PREFLIGHT_REPAIR_STAGE: 'executionPreflight',
            }.get(stage_label)
            if response_format == 'previs_output_review':
                stage_label = '프리비즈 요청·영상 일치 검증'
            if not admission:
                body = apply_presentation_rules(path, body, job.get('promptFilter', {}).get('generationRules', ''))
            record = job.get(repair_record) if repair_record else None
            if stage_label == PREFLIGHT_REPAIR_STAGE:
                record = (record or {}).get('repair')
            elif repair_record == 'postureSupportRepairs':
                record = (record or {}).get('measured') or (record or {}).get('design')
            if record is not None:
                record['request'] = guard_model_request(path, body)

            def record_usage(row, *, fallback=False):
                if record is not None:
                    record.setdefault('usageAttempts', []).append(row)
                if not admission:
                    call = {key: row.get(key) for key in ('provider', 'model', 'call_status', 'error_code', 'latency_ms')}
                    requested = body.get('model')
                    call.update(requestedModel=requested, stage=stage_label,
                                timeout=call['error_code'] in ('ReadTimeout', 'ConnectTimeout', 'TimeoutError'),
                                fallback=fallback)
                    job.setdefault('modelCallTrace', []).append(call)
                    reason = call['error_code']
                    emit('log', f"[previs-model] {stage_label} · 요청={requested} · 응답={call['model']} · 상태={call['call_status']} · 사유={reason} · {call['latency_ms']}ms")
                emit('ai_usage', row)

            traced = stage_label in (PREFLIGHT_REPAIR_STAGE, DESIGN_REPAIR_STAGE, HYBRID_MOTION_STAGE, SHARED_FIX_STAGE)
            if traced:
                emit('log', f"[previs-feedback] 게이트웨이 호출 · {stage_label} · 요청 모델={body.get('model')}"
                     f" · 최초 설계 모델={job.get('initialDesignRequestedModel')}")
            initial_design = stage_label == INITIAL_DESIGN_STAGE
            gemma_initial = initial_design and model_provider(body.get('model')) == 'gemma'
            timeout = None
            if gemma_initial:
                schema = body.get('text', {}).get('format', {}).get('schema', {})
                schema_bytes = len(json.dumps(schema, ensure_ascii=False).encode('utf-8'))
                emit('log', f'[previs-design] 최초 설계 시간 한도 · Gemma 호출당 {INITIAL_GEMMA_ATTEMPT_TIMEOUT}초 '
                            f'· 최대 {INITIAL_GEMMA_MAX_ATTEMPTS}회 · 응답 스키마 {schema_bytes}바이트')
            elif initial_design:
                previous_design_wait = (job.get('pipelineTiming') or {}).get('initial_design_total', 0)
                timeout = INITIAL_DESIGN_TIMEOUT - previous_design_wait
                if timeout <= 0:
                    raise RuntimeError('최초 설계 누적 대기 한도에 도달했습니다.')
            call_started = time.monotonic()
            inspect_initial = initial_design and job.get('designInspection')
            if inspect_initial and 'inspectionModelInput' not in job:
                job['inspectionModelInput'] = deepcopy(body)
                emit('checkpoint', None)
            try:
                async with asyncio.timeout(timeout):
                    try:
                        if gemma_initial:
                            response, attempts_used = await _request_gemma_design(
                                http, agent.api_key, path, body, emit, usage_sink=record_usage,
                                job_id=job['id'], session_id=job.get('sessionId'))
                        else:
                            response = await request_openai(
                                http, agent.api_key, path, body, emit, stage_label=stage_label,
                                usage_sink=record_usage, job_id=job['id'], session_id=job.get('sessionId'),
                                max_attempts=1 if spatial or initial_design or repair_stage or execution_review else 2)
                    except RuntimeError as error:
                        if not gemma_initial or not isinstance(error.__cause__, httpx.TransportError):
                            raise
                        reason = type(error.__cause__).__name__
                        failure = (f'Gemma 최초 설계 {INITIAL_GEMMA_MAX_ATTEMPTS}회 시간 초과'
                                   if isinstance(error.__cause__, httpx.TimeoutException)
                                   else 'Gemma 최초 설계 통신 실패')
                        emit('log', f'[previs-design] {failure} ({reason}) · {FALLBACK_MODEL} 전환 '
                                    f'· 별도 시간 한도 {INITIAL_DESIGN_TIMEOUT}초')
                        response = await _request_design_alternative(
                            FALLBACK_MODEL, http, agent.api_key, path, body, emit,
                            usage_sink=lambda row: record_usage(row, fallback=True),
                            job_id=job['id'], session_id=job.get('sessionId'),
                        )
                    else:
                        if inspect_initial and 'inspectionInitialResponse' not in job:
                            job['inspectionInitialResponse'] = deepcopy(response)
                            emit('checkpoint', None)
                        if gemma_initial:
                            response = await _recover_truncated_design(
                                response, http, agent.api_key, path, body, emit,
                                usage_sink=record_usage, fallback_usage_sink=lambda row: record_usage(row, fallback=True),
                                job_id=job['id'], session_id=job.get('sessionId'), attempts_used=attempts_used,
                            )
            except TimeoutError:
                if gemma_initial:
                    raise RuntimeError(f'{FALLBACK_MODEL} 프리비즈 대체 설계가 {INITIAL_DESIGN_TIMEOUT}초 내 완료되지 않았습니다.') from None
                if timeout is None:
                    raise
                raise RuntimeError(f'최초 설계 요청이 누적 {timeout}초 내 완료되지 않았습니다.') from None
            except Exception as error:
                if traced:
                    emit('log', f'[previs-feedback] 게이트웨이 호출 실패 · {stage_label} · {type(error).__name__}')
                raise
            finally:
                if initial_design:
                    timings = job.setdefault('pipelineTiming', {})
                    timings['initial_design_total'] = timings.get('initial_design_total', 0) + time.monotonic() - call_started
            if traced:
                emit('log', f"[previs-feedback] 게이트웨이 응답 수신 · {stage_label} · 모델={response.get('model') or '미표기'}"
                     f" · 상태={response.get('status') or '미표기'}")
            return response
        job['promptFilter'] = await filter_user_prompts(
            *(i['content'] for i in history if i.get('role') == 'user'), request=request,
            cached=job.get('promptFilter'),
            content_filter_enabled=job.get('promptFilter', {}).get('contentFilterEnabled', True))
        mode_label = 'AI 모델 직접 Blender 설계' if direct_script else 'JSON 설계'
        emit('log', f'[previs-mode] 설계 시작 · 방식={mode_label}')
        try:
            if direct_script or supplied_spatial:
                from ..blender_previs.generation import CodeRepairExhausted
                from .spatial_execution import run_spatial

                try:
                    if direct_script:
                        return await execute_direct_previs(request, agent.client, job, history, emit)
                    return await run_spatial(job, agent.client, request, history, emit)
                except (CodeRepairExhausted, ValueError) as error:
                    response = job.get('rawSceneModelResponse') or {}
                    if any(part.get('type') == 'refusal' for item in response.get('output', ())
                           for part in item.get('content', ())):
                        raise
                    record_previs_validation_skip(job, 'previs_implementation',
                                                  [{'message': str(error)}], emit)
                    design = fallback_previs_scene(job)
                    return await run_scene(agent.client, job, design, history, emit)
            from .full_space import FULL_SPACE_VERSION
            job['executionStructure'] = {'path': 'spatial_v1' if spatial else 'legacy',
                                         'version': FULL_SPACE_VERSION if spatial else 1, 'fallback': False}
            emit('log', f"[previs-mode] 실행 구조 {job['executionStructure']['path']} · "
                        f"버전 {job['executionStructure']['version']}")
            client = agent.client
            if deferred_remote:
                from .projects import DeferredPrevisConnection
                client = DeferredPrevisConnection(agent)
            job['executionStructure']['renderer'] = 'higgsfield'
            emit('log', '[previs-mode] 렌더러 · Higgsfield Blender')
            result = await build_scene(request, client, job, history, emit)
            archive = getattr(agent, 'archive', None)
            if archive is not None and any(item.get('mediaType') == 'video/mp4' for item in job.get('media', ())):
                from .previs_visual_review import review_previs

                preview_started = time.monotonic()
                index, item = next((i, m) for i, m in enumerate(job['media']) if m.get('mediaType') == 'video/mp4')
                try:
                    saved = await archive.save(job['id'], index, item)
                except (ArchiveError, OSError, httpx.HTTPError):
                    emit('log', '[previs-render] MP4 미리보기 저장 지연 · 결과 저장 단계에서 재시도')
                else:
                    job['media'][index] = saved
                    emit('checkpoint', None)
                    emit('previs_preview', {'url': f"/api/jobs/{job['id']}/media/{index}"})
                job.setdefault('pipelineTiming', {})['preview_storage'] = time.monotonic() - preview_started

                async def visual_request(path, body):
                    return await request(path, {**body, 'max_output_tokens': 2400},
                                         stage_label='프리비즈 요청·영상 일치 검증')

                review_started = time.monotonic()
                review = await review_previs(visual_request, model, archive, job, emit, reuse_render=True)
                job['pipelineTiming']['post_render_review'] = time.monotonic() - review_started
                result['previsVisualReview'] = {
                    key: review[key] for key in ('status', 'summary', 'checks', 'issues', 'errorType') if key in review
                }
                from .rendering import completion_result
                result.update(completion_result(job))
            if gemma_json:
                await propose_shared_fix(job, request, emit)
            return result
        finally:
            if repair_budget is not None:
                job['aiRepairBudget'] = repair_budget
            emit('log', f'[previs-timing] 설계·Python 실행 전체: {time.monotonic() - started:.2f}초')
