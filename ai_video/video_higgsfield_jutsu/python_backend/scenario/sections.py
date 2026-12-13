"""Keep shared scenario settings separate from the directions for each scene."""
import re

COMMON_HEADINGS = ('기본 설정', '캐릭터', '캐릭터 및 보이스', '공통 카메라', '음악', '음성 및 연출 조건')
SCENE_HEADING = re.compile(r'(?:씬|장면|scene|shot)[ \t]*\d+\b', re.I)
GUIDE_HEADING = re.compile(r'(?:씬|장면)[ \t]*\d+[.：:]?[ \t]+공통 연출 가이드')
_FOOTER_DIVIDER = re.compile(r'(?m)^---[ \t]*(?:\r?\n[ \t]*)*\Z')
_SETTING_BULLET = re.compile(r'(?m)^[-*+][ \t]+')
_SETTING_LABEL = re.compile(r'([^:\r\n：]+?)[ \t]*[:：][ \t]*')


def mask_dialogue(text):
    return re.sub(r'"[^"\\]*(?:\\.[^"\\]*)*"|“[^”]*”',
                  lambda match: re.sub(r'[^\r\n]', ' ', match[0]), text)


_INLINE_WARDROBE = re.compile(
    r'(?<![\w-])(?P<clothing>[가-힣A-Za-z]+(?:[ \t]+복장)?)'
    r'(?:을|를)[ \t]*(?P<wearing>입은|착용한|한)[ \t]+'
    r'(?P<role>여자|여성|남자|남성)[ \t]*(?P<number>\d+)'
    r'(?=$|[\s,.!?·)]|(?:은|는|이|가|와|과|도)(?=\W|$))'
)


def inline_wardrobe_assignments(text):
    """Split explicit numbered wearing clauses on the internal scenario copy."""
    unquoted = re.sub(r'‘[^’]*’', lambda match: ' ' * len(match[0]), mask_dialogue(text))
    assignments = []
    for line in unquoted.splitlines():
        if re.match(r'\s*(?:[-*+]\s*)?(?:대사|발성|dialogue)\s*[:：]', line, re.I):
            continue
        if re.search(r'않|말고|흉내|척|경우|대신|아니', line):
            continue
        for match in _INLINE_WARDROBE.finditer(line):
            clothing = match['clothing']
            if match['wearing'] == '한' and not clothing.endswith(('복', '복장', '차림')):
                continue
            assignment = {'wearer': f"{match['role']} {match['number']}", 'clothing': clothing}
            if assignment not in assignments:
                assignments.append(assignment)
    return assignments


def scenario_sections(text):
    """Split on section headings outside quoted dialogue."""
    headings = list(re.finditer(r'(?m)^##[ \t]+([^\r\n]+?)[ \t]*\r?$', mask_dialogue(text)))
    sections = [('', text[:headings[0].start()] if headings else text)]
    for index, heading in enumerate(headings):
        end = headings[index + 1].start() if index + 1 < len(headings) else len(text)
        name = text[heading.start() + 2:heading.end()].strip(' \t\r')
        sections.append((name, text[heading.end():end]))
    return sections


def _card_sections(prompt, *, final):
    sections = scenario_sections(prompt.strip())
    scenes = [index for index, (name, _) in enumerate(sections)
              if SCENE_HEADING.match(name) and not GUIDE_HEADING.fullmatch(name)]
    if len(scenes) != 1:
        return None
    scene = scenes[0]
    conditions = next((index for index, (name, _) in enumerate(sections)
                       if index > scene and name == '음성 및 연출 조건'), None)
    legacy_camera = (final and conditions is not None
                     and not any(name in COMMON_HEADINGS[:-1] for name, _ in sections[scene + 1:]))
    parsed = []
    footer = False
    for index, (name, body) in enumerate(sections):
        guide = index > scene and GUIDE_HEADING.fullmatch(name)
        if index > scene and (name in COMMON_HEADINGS or guide):
            previous_name, previous_body, previous_scope = parsed[-1]
            divider = _FOOTER_DIVIDER.search(mask_dialogue(previous_body))
            if divider:
                parsed[-1] = (previous_name, previous_body[:divider.start()], previous_scope)
                footer = True
        if guide:
            footer = True
            name = ''
        if name == '카메라' and (footer or (legacy_camera and abs(index - conditions) == 1)):
            name = '공통 카메라'
        scope = 'footer' if footer else 'preface' if index < scene else 'scene'
        parsed.append((name, body, scope))
    return parsed


def _setting_entries(name, body):
    """Compare whole bullets, including all continuation lines."""
    body = body.strip('\r\n').rstrip()
    if not body.strip():
        return {}
    bullets = list(_SETTING_BULLET.finditer(mask_dialogue(body))) if name == '기본 설정' else []
    if not bullets or body[:bullets[0].start()].strip():
        return {body: body}
    entries = {}
    for index, bullet in enumerate(bullets):
        end = bullets[index + 1].start() if index + 1 < len(bullets) else len(body)
        content = body[bullet.end():end].rstrip()
        label = _SETTING_LABEL.match(content)
        key = f'{label[1]}: {content[label.end():]}' if label else content
        entries.setdefault(key, body[bullet.start():end].rstrip())
    return entries


def order_scenario_sections(scenes):
    """Keep exact shared settings once in the last card, with local overrides in place."""
    cards = [_card_sections(scene['prompt'], final=index == len(scenes) - 1)
             for index, scene in enumerate(scenes)]
    occurrences = {heading: set() for heading in COMMON_HEADINGS}
    shared = {heading: {} for heading in COMMON_HEADINGS}
    key_cards = {heading: {} for heading in COMMON_HEADINGS}
    for index, sections in enumerate(cards):
        for name, body, scope in sections or ():
            if name not in shared:
                continue
            occurrences[name].add(index)
            for key, value in _setting_entries(name, body).items():
                if scope == 'footer':
                    shared[name].setdefault(key, value)
                key_cards[name].setdefault(key, set()).add(index)

    ordered = []
    for index, (scene, sections) in enumerate(zip(scenes, cards)):
        if sections is None or not any(name in shared or scope == 'footer' for name, _, scope in sections):
            ordered.append(dict(scene))
            continue
        kept, local_preface = [], []
        for name, body, scope in sections:
            if name not in shared:
                if name:
                    body = body.strip('\r\n').rstrip()
                    kept.append(f'## {name}\n{body}' if body else f'## {name}')
                elif body.strip():
                    kept.append(body.strip())
                continue
            entries = _setting_entries(name, body)
            legacy_shared = len(occurrences[name]) == 1 and (scope == 'preface' or index == len(cards) - 1)
            local = []
            for key, value in entries.items():
                repeated_everywhere = len(cards) > 1 and len(key_cards[name][key]) == len(cards)
                if scope == 'footer' or legacy_shared or repeated_everywhere or key in shared[name]:
                    shared[name].setdefault(key, value)
                else:
                    local.append(value)
            if local:
                target = local_preface if scope == 'preface' else kept
                target.append(f'## 씬별 {name}\n' + '\n'.join(local))
        ordered.append({**scene, 'prompt': '\n\n'.join(kept + local_preface)})

    footer = [f'## {name}\n' + ('\n' if name == '기본 설정' else '\n\n').join(entries.values())
              for name, entries in shared.items() if entries]
    if ordered and footer:
        ordered[-1]['prompt'] += '\n\n---\n\n' + '\n\n'.join(footer)
    return ordered
