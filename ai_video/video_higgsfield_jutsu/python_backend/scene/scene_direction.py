"""One authored performance sequence, compiled to action and camera together."""
from copy import deepcopy
from itertools import groupby
import math
import re
from .contract_validation import contract_issues

from .scene_contract import SCENE_SCHEMA, CAMERA, SceneValidationError, obj, array, validate_scene, action_channel
from ..resources.scene_motion import OBJECT_FLIGHT_MODES, bimanual_hold_pair, independent_gesture_pair, linked_root_sample
from ..resources.scene_props import SWING_TOOL_KEYS, is_display_prop, scene_prop_key


_action = deepcopy(SCENE_SCHEMA['properties']['tracks']['items'])
_action['properties'].pop('passage', None)
_action['properties'].pop('sourceBeat', None)
_action['properties'].pop('channel', None)
_action['properties'].pop('initialPosture', None)
_action['properties'].pop('locomotionPosture', None)
_action['properties'].pop('flowOwned', None)
_action['properties'].pop('pickupSupport', None)
_action['properties'].pop('motionPath', None)
_action['properties'].pop('sourceCard', None)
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
_camera['required'] = [k for k in _camera['properties'] if k not in ('transition','end_elevation')]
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
        'actions': {**array(_action), 'maxItems': 24},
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
    'id': {'type': 'string'}, 'kind': {'type': 'string', 'enum': ['camera', 'action', 'setting', 'appearance', 'dialogue', 'typed_text', 'screen_text', 'text_unresolved', 'measurement']},
    'sourceQuote': {'type': 'string'}, 'beats': array({'type': 'integer', 'minimum': 0}),
}))
DIRECTION_SCHEMA['properties']['requirements']['items']['properties'].update({
    'value': {'type': ['string', 'null']}, 'subjects': array({'type': 'string'}),
})
DIRECTION_SCHEMA['properties']['beats']['items']['properties']['timingEvidence'] = {'type': ['string', 'null']}
DIRECTION_SCHEMA['properties']['initialOwnership']=deepcopy(SCENE_SCHEMA['properties']['initialOwnership'])
DIRECTION_SCHEMA['properties']['subjects']['items']['properties'].pop('geometryLocked',None)
for _execution_field in ('geometryRole',):
    DIRECTION_SCHEMA['properties']['subjects']['items']['properties'].pop(_execution_field, None)
DIRECTION_SCHEMA['properties']['subjects']['items']['properties']['initialState']['properties'].pop('supportTarget', None)
DIRECTION_SCHEMA['properties']['subjects']['items']['properties'].pop('floorContact',None)
DIRECTION_SCHEMA['properties']['subjects']['items']['properties'].pop('floorContactUntil',None)
DIRECTION_SCHEMA['properties']['subjects']['items']['properties']['sizeMode']={'type':['string','null'],'enum':[None,'scale','dimensions']}
DIRECTION_SCHEMA['properties']['relations']['items']['properties']['distance']={'type':['number','null'],'minimum':0}
DIRECTION_SCHEMA['properties']['relations']['items']['properties']['kind']['enum'].extend(
    ('distance', 'seated_around', 'seated_along'))
DIRECTION_SCHEMA['properties']['appearanceDefaults'] = deepcopy(SCENE_SCHEMA['properties']['appearanceDefaults'])
for _key in ('appearanceDefaults', 'appearanceChanges'):
    DIRECTION_SCHEMA['properties']['beats']['items']['properties'][_key] = deepcopy(
        SCENE_SCHEMA['properties']['scenes']['items']['properties'][_key])
DIRECTION_SCHEMA['properties'] = {'flow':deepcopy(SCENE_SCHEMA['properties']['flow']), **DIRECTION_SCHEMA['properties']}
DIRECTION_SCHEMA['properties']['beats']['items']['properties']['continuity'] = deepcopy(
    SCENE_SCHEMA['properties']['scenes']['items']['properties']['continuity'])
# Partial-completion-only camera sequence. It produces ordinary execution shots,
# while the parent beat still owns one continuous set of action tracks.
DIRECTION_SCHEMA['properties']['beats']['items']['properties']['cameraShots'] = {
    **array(obj({'camera':deepcopy(_camera),'weight':{'type':'number','minimum':.001,'maximum':100}})),
    'minItems':2,'maxItems':4}


def direction_wire_schema(*,source=None,object_registry=None,sections=None,assets=(),group_cards=False,strict=True):
    # Shared Python schema fragments are separate JSON fields on the wire.
    # deepcopy preserves aliases, so field-specific enums could restrict labels.
    def detach(value):
        if isinstance(value,dict):return {key:detach(child) for key,child in value.items()}
        if isinstance(value,list):return [detach(child) for child in value]
        return value
    result = detach(DIRECTION_SCHEMA)
    result['properties']['subjects']['items']['properties'].pop('propType', None)
    result['properties']['beats']['items']['properties']['actions']['items']['properties'].pop('eventIds', None)
    # Keep provider-facing numeric ranges aligned with the execution validator.
    # Homogeneous vectors remain provider compatible: per-axis ground checks and
    # cross-field actor/ownership rules still run in Python after normalization.
    from .scene_contract import MAX_SAND_FOOTPRINT

    def execution_ranges(schema):
        for key,child in schema.get('properties',{}).items():
            if key in ('size','color','background','position','handPosition') and child.get('items',{}).get('type')=='number':
                bounds=({'exclusiveMinimum':0,'maximum':MAX_SAND_FOOTPRINT} if key=='size' else
                        {'minimum':0,'maximum':1} if key in ('color','background') else
                        {'minimum':-50,'maximum':50})
                child['items'].update(bounds)
            if key=='yaw' and child.get('type')=='number':child.update(minimum=-720,maximum=720)
            execution_ranges(child)
        if isinstance(schema.get('items'),dict):execution_ranges(schema['items'])
    execution_ranges(result)
    # Null delegates execution values to Python while keeping strict wire shape.
    subjects = result['properties']['subjects']['items']['properties']
    actions = result['properties']['beats']['items']['properties']['actions']['items']['properties']
    subjects['position']['type'] = ['array', 'null']
    subjects['yaw']['type'] = ['number', 'null']
    actions['yaw']['type'] = ['number', 'null']
    actions['position']['type'] = ['array', 'null']
    from .scene_intent import source_scene_sections
    if sections is None:
        sections = source_scene_sections(source)
    if sections and len(sections)<=result['properties']['beats'].get('maxItems',40):
        result['properties']['beats']['minItems']=len(sections)
        result['properties']['beats']['items']['properties']['card'].update(
            enum=list(range(len(sections))),
            description='Zero-based sourceCards.card for this beat. Cover every card in source order. '
                        'Repeat a card ID only for additional beats belonging to that card.')
    result.get('properties',{}).get('beats',{}).get('items',{}).get('properties',{}).pop('cameraShots',None)
    if object_registry is not None:
        subjects_schema = result['properties']['subjects']
        subjects_schema['minItems'] = max(subjects_schema.get('minItems', 1),
                                          sum(bool(row.get('required')) for row in object_registry['objects']))
        ids = [row['id'] for row in object_registry['objects']] + object_registry['candidateIds']
        props = [row['id'] for row in object_registry['objects'] if row['kind']=='prop'] + object_registry['candidateIds']
        people = [row['id'] for row in object_registry['objects'] if row['kind']=='human'] + object_registry['candidateIds']
        result['properties']['subjects']['items']['properties']['id']['enum'] = ids
        def restrict(schema):
            for key, child in schema.get('properties', {}).items():
                types=child.get('type',[])
                types=[types] if isinstance(types,str) else types
                if key in ('subject','target','owner','prop','parent','releaseTarget','interactionTarget','facingTarget') and 'string' in types:
                    allowed = props if key in ('prop','releaseTarget') else people if key=='owner' else ids
                    if not allowed and 'null' not in types:allowed=ids
                    child['enum'] = list(allowed) + (['camera'] if key in ('target','facingTarget') else []) + ([None] if 'null' in types else [])
                if key in ('focus','subjects') and 'array' in types and child.get('items',{}).get('type')=='string':
                    child['items']['enum'] = ids[:]
                restrict(child)
            if isinstance(schema.get('items'),dict):restrict(schema['items'])
        restrict(result)
        relation_target = result['properties']['relations']['items']['properties']['target']
        relation_target['enum'] = ids[:]
    if assets and object_registry is not None:
        result['properties']['assetBindings'] = array(obj({
            'assetId': {'type': 'string', 'enum': [asset['id'] for asset in assets]},
            'objectId': {'type': ['string', 'null'], 'enum': [*ids, None]},
            'purpose': {'type': 'string', 'enum': ['cast', 'prop', 'wear', 'environment']},
            'evidence': {'type': 'string'},
        }))
        result['properties']['assetBindings']['maxItems'] = 48

    if group_cards and sections:
        beats = result['properties'].pop('beats')
        beats['items']['properties'].pop('card')
        beats['minItems'] = 1
        result['properties']['beatsByCard'] = obj({
            f'card_{index}': deepcopy(beats) for index in range(len(sections))
        })

    def require_all(schema):
        types = schema.get('type', [])
        types = [types] if isinstance(types, str) else types
        if 'object' in types:
            schema['required'] = list(schema['properties'])
            for child in schema['properties'].values():
                require_all(child)
        elif 'array' in types:
            require_all(schema['items'])
    if strict:
        require_all(result)
    return result


