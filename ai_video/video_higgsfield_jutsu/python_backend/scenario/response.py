"""Decode and validate scenario cards before storing or returning them."""
import re
from collections import Counter

from ..service.pipeline_log import logger
from ..policy.prompt_filter import check_local_terms, model_object
from .contract import (
    MAX_SCENES,
    MIN_SCENES,
    MOVIE_SCENE_MAX_SECONDS,
    MOVIE_SCENE_MIN_SECONDS,
    _TIME_TOKEN,
    _scenario_seconds,
    validate_authored_timing,
    clean_scene_output,
    format_scene_prompt,
    move_scene_title_time_to_body,
    number_scenario_cast,
    resolve_scenario_duration,
    scenario_banner,
    strip_generated_character_voices,
    use_demographic_cast_labels,
)
from .dialogue import QUOTED, authored_dialogue_issues, prose_dialogue, prose_dialogue_spans, speaker_key
from .sections import GUIDE_HEADING, SCENE_HEADING, mask_dialogue, order_scenario_sections, scenario_sections


_SPOKEN_LINE = re.compile(
    r'(?m)(?:^|(?<=[.!?。！？])[ \t]+)[ \t]*(?:[-*+][ \t]+)?(?:대사[ \t]*[:：][ \t]*)?'
    r'(?:(?:발화자|화자|speaker)[ \t]*[:：][ \t]*)?(?:\*\*)?'
    r'([^*:：\r\n"“!.?。！？]{1,80}?)(?:\*\*)?[:：](?:\*\*)?[ \t]*(?:\r?\n[ \t]*)?'
    r'(' + QUOTED.pattern + r')', re.I | re.X,
)
_TIMED_SPOKEN_LINE = re.compile(
    r'(?m)^[ \t]*(?:[-*+][ \t]+)?([^:：\r\n()]{1,80}?\(\s*\d+(?:\.\d+)?\s*초?\s*[~–—-]'
    r'\s*\d+(?:\.\d+)?\s*초?\s*\))[ \t]+(' + QUOTED.pattern + r')', re.I | re.X,
)
_NON_SPEAKER_LABELS = {
    '대사', '발성', '자막', '화면 텍스트', '인용문', '나레이션', '내레이션',
    '제목', '화면 문구', '간판', '안내판', '표지판', '화면 자막', 'title', 'dialogue', 'caption', 'sign',
    'subtitle', 'on-screen text', 'narration', '배경', '의상', '카메라', '행동', '시간',
    '개요', '연출', '효과음', 'background', 'wardrobe', 'camera', 'action', 'time',
}


def _spoken_matches(text):
    matches = sorted((*_SPOKEN_LINE.finditer(text), *_TIMED_SPOKEN_LINE.finditer(text)),
                     key=lambda match: match.start())
    for match in matches:
        speaker, quoted = match.groups()
        if quoted[1:-1].strip() and ' '.join(speaker.split()).casefold() not in _NON_SPEAKER_LABELS:
            yield match


def spoken_lines(text):
    for match in _spoken_matches(text):
        speaker, quoted = match.groups()
        yield speaker.strip(), quoted[1:-1]


def _without_generated_dialogue(text):
    labelled = list(_spoken_matches(text))
    ranges = []
    for match in labelled:
        delivery = re.match(r'[ \t]*(?:\[[^\]\r\n]*\])?', text[match.end():])
        ranges.append((match.start(), match.end() + delivery.end()))
    pairs = [(match[1].strip(), match[2][1:-1]) for match in labelled]
    for _, quote, report in prose_dialogue_spans(text, pairs):
        suffix = re.match(r'[가-힣]*[.!?。！？]?', text[report.end():])
        ranges.append((quote.start(), report.end() + suffix.end()))
    for start, end in sorted(ranges, reverse=True):
        text = text[:start] + text[end:]
    return text.strip()


