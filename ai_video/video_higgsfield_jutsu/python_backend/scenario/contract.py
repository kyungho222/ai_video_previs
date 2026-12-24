"""Scenario wire schemas and output text normalization."""
import math
import re

from .sections import (
    COMMON_HEADINGS,
    GUIDE_HEADING,
    SCENE_HEADING,
    mask_dialogue,
    order_scenario_sections,
    scenario_sections,
)

MIN_SCENES = 3
MAX_SCENES = 40
MOVIE_SCENE_MIN_SECONDS = 4
MOVIE_SCENE_MAX_SECONDS = 15
COMMON_GUIDE_TITLE = '공통 연출 가이드'
DIALOGUE_SPEAKER_PREFIX = r'(?:(?:화자|speaker)[ \t]*[:：][ \t]*)?'


SCENE_TIME_LINE = re.compile(r'(?im)^[ \t]*(?:[-*][ \t]+)?(?:시간|time)[ \t]*[:：][ \t]*([^\r\n]+)')
_TIME_RANGE_TEXT = (r'\d+(?:\.\d+)?\s*(?:초|s(?:ec(?:onds?)?)?)?\s*(?:[~～–—-]|\bto\b)\s*'
                    r'\d+(?:\.\d+)?\s*(?:초|s(?:ec(?:onds?)?)?)')
SCENE_TIME_SUFFIX = re.compile(rf'(?:[ \t]*\([ \t]*{_TIME_RANGE_TEXT}[ \t]*\)|[ \t]+{_TIME_RANGE_TEXT})[ \t]*$', re.I)


def scenario_banner(title, summary):
    return '\n\n'.join(label + value for label, value in (('# ', title), ('개요: ', summary)) if value)


def strip_scenario_banner(prompt, title, summary):
    for banner in (scenario_banner(title, summary), scenario_banner(title, summary).replace('# ', '제목: ', 1)):
        if banner and prompt.startswith(banner + '\n\n'):
            return prompt[len(banner):].lstrip()
    return prompt


def strip_generated_character_voices(prompt):
    """Normalize old writer output without touching scene-local dialogue or delivery."""
    section = re.compile(r'(?m)^##[ \t]+(?P<scope>씬별[ \t]+)?캐릭터(?: 및 보이스)?[ \t]*\r?\n'
                         r'(?P<body>[\s\S]*?)(?=^##[ \t]+|\Z)')
    voice_label = r'보이스|목소리|화법|말투|음역|음색|공명|보이스 질감'
    voice_only = re.compile(r'목소리|보이스|목청|화법|말투|억양|(?:중저|중고|중|저|고)음|하이톤|로우톤|음색')
    visual = re.compile(r'남성|여성|남자|여자|학생|직장인|머리|피부|얼굴|눈|체형|의상|셔츠|원피스|재킷|치마|바지|차림|안경|신발|성격')
    for match in reversed(list(section.finditer(mask_dialogue(prompt)))):
        kept = []
        for line in prompt[match.start('body'):match.end('body')].splitlines():
            line = re.sub(rf'[\[(（][ \t]*(?:{voice_label})[ \t]*[:：][^\]\)）]*[\]\)）]', '', line).rstrip()
            line = re.sub(rf'(?:^|[,.·;][ \t]+)(?:[-*][ \t]+)?(?:{voice_label})[ \t]*[:：].*$', '', line).rstrip()
            row = re.match(r'^([ \t]*(?:[-*][ \t]+)?[^:：]+[:：][ \t]*)(.*)$', line)
            if row:
                parts = re.split(r'([,;·][ \t]+|(?<=[.!?。])[ \t]+)', row[2])
                retained = []
                for index in range(0, len(parts), 2):
                    part = parts[index].strip()
                    if part and (not voice_only.search(part) or visual.search(part)):
                        retained.append((parts[index - 1] if retained else '') + part)
                line = row[1] + ''.join(retained) if retained else ''
            if line.strip():
                kept.append(line)
        heading = '## 씬별 캐릭터\n' if match['scope'] else '## 캐릭터\n'
        body = heading + '\n'.join(kept) + '\n\n' if kept else ''
        prompt = prompt[:match.start()] + body + prompt[match.end():]
    return prompt.strip()