def flatten_card_beats(value, card_count, *, allow_partial=False):
    """Assign source card IDs in server order; retain each card's authored phases."""
    groups = value.get('beatsByCard')
    expected = [f'card_{index}' for index in range(card_count)]
    if not isinstance(groups, dict):
        groups = {}
    missing = [index for index, key in enumerate(expected) if not isinstance(groups.get(key), list)
               or not groups[key] or not all(isinstance(beat, dict) for beat in groups[key])]
    if (missing or set(groups) != set(expected) or 'beats' in value) and (
        not allow_partial or len(missing) == card_count
    ):
        raise SceneValidationError([{
            'path': 'beatsByCard', 'kind': 'scenario_card_coverage',
            'message': 'return a nonempty beat list for each source card in beatsByCard',
            'expectedCards': list(range(card_count)),
            'observedCards': [index for index in range(card_count) if index not in missing],
            'missingCards': missing,
        }])
    return {**{key: field for key, field in value.items() if key != 'beatsByCard'},
            'beats': [{**beat, 'card': index} for index, key in enumerate(expected)
                      if index not in missing for beat in groups[key]]}


def sequential_grasp_actions(beat, *, source=None, subjects=()):
    """A reach followed by acquisition uses one hand sequentially, not two overlays."""
    groups={}
    for index,action in enumerate(beat.get('actions', [])):
        if isinstance(action,dict) and action_channel(action.get('action'),action.get('bodyPart'))=='gesture':
            key=(action.get('subject'),action.get('hand') or 'right',action.get('target'))
            groups.setdefault(key,[]).append(index)
    actions=beat.get('actions',[])
    slots={i:(slot,len(indices)) for key,indices in groups.items()
            if key[2] and (len(indices)>=2 and (actions[indices[0]].get('action')=='reach'
                          or actions[indices[0]].get('action')=='hold' and actions[indices[-1]].get('ownership')=='release')
                          and all(actions[i].get('action')=='hold' for i in indices[1:])
                          and all(actions[i].get('ownership')!='release' for i in indices[:-1]))
            for slot,i in enumerate(indices)}
    from .scene_intent import source_scene_sections
    from ..scenario.contract import scene_directive
    from .scene_execution_links import _mentions_entity
    from .scene_relations import _PLACEMENT_RELEASE
    sections = source_scene_sections(source or '')
    card = beat.get('card')
    text = sections[card]['text'] if type(card) is int and 0 <= card < len(sections) else source if not sections else ''
    lines = []
    in_action = True
    for line in (text or '').splitlines():
        directive = scene_directive(line.strip())
        if directive:
            in_action = directive[0] == 'action'
        if in_action:
            lines.append(line)
    text = '\n'.join(lines)
    intent = beat.get('intent') or ''
    if re.search(r'동시에|동시|면서|simultaneously|at the same time|\b(?:while|whilst)\b',
                 text + '\n' + intent, re.I):
        return slots

    # Trust the authored action order when it contains an actual release and a
    # reach-to-acquisition chain on another prop, including a switch of hands.
    prop_ids = {row['id'] for row in subjects if row.get('kind') == 'prop'}
    gestures = {}
    for index, action in enumerate(actions):
        if isinstance(action, dict) and action_channel(action.get('action'), action.get('bodyPart')) == 'gesture':
            gestures.setdefault(action.get('subject'), []).append(index)
    for indices in gestures.values():
        if any(actions[index].get('action') not in ('reach', 'hold')
               or actions[index].get('ownership') == 'transfer'
               or actions[index].get('target') not in prop_ids for index in indices):
            continue
        phases = [list(group) for _, group in groupby(indices, key=lambda index: actions[index]['target'])]
        if len(phases) < 2:
            continue
        if not all(actions[phase[-1]].get('action') == 'hold'
                   and actions[phase[-1]].get('ownership') == 'release' for phase in phases[:-1]):
            continue
        pickup = phases[-1]
        if (len(pickup) >= 2 and actions[pickup[0]].get('action') == 'reach'
                and all(actions[index].get('action') == 'hold'
                        and actions[index].get('ownership') in (None, 'keep') for index in pickup[1:])
                and len({actions[index].get('hand') or 'right' for index in pickup}) == 1):
            slots.update({index: (slot, len(indices)) for slot, index in enumerate(indices)})

    objects={s['id']:s for s in subjects}
    from .scene_ownership import source_pickup_use

    for indices in gestures.values():
        for first, second in zip(indices, indices[1:]):
            grab, use = actions[first], actions[second]
            prop = objects.get(grab.get('target'))
            if (grab.get('action') == 'hold' and grab.get('ownership') in (None, 'keep')
                    and use.get('target') == grab.get('target')
                    and prop and source_pickup_use(prop, text, use=use.get('action'))):
                chain = indices if re.search(r'한\s*뒤|넘긴\s*뒤|다음|이후|\b(?:then|afterwards?|after)\b',
                                             text, re.I) else [first, second]
                slots.update({i: (slot, len(chain)) for slot, i in enumerate(chain)})
    for actor in {row.get('subject') for row in actions if isinstance(row, dict)}:
        linked = [i for i, row in enumerate(actions) if isinstance(row, dict) and row.get('subject') == actor
                  and row.get('action') in ('close_book', 'turn') and row.get('eventIds')]
        if len(linked) == 2:
            close, gaze = (actions[i] for i in linked)
            if (close['action'] == 'close_book' and gaze.get('bodyPart') == 'head'
                    and set(close['eventIds']) & set(gaze['eventIds'])
                    and re.search(r'덮[^.!?\n]{0,48}(?:바라보|바라본|응시)|'
                                  r'clos\w*[^.!?\n]{0,48}(?:look|gaze)', text, re.I)):
                slots.update({i: (slot, 2) for slot, i in enumerate(linked)})

    if not _PLACEMENT_RELEASE.search(text):
        return slots
    actors={a.get('subject') for a in actions}
    for actor in actors:
        indices=[i for i,a in enumerate(actions) if a.get('subject')==actor
                 and action_channel(a.get('action'),a.get('bodyPart'))=='gesture']
        people=[s['id'] for s in subjects if s.get('kind')=='human' and _mentions_entity(text,s)]
        if people!=[actor] or len(indices)<2 or any(actions[i].get('action') not in ('hold','reach')
                or actions[i].get('target') not in objects or objects[actions[i]['target']]['kind']!='prop'
                or actions[i].get('ownership')=='transfer' for i in indices):continue
        targets=[]
        for i in indices:
            target=actions[i]['target']
            if not targets or target!=targets[-1]:targets.append(target)
        if len(targets)<2 or len(set(targets))!=len(targets):continue
        locations=[text.find(objects[t].get('label','')) for t in targets]
        if any(p<0 for p in locations) or len(set(locations))!=len(locations) or locations!=sorted(locations):continue
        # Every change of manipulated item requires a preceding explicit release.
        if any(next(a for a in reversed([actions[i] for i in indices]) if a['target']==t).get('ownership')!='release'
               for t in targets[:-1]):continue
        for slot,i in enumerate(indices):slots[i]=(slot,len(indices))
    return slots


