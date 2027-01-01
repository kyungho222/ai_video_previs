"""Conservatively add explicitly requested catalog props missing from a scene."""
from copy import deepcopy
from functools import lru_cache
import re
import hashlib
import json
import math
from ..resources.scene_props import CATALOG, scene_prop_key, scene_prop_parts
from ..layout.prop_layout import default_prop_spec, prop_position, add_environment_backdrop

# Camera terms usually describe the viewpoint, rather than a physical prop.
EXCLUDED_ALIASES = {'camera', '카메라'}
NEGATION = re.compile(r'^(?:\s|[이가은는을를도와과,])*?(?:없(?:다|는|이|고|음|어)|빼|제외|제거|치우|놓지\s*않|두지\s*않|만들지\s*않)', re.I)
# Linguistic roles, separate from independent prop instances and mesh definitions.
MATERIAL_MODIFIERS = {'나무','돌','wood','stone','glass','metal','유리','철'}
REFERENCE_NOUNS = {'document':('자료','서류','문서','document','paper'), 'pen':('펜','pen'),
                   'spoon':('숟가락','spoon'),
                   'cup':(*CATALOG['cup'][0],'잔','찻잔','술잔','커피잔','커피 잔')}
# Spatial source terms authorize a proposed environment object; they do not
# require an extra executable object in every scene mentioning that location.
CONTEXT_OBJECT_NOUNS = {'window':('창가','창밖')}

# The registry tracks a shared prop role. The source label still selects a
# specialized proxy when its geometry matters to execution.
_BASE_PROP_ROLES = {
    'swivel_chair': 'chair', 'driver_seat': 'chair', 'subway_seat': 'chair',
    'beach_ball': 'ball', 'nightstand': 'table', 'table_tennis_table': 'table',
    'billiard_table': 'table', 'flat_rock': 'rock', 'exercise_bench': 'bench',
    'sliding_door': 'door', 'revolving_door': 'door', 'subway_door': 'door',
    'basketball_hoop': 'goal', 'suitcase': 'bag',
}
_KOREAN_PROP_PARTICLES = (
    r'(?:들)?(?:으로부터|으로|에서|에게|까지|부터|처럼|보다|하고|랑|와|과|의|이|가|을|를|은|는|도|에|로|만|다)?'
    r'(?:은|는|도|만)?(?=[^가-힣A-Za-z0-9_]|$)'
)
_COMPOUND_PROP_HEADS = {
    alias: key
    for key, (aliases, _) in CATALOG.items()
    if key not in _BASE_PROP_ROLES
    for alias in aliases
    if re.fullmatch(r'[가-힣]{2,}', alias) and alias not in EXCLUDED_ALIASES | MATERIAL_MODIFIERS
}
_COMPOUND_PROP = re.compile(
    r'(?<![가-힣A-Za-z0-9_])[가-힣]+?(?P<head>'
    + '|'.join(map(re.escape, sorted(_COMPOUND_PROP_HEADS, key=len, reverse=True)))
    + r')(?=' + _KOREAN_PROP_PARTICLES + r')'
)


def _base_prop_role(key):
    return _BASE_PROP_ROLES.get(key, key)


def _visual_inventory_source(text):
    """Sound descriptions are preserved in the prompt, not visual prop declarations."""
    from ..scenario.contract import scene_directive
    lines=[]; sound=False
    for line in str(text or '').splitlines():
        directive=scene_directive(re.sub(r'^[-*+]\s+', '', line.strip()))
        if directive:sound=directive[0]=='sound'
        elif not line.strip() or re.match(r'^\s*(?:장면|scene|shot)\s*\d+',line,re.I):sound=False
        if not sound:lines.append(line)
    return '\n'.join(lines)


def _seat_reference_resolutions(text):
    """Resolve only a generic leaning reference after one actor returns to a seat.

    This does not equate furniture types: an independently mentioned chair, a
    second actor, a new destination or a paragraph boundary keeps both objects.
    """
    people_text = re.sub(r'(남성|남자|여성|여자)(?=[이가은는을를와과도의에](?:\s|$))', r'\1 ', text)
    if len(extract_requested_people(people_text)) != 1 or re.search(
            r'(?:두|세|네|여러|다수의)\s*(?:명|인|사람)|(?:남성|남자|여성|여자)\s*(?:두|세|네|여러)', text):
        return []
    mentions = list(re.finditer(r'의자|\bchairs?\b', text, re.I))
    if not mentions:
        return []
    aliases = {alias: role for role in ('sofa', 'bench') for alias in CATALOG[role][0]
               if not alias.isascii()}
    anchor = re.compile('(' + '|'.join(map(re.escape, aliases)) + r')(?:으로|로)\s*(?:다시\s*)?돌아(?:와|온|오|가|간)')
    resolutions = []
    for mention in mentions:
        start = max((m.end() for m in re.finditer(r'\n\s*\n', text[:mention.start()])), default=0)
        end_match = re.search(r'\n\s*\n', text[mention.end():])
        end = mention.end() + end_match.start() if end_match else len(text)
        before, after = text[start:mention.start()], text[mention.end():end]
        anchors = list(anchor.finditer(before))
        if not anchors or len({aliases[m[1]] for m in anchors}) != 1:
            return []
        previous = anchors[-1]
        bridge = before[previous.end():]
        subject_pattern = r'(?<![가-힣A-Za-z])([가-힣A-Za-z]+?)(?:은|는|이|가)(?=\s)'
        actors = re.findall(subject_pattern, before[:previous.start()])
        subsequent = re.findall(subject_pattern, bridge)
        if not actors or any(actor != actors[-1] for actor in subsequent):
            return []
        if any(alias in bridge and role != aliases[previous[1]] for alias, role in aliases.items()):
            return []
        # Only unqualified generic wording, followed by the same seated lean.
        if (mention[0] != '의자' or len(bridge) > 200
                or re.search(r'다른|새로운|별도|옆|각각|옮겨|이동|일어나', bridge)
                or not re.search(r'(?:며|고|와|다시|같은|그|여성[이가은는]|남성[이가은는])\s*$', before)
                or not re.match(r'에\s*(?:(?![.!?\n]).){0,60}몸을\s*기(?:대|댄)', after)):
            return []
        resolutions.append({'role': aliases[previous[1]], 'label': previous[1],
                            'start': mention.start(), 'end': mention.end(),
                            'sourceQuote': text[start + previous.start():mention.end() + re.search(r'[.!?\n]|$', after).start()],
                            'reason': 'same_actor_returned_seating_reference'})
    return resolutions


@lru_cache(maxsize=2048)
def _object_alias_pattern(alias):
    if alias.isascii():
        pattern = r'(?<![a-z])' + re.escape(alias) + r's?(?![a-z])'
    elif len(alias) == 1:
        pattern = r'(?<![가-힣])' + re.escape(alias) + r'(?=이|가|을|를|은|는|과|와|도|에|으로|의|[\s,.!?]|$)'
    else:
        pattern = r'(?<![가-힣A-Za-z])' + re.escape(alias) + r'(?=' + _KOREAN_PROP_PARTICLES + r')'
    return re.compile(pattern, re.I)


def _mentions(text, *, include_unmodeled=False, include_context=False):
    from .scene_intent import attached_control_offsets

    text = _visual_inventory_source(text)
    attached_controls = set(attached_control_offsets(text))
    matches = []
    vocabulary={key:value[0] for key,value in CATALOG.items()}
    if include_unmodeled:vocabulary.update(REFERENCE_NOUNS)
    if include_context:
        for key,terms in CONTEXT_OBJECT_NOUNS.items():vocabulary[key]=(*vocabulary.get(key,()),*terms)
    for key, aliases in vocabulary.items():
        for alias in aliases:
            if alias in EXCLUDED_ALIASES:
                continue
            for match in _object_alias_pattern(alias).finditer(text):
                if alias == '노' and text[match.end():].startswith('을'):
                    continue  # 노을 is sunset. The object-marker form for the oar is 노를.
                # Korean 책장 is both a bookcase and a page. A page-turning
                # predicate is not evidence for a separate furniture instance.
                if alias == '책장' and re.match(
                    r'(?:을|를|이|가)?\s*(?:(?:천천히|빠르게|조심스럽게|'
                    r'(?:한|두|세|네|몇|\d+)\s*장(?:씩|을)?)\s*)*(?:넘기|넘긴|넘겨|넘겼|넘김|넘어가)',
                    text[match.end():]):
                    continue
                matches.append((match.start(), match.end(), key, match.group()))
    for match in _COMPOUND_PROP.finditer(text):
        key = _COMPOUND_PROP_HEADS[match['head']]
        matches.append((match.start(), match.end(), key, match[0]))
    has_capture_device = any(key in ('phone', 'camera') for _, _, key, _ in matches)
    resolutions = {row['start']: row for row in _seat_reference_resolutions(text)}
    selected = []
    for start, end, key, word in sorted(matches, key=lambda m: (m[0], -(m[1] - m[0]))):
        context = text[max(0, start - 32):start]
        if start in attached_controls:
            continue
        if (key == 'button' and has_capture_device
                and re.search(r'(?:셔터|shutter)\s*$', context, re.I)
                and not re.search(r'(?:별도|독립형|리모컨|원격|\bremote\b|\bseparate\b)[^.!?\n]*$', context, re.I)):
            continue
        if word.lower() in MATERIAL_MODIFIERS and re.match(
                r'\s+(?:조각|토막|톱밥|가루|파편|판자|칩|(?:pieces?|chips?|fragments?|dust|planks?)(?![a-z]))', text[end:], re.I):
            # A material fragment is its own source-backed prop, not the whole
            # catalog tree/rock from which the material originated.
            continue
        if word.lower() in MATERIAL_MODIFIERS and re.match(
                r'(?:으로|로)\s*(?:된|만든|만들어진|제작된|제작한)(?=\s|$)', text[end:]):
            # Explicit material grammar remains an attribute even when unknown
            # adjectives or a non-catalog noun follow it; it is not a new prop.
            continue
        if word.lower() in MATERIAL_MODIFIERS and any(
            other_start>=end and other_key!=key and other_start-end<=12 and
            re.fullmatch(r'(?:\s|제|재질|소재|으로|로|만든|된|의)*',text[end:other_start])
            for other_start,_,other_key,_ in matches):
            continue
        if any(start < old[1] and end > old[0] for old in selected):
            continue
        resolved = resolutions.get(start) if key == 'chair' else None
        selected.append((start, end, _base_prop_role(resolved['role'] if resolved else key),
                         resolved['label'] if resolved else word))
    # The last explicit mention is used for revisions; ambiguous negative phrases are ignored.
    result = {}
    for start, end, key, word in selected:
        result[key] = None if NEGATION.match(text[end:end + 35]) else word
    return [(key, word) for key, word in result.items() if word]


PERSON_TYPES = {'남성': 'male', '남자': 'male', '여성': 'female', '여자': 'female',
                'man': 'male', 'men': 'male', 'woman': 'female', 'women': 'female'}
_KOREAN_QUANTITIES = {
    '한': 1, '두': 2, '세': 3, '네': 4, '다섯': 5, '여섯': 6,
    '일곱': 7, '여덟': 8, '아홉': 9, '열': 10,
}
_QUANTITY_WORD = '|'.join(_KOREAN_QUANTITIES)
_PERSON_QUANTITY = rf'(?:[0-9]{{1,3}}|{_QUANTITY_WORD})'
_PERSON_COUNT_UNIT = r'(?:명|인)(?=(?:으로|에게|씩|만|이|가|은|는|을|를|과|와|도|의)?(?:\W|$))'
PERSON_PATTERN = re.compile(
    rf'(?<![가-힣A-Za-z0-9])'
    rf'(?:(?P<leading_count>{_PERSON_QUANTITY})[ \t]*(?:명|인)(?:의)?[ \t]*'
    rf'|(?P<leading_word>{_QUANTITY_WORD})[ \t]+)?'
    r'(?:성인[ \t]*)?'
    r'(?P<category>남성|남자|여성|여자|women|woman|men|man)'
    r'(?:(?![가-힣A-Za-z])|(?=(?:인|이며|이고|이다|으로|에게|께서|[이가은는을를와과도의에])(?:\s|[,.:!?()\[\]]|$)))'
    rf'(?:[ \t]*(?:(?P<trailing_count>{_PERSON_QUANTITY})[ \t]*{_PERSON_COUNT_UNIT}'
    r'|(?P<slot>\d+)))?', re.I,
)


_LETTERED_PERSON = re.compile(
    r'(?<![\w-])(?:인물|등장인물|캐릭터|배역|person|character|actor|cast)[ \t]+([A-Z])'
    r'(?=(?:은|는|이|가|의|을|를|와|과|에게|께서)?(?:[^\w-]|$))'
)
_GENDERED_CAST_LABEL = re.compile(
    r'(?<![\w-])(여자|여성|남자|남성)[ \t]*([A-Z])'
    r'(?=(?:은|는|이|가|의|을|를|와|과|에게|께서)?(?:[^\w-]|$))'
)
_NUMBERED_PLAYER_LABEL = re.compile(
    r'(?<![\w-])(?:player|선수)[ \t]+([1-9]\d?)'
    r'(?=(?:은|는|이|가|의|을|를|와|과|에게|께서)?(?:[^\w-]|$))', re.I
)


_KINSHIP_GENDER = {'언니': 'female', '누나': 'female', '형': 'male', '오빠': 'male', '동생': 'person'}
_KINSHIP_SPEAKER = re.compile(
    r'(?m)^[ \t]*(?:[-*][ \t]*)?(?:대사[ \t]*[:：][ \t]*)?'
    r'(언니|누나|형|오빠|동생)[ \t]*[:：][ \t]*["“]'
)


def gendered_cast_role(label):
    match = _GENDERED_CAST_LABEL.fullmatch(label.strip()) if isinstance(label, str) else None
    return (PERSON_TYPES[match[1]], ord(match[2]) - ord('A') + 1) if match else None


def authored_cast_labels(source):
    """Keep the original spelling of each explicitly named cast slot."""
    labels = {}
    text = _registry_source(source)
    for match in _GENDERED_CAST_LABEL.finditer(text):
        labels.setdefault(gendered_cast_role(match[0]), match[0])
    for match in _NUMBERED_PLAYER_LABEL.finditer(text):
        labels.setdefault(('person', int(match[1])), match[0])
    if labels or extract_requested_people(text) or _LETTERED_PERSON.search(text):
        return labels
    # Distinct speaker labels identify separate roles. A kinship word inside
    # someone else's quoted dialogue does not declare a cast member.
    kinship = dict.fromkeys(_KINSHIP_SPEAKER.findall(str(source or '')))
    if len(kinship) >= 2:
        counts = {}
        for label in kinship:
            gender = _KINSHIP_GENDER[label]
            counts[gender] = counts.get(gender, 0) + 1
            labels[gender, counts[gender]] = label
    return labels


def lettered_person_alias(label):
    """A bare letter is an alias only when the label declares that person."""
    if isinstance(label, str) and (match := _LETTERED_PERSON.match(label.strip())):
        return match[1]
    return None


def extract_requested_people(text, *, enforce_previs_capacity=False):
    """Deduplicate explicit numbered identities and explicit gender counts."""
    text = str(text or '')
    people = {}
    for match in PERSON_PATTERN.finditer(text):
        category = PERSON_TYPES[match['category'].casefold()]
        count = match['trailing_count'] or match['leading_count'] or match['leading_word']
        token = count or match['slot'] or '1'
        number = _KOREAN_QUANTITIES[token] if token in _KOREAN_QUANTITIES else int(token)
        if NEGATION.match(text[match.end():match.end() + 35]):
            continue
        if enforce_previs_capacity and count:
            from .scene_contract import SceneValidationError, cast_capacity_issues
            if issues := cast_capacity_issues(number, path='objectRegistry'):
                raise SceneValidationError(issues)
        if not 1 <= number <= 24:
            continue
        indices = range(1, number + 1) if count else (number,)
        people.update(dict.fromkeys((category, index) for index in indices))
    return list(people)


def _known_person(subject):
    text = str(subject.get('id', '')) + ' ' + str(subject.get('label', ''))
    match = re.search(r'(female|woman|women|여성|여자|male|man|men|남성|남자)[_\s-]*(\d+)', text, re.I)
    if not match:
        return None
    category = PERSON_TYPES.get(match.group(1).lower(), match.group(1).lower())
    if category not in ('male', 'female'):
        return None
    return category, int(match.group(2))


def _registry_source(source, *, keep_scene_boundaries=False):
    """Inventory evidence excludes titles and spoken/printed quotation contents."""
    text = re.sub(r'"(?:\\.|[^"\\])*"|“[^”]*”', '', str(source or ''))
    lines=[]
    kinds = r'장면|scene|shot|씬' if keep_scene_boundaries else r'장면|scene|shot'
    for line in text.splitlines():
        if re.match(r'^\s*(?:#{1,6}\s*)?(?:제목|title)\s*[:：]',line,re.I):continue
        heading = re.match(rf'^\s*(?:#{{1,6}}\s*)?(?:{kinds})\s*(\d+)\s*[.:：)\-]?\s*(.*)', line, re.I)
        if heading:
            if keep_scene_boundaries:
                lines.append(f'## 씬 {heading[1]}')
            tail = heading[2]
            # A heading-only title is not an object declaration; inline action
            # sentences and explicitly labeled directions remain source evidence.
            if not (re.search(r'다[.!?。]?\s*$',tail) or
                    re.match(r'\(?(?:행동|상황|action)\b',tail,re.I) or
                    re.search(r'[.!?。]\s*$',tail)):
                continue
            line=tail
        lines.append(line)
    return '\n'.join(lines)


def _neutral_person(text):
    # Neutral roles supply identity only, never gender, age or plural headcount.
    return re.search(r'(?<![가-힣A-Za-z])(?:주인공|인물|사람|person|protagonist)(?=[이가은는을를도의에]|[\s,:.!?)]|$)',
                     str(text or ''),re.I) is not None


