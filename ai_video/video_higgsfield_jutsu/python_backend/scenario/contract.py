"""Scenario wire schemas and output text normalization."""
import re

MIN_SCENES = 3
MAX_SCENES = 40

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


def format_scene_prompt(text, *, include_dialogue=True, plain_labels=False):
    """Present generated scenes in action/dialogue/camera/other order.

    The generator can exclude the dialogue group; other callers preserve it.
    Existing saved/user-edited prompts are not rewritten by this helper.
    """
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
                        groups['dialogue'].append(body if re.match(r'^[^:：]+[:：]\s*["“]',body) else '(발성 '+body+')')
                    else:groups[state].append(direction(kind,body))
                continue
            if re.match(r'^[^:：\n]{1,80}[:：]',line) or (not include_dialogue and line.startswith(('\"','“'))):state='dialogue'
            if state=='dialogue':
                groups[state].append(original if re.match(r'^(?:[^:：\n]{1,80}[:：]|["“])',line) else '(발성 '+line+')')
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
                    "db_name": {"type": "string"},
                    "chatbotid": {"anyOf": [{"type": "string"}, {"type": "integer"}]},
                },
            },
        },
    },
}
