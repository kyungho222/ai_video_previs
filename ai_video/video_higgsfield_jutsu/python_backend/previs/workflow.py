"""Previs generation ordering and stable legacy pipeline entry points."""
import time
import httpx
from ai_video.model_gateway import available_models
from ..model_client import request_openai
from ..prompt_filter import apply_presentation_rules, filter_user_prompts, guard_model_request
from .policy import DEFAULT_REPAIR_MODEL, DESIGN_ATTEMPT_LIMIT, DESIGN_REPAIR_STAGE, PARTIAL_REPAIR_STAGE, PLAN_INSTRUCTIONS, DEFAULT_INITIAL_DESIGN_MODEL, INITIAL_DESIGN_STAGE, PREFLIGHT_REPAIR_STAGE, RUNTIME_CORRECTION_LIMIT
from .planning import plan_scene, _record_validation_warning
from .rendering import RENDERABLE_SCENE_GATE_STATES, finalize_current_previs
from ..scene_recovery import fallback_previs_scene
from ..remote_tools import operation_recovery_needed
from .execution import run_scene, SceneDesignError, SceneQualityGateError, execution_validation_issues
from .projects import invoke, ensure_project
from .jobs import execute_job

async def build_scene(request, client, job, history, emit):
    budget = job.setdefault('runtimeCorrectionBudget', {'used': 0, 'limit': RUNTIME_CORRECTION_LIMIT})
    budget['limit'] = RUNTIME_CORRECTION_LIMIT
    recoverable=(ValueError,TypeError,KeyError,AttributeError,RuntimeError,TimeoutError,ConnectionError,httpx.HTTPError)
    def record(error,stage):
        _record_validation_warning(job,{'issues':[{'path':stage,'message':str(error),
            'errorType':type(error).__name__,'status':'unverified'}]},stage)
        emit('checkpoint',None)
    try:
        design = await plan_scene(request, job, history, emit)
    except recoverable as error:
        # A provider refusal is not a faulty execution contract to work around.
        response=job.get('rawSceneModelResponse') or {}
        if any(p.get('type')=='refusal' for o in response.get('output',[]) for p in o.get('content',[])):
            raise
        record(error,'planning')
        design=fallback_previs_scene(job)
        emit('log','[previs-fallback] 설계 오류 기록 · 기존 장면 또는 최소 프리비즈로 계속 · 추가 AI 호출 없음')
    resumed_before_submission = False
    prepared = False
    while True:
        before=len(job.get('codeOperations',[]))
        try:
            return await run_scene(client, job, design, history, emit, correction_request=request,
                                   **({'review_request': request} if request is not None else {}),
                                   **({'prepared': True} if prepared else {}))
        except SceneQualityGateError:
            raise
        except recoverable as error:
            operations=job.get('codeOperations',[])[before:]
            if not operations and operation_recovery_needed(error):
                if resumed_before_submission:
                    record(error,'execution')
                    raise
                resumed_before_submission = True
                design = job.get('sceneDesign') or design
                prepared = 'executionBytes' in job.get('sceneAdapter', {})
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
            if job.get('previsFallback',{}).get('used'):
                # Bounded recovery, no repeated scene rebuilding on the same fault.
                raise
            if (job.get('projectCreation') or {}).get('state') in ('submitted','unconfirmed'):
                raise
            design=fallback_previs_scene(job,prefer_existing=False)
            prepared = False
            emit('log','[previs-fallback] 실행 오류 기록 · 최소 구성으로 대체 후 렌더링 계속 · 대체 최대 1회')

async def run(agent, job, history, emit):
    started = time.monotonic()
    await agent._connect(job, emit)
    model = job.get('chatModel', agent.model)
    job['chatModel'] = model
    job['initialDesignRequestedModel'] = getattr(agent, 'initial_design_model', DEFAULT_INITIAL_DESIGN_MODEL)
    job['repairModel'] = getattr(agent, 'repair_model', DEFAULT_REPAIR_MODEL)
    job['designBudget'] = {'used': 0, 'limit': DESIGN_ATTEMPT_LIMIT}
    async with httpx.AsyncClient(timeout=httpx.Timeout(180, connect=15), transport=agent.transport,
                                 follow_redirects=False) as http:
        async def request(path, body, *, stage_label=None):
            execution_review = stage_label == '프리비즈 실행 전 AI 검증'
            repair_record = {
                PARTIAL_REPAIR_STAGE: 'sceneAdapterCompletion',
                DESIGN_REPAIR_STAGE: 'runtimeRepairDesignBudget',
                PREFLIGHT_REPAIR_STAGE: 'executionPreflight',
            }.get(stage_label)
            if path == 'responses':
                if not repair_record and not execution_review and stage_label != INITIAL_DESIGN_STAGE:
                    body = {**body, 'model': model}
                elif body.get('model') not in available_models():
                    raise ValueError('프리비즈 설계·보정 모델이 지원 모델 목록에 없습니다.')
                if body.get('text', {}).get('format', {}).get('name') == 'previs_output_review':
                    stage_label = '프리비즈 요청·영상 일치 검증'
            body = apply_presentation_rules(path, body, job.get('promptFilter', {}).get('generationRules', ''))
            record = job.get(repair_record) if repair_record else None
            if stage_label == PREFLIGHT_REPAIR_STAGE:
                record = (record or {}).get('repair')
            if record is not None:
                record['request'] = guard_model_request(path, body)

            def record_usage(row):
                if record is not None:
                    record.setdefault('usageAttempts', []).append(row)
                emit('ai_usage', row)

            return await request_openai(http, agent.api_key, path, body, emit,
                                        stage_label=stage_label, allow_fallback=not (repair_record or execution_review),
                                        usage_sink=record_usage,
                                        job_id=job['id'], session_id=job.get('sessionId'))
        job['promptFilter'] = await filter_user_prompts(
            *(i['content'] for i in history if i.get('role') == 'user'), request=request,
            model=model, cached=job.get('promptFilter'), allow_fallback=True, combined=True,
            content_filter_enabled=job.get('promptFilter', {}).get('contentFilterEnabled', True))
        try:
            return await build_scene(request, agent.client, job, history, emit)
        finally:
            emit('log', f'[previs-timing] 설계·Python 실행 전체: {time.monotonic() - started:.2f}초')