def _literal_prop_role(label):
    # Identity only: a literal source noun does not imply a mesh or coordinates.
    words=str(label or '').strip().split()
    return 'literal_'+hashlib.sha256(words[-1].casefold().encode('utf-8')).hexdigest()[:12] if words else None


_NONOBJECTS = {'마음','생각','기분','감정','용기','희망','시간','기회','관심','시선','자세','균형',
        '아이','어린이','아기','노인','친구','상대방','동료','직원','동생','형','누나','언니','오빠',
        '아버지','어머니','엄마','아빠','할머니','할아버지','손자','손녀',
        '동물','강아지','반려견','고양이','반려묘','토끼','새','새끼','병아리','강아지들',
        '손','손목','손가락','팔','팔꿈치','어깨','머리','얼굴','목','허리','무릎','다리','발','몸','상체','하체'}


def contextual_gaze_targets(text):
    """Contextual place nouns become landmarks only for an explicit visual target."""
    targets = {}
    for phrase in re.finditer(r'([가-힣]+?)(?:을|를)\s*(?:다시\s*)?(?:바라(?:보|본|볼|봤)|응시)|'
                              r'(창밖|창가)의\s*풍경(?:을|를)\s*(?:다시\s*)?(?:바라(?:보|본|볼|봤)|응시)', text or ''):
        if re.match(r'[^.!?\n]{0,8}(?:않|말고|금지)', text[phrase.end():]):
            continue
        for role, terms in CONTEXT_OBJECT_NOUNS.items():
            if (phrase[1] or phrase[2]) in terms:
                targets[role] = CATALOG[role][0][0]
    return targets


def cross_card_handheld_uses(text):
    """Keep literal item identity when a pickup and later use name the same object."""
    from .scene_intent import source_scene_sections
    from ..scenario.sections import mask_dialogue

    from ..assets.asset_object_bindings import character_role_terms

    uses = {}
    for card, section in enumerate(source_scene_sections(text)):
        body = section['text'][len(section['heading']):]
        for clause in re.split(r'[.!?\n]', mask_dialogue(body)):
            if re.search(r'않|없|금지|말고', clause):
                continue
            for match in re.finditer(r'(?<![가-힣])([가-힣]{2,16})(?:을|를)\s*'
                                     r'(꺼낸|꺼내|집어\s*든|집어\s*들|펼친|펼쳐|품에\s*안)', clause):
                label, verb = match.groups()
                if label in _NONOBJECTS or character_role_terms(label) or extract_requested_people(label) or _neutral_person(label):
                    continue
                uses.setdefault(label, []).append((card, clause.strip(), verb))
    return {label: rows for label, rows in uses.items()
            if any(verb.startswith(('꺼', '집어')) and any(later > card for later, _, _ in rows)
                   for card, _, verb in rows)}


def _source_handheld_props(text, *, source=None):
    """Register positive literal manipulation evidence beyond the mesh catalog."""
    pattern=re.compile(r'(?<![가-힣A-Za-z])([가-힣]{2,16})(?:을|를)\s*'
        r'(?:(?:단단히|가볍게|살짝|조심스럽게|꽉|양손으로|한손으로|왼손으로|오른손으로)\s*)*'
        r'(?:쥐(?:고|어|었|는|며)|들고|든\s*채)')
    from ..assets.asset_object_bindings import character_role_terms
    found={}
    for sentence in re.split(r'[.!?\n]',text):
        if (not re.search(r'(?:왼|오른|양|두|한)?\s*손(?:에|으로)',sentence)
                or re.search(r'않|없|금지|말고|\b(?:not|never|without)\b',sentence,re.I)):continue
        for match in pattern.finditer(sentence):
            label=match[1]
            parent=sentence[:match.start()].strip().split()
            attached=(label in ('손잡이','뚜껑','좌석','등받이','바퀴','문짝','서랍') and parent
                and bool(_mentions(parent[-1].removesuffix('의'),include_unmodeled=True)))
            if (label in _NONOBJECTS or attached or _mentions(label,include_unmodeled=True)
                    or character_role_terms(label) or extract_requested_people(label) or _neutral_person(label)):
                continue
            found.setdefault(_literal_prop_role(label),{'label':label,'sourceQuote':sentence.strip()})
    for label, rows in cross_card_handheld_uses(source or text).items():
        if not _mentions(label, include_unmodeled=True):
            found.setdefault(_literal_prop_role(label), {'label': label, 'sourceQuote': rows[0][1]})
    return found


def scoped_personal_props(source, actors):
    """Find explicit per-person quantities in a single action clause."""
    from .scene_execution_links import _is_clause_subject
    from ..scenario.contract import scene_directive

    result = {}
    for line in source.splitlines():
        directive = scene_directive(re.sub(r'^[-*+]\s+', '', line.strip()))
        if directive and directive[0] != 'action':
            continue
        if re.search(r'["“”]', line):
            continue
        for clause in re.split(r'[.!?;]', line):
            for match in re.finditer(r'각자(?:의)?\s+|각각(?:의)?\s+|\btheir\s+own\s+', clause, re.I):
                rest = clause[match.end():]
                # Limit scope to the adjacent noun, with an optional held-state modifier.
                noun = re.match(r'(?:손에\s+든\s+)?([가-힣]+(?:\s+잔)?|[a-z]+)', rest, re.I)
                if not noun:
                    continue
                mentions = _mentions(noun[1], include_unmodeled=True)
                if len(mentions) != 1:
                    continue
                role, label = mentions[0]
                if not re.match(r'(?:손에\s+든\s+)?' + re.escape(label) + r'(?![A-Za-z0-9_])', rest, re.I):
                    continue
                if NEGATION.match(rest[rest.casefold().find(label.casefold()) + len(label):]):
                    continue
                before = clause[:match.start()]
                owners = [a['id'] for a in actors if _is_clause_subject(before, a)]
                group = re.search(r'(두|세|네)\s*(?:사람|명|인)\s*(?:모두|은|는|이|가)?\s*(?:다시\s*)?$|(?:모두|다\s+같이|\bboth\b|\ball\b)\s*(?:다시\s*)?$', before, re.I)
                if group and not owners and (group[1] is None or {'두': 2, '세': 3, '네': 4}[group[1]] == len(actors)):
                    owners = [a['id'] for a in actors]
                if len(owners) >= 2:
                    evidence = result.setdefault(role, {'label': label, 'owners': [], 'sourceQuote': clause.strip()})
                    evidence['owners'] = list(dict.fromkeys([*evidence['owners'], *owners]))
    return result


def _registry_role(subject):
    if subject.get('kind') == 'human':
        numbered=_known_person(subject)
        if numbered:return numbered
        if re.fullmatch(r'requested_person_[1-9]\d*', subject.get('id', '')) and subject.get('label') in _KINSHIP_GENDER:
            return ('person', int(subject['id'].rsplit('_', 1)[1]))
        if named := gendered_cast_role(subject.get('label')):
            return named
        if player := _NUMBERED_PLAYER_LABEL.fullmatch(subject.get('label') or ''):
            return ('person', int(player[1]))
        letter = lettered_person_alias(subject.get('label'))
        if letter:
            return ('person', ord(letter) - ord('A') + 1)
        if match := _NUMBERED_NEUTRAL_CAST.match(str(subject.get('label') or '')):
            return ('person', int(match[1]))
        people=extract_requested_people(str(subject.get('label','')))
        return (people[0][0],None) if len(people)==1 else ('person',1) if _neutral_person(subject.get('label')) else None
    if subject.get('kind') == 'prop':
        label = str(subject.get('label') or '')
        mentions = _mentions(label, include_unmodeled=True) or _mentions(str(subject.get('id') or ''), include_unmodeled=True)
        return mentions[0][0] if len(mentions) == 1 else _literal_prop_role(subject.get('label')) if not mentions else None
    return None


def normalize_previs_cast(value):
    """Validate the previously confirmed cast supplied by a production client."""
    from hashlib import blake2s

    from .scene_contract import cast_capacity_issues

    if not isinstance(value, list) or cast_capacity_issues(len(value)):
        raise ValueError('프리비즈 배역 목록 또는 인원수를 확인하세요.')
    cast = []
    for slot, row in enumerate(value, 1):
        if not isinstance(row, dict):
            raise ValueError('프리비즈 배역 형식을 확인하세요.')
        name, role, asset_id = row.get('name'), row.get('role', ''), row.get('assetId')
        if (not isinstance(name, str) or not name.strip() or len(name) > 80
                or not isinstance(role, str) or len(role) > 120
                or (asset_id is not None and (not isinstance(asset_id, str) or not asset_id or len(asset_id) > 36))
                or '\n' in name or '\r' in name):
            raise ValueError('프리비즈 배역 이름, 역할 또는 에셋을 확인하세요.')
        genders = {gender for gender, _ in extract_requested_people(role) if gender in ('male', 'female')}
        category = next(iter(genders)) if len(genders) == 1 else 'person'
        plan_id = row.get('id')
        if plan_id is not None and (not isinstance(plan_id, str) or not plan_id.strip() or len(plan_id) > 40):
            raise ValueError('프리비즈 배역 ID를 확인하세요.')
        identity = 'id:' + plan_id.strip() if plan_id is not None else 'name:' + name.strip().casefold()
        token = blake2s(identity.encode('utf-8'), digest_size=8).hexdigest()
        cast.append({'id': f'production_{category}_cast_{token}', 'label': name.strip(),
                     'kind': 'human', 'role': (category, slot), 'assetId': asset_id})
    labels = [row['label'].casefold() for row in cast]
    assets = [row['assetId'] for row in cast if row['assetId']]
    ids = [row['id'].split('_')[-1] for row in cast]
    if len(set(labels)) != len(labels) or len(set(ids)) != len(ids) or len(set(assets)) != len(assets):
        raise ValueError('프리비즈 배역 ID, 이름 또는 캐릭터 에셋이 중복되었습니다.')
    return cast


def numbered_cast_group_members(text, actors):
    by_role = {}
    for actor in actors:
        key = _numbered_cast_key(actor['label'])
        if key:
            by_role.setdefault(key[0], {})[key[1]] = actor['id']
    found = set()
    for label, by_number in by_role.items():
        pattern = (rf'(?<![\w-]){re.escape(label)}\s*([1-9]\d?)'
                   r'((?:\s*(?:,|과|와|및|[~～–-])\s*[1-9]\d?)+)'
                   r'(?=(?:이|가|은|는|도|이랑|과|와)?(?:\W|$))')
        for match in re.finditer(pattern, text):
            numbers = [int(match[1])]
            for connector, token in re.findall(r'([,과와~～–-]|및)\s*([1-9]\d?)', match[2]):
                number = int(token)
                numbers.extend(range(numbers[-1] + 1, number + 1) if connector in '~～–-' else (number,))
            if len(numbers) > 1 and all(number in by_number for number in numbers):
                found.update(by_number[number] for number in numbers)
    return found


def _distributed_prop_quantities(text, actors):
    from .scene_execution_links import _is_clause_subject

    quantities = {}
    role_labels = {key[0] for actor in actors if (key := _numbered_cast_key(actor['label']))}
    role_labels.update(('사람', '인물', '캐릭터', '참가자'))
    kind_pattern = '|'.join(map(re.escape, sorted(role_labels, key=len, reverse=True)))

    def remember(role, prefix):
        members = numbered_cast_group_members(prefix, actors)
        members.update(actor['id'] for actor in actors if _is_clause_subject(prefix, actor))
        count = len(members)
        if not count:
            group = re.match(rf'\s*({_PERSON_QUANTITY})\s*(?:명의\s+)?(?:{kind_pattern})(?:이|가|은|는)(?=\s)', prefix)
            if group:
                word = group[1]
                count = int(word) if word.isdecimal() else _KOREAN_QUANTITIES[word]
        if 1 < count <= len(actors):
            quantities[role] = max(quantities.get(role, 0), count)

    for clause in re.split(r'[.!?;\n]', text):
        for target in re.finditer(
                r'(?:각자|각각|서로)\s+다른\s+([가-힣]{2,16}?)(?:에\s|까지\s|(?:\s+쪽|\s+옆))', clause):
            props = _mentions(target[1], include_unmodeled=True)
            if len(props) == 1:
                remember(props[0][0], clause[:target.start()])
        if not re.search(r'각자|각각', clause):
            continue
        for mention in re.finditer(
                r'(?<![가-힣])(?:각자\s+|각각\s+)?(?:자기\s+|빈\s+|작은\s+|큰\s+)?'
                r'([가-힣]{2,16})(?:을|를)\s*(?:각자\s+|각각\s+)?'
                r'(?:집어\s*들|들(?:어|고|며|었다)|쥐(?:고|며)|잡(?:아|고|으며))', clause):
            if not re.search(r'각자|각각', mention[0]) or NEGATION.match(clause[mention.end():]):
                continue
            prop = _mentions(mention[1], include_unmodeled=True)
            if len(prop) != 1:
                continue
            remember(prop[0][0], clause[:mention.start()])
    return quantities


