"""One authored performance sequence, compiled to action and camera together."""
from copy import deepcopy
import math
import re
from .contract_validation import contract_issues

from .scene_contract import SCENE_SCHEMA, CAMERA, SceneValidationError, obj, array, validate_scene, action_channel
from .resources.scene_props import is_display_prop


_action = deepcopy(SCENE_SCHEMA['properties']['tracks']['items'])
_action['properties'].pop('sourceBeat', None)
_action['properties'].pop('channel', None)
_action['properties'].pop('initialPosture', None)
_action['properties'].pop('releaseTarget', None)
for _key in ('start', 'end'):
    del _action['properties'][_key]
    _action['required'].remove(_key)
_action['properties']['role'] = {'type': 'string', 'enum': ['performer', 'speaker', 'observer']}
_action['required'].append('role')
_camera = deepcopy(CAMERA)
_camera['properties'].pop('directionPolicy', None)
_camera['properties'].pop('interior', None)
del _camera['properties']['focus']
_camera['properties']['scope'] = {'type': 'string', 'enum': ['performers', 'all']}
_camera['required'] = [k for k in _camera['properties'] if k != 'transition']
_camera['properties']['directionEvidence'] = {'type': ['string', 'null']}
# Explicit filming subjects are independent of action.target. Null/missing keeps legacy derivation.
_camera['properties']['focus'] = {**deepcopy(CAMERA['properties']['focus']), 'type':['array','null']}
DIRECTION_SCHEMA = obj({
    'description': {'type': 'string'},
    'subjects': deepcopy(SCENE_SCHEMA['properties']['subjects']),
    'background': deepcopy(SCENE_SCHEMA['properties']['background']),
    'beats': {**array(obj({
        'card': {'type': 'integer', 'minimum': 0},
        'purpose': {'type': 'string', 'enum': ['performance', 'introduction', 'wait']},
        'intent': {'type': 'string'},
        'weight': {'type': 'number', 'minimum': .001, 'maximum': 100},
        'seconds': {'type': ['number', 'null'], 'minimum': 1 / 24},
        'actions': {**array(_action), 'minItems': 1, 'maxItems': 24},
        'camera': _camera,
    })), 'minItems': 1, 'maxItems': 40},
})


# Separate relative spatial relationships from subject geometry and animation.
DIRECTION_SCHEMA['properties']['relations'] = {**array(obj({
    'subject': {'type': 'string'}, 'target': {'type': 'string'},
    'kind': {'type': 'string', 'enum': ['left_of', 'right_of', 'behind', 'in_front_of', 'supported_by', 'inside', 'attached_to', 'moves_with', 'rides_with', 'unsupported']},
    'scope': {'type': 'string', 'enum': ['initial', 'entire']},
    'evidence': {'type': 'string'},
})), 'maxItems': 48}

# Optional in legacy snapshots, required in strict new responses.
DIRECTION_SCHEMA['properties']['relations']['items']['properties']['referenceFrame'] = {
    'type': 'string', 'enum': ['screen', 'world', 'object']}
DIRECTION_SCHEMA['properties']['requirements'] = array(obj({
    'id': {'type': 'string'}, 'kind': {'type': 'string', 'enum': ['camera', 'action', 'setting', 'appearance', 'dialogue']},
    'sourceQuote': {'type': 'string'}, 'beats': array({'type': 'integer', 'minimum': 0}),
}))
DIRECTION_SCHEMA['properties']['requirements']['items']['properties'].update({
    'value': {'type': ['string', 'null']}, 'subjects': array({'type': 'string'}),
})
DIRECTION_SCHEMA['properties']['beats']['items']['properties']['timingEvidence'] = {'type': ['string', 'null']}
DIRECTION_SCHEMA['properties']['initialOwnership']=deepcopy(SCENE_SCHEMA['properties']['initialOwnership'])
DIRECTION_SCHEMA['properties']['subjects']['items']['properties'].pop('geometryLocked',None)
DIRECTION_SCHEMA['properties']['subjects']['items']['properties']['sizeMode']={'type':['string','null'],'enum':[None,'scale','dimensions']}
DIRECTION_SCHEMA['properties']['relations']['items']['properties']['distance']={'type':['number','null'],'minimum':0}
DIRECTION_SCHEMA['properties']['relations']['items']['properties']['kind']['enum'].append('distance')


