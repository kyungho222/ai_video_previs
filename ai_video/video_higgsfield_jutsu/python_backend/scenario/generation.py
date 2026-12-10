"""One scenario model call after the existing cached admission check."""
import json
import logging
import re
from secrets import choice
import httpx
from ..model_client import request_openai
from ..openai_accounts import openai_accounts
from ..ai_usage import report_usage
from ..pipeline_log import logger
from ..prompt_filter import apply_presentation_rules, filter_user_prompts
from .contract import SCENARIO_FORMAT, resolve_scenario_duration
from .policy import SCENARIO_INSTRUCTIONS
from .response import normalize_scenario_response


def random_character_defaults(title, summary):
    """Request-local defaults only; never replace explicit or constrained traits."""
    from ..asset_object_bindings import character_role_terms
    from ..character_voice import declared_voice_age
    text = title + '\n' + summary
    roles = character_role_terms(text)
    age = declared_voice_age([{'value': text}])
    # These words constrain life stage even without a numeric age. Preserve the
    # source meaning and let the existing writer elaborate within that stage.
    age_group = re.search(
        r'(?:아기|유아|어린이|아이|청소년|미성년|소년|소녀|학생|청년|중년|노년|노인|어르신|할머니|할아버지)'
        r'(?=[이가은는을를도의와과에]|[\s,.!?]|$)|\b(?:baby|infant|child|children|teen\w*|student|young|elderly|senior)\b',
        text, re.I)
    gender = bool(roles & {'male', 'female'}) or bool(re.search(
        r'남성|여성|남자|여자|남녀', text)) or bool(re.search(
        r'(?:아버지|어머니|아빠|엄마|할아버지|할머니|아저씨|아주머니|남편|아내|소년|소녀)'
        r'(?=[이가은는을를도의와과에]|[\s,.!?]|$)|\b(?:father|mother|husband|wife|nonbinary)\b|논바이너리|성별\s*중립',
        text, re.I))
    defaults = {}
    if age is None and not age_group:
        defaults['ageRange'] = choice(('20대', '30대', '40대', '50대', '60대', '70대'))
    if not gender:
        defaults['gender'] = choice(('남성', '여성'))
    return defaults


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
    source = {'title': title, 'summary': summary, 'duration': duration}
    defaults = random_character_defaults(title, summary)
    if defaults:
        source['unspecifiedCharacterDefaults'] = defaults
        logger.info("[요청 %s] 미지정 인물 기본값 · %s", request_id,
                    json.dumps(defaults, ensure_ascii=False))
    body = {
        "model": model,
        "instructions": SCENARIO_INSTRUCTIONS,
        "input": [
            {"role": "user", "content": json.dumps(source, ensure_ascii=False)},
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
    scenes = normalize_scenario_response(response, title=title, summary=summary, duration=duration,
                                         request_id=request_id)
    return {"scenes": scenes, "ai_usage": usage}