def scenario_dialogue_issues(scenes, scope, *, allow_repeated_dialogue=False, require_exchange=False,
                             expected=(), silent=(), allow_additional=True):
    spoken = set()
    def repetition_key(label, text):
        return label, ' '.join(text.split()).casefold().rstrip(' .!?,…。！？')

    occurrences = {}
    actual = []
    inline_scenes = []
    for index, scene in enumerate(scenes, 1):
        labelled = list(spoken_lines(scene['prompt']))
        inline = list(prose_dialogue(scene['prompt'], labelled))
        if inline:
            inline_scenes.append(index)
        for speaker, words in (*labelled, *inline):
            label = speaker_key(speaker)
            actual.append((index, label, words))
            spoken.add(index)
            occurrences.setdefault(repetition_key(label, words), []).append(index)
    if issue := authored_dialogue_issues(actual, expected, silent, allow_additional=allow_additional):
        return issue
    if scope == 'none' and spoken:
        return f'대사 요청이 없지만 씬 {sorted(spoken)}에 발화가 추가되었습니다. 해당 대사를 삭제하세요.'
    if inline_scenes:
        return f'씬 {inline_scenes}의 발화를 서술문에서 분리해 화자와 대사 원문을 한 줄에 쓰세요.'
    if not allow_repeated_dialogue:
        permitted = Counter(repetition_key(speaker_key(line['speaker']), line['text']) for line in expected)
        duplicates = sorted({index for key, cards in occurrences.items()
                             if len(cards) > max(1, permitted[key]) for index in cards})
        if duplicates:
            return (f'씬 {duplicates}에 같은 화자의 동일한 대사가 반복됩니다. '
                    '사용자 요청에 맞는 위치에 한 번만 유지하고 나머지는 삭제하세요. '
                    '모든 씬에 대사가 필요하면 나머지 씬에는 맥락에 맞는 다른 대사를 작성하세요.')
    if scope == 'all':
        missing = sorted(set(range(1, len(scenes) + 1)) - spoken - set(silent))
        if missing:
            return f'씬 {missing}에 요청된 대사가 빠졌습니다. 해당 씬에 화자와 대사를 넣으세요.'
    if scope == 'some' and not spoken:
        return '요청된 대사가 씬에 없습니다. 해당 씬의 본문에 화자와 대사를 넣으세요.'
    if require_exchange and len({speaker for speaker, _ in occurrences}) < 2:
        return '요청된 대화가 빠졌습니다. 서로 다른 두 인물의 질문·응답 또는 주고받는 대사를 넣으세요.'
    return ''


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
    if 'direction' in scene:
        direction = scene['direction']
        if not isinstance(direction, str) or len(direction) > 4000:
            raise _scene_output_error(request_id, index, 'direction', 'invalid', '연출 내용을 확인하세요.')
        return {'title': scene_title, 'prompt': raw_prompt.strip(), 'direction': direction.strip()}
    prompt = format_scene_prompt(raw_prompt, include_dialogue=True, plain_labels=True,
                                 sectioned=True, speaker_labels=True)
    prompt = strip_generated_character_voices(prompt)
    if not prompt:
        raise _scene_output_error(request_id, index, 'prompt', 'empty_after_format', '본문이 정리 후 비어 있습니다.',
                                  length=len(raw_prompt))
    return {'title': scene_title, 'prompt': prompt}


