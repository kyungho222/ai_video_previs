"""Conservatively add explicitly requested catalog props missing from a scene."""
from copy import deepcopy
import re
from ai_video.video_higgsfield_jutsu.python_backend.previs.resources.scene_props import (
    CATALOG,
    scene_prop_parts,
)
from ai_video.video_higgsfield_jutsu.python_backend.previs.planning.prop_layout import (
    default_prop_spec,
    prop_position,
    add_environment_backdrop,
)

# Camera terms usually describe the viewpoint, rather than a physical prop.
EXCLUDED_ALIASES = {'camera', '카메라'}
NEGATION = re.compile(r'^(?:\s|[이가은는을를도와과,])*?(?:없(?:다|는|이|고|음|어)|빼|제외|제거|치우|놓지\s*않|두지\s*않|만들지\s*않)', re.I)


def _mentions(text):
    matches = []
    for key, (aliases, _) in CATALOG.items():
        for alias in aliases:
            if alias in EXCLUDED_ALIASES:
                continue
            if alias.isascii():
                pattern = r'(?<![a-z])' + re.escape(alias) + r's?(?![a-z])'
            elif len(alias) == 1:
                pattern = r'(?<![가-힣])' + re.escape(alias) + r'(?=이|가|을|를|은|는|과|와|도|에|으로|의|[\s,.!?]|$)'
            else:
                pattern = re.escape(alias)
            for match in re.finditer(pattern, text, re.I):
                if alias=='자료' and not re.search(r'손|들고|들어|든\s*자료|종이|펜|읽|자료를\s*(?:살|검토|가리)|자료의\s*특정',text[max(0,match.start()-35):match.end()+40]):
                    continue  # Information/reference data alone is not a paper prop.
                matches.append((match.start(), match.end(), key, match.group()))
    selected = []
    for start, end, key, word in sorted(matches, key=lambda m: (m[0], -(m[1] - m[0]))):
        if any(start < old[1] and end > old[0] for old in selected):
            continue
        selected.append((start, end, key, word))
    # The last explicit mention is used for revisions; ambiguous negative phrases are ignored.
    result = {}
    for start, end, key, word in selected:
        prefix = text[max(0,start-24):start]
        negated_prefix = re.search(r'\b(?:without|no|not|exclude|remove)\s+(?:a\s+|an\s+|the\s+)?$|없는\s*$', prefix, re.I)
        result[key] = None if negated_prefix or NEGATION.match(text[end:end + 35]) else word
    return [(key, word) for key, word in result.items() if word]


PERSON_TYPES = {'남성': 'male', '남자': 'male', '여성': 'female', '여자': 'female',
                'man': 'male', 'men': 'male', 'woman': 'female', 'women': 'female'}
PERSON_PATTERN = re.compile(r'(?<![가-힣A-Za-z])(남성|남자|여성|여자|women|woman|men|man)(?![가-힣A-Za-z])(?:\s*(\d+)\s*(명|인)?)?', re.I)


def extract_requested_people(text):
    """Deduplicate explicit numbered identities and explicit gender counts."""
    result = []
    for match in PERSON_PATTERN.finditer(str(text or '')):
        category = PERSON_TYPES[match.group(1).lower()]
        number = int(match.group(2) or 1)
        if not 1 <= number <= 24 or NEGATION.match(str(text)[match.end():match.end()+35]):
            continue
        indices = range(1, number + 1) if match.group(3) else [number]
        for index in indices:
            entry = (category, index)
            if entry not in result:
                result.append(entry)
    return result


def _known_person(subject):
    text = str(subject.get('id', '')) + ' ' + str(subject.get('label', ''))
    match = re.search(r'(female|woman|women|여성|여자|male|man|men|남성|남자)[_\s-]*(\d+)', text, re.I)
    if not match:
        return None
    category = PERSON_TYPES.get(match.group(1).lower(), match.group(1).lower())
    if category not in ('male', 'female'):
        return None
    return category, int(match.group(2))