_NUMERIC_CAST_AGE = r'(?P<age>\d{1,2}대(?:[ \t]*(?:초반|중반|후반))?|\d{1,3}(?:세|살))'
_CAST_GENDER = r'(?P<gender>여성|남성|여자|남자|여아|남아|어린아이|어린이|아이|아동|청소년|소년|소녀)'
_NUMERIC_CAST_LABEL = _NUMERIC_CAST_AGE + r'(?:의)?[ \t]*' + _CAST_GENDER
_CAST_LIFE_STAGE = r'젊은[ \t]+(?:남성|여성)|중년[ \t]+(?:남성|여성)|나이[ \t]*든[ \t]+(?:남성|여성)|어린[ \t]*아이|청소년'
_CAST_PARTICLES = ('에게서', '에게', '한테', '에서', '부터', '까지', '처럼', '으로', '이랑',
                   '이', '가', '은', '는', '을', '를', '과', '와', '로', '랑', '의', '도', '만')
_CAST_PARTICLE = r'(?P<particle>' + '|'.join(_CAST_PARTICLES) + r')?(?!\w)'


def _life_stage_label(age, gender):
    if age is None:
        return ' '.join(gender.split()).replace('나이든', '나이 든').replace('어린 아이', '어린아이')
    number = re.match(r'\d+', age)
    years = int(number[0])
    if years < 13 and '대' not in age:
        return '어린아이'
    if years < 20:
        return '청소년'
    if gender not in ('여성', '남성', '여자', '남자'):
        return '어린아이' if gender in ('어린아이', '어린이', '아이', '아동', '여아', '남아') else '청소년'
    stage = '젊은' if years < 40 else '중년' if years < 60 else '나이 든'
    return stage + (' 여성' if gender in ('여성', '여자') else ' 남성')


def _cast_particle(label, particle):
    pairs = {'가':('이','가'), '이':('이','가'), '는':('은','는'), '은':('은','는'),
             '를':('을','를'), '을':('을','를'), '와':('과','와'), '과':('과','와'),
             '로':('으로','로'), '으로':('으로','로'), '랑':('이랑','랑'), '이랑':('이랑','랑')}
    if particle not in pairs:
        return particle or ''
    ending = '영일이삼사오육칠팔구'[int(label[-1])] if label[-1] in '0123456789' else label[-1]
    last = (ord(ending) - ord('가')) % 28
    if last == 8 and particle in ('로', '으로'):
        return '로'
    return pairs[particle][int(last == 0)]



def _remove_unused_cast_ordinals(scenes):
    """A lone first alias does not establish a second member of the same cast group."""
    ordinal = re.compile(
        r'(?<!\w)(?P<order>(?:첫|두|세|네|다섯|\d+)[ \t]*번째)[ \t]+'
        r'(?P<label>(?:젊은|중년|나이[ \t]*든)[ \t]*(?:남성|여성)|어린[ \t]*아이|청소년)'
        + _CAST_PARTICLE)
    first = {'첫번째', '1번째'}
    groups = {}
    for scene in scenes:
        for field in ('title', 'prompt'):
            for match in ordinal.finditer(mask_dialogue(scene[field])):
                key = re.sub(r'[ \t]', '', match['label'])
                groups.setdefault(key, set()).add(re.sub(r'[ \t]', '', match['order']))

    def strip(text):
        for match in reversed(list(ordinal.finditer(mask_dialogue(text)))):
            key = re.sub(r'[ \t]', '', match['label'])
            if groups[key] <= first:
                text = text[:match.start()] + text[match.start('label'):]
        return text

    return [{**scene, 'title': strip(scene['title']), 'prompt': strip(scene['prompt'])} for scene in scenes]


