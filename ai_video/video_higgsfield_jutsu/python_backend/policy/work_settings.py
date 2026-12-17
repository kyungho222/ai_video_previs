"""Request metadata shared by the scenario, previs and video stages."""
from ai_video.model_gateway import canonical_model
import re

# Temporary override. Set False to restore frontend-selected chat models.
FORCE_DEFAULT_CHAT_MODEL = False
DEFAULT_VIDEO_ANALYSIS_MODEL = 'gemma4-26b-a4b-it'


def resolve_previs_aspect(body, message):
    """Reject conflicting explicit settings before spending generation requests."""
    allowed=('1:1','3:4','4:3','9:16','16:9')
    declared={m[1] for m in re.finditer(
        r'(?:화면\s*비율|aspect\s*ratio)\s*[:=]?\s*(1:1|3:4|4:3|9:16|16:9)(?!\d)',message or '',re.I)}
    selected=body.get('aspect')
    if selected not in allowed:selected=None
    if len(declared)>1 or (selected and declared and selected not in declared):
        raise ValueError('화면 비율 설정과 요청문이 다릅니다. 요청문의 화면 비율과 선택한 값을 일치시켜 주세요.')
    return selected or next(iter(declared),'16:9')


def resolve_previs_duration(body, message, *, baseline_duration=None):
    """Latest explicit length edits win; an old script never overrides the UI."""
    def seconds(raw):
        if type(raw) not in (str, int, float):
            raise ValueError('프리비즈 길이는 2~60초 사이의 정수로 입력하세요.')
        match = re.fullmatch(r'\s*(\d+(?:\.0+)?)\s*(?:초|s|sec|seconds)?\s*', str(raw), re.I)
        value = int(match[1].split('.')[0]) if match else None
        if value is None or not 2 <= value <= 60:
            raise ValueError('프리비즈 길이는 2~60초 사이의 정수로 입력하세요.')
        return value

    # Only total-video length edits, not an action lasting N seconds.
    edits = list(re.finditer(
        r'(\d+(?:\.0+)?)\s*초\s*로\s*(?:늘려|늘리|줄여|줄이|변경|수정|바꿔|바꾸|설정|맞춰|만들)'
        r'|(?:영상|프리비즈|전체)\s*(?:의\s*)?(?:길이|시간|분량)\s*(?:를|을|는|은)?\s*[:=]?\s*(\d+(?:\.0+)?)\s*초'
        r'|(?:video|previs|total)\s+(?:duration|length)\s*(?:to|is|=|:)?\s*(\d+(?:\.0+)?)\s*(?:seconds?|s)\b'
        r'|(?:make|set)\s+(?:the\s+)?(?:video|previs)\s+(\d+(?:\.0+)?)\s*seconds?\s*long',
        message or '', re.I))
    edits = [edit for edit in edits if not re.match(r'\s*하지\s*(?:마|말|않)', (message or '')[edit.end():])]
    if 'duration' in body and baseline_duration is None:
        edits = [edit for edit in edits if edit.group(1) or edit.group(4)
                 or re.match(r'\s*(?:로|으로)?\s*(?:변경|수정|늘려|줄여|설정|바꿔)', (message or '')[edit.end():])
                 or re.search(r'\bto\b', edit[0], re.I)]
    if edits:
        return seconds(next(group for group in edits[-1].groups() if group is not None))
    if 'duration' in body:
        return seconds(body['duration'])
    if baseline_duration is not None:
        return seconds(baseline_duration)
    from ..compat.video_prompt import timeline_duration
    explicit = timeline_duration(message or '')
    return seconds(explicit) if explicit is not None else 5


def effective_chat_model(service, requested):
    if FORCE_DEFAULT_CHAT_MODEL:
        return (getattr(service, "default_model", None)
                or service.config.get("PREVIS_DEFAULT_CHAT_MODEL", "gpt-6.1-terra"))
    return canonical_model(requested)


def request_work_metadata(body):
    if type(body.get("contentFilterEnabled", True)) is not bool:
        raise ValueError("contentFilterEnabled는 boolean이어야 합니다.")
    metadata = {key: body[key] for key in ("db_name", "chatbotid", "mb_id") if key in body}
    if "contentFilterEnabled" in body:
        metadata["contentFilterEnabled"] = body["contentFilterEnabled"]
    if "db_name" in metadata and not isinstance(metadata["db_name"], str):
        raise ValueError("db_name은 문자열이어야 합니다.")
    if "chatbotid" in metadata and type(metadata["chatbotid"]) not in (str, int):
        raise ValueError("chatbotid는 문자열 또는 정수여야 합니다.")
    if 'mb_id' in metadata and metadata['mb_id'] is not None:
        if not isinstance(metadata['mb_id'], str) or len(metadata['mb_id'].strip()) > 50:
            raise ValueError('mb_id must be a string of at most 50 characters')
        metadata['mb_id'] = metadata['mb_id'].strip()
    return metadata


def video_analysis_model(service, options):
    if FORCE_DEFAULT_CHAT_MODEL:
        return effective_chat_model(service, None)
    settings = options.get("workSettings") or {}
    return canonical_model(settings.get("model") or options.get("chatModel")
                           or service.config.get("VIDEO_PROMPT_MODEL") or DEFAULT_VIDEO_ANALYSIS_MODEL)
