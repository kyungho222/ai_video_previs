"""Scenario wire schemas and output text normalization."""
import re

MIN_SCENES = 3
MAX_SCENES = 40
COMMON_GUIDE_TITLE = '공통 연출 가이드'
DIALOGUE_SPEAKER_PREFIX = r'(?:(?:화자|speaker)[ \t]*[:：][ \t]*)?'


def scenario_banner(title, summary):
    return '\n\n'.join(label + value for label, value in (('제목: ', title), ('개요: ', summary)) if value)


def format_common_guide(prompt, scene_count):
    """Number the final guide after the timed scenes without adding a card."""
    unquoted = re.sub(r'"[^"\\]*(?:\\.[^"\\]*)*"|“[^”]*”', lambda m: re.sub(r'[^\r\n]', ' ', m[0]), prompt)
    heading = f'## 씬 {scene_count + 1}. {COMMON_GUIDE_TITLE}'
    guide = re.search(rf'(?m)^##[ \t]+씬[ \t]*\d+[.：:]?[ \t]+{COMMON_GUIDE_TITLE}[ \t]*$', unquoted)
    if guide:
        return prompt[:guide.start()] + heading + prompt[guide.end():]
    shared = list(re.finditer(r'(?m)^##[ \t]+(?:카메라|음성 및 연출 조건)[ \t]*$', unquoted))
    if shared and any(m[0].strip().endswith('음성 및 연출 조건') for m in shared):
        start = shared[0].start()
        return prompt[:start].rstrip() + '\n\n' + heading + '\n' + prompt[start:]
    return prompt


def resolve_scenario_duration(body, text):
    """Read explicit total length only; do not turn an action duration into a total."""
    from ..work_settings import resolve_previs_duration
    from ..video.prompts import timeline_duration
    unquoted = re.sub(r'"[^"\\]*(?:\\.[^"\\]*)*"|“[^”]*”', '', text or '')
    declared = set()
    timeline = timeline_duration(unquoted)
    if timeline is not None:
        declared.add(timeline)
    patterns = (
        r'(?:전체\s*(?:영상\s*)?|영상\s*)(?:길이|시간|분량)\s*[:=]?\s*(\d+(?:\.0+)?)\s*초',
        r'(\d+(?:\.0+)?)\s*초\s*(?:분량(?:의)?(?:\s*영상)?|(?:짜리\s*)?(?:영상|숏폼|시나리오))',
        r'\b(?:video|total)\s+(?:duration|length)\s*(?:is|=|:)?\s*(\d+(?:\.0+)?)\s*(?:seconds?|s)\b',
    )
    for pattern in patterns:
        for match in re.finditer(pattern, unquoted, re.I):
            declared.add(resolve_previs_duration({'duration':match[1]}, ''))
    selected = resolve_previs_duration({'duration':body['duration']}, '') if body.get('duration') is not None else None
    if len(declared) > 1 or (selected is not None and declared and selected not in declared):
        raise ValueError('duration과 요청문의 전체 영상 길이가 다릅니다. 동일한 시간으로 지정하세요.')
    return selected if selected is not None else next(iter(declared), None)