def build_object_registry(source, *, baseline=None, assets=(), confirmed_cast=(), fixed_cast=False):
    """Freeze supported identity facts, never fabricate execution geometry."""
    from .scene_contract import KINDS, SceneValidationError, cast_capacity_issues
    text = _visual_inventory_source(_registry_source(source, keep_scene_boundaries=True))
    rows = []
    for row in (baseline or {}).get('subjects', []):
        if not isinstance(row, dict) or not isinstance(row.get('id'), str) or row.get('kind') not in KINDS:
            continue
        if fixed_cast and row['kind'] == 'human':
            continue
        rows.append({'id': row['id'], 'kind': row['kind'], 'label': row.get('label') or row['id'],
                     'role': _registry_role(row), 'required': True, 'source': 'baseline', 'assetIds': []})
    from ..assets.asset_object_bindings import bilingual_person_names

    active_cast = []
    for actor in confirmed_cast:
        terms = (actor['label'], *bilingual_person_names(actor['label']))
        if fixed_cast or any(re.search(r'(?<![\w-])' + re.escape(term)
                         + r'(?:에게|께서|의|은|는|이|가|을|를|과|와|도)?(?![\w-])', text, re.I)
               for term in terms):
            active_cast.append(actor)
    for actor in active_cast:
        entry = {key: actor[key] for key in ('id', 'kind', 'label', 'role')}
        entry['role'] = tuple(entry['role'])
        entry.update(required=True, source='confirmed_cast', explicitCastName=True,
                     assetIds=[actor['assetId']] if actor.get('assetId') else [])
        rows = [row for row in rows if row['id'] != actor['id']]
        rows.append(entry)
    # A removal applies only to a literal, uniquely identified object; no pronoun guesses.
    for row in rows:
        aliases = [row['id'], row['label']]
        if row['kind'] == 'prop' and isinstance(row['role'], str) and row['role'] in CATALOG:
            aliases += list(CATALOG[row['role']][0])
        for alias in aliases:
            if sum(alias in (other['id'], other['label']) or
                   row['role'] is not None and row['role'] == other['role'] for other in rows) > 1:
                continue
            if (not fixed_cast or row['kind'] != 'human') and re.search(
                    re.escape(alias)+r'(?:을|를|은|는)?\s*(?:삭제|제거|제외|없애|빼|remove\b|delete\b)',text,re.I):
                row['required'] = False
    # Reuse the existing person extractor, allowing ordinary Korean case particles.
    people_text = re.sub(r'(남성|남자|여성|여자)(?=[이가은는을를와과도의에](?:\s|$))',r'\1 ',text)
    people = extract_requested_people(_GENDERED_CAST_LABEL.sub(' ', people_text), enforce_previs_capacity=not fixed_cast)
    authored_labels = authored_cast_labels(source)
    if any(row['kind'] == 'human' and row['label'] not in authored_labels.values() for row in rows):
        # On revision, keep established identities when their aliases are unknown.
        authored_labels = {role: label for role, label in authored_labels.items() if label not in _KINSHIP_GENDER}
    people.extend(role for role in authored_labels if role not in people)
    letters = {ord(match[1]) - ord('A') + 1: match[1] for match in _LETTERED_PERSON.finditer(text)}
    people.extend(('person', index) for index in letters if ('person', index) not in people)
    age_roles = _age_qualified_cast(people_text)
    for gender, descriptions in age_roles.items():
        if len(descriptions) > 1:
            for index, label in enumerate(descriptions, 1):
                role = (gender, index)
                if role not in people:
                    people.append(role)
                authored_labels.setdefault(role, f'{label} {index}')
    explicit_roles = list(dict.fromkeys(
        _numbered_cast_key(match[0]) for match in _NUMBERED_CAST_ROLE.finditer(text)
        if not NEGATION.match(text[match.end():])
    ))
    # Group labels are open-ended. A human count plus numbered references
    # establishes the role without needing an occupation dictionary.
    for cast_label, count in _declared_numbered_cast_groups(text).items():
        if not fixed_cast and (issues := cast_capacity_issues(count, path='objectRegistry')):
            raise SceneValidationError(issues)
        if fixed_cast:
            continue
        explicit_roles.extend((cast_label, index) for index in range(1, count + 1)
                              if (cast_label, index) not in explicit_roles)
    for cast_label, number in explicit_roles:
        matching = next((row for row in rows if row['kind'] == 'human'
                         and _numbered_cast_key(row['label']) == (cast_label, number)), None)
        if matching:
            continue
        occupied_roles = {*people, *(row['role'] for row in rows if isinstance(row['role'], tuple))}
        role = ('person', number)
        if role in occupied_roles:
            role = next(('person', i) for i in range(1, len(occupied_roles) + 2)
                        if ('person', i) not in occupied_roles)
        people.append(role)
        authored_labels[role] = f'{cast_label} {number}'
    named_roles = {}
    explicit_cast = {} if fixed_cast else _explicit_cast_identities(source, text)
    for name, aliases in explicit_cast.items():
        keys = _cast_name_keys(name, aliases)
        if any(row['kind'] == 'human' and keys & _cast_name_keys(row['label'], row.get('aliases', ()))
               for row in rows):
            continue
        matching_roles = [role for role, label in authored_labels.items()
                          if keys & _cast_name_keys(label)]
        if matching_roles:
            if len(matching_roles) == 1:
                named_roles[matching_roles[0]] = aliases
            continue
        index = next(i for i in range(1, len(people) + len(rows) + 2)
                     if ('person', i) not in people and all(row['role'] != ('person', i) for row in rows))
        role = ('person', index)
        people.append(role)
        authored_labels[role] = name
        named_roles[role] = aliases
    baseline_people = [row for row in rows if row['kind'] == 'human' and row['required']
                       and row['role'] not in people]
    neutral_count = _neutral_cast_count(text)
    if not fixed_cast and (issues := cast_capacity_issues(neutral_count, path='objectRegistry')):
        raise SceneValidationError(issues)
    missing_people = 0 if fixed_cast else neutral_count - len(people) - len(baseline_people)
    for _ in range(missing_people):
        index = next(i for i in range(1, len(people) + len(rows) + 2) if ('person', i) not in people
                     and all(row['role'] != ('person', i) for row in rows))
        people.append(('person', index))
    from ..layout.office_layout import needs_second_workstation
    if len(people) == 1 and needs_second_workstation(text):
        people.append(('person', 2))
    from ..layout.meeting_layout import meeting_seat_count
    count = meeting_seat_count(text)
    people.extend(('person', index) for index in range(len(people)+1, count+1))
    if not people and not any(row['kind']=='human' for row in rows) and _neutral_person(text):
        people=[('person',1)]
    facts = [('human', (kind, number),
              f'인물 {letters[number]}' if kind == 'person' and number in letters else
              ('여성' if kind == 'female' else '남성' if kind == 'male' else '주인공') + ' ' + str(number))
             for kind, number in people]
    if needs_second_workstation(text):
        facts = [(kind, role, '직원 2' if kind == 'human' and role == ('person', 2) else label)
                 for kind, role, label in facts]
    for gender, nouns in [('female', '여자|여성'), ('male', '남자|남성')]:
        if [n for g, n in people if g == gender] != [1, 2]:
            continue
        if not re.search(rf'(?<![가-힣])두\s+(?:명의\s+)?(?:{nouns})', text) or re.search(rf'(?:{nouns})\s*\d', text):
            continue
        sides = {m[1]: m[1] + m[2] for m in re.finditer(
            rf'(?<![가-힣])(왼쪽|오른쪽)\s*({nouns})(?=[이가은는을를의와과\s:：,.!?]|$)', text)}
        if len(sides) == 2:
            facts = [(kind, role, sides[('왼쪽', '오른쪽')[role[1]-1]] + ' ' + label
                      if role[0] == gender else label) for kind, role, label in facts]
    facts = [(kind, role, authored_labels.get(role, label)) for kind, role, label in facts]
    if active_cast:
        # Declared actors already satisfy unnamed counts for compatible roles.
        covered = [row['role'][0] for row in active_cast]
        independent = []
        for kind, role, label in facts:
            category = role[0]
            if role not in authored_labels and category in covered:
                covered.remove(category)
            else:
                independent.append((kind, role, label))
        facts = independent
    if fixed_cast:
        facts = []
        authored_labels = {}
    facts += [('prop', role, label) for role, label in _mentions(text, include_unmodeled=True)]
    facts.extend(('prop', role, label) for role, label in contextual_gaze_targets(text).items())
    facts.extend(_declared_animals(text))
    handheld = _source_handheld_props(text, source=source)
    facts += [('prop',role,evidence['label']) for role,evidence in handheld.items()]
    ids = {row['id'] for row in rows}
    for kind, role, label in facts:
        matching = [row for row in rows if row['kind'] == kind and row['role'] == role]
        if not matching and kind=='human':
            compatible=[row for row in rows if row['kind']=='human' and isinstance(row['role'],tuple)
                        and row['role'][0]==role[0] and row['role'][1] is None]
            if len(compatible)==1 and sum(r[0]=='human' and r[1][0]==role[0] for r in facts)==1:
                matching=compatible
        if matching:
            if len(matching) == 1 and role in authored_labels:
                matching[0]['label'] = label
            continue
        token = '_'.join(map(str, role)) if isinstance(role, tuple) else role
        ident = 'requested_'+token
        suffix = 2
        while ident in ids:
            ident = 'requested_'+token+'_'+str(suffix); suffix += 1
        rows.append({'id':ident,'kind':kind,'label':label,'role':role,'required':True,
                     'source':'prompt','assetIds':[]})
        ids.add(ident)
        if role in named_roles:
            rows[-1].update(explicitCastName=True, aliases=named_roles[role])
        if role in handheld:rows[-1]['registrationEvidence']=deepcopy(handheld[role])
    for asset in assets or []:
        ident = asset.get('sourceObjectId')
        if not ident or asset.get('role') not in ('character','object'):
            continue
        row = next((r for r in rows if r['id'] == ident), None)
        if asset['role'] == 'object' and asset.get('purpose') == 'wear':
            if row and row['kind'] == 'human' and asset.get('id') and asset['id'] not in row['assetIds']:
                row['assetIds'].append(asset['id'])
            continue
        kind = ('prop' if asset['role']=='object' else
                row['kind'] if row else asset.get('kind'))
        if kind is None and extract_requested_people(str(asset.get('label',''))+' '+str(asset.get('appearance',''))):kind='human'
        if kind not in KINDS:
            raise SceneValidationError([{'path':'objectRegistry','message':'explicit asset object type requires known baseline or declared type','objectId':ident}])
        if row is None and fixed_cast and asset['role'] == 'character':
            continue
        if row is None:
            row = {'id':ident,'kind':kind,'label':asset.get('label') or ident,'role':None,
                   'required':True,'source':'explicit_asset','assetIds':[]}
            rows.append(row);ids.add(ident)
        if row['kind'] != kind or asset['role']=='character' and kind=='prop':
            raise SceneValidationError([{'path':'objectRegistry','message':'asset role conflicts with fixed object type','objectId':ident}])
        if asset.get('id') and asset['id'] not in row['assetIds']:
            row['assetIds'].append(asset['id'])
    actors = [row for row in rows if row['kind'] == 'human' and row['required']]
    if issues := cast_capacity_issues(len(actors), path='objectRegistry'):
        raise SceneValidationError(issues)
    personal = scoped_personal_props(text, actors)
    distributed = _distributed_prop_quantities(text, actors)
    prop_roles = {row['role']: row['label'] for row in rows
                  if row['kind'] == 'prop' and row['role'] and row['required']}
    for role, label in prop_roles.items():
        evidence = personal.get(role)
        owners = evidence['owners'] if evidence else []
        quantity = max(_registry_instance_limit(label, 'prop', text), distributed.get(role, 0))
        if role == 'cup':
            quantity = max(quantity, _registry_instance_limit('커피', 'prop', text))
        instances = [row for row in rows if row['kind'] == 'prop' and row['role'] == role and row['required']]
        for index in range(len(instances), max(quantity, len(owners))):
            suffix = index + 1
            ident = f'requested_{role}_{suffix}'
            while ident in ids:
                suffix += 1
                ident = f'requested_{role}_{suffix}'
            instances.append({'id': ident, 'kind': 'prop', 'label': label, 'role': role,
                              'required': True, 'source': 'prompt', 'assetIds': []})
            rows.append(instances[-1])
            ids.add(ident)
        if evidence:
            evidence['objects'] = [row['id'] for row in instances[:len(owners)]]
    cast_keys = [_cast_name_keys(row['label'], row.get('aliases', ()))
                 for row in rows if row['kind'] == 'human' and row['required']]
    missing_cast = [name for name, aliases in explicit_cast.items()
                    if not any(keys & _cast_name_keys(name, aliases) for keys in cast_keys)]
    if missing_cast:
        raise SceneValidationError([
            {'path': 'objectRegistry', 'kind': 'required_cast_unresolved',
             'message': f'required source cast not registered: {name}'} for name in missing_cast
        ])
    if sum(row['required'] for row in rows) > 24 or len(ids) != len(rows):
        raise SceneValidationError([{'path':'objectRegistry','message':'object registry exceeds 24 objects or contains duplicate IDs'}])
    candidates = []
    for n in range(1, 49):
        ident = 'candidate_'+str(n)
        if ident not in ids: candidates.append(ident)
        if len(candidates) >= 24-sum(row['required'] for row in rows):break
    registry = {'version':1,'objects':rows,'candidateIds':candidates if sum(row['required'] for row in rows)<24 else []}
    if fixed_cast:
        registry['fixedCast'] = True
    if personal:
        registry['personalProps'] = personal
    resolutions = _seat_reference_resolutions(text)
    if resolutions:
        registry['sourceResolutions'] = resolutions
    return registry


def _registry_instance_limit(label, kind, source, *, default=1):
    numbers = _KOREAN_QUANTITIES
    count=r'(\d+|'+ '|'.join(numbers) +r')'
    unit=r'(?:명|인)' if kind=='human' else r'(?:마리)' if kind in ('quadruped','bird') else r'(?:개|권|대|장|채|그루|잔)'
    patterns=[re.escape(label)+r'\s*'+count+r'\s*'+unit,
              count+r'\s*'+unit+r'(?:의)?\s*'+re.escape(label)]
    found=[]
    for pattern in patterns:
        for m in re.finditer(pattern,source):
            if NEGATION.match(source[m.end():]) or re.match(r'(?:이|가)?\s*(?:아니|아닌|말고)', source[m.end():]):
                continue
            value=numbers.get(m[1],int(m[1]) if m[1].isdigit() else 1)
            if 1<=value<=24:found.append(value)
    return max(found,default=default)


def _restore_missing_reach_targets(result, registry, source):
    """Bind undeclared reach targets only when both the scene and its source name one prop."""
    from .scene_execution_links import _mentions_entity
    from .scene_intent import source_scene_sections
    from ..scenario.contract import scene_directive

    rows = result['subjects']
    by_id = {row['id']: row for row in rows}
    registered = {row['id']: row for row in registry['objects']}
    sections = source_scene_sections(source)
    changes = []
    for index, beat in enumerate(result.get('beats') or []):
        if not isinstance(beat, dict):
            continue
        card = beat.get('card')
        if sections and (type(card) is not int or not 0 <= card < len(sections)):
            continue
        actions = beat.get('actions') or []
        dangling = [(i, action) for i, action in enumerate(actions)
                    if isinstance(action, dict) and isinstance(action.get('target'), str)
                    and action['target'] in registry['candidateIds'] and action['target'] not in by_id]
        if len(dangling) != 1:
            continue
        action_index, action = dangling[0]
        actor = by_id.get(action.get('subject'))
        if (action.get('action') != 'reach' or not actor or actor.get('kind') != 'human'
                or actor['id'] not in registered or action.get('ownership') or action.get('releaseTarget')):
            continue
        roles = {role for role, _ in _mentions(_registry_source(beat.get('intent')))}
        if len(roles) != 1:
            continue
        role, = roles
        aliases = '|'.join(re.escape(alias) for alias in sorted(CATALOG[role][0], key=len, reverse=True))
        mention = re.compile(r'(?<![A-Za-z가-힣])(?:' + aliases + r')', re.I)
        scope = _visual_inventory_source(_registry_source(sections[card]['text'] if sections else source))
        evidence = []
        for line in scope.splitlines():
            directive = scene_directive(re.sub(r'^\s*[-*+]\s+', '', line))
            if directive and directive[0] != 'action':
                continue
            for sentence in re.split(r'(?<=[.!?。])\s+', directive[1] if directive else line):
                if (not re.search(r'(?:내리|내려)[치친쳐]|두드[리린려]|손.{0,12}뻗|손.{0,12}닿|만[지진져]|'
                                  r'\b(?:reach|touch|tap|slam|strike)\w*\b', sentence, re.I)
                        or re.search(r'않|말고|금지|번갈아|각각|\b(?:not|never|both|each)\b', sentence, re.I)
                        or not _mentions_entity(sentence, actor)):
                    continue
                if {key for key, _ in _mentions(sentence)} == {role} and len(mention.findall(sentence)) == 1:
                    evidence.append(sentence.strip())
        matches = [row for row in registered.values() if row.get('kind') == 'prop'
                   and row.get('role') == role and row.get('required')]
        if len(set(evidence)) != 1 or len(matches) != 1:
            continue
        entry = matches[0]
        ident = entry['id']
        existing = {row['id'] for row in rows if row.get('kind') == 'prop' and _registry_role(row) == role}
        if existing - {ident} or (ident in by_id and by_id[ident].get('kind') != 'prop'):
            continue
        if ident not in by_id:
            if len(rows) >= 24 or entry.get('source') != 'prompt':
                continue
            layout = {'subjects': rows, 'tracks': [], 'scenes': [{'camera': beat.get('camera') or {}}]}
            populated, _ = merge_requested_props(entry['label'], layout)
            prop = next((row for row in populated['subjects'] if row['id'] == ident), None)
            if prop is None:
                continue
            rows.append(prop)
            by_id[ident] = prop
        original = action['target']
        action['target'] = ident
        changes.append({'path': f'beats[{index}].actions[{action_index}].target',
                        'objectId': ident, 'before': original, 'after': ident,
                        'sourceQuote': evidence[0], 'reason': 'source_backed_reach_target',
                        'status': 'approximated'})
    return changes


def _restore_personal_props(result, registry, source):
    """Reuse explicit actor/prop bindings, then fill source-backed inventory slots."""
    from .contract_validation import contract_issues
    from .scene_contract import VECTOR
    from .scene_intent import source_scene_sections
    from .scene_execution_links import _is_clause_subject
    from .scene_state import _supported_prop_xy, support_top
    from ..resources.scene_props import scene_prop_key

    rows = result['subjects']
    objects = {row['id']: row for row in rows}
    entries = {row['id']: row for row in registry['objects']}
    beats = result.get('beats', [])
    actions = [a for b in beats if isinstance(b, dict) for a in b.get('actions', []) if isinstance(a, dict)]
    ownership = [r for r in result.get('initialOwnership') or [] if isinstance(r, dict)]
    sections = source_scene_sections(source)
    changes = []
    for role, entry in registry.get('personalProps', {}).items():
        owners = [actor for actor in entry['owners'] if actor in objects and objects[actor]['kind'] == 'human']
        slots = entry['objects'][:]
        assignments = {}
        claims = {owner: {row['prop'] for row in ownership if row.get('owner') == owner and row.get('prop') in slots}
                  for owner in owners}
        for owner in owners:
            if not claims[owner]:
                claims[owner] = {a[field] for a in actions if a.get('subject') == owner
                                 for field in ('target', 'interactionTarget') if a.get(field) in slots}
        for owner, ids in claims.items():
            if len(ids) == 1 and sum(bool(ids & other) for other in claims.values()) == 1:
                assignments[owner] = next(iter(ids))
        remaining = iter(ident for ident in slots if ident not in assignments.values())
        for owner in owners:
            if owner not in assignments:
                assignments[owner] = next(remaining)
        relations = result.get('relations')
        if not isinstance(relations, list):
            relations = []
        surfaces = [row for row in rows if row.get('kind') == 'prop'
                    and _registry_role(row) in ('table', 'desk', 'counter')
                    and not contract_issues(row.get('position'), VECTOR)
                    and not contract_issues(row.get('size'), VECTOR) and all(v > 0 for v in row['size'])
                    and type(row.get('yaw')) in (int, float) and math.isfinite(row['yaw'])]
        spatially_specified = any(
            re.search(r'좌표|왼쪽|오른쪽|앞쪽|뒤쪽|가운데|구석|\b(?:left|right|corner|coordinates?)\b', line, re.I)
            and any(key == role for key, _ in _mentions(line, include_unmodeled=True))
            for line in source.splitlines())
        for owner, ident in assignments.items():
            if role not in CATALOG:
                continue
            label = entries[ident]['label']
            if _base_prop_role(scene_prop_key(label)) != role:
                label = CATALOG[role][0][0]
            actor = objects[owner]
            position = actor.get('position')
            if contract_issues(position, VECTOR):
                continue
            yaw = actor.get('yaw')
            yaw = yaw if type(yaw) in (int, float) and math.isfinite(yaw) else 0
            heading = math.radians(yaw)
            size, color = default_prop_spec(role)
            created = ident not in objects
            if created and len(rows) >= 24:
                continue
            item = objects.get(ident) or {'id': ident, 'kind': 'prop', 'label': label, 'shape': 'box',
                    'size': size, 'color': color, 'yaw': yaw,
                    'position': [position[0] - .4 * math.sin(heading), position[1] + .4 * math.cos(heading), position[2]]}
            if item.get('kind') != 'prop' or entries[ident]['source'] != 'prompt':
                continue
            old_label = item.get('label')
            if scene_prop_key(old_label) is None and _registry_role(item) == role:
                item['label'] = label
                changes.append({'path': 'subjects', 'objectId': ident, 'before': old_label,
                                'after': label, 'reason': 'source_personal_prop_catalog_alias'})
            old_position = item.get('position')
            free_placement = (not spatially_specified
                             and not item.get('geometryLocked')
                             and not any(row.get('prop') == ident for row in ownership)
                             and not any(row.get('subject') == ident or row.get('target') == ident
                                         for row in relations if isinstance(row, dict))
                             and not any(a.get('subject') == ident or (a.get('target') == ident and
                                         a.get('ownership') in ('transfer', 'release')) for a in actions))
            if (free_placement and len(surfaces) == 1 and len(relations) < 48
                    and not contract_issues(old_position, VECTOR) and not contract_issues(item.get('size'), VECTOR)):
                surface = surfaces[0]
                top = support_top(surface)
                dx, dy = (surface['position'][i] - position[i] for i in range(2))
                distance = math.hypot(dx, dy)
                fraction = min(1, .35 / distance) if distance else 0
                near = [position[0] + dx * fraction, position[1] + dy * fraction, top]
                anchor = _supported_prop_xy(surface, {**item, 'position': near})
                if math.dist(anchor, position[:2]) <= .65 and (
                    created or math.dist(old_position[:2], position[:2]) > .65 or abs(old_position[2] - top) > .08
                ):
                    item['position'] = [*anchor, top]
                    relations.append({'subject': ident, 'target': surface['id'], 'kind': 'supported_by',
                                      'scope': 'initial', 'referenceFrame': 'world', 'evidence': entry['sourceQuote']})
                    result['relations'] = relations
                    if not created:
                        changes.append({'path': 'subjects', 'objectId': ident, 'subject': owner,
                                        'before': old_position, 'after': item['position'],
                                        'reason': 'source_personal_prop_within_reach'})
            if created:
                rows.append(item)
                objects[ident] = item
                changes.append({'path': 'subjects', 'objectId': ident, 'subject': owner,
                                'sourceQuote': entry['sourceQuote'], 'reason': 'source_personal_prop_restored'})
        # Bind only actions in the clause that explicitly distributes the prop.
        for index, beat in enumerate(beats):
            card = beat.get('card')
            if sections and (type(card) is not int or not 0 <= card < len(sections)):
                continue
            excerpt = sections[card]['text'] if sections else source if len(beats) == 1 else ''
            scoped = scoped_personal_props(excerpt, [objects[actor] for actor in owners]).get(role) or {}
            for action in beat.get('actions', []):
                if not isinstance(action, dict) or action.get('subject') not in scoped.get('owners', []):
                    continue
                target = assignments[action['subject']]
                current = action.get('target')
                # Transfers and explicit multi-prop interactions keep their authored bindings.
                if (target in objects and current in slots and current != target and
                        action.get('ownership') not in ('transfer', 'release') and not action.get('interactionTarget')):
                    action['target'] = target
                    changes.append({'path': f'beats[{index}].actions', 'subject': action['subject'],
                                    'before': current, 'after': target, 'reason': 'source_personal_prop_bound'})
    return changes