def use_demographic_cast_labels(scenes):
    """Project cast labels to life stages outside the original quoted dialogue."""
    from collections import Counter

    numeric = re.compile(r'(?<!\w)' + _NUMERIC_CAST_LABEL + _CAST_PARTICLE)
    cast_row = re.compile(r'(?m)^[ \t]*[-*][ \t]+([^:\n：]+)[ \t]*[:：][ \t]*([^\n]*)')
    basis = re.compile(r'^(?:' + _NUMERIC_CAST_LABEL + r'|(?P<stage>' + _CAST_LIFE_STAGE + r'))(?=[ \t,./·]|$)')
    names, readings = {}, {}
    for scene in scenes:
        for heading, body in scenario_sections(scene['prompt']):
            if heading not in ('캐릭터', '씬별 캐릭터'):
                continue
            for name, description in cast_row.findall(mask_dialogue(body)):
                name, description = name.strip(), description.strip()
                identity = basis.fullmatch(name)
                if not identity and re.fullmatch(r'[가-힣]{2,5}', name):
                    identity = basis.match(description)
                if identity:
                    label = _life_stage_label(identity['age'], identity['gender'] or identity['stage'])
                    names.setdefault(name, set()).add(label)
                    readings[name] = identity[0]

    labels = {name: next(iter(values)) for name, values in names.items() if len(values) == 1}
    total, seen = Counter(labels.values()), Counter()
    ordinals = ('첫 번째', '두 번째', '세 번째')
    for name, label in labels.items():
        if total[label] > 1:
            index = seen[label]
            seen[label] += 1
            ordinal = ordinals[index] if index < len(ordinals) else f'{index + 1}번째'
            labels[name] = f'{ordinal} {label}'

    alternatives = '|'.join(re.escape(name) for name in sorted(labels, key=len, reverse=True))
    aliases = re.compile(r'(?<!\w)(?P<name>' + alternatives + r')' + _CAST_PARTICLE) if labels else None
    age_note = re.compile(r'(?P<label>' + _CAST_LIFE_STAGE + r')[ \t]*\([ \t]*' + _NUMERIC_CAST_AGE + r'[ \t]*\)')

    def rewrite(text):
        masked = mask_dialogue(text)
        edits = [(m.start(), m.end(), labels[m['name']] + _cast_particle(labels[m['name']], m['particle']))
                 for m in aliases.finditer(masked)] if aliases else []
        for match in numeric.finditer(masked):
            if any(start < match.end() and end > match.start() for start, end, _ in edits):
                continue
            label = _life_stage_label(match['age'], match['gender'])
            edits.append((match.start(), match.end(), label + _cast_particle(label, match['particle'])))
        for match in age_note.finditer(masked):
            tail_start = match.end('label')
            if not any(start < match.end() and end > tail_start for start, end, _ in edits):
                edits.append((tail_start, match.end(), ''))
        for start, end, replacement in sorted(edits, reverse=True):
            text = text[:start] + replacement + text[end:]
        return text

    labeled = []
    for scene in scenes:
        prompt = scene['prompt']
        for name, label in labels.items():
            reading = readings[name]
            if name == reading:
                continue
            # Avoid repeating the original demographic descriptor on the cast row.
            intro = re.compile(rf'(?m)^([ \t]*[-*][ \t]+{re.escape(name)}[ \t]*[:：])[ \t]*'
                               rf'{re.escape(reading)}(?=[ \t,./·]|$)[ \t]*[,·]?[ \t]*')
            for match in reversed(list(intro.finditer(mask_dialogue(prompt)))):
                prompt = prompt[:match.start()] + match[1] + ' ' + prompt[match.end():]
        labeled.append({**scene, 'title': rewrite(scene['title']), 'prompt': rewrite(prompt)})
    return _remove_unused_cast_ordinals(labeled)