def sequential_root_actors(beat):
    intent = beat.get('intent', '')
    if not isinstance(intent, str) or re.search(r'simultaneously|at the same time|동시에', intent, re.I):
        return set()
    roots = {}
    for action in beat.get('actions', []):
        if isinstance(action, dict) and action_channel(action.get('action'),action.get('bodyPart')) in ('movement','posture'):
            actor = action.get('subject')
            if isinstance(actor, str):
                roots.setdefault(actor,[]).append(action)
    # Distinct structured root commands preserve list order even when free text
    # uses separate sentences. Identical duplicates remain validation conflicts.
    return {actor for actor,rows in roots.items() if len(rows)>1 and len({
        (r.get('action'),repr(r.get('position')),r.get('yaw'),
         r.get('target') if isinstance(r.get('motion'), dict)
         and r['motion'].get('mode') in OBJECT_FLIGHT_MODES else None) for r in rows})>1}


def ordered_mixed_phases(beat, *, source=None):
    """Preserve hand actions authored between distinct movement/posture phases."""
    actions = beat.get('actions', [])
    result = {}
    for actor in sequential_root_actors(beat):
        channels = {i: action_channel(row.get('action'), row.get('bodyPart'))
                    for i, row in enumerate(actions) if isinstance(row, dict) and row.get('subject') == actor}
        roots = [i for i, channel in channels.items() if channel in ('movement', 'posture')]
        leading_operations = {i for i, channel in channels.items()
                              if i < roots[0] and channel == 'gesture' and actions[i].get('action') == 'close_book'
                              and actions[i].get('target') and actions[roots[0]].get('action') == 'stand_up'}
        trailing_reaches = {i for i, channel in channels.items()
                            if i > roots[-1] and channel == 'gesture'
                            and actions[i].get('action') == 'reach' and actions[i].get('target')
                            and channels[roots[-1]] == 'movement' and actions[roots[-1]].get('target')}
        if not trailing_reaches and not leading_operations and not any(
                roots[0] < i < roots[-1] and channel == 'gesture' for i, channel in channels.items()):
            continue
        result[actor] = [i for i, channel in channels.items() if i in roots or channel == 'gesture' and (
            roots[0] < i < roots[-1] or actions[i].get('ownership') == 'release'
            or i in leading_operations or i in trailing_reaches or i > roots[-1] and actions[i].get('target') == 'camera'
        )]
    # A source-linked entrance opens the door before travelling through it.
    for index, action in enumerate(actions[:-1]):
        if not isinstance(action, dict) or action.get('action') != 'open_door' or not action.get('target'):
            continue
        actor = action.get('subject')
        if not isinstance(actor, str) or actor in result:
            continue
        roots = [slot for slot, row in enumerate(actions) if isinstance(row, dict)
                 and row.get('subject') == actor
                 and action_channel(row.get('action'), row.get('bodyPart')) in ('movement', 'posture')]
        if len(roots) != 1 or roots[0] <= index:
            continue
        travel = actions[roots[0]]
        motion = travel.get('motion') or {}
        quote = motion.get('evidence') if isinstance(motion, dict) else None
        if (travel.get('action') in ('walk', 'move') and isinstance(quote, str)
                and quote in str(source or '') and re.search(
                    r'(?:문을?\s*열(?:고|어)[^.!?\n]{0,28}들어(?:가|오|와|온)|open\w* the door[^.!?\n]{0,30}enter)', quote, re.I)):
            result[actor] = [index, roots[0]]
    return result


def compile_direction(value, duration, titles=(), *, adjustments=None, source=None):
    """Validate one direction; derive synchronous intervals and focus in Python.

    Explicit seconds are reserved first. Remaining beats share the remaining
    duration by weight. There is no automatically inserted preparation interval.
    """
    issues = []

    def fail(path, message, **details):
        issues.append({'path': path, 'message': message, **details})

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
        for shot_index,shot in enumerate(beat.get('cameraShots',[])):
            shot_focus=(shot.get('camera') or {}).get('focus')
            if not shot_focus or any(ident not in ids for ident in shot_focus) or len(set(shot_focus))!=len(shot_focus):
                fail(path+f'.cameraShots[{shot_index}].camera.focus','explicit registered camera subjects required')
        if isinstance(focus,list):
            if any(isinstance(ident,str) and ident not in ids for ident in focus):
                fail(path + '.camera.focus', 'unknown camera subject; focus must reference scene object IDs')
            if all(isinstance(ident,str) for ident in focus) and len(set(focus))!=len(focus):
                fail(path + '.camera.focus', 'camera subjects must be unique')
        actor_actions = {}
        actor_roots = {}
        sequential = sequential_root_actors(beat)
        actions = beat.get('actions') if isinstance(beat.get('actions'), list) else []
        mixed = ordered_mixed_phases({**beat, 'actions': actions}, source=source)
        gesture_slots=sequential_grasp_actions(beat,source=source,subjects=value.get('subjects',[]))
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
                ordered_phase = ordered_root or row in mixed.get(actor, ())
                if channel in ('gaze', 'expression', 'vocal'):
                    pass  # These channels do not author a root transform.
                elif actor in actor_roots and root != actor_roots[actor] and not ordered_phase:
                    fail(p + '.position', 'simultaneous channels require the same root position and yaw')
                else:
                    actor_roots[actor] = root
                prior_gestures=[prior for j,prior in enumerate(actions[:row])
                    if j not in gesture_slots and isinstance(prior,dict) and prior.get('subject')==actor
                    and action_channel(prior.get('action'),prior.get('bodyPart'))=='gesture']
                parallel_hold=(channel=='gesture' and len(prior_gestures)==1
                               and independent_gesture_pair(prior_gestures[0],action))
                action_key = (actor, channel)
                if action_key in actor_actions and not ordered_phase and row not in gesture_slots and not parallel_hold:
                    fail(p + '.subject', 'overlapping actions in the same channel are unsupported',
                         kind='action_channel_overlap', objectId=actor, channel=channel,
                         actions=[actor_actions[action_key], action.get('action')])
                if not ordered_root and channel in ('movement', 'posture') and any((actor, x) in actor_actions for x in ('movement', 'posture')):
                    fail(p + '.subject', 'simultaneous movement and posture changes are unsupported')
                actor_actions[action_key] = action.get('action')
            if isinstance(target, str) and target not in ids and target != 'camera':
                fail(p + '.target', 'unknown target: ' + target)
    expected_cards = list(range(len(titles)))
    if expected_cards and (cards != sorted(cards) or set(cards) != set(expected_cards)):
        fail('beats', 'cover every scenario card in order; multiple beats per card are allowed',
             kind='scenario_card_coverage', expectedCards=expected_cards, observedCards=cards,
             missingCards=sorted(set(expected_cards) - set(cards)))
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
    scene = direction_candidate(value, duration, titles, spans=spans,adjustments=adjustments,source_text=source)
    from .scene_state import resolve_scene_flow
    scene, flow_report = resolve_scene_flow(scene,source=source)
    try:
        return validate_scene(scene, duration)
    except SceneValidationError as error:
        origins = [f'beats[{i + removed_count}].actions[{j}]' for i, b in enumerate(beats) for j, a in enumerate(b['actions'])]
        remapped = []
        for issue in error.issues:
            path = re.sub(r'^tracks\[(\d+)\]', lambda m: origins[int(m[1])] if int(m[1])<len(origins)
                          else 'execution.'+m[0], issue['path'])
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
    props = {row['id'] for row in result.get('subjects') or ()
             if isinstance(row, dict) and row.get('kind') == 'prop' and 'id' in row}
    for index, beat in enumerate(beats):
        if not isinstance(beat, dict) or not isinstance(beat.get('actions'), list):
            continue
        if beat.get('purpose') in ('wait','introduction'):
            continue
        speakers = {action['subject'] for action in beat['actions'] if isinstance(action, dict)
                    and action.get('action') == 'speak' and isinstance(action.get('subject'), str)}
        for action in beat['actions']:
            if (isinstance(action, dict) and action.get('role') == 'speaker' and action.get('action') == 'idle'
                    and isinstance(action.get('subject'), str) and action['subject'] not in speakers
                    and all(not isinstance(action.get(key), str) or action[key] not in props
                            for key in ('target', 'interactionTarget'))):
                action['action'] = 'speak'
                speakers.add(action['subject'])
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
        if (first.get('appearanceDefaults') or first.get('appearanceChanges')
                or any(first.get('continuity', {}).get(key) for key in ('endStates', 'heldAfter'))):
            break  # Do not discard a presentation state boundary as an empty introduction.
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