_AMBIGUOUS_PROP_REFERENCE = 'ambiguous_repeated_prop_reference'


def _separate_placed_props(result, registry, source, report):
    """Recover separate prop rows without assigning ambiguous grips by row order."""
    rows = result['subjects']
    known = {entry['id']: entry for entry in registry['objects']}
    text = _visual_inventory_source(_registry_source(source))
    occupied = set(re.findall(r'"(candidate_\d+)"', json.dumps(result, ensure_ascii=False)))
    candidates = [ident for ident in registry['candidateIds'] if ident not in occupied]
    seated = [row for row in rows if row.get('kind') == 'human' and isinstance(row.get('initialState'), dict)
              and row['initialState'].get('posture') == 'sitting']
    groups = {}

    def xy(row):
        position = row.get('position')
        if isinstance(position, list) and len(position) == 3 and all(type(v) in (int, float) and math.isfinite(v) for v in position):
            return tuple(position[:2])
        return None

    for ident, entry in known.items():
        group = [row for row in rows if row['id'] == ident]
        if len(group) < 2 or entry.get('source') != 'prompt' or entry.get('kind') != 'prop':
            continue
        role = entry['role']
        if not role or any(row.get('kind') != 'prop' or _registry_role(row) != role for row in group):
            continue
        positions = {xy(row) for row in group}
        if None in positions or len(positions) != len(group):
            continue
        count = _registry_instance_limit(entry['label'], 'prop', text)
        if role == 'cup':
            count = max(count, _registry_instance_limit('커피', 'prop', text))
        if role == 'chair':
            count = max(count, len({xy(actor) for actor in seated if xy(actor) is not None}))
        if count < len(group):
            continue
        present = {row['id'] for row in rows}
        reserved = [other['id'] for other in known.values()
                    if other['role'] == role and other['kind'] == 'prop' and other['required']
                    and other['source'] == 'prompt' and other['id'] not in present]
        if len(reserved) + len(candidates) < len(group) - 1:
            continue
        groups[ident] = group
        for row in group[1:]:
            if reserved:
                row['id'] = reserved.pop(0)
                report['idChanges'].append({'before': ident, 'after': row['id'], 'reason': 'distinct_placed_prop'})
                continue
            row['id'] = candidates.pop(0)
            report['idChanges'].append({'before': ident, 'after': row['id'], 'reason': 'distinct_placed_prop'})
            report['candidates'].append({'id': row['id'], 'label': row['label'], 'kind': 'prop',
                'status': 'source_evidence_checked', 'evidenceKind': 'distinct_placed_registered_prop'})
    if not groups:
        return

    actors = {row['id']: row for row in rows if row.get('kind') == 'human'}

    def seat_for(subject, target):
        group = groups.get(target)
        origin = xy(actors.get(subject, {}))
        if not group or origin is None or known[target]['role'] != 'chair':
            return None
        ranked = sorted((math.dist(origin, xy(row)), row['id']) for row in group)
        if ranked[0][0] <= .65 and ranked[1][0] - ranked[0][0] >= .15:
            return ranked[0][1]
        return None

    def defer(path, record, fields):
        ambiguous = next((record[field] for field in fields if isinstance(record.get(field), str) and record[field] in groups), None)
        if ambiguous is None:
            return None
        issue = {'path': path, 'message': 'reference to repeated prop is ambiguous', 'objectId': ambiguous,
                 'reason': _AMBIGUOUS_PROP_REFERENCE}
        report['issues'].append(issue)
        return issue

    relations = result.get('relations', [])
    if isinstance(relations, list):
        kept = []
        for index, relation in enumerate(relations):
            if not isinstance(relation, dict):
                kept.append(relation)
                continue
            subject, target = relation.get('subject'), relation.get('target')
            if relation.get('kind') == 'supported_by' and not isinstance(subject, (list, dict)):
                seat = seat_for(subject, target) if isinstance(target, str) else None
                if seat:
                    kept.append({**relation, 'target': seat})
                    continue
                evidence = relation.get('evidence')
                if (isinstance(subject, str) and subject in groups and isinstance(target, str) and target not in groups
                        and isinstance(evidence, str) and evidence and evidence in text):
                    entry = known[subject]
                    label = '커피' if entry['role'] == 'cup' else entry['label']
                    if _registry_instance_limit(label, 'prop', evidence) == len(groups[subject]):
                        kept.extend({**relation, 'subject': row['id']} for row in groups[subject])
                        continue
            if not defer(f'relations[{index}]', relation, ('subject', 'target')):
                kept.append(relation)
        chair_groups = [ident for ident in groups if known[ident]['role'] == 'chair']
        if len(chair_groups) == 1:
            allocated = {actor['id']: seat_for(actor['id'], chair_groups[0]) for actor in seated}
            linked = [row for row in kept if isinstance(row, dict) and row.get('kind') == 'supported_by']
            for actor, seat in allocated.items():
                if (seat and list(allocated.values()).count(seat) == 1
                        and not any(row.get('subject') == actor or row.get('target') == seat for row in linked)):
                    relation = {'subject': actor, 'target': seat, 'scope': 'initial', 'kind': 'supported_by',
                                'referenceFrame': 'world', 'evidence': ''}
                    kept.append(relation)
                    report.setdefault('normalizationChanges', []).append({'path': 'relations', 'after': relation,
                        'reason': 'seated_actor_near_distinct_authored_seat'})
        result['relations'] = kept

    links = result.get('initialOwnership')
    if isinstance(links, list):
        kept = []
        for index, link in enumerate(links):
            if isinstance(link, dict) and defer(f'initialOwnership[{index}].prop', link, ('prop', 'owner')):
                report.setdefault('deferredOwnership', []).append(deepcopy(link))
            else:
                kept.append(link)
        result['initialOwnership'] = kept
    for beat_index, beat in enumerate(result.get('beats') or []):
        if not isinstance(beat, dict):
            continue
        for index, action in enumerate(beat.get('actions') or []):
            if not isinstance(action, dict):
                continue
            path = f'beats[{beat_index}].actions[{index}]'
            subject, target = action.get('subject'), action.get('target')
            seat = (seat_for(subject, target) if action.get('action') in ('sit', 'lean')
                    and isinstance(subject, str) and isinstance(target, str) else None)
            if seat:
                action['target'] = seat
                fields = ('subject', 'releaseTarget', 'interactionTarget')
            else:
                fields = ('subject', 'target', 'releaseTarget', 'interactionTarget')
            issue = defer(path+'.target', action, fields)
            if issue:
                report.setdefault('deferredActions', []).append({'path': path, 'action': deepcopy(action),
                    'issues': [issue], 'status': 'delegated_to_video'})
                action.update(action='idle', target=None, hand=None, ownership=None,
                              releaseTarget=None, interactionTarget=None, motion=None)


def _restore_camera_commands(result, object_ids, source):
    """Move unambiguous virtual-camera commands to the existing beat camera."""
    from .contract_validation import contract_issues
    from .scene_direction import DIRECTION_SCHEMA
    from .scene_intent import _camera_source_lines, source_quote_match, source_scene_sections

    fields = DIRECTION_SCHEMA['properties']['beats']['items']['properties']['camera']['properties']
    movements = fields['movement']['enum']
    request = _registry_source(source)
    sections = source_scene_sections(request)
    aliases = ('camera', 'active_camera', 'cam_main', '카메라')

    def is_virtual_camera(value):
        return isinstance(value, str) and value not in object_ids and value.strip().casefold() in aliases

    changes = []
    for index, beat in enumerate(result.get('beats') or []):
        if not isinstance(beat, dict) or not isinstance(beat.get('actions'), list):
            continue
        virtual = [(slot, row) for slot, row in enumerate(beat['actions']) if isinstance(row, dict)
                   and is_virtual_camera(row.get('subject'))]
        if not virtual:
            continue
        authored_camera = beat.get('camera') or {}
        card = beat.get('card', index)
        local_source = sections[card]['text'] if type(card) is int and 0 <= card < len(sections) else request
        configs = []
        for _, row in virtual:
            nested = row.get('camera')
            values = {key: row[key] for key in fields if key in row}
            if isinstance(nested, dict):
                values.update(nested)
            values.update({key: row['camera.'+key] for key in fields if 'camera.'+key in row and key not in values})
            motion = row.get('action')
            detail = row.get('motion')
            if motion in movements:
                values.setdefault('movement', motion)
            elif (motion == 'move' and isinstance(authored_camera, dict)
                  and authored_camera.get('movement') in movements and authored_camera['movement'] != 'locked'
                  and isinstance(detail, dict) and source_quote_match(detail.get('evidence'), local_source)):
                # The beat already specifies the shot type; a generic camera move
                # is redundant, while its source evidence remains useful.
                values.setdefault('movement', authored_camera['movement'])
            if motion == 'cut':
                values.setdefault('transition', 'cut')
            target = row.get('target')
            if target is not None:
                if not isinstance(target, str) or target not in object_ids:
                    break
                values.setdefault('focus', [target])
            if (not values and motion != 'idle') or any(
                    key not in fields or contract_issues(value, fields[key]) for key, value in values.items()):
                break
            if isinstance(values.get('focus'),list) and any(ident not in object_ids for ident in values['focus']):
                break
            configs.append(values)
        if len(configs) != len(virtual) or any(config != configs[0] for config in configs):
            continue  # Different commands may encode separate shots.
        camera = beat.get('camera')
        camera = dict(camera) if isinstance(camera, dict) else {}
        for key, value in configs[0].items():
            if camera.get(key) is None or contract_issues(camera[key], fields[key]):
                camera[key] = value
        if not camera:
            continue
        card = beat.get('card', index)
        if type(card) is int and 0 <= card < len(sections) and not camera.get('directionEvidence'):
            lines = _camera_source_lines(sections[card]['text'])
            if len(lines) == 1:
                camera['directionEvidence'] = lines[0]
        beat['camera'] = camera
        migrated = {slot for slot, _ in virtual}
        beat['actions'] = [row for slot, row in enumerate(beat['actions']) if slot not in migrated]
        change = {'path': f'beats[{index}].camera', 'reason': 'virtual_camera_commands_restored',
                  'actionIndices': sorted(migrated), 'after': deepcopy(camera)}
        continuity = beat.get('continuity')
        if isinstance(continuity, dict) and isinstance(continuity.get('endStates'), list):
            end_states = continuity['endStates']
            camera_states = [row for row in end_states if isinstance(row, dict) and is_virtual_camera(row.get('subject'))]
            if camera_states:
                change['cameraEndStates'] = deepcopy(camera_states)
                continuity['endStates'] = [row for row in end_states if row not in camera_states]
        changes.append(change)
        for requirement in result.get('requirements') or []:
            if (not isinstance(requirement, dict) or requirement.get('kind') != 'camera'
                    or not isinstance(requirement.get('beats'), list) or index not in requirement['beats']
                    or not isinstance(requirement.get('subjects'), list)
                    or not source_quote_match(requirement.get('sourceQuote'), request)):
                continue
            subjects = requirement['subjects']
            if any(is_virtual_camera(ident) for ident in subjects):
                requirement['subjects'] = list(dict.fromkeys(
                    [ident for ident in subjects if not is_virtual_camera(ident)]
                    + [ident for ident in camera.get('focus') or [] if ident in object_ids]))
    return changes


def _resolve_ballistic_roles(actions, kinds, changes, beat_index):
    """Use a unique authored flight to distinguish the projectile from its destination."""
    rows = [row for row in actions if isinstance(row, dict)]
    flights = [row for row in rows if row.get('action') in ('move', 'fly')
               and isinstance(row.get('motion'), dict)
               and row['motion'].get('mode') == 'ballistic'
               and row['motion'].get('reference') == 'target'
               and isinstance(row.get('subject'), str) and kinds.get(row['subject']) == 'prop'
               and isinstance(row.get('target'), str) and row['target'] in kinds
               and row['subject'] != row['target']]
    for flight in flights:
        prop, destination = flight['subject'], flight['target']
        if sum(other['target'] == destination or other['subject'] == prop for other in flights) != 1:
            continue
        throws = [row for row in rows if row.get('action') == 'throw_arm'
                  and row.get('target') in (prop, destination)]
        catches = [row for row in rows if row.get('subject') == destination
                   and row.get('action') == 'reach' and row.get('target') == prop
                   and row.get('ownership') == 'transfer']
        for index, row in enumerate(actions):
            if not isinstance(row, dict) or not isinstance(row.get('subject'), str) or kinds.get(row['subject']) != 'human':
                continue
            if len(throws) == 1 and row is throws[0] and row.get('ownership') == 'release' and (
                    row.get('interactionTarget') in (None, destination) and row.get('releaseTarget') in (None, destination)):
                fields = dict(target=prop, interactionTarget=None, releaseTarget=None)
            elif len(catches) == 1 and row is catches[0] and row.get('interactionTarget') in (None, prop) and row.get('releaseTarget') is None:
                fields = dict(action='hold', interactionTarget=None)
            else:
                continue
            before = {key: row.get(key) for key in fields}
            if before != fields:
                row.update(fields)
                changes.append({'path': f'beats[{beat_index}].actions[{index}]', 'reason': 'ballistic_transfer_roles',
                                'before': before, 'after': fields})


_CAST_COUNT = re.compile(
    rf'(?<![가-힣A-Za-z0-9])(?P<count>{_PERSON_QUANTITY})[ \t]*{_PERSON_COUNT_UNIT}'
    r'|(?<![\w-])(?P<english>[0-9]{1,2}|one|two|three|four|five|six|seven|eight|nine|ten)'
    r'[ \t]+(?:adults?|people|persons?|participants?|men|man|women|woman)\b', re.I,
)
_ENGLISH_QUANTITIES = dict(zip(
    'one two three four five six seven eight nine ten'.split(), range(1, 11),
))


_NEUTRAL_CAST_NOUN = r'(?:등장인물|친구|일행|인물|사람|캐릭터|참석자|참가자|출연자|손님|직원|학생|동료|선후배|주인공|선수)'
_CAST_TOTAL = re.compile(
    rf'(?<![가-힣A-Za-z0-9])(?:총|전체|모두|남녀|인원(?:수)?(?:는|가|이)?)[ \t]*'
    rf'[:：]?[ \t]*(?P<before>{_PERSON_QUANTITY})[ \t]*{_PERSON_COUNT_UNIT}'
    rf'|(?<![가-힣A-Za-z0-9])(?P<after>{_PERSON_QUANTITY})[ \t]*{_PERSON_COUNT_UNIT}'
    r'(?:이|가|은|는|도)?[ \t]+(?:(?:모두|전원)(?:이|가|은|는|도)?|함께|동시에)(?![가-힣])'
    rf'|(?<![가-힣A-Za-z0-9~～-])(?P<subject>{_PERSON_QUANTITY})[ \t]*(?:명|인)(?:이|가|은|는)[ \t]+'
    r'(?=[^.!?。\n]{0,55}(?:둘러\s*앉|모여|모인다|서로|나란히|함께|동시에))'
    r'|\b(?:a total of|all)\s+(?P<english>[0-9]{1,3}|one|two|three|four|five|six|seven|eight|nine|ten)'
    r'\s+(?:people|persons?|characters?|participants?|guests?|members|adults?)\b', re.I,
)
_NUMBERED_CAST_ROLE = re.compile(
    r'(?<![\w-])(대표|직원|손님|학생|강사|진행자|참석자|참가자|출연자|팀원|배역|인물|사람|캐릭터)'
    rf'[ \t]*([1-9]\d?)(?![ \t]*{_PERSON_COUNT_UNIT})'
    r'(?=(?:은|는|이|가|의|을|를|와|과|도|에게|께서)?(?:\W|$))', re.I,
)
_AGE_QUALIFIED_CAST = re.compile(
    rf'(?<!\w)(\d{{1,2}}대)[ \t]+((?:{PERSON_PATTERN.pattern}))', re.I,
)
_CAST_GROUP_JOIN = re.compile(r'\s*(?:과|와|및|하고|and|plus)\s*', re.I)