def number_scenario_cast(scenes):
    """Give legacy demographic aliases neutral role numbers outside quoted speech."""
    from itertools import count

    row = re.compile(r'(?m)^[ \t]*[-*][ \t]+([^:\r\n：]+)[ \t]*[:：]')
    numbered = re.compile(r'(여성|여자|남성|남자)[ \t]*(\d+)')
    demographic = re.compile(r'(?:(?:첫|두|세|네|다섯|\d+)[ \t]*번째[ \t]+)?'
                             r'((?:젊은|중년|노년|나이[ \t]*든)[ \t]+)?(여성|여자|남성|남자)')
    gender = {'여성': '여성', '여자': '여성', '남성': '남성', '남자': '남성'}
    declarations = dict.fromkeys(match[1].strip() for scene in scenes
        for heading, body in scenario_sections(scene['prompt']) if heading in ('캐릭터', '씬별 캐릭터')
        for match in row.finditer(mask_dialogue(body)))
    reserved = {int(match[1]) for label in declarations if (match := re.fullmatch(r'배역[ \t]*(\d+)', label))}
    available = (f'배역{index}' for index in count(1) if index not in reserved)
    labels, descriptions, numbered_aliases = {}, {}, {}
    for label in declarations:
        if match := numbered.fullmatch(label):
            role = gender[match[1]]
            key = (role, int(match[2]))
            if key not in numbered_aliases:
                numbered_aliases[key] = next(available)
            labels[label] = numbered_aliases[key]
            descriptions[labels[label]] = role
        elif match := demographic.fullmatch(label):
            role = gender[match[2]]
            labels[label] = next(available)
            descriptions[labels[label]] = (match[1] or '') + role
    if not labels:
        return scenes
    choices = '|'.join(re.escape(label) for label in sorted(labels, key=len, reverse=True))
    aliases = re.compile(r'(?<!\w)(?P<label>' + choices + r')' + _CAST_PARTICLE)

    def rewrite(text):
        for match in reversed(list(aliases.finditer(mask_dialogue(text)))):
            label = labels[match['label']]
            text = text[:match.start()] + label + _cast_particle(label, match['particle']) + text[match.end():]
        return text

    def rewrite_prompt(prompt):
        sections = []
        for heading, body in scenario_sections(prompt):
            if heading in ('캐릭터', '씬별 캐릭터'):
                for match in reversed(list(row.finditer(mask_dialogue(body)))):
                    label = labels.get(match[1].strip())
                    if label is None:
                        continue
                    tail = body[match.end():].lstrip(' \t')
                    description = descriptions[label]
                    if not tail.startswith(description):
                        separator = ', ' if tail and not tail.startswith(('\r', '\n')) else ''
                        tail = description + separator + tail
                    body = body[:match.start(1)] + label + ': ' + tail
            else:
                body = rewrite(body)
            sections.append((f'## {heading}' if heading else '') + body)
        return ''.join(sections)

    return [{**scene, 'title': rewrite(scene['title']), 'prompt': rewrite_prompt(scene['prompt'])} for scene in scenes]


def _scenario_seconds(raw):
    if isinstance(raw, str):
        match = re.fullmatch(r'\s*(\d+(?:\.\d+)?)\s*(?:초|s|sec|seconds)?\s*', raw, re.I)
        raw = float(match[1]) if match else None
    if type(raw) not in (int, float) or not 0 < raw < math.inf:
        raise ValueError('시나리오 영상 길이는 0보다 큰 초 단위 숫자로 입력하세요.')
    return int(raw) if isinstance(raw, float) and raw.is_integer() else raw