def direction_wire_schema():
    result = deepcopy(DIRECTION_SCHEMA)
    def require_all(schema):
        if schema.get('type') == 'object':
            schema['required'] = list(schema['properties'])
            for child in schema['properties'].values():
                require_all(child)
        elif schema.get('type') == 'array':
            require_all(schema['items'])
    require_all(result)
    return result


def sequential_grasp_actions(beat):
    """A reach followed by acquisition uses one hand sequentially, not two overlays."""
    groups={}
    for index,action in enumerate(beat.get('actions', [])):
        if isinstance(action,dict) and action_channel(action.get('action'),action.get('bodyPart'))=='gesture':
            key=(action.get('subject'),action.get('hand') or 'right',action.get('target'))
            groups.setdefault(key,[]).append(index)
    actions=beat.get('actions',[])
    return {i:(slot,len(indices)) for key,indices in groups.items()
            if key[2] and [actions[i].get('action') for i in indices]==['reach','hold']
            for slot,i in enumerate(indices)}


def sequential_root_actors(beat):
    intent = beat.get('intent', '')
    if not isinstance(intent, str) or re.search(r'simultaneously|at the same time|동시에', intent, re.I):
        return set()
    if not re.search(r'\b(?:then|after|before)\b|and\s+(?:leans?|crouches?|sits?|kneels?|bends?)\b|이후|고 나서|나온 뒤|한 뒤', intent, re.I):
        return set()
    counts = {}
    for action in beat.get('actions', []):
        if isinstance(action, dict) and action_channel(action.get('action'),action.get('bodyPart')) in ('movement','posture'):
            actor = action.get('subject')
            if isinstance(actor, str):
                counts[actor] = counts.get(actor, 0) + 1
    return {actor for actor, count in counts.items() if count > 1}