def _restore_source_placement(actions, text, subjects, owners, holding_hands):
    from ..scenario.sections import mask_dialogue
    from ..resources.scene_props import scene_support_is_planar
    from .scene_execution_links import _is_clause_subject

    props = [row for row in subjects if row.get('kind') == 'prop']
    for clause in re.split(r'[.!?;\n]', mask_dialogue(text)):
        placement = re.search(r'내려\s*놓|내려\s*놓았|(?<![가-힣])놓(?:는|는다|으며|고|은)', clause)
        if not placement or re.search(r'않|말고|금지|시늉|척|싶', clause):
            continue
        items = [row for row in props if re.search(
            rf'(?<![가-힣]){re.escape(row["label"])}\s*(?:을|를)(?![가-힣])', clause[:placement.start()])]
        supports = [row for row in props if re.search(
            rf'(?<![가-힣]){re.escape(row["label"])}\s*(?:의\s*)?(?:위|상판)\s*에',
            clause[:placement.start()]) and scene_support_is_planar(row)]
        actors = [row for row in subjects if row.get('kind') == 'human'
                  and _is_clause_subject(clause[:placement.start()], row)]
        if len(actors) != 1 or len(items) != 1 or len(supports) != 1:
            continue
        actor, item, support = actors[0]['id'], items[0]['id'], supports[0]['id']
        if item == support or owners.get(item) != actor:
            continue
        holds = [row for row in actions if row.get('subject') == actor and row.get('action') == 'hold'
                 and row.get('target') == item]
        if len(holds) != 1 or holds[0].get('ownership') not in (None, 'keep') or holds[0].get('releaseTarget'):
            continue
        # This authored grip already begins with possession. Resolve its
        # explicitly requested endpoint before compiling later custody.
        hold = holds[0]
        hold.update(ownership='release', releaseTarget=support, hand=holding_hands.get(item) or hold.get('hand'))
        yield {'reason': 'source_placement_releases_current_holder', 'subject': actor, 'target': item,
               'support': support, 'sourceQuote': clause.strip()}


def _schedule_source_handover(actions, text, subjects, owners, holding_hands, span):
    from .scene_execution_audit import source_handover_requests

    humans = [row for row in subjects if row.get('kind') == 'human']
    props = [row for row in subjects if row.get('kind') == 'prop']
    transfers = {}
    for quote, giver, receiver, prop in source_handover_requests(text, humans, props):
        prop_actions = [(i, row) for i, row in enumerate(actions) if row.get('target') == prop]
        pickups = [i for i, row in prop_actions if row.get('subject') == giver and row.get('action') == 'hold'
                   and row.get('ownership') in (None, 'keep')]
        receives = [i for i, row in prop_actions if row.get('subject') == receiver and row.get('action') == 'hold'
                    and row.get('ownership') in (None, 'keep')]
        if len(receives) > 1 or owners.get(prop) not in (None, giver):
            continue
        receive = receives[0] if receives else len(actions)
        if any(row.get('ownership') == 'transfer' for _, row in prop_actions):
            continue
        if any(row.get('action') == 'hold' and row.get('subject') not in (giver, receiver)
               for _, row in prop_actions):
            continue
        if owners.get(prop) != giver and (len(pickups) != 1 or pickups[0] >= receive):
            continue
        if any(i < receive and row.get('subject') == giver and row.get('ownership') == 'release'
               for i, row in prop_actions):
            continue
        following = [i for i, row in prop_actions if row.get('subject') == receiver
                     and i > receive and row.get('ownership') == 'release']
        if len(following) > 1 or span < 9 / 24 or set((receive, *following)).intersection(transfers):
            continue
        occupied = {holding_hands.get(item, 'right') for item, owner in owners.items()
                    if owner == receiver and item != prop}
        occupied.update(row.get('hand') or 'right' for row in actions
                        if row.get('subject') == receiver and row.get('target') != prop
                        and action_channel(row.get('action'), row.get('bodyPart')) == 'gesture')
        if receives:
            receiving = actions[receive]
            hand = receiving.get('hand') or 'right'
        else:
            # Use the literal receiving actor and an existing, unique donor grip.
            # The Blender contact test still decides if possession changed.
            if any(row.get('subject') == receiver and
                                action_channel(row.get('action'), row.get('bodyPart')) == 'gesture'
                                for row in actions):
                continue
            hand = next((side for side in ('right', 'left') if side not in occupied), None)
            if hand is None or 'both' in occupied:
                continue
            actor = next(row for row in humans if row['id'] == receiver)
            receiving = {'subject': receiver, 'action': 'hold', 'target': prop, 'hand': hand,
                         'position': actor['position'][:], 'yaw': actor['yaw'], 'role': 'performer'}
            actions.append(receiving)
        if hand in occupied or 'both' in occupied:
            continue
        # Contact and holder changes remain subject to the regular runtime
        # verification. These phases only establish their requested order.
        receiving['ownership'] = 'transfer'
        lower = 0.0 if owners.get(prop) == giver else .52
        upper = .81 if following else 1.0
        transfers[receive] = (lower, upper)
        if following:
            transfers[following[0]] = (upper, 1.0)
        yield quote, giver, receiver, prop, dict(transfers)


