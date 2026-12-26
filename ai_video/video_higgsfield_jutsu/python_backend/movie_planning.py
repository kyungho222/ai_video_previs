"""Structured planning for the movie studio, using the shared Gemma gateway."""

import json
import logging
import re

import httpx
from fastapi import HTTPException

from .integrations.model_client import request_openai
from .policy.prompt_filter import (
    TEXT_ONLY_INPUT_GUARD, PromptFilterError,
    apply_presentation_rules, filter_user_prompts, model_object,
)


PLAN_MODEL = "gemma4-26b-a4b-it"
BRIEF_LIMIT = 1500
PLAN_LIMIT = 4000
DEFAULT_DURATION = 60
ASPECTS = ("16:9", "9:16", "1:1", "3:4", "4:3")
OPTION_FIELDS = (
    "genre", "visualStyle", "cast", "setting", "mood", "ending", "requirements",
)
log = logging.getLogger(__name__)


def object_schema(**properties):
    return {"type": "object", "properties": properties, "required": list(properties),
            "additionalProperties": False}


def text(limit, *, empty=False):
    return {"type": "string", "minLength": int(not empty), "maxLength": limit}


def array(items, limit, *, minimum=0):
    return {"type": "array", "items": items, "minItems": minimum, "maxItems": limit}


ID = text(40)
ASSET = {"type": ["string", "null"], "maxLength": 36}
PLAN_FIELDS = {
    "title": text(120),
    "targetDuration": {"type": "integer", "minimum": 10, "maximum": 600},
    "genres": array(text(60), 6, minimum=1),
    "visualStyle": text(120),
    "aspectRatio": {"type": "string", "enum": list(ASPECTS)},
    "theme": text(200),
    "mood": text(200),
    "logline": text(240),
    "planningIntent": text(500),
    "synopsis": text(1400),
    "characters": array(object_schema(
        id=ID, name=text(80), role=text(120), appearance=text(240), personality=text(240),
        relationships=text(240, empty=True), motivation=text(240), emotionalArc=text(240),
        assetId=ASSET, voiceAssetId=ASSET, wardrobeAssetIds=array(ID, 16),
    ), 16),
    "locations": array(object_schema(
        id=ID, name=text(80), features=text(240), timeOfDay=text(100), season=text(100),
        weather=text(100), mood=text(120), narrativeRole=text(240), assetId=ASSET,
    ), 12),
    "props": array(object_schema(
        id=ID, name=text(80), quantity={"type": "integer", "minimum": 1, "maximum": 99},
        narrativeRole=text(240), assetId=ASSET,
    ), 16),
    "storyBeats": array(object_schema(
        id=ID, order={"type": "integer", "minimum": 1, "maximum": 24}, title=text(100),
        type=text(80), estimatedDuration={"type": "integer", "minimum": 1, "maximum": 600},
        description=text(380), characterIds=array(ID, 16),
        locationId={"type": ["string", "null"], "maxLength": 40}, propIds=array(ID, 16),
        startEmotion=text(80), endEmotion=text(80), cause=text(200, empty=True),
        nextCondition=text(200, empty=True),
    ), 24, minimum=1),
    "emotionFlow": array(text(80), 24, minimum=1),
    "audioDirection": object_schema(
        dialogueStyle=text(180), silence=text(180), ambience=text(180), effects=text(180),
        musicMood=text(180), musicArc=text(180),
    ),
}
PLAN_GROUPS = {
    "overview": ("title", "genres", "visualStyle", "aspectRatio", "theme", "mood",
                 "logline", "planningIntent", "synopsis"),
    "world": ("characters", "locations", "props", "storyBeats", "emotionFlow"),
    "beats": ("storyBeats", "emotionFlow"),
    "audio": ("audioDirection",),
}

PLAN_INSTRUCTIONS = TEXT_ONLY_INPUT_GUARD + """\n\n
Write all user-facing values in natural Korean (한국어), regardless of the language of the input or
the existing plan. This applies to the title, genres, visual style, logline, synopsis, cast and
location descriptions, story beat labels and events, emotions and audio direction, including partial
regeneration. Translate descriptive options into Korean while preserving their meaning. Preserve
proper names and any exact spelling the user requires. Keep JSON keys, IDs, asset UUIDs, numeric
values and aspect ratios in their original format.
Honor explicit options and fill missing fields from the brief. Respect the requested total running
time. Build a complete cause-and-effect story.
Use as many story beats as the story needs. Assign positive whole seconds that sum to targetDuration;
do not turn beats into clips, shots or camera plans. Musical direction is for post-production.
Describe whether speech serves the story without writing dialogue lines, camera directions,
storyboards, prompts for image/video models, or previs instructions.
Use unique IDs within each entity list and reference those exact IDs in beats. Return empty lists
where applicable. Set asset links to null if there is no clear match among supplied project assets.
Copy asset UUIDs only from the supplied list and use them with the appropriate role. Voice assets
are separate from character images. Keep established IDs when regenerating part of an existing plan.
Use a unique name for each character and at most one character image per role. Do not reuse a character image
across different roles. Match the brief's cast count even if some roles have no image. When the brief
leaves the count open, use the selected character assets as the starting cast. Link a supplied
object asset in wardrobeAssetIds only when the character wears that identified item. Attach multiple items
to one character when appropriate. Use an empty list when no wardrobe asset is identified. Do not duplicate those
items in props. For each character, describe any fixed wardrobe in an explicit wearing clause within appearance.
Keep costume changes in the relevant story beat and preserve the character's assigned asset.
"""