def compile_direction(value, duration, titles=(), *, adjustments=None):
    """Validate one direction; derive synchronous intervals and focus in Python.

    Explicit seconds are reserved first. Remaining beats share the remaining
    duration by weight. There is no automatically inserted preparation interval.
    """
    issues = []

    def fail(path, message):
        issues.append({'path': path, 'message': message})

    def finite(v):
        return type(v) in (int, float) and math.isfinite(v)

    issues.extend(contract_issues(value, DIRECTION_SCHEMA))
    if not isinstance(value, dict):
        raise SceneValidationError(issues)
    subjects = value.get('subjects') if isinstance(value.get('subjects'), list) else []
    ids = {s['id'] for s in subjects if isinstance(s, dict) and isinstance(s.get('id'), str)}
    beats = value.get('beats') if isinstance(value.get('beats'), list) else []
    cards = []
    for index, beat in enumerate(beats):
        if not isinstance(beat, dict):
            continue
        path = f'beats[{index}]'
        card = beat.get('card')
        if type(card) is int:
            cards.append(card)
        if not isinstance(beat.get('intent'), str) or not beat['intent'].strip():
            fail(path + '.intent', 'nonempty intent required')
        camera = beat.get('camera')
        focus = camera.get('focus') if isinstance(camera,dict) else None
        if isinstance(focus,list):
            if any(isinstance(ident,str) and ident not in ids for ident in focus):
                fail(path + '.camera.focus', 'unknown camera subject; focus must reference scene object IDs')
            if all(isinstance(ident,str) for ident in focus) and len(set(focus))!=len(focus):
                fail(path + '.camera.focus', 'camera subjects must be unique')
        actors = set()
        actor_roots = {}
        sequential = sequential_root_actors(beat)
        actions = beat.get('actions') if isinstance(beat.get('actions'), list) else []
        for row, action in enumerate(actions):
            if not isinstance(action, dict):
                continue
            p = f'{path}.actions[{row}]'
            actor, target = action.get('subject'), action.get('target')
            if isinstance(actor, str):
                if actor not in ids:
                    fail(p + '.subject', 'unknown subject: ' + actor)
                channel = action_channel(action.get('action'),action.get('bodyPart'))
                root = (action.get('position'), action.get('yaw'))
                ordered_root = actor in sequential and channel in ('movement', 'posture')
                if channel=='gaze':
                    pass  # Head yaw is not a root heading or translation command.
                elif actor in actor_roots and root != actor_roots[actor] and not ordered_root:
                    fail(p + '.position', 'simultaneous channels require the same root position and yaw')
                else:
                    actor_roots[actor] = root
                if (actor, channel) in actors and not ordered_root and row not in sequential_grasp_actions(beat):
                    fail(p + '.subject', 'overlapping actions in the same channel are unsupported')
                if not ordered_root and channel in ('movement', 'posture') and any((actor, x) in actors for x in ('movement', 'posture')):
                    fail(p + '.subject', 'simultaneous movement and posture changes are unsupported')
                actors.add((actor, channel))
            if isinstance(target, str) and target not in ids and target != 'camera':
                fail(p + '.target', 'unknown target: ' + target)
    if titles and (cards != sorted(cards) or set(cards) != set(range(len(titles)))):
        fail('beats', 'cover every scenario card in order; multiple beats per card are allowed')
    if not finite(duration) or duration <= 0:
        fail('duration', 'positive finite duration required')
    if issues:
        raise SceneValidationError(issues)

    original_count = len(beats)
    if adjustments is not None:
        for i, beat in enumerate(beats):
            for actor in sorted(sequential_root_actors(beat)):
                adjustments.append({'beat': i, 'subject': actor, 'reason': 'sequential_root_actions'})
    value = prepare_direction(value, adjustments)
    beats = value['beats']
    removed_count = original_count - len(beats)
    fixed = sum(b['seconds'] for b in beats if b['seconds'] is not None)
    flexible = [b for b in beats if b['seconds'] is None]
    remaining = duration - fixed
    if remaining < -1e-6 or (not flexible and abs(remaining) > 1e-6):
        raise SceneValidationError([{'path': 'beats', 'message': 'explicit durations must fit the requested duration; use seconds=null for flexible beats'}])
    weight = sum(b['weight'] for b in flexible)
    spans = [b['seconds'] if b['seconds'] is not None else remaining * b['weight'] / weight for b in beats]
    if any(span < 1 / 24 - 1e-9 for span in spans):
        raise SceneValidationError([{'path': 'beats', 'message': 'every performance needs at least one frame within the requested duration'}])
    scene = direction_candidate(value, duration, titles, spans=spans)
    try:
        return validate_scene(scene, duration)
    except SceneValidationError as error:
        origins = [f'beats[{i + removed_count}].actions[{j}]' for i, b in enumerate(beats) for j, a in enumerate(b['actions'])]
        remapped = []
        for issue in error.issues:
            path = re.sub(r'^tracks\[(\d+)\]', lambda m: origins[int(m[1])], issue['path'])
            def origin(match):
                index = int(match[1])
                if removed_count and len(scene['scenes']) > len(beats):
                    index = 0 if index == 0 else index - 1 + removed_count
                else:
                    index += removed_count
                return f'beats[{index}]'
            path = re.sub(r'^scenes\[(\d+)\]', origin, path)
            remapped.append({**issue, 'path': path})
        raise SceneValidationError(remapped) from error


def prepare_direction(value, adjustments=None):
    """Remove untimed static introductions; explicit waits retain their interval."""
    result = deepcopy(value)
    beats = result.get('beats')
    if not isinstance(beats, list):
        return result
    for index, beat in enumerate(beats):
        if not isinstance(beat, dict) or not isinstance(beat.get('actions'), list):
            continue
        if beat.get('purpose') in ('wait','introduction'):
            continue
        for action in beat['actions']:
            if isinstance(action, dict) and action.get('role') == 'speaker' and action.get('action') == 'idle':
                action['action'] = 'speak'
                report = {'reason': 'speaker_idle_to_speak', 'beat': index, 'subject': action.get('subject')}
                if adjustments is not None and report not in adjustments:
                    adjustments.append(report)
    introductions = []
    while len(beats) > 1:
        first = beats[0]
        if not isinstance(first, dict) or first.get('purpose') != 'introduction' or first.get('seconds') is not None:
            break
        if re.search(r'prepar|review|observ|준비|검토|관찰',str(first.get('intent','')),re.I):
            break
        actions = first.get('actions')
        if not isinstance(actions, list) or not actions or not all(isinstance(a, dict) and a.get('action') == 'idle' for a in actions):
            break
        removed = beats.pop(0)
        introductions.append(removed)
        report = {'reason': 'remove_untimed_idle_introduction', 'card': removed.get('card'), 'intent': removed.get('intent')}
        if adjustments is not None and report not in adjustments:
            adjustments.append(report)
    if introductions:
        result['_introductions'] = introductions
    return result