def scenario_time_issues(scenes, duration, source):
    """Inspect authored windows without rescaling, inventing time or changing words."""
    from ..scene_intent import _source_time_range, source_scene_sections
    if duration is None:
        return []
    source = re.sub(r'"[^"\\]*(?:\\.[^"\\]*)*"|“[^”]*”', '', source or '')
    authored = {tuple(interval) for line in source.splitlines()
                if (interval := _source_time_range(line)) is not None}
    issues, windows = [], []
    for index, scene in enumerate(scenes):
        interval = _source_time_range(scene['title'])
        if interval is None:
            lines = re.findall(r'(?im)^\s*(?:시간|time)\s*[:：]\s*([^\n]+)', scene['prompt'])
            interval = _source_time_range(lines[0]) if len(lines) == 1 else None
        if interval is None:
            issues.append({'kind':'missing_range', 'scene':index})
            continue
        start, end = interval
        if not 0 <= start < end <= duration:
            issues.append({'kind':'out_of_bounds', 'scene':index, 'range':interval, 'duration':duration})
        windows.append((start,end,index))
    for previous, current in zip(windows, windows[1:]):
        if current[0] < previous[0]:
            issues.append({'kind':'order', 'scenes':[previous[2],current[2]]})
    authored_scenes = source_scene_sections(source)
    if authored_scenes and all(row['range'] is not None for row in authored_scenes):
        actual = {index:[start,end] for start,end,index in windows}
        if len(authored_scenes) != len(scenes):
            issues.append({'kind':'authored_scene_count_changed', 'expected':len(authored_scenes), 'actual':len(scenes)})
        for index, row in enumerate(authored_scenes):
            if actual.get(index) != row['range']:
                issues.append({'kind':'authored_range_changed', 'scene':index,
                               'expected':row['range'], 'actual':actual.get(index)})
    covered = 0
    for position, (start,end,index) in enumerate(sorted(windows)):
        if start > covered + 1e-6:
            issues.append({'kind':'gap', 'range':[covered,start]})
        for a,b,other in sorted(windows)[:position]:
            if start < b - 1e-6 and (tuple((a,b)) not in authored or tuple((start,end)) not in authored):
                issues.append({'kind':'overlap', 'scenes':[other,index], 'range':[start,min(b,end)]})
        covered = max(covered,end)
    if covered < duration - 1e-6:
        issues.append({'kind':'gap', 'range':[covered,duration]})
    return issues

SCENARIO_FORMAT = {
    "type": "json_schema", "name": "shortform_scenario", "strict": True,
    "schema": {
        "type": "object", "additionalProperties": False,
        "properties": {
            "scenes": {
                "type": "array",
                "minItems": MIN_SCENES,
                "maxItems": MAX_SCENES,
                "items": {
                    "type": "object", "additionalProperties": False,
                    "properties": {"title": {"type": "string", "minLength": 1, "maxLength": 120},
                                   "prompt": {"type": "string", "minLength": 1, "maxLength": 4000}},
                    "required": ["title", "prompt"],
                },
            },
        },
        "required": ["scenes"],
    },
}

OUTPUT_SETTING = re.compile(
    r"화면\s*비율\s*[:：]?\s*\d{1,2}\s*[:：]\s*\d{1,2}\b"
    r"|(?<=[,·;])\s*(?:16\s*[:：]\s*9|9\s*[:：]\s*16|1\s*[:：]\s*1|4\s*[:：]\s*3|3\s*[:：]\s*4)(?=\s*[,·;.!?]|\s*$)"
    r"|(?:영상\s*)?전체\s*(?:길이\s*)?[:：]?\s*\d+(?:\.\d+)?\s*(?:초|seconds?\b)"
    r"|(?<=[,·;])\s*\d+(?:\.\d+)?\s*(?:초|seconds?\b)(?=\s*[,·;.!?]|\s*$)",
    re.IGNORECASE,
)

def clean_scene_output(text, *, title=False):
    # Prompts include authored dialogue: never normalize its internal whitespace
    # or remove words that happen to resemble output settings.
    return " ".join(text.split()) if title else text.strip()


def scene_directive(line):
    """Read bracketed directions and legacy headers, never speaker lines."""
    text=re.sub(r'\*\*([^\n]*?)\*\*',r'\1',line).strip()
    bracketed=(text.startswith('(') and text.endswith(')') or text.startswith('（') and text.endswith('）'))
    if bracketed:text=text[1:-1].strip()
    for kind,names in (
        ('action',r'행동 및 상황|행동|상황|action(?:/context)?'),
        ('camera',r'카메라|camera'),('delivery',r'발성|대사|말투|delivery|dialogue'),
        ('sound',r'음향|사운드|sound|audio'),('other',r'기타|other')):
        separator=r'(?:\s*[:：]\s*|\s+|$)' if bracketed else r'\s*[:：]\s*'
        match=re.fullmatch(r'(?:'+names+r')'+separator+r'(.*)',text,re.I)
        if match:return kind,match[1].strip()
    return ('other',text) if bracketed else None