def extract_prompt_hints(text):
    """Collect literal evidence as hints; do not treat regex matches as verified relations."""
    text = str(text or '')
    sentences = [part.strip() for part in re.split(r'[\n.!?]+', text) if part.strip()]
    groups = {
        'environments': re.compile(r'교실|학교|거리|도로|무대|공연장|공원|사무실|집 안|실내|실외|바닷가|\b(?:classroom|stage|street|outdoor|indoor|studio)\b', re.I),
        'relativePositions': re.compile(r'왼쪽|오른쪽|가운데|중앙|옆|뒤쪽|앞쪽|앞에|뒤에|사이|위에|아래|\b(?:left|right|behind|between|in front)\b', re.I),
        'preservation': re.compile(r'유지|고정|변하지|변경하지|동일하게|\b(?:keep|preserve|remain|fixed)\b', re.I),
        'actionTargets': re.compile(r'에게|한테|향해|대상으로|toward|towards| to ', re.I),
        'cameraTransitions': re.compile(r'카메라|컷\s*전환|촬영|샷|\b(?:camera|shot|cut|zoom)\b', re.I),
        'sounds': re.compile(r'음악|음성|대사|노래|효과음|내레이션|소리|\b(?:music|voice|dialogue|singing|sound|narration)\b', re.I),
        'initialStates': re.compile(r'이미|처음부터|앉(?:은|아\s*있)|들고\s*있|탄\s*채|\b(?:initially|already|seated|holding)\b', re.I),
        'prohibitions': re.compile(r'하지\s*않|않(?:는다|고|도록)|없이|아닌|금지|하지\s*마|제외|no\s+|without|do not', re.I),
    }
    hints = {'people': [{'type': kind, 'number': number} for kind, number in extract_requested_people(text)],
             'objects': [{'type': key, 'text': word} for key, word in _mentions(text)]}
    for key, pattern in groups.items():
        hints[key] = list(dict.fromkeys(sentence[:500] for sentence in sentences if pattern.search(sentence)))[:20]
    return hints


def compact_prompt_hints(hints):
    """Evidence is advisory and serialized once; never replace the original request."""
    evidence, groups, excluded = [], {}, []
    # Broad extraction remains visible for diagnosis. Only literal, narrowly
    # scoped evidence is sent to the model; narrative idioms are not facts.
    guards = {
        'sounds': re.compile(r'음악|음성|대사|효과음|내레이션|반주|비트|\b(?:music|voice|dialogue|sound|narration|beat)\b', re.I),
        'prohibitions': re.compile(r'금지|하지\s*마|(?:하지|생성하지|변경하지|움직이지)\s*(?:않|말)|제외해|제거해|\b(?:do\s+not|must\s+not|never|prohibit)\b', re.I),
        'relativePositions': re.compile(r'왼쪽|오른쪽|가운데|중앙|뒤쪽|앞쪽|앞에|뒤에|위에|아래|(?:배치|위치|서\s*있|앉).{0,20}사이|사이에.{0,20}(?:서|앉|놓|배치)|\b(?:left|right|behind|in front)\b', re.I),
        'actionTargets': re.compile(r'(?:에게|한테|향해).{0,30}(?:가리|건네|던지|말|뻗|다가|움직)|\b(?:point|give|throw|reach|move)\b.{0,30}\b(?:to|towards?)\b', re.I),
    }
    for key, rows in hints.items():
        if key in ('people','objects'):
            continue
        indices = []
        for text in rows:
            if key in guards and not guards[key].search(text):
                excluded.append({'group': key, 'reason': 'insufficient_literal_evidence'})
                continue
            if text not in evidence:
                evidence.append(text)
            indices.append(evidence.index(text))
        if indices:
            groups[key] = indices
    return {'authority':'unverified_source_candidates', 'people':hints.get('people', []),
            'objects':hints.get('objects', []), 'evidence':evidence, 'groups':groups,
            'excludedHintCount':len(excluded)}


def requested_prop_counts(text):
    """Only explicit adjacent integer counts; no inferred owners or distributive guesses."""
    source=str(text or '')
    result={}
    for key, word in _mentions(source):
        count=1
        for alias in CATALOG[key][0]:
            if alias in EXCLUDED_ALIASES:continue
            token=re.escape(alias)
            pattern=(r'(?<![A-Za-z0-9])([0-9]+)\s+'+token+r's?(?![A-Za-z])'
                     if alias.isascii() else token+r'\s*([0-9]+)\s*(?:개|장|대|켤레)(?=[을를이가은는와과도에\s,.!?]|$)')
            for match in re.finditer(pattern,source,re.I):
                digits=match.group(1)
                if len(digits)>6:
                    continue  # Unbounded quantities are not reliable implementation hints.
                number=int(digits)
                if number>=1:
                    count=number
        result[key]=count
    return result