def direction_candidate(value, duration, titles=(), *, spans=None, adjustments=None):
    """Project beats before existing bounded completion repair, keeping useful data.

    Normal planning supplies validated spans. The exhausted-budget path projects
    partial model data so execution_scene can apply its existing completion policy
    without throwing away every performance merely because the contract changed.
    """
    source = value if isinstance(value, dict) else {}
    if spans is None:
        source = prepare_direction(source, adjustments)
    subjects = source.get('subjects') if isinstance(source.get('subjects'), list) else []
    beats = source.get('beats') if isinstance(source.get('beats'), list) else []
    beats = [b for b in beats if isinstance(b, dict)][:40]
    if spans is None:
        def positive(v):
            return type(v) in (int, float) and math.isfinite(v) and v > 0
        seconds = [b.get('seconds') if positive(b.get('seconds')) else None for b in beats]
        weights = [b.get('weight') if positive(b.get('weight')) else 1 for b in beats]
        fixed = sum(s for s in seconds if s is not None)
        flexible_weight = sum(w for s, w in zip(seconds, weights) if s is None)
        if flexible_weight and duration - fixed >= sum(s is None for s in seconds) / 24:
            spans = [s if s is not None else (duration - fixed) * w / flexible_weight
                     for s, w in zip(seconds, weights)]
        elif not flexible_weight and abs(duration - fixed) <= 1e-6:
            spans = seconds
        else:
            # Only impossible timing needs the existing bounded completion policy.
            weights = [s if s is not None else w for s, w in zip(seconds, weights)]
            total = sum(weights)
            spans = [duration * w / total for w in weights]
    tracks, scenes = [], []
    cast = [s['id'] for s in subjects if isinstance(s, dict) and isinstance(s.get('id'), str) and s.get('kind') != 'prop']
    object_ids = {s['id'] for s in subjects if isinstance(s, dict) and isinstance(s.get('id'), str)}
    displays = {s['id'] for s in subjects if isinstance(s, dict) and s.get('kind') == 'prop' and is_display_prop(s.get('label'))}
    for subject in subjects:
        if subject.get('sizeMode') is None:subject.pop('sizeMode',None)
    cursor = 0
    owners={v['prop']:v['owner'] for v in source.get('initialOwnership',[]) if isinstance(v,dict) and 'prop' in v and 'owner' in v}
    for index, (beat, span) in enumerate(zip(beats, spans)):
        source_index = index + len(source.get('_introductions', []))
        end = duration if index == len(beats) - 1 else cursor + span
        actions = beat.get('actions') if isinstance(beat.get('actions'), list) else []
        actions = [a for a in actions if isinstance(a, dict)]
        actions=deepcopy(actions)
        for donor in actions:
            if donor.get('action') not in ('reach','hold') or donor.get('ownership') not in ('release','transfer'):continue
            props=[prop for prop,owner in owners.items() if owner==donor.get('subject') and (
                donor.get('target')==prop or any(a.get('subject')==donor.get('target') and a.get('action')=='hold'
                    and a.get('target')==prop for a in actions))]
            if len(props)!=1:continue
            prop=props[0]
            receivers=[a for a in actions if a.get('action')=='hold' and a.get('target')==prop
                       and a.get('subject')!=donor['subject'] and a.get('ownership') in (None,'keep','transfer')]
            if len(receivers)==1:
                donor.update(action='hold',target=prop,ownership='keep',motion=None)
                receivers[0]['ownership']='transfer'
                if adjustments is not None:adjustments.append({'beat':index,'reason':'transfer_on_receiving_holder','prop':prop,'receiver':receivers[0]['subject']})
        gesture_slots=sequential_grasp_actions({'actions':actions})
        primary = [a for a in actions if a.get('role') in ('performer', 'speaker') or
                   (a.get('role') is None and a.get('action') != 'idle')]
        performers = [a['subject'] for a in primary if isinstance(a.get('subject'), str)]
        # Seats are supports, but the visible object being pointed at is part
        # of the shot's meaning. Camera/world reference tokens are not objects.
        partners = [a['target'] for a in primary if isinstance(a.get('target'), str)
                    and a['target'] in object_ids and (a['target'] in cast or a.get('action') == 'point')]
        raw_camera = beat.get('camera') if isinstance(beat.get('camera'), dict) else {}
        if raw_camera.get('framing') != 'close':
            for relation in source.get('relations', []):
                if (not isinstance(relation, dict) or relation.get('referenceFrame', 'screen') != 'screen'
                        or relation.get('kind') not in ('left_of', 'right_of', 'behind', 'in_front_of')
                        or (relation.get('scope') == 'initial' and index != 0)):
                    continue
                a, b = relation.get('subject'), relation.get('target')
                if a in performers and b in displays:
                    partners.append(b)
                elif b in performers and a in displays:
                    partners.append(a)
        explicit_focus = raw_camera.get('focus')
        focus = (explicit_focus[:] if isinstance(explicit_focus,list) else
                 list(dict.fromkeys((cast if raw_camera.get('scope') == 'all' else []) + performers + partners)))
        if not focus:
            # A stationary/wait beat still needs a camera; never invent a speaker.
            focus = cast or [s['id'] for s in subjects if isinstance(s, dict) and isinstance(s.get('id'), str)]
        sequential = sequential_root_actors(beat)
        root_counts = {actor: sum(a.get('subject') == actor and action_channel(a.get('action'),a.get('bodyPart')) in ('movement', 'posture') for a in actions)
                       for actor in sequential}
        root_indices = dict.fromkeys(sequential, 0)
        for action_index,action in enumerate(actions):
            start, finish = cursor, end
            actor = action.get('subject')
            if actor in sequential and action_channel(action.get('action'),action.get('bodyPart')) in ('movement', 'posture'):
                slot = root_indices[actor]
                start, finish = cursor + span * slot / root_counts[actor], cursor + span * (slot + 1) / root_counts[actor]
                root_indices[actor] += 1
            if action_index in gesture_slots:
                slot,count=gesture_slots[action_index]
                start,finish=cursor+span*slot/count,cursor+span*(slot+1)/count
            tracks.append({**{k: deepcopy(v) for k, v in action.items() if k in SCENE_SCHEMA['properties']['tracks']['items']['properties']},
                           'start': start, 'end': finish, 'sourceBeat': source_index, 'channel': action_channel(action.get('action'),action.get('bodyPart'))})
            if action.get('action')=='hold' and action.get('ownership')=='transfer':owners[action.get('target')]=actor
        camera = {k: deepcopy(v) for k, v in raw_camera.items() if k in CAMERA['properties'] and k != 'focus'}
        camera['focus'] = focus
        camera['directionPolicy'] = camera_execution_policy(raw_camera, focus)
        card = beat.get('card')
        title = titles[card] if type(card) is int and 0 <= card < len(titles) else f'구간 {index + 1}'
        description = beat.get('intent')
        shot_start = cursor
        introductions = source.get('_introductions', []) if index == 0 else []
        if introductions:
            intro = introductions[0]
            intro_setup = intro.get('camera') if isinstance(intro.get('camera'), dict) else {}
            intro_camera = {k: deepcopy(v) for k, v in intro_setup.items() if k in CAMERA['properties'] and k != 'focus'}
            intro_ids = [a['subject'] for a in intro.get('actions', []) if isinstance(a, dict) and isinstance(a.get('subject'), str)]
            if isinstance(intro_setup.get('focus'),list):
                intro_camera['focus'] = intro_setup['focus'][:]
            else:
                intro_camera['focus'] = cast if intro_setup.get('scope') == 'all' else list(dict.fromkeys(intro_ids)) or cast
                intro_camera['focus'] = list(dict.fromkeys(intro_camera['focus'] + performers + partners))
            intro_camera['directionPolicy'] = camera_execution_policy(intro_setup, intro_camera['focus'])
            intro_titles = [titles[b['card']] for b in introductions if type(b.get('card')) is int and 0 <= b['card'] < len(titles)]
            intro_title = ' / '.join(dict.fromkeys(intro_titles))[:120] or '도입'
            intro_description = '\n'.join(str(b.get('intent') or '') for b in introductions)
            intro_description = (intro_description + '\n' + str(description or ''))[:4000]
            if span >= 2 / 24:
                shot_start = cursor + min(.5, max(1 / 24, span * .25))
                scenes.append({'title': intro_title, 'description': intro_description,
                               'start': cursor, 'end': shot_start, 'camera': intro_camera, 'sourceBeat': 0})
            else:
                # A one-frame action cannot hold two shots: merge both cards.
                title = (intro_title + ' / ' + title)[:120]
                description, camera = intro_description, intro_camera
        scenes.append({'title': title, 'description': description, 'start': shot_start, 'end': end, 'camera': camera, 'sourceBeat': source_index})
        cursor = end
    return {'description': source.get('description'), 'subjects': deepcopy(subjects),
            **({'initialOwnership':deepcopy(source['initialOwnership'])} if source.get('initialOwnership') else {}),
            'background': deepcopy(source.get('background')), 'tracks': tracks, 'scenes': scenes}