def planning_options(value):
    if not isinstance(value, dict) or set(value) - {*OPTION_FIELDS, "targetDuration", "aspectRatio"}:
        raise ValueError("지원하는 기획 설정을 선택하세요.")
    duration = value.get("targetDuration", DEFAULT_DURATION)
    if type(duration) is not int or not 10 <= duration <= 600:
        raise ValueError("목표 러닝타임은 10~600초의 정수로 입력하세요.")
    result = {"targetDuration": duration}
    aspect = value.get("aspectRatio")
    if aspect:
        if aspect not in ASPECTS:
            raise ValueError("기획 화면 비율을 확인하세요.")
        result["aspectRatio"] = aspect
    for key in OPTION_FIELDS:
        raw = value.get(key, "")
        if not isinstance(raw, str) or len(raw.strip()) > {"genre": 60, "visualStyle": 120, "mood": 200}.get(key, 360):
            raise ValueError(f"기획 설정의 입력 길이를 확인하세요 ({key}).")
        if raw.strip():
            result[key] = raw.strip()
    return result


def check_value(schema, value, path):
    kind = schema["type"]
    if isinstance(kind, list):
        if value is None:
            return
        kind = "string"
    if kind == "string":
        valid = (isinstance(value, str)
                 and schema.get("minLength", 0) <= len(value.strip()) <= schema.get("maxLength", 600)
                 and ("enum" not in schema or value in schema["enum"]))
    elif kind == "integer":
        valid = type(value) is int and schema["minimum"] <= value <= schema["maximum"]
    elif kind == "array":
        valid = isinstance(value, list) and schema["minItems"] <= len(value) <= schema["maxItems"]
        if valid:
            for index, row in enumerate(value, 1):
                check_value(schema["items"], row, f"{path}[{index}]")
    else:
        valid = isinstance(value, dict) and value.keys() == schema["properties"].keys()
        if valid:
            for key, child in schema["properties"].items():
                check_value(child, value[key], f"{path}.{key}")
    if not valid:
        raise ValueError(f"기획 데이터 형식을 확인하세요 ({path}).")


def validate_plan(plan, assets, *, target_duration=None):
    if isinstance(plan, dict) and isinstance(plan.get("characters"), list):
        for actor in plan["characters"]:
            if isinstance(actor, dict) and "wardrobe" in actor:
                check_value(text(240, empty=True), actor["wardrobe"], "plan.characters.wardrobe")
        schema_plan = {**plan, "characters": [
            {"wardrobeAssetIds": [], **{key: value for key, value in row.items() if key != "wardrobe"}}
            if isinstance(row, dict) else row
            for row in plan["characters"]]}
    else:
        schema_plan = plan
    check_value(object_schema(**PLAN_FIELDS), schema_plan, "plan")
    assets_by_id = {asset.get("id"): asset.get("role") for asset in assets}
    entities = {}
    for key, role in (("characters", "character"), ("locations", "background"), ("props", "object")):
        rows = plan[key]
        entities[key] = {row["id"] for row in rows}
        if len(entities[key]) != len(rows):
            raise ValueError(f"기획 객체의 ID가 중복되었습니다 ({key}).")
        for row in rows:
            for field, expected in (("assetId", role), ("voiceAssetId", "audio")):
                ident = row.get(field)
                if ident is not None and assets_by_id.get(ident) != expected:
                    raise ValueError(f"프로젝트에서 선택된 {expected} 에셋만 연결할 수 있습니다.")
    wardrobe_links = [ident for actor in plan["characters"] for ident in actor.get("wardrobeAssetIds", ())]
    cast_links = [actor["assetId"] for actor in plan["characters"] if actor["assetId"]]
    if len(set(wardrobe_links)) != len(wardrobe_links) or any(
            assets_by_id.get(ident) != "object" for ident in wardrobe_links):
        raise ValueError("등록된 의상 에셋의 착용 배역을 하나씩 지정하세요.")
    if len(set(cast_links)) != len(cast_links):
        raise ValueError("같은 캐릭터 에셋을 여러 배역에 연결할 수 없습니다.")
    beats = plan["storyBeats"]
    if len({beat["id"] for beat in beats}) != len(beats):
        raise ValueError("이야기 구간의 ID가 중복되었습니다.")
    for position, beat in enumerate(beats, 1):
        if beat["order"] != position:
            raise ValueError("이야기 구간은 1부터 순서대로 이어져야 합니다.")
        if (set(beat["characterIds"]) - entities["characters"]
                or set(beat["propIds"]) - entities["props"]
                or beat["locationId"] is not None and beat["locationId"] not in entities["locations"]):
            raise ValueError("이야기 구간의 인물·장소·소품 연결을 확인하세요.")
    if (sum(beat["estimatedDuration"] for beat in beats) != plan["targetDuration"]
            or target_duration is not None and plan["targetDuration"] != target_duration):
        raise ValueError("이야기 구간의 예상 시간 합계가 목표 러닝타임과 일치해야 합니다.")