def direction_candidate(value, duration, titles=(), *, spans=None, adjustments=None,source_text=None):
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
    held_hands={v['prop']:v.get('hand') or 'right' for v in source.get('initialOwnership',[]) if isinstance(v,dict) and 'prop' in v}
    humans={s['id'] for s in subjects if s.get('kind')=='human'}
    from .scene_intent import source_scene_sections
    source_sections=source_scene_sections(source_text)
    from .scene_execution_audit import source_blocking_requirements
    for requirement in source_blocking_requirements(source_text, subjects):
        if requirement['action'] != 'wave':
            continue
        actor, card = requirement['subject'], requirement['sourceCard']
        candidates = [(index, slot, action)
                      for index, beat in enumerate(beats) if beat.get('card') == card
                      for slot, action in enumerate(beat.get('actions') or [])
                      if isinstance(action, dict) and action.get('subject') == actor
                      and action.get('action') in ('wave', 'wave_both', 'gesture')]
        if len(candidates) != 1:
            continue
        index, slot, action = candidates[0]
        if action['action'] != 'gesture' or action.get('target') not in humans | {None, 'camera'}:
            continue
        # Copy the affected beat so the stored input direction remains auditable.
        revised = list(beats[index]['actions'])
        revised[slot] = {**action, 'action': 'wave_both' if '양손' in requirement['sourceQuote'] else 'wave'}
        beats[index] = {**beats[index], 'actions': revised}
        if adjustments is not None:
            adjustments.append({'beat': index, 'subject': actor, 'reason': 'explicit_wave_motion',
                                'sourceQuote': requirement['sourceQuote']})
    props = {s['id'] for s in subjects if s.get('kind') == 'prop'}
    possessed={(owner,prop) for prop,owner in owners.items()}
    for index, (beat, span) in enumerate(zip(beats, spans)):
        source_index = index + len(source.get('_introductions', []))
        end = duration if index == len(beats) - 1 else cursor + span
        actions = beat.get('actions') if isinstance(beat.get('actions'), list) else []
        actions = [a for a in actions if isinstance(a, dict)]
        actions=deepcopy(actions)
        for donor in actions:
            if donor.get('action') not in ('reach','hold') or donor.get('ownership') not in ('release','transfer'):continue
            donor_props=[prop for prop,owner in owners.items() if owner==donor.get('subject') and (
                donor.get('target')==prop or donor.get('target') in humans and (
                    donor.get('releaseTarget')==prop or any(a.get('subject')==donor.get('target')
                    and a.get('action') in ('hold','reach') and a.get('target') in (prop,donor['subject']) for a in actions)))]
            if len(donor_props)!=1:continue
            prop=donor_props[0]
            receivers=[a for a in actions if a.get('action') in ('hold','reach')
                       and (a.get('target')==prop or a.get('action')=='reach' and a.get('target')==donor['subject'])
                       and a.get('subject') in humans and a.get('subject')!=donor['subject']
                       and (donor.get('target') not in humans or a['subject']==donor['target'])
                       and a.get('ownership') in (None,'keep','transfer')]
            if len(receivers)==1:
                receiver=receivers[0]
                # releaseTarget is a placement surface, never a recipient. Recover
                # only null/reciprocal person fields with one known owner/receiver;
                # an explicit surface or ambiguous reference must not be erased.
                if (donor.get('releaseTarget') not in (None,receiver['subject'],prop)
                        or receiver.get('releaseTarget') not in (None,donor['subject'],prop)):
                    continue
                before=deepcopy([donor,receiver])
                occupied={held_hands.get(p,'right') for p,owner in owners.items() if owner==receiver['subject'] and p!=prop}
                free={'left','right'}-occupied
                preferred=receiver.get('hand') or 'right'
                # Preserve a source-specified receiving hand. An AI default is
                # not permission to hold two different props in the same hand.
                card=beat.get('card')
                excerpt=source_sections[card]['text'] if type(card) is int and 0<=card<len(source_sections) else str(source_text or '')
                from .scene_execution_links import _mentions_entity
                person=next(s for s in subjects if s['id']==receiver['subject'])
                explicit=set()
                for line in re.split(r'[\n.!?;]',excerpt):
                    if not _mentions_entity(line,person):continue
                    for match in re.finditer(r'(왼손|오른손|left hand|right hand)(?:(?!왼손|오른손|left hand|right hand).){0,40}(?:받|receiv|accept|catch)',line,re.I):
                        explicit.add('left' if match[1].lower() in ('왼손','left hand') else 'right')
                if len(explicit)==1:preferred=next(iter(explicit))
                if len(explicit)>1 or not free or explicit and preferred not in free:
                    if adjustments is not None:adjustments.append({'beat':index,'reason':'handover_hand_unavailable',
                        'subject':receiver['subject'],'prop':prop,'occupiedHands':sorted(occupied)})
                    continue
                if preferred not in free:preferred=next(iter(sorted(free)))
                donor.update(action='hold',target=prop,ownership='keep',motion=None,releaseTarget=None,
                             hand=held_hands.get(prop,donor.get('hand') or 'right'))
                receiver.update(action='hold',target=prop,ownership='transfer',releaseTarget=None,hand=preferred)
                if adjustments is not None:adjustments.append({'beat':index,'reason':'transfer_on_receiving_holder',
                    'prop':prop,'receiver':receiver['subject'],'before':before,'after':deepcopy([donor,receiver])})
        card = beat.get('card')
        excerpt = source_sections[card]['text'] if type(card) is int and 0 <= card < len(source_sections) else ''
        placement_changes = list(_restore_source_placement(actions, excerpt, subjects, owners, held_hands))
        if adjustments is not None:
            adjustments.extend({**row, 'beat': index} for row in placement_changes)
        handover_phases = {}
        for quote, giver, receiver, prop, phases in _schedule_source_handover(actions, excerpt, subjects, owners, held_hands, span):
            handover_phases.update((id(actions[i]), phase) for i, phase in phases.items())
            if adjustments is not None:
                adjustments.append({'beat': index, 'reason': 'source_handover_order', 'sourceQuote': quote,
                                    'subject': giver, 'receiver': receiver, 'prop': prop})
        expanded=[]
        for action_index, action in enumerate(actions):
            pair=(action.get('subject'),action.get('target'))
            if action.get('ownership') == 'release' and pair[1] in props and action.get('releaseTarget') == pair[1]:
                # A prop cannot be its own placement surface. Preserve the release itself.
                action['releaseTarget'] = None
            if action.get('action') == 'hold' and action.get('ownership') == 'release' and pair[1] in props:
                actor, prop = pair
                previous_hold = next((row for row in reversed(expanded) if row.get('subject') == actor
                                      and row.get('target') == prop and row.get('action') == 'hold'
                                      and row.get('ownership') != 'release'), None)
                hand = ((previous_hold.get('hand') or 'right') if previous_hold is not None
                        else held_hands.get(prop) if owners.get(prop) == actor else None)
                if hand is None and prop not in owners:
                    last_use = next((track for track in reversed(tracks) if track.get('target') == prop
                                     and track.get('hand') in ('left', 'right')), {})
                    if last_use.get('subject') == actor and last_use.get('ownership') == 'keep':
                        hand = last_use['hand']
                card = beat.get('card')
                excerpt = source_sections[card]['text'] if type(card) is int and 0 <= card < len(source_sections) else str(source_text or '')
                specified = action.get('hand')
                if (hand and hand != specified
                        and not re.search(r'왼손|오른손|\b(?:left|right)\s+hand\b', excerpt, re.I)
                        and not any(bimanual_hold_pair(action, later) for later in actions[action_index + 1:])):
                    if adjustments is not None:
                        adjustments.append({'beat': index, 'subject': actor, 'target': prop,
                                            'before': specified, 'after': hand,
                                            'reason': 'release_uses_current_holding_hand'})
                    action['hand'] = hand
            paired_release_follows = action.get('ownership') == 'release' and any(
                bimanual_hold_pair(action, later) for later in actions[action_index + 1:])
            if (action.get('action')=='hold' and action.get('ownership')=='release'
                    and pair[1] in props and pair not in possessed):
                # Proxy prerequisites do not teleport the prop or prove contact.
                reached=any(a.get('subject')==pair[0] and a.get('target')==pair[1]
                            and a.get('action')=='reach' and (a.get('hand') or 'right')==(action.get('hand') or 'right') for a in expanded)
                if not reached:expanded.append({**deepcopy(action),'action':'reach','ownership':None,'releaseTarget':None})
                expanded.append({**deepcopy(action),'ownership':'keep','releaseTarget':None})
                if adjustments is not None:adjustments.append({'beat':index,'subject':pair[0],'target':pair[1],
                    'reason':'release_acquisition_prerequisite','implementation':'approximation',
                    'validation':'requires_measured_grip_and_release_support'})
            expanded.append(action)
            if action.get('action')=='hold':
                if action.get('ownership') == 'release':
                    if not paired_release_follows:
                        possessed.discard(pair)
                else:
                    possessed.add(pair)
        actions=expanded
        gesture_slots=sequential_grasp_actions({**beat,'actions':actions},source=source_text,subjects=subjects)
        for action_index, action in enumerate(actions[:-1]):
            use = actions[action_index + 1]
            if (action_index not in gesture_slots or action_index + 1 not in gesture_slots
                    or action.get('action') != 'hold' or action.get('ownership') not in (None, 'keep')
                    or action.get('subject') != use.get('subject') or action.get('target') != use.get('target')):
                continue
            from .scene_ownership import source_pickup_use
            prop_row = next((row for row in subjects if row['id'] == action.get('target')), None)
            if prop_row is None or not source_pickup_use(prop_row, excerpt, use=use.get('action')):
                continue
            actor, prop = action['subject'], action['target']
            hand = action.get('hand') or use.get('hand')
            if not hand and owners.get(prop) == actor:
                hand = held_hands.get(prop)
            if not hand:
                occupied = {held_hands[item] for item, owner in owners.items() if owner == actor and item != prop}
                hand = next((candidate for candidate in ('right', 'left') if candidate not in occupied), None)
            if hand and use.get('hand') in (None, hand):
                action['hand'] = use['hand'] = hand
        primary = [a for a in actions if action_channel(a.get('action'))!='expression' and (
                   a.get('role') in ('performer', 'speaker') or
                   (a.get('role') is None and a.get('action') != 'idle'))]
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
        ordered_indices={actor:[i for i,a in enumerate(actions) if a.get('subject')==actor and (
            action_channel(a.get('action'),a.get('bodyPart')) in ('movement','posture') or i in gesture_slots)]
            for actor in sequential}
        mixed = ordered_mixed_phases({**beat, 'actions': actions}, source=source_text)
        for actor, indices in mixed.items():
            ordered_indices[actor] = sorted({*ordered_indices.get(actor, ()), *indices})
        expression_slots={}
        for action_index,action in enumerate(actions):
            if action_channel(action.get('action'))=='expression':
                expression_slots.setdefault(action['subject'],[]).append(action_index)
        for action_index,action in enumerate(actions):
            start, finish = cursor, end
            actor = action.get('subject')
            expression_indices=expression_slots.get(actor,())
            if action_index in expression_indices:
                slot=expression_indices.index(action_index)
                start,finish=cursor+span*slot/len(expression_indices),cursor+span*(slot+1)/len(expression_indices)
            elif actor in ordered_indices and action_index in ordered_indices[actor]:
                ordered = ordered_indices[actor]
                slot = ordered.index(action_index)
                has_leading_close = actions[ordered[0]].get('action') == 'close_book'
                weights = [3 if actor in mixed and not has_leading_close and action_channel(
                    actions[i].get('action'), actions[i].get('bodyPart')) == 'movement' else 1 for i in ordered]
                total = sum(weights)
                start = cursor + span * sum(weights[:slot]) / total
                finish = end if slot == len(weights) - 1 else cursor + span * sum(weights[:slot + 1]) / total
            elif action_index in gesture_slots:
                slot,count=gesture_slots[action_index]
                start = cursor + span * slot / count
                finish = end if slot == count - 1 else cursor + span * (slot + 1) / count
            if id(action) in handover_phases:
                lower, upper = handover_phases[id(action)]
                start, finish = cursor + span * lower, cursor + span * upper
            if (action.get('ownership')=='release' and action.get('releaseTarget')
                    and abs(finish-duration)<1e-9 and finish-start>=3/24):
                # Also covers a standalone release of an initially held prop.
                finish-=2/24
            tracks.append({**{k: deepcopy(v) for k, v in action.items() if k in _action['properties'] and k != 'role'},
                           'start': start, 'end': finish, 'sourceBeat': source_index,
                           'sourceCard':beat.get('card',0), 'channel': action_channel(action.get('action'),action.get('bodyPart'))})
            if (action.get('action') == 'hold' and action.get('ownership') in (None, 'keep')
                    and actor in humans and action.get('target') in props):
                prop = action['target']
                # Only a unique planned holder can authorize a later handover.
                if {person for person, item in possessed if item == prop} == {actor}:
                    owners[prop] = actor
                    held_hands[prop] = action.get('hand') or held_hands.get(prop, 'right')
                else:
                    owners.pop(prop, None)
                    held_hands.pop(prop, None)
            elif action.get('action')=='hold' and action.get('ownership')=='transfer':
                previous_owner=owners.get(action.get('target'))
                if previous_owner:possessed.discard((previous_owner,action['target']))
                owners[action.get('target')]=actor;held_hands[action.get('target')]=action.get('hand') or 'right'
            elif action.get('ownership')=='release' and owners.get(action.get('target'))==actor:
                owners.pop(action['target'],None);held_hands.pop(action['target'],None)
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
                               'start': cursor, 'end': shot_start, 'camera': intro_camera, 'sourceBeat': 0,
                               'sourceCard':introductions[0].get('card',0)})
            else:
                # A one-frame action cannot hold two shots: merge both cards.
                title = (intro_title + ' / ' + title)[:120]
                description, camera = intro_description, intro_camera
        scenes.append({'title': title, 'description': description, 'start': shot_start, 'end': end,
                       'camera': camera, 'sourceBeat': source_index,'sourceCard':beat.get('card',0)})
        for key in ('appearanceDefaults', 'appearanceChanges', 'continuity'):
            if beat.get(key): scenes[-1][key] = deepcopy(beat[key])
        shots = beat.get('cameraShots') or []
        total = sum(shot['weight'] for shot in shots)
        if shots and min((end-shot_start)*shot['weight']/total for shot in shots) < 1/24-1e-9:
            if adjustments is not None:
                adjustments.append({'beat':source_index, 'reason':'camera_phase_shorter_than_a_frame',
                    'status':'deferred', 'requestedShots':len(shots)})
            shots = []
        remaining_beats = len(beats) - index - 1
        shot_limit = SCENE_SCHEMA['properties']['scenes']['maxItems']
        if shots and len(scenes) - 1 + len(shots) + remaining_beats > shot_limit:
            if adjustments is not None:
                adjustments.append({'beat':source_index, 'reason':'camera_phase_execution_shot_limit',
                    'status':'deferred', 'requestedShots':len(shots)})
            shots = []
        if shots:
            parent = scenes.pop()
            scenes.extend(compile_camera_phases(parent, shots))
        cursor = end
    for requirement in source.get('requirements') or []:
        if not isinstance(requirement, dict) or requirement.get('kind') not in ('action', 'camera'):
            continue
        quote = requirement.get('sourceQuote')
        if not isinstance(quote, str) or quote not in (source_text or '') or not re.search(
                r'(?:몸(?:통)?|상체|\btorso\b|\bbody\b).{0,20}(?:정면|front(?:al)?\b)', quote, re.I):
            continue
        if re.search(r'정면.{0,8}(?:아닌|아니|금지|말고|제외|않)|\b(?:not|never|avoid)\b', quote, re.I):
            continue
        for shot in scenes:
            if shot['sourceBeat'] not in (requirement.get('beats') or []):
                continue
            camera = shot['camera']
            policy = camera['directionPolicy']
            if (policy['reference'] == 'subject' and policy['view'] == 'front' and 'offset' not in policy
                    and camera['focus'][0] in humans and camera['focus'][0] in (requirement.get('subjects') or [])):
                policy.update(frontAnchor='body', requireFacing=True)
    from .scene_intent import source_pan_reframe, source_scene_sections
    sections = source_scene_sections(source_text)
    pan_reframes = {}
    for shot in scenes:
        camera, card = shot['camera'], shot.get('sourceCard')
        if camera['movement'] != 'pan' or camera.get('interior') or type(card) is not int or not 0 <= card < len(sections):
            continue
        if card not in pan_reframes:
            pan_reframes[card] = source_pan_reframe(sections[card]['text'], subjects)
        reframe = pan_reframes[card]
        if reframe and camera['focus'] == [reframe[0]]:
            camera['directionPolicy']['panTarget'] = reframe[1]
    _apply_stage_front_camera(scenes, source_text)
    _resolve_object_actions(tracks, subjects, source.get('initialOwnership') or [], adjustments,
                            source_text=source_text)
    return {'description': source.get('description'), 'subjects': deepcopy(subjects),
            **({'flow':deepcopy(source['flow'])} if source.get('flow') else {}),
            **({'appearanceDefaults':deepcopy(source['appearanceDefaults'])} if source.get('appearanceDefaults') else {}),
            **({'initialOwnership':deepcopy(source['initialOwnership'])} if source.get('initialOwnership') else {}),
            'background': deepcopy(source.get('background')), 'tracks': tracks, 'scenes': scenes}


