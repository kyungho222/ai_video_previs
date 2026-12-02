"""Previs generation ordering and stable legacy pipeline entry points."""
import time
import httpx
from ..model_client import request_openai
from ..prompt_filter import apply_presentation_rules, filter_user_prompts
from .policy import DESIGN_ATTEMPT_LIMIT, PLAN_INSTRUCTIONS
from .planning import plan_scene
from .execution import run_scene, SceneDesignError, execution_validation_issues
from .projects import invoke, ensure_project
from .jobs import execute_job

async def build_scene(request, client, job, history, emit):
    job['runtimeCorrectionBudget'] = {'used': 0, 'limit': 0}
    design = await plan_scene(request, job, history, emit)
    return await run_scene(client, job, design, history, emit)

async def run(agent, job, history, emit):
    started = time.monotonic()
    await agent._connect(job, emit)
    model = job.get('chatModel', agent.model)
    job['chatModel'] = model
    job['designBudget'] = {'used': 0, 'limit': DESIGN_ATTEMPT_LIMIT}
    async with httpx.AsyncClient(timeout=httpx.Timeout(180, connect=15), transport=agent.transport,
                                 follow_redirects=False) as http:
        async def request(path, body, *, stage_label=None):
            if path == 'responses':
                body = {**body, 'model': model}
                if body.get('text', {}).get('format', {}).get('name') == 'previs_output_review':
                    stage_label = '프리비즈 요청·영상 일치 검증'
            body = apply_presentation_rules(path, body, job.get('promptFilter', {}).get('generationRules', ''))
            return await request_openai(http, agent.api_key, path, body, emit,
                                        stage_label=stage_label, allow_fallback=body.get('text',{}).get('format',{}).get('name') != 'scene_adapter_completion',
                                        usage_sink=lambda row: emit('ai_usage', row),
                                        job_id=job['id'], session_id=job.get('sessionId'))
        job['promptFilter'] = await filter_user_prompts(
            *(i['content'] for i in history if i.get('role') == 'user'), request=request,
            model=model, cached=job.get('promptFilter'), allow_fallback=True, combined=True)
        try:
            return await build_scene(request, agent.client, job, history, emit)
        finally:
            emit('log', f'[previs-timing] 설계·Python 실행 전체: {time.monotonic() - started:.2f}초')