_CAST_NAME = r'(?:[가-힣]{2,5}|[A-Z][a-z]{1,20}(?:[ \t]+[A-Z][a-z]{1,20})?)'
_LABELLED_CAST_NAME = r'(?:[가-힣]+(?:[ \t]+[가-힣]+){0,2})[ \t]+[A-Z]'
_EXPLICIT_CAST_NAME = re.compile(
    rf'(?m)^[ \t]*(?:[-*][ \t]+)?(?:\d+(?:\.\d+)?\s*초?\s*[~–—-]\s*'
    rf'\d+(?:\.\d+)?\s*초?\s*[,，][ \t]*)?(?:화자[ \t]*[:：][ \t]*)?({_CAST_NAME})'
    r'[ \t]*[:：][ \t]*["“]'
)
_NAMED_CAST_PAIR = re.compile(
    rf'(?m)(?:^|(?<=[.!?。]))[ \t]*(?:[-*][ \t]+)?(?:행동[ \t]*[:：][ \t]*)?'
    rf'({_CAST_NAME})(?:와|과)[ \t]+({_CAST_NAME})(?:이|가|은|는)[ \t]+'
    r'(?:(?:서로|함께|마주[ \t]*보며)[ \t]+)?(?:대화(?:한다|했다)|이야기를[ \t]+나눈다|'
    r'인사(?:한다|했다)|인사를[ \t]+나눈다|악수(?:한다|했다)|포옹(?:한다|했다))'
    r'(?=\W|$)'
)
_LABELLED_CAST_PAIR = re.compile(
    rf'(?<![\w-])([가-힣]+[ \t]+[A-Z]|{_CAST_NAME})(?:와|과)[ \t]+'
    rf'([가-힣]+[ \t]+[A-Z]|{_CAST_NAME})(?:이|가|은|는)[ \t]+'
    r'[^.!?。\n]{0,30}(?:나란히|함께)[ \t]+(?:앉|걷|걸어|인사|이동|들어|들고)'
)
_NON_CAST_LABELS = {
    '대사', '발화', '발성', '화자', '나레이션', '내레이션', '자막', '화면', '텍스트', '문구',
    '제목', '행동', '음악', '효과음', '환경음', '카메라', '개요', 'speaker', 'dialogue',
    'narration', 'narrator', 'caption', 'subtitle', 'title', 'prompt', 'camera',
}


def _cast_name_keys(label, aliases=()):
    from ..assets.asset_object_bindings import bilingual_person_names

    return {' '.join(name.split()).casefold() for name in
            (label, *aliases, *bilingual_person_names(label)) if name}


def _explicit_cast_identities(source, visual_source):
    from ..scenario.contract import scenario_sections

    def valid(name):
        return (name.casefold() not in _NON_CAST_LABELS and name not in PERSON_TYPES
                and not re.fullmatch(_NEUTRAL_CAST_NOUN, name)
                and not _mentions(name, include_unmodeled=True))

    identities = {}
    declaration = re.compile(
        rf'(?m)^[ \t]*[-*+][ \t]+({_LABELLED_CAST_NAME}|{_CAST_NAME})'
        rf'(?:[ \t]*[（(](?:별칭[ \t]*[:：][ \t]*)?({_CAST_NAME})[）)])?[ \t]*[:：]'
    )
    for title, body in scenario_sections(visual_source):
        if title.casefold() not in ('캐릭터', '캐릭터 및 보이스', '씬별 캐릭터', '등장인물', '배역', 'cast', 'characters'):
            continue
        for match in declaration.finditer(body):
            name, alias = match.groups()
            if valid(name):
                aliases = identities.setdefault(name, [])
                if alias and valid(alias) and alias != name and alias not in aliases:
                    aliases.append(alias)
    for name, aliases in identities.items():
        # An independently declared actor can share someone's title.
        aliases[:] = [alias for alias in aliases if alias not in identities]
    claimed = set().union(*(_cast_name_keys(name, aliases) for name, aliases in identities.items()))
    speakers = [match[1] for match in _EXPLICIT_CAST_NAME.finditer(str(source or ''))]
    pairs = [name for match in _NAMED_CAST_PAIR.finditer(visual_source)
             if all(valid(name) or name in PERSON_TYPES for name in match.groups()) for name in match.groups()]
    pairs.extend(name for match in _LABELLED_CAST_PAIR.finditer(visual_source)
                 if any(re.fullmatch(_LABELLED_CAST_NAME, name) for name in match.groups())
                 and all(valid(name) for name in match.groups())
                 for name in match.groups())
    # A performer named by a role and an explicit slot can be introduced
    # in action prose as well as in a cast list or a coordinated noun phrase.
    marked_roles = re.findall(
        r'(?<![\w-])([가-힣]{2,12}[ \t]+[A-Z])(?:께서|에게|한테|은|는|이|가)(?![가-힣])',
        visual_source,
    )
    for name in (*speakers, *pairs, *marked_roles):
        keys = _cast_name_keys(name)
        if valid(name) and not keys & claimed:
            identities[name] = []
            claimed.update(keys)
    return identities


_ROLE_COUNT_DECLARATION = re.compile(
    rf'(?<![\w-])(?P<label>[가-힣]{{2,12}})[ \t]+(?P<count>{_PERSON_QUANTITY})[ \t]*명'
    r'(?=(?:이|가|은|는|과|와|을|를|씩|만)?(?:\W|$))'
)
_NUMBERED_ROLE_LABEL = re.compile(r'([가-힣]{2,12})[ \t]+([1-9]\d?)')


def _declared_numbered_cast_groups(text):
    groups = {}
    for match in _ROLE_COUNT_DECLARATION.finditer(text):
        label, token = match['label'], match['count']
        count = int(token) if token.isdecimal() else _KOREAN_QUANTITIES[token]
        prefix = text[max(0, match.start() - 18):match.start()]
        if (label in PERSON_TYPES or re.search(r'(?:약|최대|최소|대략)[ \t]*$', prefix)
                or re.match(r'(?:[이가은는]?\s*)?(?:중|이상|이하|제외|정원)', text[match.end():])):
            continue
        references = re.compile(
            rf'(?<![\w-]){re.escape(label)}[ \t]+([1-9]\d?)(?![\d~～-])'
            r'(?=(?:에게|께서|의|은|는|이|가|을|를|과|와|도)?(?:\W|$))'
        )
        if any(1 <= int(ref[1]) <= count and not NEGATION.match(text[ref.end():])
               for ref in references.finditer(text)):
            groups[label] = max(groups.get(label, 0), count)
    return groups


def _declared_animals(text):
    from ..resources.scene_animals import _QUADRUPED_PROFILES

    species = [('quadruped', aliases) for aliases, _ in _QUADRUPED_PROFILES]
    species.extend(('bird', aliases) for aliases in (
        '오리|duck', '닭|병아리|chicken|hen|rooster', '독수리|eagle', '새|bird',
    ))
    for index, (kind, aliases) in enumerate(species, 1):
        matches = []
        for pattern in (
            rf'(?<![\w-])(?P<label>{aliases})[ \t]*(?P<count>{_PERSON_QUANTITY})[ \t]*마리',
            rf'(?<![\w-])(?P<count>{_PERSON_QUANTITY})[ \t]*마리(?:의)?[ \t]*(?P<label>{aliases})(?![A-Za-z])',
        ):
            for match in re.finditer(pattern, text, re.I):
                if NEGATION.match(text[match.end():]):
                    continue
                token = match['count']
                count = int(token) if token.isdecimal() else _KOREAN_QUANTITIES[token]
                matches.append((min(count, 24), match['label']))
        if not matches:
            continue
        count, label = max(matches, key=lambda pair: pair[0])
        for ordinal in range(1, count + 1):
            yield kind, f'{kind}_{index}_{ordinal}', label if count == 1 else f'{label} {ordinal}'


def _numbered_cast_key(label):
    value = str(label or '').strip()
    match = _NUMBERED_CAST_ROLE.fullmatch(value) or _NUMBERED_ROLE_LABEL.fullmatch(value)
    if not match:
        return None
    noun = match[1].casefold()
    return ('인물' if noun in ('인물', '사람', '캐릭터') else noun, int(match[2]))


def _age_qualified_cast(text):
    groups = {}
    for match in _AGE_QUALIFIED_CAST.finditer(text):
        if NEGATION.match(text[match.end():]):
            continue
        gender = PERSON_TYPES[match['category'].casefold()]
        count = match['trailing_count'] or match['leading_count'] or match['leading_word']
        token = count or '1'
        total = int(token) if token.isdecimal() else _KOREAN_QUANTITIES[token]
        if 1 <= total <= 24:
            age = match[1]
            ages = groups.setdefault(gender, {})
            ages[age] = max(ages.get(age, 0), total)
    return {gender: [f"{age} {'남성' if gender == 'male' else '여성'}"
                     for age, total in ages.items() for _ in range(total)]
            for gender, ages in groups.items() if len(ages) > 1}
_NEUTRAL_CAST_COUNT = re.compile(
    rf'(?<![가-힣A-Za-z0-9])(?P<leading>{_PERSON_QUANTITY})[ \t]*(?:명|인)(?:의)?[ \t]*'
    rf'{_NEUTRAL_CAST_NOUN}(?:들)?(?=(?:이|가|은|는|을|를|과|와|도|의)?(?:\W|$))'
    rf'|(?<![가-힣A-Za-z0-9])(?P<prenominal>{"|".join(_KOREAN_QUANTITIES)})[ \t]+'
    rf'{_NEUTRAL_CAST_NOUN}(?:들)?(?=(?:이|가|은|는|을|를|과|와|도|의)?(?:\W|$))'
    rf'|(?<![가-힣A-Za-z0-9]){_NEUTRAL_CAST_NOUN}(?:들)?[ \t]+(?P<trailing>{_PERSON_QUANTITY})[ \t]*{_PERSON_COUNT_UNIT}'
    r'|(?<![\w-])(?P<english>[0-9]{1,2}|one|two|three|four|five|six|seven|eight|nine|ten)'
    r'[ \t]+(?:people|persons?|friends?|guests?|participants?|colleagues?|students?|characters?|players?|athletes?)\b',
    re.I,
)
_NUMBERED_NEUTRAL_CAST = re.compile(
    rf'^(?:{_NEUTRAL_CAST_NOUN}|person|friend|guest|participant|colleague|student|character|player|athlete)'
    r'[ _-]*([1-9]\d?)(?=\W|$)', re.I,
)


def _neutral_cast_count(text):
    counts = []
    previous = None
    for match in _NEUTRAL_CAST_COUNT.finditer(text):
        if NEGATION.match(text[match.end():]) or re.match(
            r'\s*(?:제외|빼고|없이|말고|\b(?:are |is )?(?:excluded|absent)\b)', text[match.end():], re.I,
        ):
            continue
        token = (match['leading'] or match['prenominal'] or match['trailing'] or match['english']).casefold()
        count = int(token) if token.isdecimal() else (_KOREAN_QUANTITIES.get(token) or _ENGLISH_QUANTITIES[token])
        if 1 <= count:
            if previous is not None and _CAST_GROUP_JOIN.fullmatch(text[previous:match.start()]):
                counts[-1] += count
            else:
                counts.append(count)
            previous = match.end()
    for clause in re.split(r'[.!?。\n]+', text):
        if re.match(r'\s*#', clause):
            continue
        for match in _CAST_TOTAL.finditer(clause):
            tail = clause[match.end():]
            if (NEGATION.match(tail) or re.match(r'\s*(?:중|제외|빼고|없이|말고|for\b)', tail, re.I)
                    or re.search(r'(?:최대|최소|약|대략|이상|이하|up to|at least)\s*$',clause[:match.start()],re.I)):
                continue
            token = next(value.casefold() for value in match.groupdict().values() if value is not None)
            counts.append(int(token) if token.isdecimal() else (_KOREAN_QUANTITIES.get(token) or _ENGLISH_QUANTITIES[token]))
    return max(counts, default=0)


def _source_cast_groups(requirements, rows, visual_source):
    """Check the cardinality and literal evidence of groups declared by scene design."""
    by_id = {row['id']: row for row in rows}
    claims = {}
    for requirement in requirements:
        if (not isinstance(requirement, dict) or requirement.get('kind') != 'setting'
                or requirement.get('value') != 'cast_group'):
            continue
        quote, members = requirement.get('sourceQuote'), requirement.get('subjects')
        if (not isinstance(quote, str) or not quote.strip() or quote not in visual_source
                or not isinstance(members, list)
                or any(not isinstance(member, str) for member in members)
                or len(set(members)) != len(members)):
            continue
        if not any(not NEGATION.match(visual_source[match.end():]) for match in
                   re.finditer(re.escape(quote), visual_source)):
            continue
        claims.setdefault(quote, set()).add(frozenset(members))
    evidence = {}
    for quote, groups in claims.items():
        counts = set()
        for match in _CAST_COUNT.finditer(quote):
            token = (match['count'] or match['english']).casefold()
            counts.add(int(token) if token.isdecimal() else
                       (_KOREAN_QUANTITIES.get(token) or _ENGLISH_QUANTITIES[token]))
        if (len(groups) != 1 or len(counts) != 1
                or re.search(r'제외|빼고|없이|아닌|말고|없(?:다|이|는|음)|\b(?:no|not|without|except)\b', quote, re.I)):
            continue
        members = next(iter(groups))
        count = next(iter(counts))
        if (not 1 <= count <= 24 or len(members) != count
                or any(by_id.get(member, {}).get('kind') != 'human' for member in members)):
            continue
        expected_roles = set(extract_requested_people(quote))
        member_rows = [by_id[member] for member in members]
        roles = [_known_person(row) or gendered_cast_role(row.get('label')) for row in member_rows]
        numbered = [role for role in roles if role is not None]
        if len(numbered) != len(set(numbered)):
            continue
        if len(expected_roles) == count and set(numbered) != expected_roles:
            continue
        for member in members:
            evidence.setdefault(member, []).append(quote)
    return evidence


OBJECT_REFERENCE_FIELDS = frozenset({
    'subject', 'target', 'owner', 'prop', 'parent', 'releaseTarget', 'facingTarget', 'interactionTarget',
    'objectId', 'subjectId', 'targetId', 'speakerId', 'sourceObjectId', 'pickupSupport',
})
OBJECT_REFERENCE_LISTS = frozenset({'focus', 'subjects', 'objectIds', 'sourceObjectIds', 'speaker_ids'})


_BACKGROUND_KOREAN = '손님|고객|관객|구경꾼|동료|직원|주민|승객|학생|행인|보행자|사람'
_BACKGROUND_ENGLISH = 'customer|guest|patron|spectator|bystander|passenger|pedestrian|student|worker'
_BACKGROUND_LABEL = re.compile(
    rf'(?:(?:주변|배경|지나가는|다른)\s*|(?:nearby|background|passing|other)\s+)?'
    rf'({_BACKGROUND_KOREAN}|{_BACKGROUND_ENGLISH}|people)(?:s)?(?:\s*#?\d+)?', re.I)
_BACKGROUND_GROUP = re.compile(rf'(?<!\w)(?:({_BACKGROUND_KOREAN})들|({_BACKGROUND_ENGLISH})s\b|(people)\b)', re.I)
_BACKGROUND_NEGATED = re.compile(r'없(?:는|이|어|다)|제외|금지|\b(?:no|without)\b', re.I)


def _background_group_evidence(source):
    groups = {}
    for clause in re.split(r'(?<=[.!?])\s+|\n', _visual_inventory_source(_registry_source(source))):
        if _BACKGROUND_NEGATED.search(clause):
            continue
        for match in _BACKGROUND_GROUP.finditer(clause):
            role = next(group for group in match.groups() if group is not None).casefold()
            groups.setdefault(role, []).append(clause.strip())
    return groups


