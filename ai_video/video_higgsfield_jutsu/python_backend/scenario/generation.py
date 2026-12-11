"""One scenario model call after the existing cached admission check."""
import json
import logging
import httpx
from ..model_client import request_openai
from ..openai_accounts import openai_accounts
from ..ai_usage import report_usage
from ..pipeline_log import logger
from ..prompt_filter import apply_presentation_rules, filter_user_prompts
from .contract import MIN_SCENES, SCENARIO_FORMAT, resolve_scenario_duration
from .policy import SCENARIO_INSTRUCTIONS
from .response import normalize_scenario_response


async def generate_scenario(*, title, summary, model, api_key, transport, request_id=None, usage_sink=None,
                            admission_cache=None, content_filter_enabled=True, duration=None):
    source_text = title + '\n' + summary
    duration = resolve_scenario_duration({'duration':duration}, source_text)
    usage = []
    def capture(row):
        usage.append(row)
        report_usage(usage_sink, row)
    logger.info("[요청 %s] 시나리오 프롬프트 검사 시작", request_id)
    account_db = openai_accounts.account_db_name
    cache_model = (model, account_db) if account_db is not None else model
    cached_review = admission_cache.get(title, summary, cache_model) if admission_cache is not None else None
    review = await filter_user_prompts(
        title, summary, model=model, api_key=api_key, transport=transport, usage_sink=capture,
        allow_fallback=True, combined=True,
        cached=cached_review, content_filter_enabled=content_filter_enabled,
    )
    if admission_cache is not None and review is not cached_review:
        admission_cache.put(title, summary, cache_model, review)
    if cached_review is not None and review is cached_review:
        logger.info("[요청 %s] 동일 입력의 사전검사 재사용 · 유효기간 연장 없음", request_id)
    source = {'title': title, 'summary': summary, 'duration': duration, 'minimumScenes': MIN_SCENES}
    body = {
        "model": model,
        "instructions": SCENARIO_INSTRUCTIONS,
        "input": [
            {"role": "user", "content": json.dumps(source, ensure_ascii=False)},
        ],
        "text": {"format": SCENARIO_FORMAT},
    }
    body = apply_presentation_rules("responses", body, review["generationRules"])
    logger.info("[요청 %s] 시나리오 AI 생성 시작 · 모델 %s · 전체 %s초 · 최소 씬 %d개",
                request_id, model, duration, MIN_SCENES)
    async with httpx.AsyncClient(timeout=httpx.Timeout(90, connect=10), transport=transport,
                                 follow_redirects=False) as http:
        response = await request_openai(
            http, api_key, "responses", body,
            lambda _kind, value: logging.getLogger(__name__).info("%s", value),
            stage_label="숏폼 시나리오 생성", usage_sink=capture, allow_fallback=True,
        )
    scenes = normalize_scenario_response(response, title=title, summary=summary, duration=duration,
                                         request_id=request_id)
    return {"scenes": scenes, "ai_usage": usage}