def resolve_scenario_duration(body, text):
    """Honor explicit total length and otherwise leave it unspecified."""
    unquoted = re.sub(r'"[^"\\]*(?:\\.[^"\\]*)*"|“[^”]*”', '', text or '')
    korean_time = r'(?:(\d+(?:\.\d+)?)\s*분(?:\s*(\d+(?:\.\d+)?)\s*초)?|(\d+(?:\.\d+)?)\s*초)'
    video_type = r'(?:뮤직\s*비디오|영상|숏폼|시나리오)'
    korean_patterns = (
        r'(?:전체\s*(?:영상\s*)?|영상\s*)(?:길이|시간|분량)\s*[:=]?\s*' + korean_time,
        korean_time + rf'\s*(?:분량(?:의)?(?:\s*{video_type})?|(?:짜리\s*)?{video_type})',
        r'(?m)^[ \t]*(?:[-*][ \t]+)?(?:영상(?:은|을)?[ \t]+)?' + korean_time + r'(?:으로|로)?[ \t]*[.!]?[ \t]*$',
    )
    second_patterns = (
        r'\b(?:video|total)\s+(?:duration|length)\s*(?:is|=|:)?\s*(\d+(?:\.\d+)?)\s*(?:seconds?|s)\b',
        r'(?m)^\s*(?:#{1,6}\s*)?(?:TIMELINE|타임라인)\s*[—–:\-]?\s*(\d+(?:\.\d+)?)\s*(?:초|s(?:ec(?:onds)?)?\b)',
    )
    declared = {_scenario_seconds(match[1]) for pattern in second_patterns for match in re.finditer(pattern, unquoted, re.I)}
    korean_matches = [match for pattern in korean_patterns for match in re.findall(pattern, unquoted)]
    for clause in re.split(r'\n|(?<=[.!?])\s+', unquoted):
        for match in re.finditer(r'(?<![\d.~～–—-])' + korean_time +
                r'(?:으로|로)[ \t]*(?=만들|제작|생성|작성|구성|설정|맞추|줄여|늘려|해\s*(?:줘|주)|부탁)', clause):
            if re.search(r'(?:씬|장면|구간)\s*(?:\d+|[은는을를이의])|(?:대사|발화|전주|카메라)\s*[은는을를이의]',
                         clause[:match.start()]):
                continue
            korean_matches.append(match.groups())
    declared.update(_scenario_seconds(60 * float(minutes or 0) + float(minute_seconds or seconds or 0))
                    for minutes, minute_seconds, seconds in korean_matches)
    selected = _scenario_seconds(body['duration']) if body.get('duration') is not None else None
    if len(declared) > 1 or (selected is not None and declared and selected not in declared):
        raise ValueError('duration과 요청문의 전체 영상 길이가 다릅니다. 동일한 시간으로 지정하세요.')
    return selected if selected is not None else next(iter(declared), None)


def scenario_time_issues(scenes, duration, source):
    return scenario_timing(scenes, duration, source)['issues']