def movie_scene_count_bounds(duration, authored_text):
    from ..scene.scene_intent import source_scene_sections

    minimum = max(MIN_SCENES, (duration + MOVIE_SCENE_MAX_SECONDS - 1) // MOVIE_SCENE_MAX_SECONDS)
    maximum = min(MAX_SCENES, duration // MOVIE_SCENE_MIN_SECONDS)
    if minimum < maximum and minimum * MOVIE_SCENE_MAX_SECONDS == duration:
        sections = source_scene_sections(authored_text)
        fixed_timeline = len(sections) == minimum and all(section['range'] for section in sections)
        fixed_count = re.search(
            rf'(?i)(?:정확히|총)\s*(?:(?:씬|장면)\s*{minimum}\s*개|{minimum}\s*개(?:의)?\s*(?:씬|장면))'
            rf'|\bexactly\s+{minimum}\s+scenes?\b',
            mask_dialogue(authored_text),
        )
        if not fixed_timeline and not fixed_count:
            minimum += 1
    return minimum, maximum


def movie_scene_durations(scenes, duration, authored_text):
    minimum, maximum = MOVIE_SCENE_MIN_SECONDS, MOVIE_SCENE_MAX_SECONDS
    if type(duration) is int:
        min_scenes, max_scenes = movie_scene_count_bounds(duration, authored_text)
        if not min_scenes <= len(scenes) <= max_scenes:
            raise RuntimeError(f"전체 {duration}초에서 장면별 길이를 배분하려면 씬을 "
                               f"{min_scenes}~{max_scenes}개로 구성하세요. 현재 {len(scenes)}개입니다.")
    proposed = []
    for scene in scenes:
        try:
            proposed.append(_scenario_seconds(scene.get("durationSeconds")))
        except ValueError:
            proposed.append(None)
    valid = [type(seconds) is int and minimum <= seconds <= maximum for seconds in proposed]
    if all(valid) and (duration is None or sum(proposed) == duration):
        return proposed

    # Preserve authored timing. A total-duration declaration alone does not fix individual scenes.
    authored_timing = False
    for line in mask_dialogue(authored_text).splitlines():
        markers = list(_TIME_TOKEN.finditer(line))
        if not markers:
            continue
        try:
            total_only = len(markers) == 1 and markers[0][1] is None and duration is not None and (
                resolve_scenario_duration({}, line) == duration)
        except ValueError:
            total_only = False
        if not total_only:
            authored_timing = True
            break
    if type(duration) is not int or authored_timing:
        if not all(valid):
            raise RuntimeError(f"씬 {valid.index(False) + 1}의 durationSeconds를 "
                               f"{minimum}~{maximum}초 정수로 지정하세요.")
        raise RuntimeError(f"씬 길이 합계가 {sum(proposed)}초입니다. 전체 {duration}초에 맞추세요.")

    bounded = [None if seconds is None else min(maximum, max(minimum, seconds)) for seconds in proposed]
    unspecified = bounded.count(None)
    fallback = ((duration - sum(seconds for seconds in bounded if seconds is not None)) / unspecified
                if unspecified else minimum)
    fallback = min(maximum, max(minimum, fallback))
    preferred = [fallback if seconds is None else seconds for seconds in bounded]
    lengths = [round(seconds) for seconds in preferred]
    difference = duration - sum(lengths)
    step = 1 if difference > 0 else -1
    for _ in range(abs(difference)):
        index = min((i for i, length in enumerate(lengths) if minimum <= length + step <= maximum),
                    key=lambda i: (valid[i], abs(lengths[i] + step - preferred[i]) - abs(lengths[i] - preferred[i])))
        lengths[index] += step
    return lengths


def normalize_scenario_response(response, *, title, summary, duration, request_id, movie_context=None,
                                studio_timing=False, dialogue_source=None, silent_output=False):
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
    if silent_output:
        for scene in normalized:
            scene['prompt'] = _without_generated_dialogue(scene['prompt']) or '화면의 움직임으로 장면을 이어간다.'
            if 'direction' in scene:
                scene['direction'] = _without_generated_dialogue(scene['direction'])
    if len(normalized) < MIN_SCENES:
        raise RuntimeError(f'AI가 시나리오 씬을 {len(normalized)}개 반환했습니다. 최소 {MIN_SCENES}개가 필요합니다.')
    source = title + '\n' + summary
    if duration is not None:
        source += f'\n전체 영상 길이: {duration}초'
    for scene in normalized:
        if 'direction' in scene:
            validate_authored_timing('\n'.join(scene.values()), source)
    if all('direction' not in scene for scene in normalized):
        normalized = number_scenario_cast(use_demographic_cast_labels(order_scenario_sections(normalized)))
        normalized = [move_scene_title_time_to_body(scene) for scene in normalized]
        banner = scenario_banner(title, summary)
        if len(banner) + 2 + len(normalized[0]['prompt']) <= 4000:
            normalized[0]['prompt'] = banner + '\n\n' + normalized[0]['prompt']
    for scene in normalized:
        check_local_terms('\n'.join((scene['title'], scene['prompt'], scene.get('direction', ''))))
    if movie_context is not None:
        cast = {actor["id"]: actor["name"] for actor in movie_context["cast"]}
        locations = {row["id"] for row in movie_context["locations"]}
        used = set()
        for index, (raw, scene) in enumerate(zip(scenes, normalized), 1):
            ids = raw.get("characterIds")
            if (not isinstance(ids, list) or any(not isinstance(ident, str) or ident not in cast for ident in ids)
                    or len(set(ids)) != len(ids)):
                raise RuntimeError(f"씬 {index}의 배역 ID가 확정된 기획과 일치하지 않습니다.")
            names = {" ".join(cast[ident].split()).casefold() for ident in ids}
            for label, _ in spoken_lines(scene["prompt"]):
                name = " ".join(label.split()).casefold()
                if name not in names:
                    raise RuntimeError(f"씬 {index}의 발화자를 해당 씬의 확정 배역 이름으로 지정하세요.")
            location = raw.get("locationId")
            if "locationId" not in raw or (location is None and len(locations) == 1) or (location is not None and (
                    not isinstance(location, str) or location not in locations)):
                raise RuntimeError(f"씬 {index}의 배경 장소를 확정된 장소 ID로 지정하세요.")
            scene["characterIds"] = ids
            scene["locationId"] = location
            used.update(ids)
        if used != set(cast):
            missing = ", ".join(cast[ident] for ident in cast if ident not in used)
            raise RuntimeError(f"시나리오에 확정 배역이 누락됐습니다 ({missing}).")
    if studio_timing or movie_context is not None:
        authored = '\n'.join((title, summary if dialogue_source is None else dialogue_source))
        lengths = movie_scene_durations(scenes, duration, authored)
        for index, (raw, scene, seconds) in enumerate(zip(scenes, normalized, lengths), 1):
            scene["durationSeconds"] = seconds
            for key in ("openingState", "endingState"):
                state = raw.get(key)
                if not isinstance(state, str) or not state.strip() or len(state) > 500:
                    raise RuntimeError(f"씬 {index}의 {key}에 인물·소품의 상태를 1~500자로 작성하세요.")
                scene[key] = state.strip()
            transition = raw.get("storyTransition")
            if transition not in ("cut", "continue") or index == 1 and transition != "cut":
                raise RuntimeError(f"씬 {index}의 storyTransition을 확인하세요. 첫 씬은 cut이어야 합니다.")
            scene["storyTransition"] = transition
    from ..audio.voice_diagnostics import log_scenario_voice_trace
    log_scenario_voice_trace(request_id, scenes, normalized)
    return normalized
