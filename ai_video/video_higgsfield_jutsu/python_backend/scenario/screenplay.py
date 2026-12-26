"""Structured scenario output for the console's screenplay format."""
from copy import deepcopy
from math import isfinite

from ..policy.prompt_filter import check_local_terms
from .contract import SCENARIO_FORMAT, scenario_time_issues
from .response import spoken_lines

SCREENPLAY_FORMAT = deepcopy(SCENARIO_FORMAT)
SCREENPLAY_FORMAT["name"] = "shortform_screenplay"
schema = SCREENPLAY_FORMAT["schema"]
scenes_schema = schema["properties"]["scenes"]["items"]
scenes_schema["properties"].update(
    startSeconds={"type": "number", "minimum": 0},
    endSeconds={"type": "number", "exclusiveMinimum": 0},
    delivery={"type": "string", "maxLength": 500},
    sound={"type": "string", "maxLength": 500},
)
scenes_schema["required"].extend(("startSeconds", "endSeconds", "delivery", "sound"))
for key in ("genre", "style", "setting"):
    schema["properties"][key] = {"type": "string", "minLength": 1, "maxLength": 300}
for key in ("characters", "audio", "directionNotes"):
    schema["properties"][key] = {
        "type": "array", "maxItems": 12,
        "items": {"type": "string", "minLength": 1, "maxLength": 300},
    }
schema["required"].extend(("genre", "style", "setting", "characters", "audio", "directionNotes"))

SCREENPLAY_INSTRUCTIONS = """
For the screenplay format use the exact supplied total duration in seconds. Set startSeconds
and endSeconds on every scene. Start at zero, make each start equal the preceding end,
and end at the total duration. Preserve user-specified scene times. Keep scene titles free
of numbers and timestamp suffixes. In prompt write visible actions and keep any authorized
quoted dialogue on its own line with the speaker label. Put vocal performance in delivery,
without repeating the quoted words. Leave delivery empty for a scene without spoken dialogue.
Put nonverbal audio cues in sound and the scene's camera, lighting and staging in direction.
Always provide direction. Return no Markdown headings, bullets or footer inside the cards.
Do not copy the input brief. Supply genre, visual style and location separately as genre,
style and setting. List the characters and their known look or wardrobe in characters.
Use audio for shared music and sound instructions and directionNotes for shared visual
continuity and dialogue constraints. Do not put spoken lines in any of these lists.
Only add music when requested. Honor a request for no music. Write all descriptive text in Korean.
""".strip()


def _line(value, limit):
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        raise RuntimeError("각본의 공통 설정 또는 씬 연출 형식이 올바르지 않습니다.")
    return " ".join(value.split())


def _bullets(values):
    return "\n".join("- " + value.removeprefix("- ") for value in values)


def format_screenplay(data, scenes, *, title, summary, duration, aspect):
    """Return the readable screenplay and editable cards used by the existing console."""
    entries = []
    previews = ["# " + title.strip()]
    for index, (raw, card) in enumerate(zip(data["scenes"], scenes), 1):
        start, end = raw.get("startSeconds"), raw.get("endSeconds")
        if any(type(value) not in (int, float) or not isfinite(value) for value in (start, end)) or not 0 <= start < end <= duration:
            raise RuntimeError(f"씬 {index}의 시작과 종료 시간을 전체 길이 안에서 지정하세요.")
        heading = f"## 씬 {index}. {card['title']} ({start:g}~{end:g}초)"
        parts = [heading, card["prompt"]]
        speaks = any(spoken_lines(card["prompt"]))
        if not speaks:
            parts.append("발화: 없음.")
        for key, label in (("delivery", "발성"), ("sound", "효과음")):
            value = raw.get(key, "")
            if not isinstance(value, str) or len(value) > 500:
                raise RuntimeError(f"씬 {index}의 {label} 형식을 확인하세요.")
            if value.strip() and (key != "delivery" or speaks):
                parts.append(label + ": " + value.strip())
        direction = _line(card.get("direction"), 4000)
        entries.append({**card, "prompt": "\n\n".join(parts), "direction": direction})
        previews.append("\n\n".join([*parts, "씬 연출: " + direction]))
    if issues := scenario_time_issues(entries, duration, title + "\n" + summary):
        kinds = ", ".join(dict.fromkeys(issue["kind"] for issue in issues))
        raise RuntimeError(f"각본의 씬 시간은 사용자 지정 구간을 유지하며 0~{duration:g}초를 채워야 합니다 ({kinds}).")

    settings = [f"영상 길이: {duration:g}초", f"화면 비율: {aspect}"]
    settings.extend(label + ": " + _line(data.get(key), 300)
                    for key, label in (("genre", "장르"), ("style", "영상 스타일"), ("setting", "배경")))
    sections = [("기본 설정", "기본 설정", settings)]
    for key, display, internal in (
        ("characters", "캐릭터 설정", "캐릭터"), ("audio", "음악 및 음향", "음악"),
        ("directionNotes", "공통 연출 지침", "음성 및 연출 조건"),
    ):
        values = data.get(key)
        if not isinstance(values, list) or len(values) > 12:
            raise RuntimeError("각본의 캐릭터·음향·공통 연출 설정은 목록으로 작성하세요.")
        lines = [_line(item, 300) for item in values]
        defaults = {"characters": "추가 캐릭터 설정 없음.", "audio": "추가 음악·음향 지시 없음.",
                    "directionNotes": "장면별 지시와 지정된 발화만 적용한다."}
        sections.append((display, internal, lines or [defaults[key]]))
    for line in [*(card["prompt"] for card in entries), *(line for _, _, lines in sections for line in lines)]:
        check_local_terms(line)
    footer = "\n\n".join("## " + internal + "\n\n" + _bullets(lines) for _, internal, lines in sections)
    entries[-1]["prompt"] += "\n\n---\n\n" + footer
    previews.append("---")
    previews.extend("## " + display + "\n\n" + _bullets(lines) for display, _, lines in sections)
    markdown = "\n\n".join(previews)
    if len(markdown) > 8000 or any(len(card["prompt"]) > 8000 for card in entries):
        raise RuntimeError("각본 전체를 8,000자 이내로 작성하세요.")
    return {"scenes": entries, "markdown": markdown, "duration": duration, "aspect": aspect}