def scenario_timing(scenes, duration, source):
    """Inspect authored windows without rescaling, inventing time or changing words."""
    from ..scene.scene_intent import _source_time_range, source_scene_sections
    source = re.sub(r'"[^"\\]*(?:\\.[^"\\]*)*"|“[^”]*”', '', source or '')
    authored = {tuple(interval) for line in source.splitlines()
                if (interval := _source_time_range(line)) is not None}
    issues, windows = [], []
    report = {'duration': duration, 'sceneRanges': [None] * len(scenes), 'issues': issues}
    for index, scene in enumerate(scenes):
        interval = _source_time_range(scene['title'])
        blocks = [(heading, body) for heading, body in scenario_sections(scene['prompt'])
                  if SCENE_HEADING.match(heading) and not GUIDE_HEADING.fullmatch(heading)]
        heading_interval = _source_time_range(blocks[0][0]) if len(blocks) == 1 else None
        timing_body = blocks[0][1] if len(blocks) == 1 else scene['prompt']
        time_lines = SCENE_TIME_LINE.findall(mask_dialogue(timing_body))
        body_interval = _source_time_range(time_lines[0]) if len(time_lines) == 1 else None
        if interval and heading_interval and interval != heading_interval:
            issues.append({'kind': 'scene_heading_range_mismatch', 'scene': index,
                           'titleRange': interval, 'headingRange': heading_interval})
        interval = interval or heading_interval
        if time_lines and (not body_interval or interval and interval != body_interval):
            issues.append({'kind': 'scene_body_range_mismatch', 'scene': index})
        interval = body_interval or interval
        if interval is None:
            issues.append({'kind':'missing_range', 'scene':index})
            continue
        windows.append((*interval, index))
        report['sceneRanges'][index] = interval
    if duration is None:
        if not windows:
            return report
        duration = max(end for _, end, _ in windows)
        report['duration'] = duration
    declarations = [float(match[1]) for scene in scenes
                    for heading, body in scenario_sections(scene['prompt']) if heading in ('기본 설정', '씬별 기본 설정')
                    for match in re.finditer(r'(?m)^[ \t]*(?:[-*][ \t]+)?영상[ \t]*길이[ \t]*[:：][ \t]*(\d+(?:\.\d+)?)\s*초',
                                             mask_dialogue(body))]
    if declarations and set(declarations) != {duration}:
        issues.append({'kind': 'declared_duration_mismatch', 'declared': declarations, 'duration': duration})
    for start, end, index in windows:
        if not math.isfinite(end) or not 0 <= start < end <= duration:
            issues.append({'kind':'out_of_bounds', 'scene':index, 'range':[start,end], 'duration':duration})
    for previous, current in zip(windows, windows[1:]):
        if current[0] < previous[0]:
            issues.append({'kind':'order', 'scenes':[previous[2],current[2]]})
    authored_scenes = source_scene_sections(source)
    if authored_scenes and all(row['range'] is not None for row in authored_scenes):
        actual = {index:[start,end] for start,end,index in windows}
        expected = [row['range'] for row in authored_scenes]
        if len(expected) != len(scenes):
            issues.append({'kind':'authored_scene_count_changed', 'expected':len(expected), 'actual':len(scenes)})
        for index, interval in enumerate(expected):
            if actual.get(index) != interval:
                issues.append({'kind':'authored_range_changed', 'scene':index,
                               'expected':interval, 'actual':actual.get(index)})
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
    return report


def move_scene_title_time_to_body(scene):
    """Place the timing line after the scene's action, preserving authored text."""
    from ..scene.scene_intent import _source_time_range

    title, prompt = scene['title'], scene['prompt']
    headings = [match for match in re.finditer(r'(?m)^##[ \t]+([^\r\n]+)', mask_dialogue(prompt))
                if SCENE_HEADING.match(match[1]) and not GUIDE_HEADING.fullmatch(match[1].strip())]
    if len(headings) > 1:
        return scene
    heading = headings[0] if headings else None
    heading_text = prompt[heading.start(1):heading.end(1)] if heading else ''
    title_time = SCENE_TIME_SUFFIX.search(title)
    heading_time = SCENE_TIME_SUFFIX.search(heading_text)
    intervals = [_source_time_range(match[0]) for match in (title_time, heading_time) if match]
    if intervals and any(interval is None or interval != intervals[0] for interval in intervals):
        return scene
    start = heading.end() if heading else 0
    next_heading = re.search(r'(?m)^##[ \t]+', mask_dialogue(prompt[start:]))
    end = start + next_heading.start() if next_heading else len(prompt)
    body = prompt[start:end]
    timing = list(SCENE_TIME_LINE.finditer(mask_dialogue(body)))
    if len(timing) > 1 or (timing and intervals and _source_time_range(timing[0][1]) != intervals[0]):
        return scene
    if not timing and not intervals:
        return scene
    if heading_time:
        prefix = prompt[:heading.start(1) + heading_time.start()]
    else:
        prefix = prompt[:start]
    newline = '\r\n' if '\r\n' in body else '\n'
    if timing:
        time_start, time_end = timing[0].span()
        line = body[time_start:time_end]
        without_time = body[:time_start] + body[time_end:].removeprefix(newline)
    else:
        left, right = intervals[0]
        line = f'- 시간: {left:g}~{right:g}초'
        without_time = body

    masked = mask_dialogue(without_time)
    action = re.search(r'(?im)^([ \t]*)(?:[-*][ \t]+)?(?:행동 및 상황|행동|상황|action(?:/context)?)[ \t]*[:：][^\r\n]*', masked)
    if action:
        # Indented bullets and continuation lines belong to the action above them.
        boundary = re.search(
            r'(?m)^[ \t]{0,' + str(len(action[1])) + r'}(?:[-*][ \t]+|[^\s:：\r\n][^:：\r\n]*[:：]|---[ \t]*\r?$)',
            masked[action.end():],
        )
        insert_at = action.end() + boundary.start() if boundary else len(without_time)
        before = without_time[:insert_at].rstrip('\r\n')
        body = before + newline + line + without_time[len(before):]
    elif not timing:
        body = (newline if heading else '') + line + newline + body.lstrip('\r\n')
    prompt = prefix + body + prompt[end:]
    return {**scene, 'title': title[:title_time.start()] if title_time else title, 'prompt': prompt.rstrip()}

