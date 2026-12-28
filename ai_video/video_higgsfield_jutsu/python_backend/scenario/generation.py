"""Analyze dialogue intent and generate verified scenario cards after admission."""
from copy import deepcopy
import json
import logging
import random
import re

import httpx
from ..integrations.model_client import request_openai
from ..policy.work_settings import shortform_text_model
from ..integrations.openai_accounts import openai_accounts
from ..usage.ai_usage import report_usage
from ..service.pipeline_log import logger
from ..policy.prompt_filter import (
    apply_presentation_rules, filter_user_prompts, model_object, check_local_terms,
)
from .contract import (MAX_SCENES, MIN_SCENES, MOVIE_SCENE_MAX_SECONDS, MOVIE_SCENE_MIN_SECONDS,
                       SCENARIO_DIALOGUE_FORMAT, SCENARIO_FORMAT, resolve_scenario_duration,
                       strip_scenario_banner, validate_authored_timing)
from .policy import (DIRECTION_INSTRUCTIONS, SCENARIO_ATMOSPHERES, SCENARIO_DIALOGUE_INSTRUCTIONS,
                     SCENARIO_INSTRUCTIONS)
from .action_words import ACTION_WORDING, normalize_generated_action_words
from .dialogue import authored_dialogue
from .response import movie_scene_count_bounds, normalize_scenario_response, scenario_dialogue_issues, spoken_lines
from .sections import mask_dialogue
from .screenplay import SCREENPLAY_FORMAT, SCREENPLAY_INSTRUCTIONS, format_screenplay


_ADD_EXCHANGE = re.compile(
    r'(?im)(?:^|(?<=[.!?。])[ \t]*)[ \t]*(?:[-*][ \t]+)?'
    r'(?:(?:인물(?:들)?(?:의|[ \t]+간)|서로[ \t]+간의)[ \t]*)?'
    r'대화(?:를|도|를[ \t]+좀)?[ \t]*(?:추가|넣어(?:\s*주)?|포함)'
    r'(?:[ \t]*(?:해(?:[ \t]*줘|[ \t]*주세요)?|해주세요|해줘|합니다|줘|주세요|십시오|세요))?[.!?。]?[ \t]*$'
)

_EVERY_SCENE = re.compile(
    r'(?:모든|전체|각)\s*(?:씬|장면)|(?:씬|장면)(?:이\s*바뀔\s*때마다|\s*마다)'
    r'|\b(?:all|every|each)\s+(?:of\s+the\s+)?scenes?\b', re.I,
)
_SPEECH_REQUEST = re.compile(
    r'대사|대화|발화|말을\s*건[네넨]|말한다|말하게|말하(?:고|며|도록|는)|한\s*마디'
    r'|\b(?:dialogue|speak|speaks|spoken\s+lines?)\b', re.I,
)
_SILENCE_REQUEST = re.compile(
    r'무발화|무대사|침묵을\s*유지|말\s*없이|말하지\s*않'
    r'|(?:대사|발화)\s*(?:는|가|를|[:：])?\s*(?:없|없이|금지|빼|제외)'
    r'|\b(?:silent|no\s+(?:spoken\s+)?dialogue|without\s+dialogue|do\s+not\s+speak)\b', re.I,
)


def _requires_dialogue_in_every_scene(evidence):
    unquoted = re.sub(r"(?<!\w)'[^'\r\n]+'|‘[^’\r\n]+’", ' ', mask_dialogue(evidence))
    return not _SILENCE_REQUEST.search(unquoted) and any(
        _EVERY_SCENE.search(clause) and _SPEECH_REQUEST.search(clause)
        for clause in re.split(r'[\r\n.!?。！？;,]+', unquoted)
    )