def merge_requested_props(text, design):
    result = deepcopy(design)
    subjects = result.get('subjects', [])
    ids = {s.get('id') for s in subjects}
    represented = {key:sum(s.get('kind')=='prop' and scene_prop_parts(s.get('label'))==parts for s in subjects)
                   for key, (_,parts) in CATALOG.items()}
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
    counts=requested_prop_counts(text)
    # Distributive ownership is evidence of separate portable props, not a shared set item.
    distributed=set()
    for key,label in _mentions(str(text or '')):
        if max(default_prop_spec(key)[0])>.5:continue
        if any(re.search(r'(?:각자(?:의)?|각각|\beach\b).{0,18}'+re.escape(alias),str(text),re.I) for alias in CATALOG[key][0]):
            counts[key]=max(counts.get(key,1),len(people));distributed.add(key)
    missing_props=[(key,label) for key,label in _mentions(str(text or ''))
                   for _ in range(min(25,max(0,counts.get(key,1)-represented.get(key,0))))]
    for key, label in missing_props:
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
        subjects.append({'id': ident, 'label': label, 'kind': 'prop', 'shape': 'box',
                         'color': color, 'size': size, 'position': position, 'yaw': yaw})
        ids.add(ident)
        represented[key]=represented.get(key,0)+1
        added.append({'type': key, 'label': label, 'id': ident})
    environment = add_environment_backdrop(text, result)
    initial_states=restore_initial_actor_states(text,result,distributed=distributed)
    geometry = []
    for subject in subjects:
        if subject.get('kind') != 'prop':
            continue
        parts = scene_prop_parts(subject.get('label'))
        geometry.append({'id':subject['id'], 'label':subject.get('label'),
                         'representation':'composite' if parts else 'primitive_fallback',
                         'partCount':len(parts) if parts else 1, 'size':subject.get('size'),
                         'position':subject.get('position')})
    return result, {'added': added, 'skipped': skipped, 'requestedCounts':counts, 'environmentAdded':environment,
                    'initialStates':initial_states,
                    'geometry':geometry}