SCENARIO_DIALOGUE_FORMAT = {
    "type": "json_schema", "name": "scenario_dialogue_intent", "strict": True,
    "schema": {
        "type": "object", "additionalProperties": False,
        "properties": {
            "scope": {"type": "string", "enum": ["none", "some", "all"]},
            "allowRepeatedDialogue": {"type": "boolean"},
            "spokenRequestEvidence": {"type": "string"},
            "spokenLines": {"type": "array", "items": {
                "type": "object", "additionalProperties": False,
                "properties": {
                    "speaker": {"type": "string"}, "text": {"type": "string"},
                    "scene": {"type": ["integer", "null"]}, "evidence": {"type": "string"},
                },
                "required": ["speaker", "text", "scene", "evidence"],
            }},
        },
        "required": ["scope", "allowRepeatedDialogue", "spokenRequestEvidence", "spokenLines"],
    },
}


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
                                   "prompt": {"type": "string", "minLength": 1, "maxLength": 4000},
                                   "direction": {"type": "string", "maxLength": 4000}},
                    "required": ["title", "prompt", "direction"],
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


def format_scene_prompt(text, *, include_dialogue=True, plain_labels=False, sectioned=False, speaker_labels=False):
    """Present generated scenes in action/dialogue/camera/other order.

    The generator can exclude the dialogue group; other callers preserve it.
    Existing saved/user-edited prompts are not rewritten by this helper.
    """
    if speaker_labels:
        formatted = format_scene_prompt(text, include_dialogue=include_dialogue,
                                        plain_labels=plain_labels, sectioned=sectioned)
        lines = []
        dialogue_marker = re.compile(r'^([ \t]*(?:[-*][ \t]+)?)(?:대사|dialogue)[ \t]*[:：][ \t]*', re.I)
        speaker_marker = re.compile(r'^([ \t]*(?:[-*][ \t]+)?)(?:화자|speaker)[ \t]*[:：][ \t]*'
                                    r'(?=[^:：\r\n]{1,80}[:：][ \t]*["“])', re.I)
        for line, masked in zip(formatted.splitlines(keepends=True), mask_dialogue(formatted).splitlines(keepends=True)):
            if dialogue_marker.match(masked):
                marker = dialogue_marker.match(line)
                body = line[marker.end():]
                if not body.strip():
                    continue
                if re.fullmatch(r'없음\.?|없다\.?|none\.?', body.strip(), re.I):
                    body = '발성: ' + body
                line = marker[1] + body
                masked = marker[1] + masked[marker.end():]
            speaker = speaker_marker.match(line)
            if speaker and line[:speaker.end()] == masked[:speaker.end()]:
                line = speaker[1] + line[speaker.end():]
            lines.append(line)
        return ''.join(lines).strip()
    # New generated Markdown already owns its ordering. Do not regroup settings,
    # speaker lines and non-spoken delivery or rewrite multiline quoted words.
    # Legacy non-sectioned responses continue through the existing formatter.
    if sectioned and include_dialogue and re.search(r'(?m)^##\s+(?:기본 설정|캐릭터|씬\s+\d+)', text):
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

