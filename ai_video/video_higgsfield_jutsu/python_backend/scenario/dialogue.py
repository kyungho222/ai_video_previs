"""Source dialogue requirements for scenario validation."""
from collections import Counter
import re

from ..scene.scene_intent import source_scene_sections

QUOTED = re.compile(r""" "(?:[^"\\]|\\.)+" | “[^”]+” | ‘[^’]+’ | (?<!\w)'[^'\r\n]+' """, re.X)
_REPORT = re.compile(r'\s*(?:이)?라(?:고|며)\s*(?:[가-힣]+(?:듯|게|며)\s+)?(?:말|묻|물었|답|대답|외치|소리치|속삭|중얼)')
_SUBJECT = re.compile(r'(?:^|\s)([가-힣A-Za-z0-9]+?)(?:이|가|은|는)(?=\s)')
_SILENT = re.compile(
    r'(?im)^[ \t]*(?:[-*+][ \t]+)?(?:(?:대사|발화|dialogue|speech)\s*[:：]\s*(?:없음|없다|none\b|no dialogue\b)'
    r'|(?:무대사|무발화)\s*[.!。]?[ \t]*$)'
)
_SCENE = re.compile(r'^(?:장면|씬|scene|shot)\s*(\d+)', re.I)
_EXPLICIT_SCENE = re.compile(
    r'(?<!\w)(?:장면|씬|scene|shot)[ \t]*(\d+)(?:\s*(?:번)?\s*(?:에서|에는|에)(?![가-힣])'
    r'|[ \t]*[:：]|\b(?=[ \t]*,))', re.I,
)


_TIMING = re.compile(r'\s*\(\s*\d+(?:\.\d+)?\s*초?\s*[~–—-]\s*\d+(?:\.\d+)?\s*초?\s*\)\s*$')


def speaker_key(label):
    return re.sub(r'\s+', '', _TIMING.sub('', label)).casefold()


def prose_dialogue(text, labelled):
    for speaker, quote, _ in prose_dialogue_spans(text, labelled):
        yield speaker, quote[0][1:-1]


def prose_dialogue_spans(text, labelled):
    labelled_counts = Counter(words for _, words in labelled)
    last_end = 0
    for match in QUOTED.finditer(text):
        words = match[0][1:-1]
        prefix = text[last_end:match.start()]
        last_end = match.end()
        if labelled_counts[words]:
            labelled_counts[words] -= 1
            continue
        if (report := _REPORT.match(text, match.end())) and (subjects := list(_SUBJECT.finditer(prefix))):
            yield subjects[-1][1], match, report


def authored_dialogue(source, proposed, read_lines, max_scenes):
    sections = source_scene_sections(source)
    blocks = [(int(_SCENE.match(row['heading'].lstrip('# '))[1]), row['text'])
              for row in sections] if sections else [(None, source)]
    silent = sorted(scene for scene, text in blocks if scene is not None and _SILENT.search(QUOTED.sub(' ', text)))
    lines = []
    for scene, text in blocks:
        labelled = list(read_lines(text))
        lines.extend({'speaker': _TIMING.sub('', label), 'text': words, 'scene': scene} for label, words in labelled)
        lines.extend({'speaker': label, 'text': words, 'scene': scene}
                     for label, words in prose_dialogue(text, labelled))

    for row in proposed if isinstance(proposed, list) else ():
        if not isinstance(row, dict):
            continue
        label, words, evidence = (row.get(key) for key in ('speaker', 'text', 'evidence'))
        if not all(isinstance(value, str) and value.strip() for value in (label, words, evidence)):
            continue
        if (words not in [quote[0][1:-1] for quote in QUOTED.finditer(evidence)]
                or label not in QUOTED.sub(' ', evidence)):
            continue
        matches = [scene for scene, text in blocks if evidence in text]
        if len(matches) != 1:
            continue
        scene = matches[0]
        if scene is None:
            # A model-proposed beat is binding only when the source assigns it a scene.
            scene_numbers = {int(match[1]) for match in _EXPLICIT_SCENE.finditer(QUOTED.sub(' ', evidence))}
            if len(scene_numbers) == 1:
                explicit_scene = next(iter(scene_numbers))
                if 1 <= explicit_scene <= max_scenes:
                    scene = explicit_scene
        # Existing literal speaker and scene assignments take precedence.
        known = [line for line in lines if line['text'] == words]
        if known:
            same_speaker = [line for line in known if speaker_key(line['speaker']) == speaker_key(label)]
            if len(same_speaker) == 1 and same_speaker[0]['scene'] is None:
                same_speaker[0]['scene'] = scene
            continue
        lines.append({'speaker': label, 'text': words, 'scene': scene})
    return lines, silent


def authored_dialogue_issues(actual, expected, silent, *, allow_additional):
    remaining = list(actual)
    errors = []
    silent_hits = sorted({scene for scene, _, _ in actual if scene in silent})
    if silent_hits:
        errors.append(f'무발화 씬 {silent_hits}에 대사가 추가되었습니다.')
    for index, line in sorted(enumerate(expected, 1), key=lambda pair: pair[1]['scene'] is None):
        label, words, scene = speaker_key(line['speaker']), line['text'], line['scene']
        match = next((cue for cue in remaining if cue[1:] == (label, words) and
                      (scene is None or cue[0] == scene)), None)
        if match is not None:
            remaining.remove(match)
            continue
        target = f'씬 {scene} · ' if scene is not None else ''
        if any(cue[1:] == (label, words) for cue in actual):
            reason = '씬 이동 또는 요청 횟수 부족'
        elif any(cue[2] == words for cue in actual):
            reason = '화자 불일치'
        elif any(cue[1] == label and (scene is None or cue[0] == scene) for cue in actual):
            reason = '원문 변형 또는 누락'
        else:
            reason = '누락'
        errors.append(f'{target}요청 대사 {index} ({line["speaker"]}) {reason}')
    expected_texts = {line['text'] for line in expected}
    for scene in sorted({cue[0] for cue in remaining if cue[2] in expected_texts}):
        errors.append(f'씬 {scene}에 요청 대사의 중복 또는 잘못된 배정이 있습니다.')
    if expected and not allow_additional:
        for scene in sorted({cue[0] for cue in remaining if cue[2] not in expected_texts} - set(silent_hits)):
            errors.append(f'씬 {scene}에 지정되지 않은 대사가 있습니다.')
    return ' · '.join(errors)