_FALLING = re.compile(r'떨어(?:진|지|져|졌|뜨리)|낙하|추락|\b(?:falls?|fell|falling|drop(?:s|ped|ping)?)\b', re.I)
_LAUNCHED = re.compile(r'던지|던진|던져|차서|발로\s*차|튀어|튕|\b(?:throws?|threw|thrown|toss\w*|kick\w*|bounc\w*)\b', re.I)


def normalize_gravity_drops(tracks, subjects, source, adjustments=None):
    """Keep source-backed passive falls out of the endpoint-fit throw solver."""
    from .scene_execution_links import _mentions_entity
    from .scene_intent import source_quote_match, source_scene_sections
    from ..scenario.sections import mask_dialogue

    props = {row['id']: row for row in subjects if row.get('kind') == 'prop'}
    sections = source_scene_sections(source)
    for row in tracks:
        motion = row.get('motion') or {}
        ident = row.get('subject')
        if (ident not in props or row.get('action') not in ('move', 'fly')
                or motion.get('mode') not in (None, 'linear', 'ballistic', 'drop')):
            continue
        quote = motion.get('evidence') or ''
        card = row.get('sourceCard')
        context = sections[card]['text'] if type(card) is int and 0 <= card < len(sections) else str(source or '')
        if (not source_quote_match(quote, context) or not _mentions_entity(quote, props[ident])
                or not _FALLING.search(quote) or re.search(r'않|말고|\b(?:not|never)\b', quote, re.I)
                or any(_LAUNCHED.search(line) and _mentions_entity(line, props[ident])
                       for line in re.split(r'[.!?;\n]+', mask_dialogue(context)))):
            continue
        if any(t.get('target') == ident and t.get('action') in ('throw_arm', 'kick', 'kick_left', 'swing_equipment')
               and t['start'] <= row['start'] < t['end'] for t in tracks):
            continue
        before = deepcopy(row)
        row.update(action='move', motion={**motion, 'mode': 'drop'})
        row.pop('motionPath', None)
        for release in tracks:
            if (release.get('target') == ident and release.get('ownership') == 'release'
                    and abs(release['start'] - row['start']) <= 1 / 24 and release.get('releaseTarget')):
                support = release['releaseTarget']
                release['releaseTarget'] = None
                if adjustments is not None:
                    adjustments.append({'reason': 'gravity_drop_replaces_placement', 'subject': ident,
                                        'before': support, 'sourceQuote': quote})
        if adjustments is not None and row != before:
            adjustments.append({'reason': 'source_backed_gravity_drop', 'subject': ident,
                                'before': before, 'after': deepcopy(row), 'sourceQuote': quote})