SCENARIO_DIALOGUE_SOURCE_LIMIT = 1900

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
                    "dialogueSource": {"type": "string", "maxLength": SCENARIO_DIALOGUE_SOURCE_LIMIT,
                                       "description": "Original authored text used to authorize speech when summary is derived."},
                    "model": {"type": "string", "description": "Defaults to the configured chat model."},
                    "duration": {"type": "number", "exclusiveMinimum": 0,
                                 "description": "Explicit total video duration in seconds."},
                    "db_name": {"type": "string"},
                    "chatbotid": {"anyOf": [{"type": "string"}, {"type": "integer"}]},
                },
            },
        },
    },
}


_TIME_TOKEN = re.compile(
    r"(?<![\d.])(?:(\d+(?:\.\d+)?)\s*(?:초|s(?:ec(?:ond)?s?)?\b)?\s*"
    r"(?:[~～–—-]|\bto\b)\s*)?(\d+(?:\.\d+)?)\s*(?:초(?!등)|s(?:ec(?:ond)?s?)?\b)", re.I)


def validate_authored_timing(text, source):
    """Reject generated second-based directions unsupported by the authored material."""
    def markers(value):
        points, windows = set(), set()
        for match in _TIME_TOKEN.finditer(mask_dialogue(value)):
            end = float(match[2])
            points.add(end)
            if match[1] is not None:
                start = float(match[1])
                points.add(start)
                windows.add((start, end))
        return points, windows

    points, windows = markers(text)
    if points:
        authored_points, authored_windows = markers(source)
        if not points <= authored_points or not windows <= authored_windows:
            raise RuntimeError("AI가 요청에 없는 초 단위 시간 지시를 추가했습니다. 다시 시도하세요.")


def validate_draft_cards(scenes):
    """Return validated story and direction fields, preserving authored wording."""
    if not isinstance(scenes, list) or not 1 <= len(scenes) <= 40:
        raise ValueError("시나리오 씬 목록을 확인하세요.")
    cards = []
    for scene in scenes:
        if (not isinstance(scene, dict) or not isinstance(scene.get("title"), str)
                or not scene["title"].strip() or len(scene["title"]) > 120
                or not isinstance(scene.get("prompt"), str) or not scene["prompt"].strip() or len(scene["prompt"]) > 8000
                or not isinstance(scene.get("direction", ""), str) or len(scene.get("direction", "")) > 4000):
            raise ValueError("씬 제목, 본문 및 연출 내용을 확인하세요.")
        card = {key: scene[key] for key in ("title", "prompt", "direction") if key in scene}
        if "characterIds" in scene:
            ids = scene["characterIds"]
            if (not isinstance(ids, list) or len(ids) > 16
                    or any(not isinstance(ident, str) or not 1 <= len(ident) <= 40 for ident in ids)
                    or len(set(ids)) != len(ids)):
                raise ValueError("씬 배역 ID 목록을 확인하세요.")
            card["characterIds"] = ids
        if "locationId" in scene:
            location = scene["locationId"]
            if location is not None and (not isinstance(location, str) or not 1 <= len(location) <= 40):
                raise ValueError("씬 배경 장소 ID를 확인하세요.")
            card["locationId"] = location
        if "durationSeconds" in scene:
            seconds = scene["durationSeconds"]
            if type(seconds) is not int or not 4 <= seconds <= 15:
                raise ValueError("씬 길이는 4~15초 사이의 정수로 입력하세요.")
            card["durationSeconds"] = seconds
        cards.append(card)
    return cards