def restore_initial_actor_states(text, design, *, distributed=()):
    """Explicit initial seating/holding only; leave roots and user action order intact."""
    report={'changes':[],'relations':[],'deferredExpressions':[],'aiCalls':0,'executionConfirmed':False}
    actors=[s for s in design['subjects'] if s['kind']=='human']
    duration=max((s['end'] for s in design.get('scenes',[]) if isinstance(s,dict) and type(s.get('end')) in (int,float)),default=0)
    # Later scene instructions do not redefine the first state.
    opening=re.split(r'(?m)^\s*(?:#{1,4}\s*)?(?:2|２)\s*[.．]',str(text or ''))[0]
    sentences=[s for s in re.split(r'[\n.!?]+',opening) if s.strip()]
    def identifies(actor,sentence):
        names=[actor.get('label',''),actor['id']]
        label=' '.join(names)
        if re.search(r'female|woman|여성|여자',label,re.I):names+=['여성','여자']
        elif re.search(r'\bmale\b|\bman\b|남성|남자',label,re.I):names+=['남성','남자']
        return any(len(name)>1 and name in sentence for name in names)
    for actor in actors:
        states=[s for s in sentences if identifies(actor,s) or re.search(r'남녀|두\s*사람|모두|각자|나란히|\bboth\b|\beach\b',s,re.I)]
        seated=next((s for s in states if re.search(r'앉아\s*있|앉은|나란히\s*앉아|착석\s*상태|\bseated\b|already sitting',s,re.I)
                     and not re.search(r'일어나|앉지|앉아.*아니|서\s*있|걷다가|이후|나중',s)),None)
        root_actions=[t for t in design.get('tracks',[]) if t.get('subject')==actor['id'] and t.get('start',0)<=1e-6 and t.get('action') in ('sit','walk','run','move','jump','fall','lie_down')]
        if seated and not root_actions and duration>0:
            end=min((t['start'] for t in design.get('tracks',[]) if t.get('subject')==actor['id'] and t.get('start',0)>0 and t.get('action') in ('walk','run','move','jump','fall','sit','lie_down')),default=duration)
            design.setdefault('tracks',[]).append(dict(subject=actor['id'],action='sit',start=0,end=end,
                position=actor['position'][:],yaw=actor['yaw'],target=None,initialPosture=True,channel='posture'))
            report['changes'].append({'objectId':actor['id'],'state':'initial_seated','evidence':seated,'representation':'approximate_posture'})
        for prop in design['subjects']:
            if prop['kind']!='prop':continue
            parts=scene_prop_parts(prop.get('label'))
            aliases=next((aliases for aliases,geometry in CATALOG.values() if parts and geometry==parts),())
            for sentence in states:
                for alias in aliases:
                    match=re.search(re.escape(alias)+r'\s*(뒤에|앞에|\s+behind|\s+in front)',sentence,re.I)
                    if not match or re.match(r'\s*(?:앉지|있지|서지|놓지)',sentence[match.end():]):continue
                    relation=dict(subject=actor['id'],target=prop['id'],kind='behind' if re.search(r'뒤|behind',match[1],re.I) else 'in_front_of',
                                  scope='initial',referenceFrame='object',evidence=sentence)
                    if relation not in report['relations']:report['relations'].append(relation)
                    break
    for key in distributed:
        props=[s for s in design['subjects'] if s['kind']=='prop' and scene_prop_parts(s.get('label'))==CATALOG[key][1]]
        unowned=[s for s in props if not s.get('heldBy')]
        owners={s.get('heldBy') for s in props}
        for actor in actors:
            if actor['id'] in owners or not unowned:continue
            if not re.search(r'각자.{0,20}(?:손|들|든|hold|자료)',str(text),re.I):continue
            prop=unowned.pop(0);prop.update(heldBy=actor['id'],heldHand='both')
            report['changes'].append({'objectId':prop['id'],'state':'initial_held','owner':actor['id'],'reason':'explicit_distributive_ownership'})
    for prop in design['subjects']:
        if prop['kind']!='prop' or prop.get('heldBy'):continue
        parts=scene_prop_parts(prop.get('label'))
        key=next((key for key,(_,geometry) in CATALOG.items() if geometry==parts),None)
        if not key or max(default_prop_spec(key)[0])>.5:continue
        for sentence in sentences:
            if not any(alias in sentence for alias in CATALOG[key][0]) or not re.search(r'들고\s*있|소지|손에|\bholding\b',sentence,re.I):continue
            owners=[actor for actor in actors if identifies(actor,sentence)]
            if len(owners)==1:
                prop.update(heldBy=owners[0]['id'],heldHand='R')
                report['changes'].append({'objectId':prop['id'],'state':'initial_held','owner':owners[0]['id'],'evidence':sentence})
            else:
                report['deferredExpressions'].append({'objectId':prop['id'],'instruction':sentence,
                    'representation':'unresolved_initial_owner','status':'deferred_to_video_model','executionConfirmed':False})
    inferred={r['objectId'] for r in report['changes'] if r['state']=='initial_held'}
    for actor in actors:
        held=[s for s in design['subjects'] if s.get('heldBy')==actor['id']]
        # Allocation has one owner, after semantic/distributive/named ownership
        # is complete. Declaring a holding relation does not imply two hands.
        pending=[];occupied=set()
        for prop in sorted(held,key=lambda s:s['id']):
            if prop['id'] in inferred:prop.pop('heldHand',None)
            hand=prop.get('heldHand')
            if hand not in ('L','R','both'):
                aliases=[prop.get('label',''),prop['id']]
                parts=scene_prop_parts(prop.get('label'))
                aliases+=list(next((words for words,geometry in CATALOG.values() if parts and geometry==parts),()))
                evidence=[s for s in sentences if identifies(actor,s) and any(alias and alias in s for alias in aliases)]
                hand_cues={h for s in evidence for pattern,h in (
                    (r'왼손|left\s+hand','L'),(r'오른손|right\s+hand','R'),(r'양손|두\s*손|both\s+hands','both')) if re.search(pattern,s,re.I)}
                if len(hand_cues)==1:hand=prop['heldHand']=next(iter(hand_cues))
            if hand in ('L','R','both'):occupied.update(('L','R') if hand=='both' else (hand,))
            else:pending.append(prop)
        for prop in pending:
            free=[h for h in ('L','R') if h not in occupied]
            if not free:
                report['deferredExpressions'].append({'objectId':prop['id'],'objects':[actor['id'],prop['id']],
                    'instruction':'Preserve prop ownership; explicit hand assignments leave no independent free hand.',
                    'representation':'unresolved_hand_capacity','status':'deferred_to_video_model','executionConfirmed':False})
                continue
            hand='both' if len(held)==1 and len(free)==2 else free[0]
            prop['heldHand']=hand;occupied.update(('L','R') if hand=='both' else (hand,))
            report['changes'].append({'objectId':prop['id'],'state':'initial_hand_allocation',
                'owner':actor['id'],'hand':hand,'reason':'common_free_hand_allocation'})
    return report