def _resolve_object_actions(tracks, subjects, ownership, adjustments, *, source_text=None):
    """Compile object paths and leave controlled placement to the confirmed grip."""
    from .scene_relations import source_has_coordinates
    from .scene_state import _support_contains
    from ..resources.scene_props import scene_anchor_definitions, scene_support_is_planar
    from ..resources.scene_motion import _scene_rotate_xy

    normalize_gravity_drops(tracks, subjects, source_text, adjustments)
    by_id = {row['id']: row for row in subjects}
    redundant = set()
    for index, row in enumerate(tracks):
        if row.get('motion') is not None and not isinstance(row['motion'], dict):
            continue
        motion = row.get('motion') or {}
        if (row.get('action') != 'move' or by_id.get(row['subject'], {}).get('kind') != 'prop'
                or row.get('target') or motion.get('reference') not in (None, 'absolute')
                or motion.get('mode') not in (None, 'slow', 'linear') or motion.get('evidence')
                or source_has_coordinates(source_text, row['position'], source_text)):
            continue
        releases = [track for track in tracks if track.get('target') == row['subject']
                    and track.get('ownership') == 'release' and track.get('releaseTarget') in by_id
                    and track['start'] == row['start'] and abs(track['end'] - row['end']) <= 2 / 24 + 1e-8]
        if len(releases) != 1:
            continue
        release = releases[0]
        support = by_id[release['releaseTarget']]
        holders = {(link.get('owner'), link.get('hand')) for link in ownership if link.get('prop') == row['subject']}
        if (not holders or any(owner != release['subject'] or release.get('hand') not in (None, hand)
                               for owner, hand in holders)
                or not scene_support_is_planar(support) or not _support_contains(support, row['position'])):
            continue
        redundant.add(index)
        if adjustments is not None:
            adjustments.append({'beat': row.get('sourceBeat'), 'subject': row['subject'],
                                'reason': 'placement_owns_prop_path', 'before': deepcopy(row),
                                'representedBy': deepcopy(release)})
    tracks[:] = [row for index, row in enumerate(tracks) if index not in redundant]
    relative = [row for row in tracks if isinstance(row.get('motion'), dict)
                and row['motion'].get('mode') in OBJECT_FLIGHT_MODES
                and row['motion'].get('reference') == 'target'
                and by_id.get(row['subject'], {}).get('kind') == 'prop'
                and row['action'] in ('move', 'fly')]
    unresolved = {id(row) for row in relative}
    motion_plan = {'subjects': subjects, 'tracks': sorted(tracks, key=lambda row: row['start'])}
    referenced_props = {row['subject'] for row in tracks if isinstance(row.get('motion'), dict)
                        and row['motion'].get('mode') in OBJECT_FLIGHT_MODES}
    for row in sorted(relative, key=lambda row: row['start']):
        target = row.get('target')
        if (not isinstance(target, str) or target not in by_id or target == row['subject']
                or target in referenced_props):
            continue
        available = {**motion_plan, 'tracks': [track for track in motion_plan['tracks']
                                               if id(track) not in unresolved]}
        origin = linked_root_sample(available, row['subject'], row['start'])['position']
        destination = linked_root_sample(available, target, row['end'])['position'][:]
        if row['motion']['mode'] in ('bounce', 'roll'):
            destination[2] = origin[2]
        elif anchor := scene_anchor_definitions(by_id[target]).get('trajectory_target'):
            heading = linked_root_sample(available, target, row['end'])['yaw']
            anchor = [a*b for a,b in zip(anchor, by_id[target]['size'])]
            destination = [a+b for a,b in zip(destination, _scene_rotate_xy(anchor, heading))]
            destination[2] -= by_id[row['subject']]['size'][2] / 2
        if row['motion']['mode'] == 'ballistic':
            impulses = [track for track in tracks if track.get('target') == row['subject']
                        and track['action'] == 'throw_arm' and track['start'] <= row['start'] < track['end']]
            if len(impulses) == 1 and row['end'] - row['start'] > 1.5:
                impulse = impulses[0]
                launch = row['start'] + min(.5, (impulse['end'] - impulse['start']) / 4)
                flight = min(1.4, max(.65, math.dist(origin, destination) / 7))
                row.update(start=launch, end=min(row['end'], launch + flight))
        before = deepcopy(row['motion'])
        stationary = math.dist(origin, destination) <= 1e-6
        row['position'] = destination
        row['motion'] = {**before, 'reference': 'absolute', 'distance': None}
        if stationary:
            row['motion']['mode'] = None
        unresolved.remove(id(row))
        if adjustments is not None:
            adjustments.append({'beat': row.get('sourceBeat'), 'subject': row['subject'], 'target': target,
                                'reason': ('object_motion_destination_unchanged' if stationary
                                           else 'object_motion_resolved_to_target'),
                                'status': 'deferred' if stationary else 'resolved', 'before': before,
                                'after': row['motion'], 'endpoint': destination})
    for row in tracks:
        target = row.get('target')
        if row['action'] != 'swing_equipment' or target not in referenced_props or row.get('interactionTarget'):
            continue
        tools = [link for link in ownership if link.get('owner') == row['subject']
                 and link.get('prop') in by_id and link['prop'] != target
                 and scene_prop_key(by_id[link['prop']].get('label')) in SWING_TOOL_KEYS
                 and row.get('hand') in (None, link.get('hand'))]
        if len(tools) != 1:
            continue
        tool = tools[0]
        row.update(target=tool['prop'], interactionTarget=target, hand=tool['hand'])
        if adjustments is not None:
            adjustments.append({'beat':row.get('sourceBeat'), 'subject':row['subject'], 'target':target,
                                'tool':tool['prop'], 'reason':'registered_swing_tool_bound'})