def _verify_korean_narrative(result):
    narrative = [result[key] for key in ("logline", "planningIntent", "synopsis") if key in result]
    narrative.extend(beat["description"] for beat in result.get("storyBeats", ()))
    narrative.extend(result.get("audioDirection", {}).values())
    if any(not re.search(r"[가-힣]", value) for value in narrative):
        raise HTTPException(502, "Gemma 기획 결과의 한국어 서술을 확인하지 못했습니다. 다시 생성해 주세요.")


async def generate_movie_plan(service, *, title, brief, options, assets, current=None, group=None, usage_sink=None):
    api_key = service.config.get("OPENAI_API_KEY")
    fields = PLAN_FIELDS if group is None else {name: PLAN_FIELDS[name] for name in PLAN_GROUPS[group]}
    result_format = {"type": "json_schema", "name": "movie_plan", "strict": True,
                     "schema": object_schema(**fields)}
    source = {"title": title, "brief": brief, "options": options, "assets": assets}
    if group is not None:
        source.update(regenerate=list(fields), currentPlan=current)
    try:
        async with service.slots:
            review = await filter_user_prompts(
                title or "", brief, *(options.get(key) for key in OPTION_FIELDS),
                api_key=api_key, transport=service.transport, usage_sink=usage_sink, shortform=False,
            )
            body = {
                "model": PLAN_MODEL, "instructions": PLAN_INSTRUCTIONS,
                "input": [{"role": "user", "content": json.dumps(source, ensure_ascii=False)}],
                "text": {"format": result_format}, "max_output_tokens": 5600,
            }
            body = apply_presentation_rules("responses", body, review["generationRules"])
            async with httpx.AsyncClient(timeout=httpx.Timeout(60, connect=10),
                                         transport=service.transport, follow_redirects=False) as http:
                response = await request_openai(
                    http, api_key, "responses", body, lambda _kind, value: log.info("%s", value),
                    stage_label="영화 기획안 생성", allow_fallback=False, usage_sink=usage_sink, shortform=False,
                )
    except PromptFilterError as error:
        raise HTTPException(error.status_code, str(error)) from None
    except (ValueError, RuntimeError, httpx.HTTPError) as error:
        log.warning("영화 기획안 생성 실패 · %s", type(error).__name__)
        raise HTTPException(502, "Gemma 기획안 생성에 실패했습니다. 모델 연결을 확인하세요.") from None

    try:
        result = model_object(response)
        for actor in result.get("characters", ()):
            if isinstance(actor, dict):
                actor.setdefault("wardrobeAssetIds", [])
        check_value(result_format["schema"], result, "plan")
        _verify_korean_narrative(result)
        if group and current and "characters" in result:
            previous = {row["id"]: row for row in current["characters"]}
            for row in result["characters"]:
                prior = previous.get(row["id"], {})
                for key in ("wardrobe", "wardrobeAssetIds"):
                    if prior.get(key):
                        row[key] = prior[key]
        plan = {**(current or {}), **result}
        if group is None:
            plan["targetDuration"] = options["targetDuration"]
        if "aspectRatio" in options and group in (None, "overview"):
            plan["aspectRatio"] = options["aspectRatio"]
        validate_plan(plan, assets, target_duration=options["targetDuration"])
    except (AttributeError, KeyError, TypeError, ValueError) as error:
        log.warning("영화 기획 응답 형식 또는 참조 검증 실패 · %s", type(error).__name__)
        raise HTTPException(502, "Gemma 기획안의 형식, 객체 연결 또는 예상 시간 합계를 확인하지 못했습니다.") from None
    return {"plan": plan}