def camera_execution_policy(camera, focus):
    """Compile semantic direction separately from world azimuth; no AI fields added."""
    evidence = str(camera.get('directionEvidence') or '')
    occlusion = bool(re.search(r'의도.*가림|가려.*촬영|어깨\s*너머|over.the.shoulder|deliberate\s+occlusion|intentionally\s+occlud', evidence, re.I))
    numeric = bool(re.search(r'방위각|azimuth|월드|world|(?:-?\d+(?:\.\d+)?)\s*(?:도|degrees?|°)', evidence, re.I))
    views=[]
    for view,pattern in [('front',r'정면|front\s+view'),('back',r'후면|뒷모습|뒤통수|등\s*뒤|rear\s+view|back\s+view|from\s+behind'),
                         ('side',r'측면|옆모습|side\s+view|profile')]:
        for match in re.finditer(pattern,evidence,re.I):
            following=evidence[match.end():match.end()+14]
            preceding=evidence[max(0,match.start()-12):match.start()]
            if re.search(r'금지|아닌|아니라|제외|하지\s*않',following) or re.search(r'no\s+$|not\s+$|without\s+$',preceding,re.I):continue
            views.append((match.start(),view))
    view=max(views,default=(-1,'front'))[1]
    relative=bool(re.search(r'(?:인물|객체|대상)\s*기준|(?:subject|object)[ -]relative',evidence,re.I))
    if numeric and relative and not occlusion:
        return {'reference':'subject','view':'any','allowOcclusion':False,'offset':camera['azimuth']}
    if numeric or occlusion or camera.get('movement')=='orbit':
        return {'reference':'world','view':'any','allowOcclusion':occlusion}
    return {'reference':'subject' if len(focus)==1 else 'group', 'view':view, 'allowOcclusion':False}


def camera_target_diagnostics(direction, design, adjustments=()):
    """Expose selection provenance without changing the camera or choreography."""
    beats = direction.get('beats',[]) if isinstance(direction,dict) else []
    rows=[]
    for index,shot in enumerate(design.get('scenes',[])):
        origin=shot.get('sourceBeat')
        beat=beats[origin] if type(origin) is int and 0<=origin<len(beats) else {}
        camera=beat.get('camera') or {}
        actions=beat.get('actions') or []
        actors=list(dict.fromkeys(a['subject'] for a in actions if isinstance(a.get('subject'),str)))
        targets=list(dict.fromkeys(a['target'] for a in actions if isinstance(a.get('target'),str)))
        focus=shot.get('camera',{}).get('focus',[])[:]
        source=('source_requirement' if any(a.get('beat')==origin and a.get('reason')=='source_camera_subjects'
                                          for a in adjustments) else
                'explicit' if isinstance(camera.get('focus'),list) else 'legacy_derived')
        rows.append({'shot':index,'sourceBeat':origin,'start':shot['start'],'end':shot['end'],
                     'source':source,
                     'focus':focus,'actionSubjects':actors,'actionTargets':targets,
                     'offCameraSubjects':[ident for ident in actors if ident not in focus]})
    return rows