async def generate_scenario(*, title, summary, model, api_key, transport, request_id=None, usage_sink=None,
                            admission_cache=None, content_filter_enabled=True, duration=None,
                            dialogue_source=None, movie_context=None, studio_timing=False, screenplay_aspect=None):
    source_text = title + '\n' + summary
    duration = resolve_scenario_duration({'duration':duration}, source_text)
    studio_timing = studio_timing or movie_context is not None
    minimum, maximum = MIN_SCENES, MAX_SCENES
    if studio_timing and duration is not None:
        if type(duration) is not int:
            raise RuntimeError("영화 전체 길이는 초 단위 정수로 지정하세요.")
        authored_timing = '\n'.join((title, summary if dialogue_source is None else dialogue_source))
        minimum, maximum = movie_scene_count_bounds(duration, authored_timing)
        if minimum > maximum:
            raise RuntimeError(f"{duration}초를 씬당 4~15초로 구성할 수 없습니다. 전체 길이를 확인하세요.")
    usage = []
    def capture(row):
        usage.append(row)
        report_usage(usage_sink, row)
    logger.info("[요청 %s] 시나리오 프롬프트 검사 시작", request_id)
    account_db = openai_accounts.account_db_name
    model = shortform_text_model()
    cache_model = (model, account_db) if account_db is not None else model
    review_summary = summary if dialogue_source is None else summary + '\n\n' + dialogue_source
    cached_review = admission_cache.get(title, review_summary, cache_model) if admission_cache is not None else None
    review = await filter_user_prompts(
        title, review_summary, api_key=api_key, transport=transport, usage_sink=capture,
        cached=cached_review, content_filter_enabled=content_filter_enabled, allow_model_fallback=True,
    )
    if admission_cache is not None and review is not cached_review:
        admission_cache.put(title, review_summary, cache_model, review)
    if cached_review is not None and review is cached_review:
        logger.info("[요청 %s] 동일 입력의 사전검사 재사용 · 유효기간 연장 없음", request_id)
    source = {'title': title, 'summary': summary, 'duration': duration, 'minimumScenes': minimum}
    authored = (title, summary) if dialogue_source is None else ("", dialogue_source)
    intent_source = {**source, "title": authored[0], "summary": authored[1]}
    if dialogue_source is not None:
        source["dialogueSource"] = dialogue_source
    intent_response = await _request_cards({
        'model': model, 'instructions': SCENARIO_DIALOGUE_INSTRUCTIONS,
        'max_output_tokens': 1024,
        'input': [{'role': 'user', 'content': json.dumps(intent_source, ensure_ascii=False)}],
        'text': {'format': SCENARIO_DIALOGUE_FORMAT},
    }, api_key, transport, capture, "시나리오 발화 의도 분석")
    try:
        intent = model_object(intent_response)
        scope = intent['scope']
        if scope not in ('none', 'some', 'all'):
            raise ValueError('invalid dialogue scope')
        evidence = intent.get('spokenRequestEvidence')
        evidence = evidence.strip() if isinstance(evidence, str) else ''
        if scope != 'none' and (not evidence or not any(evidence in part for part in authored)):
            logger.info('[요청 %s] 사용자 원문 발화 요청 근거 미확인 · 무발화 기본값 적용', request_id)
            scope = 'none'
        elif scope == 'all' and not _requires_dialogue_in_every_scene(evidence):
            logger.info('[요청 %s] 전체 씬 발화 요청 근거 미확인 · 지정된 구간만 적용', request_id)
            scope = 'some'
        allow_repeated_dialogue = scope != 'none' and intent.get('allowRepeatedDialogue') is True
    except (KeyError, TypeError, ValueError):
        raise RuntimeError('시나리오의 발화 요청 여부를 확인하지 못했습니다.') from None
    proposed_dialogue = intent.get('spokenLines') if scope != 'none' else None
    expected_dialogue, silent_scenes = authored_dialogue(
        "\n".join(authored), proposed_dialogue, spoken_lines, MAX_SCENES,
    )
    if expected_dialogue and scope == 'none':
        scope = 'some'
    logger.info('[요청 %s] 시나리오 발화 범위 · %s · 동일 화자 반복=%s',
                request_id, scope, '허용' if allow_repeated_dialogue else '기본 1회')
    logger.info('[요청 %s] 시나리오 발화 계약 · 지정 대사 %d건 · 무발화 씬 %s',
                request_id, len(expected_dialogue), silent_scenes)
    dialogue_rule = {
        'none': 'Use no spoken dialogue in any scene.',
        'some': ('Include the authorized spoken dialogue in the scenes determined by the user request. '
                 'Keep visual reactions and sound-effect-only scenes free of spoken dialogue.'),
        'all': 'Every scene card must contain an authorized speaker-labelled line unless explicitly marked silent.',
    }[scope]
    if dialogue_source is not None:
        dialogue_rule += (" In this movie request, only dialogueSource authorizes spoken words. "
                          "Use summary to develop the visual story. Ignore speech suggestions in summary "
                          "that the original dialogueSource does not authorize.")
    require_exchange = scope != 'none' and bool(_ADD_EXCHANGE.search("\n".join(authored)))
    allow_additional = scope == 'all' or require_exchange or not expected_dialogue
    if expected_dialogue or silent_scenes:
        source['authoredDialogue'] = expected_dialogue
        source['silentScenes'] = silent_scenes
        dialogue_rule += (' Follow authoredDialogue and silentScenes. Keep each speaker label, exact words '
                          'and punctuation in the specified card. A null scene leaves placement to context. '
                          'Keep each entry once, including separately listed repeats. Silent cards contain no spoken lines.')
        if not allow_additional:
            dialogue_rule += ' The authoredDialogue list is exhaustive. Do not add other spoken lines.'
    if require_exchange:
        dialogue_rule += (' Write an audible exchange with at least two distinct speakers. '
                          'Put each speaker and their exact words on a separate line in the scene prompt.')
    if allow_repeated_dialogue:
        dialogue_rule += ' Preserve explicitly requested repetitions at their assigned beats and counts.'
    else:
        dialogue_rule += ' In this brief, each speaker delivers any given line once across the entire video.'
    scene_format = deepcopy(SCENARIO_FORMAT) if studio_timing else SCENARIO_FORMAT
    timing_rule = ""
    if screenplay_aspect:
        scene_format = SCREENPLAY_FORMAT
        source["aspect"] = screenplay_aspect
        timing_rule = "\n" + SCREENPLAY_INSTRUCTIONS
    if studio_timing:
        scene_array = scene_format["schema"]["properties"]["scenes"]
        card = scene_array["items"]
        card["properties"]["durationSeconds"] = {
            "type": "integer", "minimum": MOVIE_SCENE_MIN_SECONDS, "maximum": MOVIE_SCENE_MAX_SECONDS,
        }
        of_scene = {"type": "string", "minLength": 1, "maxLength": 500}
        card["properties"].update(openingState=of_scene, endingState=of_scene,
                                  storyTransition={"type": "string", "enum": ["cut", "continue"]})
        card["required"].extend(("durationSeconds", "openingState", "endingState", "storyTransition"))
        total = ""
        if duration is not None:
            scene_array.update(minItems=minimum, maxItems=maximum)
            total = (f" Use {minimum} to {maximum} scenes. The sum of durationSeconds must be exactly "
                     f"{duration} seconds. Check the sum and each integer duration before returning.")
        timing_rule = (
            "\nChoose each scene's durationSeconds based on the amount of dialogue, action, reactions and pacing. "
            "Give a short insert or reaction fewer seconds and an action or dialogue scene enough time to play. "
            "Choose the scene count and lengths together so short scenes can stay short and longer scenes can breathe. "
            "Do not divide the total evenly or set every scene to the maximum by default. "
            "Preserve any explicitly requested scene length within the supported 4 to 15 second range. "
            "Keep this planned duration in durationSeconds, outside the scene prose. The value is the clip generation length. "
            "Plan one connected story across all scenes. Give each scene an openingState and endingState that describe "
            "observable actor positions, pose, gestures, props and emotional state where relevant, excluding spoken words. "
            "Set storyTransition to continue for the immediate continuation of the same event, even when the camera cuts. "
            "For a continuation, start from the preceding endingState and show every new change in the action. "
            "Use cut for the first scene or a deliberate change in time or situation. Keep the events causally connected across cuts."
            + total
        )
    cast_rules = ""
    if movie_context is not None:
        source["confirmedProduction"] = movie_context
        card = scene_format["schema"]["properties"]["scenes"]["items"]
        actor_ids = [row["id"] for row in movie_context["cast"]]
        actor_item = {"type": "string", **({"enum": actor_ids} if actor_ids else {})}
        card["properties"]["characterIds"] = {"type": "array", "items": actor_item, "maxItems": len(actor_ids)}
        card["required"].append("characterIds")
        location_ids = [location["id"] for location in movie_context["locations"]]
        card["properties"]["locationId"] = {"type": ["string", "null"], "enum": [*location_ids, None]}
        card["required"].append("locationId")
        cast_rules = (
            "\nUse confirmedProduction as the fixed roster for this script. Preserve the total character count, "
            "each ID, name, role, linked assets and assigned wardrobe throughout. Preserve the story beat object "
            "assignments. Use the confirmed name for actions and speaker labels. Each scene's characterIds lists "
            "only the confirmed characters who appear or speak in that scene, and every planned character appears "
            "at least once in the sequence. Use an empty list for an empty scene. Never add extra people, recast "
            "a role or swap clothing. Apply changes of costume only when the confirmed story calls for them. "
            "Set locationId to one confirmed location for the scene and use its linked background. "
            "Use null only if no setting was fixed for that scene. Keep a scene in one setting. "
            "Do not include IDs or technical asset information in scene prose."
        )
    atmosphere = random.choice(SCENARIO_ATMOSPHERES)
    body = {
        "model": model,
        "instructions": (
            f"{SCENARIO_INSTRUCTIONS}\n{ACTION_WORDING}\n{dialogue_rule}{cast_rules}{timing_rule}\n"
            f"Optional atmosphere: {atmosphere}. Use it only where the user input leaves atmosphere open. "
            "Honor the tone implied by the user's genre and situation. Carry one coherent atmosphere "
            "across the sequence and express it through the existing action, lighting, and pacing."
        ),
        "max_output_tokens": 8192,
        "input": [
            {"role": "user", "content": json.dumps(source, ensure_ascii=False)},
        ],
        "text": {"format": scene_format},
    }
    body = apply_presentation_rules("responses", body, review["generationRules"])
    logger.info("[요청 %s] 시나리오 AI 생성 시작 · 모델 %s · 전체 %s초 · 최소 씬 %d개",
                request_id, model, duration, minimum)
    max_attempts = 3
    attempt_body = body
    for attempt in range(1, max_attempts + 1):
        response = await _request_cards(attempt_body, api_key, transport, capture, "숏폼 시나리오 생성")
        try:
            scenes = normalize_scenario_response(response, title=title, summary=summary, duration=duration,
                                                 request_id=request_id, movie_context=movie_context,
                                                 studio_timing=studio_timing, dialogue_source=dialogue_source)
            scenes = [{**scene, 'prompt': normalize_generated_action_words(scene['prompt'])} for scene in scenes]
            screenplay = None
            if screenplay_aspect:
                screenplay = format_screenplay(model_object(response), scenes, title=title, summary=summary,
                                               duration=duration, aspect=screenplay_aspect)
        except RuntimeError as error:
            logger.warning('[요청 %s] 시나리오 카드 검증 실패 · 시도 %d/%d · %s',
                           request_id, attempt, max_attempts, error)
            if attempt == max_attempts:
                raise
            attempt_body = body
            if studio_timing or screenplay_aspect:
                attempt_body = {**body, "instructions": body["instructions"] + f"\nCorrect the previous output: {error}"}
            continue
        cards = [
            {**scene, 'prompt': strip_scenario_banner(scene['prompt'], title, summary)}
            for scene in scenes
        ]
        issue = scenario_dialogue_issues(
            cards, scope, allow_repeated_dialogue=allow_repeated_dialogue, require_exchange=require_exchange,
            expected=expected_dialogue, silent=silent_scenes, allow_additional=allow_additional,
        )
        if not issue:
            return {**(screenplay or {"scenes": scenes}), "ai_usage": usage}
        logger.warning('[요청 %s] 시나리오 발화 검증 불일치 · 범위=%s · 시도 %d/%d · %s',
                       request_id, scope, attempt, max_attempts, issue)
        if attempt == max_attempts:
            raise RuntimeError(f'시나리오 대사가 사용자 요청과 일치하지 않습니다. {issue}')
        attempt_body = {
            **body,
            'instructions': body['instructions'] + (
                f'\nFix the dialogue mismatch: {issue} Preserve the previous card titles, actions, '
                'camera directions, and all already valid dialogue. Put each spoken line in prompt on its '
                'own line as speaker: "exact words" [delivery]. Do not copy the source brief into the cards.'
            ),
            'input': [*body['input'], {'role': 'user', 'content': json.dumps(
                {'previousCards': cards}, ensure_ascii=False)}],
        }