def restore_source_background_people(direction, registry, source):
    """Represent an explicit background group without changing the confirmed cast."""
    from ..resources.scene_motion import face_camera_yaw
    from .scene_execution_links import _mentions_entity
    from .scene_intent import source_scene_sections

    if (not registry.get('fixedCast') or not isinstance(direction.get('subjects'), list)
            or not (groups := _background_group_evidence(source))):
        return []
    subjects = direction['subjects']
    cast_ids = {row['id'] for row in registry['objects'] if row['kind'] == 'human'}
    cast = [row for row in subjects if row['id'] in cast_ids]
    if not cast:
        return []
    used = {row['id'] for row in subjects}
    reserved = iter(row for row in registry['candidateIds'] if row not in used)
    sections = source_scene_sections(source)
    for generic in ('사람', 'people'):
        if generic not in groups:
            continue
        specific = [role for role in groups if role not in ('사람', 'people')]
        if len(specific) == 1 and all(any(q in section['text'] for q in groups[specific[0]])
                for section in sections if any(q in section['text'] for q in groups[generic])):
            groups[specific[0]].extend(groups.pop(generic))
    center = [sum(row['position'][axis] for row in cast) / len(cast) for axis in (0, 1)]
    spread = max(abs(row['position'][0] - center[0]) for row in cast) + .85
    restored = []
    for role, quotes in groups.items():
        existing = sum(1 for row in subjects if row['id'] not in cast_ids and row.get('kind') == 'human'
                       and (match := _BACKGROUND_LABEL.fullmatch(str(row.get('label') or '').strip()))
                       and match[1].casefold() == role)
        count = _registry_instance_limit(role, 'human', source, default=2)
        for ordinal in range(existing, count):
            ident = next(reserved, None)
            if ident is None:
                return restored
            index = len(restored) + existing
            position = [center[0] + (-1 if index % 2 else 1) * (spread + .6 * (index // 2)),
                        center[1] + 1.2 + .4 * (index // 2), 0.]
            subjects.append({'id': ident, 'label': f'{role} {ordinal + 1}', 'kind': 'human',
                             'shape': 'box', 'size': [1., 1., 1.], 'color': [.48, .50, .54],
                             'position': position})
            for card, section in enumerate(sections):
                quote = next((q for q in quotes if q in section['text'] and re.search(
                    r'바라|쳐다|응시|시선|고개를\s*돌|\b(?:look|watch|stare|turn)\w*\b', q, re.I)), None)
                if not quote:
                    continue
                mentioned = [actor for actor in cast if _mentions_entity(quote, actor)]
                if not mentioned and not re.search(r'두\s*사람|\b(?:both|the pair|the two)\b', quote, re.I):
                    continue
                targets = mentioned or cast
                beat = next((row for row in direction.get('beats', ()) if row.get('card') == card), None)
                if beat is not None:
                    target = targets[ordinal % len(targets)]
                    subjects[-1].setdefault('yaw', face_camera_yaw(position, target['position'], 0.) + 20.)
                    beat.setdefault('actions', []).append({'subject': ident, 'action': 'turn',
                        'target': target['id'], 'bodyPart': 'head', 'role': 'observer'})
            restored.append({'objectId': ident, 'label': subjects[-1]['label'],
                             'sourceQuote': quotes[0], 'reason': 'source_background_person_restored'})
    return restored


def bind_object_registry(value, registry, source, *, warning_only=False):
    """Authorize source-backed proposals and bind unambiguous legacy aliases."""
    from .scene_contract import KINDS, SceneValidationError, cast_capacity_issues
    from ..previs.previs_diagnostics import validation_issue_details
    result = deepcopy(value)
    report = {'status':'validated','idChanges':[],'candidates':[],'issues':[]}
    issues = report['issues']
    rows = result.get('subjects', []) if isinstance(result, dict) else []
    if not isinstance(result,dict) or not isinstance(rows,list) or any(not isinstance(row,dict) or not isinstance(row.get('id'),str) for row in rows):
        error=SceneValidationError([{'path':'subjects','message':'registered objects require an array of objects with string IDs'}])
        report.update(status='unresolved',issues=error.issues,issueDetails=validation_issue_details(result,error.issues,registry));error.object_registry_report=report;raise error
    known = {row['id']:row for row in registry['objects']}
    from ..assets.asset_object_bindings import bilingual_person_names

    def names(row):
        return _cast_name_keys(row.get('label') or '', row.get('aliases', ()))

    aliases = {}
    fixed_aliases = {}
    cast_proxy_types = {}
    for row in rows:
        source_names = names(row)
        exact = [entry for entry in registry['objects']
                 if entry.get('source') == 'confirmed_cast'
                 and (entry['kind'] == row.get('kind') or row.get('kind') == 'prop')
                 and names(entry).intersection(source_names)]
        if len(exact) == 1:
            fixed_aliases[row['id']] = exact[0]['id']
            if row['kind'] == 'prop' and exact[0]['kind'] == 'human':
                cast_proxy_types[row['id']] = 'human'
    destinations = [fixed_aliases.get(row['id'], row['id']) for row in rows]
    for before, after in fixed_aliases.items():
        if before != after and destinations.count(after) == 1:
            aliases[before] = after
            report['idChanges'].append({'before': before, 'after': after, 'reason': 'confirmed_cast_name'})
    for i, row in enumerate(rows):
        if not isinstance(row, dict):continue
        ident = row.get('id')
        if ident in known or ident in fixed_aliases:
            if ident in fixed_aliases and fixed_aliases[ident] != ident and ident not in aliases:
                issues.append({'path': f'subjects[{i}].id', 'objectId': ident,
                               'message': 'confirmed cast name conflicts with another scene object'})
            continue
        role = _registry_role(row)
        named_role = _numbered_cast_key(row.get('label'))
        matches = [entry for entry in registry['objects'] if entry['source'] == 'prompt'
                   and entry['kind'] == row.get('kind') and (
                       _numbered_cast_key(entry['label']) == named_role if named_role is not None else
                       role is not None and role == (tuple(entry['role']) if isinstance(entry['role'],list) else entry['role']))]
        if (not matches and row.get('kind')=='human' and isinstance(role,tuple) and role[1] is None):
            # A named, unnumbered actor may reuse the sole matching human role.
            # Multiple actors of the same role remain ambiguous; never use order.
            peers=[other for other in rows if other.get('kind')=='human' and
                isinstance((other_role:=_registry_role(other)),tuple) and other_role[0]==role[0]]
            compatible=[entry for entry in registry['objects'] if entry['source']=='prompt'
                and entry['kind']=='human' and isinstance(entry.get('role'),(tuple,list))
                and entry['role'][0]==role[0]]
            if (len(peers)==1 and len(compatible)==1 and
                    not any(other.get('id')==compatible[0]['id'] for other in rows)):
                matches=compatible
        source_names = names(row)
        name_matches = [entry for entry in registry['objects'] if entry.get('explicitCastName')
                        and entry['kind'] == row.get('kind') and names(entry).intersection(source_names)]
        if name_matches:
            matches = name_matches
        if len(matches) == 1 and ident not in known and isinstance(ident,str):
            reserved = ident in registry['candidateIds']
            if reserved:
                # A reserved ID may have been used for a known object rather
                # than a new proposal. Never merge two instances or guess which
                # candidate is the missing registered identity.
                target = matches[0]
                peers = [other for other in rows if other.get('kind') == row.get('kind') and (
                    bool(names(other).intersection(names(target))) if name_matches else
                    _numbered_cast_key(other.get('label')) == named_role if named_role is not None else
                    _registry_role(other) == role)]
                if (not target.get('required') or any(other.get('id') == target['id'] for other in rows)
                        or len(peers) != 1):
                    continue
            aliases[ident] = matches[0]['id']
            report['idChanges'].append({'before':ident,'after':matches[0]['id'],
                'reason':'reserved_candidate_matches_missing_registered_role' if reserved else 'unique_registered_role'})
    references = {'subject', 'target', 'owner', 'prop', 'parent', 'releaseTarget', 'facingTarget', 'interactionTarget'}

    def bind(node):
        if isinstance(node, dict):
            for key, item in node.items():
                if isinstance(item, str) and key in OBJECT_REFERENCE_FIELDS | {'speaker'}:
                    node[key] = aliases.get(item, item)
                elif key in OBJECT_REFERENCE_LISTS and isinstance(item, list) and all(isinstance(v, str) for v in item):
                    node[key] = list(dict.fromkeys(aliases.get(value, value) for value in item))
                else:
                    bind(item)
        elif isinstance(node, list):
            for item in node:
                bind(item)

    for index, row in enumerate(rows):
        original_id = row['id']
        row['id'] = aliases.get(original_id, original_id)
        if original_id in cast_proxy_types and row['id'] == fixed_aliases[original_id] and destinations.count(row['id']) == 1:
            row['kind'] = cast_proxy_types[original_id]
            report.setdefault('normalizationChanges', []).append({
                'path': f'subjects[{index}].kind', 'before': 'prop', 'after': row['kind'],
                'reason': 'confirmed_cast_uses_articulated_proxy'})
        registered = known.get(row['id'], {})
        registered_label = registered.get('label')
        if row.get('kind') == 'human' and (registered.get('explicitCastName') or gendered_cast_role(registered_label)
                or _NUMBERED_PLAYER_LABEL.fullmatch(registered_label or '')):
            row['label'] = registered_label
    bind(result)
    camera_changes = _restore_camera_commands(result, {row['id'] for row in rows} | known.keys(), source)
    if camera_changes:
        report.setdefault('normalizationChanges', []).extend(camera_changes)
    if warning_only:
        _separate_placed_props(result, registry, source, report)
    split_ids = {item['id'] for item in report['candidates']}
    # This repair already runs in authored-direction normalization. Run it at
    # the earlier registry boundary too, so supported recovery is reachable.
    from .scene_intent import normalize_initial_facing_references
    personal_changes = _restore_personal_props(result, registry, source) if registry.get('personalProps') else []
    initial_changes=normalize_initial_facing_references(rows)
    target_changes = _restore_missing_reach_targets(result, registry, source)
    if personal_changes or initial_changes or target_changes:
        report.setdefault('normalizationChanges', []).extend(personal_changes + initial_changes + target_changes)
    ids = [row.get('id') for row in rows if isinstance(row,dict)]
    kinds = {row.get('id'):row.get('kind') for row in rows if isinstance(row,dict)}
    crowd_role = re.compile(r'(?:crowd(?: person| member)?|pedestrian|군중|보행자|행인)\s*#?\d+', re.I)
    visual_source = _visual_inventory_source(_registry_source(source))
    background_groups = _background_group_evidence(source)
    background_roles = {}
    for row in rows:
        if not isinstance(row, dict) or row.get('kind') != 'human' or row.get('id') not in registry['candidateIds']:
            continue
        match = _BACKGROUND_LABEL.fullmatch(str(row.get('label') or '').strip())
        if not match:
            continue
        role = match[1].casefold()
        quotes = background_groups.get(role)
        if quotes:
            background_roles[row['id']] = (role, quotes)
    cast_groups = _source_cast_groups(result.get('requirements', []), rows, visual_source)
    crowd_allowed = not re.search(r'(?:군중|인파)\s*(?:은|는|이|가|을|를)?\s*(?:없이|없|제외|금지)|'
                                  r'\b(?:no|without)\s+(?:a\s+)?(?:crowds?|pedestrians)\b', visual_source, re.I)
    for i,row in enumerate(rows):
        if not isinstance(row,dict):continue
        ident = row.get('id');label = row.get('label','')
        if ids.count(ident)>1:
            issues.append({'path':f'subjects[{i}].id','message':'duplicate registered object ID'})
        if ident in split_ids:
            continue
        if ident in known:
            if row.get('kind') != known[ident]['kind']:
                issues.append({'path':f'subjects[{i}].kind','message':'fixed object type changed','expected':known[ident]['kind']})
            continue
        label_terms = (label, *bilingual_person_names(label))
        evidence = [r.get('sourceQuote','') for r in result.get('requirements', [])
                    if isinstance(r,dict) and ident in r.get('subjects',[]) and isinstance(r.get('sourceQuote'),str)
                    and r['sourceQuote'].strip() and r['sourceQuote'] in _registry_source(source)
                    and any(term.strip() and term.casefold() in r['sourceQuote'].casefold() for term in label_terms)]
        recovered_identity = (registry.get('scopedIdentityEvidence') or {}).get(ident, {})
        if recovered_identity.get('label') == label and recovered_identity.get('kind') == row.get('kind'):
            evidence.extend(quote for quote in recovered_identity['quotes'] if quote in visual_source)
        linked_evidence=[]
        placement_evidence=[]
        literal=[]
        canonical_literal=[]
        if row.get('kind')=='prop' and isinstance(label,str) and label.strip():
            # Requirements are not an obligatory duplicate object inventory.
            # Accept a literal visual-source object only when an existing actor
            # action or a source-backed relation also connects it to the scene.
            literal=[line.strip() for line in visual_source.splitlines()
                if any(not NEGATION.match(line[m.end():m.end()+35])
                    for term in label_terms if term.strip()
                    for m in re.finditer(r'(?<!\w)'+re.escape(term)+r'(?![A-Za-z0-9_])',line,re.I))]
            role=_registry_role(row)
            if not literal and role in CONTEXT_OBJECT_NOUNS:
                canonical_literal=[line.strip() for line in visual_source.splitlines()
                    if any(key==role for key,_ in _mentions(line,include_unmodeled=True,include_context=True))]
            actor_link=any(action.get('target')==ident and kinds.get(action.get('subject'))=='human'
                and action.get('subject') in known and action.get('action') not in (None,'idle','speak')
                for beat in result.get('beats',[]) if isinstance(beat,dict)
                for action in beat.get('actions',[]) if isinstance(action,dict))
            relation_link=any(isinstance(relation,dict) and ident in (relation.get('subject'),relation.get('target'))
                and any(other in known for other in (relation.get('subject'),relation.get('target')) if other!=ident)
                and isinstance(relation.get('evidence'),str) and relation['evidence'].strip()
                and relation['evidence'] in visual_source for relation in result.get('relations',[]))
            initial_facing_link=any(actor.get('kind')=='human' and actor.get('id') in known
                and (actor.get('initialState') or {}).get('facingTarget')==ident for actor in rows)
            from ..resources.scene_props import scene_environment_type
            if literal and (actor_link or relation_link) and scene_environment_type(label)!='floor':
                linked_evidence=list(dict.fromkeys(literal))
            elif canonical_literal and (actor_link or relation_link or initial_facing_link):
                linked_evidence=list(dict.fromkeys(canonical_literal))
            if literal and scene_environment_type(label)!='floor':
                from .scene_execution_links import _mentions_entity
                for sentence in re.split(r'(?<=[.!?])\s+|\n',visual_source):
                    if (label not in sentence or re.search(r'없|않|제외|금지|\b(?:without|no|not)\b',sentence,re.I)
                            or not re.search(r'위|옆|안|아래|앞|뒤|\b(?:on|beside|inside|under|near)\b',sentence,re.I)
                            or not re.search(re.escape(label)+r'\s*(?:이|가|은|는)?[^.!?\n]{0,60}(?:놓여|놓인|놓였|배치되어|있(?:다|습|는))',sentence,re.I)):
                        continue
                    if any(entry['kind']=='prop' and _mentions_entity(sentence,entry) for entry in known.values()):
                        placement_evidence.append(sentence.strip())
        from ..resources.scene_props import scene_environment_type
        crowd_evidence = []
        if crowd_allowed and row.get('kind') == 'human' and isinstance(label, str) and crowd_role.fullmatch(label.strip()):
            crowd_evidence = [line.strip() for line in visual_source.splitlines()
                              if re.search(r'군중|인파|사람들\s*사이|\bcrowd\b|\bpedestrians\b', line, re.I)
                              and not re.search(r'없(?:는|이|어|다)|제외|금지|\b(?:no|without)\b', line, re.I)]
        ground_evidence=[]
        if (row.get('kind')=='prop' and scene_environment_type(label)=='floor'
                and re.search(r'(?:\b(?:floor|ground)|바닥|지면|대청마루|목재\s*마루)$', str(label).strip(), re.I)
                and sum(scene_environment_type(other.get('label'))=='floor' for other in rows)==1
                and not re.search(r'(?:바닥|지면)\s*(?:이|은|을|는)?\s*(?:없이|없|제외|제거)|\bfloorless\b|\b(?:no|without(?:\s+(?:a|any|the))?)\s+(?:floor|ground)\b',str(source),re.I)):
            # A source-backed support relation to an existing object may use the
            # normal ground plane without inventing a new story prop.
            ground_evidence=[relation['evidence'] for relation in result.get('relations',[])
                if isinstance(relation,dict) and relation.get('kind')=='supported_by'
                and relation.get('target')==ident and relation.get('subject') in known
                and isinstance(relation.get('evidence'),str) and relation['evidence'].strip()
                and relation['evidence'] in _registry_source(source)]
        seat_evidence = []
        if row.get('kind') == 'prop' and scene_prop_key(label) == 'chair':
            from .scene_intent import implicit_chair_evidence
            owners = {relation.get('subject') for relation in result.get('relations', [])
                      if isinstance(relation, dict) and relation.get('target') == ident
                      and relation.get('kind') == 'supported_by' and relation.get('scope') == 'initial'
                      and isinstance(relation.get('subject'), str)
                      and known.get(relation['subject'], {}).get('kind') == 'human'
                      and isinstance(relation.get('evidence'), str)
                      and relation['evidence'] in visual_source and implicit_chair_evidence(relation['evidence'])}
            if len(owners) == 1:
                owner = next(iter(owners))
                actor = next((item for item in rows if isinstance(item, dict) and item.get('id') == owner), {})
                if (actor.get('initialState') or {}).get('posture') == 'sitting' and sum(
                    relation.get('subject') == owner and relation.get('kind') == 'supported_by'
                    for relation in result.get('relations', []) if isinstance(relation, dict)
                ) == 1:
                    seat_evidence = [relation['evidence'] for relation in result['relations']
                                     if isinstance(relation, dict) and relation.get('subject') == owner
                                     and relation.get('target') == ident and relation.get('kind') == 'supported_by'
                                     and isinstance(relation.get('evidence'), str)]
        group_evidence = cast_groups.get(ident, [])
        background = background_roles.get(ident)
        if background and not crowd_evidence:
            crowd_evidence = background[1]
        accepted = (not (registry.get('fixedCast') and row.get('kind') == 'human' and not crowd_evidence)
                    and ident in registry['candidateIds'] and row.get('kind') in KINDS
                    and bool(evidence or group_evidence or linked_evidence or placement_evidence
                             or ground_evidence or seat_evidence or crowd_evidence)
                    and isinstance(label, str) and label.strip() and label.casefold() not in MATERIAL_MODIFIERS)
        kind_compatible=None;instance_count=None;instance_limit=None
        if accepted:
            from .scene_execution_links import _mentions_entity
            # Reuse existing nonhuman aliases rather than accepting a known
            # animal noun as a newly invented human performer.
            animal=_mentions_entity(label,{'id':'','label':'','kind':'quadruped'})
            physical=_mentions(label,include_unmodeled=True)
            person=extract_requested_people(label)
            kind_compatible=not (animal and row['kind']!='quadruped' or physical and row['kind']!='prop' or person and row['kind']!='human')
            if not kind_compatible:
                accepted=False
            equivalent=[other for other in rows if isinstance(other,dict) and other.get('kind')==row.get('kind')
                        and (other.get('label','').casefold()==label.casefold() or
                             _registry_role(row) is not None and _registry_role(other)==_registry_role(row))]
            instance_count=len(equivalent);instance_limit=_registry_instance_limit(label,row['kind'],_registry_source(source))
            if background:
                role = background[0]
                instance_count = sum(candidate_role == role for candidate_role, _ in background_roles.values())
                instance_limit = _registry_instance_limit(role, 'human', visual_source, default=4)
            elif crowd_evidence:
                instance_count = sum(other.get('kind') == 'human' and other.get('id') in registry['candidateIds']
                                     and bool(crowd_role.fullmatch(str(other.get('label') or '').strip())) for other in rows)
                named_limit = max(_registry_instance_limit(name, 'human', visual_source, default=0)
                                  for name in ('군중', '인파', '보행자', '행인', 'crowd', 'pedestrians'))
                instance_limit = named_limit or 4
            if instance_count>instance_limit and not seat_evidence:
                accepted=False
        required_cast = row.get('kind') == 'human' and bool(evidence or group_evidence)
        report['candidates'].append({'id':ident,'label':label,'kind':row.get('kind'),
            'requiredCast': required_cast, 'status':'source_evidence_checked' if accepted else 'unresolved','sourceQuotes':evidence or group_evidence or linked_evidence or placement_evidence or ground_evidence or seat_evidence or crowd_evidence,
            'evidenceKind':'literal_object_mention' if evidence else 'explicit_cast_group' if group_evidence else 'canonical_source_and_execution_link' if linked_evidence and canonical_literal else 'literal_source_and_execution_link' if linked_evidence else 'source_backed_static_placement' if placement_evidence else 'source_backed_default_support' if ground_evidence or seat_evidence else 'requested_crowd' if crowd_evidence else 'missing',
            'validationChecks':{'reservedId':ident in registry['candidateIds'],'supportedKind':row.get('kind') in KINDS,
                'literalVisualMention':bool(literal),'requirementEvidence':bool(evidence),'castGroupEvidence':bool(group_evidence),'linkedEvidence':bool(linked_evidence),
                'canonicalVisualMention':bool(canonical_literal),
                'staticPlacementEvidence':bool(placement_evidence),'groundEvidence':bool(ground_evidence),
                'notMaterialOnly':label.casefold() not in MATERIAL_MODIFIERS,'kindCompatible':kind_compatible,
                'instanceCount':instance_count,'instanceLimit':instance_limit}})
        if not accepted:
            message = ('human subject is outside the confirmed cast' if registry.get('fixedCast') and row.get('kind') == 'human'
                       else 'unregistered object proposal requires a reserved ID and literal source evidence')
            issues.append({'path':f'subjects[{i}]','message':message, 'objectId': ident,
                           **({'kind': 'required_cast_unresolved'} if required_cast else {})})
    issues.extend(cast_capacity_issues(sum(kind == 'human' for kind in kinds.values())))
    for ident,row in known.items():
        if row['required'] and ident not in ids:
            issues.append({'path': 'subjects', 'message': f"required registered object missing: {row['label']} ({ident})",
                           'objectId': ident, **({'kind': 'required_cast_unresolved'}
                           if row['kind'] == 'human' and row.get('explicitCastName') else {})})
    def check(node,path=''):
        if isinstance(node,dict):
            for key,item in node.items():
                p=path+'.'+key if path else key
                values=([item] if key in references and isinstance(item,str) else
                        item if key in ('focus','subjects') and isinstance(item,list) and all(isinstance(v,str) for v in item) else [])
                for ident in values:
                    if ident not in kinds and not (key=='target' and ident=='camera'):
                        issues.append({'path':p,'message':'reference requires a registered scene object','objectId':ident})
                check(item,p)
        elif isinstance(node,list):
            for i,item in enumerate(node):check(item,f'{path}[{i}]')
    if result.get('initialOwnership'):
        from .scene_relations import normalize_initial_ownership
        result, repairs = normalize_initial_ownership(result, source)
        if repairs:
            report.setdefault('normalizationChanges', []).extend(repairs)
    for beat_index, beat in enumerate(result.get('beats') or []):
        if isinstance(beat, dict) and isinstance(beat.get('actions'), list):
            _resolve_ballistic_roles(beat['actions'], kinds, report.setdefault('normalizationChanges', []), beat_index)
    from .scene_intent import restore_camera_gaze_relations
    repairs = restore_camera_gaze_relations(result, source)
    if repairs:
        report.setdefault('normalizationChanges', []).extend(repairs)
    check(result)
    # An unrelated missing registered prop must not suppress independent,
    # source-proven manipulation repair. Identity/type/unknown-reference errors
    # still block repair; every unresolved issue remains a final gate failure.
    identity_issues = [issue for issue in issues if issue.get('reason') != _AMBIGUOUS_PROP_REFERENCE]
    isolated_missing_props=all(issue.get('objectId') in known
        and known[issue['objectId']]['kind']=='prop' and issue['objectId'] not in kinds
        and (issue['message'].startswith('required registered object missing:')
             or issue['message']=='reference requires a registered scene object') for issue in identity_issues)
    report['actionRecovery']={'enabled':isolated_missing_props,
        'gateReason':'identity_valid_or_isolated_missing_props' if isolated_missing_props else 'blocking_identity_or_reference_errors'}
    if isolated_missing_props:
        from .scene_relations import repair_manipulation_roles
        result, repairs = repair_manipulation_roles(result, source,diagnostics=report['actionRecovery'])
        if repairs: report.setdefault('normalizationChanges',[]).extend(repairs)
    for i,beat in enumerate(result.get('beats', [])):
        for j,action in enumerate(beat.get('actions', [])):
            p=f'beats[{i}].actions[{j}]'
            if action.get('action') in ('hold','reach') and kinds.get(action.get('subject')) != 'human':
                issues.append({'path':p+'.subject','message':'hold/reach requires a registered human actor'})
            if action.get('ownership') in ('release','transfer') and kinds.get(action.get('target')) != 'prop':
                issues.append({'path':p+'.target','message':'ownership change requires the registered manipulated prop'})
    if warning_only and 'initialOwnership' in result:
        from .contract_validation import contract_issues
        from .scene_contract import SCENE_SCHEMA
        links=result['initialOwnership']
        aliases={'left_hand':'left','right_hand':'right','left hand':'left','right hand':'right',
                 '왼손':'left','오른손':'right'}
        for i,link in enumerate(links if isinstance(links,list) else []):
            if not isinstance(link,dict):continue
            hand=link.get('hand')
            normalized=aliases.get(hand.strip().casefold()) if isinstance(hand,str) else None
            if normalized:
                link['hand']=normalized
                report.setdefault('normalizationChanges',[]).append({'path':f'initialOwnership[{i}].hand',
                    'before':hand,'after':normalized,'reason':'equivalent_hand_name'})
        issues.extend(contract_issues(links,SCENE_SCHEMA['properties']['initialOwnership'],'initialOwnership'))
    for i,link in enumerate(result.get('initialOwnership',[]) if isinstance(result.get('initialOwnership',[]),list) else []):
        if not isinstance(link,dict):continue
        for field,expected in (('prop','prop'),('owner','human')):
            if kinds.get(link.get(field))!=expected:
                issues.append({'path':f'initialOwnership[{i}].{field}',
                    'message':'ownership reference requires a registered '+expected,
                    'expected':expected,'actualKind':kinds.get(link.get(field))})
    report['issueDetails']=validation_issue_details(result,issues,registry)
    if issues:
        report['status']='unresolved'
        if not warning_only:
            error=SceneValidationError(issues);error.object_registry_report=report;raise error
        # Keep diagnostic truth and the original command. Do not send an invalid
        # articulated command to Blender or guess its owner/hand to pass a gate.
        report['status']='warning'
        report.setdefault('deferredActions', [])
        for i,beat in enumerate(result.get('beats', [])):
            kept=[]
            for j,action in enumerate(beat.get('actions', [])):
                path=f'beats[{i}].actions[{j}]'
                action_issues=[issue for issue in issues if issue['path'].startswith(path+'.')
                               and issue.get('reason') != _AMBIGUOUS_PROP_REFERENCE]
                if action_issues:
                    report['deferredActions'].append({'path':path,'action':deepcopy(action),
                        'issues':deepcopy(action_issues),'status':'delegated_to_video'})
                    if action.get('subject') not in kinds:
                        continue
                    action.update(action='idle', target=None, hand=None, ownership=None,
                                  releaseTarget=None, interactionTarget=None, motion=None)
                kept.append(action)
            beat['actions']=kept
        if any(issue['path']=='initialOwnership' for issue in issues):
            report['deferredOwnership']=deepcopy(result.get('initialOwnership'))
            result['initialOwnership']=[]
        invalid_links={int(issue['path'].split('[')[1].split(']')[0]) for issue in issues
                       if issue['path'].startswith('initialOwnership[')
                       and issue.get('reason') != _AMBIGUOUS_PROP_REFERENCE}
        if invalid_links:
            report.setdefault('deferredOwnership', []).extend(deepcopy(link) for i,link in enumerate(result.get('initialOwnership',[])) if i in invalid_links)
            result['initialOwnership']=[link for i,link in enumerate(result.get('initialOwnership',[])) if i not in invalid_links]
    return result,report


def bind_scoped_duplicate_references(direction, registry, source):
    """Split distinct, source-named identities and resolve their local references."""
    from .scene_execution_links import _mentions_entity
    from .scene_intent import source_quote_match, source_scene_sections
    from ..scenario.sections import mask_dialogue

    subjects = direction.get('subjects')
    if not isinstance(subjects, list):
        return []
    groups = {}
    for row in subjects:
        if isinstance(row, dict) and all(isinstance(row.get(key), str) for key in ('id', 'kind', 'label')):
            groups.setdefault(row['id'], []).append(row)
    cards = [mask_dialogue(card['text']) for card in source_scene_sections(source)] or [mask_dialogue(source)]
    used = set(groups)
    candidates = [ident for ident in registry.get('candidateIds', ()) if ident not in used]
    registered = {row['id']: row for row in registry['objects']}
    splits, findings, redundant = {}, [], set()

    def mentioned(row, quote):
        # The duplicated ID itself cannot be used as source evidence.
        role = _registry_role(row)
        role = role[0] if isinstance(role, tuple) else role
        terms = {'male': ('남자', '남성'), 'female': ('여자', '여성')}.get(role, ())
        return _mentions_entity(quote, {**row, 'id': ''}) or any(
            _mentions_entity(quote, {**row, 'id': '', 'label': term}) for term in terms)

    for ident, rows in groups.items():
        if len(rows) < 2:
            continue
        known = registered.get(ident)
        # A registered ID is one identity even when the registry uses a
        # generic role label and the model repeats its source name per card.
        identities = {(row['kind'], ' '.join(row['label'].split()).casefold()) for row in rows}
        if known and len(identities) == 1 and rows[0]['kind'] == known['kind']:
            redundant.update(id(row) for row in rows[1:])
            findings.append({'kind': 'duplicate_definition_collapsed', 'objectId': ident,
                             'duplicates': len(rows) - 1, 'status': 'recovered'})
            continue
        primary = [row for row in rows if known and row['kind'] == known['kind']
                   and row['label'].strip().casefold() == known['label'].strip().casefold()]
        if (len(primary) != 1 or len(candidates) < len(rows) - 1
                or len({row['label'].strip().casefold() for row in rows}) != len(rows)
                or not all(any(mentioned(row, card) for card in cards) for row in rows if row is not primary[0])):
            findings.append({'kind': 'ambiguous_duplicate_identity', 'objectId': ident, 'status': 'unverified'})
            continue
        splits[ident] = rows
        for row in rows:
            if row is not primary[0]:
                row['id'] = candidates.pop(0)
                quotes = [line.strip() for card in cards for line in card.splitlines()
                          if re.search(r'(?<![\w])' + re.escape(row['label']) + r'(?![A-Za-z0-9_])', line, re.I)
                          and not re.search(r'제외|금지|\b(?:without|exclude)\b', line, re.I)]
                if quotes:
                    registry.setdefault('scopedIdentityEvidence', {})[row['id']] = {
                        'label': row['label'], 'kind': row['kind'], 'quotes': list(dict.fromkeys(quotes))}
                findings.append({'kind': 'source_backed_duplicate_split', 'objectId': ident,
                                 'resolvedId': row['id'], 'label': row['label'], 'status': 'recovered'})
    if redundant:
        subjects[:] = [row for row in subjects if id(row) not in redundant]
    if not splits:
        return findings

    references = OBJECT_REFERENCE_FIELDS | {'actor', 'recipient', 'entity', 'speaker'}
    state_properties = {'owner', 'location', 'support', 'target', 'facing', 'gaze'}
    custody = {'initialOwnership', 'heldAfter'}

    def resolve(ident, key, evidence, card, path):
        if not isinstance(ident, str) or ident not in splits:
            return ident
        rows = [row for row in splits[ident] if key != 'owner' or row['kind'] == 'human']
        rows = [row for row in rows if key != 'prop' or row['kind'] == 'prop']
        for text in evidence:
            matches = [row for row in rows if mentioned(row, text)
                       and (card is None or mentioned(row, cards[card]))]
            if len(matches) == 1:
                resolved = matches[0]['id']
                if resolved != ident:
                    findings.append({'kind': 'source_backed_reference', 'objectId': ident, 'resolvedId': resolved,
                                     'sourceCard': card, 'path': path, 'status': 'recovered'})
                return resolved
            if len(matches) > 1:
                break
        findings.append({'kind': 'ambiguous_object_reference', 'objectId': ident, 'sourceCard': card,
                         'path': path, 'status': 'unverified'})
        # A dedicated invalid reference lets existing validators defer the
        # affected field/action instead of resolving it to the first object.
        return 'unresolved_' + ident

    def walk(node, path='', card=None, evidence=()):
        if isinstance(node, list):
            for index, item in enumerate(node):
                walk(item, f'{path}[{index}]', card, evidence)
            return
        if not isinstance(node, dict):
            return
        declared = node.get('sourceCard', node.get('card', card))
        card = declared if type(declared) is int and 0 <= declared < len(cards) else card
        scope = cards[card] if card is not None else source
        quotes = [node.get(key) for key in ('sourceQuote', 'evidence')]
        quotes = tuple(quote for quote in quotes if isinstance(quote, str)
                       and quote.strip() and source_quote_match(quote, scope))
        # Narrative text can distinguish two names already present in the
        # source card. It cannot authorize an identity absent from that card.
        cues = tuple(text for key in ('intent', 'outcome') if card is not None
                     and isinstance(text := node.get(key), str) and text.strip())
        evidence = (*quotes, *cues, *evidence)
        for key, item in list(node.items()):
            path_key = f'{path}.{key}' if path else key
            if key == 'subjects' and not path:
                continue
            if key == 'beatsByCard' and isinstance(item, dict):
                for name, beats in item.items():
                    match = re.fullmatch(r'card_(\d+)', name)
                    if match and int(match[1]) < len(cards):
                        walk(beats, f'{path_key}.{name}', int(match[1]), evidence)
            elif key in custody and isinstance(item, list):
                retained = []
                for index, link in enumerate(item):
                    if (isinstance(link, dict)
                            and any(isinstance(link.get(field), str) and link[field] in splits for field in ('owner', 'prop'))
                            and not any(isinstance(link.get(field), str) and link[field].strip()
                                        and source_quote_match(link[field], scope) for field in ('evidence', 'sourceQuote'))):
                        findings.append({'kind': 'unverified_custody', 'sourceCard': card,
                                         'path': f'{path_key}[{index}]', 'status': 'unverified', 'original': deepcopy(link)})
                        continue
                    walk(link, f'{path_key}[{index}]', card, evidence)
                    retained.append(link)
                node[key] = retained
            elif key in references or key == 'value' and node.get('property') in state_properties:
                node[key] = resolve(item, key, (*evidence, scope) if card is not None else evidence, card, path_key)
            elif key in OBJECT_REFERENCE_LISTS and isinstance(item, list):
                node[key] = [resolve(value, key, (*evidence, scope) if card is not None else evidence, card, path_key)
                             for value in item]
            else:
                walk(item, path_key, card, evidence)

    walk(direction)
    return findings


def recover_event_references(direction, registry, source, *, area_ids=()):
    """Materialize an omitted identity only when literal, role and reference evidence agree."""
    from ..previs.event_states import AREA_TARGET_ACTIONS
    from ..scenario.sections import mask_dialogue
    from ..resources.scene_animals import _QUADRUPED_PROFILES
    from .scene_contract import ACTIONS, HUMAN_GESTURES, HEAD_ACTIONS, ARM_ACTIONS
    from .scene_execution_links import _mentions_entity
    from .scene_intent import source_quote_match, source_scene_sections

    subjects = direction.get('subjects')
    events = direction.get('eventStates')
    if not isinstance(subjects, list) or not isinstance(events, list):
        return []
    if any(not isinstance(row, dict) or not isinstance(row.get('id'), str)
           or not isinstance(row.get('kind'), str) for row in subjects):
        return []
    present = {row['id'] for row in subjects}
    registered = {row['id']: row for row in registry['objects']}
    cards = source_scene_sections(source)
    uses = {}
    for event in events:
        if not isinstance(event, dict):
            continue
        card = event.get('sourceCard')
        proof = event.get('sourceQuote')
        if (type(card) is not int or not 0 <= card < len(cards)
                or not source_quote_match(proof, mask_dialogue(cards[card]['text']))):
            continue
        for field in ('actor', 'target', 'recipient'):
            ident = event.get(field)
            if (field == 'target' and isinstance(ident, str) and ident in area_ids
                    and event.get('action') in AREA_TARGET_ACTIONS):
                continue
            if isinstance(ident, str) and ident not in present and ident != 'camera':
                role = ('recipient' if field == 'target' and ident == event.get('recipient') else field)
                uses.setdefault(ident, []).append((role, card, proof, event.get('actions') or []))

    def literal_match(row, matches):
        label = row['label']
        label_pattern = r'(?<![\w-])' + re.escape(label)
        for field, _, proof, _ in matches:
            if not _mentions_entity(proof, row):
                return False
            if not re.fullmatch(_LABELLED_CAST_NAME, label):
                continue
            # When a clause names several lettered performers, distinguish
            # the subject from its receiver rather than interpreting proximity.
            competitors = [obj for obj in registered.values() if obj['id'] != row['id']
                           and obj['kind'] == 'human' and _mentions_entity(proof, obj)]
            if not competitors:
                continue
            suffix = (r'(?:께서|은|는|이|가)' if field == 'actor'
                      else r'(?:에게|한테|께)' if field == 'recipient'
                      else r'(?:에게|한테|께|을|를)')
            if not re.search(label_pattern + suffix + r'(?![가-힣])', proof):
                return False
        return True

    proposals = {}
    unmatched = [ident for ident in uses if ident not in registered]
    for ident, matches in uses.items():
        roles = {field for field, _, _, _ in matches}
        if ident in registered:
            row = registered[ident]
            if row.get('required') and literal_match(row, matches):
                proposals[ident] = row
            continue
        if ident not in registry['candidateIds']:
            continue
        # Candidate actors require agent evidence. Merely being a target of a
        # camera, a gaze, or a movement cannot establish a new identity.
        if not roles <= {'actor', 'recipient'}:
            continue
        compatible = [row for row in registry['objects'] if row['kind'] in ('human', 'quadruped', 'bird')
                      and row.get('required') and row['id'] not in present and literal_match(row, matches)]
        if len(compatible) == 1:
            proposals[ident] = compatible[0]
            continue
        if (len(unmatched) != 1 or roles != {'actor'} or compatible or registry.get('fixedCast')
                or any(row['kind'] in ('human', 'quadruped', 'bird') for row in [*subjects, *registered.values()])
                or len({card for _, card, _, _ in matches}) < 2):
            continue
        human_actions = set(HUMAN_GESTURES + HEAD_ACTIONS + ARM_ACTIONS) & set(ACTIONS)
        if not any(isinstance(action, dict) and action.get('action') in human_actions
                   for _, _, _, actions in matches for action in actions):
            continue
        labels = set.intersection(*(set(re.findall(r'(?<![\w])([가-힣]{2,}?)(?:께서|은|는|이|가)(?=\s)',
                                                   proof)) for _, _, proof, _ in matches))
        labels = {label for label in labels
                  if not _mentions(label, include_unmodeled=True)
                  and not any(re.fullmatch(pattern, label, re.I) for pattern, _ in _QUADRUPED_PROFILES)
                  and not any(_declared_animals(f'{label} 1마리'))}
        if len(labels) == 1:
            proposals[ident] = {'id': ident, 'kind': 'human', 'label': next(iter(labels)),
                                'role': ('person', 1), 'required': True, 'source': 'prompt',
                                'assetIds': []}

    aliases, changes = {}, []
    for ident, matches in uses.items():
        row = proposals.get(ident)
        if row is None or sum(p['id'] == row['id'] for p in proposals.values()) != 1:
            changes.append({'objectId': ident, 'reason': 'event_identity_unresolved',
                            'sourceCards': sorted({card for _, card, _, _ in matches})})
            continue
        target = row['id']
        if target not in registered:
            registry['objects'].append(row)
            registry['candidateIds'] = [key for key in registry['candidateIds'] if key != target]
        subjects.append({key: row[key] for key in ('id', 'kind', 'label')})
        aliases[ident] = target
        changes.append({'objectId': ident, 'resolvedId': target, 'reason': 'source_backed_event_identity',
                        'sourceQuotes': list(dict.fromkeys(proof for _, _, proof, _ in matches))})

    def bind(value):
        if isinstance(value, dict):
            state_fact = 'entity' in value and 'property' in value
            for key, item in value.items():
                if isinstance(item, str) and (key in OBJECT_REFERENCE_FIELDS or key in ('actor', 'recipient', 'entity')
                        or key == 'value' and state_fact and value['property'] in
                        ('owner', 'location', 'support', 'target', 'facing', 'gaze')):
                    value[key] = aliases.get(item, item)
                elif key in OBJECT_REFERENCE_LISTS and isinstance(item, list) and all(isinstance(v, str) for v in item):
                    value[key] = list(dict.fromkeys(aliases.get(v, v) for v in item))
                else:
                    bind(item)
        elif isinstance(value, list):
            for item in value:
                bind(item)

    if aliases:
        bind(direction)
    return changes


def recover_registered_objects(value, registry, source, *, diagnostics=None):
    """Normalize before the recovery gate; restore only source-backed passive scenery.

    This is not an object/actor generator. Interactive omissions, authored spatial
    constraints and uncertain identities remain errors at the unchanged gate.
    """
    from .common_scene_adapter import _named_axes
    from .canonical_scene import normalize_scene
    from ..layout.prop_layout import PROFILES
    from ..resources.scene_props import scene_environment_type
    from .scene_intent import source_scene_sections
    from ..scenario.contract import scene_directive
    from ..previs.previs_diagnostics import record_recovery_decision
    # Recover mirrored item/actor commands before overlay normalization copies
    # a root position over the matching actor-side evidence.
    from .scene_relations import repair_manipulation_roles
    paired,changes=repair_manipulation_roles(value,source,diagnostics=diagnostics)
    named,named_changes=_named_axes(paired)
    changes.extend(named_changes)
    result,normalized=normalize_scene(named,request=source)
    changes.extend(normalized)
    rows=result.get('subjects',[])
    if not isinstance(rows,list) or not rows or any(not isinstance(s,dict) for s in rows):
        return result,changes
    ids={s.get('id') for s in rows}
    known={r['id']:r for r in registry['objects']}
    # Existing placement requires a registered, valid actor basis; never invent
    # a performer or geometry to manufacture that basis.
    if not any(s.get('id') in known and known[s['id']]['kind']==s.get('kind')=='human'
               and isinstance(s.get('position'),list) and len(s['position'])==3 for s in rows):
        record_recovery_decision(diagnostics,{'phase':'passive_environment','status':'skipped','reason':'registered_actor_basis_missing'})
        return result,changes
    visual=_visual_inventory_source(_registry_source(source))
    for entry in registry['objects']:
        ident,role=entry['id'],entry.get('role')
        if ident in ids:continue
        def recovery_decision(status,reason,**details):
            record_recovery_decision(diagnostics,{'phase':'passive_environment','objectId':ident,
                'label':entry['label'],'status':status,'reason':reason,**details})
        eligibility={'required':bool(entry.get('required')),'promptIdentity':entry.get('source')=='prompt',
            'propKind':entry['kind']=='prop','existingProfile':isinstance(role,str) and role in PROFILES,
            'passiveEnvironmentType':scene_environment_type(entry['label']) in ('window','wall','door')}
        if not all(eligibility.values()):
            recovery_decision('skipped','environment_not_eligible',checks=eligibility)
            continue
        facts=[r for r in result.get('requirements',[]) if isinstance(r,dict) and ident in r.get('subjects',[])]
        evidence=[r['sourceQuote'] for r in facts if r.get('kind')=='setting'
            and isinstance(r.get('sourceQuote'),str) and r['sourceQuote'].strip()
            and r['sourceQuote'] in visual and entry['label'] in r['sourceQuote']]
        # Inspect the source sentence as well as AI links: a response may omit
        # both the object and its interaction. Such an omission is not scenery.
        lines=[line for line in re.split(r'(?<=[.!?])\s+|\n',visual) if entry['label'] in line]
        if not facts:
            # The original passive description is sufficient evidence. Do not
            # require the model to duplicate it in a setting requirement or
            # manufacture a new requirement when none was authored.
            evidence=[line.strip() for line in lines if line.strip()]
        interaction=r'연다|열(?:어|고|면|며|었)|닫|만지|잡|쥐|두드|넘어|통과|뛰어|부수|깨뜨|붙이|밀어|민다|당기|다가|접근|\b(?:open|close|touch|grab|push|pull|break|climb|jump|approach|pass)(?:s|es|ed|ing)?\b'
        # Pronoun-only following sentences may carry the omitted interaction.
        # Conservatively inspect the source card's action context; do not guess
        # which noun a pronoun refers to or treat omitted AI actions as evidence.
        sections=source_scene_sections(source)
        contexts=[s['text'] for s in sections if entry['label'] in s['text']] if sections else [visual]
        action_context=[]
        for context in contexts:
            in_action=True
            for line in _visual_inventory_source(context).splitlines():
                directive=scene_directive(line.strip())
                if directive:in_action=directive[0]=='action'
                if in_action:action_context.append(line)
        noun=re.escape(entry['label'])
        passive=(noun+r'\s*(?:을|를)\s*(?:바라|쳐다|응시)|'
            +noun+r'\s*(?:을|를)?\s*통해.{0,45}(?:햇살|햇빛|햇볕|빛|풍경|전경|바람)|'
            +noun+r'\s*(?:으로|로).{0,35}(?:햇살|햇빛|햇볕|빛)|'
            +noun+r'\s*(?:이|가|은|는)\s*(?:있|보이)|'
            +r'\b(?:look\w*|gaze\w*|stare\w*)\s+(?:at|towards?)\s+(?:the\s+|a\s+)?'+noun+r'\b|'
            +r'\b(?:light|sunlight)\b.{0,35}\bthrough\s+(?:the\s+|a\s+)?'+noun+r'\b')
        # Explicit dimensions/coordinates/placement cannot be replaced by a
        # generic background layout, even when no AI evidence field quoted them.
        spatial=r'좌표|\[[^\]]*\d|\b\d+(?:\.\d+)?\s*(?:m\b|cm\b|미터|센티)|왼쪽|오른쪽|앞쪽|뒤쪽|앞에|뒤에|옆에|위에|아래에|사이에|\b(?:left|right|behind|above|below|beside|between)\b|\bin\s+front\s+of\b'
        source_checks={'literalEvidence':bool(evidence),'literalObjectSentence':bool(lines),
            'settingRequirementsOnly':not any(r.get('kind')!='setting' for r in facts),
            'noSourceInteraction':not any(re.search(interaction,line,re.I) for line in action_context),
            'passiveSourceOnly':not any(not re.search(passive,line,re.I) or re.search(interaction,line,re.I) for line in lines),
            'noAuthoredSpatialConstraint':not any(re.search(spatial,line,re.I) for line in lines)}
        if not all(source_checks.values()):
            recovery_decision('skipped','passive_source_checks_failed',checks=source_checks,sourceEvidence=evidence,
                interactionsFound=[m[0] for line in action_context for m in re.finditer(interaction,line,re.I)],
                spatialConstraintsFound=[m[0] for line in lines for m in re.finditer(spatial,line,re.I)])
            continue
        actions=[a for b in result.get('beats',[]) if isinstance(b,dict)
                 for a in b.get('actions',[]) if isinstance(a,dict)]
        links=[*actions,*result.get('relations',[]),*result.get('initialOwnership',[])]
        blockers=[link for link in links if isinstance(link,dict) and ident in [link.get(k) for k in
                ('subject','target','owner','prop','parent','releaseTarget')]]
        if blockers:
            recovery_decision('skipped','referenced_by_action_or_relation',blockingReferences=blockers)
            continue
        if any(s.get('kind')=='prop' and _registry_role(s)==role for s in rows):
            recovery_decision('skipped','existing_identity_or_alias_unresolved')
            continue  # Aliasing or multiple identities needs the normal binder.
        projection={'subjects':deepcopy(rows),'tracks':[],
                    'scenes':[{'camera':(result.get('beats') or [{}])[0].get('camera',{})}]}
        populated,report=merge_requested_props(entry['label'],projection)
        additions=[s for s in populated['subjects'] if s['id'] not in ids and _registry_role(s)==role]
        if len(additions)!=1:
            recovery_decision('skipped','existing_layout_did_not_create_unique_prop',additionCount=len(additions));continue
        added=additions[0];added['id']=ident
        rows.append(added);ids.add(ident)
        changes.append({'path':'subjects','objectId':ident,'after':deepcopy(added),
            'sourceQuote':evidence[0],'reason':'source_backed_passive_environment_recovery',
            'status':'approximated','placementPolicy':'existing_prop_layout',
            'semanticStatus':'unverified','inventedActions':0})
        recovery_decision('applied','source_backed_passive_environment_recovery',sourceEvidence=evidence,
            result={'id':ident,'position':added['position'],'size':added['size']},semanticStatus='unverified')
    return result,changes


def verify_execution_registry(execution, registry, *, warning_only=False):
    """Normalization and recovery cannot silently discard fixed identities."""
    from .scene_contract import SceneValidationError
    known = {row['id']:row.get('kind') for row in execution.get('subjects', [])}
    issues = [{'path':'subjects','message':'fixed object missing or type changed during execution preparation','objectId':row['id']}
              for row in registry['objects'] if (row['required'] and row['id'] not in known)
              or row['id'] in known and known[row['id']] != row['kind']]
    if issues and not warning_only:raise SceneValidationError(issues)
    return {'status':'warning' if issues else 'validated','issues':issues}


def extract_prompt_hints(text):
    """Collect literal evidence as hints; do not treat regex matches as verified relations."""
    text = str(text or '')
    sentences = [part.strip() for part in re.split(r'[\n.!?]+', text) if part.strip()]
    groups = {
        'environments': re.compile(r'교실|학교|거리|도로|무대|공연장|공원|사무실|집 안|실내|실외|바닷가|classroom|stage|street|outdoor|indoor', re.I),
        'relativePositions': re.compile(r'왼쪽|오른쪽|가운데|중앙|옆|뒤쪽|앞쪽|앞에|뒤에|사이|위에|아래|left|right|behind|between|in front', re.I),
        'preservation': re.compile(r'유지|고정|변하지|변경하지|동일하게|keep|preserve|remain|fixed', re.I),
        'actionTargets': re.compile(r'에게|한테|향해|대상으로|toward|towards| to ', re.I),
        'cameraTransitions': re.compile(r'카메라|컷\s*전환|촬영|샷|camera|shot|cut|zoom', re.I),
        'prohibitions': re.compile(r'하지\s*않|않(?:는다|고|도록)|없이|아닌|금지|하지\s*마|제외|no\s+|without|do not', re.I),
    }
    hints = {'people': [{'type': kind, 'number': number} for kind, number in extract_requested_people(text)],
             'objects': [{'type': key, 'text': word} for key, word in _mentions(text)]}
    from ..scenario.contract import scene_directive

    directives = [(sentence, scene_directive(re.sub(r'^[-*]\s+', '', sentence))) for sentence in sentences]
    for key, pattern in groups.items():
        hints[key] = list(dict.fromkeys(
            sentence[:500] for sentence, directive in directives if pattern.search(sentence)
            and (key not in ('relativePositions', 'actionTargets') or not directive or directive[0] != 'camera')
        ))[:20]
    return hints


def merge_requested_props(text, design):
    result = deepcopy(design)
    subjects = result.get('subjects', [])
    ids = {s.get('id') for s in subjects}
    represented = {key for key, (_, parts) in CATALOG.items()
                   if any(s.get('kind') == 'prop' and scene_prop_parts(s.get('label')) == parts for s in subjects)}
    added, skipped = [], []
    requested_people = extract_requested_people(text)
    people = [s for s in subjects if s.get('kind') == 'human']
    known = {_known_person(s) for s in people} - {None}
    unknown_count = sum(_known_person(s) is None for s in people)
    missing = [person for person in requested_people if person not in known]
    # Unlabeled actors cannot be assigned an identity safely. Only fill the
    # proven count deficit, without guessing which requested person is missing.
    if unknown_count:
        deficit = max(0, len(missing) - unknown_count)
        missing = [('person', index + 1) for index in range(deficit)]
    for category, number in missing:
        if len(subjects) >= 24:
            skipped.append({'type': 'person', 'label': f'{category} {number}', 'reason': 'subject_limit'})
            continue
        ident = f'requested_{category}_{number}'
        suffix = 2
        while ident in ids:
            ident = f'requested_{category}_{number}_{suffix}'
            suffix += 1
        x = max((s.get('position', [0])[0] for s in people), default=-1.5) + 1.5
        subjects.append({'id': ident, 'label': f'{category} {number}', 'kind': 'human', 'shape': 'sphere',
                         'color': [.5, .5, .5], 'size': [1, 1, 1], 'position': [x, 0, 0], 'yaw': 0})
        people.append(subjects[-1])
        ids.add(ident)
        added.append({'type': 'person', 'label': f'{category} {number}', 'id': ident})
    visual = _visual_inventory_source(text)
    mentions = _mentions(visual)
    # A visible window-side location supplies an architectural landmark even
    # when the source describes the location without naming the window itself.
    context = dict(_mentions(visual, include_context=True)).get('window')
    if (context in CONTEXT_OBJECT_NOUNS['window']
            and not any(key == 'window' for key, _ in mentions)
            and not re.search(r'창문\s*(?:이|가|은|는|을|를)?\s*(?:없|제외|제거|생략)'
                              r'|(?:no|without)(?:\s+a|\s+any)?\s+windows?\b', visual, re.I)
            and len(subjects) < 24):
        mentions.append(('window', CATALOG['window'][0][0]))
    for key, label in mentions:
        if key in represented:
            continue
        if len(subjects) >= 24:
            skipped.append({'type': key, 'label': label, 'reason': 'subject_limit'})
            continue
        ident = 'requested_' + key
        suffix = 2
        while ident in ids:
            ident = 'requested_' + key + '_' + str(suffix)
            suffix += 1
        position, yaw = prop_position(key, len(added), result)
        size, color = default_prop_spec(key)
        if key == 'stage':
            from ..layout.prop_layout import placement_basis
            basis=placement_basis(result)
            size[:2]=[min(20,max(size[0],basis['width'])),min(20,max(size[1],basis['depthSpan']))]
        subjects.append({'id': ident, 'label': label, 'kind': 'prop', 'shape': 'box',
                         'color': color, 'size': size, 'position': position, 'yaw': yaw})
        ids.add(ident)
        represented.add(key)
        added.append({'type': key, 'label': label, 'id': ident})
    environment = add_environment_backdrop(visual, result)
    geometry = []
    for subject in subjects:
        if subject.get('kind') != 'prop':
            continue
        parts = scene_prop_parts(subject.get('label'))
        geometry.append({'id':subject['id'], 'label':subject.get('label'),
                         'representation':'composite' if parts else 'primitive_fallback',
                         'partCount':len(parts) if parts else 1, 'size':subject.get('size'),
                         'position':subject.get('position')})
    return result, {'added': added, 'skipped': skipped, 'environmentAdded':environment,
                    'geometry':geometry}
