"""Decode and validate scenario cards before storing or returning them."""
import json
import re

from ..pipeline_log import logger
from ..prompt_filter import check_local_terms, model_object
from .contract import (
    MAX_SCENES,
    MIN_SCENES,
    clean_scene_output,
    format_scene_prompt,
    move_scene_title_time_to_body,
    number_scenario_cast,
    scenario_banner,
    scenario_timing,
    strip_generated_character_voices,
    use_demographic_cast_labels,
)
from .sections import GUIDE_HEADING, SCENE_HEADING, order_scenario_sections, scenario_sections


def _scene_output_error(request_id, index, field, reason, message, *, length=None):
    logger.warning('[요청 %s] 시나리오 카드 검증 실패 · scene=%d · field=%s · reason=%s · length=%s',
                   request_id, index, field, reason, length)
    return RuntimeError(f'AI가 반환한 씬 {index} {message}')


def _title_from_scene_heading(prompt):
    headings = [name[match.end():].lstrip(' .:：)-–—') for name, _ in scenario_sections(prompt)
                if (match := SCENE_HEADING.match(name)) and not GUIDE_HEADING.fullmatch(name)]
    if len(headings) == 1 and re.search(r'[가-힣A-Za-z]', re.sub(r'\([^)]*\)', '', headings[0])):
        return clean_scene_output(headings[0], title=True)
    return ''


def _normalize_card(scene, index, request_id):
    if not isinstance(scene, dict):
        raise _scene_output_error(request_id, index, 'scene', 'invalid_type', '카드 형식이 올바르지 않습니다.')
    raw_prompt = scene.get('prompt')
    if not isinstance(raw_prompt, str):
        raise _scene_output_error(request_id, index, 'prompt', 'missing' if raw_prompt is None else 'invalid_type',
                                  '본문이 누락되었거나 문자열이 아닙니다.')
    if not raw_prompt.strip():
        raise _scene_output_error(request_id, index, 'prompt', 'empty', '본문이 비어 있습니다.', length=len(raw_prompt))
    if len(raw_prompt) > 4000:
        raise _scene_output_error(request_id, index, 'prompt', 'too_long', '본문이 4000자를 초과했습니다.',
                                  length=len(raw_prompt))
    raw_title = scene.get('title')
    if raw_title is not None and not isinstance(raw_title, str):
        raise _scene_output_error(request_id, index, 'title', 'invalid_type', '제목이 문자열이 아닙니다.')
    scene_title = clean_scene_output(raw_title or '', title=True)
    if not scene_title:
        scene_title = _title_from_scene_heading(raw_prompt)
        if not scene_title:
            raise _scene_output_error(request_id, index, 'title', 'missing', '제목이 누락되었습니다.')
        logger.info('[요청 %s] 시나리오 제목 복원 · scene=%d · source=scene_heading', request_id, index)
    if len(scene_title) > 120:
        raise _scene_output_error(request_id, index, 'title', 'too_long', '제목이 120자를 초과했습니다.',
                                  length=len(scene_title))
    prompt = format_scene_prompt(raw_prompt, include_dialogue=True, plain_labels=True,
                                 sectioned=True, speaker_labels=True)
    prompt = strip_generated_character_voices(prompt)
    if not prompt:
        raise _scene_output_error(request_id, index, 'prompt', 'empty_after_format', '본문이 정리 후 비어 있습니다.',
                                  length=len(raw_prompt))
    return {'title': scene_title, 'prompt': prompt}


def normalize_scenario_response(response, *, title, summary, duration, request_id):
    try:
        scenes = model_object(response)["scenes"]
    except (AttributeError, KeyError, TypeError, ValueError):
        logger.warning("[요청 %s] 시나리오 반환 오류 · JSON 또는 scenes 필드 불완전", request_id)
        raise RuntimeError("AI 시나리오 응답이 미완성이거나 JSON 형식이 올바르지 않습니다. 다시 시도하세요.") from None
    if not isinstance(scenes, list) or len(scenes) > MAX_SCENES:
        count = len(scenes) if isinstance(scenes, list) else '확인 불가'
        logger.warning('[요청 %s] 시나리오 씬 목록 오류 · 반환 %s · 상한 %d', request_id, count, MAX_SCENES)
        raise RuntimeError(f'AI가 반환한 씬 목록이 올바르지 않습니다. 반환 씬 수: {count}, 최대 {MAX_SCENES}개.')
    normalized = [_normalize_card(scene, index, request_id) for index, scene in enumerate(scenes, 1)]
    normalized = number_scenario_cast(use_demographic_cast_labels(order_scenario_sections(normalized)))
    timing = scenario_timing(normalized, duration, title + '\n' + summary)
    undersized = len(scenes) < MIN_SCENES
    if undersized or timing['issues']:
        timing.update(sceneCount=len(scenes), minimumScenes=MIN_SCENES)
        logger.warning('[요청 %s] 시나리오 시간 구성 오류 · %s', request_id,
                       json.dumps(timing, ensure_ascii=False, separators=(',', ':')))
        details = []
        for issue in timing['issues']:
            if issue['kind'] == 'gap':
                start, end = issue['range']
                details.append(f'{start:g}~{end:g}초 구간 누락')
            elif issue['kind'] == 'missing_range':
                details.append(f"씬 {issue['scene'] + 1} 시간 누락")
        if undersized:
            ranges = ', '.join(
                f'{interval[0]:g}~{interval[1]:g}초' if interval else '시간 없음' for interval in timing['sceneRanges'])
            message = f'AI는 완성된 씬을 최소 {MIN_SCENES}개 반환해야 합니다. 반환 씬 수: {len(scenes)}.'
            if ranges:
                message += f' 반환 구간: {ranges}.'
        else:
            message = '시나리오 전체 길이 또는 씬 시간 범위가 올바르지 않습니다.'
        if details:
            message += ' ' + ', '.join(details[:2]) + '.'
        raise RuntimeError(message)
    normalized = [move_scene_title_time_to_body(scene) for scene in normalized]
    for index, scene in enumerate(normalized, 1):
        if len(scene['prompt']) > 4000:
            raise _scene_output_error(request_id, index, 'prompt', 'too_long_after_format',
                                      '본문이 정리 후 4000자를 초과했습니다.', length=len(scene['prompt']))
    banner = scenario_banner(title, summary)
    if len(banner) + 2 + len(normalized[0]['prompt']) <= 4000:
        normalized[0]['prompt'] = banner + '\n\n' + normalized[0]['prompt']
    check_local_terms("\n".join(scene["title"] + "\n" + scene["prompt"] for scene in normalized))
    logger.info('[요청 %s] 시나리오 시간 구성 완료 · 전체 %s초 · 씬 %d개 · 구간 %s',
                request_id, timing['duration'], len(normalized), timing['sceneRanges'])
    from ..voice_diagnostics import log_scenario_voice_trace
    log_scenario_voice_trace(request_id, scenes, normalized)
    return normalized