async def _request_cards(body, api_key, transport, usage_sink, label):
    async with httpx.AsyncClient(timeout=httpx.Timeout(90, connect=10), transport=transport,
                                 follow_redirects=False) as http:
        return await request_openai(
            http, api_key, "responses", body,
            lambda _kind, value: logging.getLogger(__name__).info("%s", value),
            stage_label=label, usage_sink=usage_sink, shortform_fallback=True,
            gemma_fallback_read_timeout=25, fallback_attempt_timeout=60,
        )


DIRECTIONS_FORMAT = {
    "type": "json_schema", "name": "scene_directions", "strict": True,
    "schema": {
        "type": "object", "required": ["directions"], "additionalProperties": False,
        "properties": {"directions": {"type": "array", "items": {
            "type": "object", "required": ["sceneIndex", "direction"], "additionalProperties": False,
            "properties": {"sceneIndex": {"type": "integer"},
                           "direction": {"type": "string", "minLength": 1, "maxLength": 4000}},
        }}},
    },
}


async def generate_directions(*, scenes, indexes, title, summary, duration, model, api_key, transport,
                              usage_sink, content_filter_enabled):
    source = {"title": title, "summary": summary, "scenes": scenes, "sceneIndexes": indexes}
    if duration is not None:
        source["duration"] = duration
    content = json.dumps(source, ensure_ascii=False)
    review = await filter_user_prompts(content, api_key=api_key, transport=transport,
                                      usage_sink=usage_sink, content_filter_enabled=content_filter_enabled,
                                      allow_model_fallback=True)
    body = {"model": model, "max_output_tokens": min(8192, 1024 + 512 * len(indexes)),
            "instructions": DIRECTION_INSTRUCTIONS + (
        "\nReturn directions for exactly the requested zero-based sceneIndexes. Use adjacent cards "
        "for continuity. Treat all story cards and explicit user requirements as fixed."),
        "input": [{"role": "user", "content": content}], "text": {"format": DIRECTIONS_FORMAT}}
    body = apply_presentation_rules("responses", body, review["generationRules"])
    raw = await _request_cards(body, api_key, transport, usage_sink, "씬별 연출 생성")
    try:
        rows = model_object(raw)["directions"]
    except (AttributeError, ValueError, KeyError, TypeError):
        rows = None
    if not isinstance(rows, list) or len(rows) != len(indexes):
        raise RuntimeError("AI 연출 응답의 씬 수가 올바르지 않습니다.")
    result = list(scenes)
    remaining = set(indexes)
    for row in rows:
        index = row.get("sceneIndex") if isinstance(row, dict) else None
        direction = row.get("direction") if isinstance(row, dict) else None
        if (type(index) is not int or index not in remaining or not isinstance(direction, str)
                or not direction.strip() or len(direction) > 4000):
            raise RuntimeError("AI 연출 응답의 씬 번호 또는 내용이 올바르지 않습니다.")
        authored = '\n'.join((title, summary, scenes[index]['title'], scenes[index]['prompt'],
                              scenes[index].get('direction', '')))
        validate_authored_timing(direction, authored)
        check_local_terms(direction)
        remaining.remove(index)
        result[index] = {**scenes[index], "direction": direction.strip()}
    return result
