"""Resolve scenario speech requirements against the authored text."""
from dataclasses import dataclass
import json
import re

from ..policy.prompt_filter import model_object
from ..service.pipeline_log import log_message, logger
from .contract import MAX_SCENES, SCENARIO_DIALOGUE_FORMAT
from .dialogue import QUOTED, authored_dialogue
from .policy import SCENARIO_DIALOGUE_INSTRUCTIONS
from .response import spoken_lines


@dataclass(frozen=True)
class DialoguePlan:
    scope: str
    instructions: str
    expected: list
    silent_scenes: list
    allow_repeated: bool
    require_exchange: bool
    allow_additional: bool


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
    r'(?:대사|대화|발화)(?:를|도|는)?\s*'
    r'(?:[^\s,:：]{1,12}\s+){0,3}?(?:추가|삽입|포함|넣(?:어|자|도록)|써|작성|주고받|나눈|나누)'
    r'|(?:대사|발화)(?:는|를)?[ \t]*(?:[:：][ \t]*)?(?:한|두|세|네|한두|\d+)\s*(?:줄|문장|마디)(?:씩)?(?=\s|$|[,.;!?])'
    r'|(?:말|대답|외치|속삭이|중얼거리)(?:한다|하게|하도록|고|며|는다)'
    r'|말하(?:고|며)|말을\s*건[네넨]|(?:안부|이유|이름|길)(?:를|을)?\s*(?:묻|물어)'
    r'|(?:말로|소리\s*내어|목소리로)\s*(?:인사|질문|답변|전달|주고받|표현)'
    r'|(?:한|두|한두)\s*마디\s*(?:씩\s*)?(?:하|해|주고받)'
    r'|\b(?:add|include|write|give|insert|create)\b[^.!?\n]{0,45}\b(?:dialogue|spoken lines?|an audible exchange)\b'
    r'|\b(?:have|let)\s+[^.!?\n]{1,40}\b(?:say|speak|ask|answer)\b'
    r'|\b(?:speaks?|says?|whispers?|shouts?)\s+(?:aloud|to\s+(?:each other|one another))\b', re.I,
)
_SILENCE_REQUEST = re.compile(
    r'무발화|무대사|침묵을\s*유지|말\s*없이|말하지\s*않'
    r'|(?:대사|대화|발화)\s*(?:는|가|를|[:：])?\s*(?:없|없이|금지|빼|제외)'
    r'|(?:추가|포함|작성|말하|넣|쓰)(?:는|를)?\s*(?:하지|지)?\s*(?:말[고아]|않|없이|금지)'
    r'|\b(?:do not|don.t|never)\s+(?:add|include|write|give|insert|create)\b'
    r'|\b(?:silent|no\s+(?:spoken\s+)?dialogue|without\s+dialogue|do\s+not\s+speak)\b', re.I,
)


def _speech_request_clauses(source):
    masked = QUOTED.sub(lambda match: ' ' * len(match[0]), source)
    for match in re.finditer(r'[^\r\n.!?。！？;]+', masked):
        if (_SPEECH_REQUEST.search(match[0]) and not _SILENCE_REQUEST.search(match[0])
                and not re.search(r'(?:방법|기능|옵션)(?:은|을|이|에|\s|$)', match[0])):
            yield source[match.start():match.end()].strip()


async def plan_dialogue(source, *, title, summary, dialogue_source, model, api_key, transport,
                        capture, request_id, job_id, request_cards):
    authored = (title, summary) if dialogue_source is None else ("", dialogue_source)
    intent_source = {**source, "title": authored[0], "summary": authored[1]}
    authored_text = '\n'.join(authored)
    explicit_lines, silent_scenes = authored_dialogue(authored_text, None, spoken_lines, MAX_SCENES)
    request_clauses = list(_speech_request_clauses(authored_text))
    intent_response = await request_cards({
        'model': model, 'instructions': SCENARIO_DIALOGUE_INSTRUCTIONS,
        'max_output_tokens': 1024,
        'input': [{'role': 'user', 'content': json.dumps(intent_source, ensure_ascii=False)}],
        'text': {'format': SCENARIO_DIALOGUE_FORMAT},
    }, api_key, transport, capture, "시나리오 발화 의도 분석")
    try:
        intent = model_object(intent_response)
        proposed_scope = intent['scope']
        if proposed_scope not in ('none', 'some', 'all'):
            raise ValueError('invalid dialogue scope')
        evidence = intent.get('spokenRequestEvidence')
        evidence = evidence.strip() if isinstance(evidence, str) else ''
    except (KeyError, TypeError, ValueError):
        intent, proposed_scope, evidence = {}, 'invalid', ''
    expected_dialogue = explicit_lines
    if explicit_lines or request_clauses:
        proposed = intent.get('spokenLines')
        authored_words = {line['text'] for line in explicit_lines}
        proposed = [row for row in proposed if isinstance(row, dict) and (
            isinstance(row.get('text'), str) and row['text'] in authored_words
            or isinstance(passage := row.get('evidence'), str) and passage.strip()
            and any(passage.strip() in clause for clause in request_clauses)
        )] if isinstance(proposed, list) else None
        expected_dialogue, silent_scenes = authored_dialogue(
            authored_text, proposed, spoken_lines, MAX_SCENES,
        )
    scope = ('all' if any(_EVERY_SCENE.search(QUOTED.sub(' ', clause)) for clause in request_clauses)
             else 'some' if expected_dialogue or request_clauses else 'none')
    allow_repeated_dialogue = scope != 'none' and intent.get('allowRepeatedDialogue') is True
    reason = '원문 대사' if explicit_lines else '명확한 발화 요청' if request_clauses else '발화 요청 근거 없음'
    verified_evidence = (request_clauses[0] if request_clauses else
                         f'화자 {explicit_lines[0]["speaker"]}의 원문 대사' if explicit_lines else '')
    model_evidence = evidence if evidence and any(evidence in part for part in authored) else ''
    logger.info('[요청 %s] 시나리오 발화 판정 · job_id=%s · 모델=%s · 적용=%s · 사유=%s '
                '· 지정 대사 %d건 · 무발화 씬 %s · 확인 근거=%r · 모델 인용=%r',
                request_id, job_id, proposed_scope, scope, reason, len(expected_dialogue), silent_scenes,
                log_message(verified_evidence), log_message(model_evidence))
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
    require_exchange = scope != 'none' and bool(_ADD_EXCHANGE.search(authored_text))
    allow_additional = scope == 'all' or require_exchange or not expected_dialogue
    if expected_dialogue or silent_scenes:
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
    return DialoguePlan(
        scope=scope,
        instructions=dialogue_rule,
        expected=expected_dialogue,
        silent_scenes=silent_scenes,
        allow_repeated=allow_repeated_dialogue,
        require_exchange=require_exchange,
        allow_additional=allow_additional,
    )
