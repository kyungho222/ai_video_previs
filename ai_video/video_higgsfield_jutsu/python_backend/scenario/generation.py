"""One scenario model call after the existing cached admission check."""
import json
import logging
import httpx
from ..model_client import request_openai
from ..ai_usage import report_usage
from ..pipeline_log import logger
from ..prompt_filter import apply_presentation_rules, check_local_terms, filter_user_prompts, model_object
from .policy import SCENARIO_INSTRUCTIONS
from .contract import SCENARIO_FORMAT, OUTPUT_SETTING, clean_scene_output

async def generate_scenario(*, title, summary, model, api_key, transport, request_id=None, usage_sink=None,
                            admission_cache=None):
    usage = []
    def capture(row):
        usage.append(row)
        report_usage(usage_sink, row)
    logger.info("[요청 %s] 시나리오 프롬프트 검사 시작", request_id)
    cached_review = admission_cache.get(title, summary, model) if admission_cache is not None else None
    review = await filter_user_prompts(
        title, summary, model=model, api_key=api_key, transport=transport, usage_sink=capture,
        allow_fallback=True, combined=True,
        cached=cached_review,
    )
    if admission_cache is not None and review is not cached_review:
        admission_cache.put(title, summary, model, review)
    if cached_review is not None and review is cached_review:
        logger.info("[요청 %s] 동일 입력의 사전검사 재사용 · 유효기간 연장 없음", request_id)
    body = {
        "model": model,
        "instructions": SCENARIO_INSTRUCTIONS,
        "input": [
            {"role": "user", "content": json.dumps({"title": title, "summary": summary}, ensure_ascii=False)},
        ],
        "text": {"format": SCENARIO_FORMAT},
    }
    body = apply_presentation_rules("responses", body, review["generationRules"])
    logger.info("[요청 %s] 시나리오 AI 생성 시작 · 모델 %s", request_id, model)
    async with httpx.AsyncClient(timeout=httpx.Timeout(90, connect=10), transport=transport,
                                 follow_redirects=False) as http:
        response = await request_openai(
            http, api_key, "responses", body,
            lambda _kind, value: logging.getLogger(__name__).info("%s", value),
            stage_label="숏폼 시나리오 생성", usage_sink=capture, allow_fallback=True,
        )
    try:
        scenes = model_object(response)["scenes"]
        if not isinstance(scenes, list) or len(scenes) not in (3, 4):
            raise ValueError("Invalid scene count")
        normalized = []
        for scene in scenes:
            title = clean_scene_output(scene["title"], title=True)
            prompt = clean_scene_output(scene["prompt"])
            if not 1 <= len(title) <= 120 or not 1 <= len(prompt) <= 4000:
                raise ValueError("Invalid scene length")
            normalized.append({"title": title, "prompt": prompt})
    except (AttributeError, KeyError, TypeError, ValueError):
        raise RuntimeError("AI가 완성된 씬 3~4개를 반환하지 않았습니다. 다시 시도하세요.") from None
    check_local_terms("\n".join(scene["title"] + "\n" + scene["prompt"] for scene in normalized))
    return {"scenes": normalized, "ai_usage": usage}
