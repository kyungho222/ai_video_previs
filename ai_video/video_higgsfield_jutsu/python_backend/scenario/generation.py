"""One scenario model call after the existing cached admission check."""
import json
import logging
import re
from secrets import choice
import httpx
from ..model_client import request_openai
from ..ai_usage import report_usage
from ..pipeline_log import logger
from ..prompt_filter import apply_presentation_rules, check_local_terms, filter_user_prompts, model_object
from .policy import SCENARIO_INSTRUCTIONS
from .contract import SCENARIO_FORMAT, OUTPUT_SETTING, clean_scene_output, format_scene_prompt, MIN_SCENES, MAX_SCENES
from .contract import (GUIDE_HEADING, SCENE_HEADING, move_scene_title_time_to_body, number_scenario_cast, order_scenario_sections,
                       resolve_scenario_duration, scenario_banner, scenario_sections, scenario_time_issues,
                       strip_generated_character_voices, use_demographic_cast_labels)

def scene_output_error(request_id, index, field, reason, message, *, length=None):
    logger.warning('[요청 %s] 시나리오 카드 검증 실패 · scene=%d · field=%s · reason=%s · length=%s',
                   request_id, index, field, reason, length)
    return RuntimeError(f'AI가 반환한 씬 {index} {message}')


def title_from_scene_heading(prompt):
    headings = [name[match.end():].lstrip(' .:：)-–—') for name, _ in scenario_sections(prompt)
                if (match := SCENE_HEADING.match(name)) and not GUIDE_HEADING.fullmatch(name)]
    if len(headings) == 1 and re.search(r'[가-힣A-Za-z]', re.sub(r'\([^)]*\)', '', headings[0])):
        return clean_scene_output(headings[0], title=True)
    return ''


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
    cached_review = admission_cache.get(title, summary, model) if admission_cache is not None else None
    review = await filter_user_prompts(
        title, summary, model=model, api_key=api_key, transport=transport, usage_sink=capture,
        allow_fallback=True, combined=True,
        cached=cached_review, content_filter_enabled=content_filter_enabled,
    )
    if admission_cache is not None and review is not cached_review:
        admission_cache.put(title, summary, model, review)
    if cached_review is not None and review is cached_review:
        logger.info("[요청 %s] 동일 입력의 사전검사 재사용 · 유효기간 연장 없음", request_id)
    source = {'title': title, 'summary': summary}
    if duration is not None:
        source['duration'] = duration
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
    try:
        scenes = model_object(response)["scenes"]
    except (AttributeError, KeyError, TypeError, ValueError):
        logger.warning("[요청 %s] 시나리오 반환 오류 · JSON 또는 scenes 필드 불완전", request_id)
        raise RuntimeError("AI 시나리오 응답이 미완성이거나 JSON 형식이 올바르지 않습니다. 다시 시도하세요.") from None
    if not isinstance(scenes, list) or not MIN_SCENES <= len(scenes) <= MAX_SCENES:
        count=len(scenes) if isinstance(scenes,list) else None
        logger.warning("[요청 %s] 시나리오 씬 수 오류 · 반환 %s · 허용 %d~%d",request_id,count,MIN_SCENES,MAX_SCENES)
        raise RuntimeError(f"AI는 완성된 씬을 최소 {MIN_SCENES}개 반환해야 합니다. 반환 씬 수: {count if count is not None else '확인 불가'}.")
    normalized = []
    for index, scene in enumerate(scenes, 1):
        if not isinstance(scene, dict):
            raise scene_output_error(request_id, index, 'scene', 'invalid_type', '카드 형식이 올바르지 않습니다.')
        raw_prompt = scene.get('prompt')
        if not isinstance(raw_prompt, str):
            raise scene_output_error(request_id, index, 'prompt', 'missing' if raw_prompt is None else 'invalid_type',
                                     '본문이 누락되었거나 문자열이 아닙니다.')
        if not raw_prompt.strip():
            raise scene_output_error(request_id, index, 'prompt', 'empty', '본문이 비어 있습니다.', length=len(raw_prompt))
        if len(raw_prompt) > 4000:
            raise scene_output_error(request_id, index, 'prompt', 'too_long', '본문이 4000자를 초과했습니다.',
                                     length=len(raw_prompt))
        raw_title = scene.get('title')
        if raw_title is not None and not isinstance(raw_title, str):
            raise scene_output_error(request_id, index, 'title', 'invalid_type', '제목이 문자열이 아닙니다.')
        scene_title = clean_scene_output(raw_title or '', title=True)
        if not scene_title:
            scene_title = title_from_scene_heading(raw_prompt)
            if not scene_title:
                raise scene_output_error(request_id, index, 'title', 'missing', '제목이 누락되었습니다.')
            logger.info('[요청 %s] 시나리오 제목 복원 · scene=%d · source=scene_heading', request_id, index)
        if len(scene_title) > 120:
            raise scene_output_error(request_id, index, 'title', 'too_long', '제목이 120자를 초과했습니다.',
                                     length=len(scene_title))
        prompt = format_scene_prompt(raw_prompt, include_dialogue=True, plain_labels=True,
                                     sectioned=True, speaker_labels=True)
        prompt = strip_generated_character_voices(prompt)
        if not prompt:
            raise scene_output_error(request_id, index, 'prompt', 'empty_after_format', '본문이 정리 후 비어 있습니다.',
                                     length=len(raw_prompt))
        normalized.append({'title': scene_title, 'prompt': prompt})
    normalized = number_scenario_cast(use_demographic_cast_labels(order_scenario_sections(normalized)))
    timing_issues = scenario_time_issues(normalized, duration, source_text)
    if timing_issues:
        logger.warning('[요청 %s] 시나리오 시간 구성 오류 · duration=%s · %s',
                       request_id, duration, json.dumps(timing_issues, ensure_ascii=False))
        raise RuntimeError('시나리오 전체 길이 또는 씬 시간 범위가 올바르지 않습니다. 대사와 행동을 임의로 변경하지 않았습니다.')
    normalized = [move_scene_title_time_to_body(scene) for scene in normalized]
    for index, scene in enumerate(normalized, 1):
        if len(scene['prompt']) > 4000:
            raise scene_output_error(request_id, index, 'prompt', 'too_long_after_format',
                                     '본문이 정리 후 4000자를 초과했습니다.', length=len(scene['prompt']))
    banner = scenario_banner(title, summary)
    if len(banner) + 2 + len(normalized[0]['prompt']) <= 4000:
        normalized[0]['prompt'] = banner + '\n\n' + normalized[0]['prompt']
    check_local_terms("\n".join(scene["title"] + "\n" + scene["prompt"] for scene in normalized))
    from ..voice_diagnostics import log_scenario_voice_trace
    log_scenario_voice_trace(request_id,scenes,normalized)
    return {"scenes": normalized, "ai_usage": usage}