def compile_camera_phases(scene, shots):
    """Split the camera coverage while retaining the parent scene's outer boundaries."""
    start, end = scene['start'], scene['end']
    total = sum(shot['weight'] for shot in shots)
    compiled = []
    at = start
    for index, shot in enumerate(shots):
        last = index == len(shots) - 1
        finish = end if last else at + (end - start) * shot['weight'] / total
        setup = shot['camera']
        camera = {key: deepcopy(value) for key, value in setup.items() if key in CAMERA['properties']}
        camera['directionPolicy'] = camera_execution_policy(setup, camera['focus'])
        row = {**deepcopy(scene), 'start': at, 'end': finish, 'camera': camera}
        # Entry styling and end-state goals belong to the parent boundaries.
        if index:
            row.pop('appearanceDefaults', None)
            row.pop('appearanceChanges', None)
        if not last:
            row.pop('continuity', None)
        compiled.append(row)
        at = finish
    return compiled


def _apply_stage_front_camera(scenes, source_text):
    from .scene_intent import source_scene_sections

    source_text = source_text or ''
    parts = re.split(r'(?im)^\s*(?:#{1,6}\s*)?(?:추가\s*요청사항|additional requirements)\s*[:：]\s*',
                     source_text)
    sections = source_scene_sections(parts[0])
    first_heading = sections[0]['heading'] if sections else ''
    preamble = parts[0].split(first_heading, 1)[0] if first_heading else parts[0]

    def wants_stage_front(text):
        for line in text.splitlines():
            if re.search(r'정면.{0,10}(?:아닌|아니라|금지|제외|않)|\b(?:not|no|avoid)\b', line, re.I):
                continue
            if re.search(
                r'카메라(?:는|가|의\s*(?:위치|각도)|\s*위치)?\s*[:：]?\s*정면'
                r'|정면\s*(?:카메라|(?:미디엄\s*)?샷|구도|촬영)'
                r'|\b(?:front[- ]facing camera|camera\s+(?:is\s+)?(?:directly\s+)?(?:in front|frontal)'
                r'|frontal (?:shot|camera))\b', line, re.I
            ):
                return True
        return False

    globally_front = wants_stage_front(parts[-1] if len(parts) > 1 else preamble)
    for shot in scenes:
        camera = shot['camera']
        card = shot.get('sourceCard')
        if camera.get('interior'):
            continue
        if not globally_front and not (type(card) is int and 0 <= card < len(sections)
                                       and wants_stage_front(sections[card]['text'])):
            continue
        policy = {'reference': 'world', 'view': 'front', 'allowOcclusion': False}
        if camera['movement'] == 'pan':
            if target := camera['directionPolicy'].get('panTarget'):
                policy['panTarget'] = target
            camera.update(end_azimuth=camera['end_azimuth'] - camera['azimuth'],
                          azimuth=0, directionPolicy=policy)
        else:
            camera.update(azimuth=0, end_azimuth=0, directionPolicy={**policy, 'stageFront': True})


def camera_execution_policy(camera, focus):
    """Compile semantic direction separately from world azimuth; no AI fields added."""
    evidence = str(camera.get('directionEvidence') or '')
    occlusion = bool(re.search(r'의도.*가림|가려.*촬영|어깨\s*너머|over.the.shoulder|deliberate\s+occlusion|intentionally\s+occlud', evidence, re.I))
    numeric = bool(re.search(r'방위각|azimuth|월드|world|(?:-?\d+(?:\.\d+)?)\s*(?:도|degrees?|°)', evidence, re.I))
    views=[]
    for view,pattern in [('front',r'정면|front\s+view'),('back',r'후면|뒷모습|뒤통수|등\s*뒤|rear\s+view|back\s+view|from\s+behind'),
                         ('side',r'측면|옆\s*(?:모습|얼굴)|side\s+view|profile')]:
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
        return {'reference':'world','view':'any','allowOcclusion':occlusion, 'lockAzimuth': numeric}
    if type(camera.get('azimuth')) in (int, float) and (not views or view in ('side', 'back')) and not relative:
        policy = {'reference': 'world', 'view': view if views else 'any', 'allowOcclusion': False}
        if (camera.get('movement') not in ('locked', 'pan') and type(camera.get('end_azimuth')) in (int, float)
                and camera['end_azimuth'] != camera['azimuth']):
            policy['authoredViewPath'] = True
        return policy
    policy = {'reference':'subject' if len(focus)==1 else 'group', 'view':view, 'allowOcclusion':False}
    if not views:
        policy['requireFacing'] = False
    return policy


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