def format_scene_prompt(text, *, include_dialogue=True, plain_labels=False, sectioned=False):
    """Present generated scenes in action/dialogue/camera/other order.

    The generator can exclude the dialogue group; other callers preserve it.
    Existing saved/user-edited prompts are not rewritten by this helper.
    """
    # New generated Markdown already owns its ordering. Do not regroup settings,
    # speaker lines and non-spoken delivery or rewrite multiline quoted words.
    # Legacy non-sectioned responses continue through the existing formatter.
    if sectioned and include_dialogue and re.search(r'(?m)^##\s+(?:기본 설정|캐릭터 및 보이스|씬\s+\d+)', text):
        return text.strip()
    groups={key:[] for key in ('action','dialogue','camera','other')}
    labels={'action':'행동','camera':'카메라','sound':'음향','other':'기타'}
    def direction(kind, body):
        if plain_labels and kind=='action':return body
        label=labels[kind]
        return label+': '+body if plain_labels else '('+label+' '+body+')'
    state='action';quoted=False;curly=False
    for original in text.strip().splitlines():
        line=original.strip()
        if not line and not quoted and not curly:continue
        if quoted or curly:
            groups['dialogue'].append(original)
        else:
            directive=scene_directive(line)
            if directive:
                kind,body=directive
                state='dialogue' if kind=='delivery' else 'other' if kind in ('sound','other') else kind
                if body:
                    if kind=='delivery':
                        if re.match(r'^[^:：]+[:：]\s*["“]',body):groups['dialogue'].append(body)
                        elif plain_labels:
                            if re.fullmatch(r'없음|없다|none|no\s+(?:speech|dialogue)',body,re.I):
                                groups['dialogue'].append('대사: 없음')
                            else:groups['action'].append(body)
                        else:groups['dialogue'].append('(발성 '+body+')')
                    else:groups[state].append(direction(kind,body))
                if plain_labels and kind!='delivery':state='action'
                continue
            speaker_line=re.match(r'^[^:：\n]{1,80}[:：]\s*(?:["“]|$)' if plain_labels else r'^[^:：\n]{1,80}[:：]',line)
            if speaker_line or (not include_dialogue and line.startswith(('\"','“'))):state='dialogue'
            if state=='dialogue':
                if speaker_line or line.startswith(('"','“')):groups[state].append(original)
                elif plain_labels:groups['action'].append(original)
                else:groups[state].append('(발성 '+line+')')
            else:groups[state].append(direction(state,line))
        # A directive-looking line inside multiline dialogue is still spoken text.
        if len(re.findall(r'(?<!\\)"',original))%2:quoted=not quoted
        if '“' in original:curly=True
        if '”' in original:curly=False
    return '\n\n'.join('\n'.join(groups[key]) for key in ('action','dialogue','camera','other') if groups[key] and (include_dialogue or key!='dialogue'))

SCENARIO_REQUEST = {
    "required": True,
    "content": {
        "application/json": {
            "schema": {
                "type": "object",
                "required": ["title", "summary"],
                "properties": {
                    "title": {"type": "string", "minLength": 1, "maxLength": 120},
                    "summary": {"type": "string", "minLength": 1, "maxLength": 4000},
                    "model": {"type": "string", "description": "Defaults to the configured chat model."},
                    "duration": {"type": "integer", "minimum": 2, "maximum": 60,
                                 "description": "Optional total seconds; omitted requests keep the default 3–4 scene policy."},
                    "db_name": {"type": "string"},
                    "chatbotid": {"anyOf": [{"type": "string"}, {"type": "integer"}]},
                },
            },
        },
    },
}
