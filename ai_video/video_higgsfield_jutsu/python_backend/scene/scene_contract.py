"""Data-only scene direction. No model-provided Python or remote tool arguments."""
import copy
import math
import re
from .contract_validation import contract_issues, preserve_optional_fields

from ..resources.scene_motion import ARM_ACTIONS, EXPRESSION_ACTIONS, HEAD_ACTIONS, PAIR_ACTIONS, PROP_ACTIONS, independent_gesture_pair

HUMAN_POSTURES = ('sit', 'crouch', 'stand_up', 'kneel', 'lie_prone', 'lean', 'bend', 'sit_up', 'press_pedal')
HUMAN_GESTURES = ('bow', 'salute', 'handshake', 'push', 'pull', 'arms_up', 'kick_left', 'stomp_left', 'step_side', 'step_back', 'foot_tap')
ACTIONS = HUMAN_GESTURES + HUMAN_POSTURES + HEAD_ACTIONS + ARM_ACTIONS + PROP_ACTIONS + EXPRESSION_ACTIONS + ('idle', 'speak', 'walk', 'run', 'wave', 'wave_both', 'hand_heart', 'clap', 'kick', 'stomp', 'dance', 'raise_hand', 'point', 'reach', 'hold',
           'slap', 'turn', 'jump', 'fall', 'lie_down', 'fly', 'move')
KINDS = ('human', 'quadruped', 'bird', 'prop')
FRAMINGS = ('wide', 'full', 'medium', 'close')
MOVEMENTS = ('locked', 'track', 'orbit', 'push', 'pull', 'zoom_in', 'zoom_out', 'pan', 'tilt', 'handheld')


def obj(properties):
    return {'type': 'object', 'properties': properties, 'required': list(properties),
            'additionalProperties': False}


def array(items):
    return {'type': 'array', 'items': items}


TEXT = {'type': 'string'}
NUMBER = {'type': 'number'}
CAMERA_ELEVATION = {**NUMBER, 'minimum': -45, 'maximum': 89}
VECTOR = {**array(NUMBER), 'minItems': 3, 'maxItems': 3}
CAMERA = obj({'focus': array(TEXT), 'framing': {'type': 'string', 'enum': list(FRAMINGS)},
              'movement': {'type': 'string', 'enum': list(MOVEMENTS)},
              'azimuth': NUMBER, 'end_azimuth': NUMBER, 'elevation': CAMERA_ELEVATION})
# Optional for archived scenes; strict authored directions require transition.
CAMERA['properties']['transition'] = {'type': 'string', 'enum': ['cut', 'continuous']}
CAMERA['properties']['end_elevation'] = CAMERA_ELEVATION
# Server-owned execution intent; deliberately excluded from the model's wire schema.
CAMERA['properties']['directionPolicy'] = obj({
    'reference': {'type':'string','enum':['world','subject','group']},
    'view': {'type':'string','enum':['front','back','side','any']},
    'allowOcclusion': {'type':'boolean'},
})
CAMERA['properties']['directionPolicy']['properties']['offset'] = NUMBER
CAMERA['properties']['directionPolicy']['properties']['requireFacing'] = {'type': 'boolean'}
CAMERA['properties']['directionPolicy']['properties']['stageFront'] = {'type': 'boolean'}
CAMERA['properties']['directionPolicy']['properties']['frontAnchor'] = {'type': 'string', 'enum': ['body']}
CAMERA['properties']['directionPolicy']['properties']['lockPosition'] = {'type': 'boolean'}
CAMERA['properties']['directionPolicy']['properties']['lockAzimuth'] = {'type': 'boolean'}
CAMERA['properties']['directionPolicy']['properties']['panTarget'] = TEXT
CAMERA['properties']['directionPolicy']['properties']['panSettleEarly'] = {'type': 'boolean'}
CAMERA['properties']['directionPolicy']['properties']['authoredViewPath'] = {'type': 'boolean'}
CAMERA['properties']['directionPolicy']['properties']['reframeAtStart'] = {'type': 'boolean'}
CAMERA['properties']['directionPolicy']['properties']['propDetail'] = {'type': 'boolean'}
CAMERA['properties']['directionPolicy']['properties']['handDetail'] = {'type': 'boolean'}
CAMERA['properties']['directionPolicy']['properties']['followHeading'] = {'type': 'boolean'}
CAMERA['properties']['directionPolicy']['properties']['rearPullback'] = {'type': 'boolean'}
CAMERA['properties']['directionPolicy']['properties']['exitSubject'] = TEXT
CAMERA['properties']['directionPolicy']['properties']['exitStart'] = NUMBER
CAMERA['properties']['directionPolicy']['properties']['absentSubject'] = TEXT

SCENE_SCHEMA = obj({
    'description': TEXT,
    'subjects': array(obj({'id': TEXT, 'label': TEXT, 'kind': {'type': 'string', 'enum': list(KINDS)},
                           'shape': {'type': 'string', 'enum': ['box', 'sphere', 'cylinder']},
                           'color': VECTOR, 'size': VECTOR, 'position': VECTOR, 'yaw': NUMBER})),
    'tracks': array(obj({'subject': TEXT, 'action': {'type': 'string', 'enum': list(ACTIONS)},
                         'start': NUMBER, 'end': NUMBER, 'position': VECTOR, 'yaw': NUMBER,
                         'target': {'type': ['string', 'null']}})),
    'scenes': array(obj({'title': TEXT, 'description': TEXT, 'start': NUMBER, 'end': NUMBER,
                         'camera': CAMERA})),
    'background': VECTOR,
})
SCENE_SCHEMA['properties']['tracks']['items']['properties']['eventIds'] = array(TEXT)
SCENE_SCHEMA['properties']['subjects'].update(minItems=1, maxItems=24)
for timing_field in ('signalSwitchAt','doorOpenAt','doorOpenDuration','doorCloseAt','doorCloseDuration'):
    SCENE_SCHEMA['properties']['subjects']['items']['properties'][timing_field]={
        'type':'number','minimum':0,'maximum':120}
SCENE_SCHEMA['properties']['subjects']['items']['properties']['doorInitialOpen']={'type':'boolean'}
SCENE_SCHEMA['properties']['subjects']['items']['properties']['bookInitialOpen']={'type':'boolean'}
SCENE_SCHEMA['properties']['subjects']['items']['properties']['propType'] = TEXT
SCENE_SCHEMA['properties']['subjects']['items']['properties']['geometryRole'] = {
    'type': 'string', 'enum': ['physical', 'region'],
}
SCENE_SCHEMA['properties']['subjects']['items']['properties']['geometryLocked']={'type':'boolean'}
SCENE_SCHEMA['properties']['subjects']['items']['properties']['floorContact']={'type':'boolean'}
SCENE_SCHEMA['properties']['subjects']['items']['properties']['floorContactUntil']={'type':'number','minimum':0}
SCENE_SCHEMA['properties']['subjects']['items']['properties']['sizeMode']={'type':'string','enum':['scale','dimensions']}
# Server-owned spatial references, carried into runtime protection/validation, never AI direction fields.
SCENE_SCHEMA['properties']['spatialContext'] = obj({
    'relations': array(obj({'subject':TEXT,'target':TEXT,'kind':TEXT,'scope':TEXT,'referenceFrame':TEXT})),
    'setGeometry': obj({
        'floorBounds': {**array(NUMBER), 'minItems': 4, 'maxItems': 4},
        'floorGrade': obj({'startY': NUMBER, 'slope': {'type': 'number', 'minimum': 0, 'maximum': .35}}),
        'walls': array(obj({'center': VECTOR, 'size': VECTOR})),
        'areas': array(obj({'id': TEXT, 'label': TEXT, 'kind': TEXT, 'bounds': {**array(NUMBER), 'minItems': 4, 'maxItems': 4},
                            'source': TEXT, 'sourceQuote': TEXT, 'imageId': TEXT})),
        'environmentRefs': array({**obj({'id':TEXT,'area':TEXT,'fitInShot':{'type':'boolean'},
                                                     'fitSideLocked':{'type':'boolean'}}),
                                  'required': ['id', 'area']}),
        'environment': array(obj({'id': TEXT, 'label': TEXT, 'area': TEXT, 'kind': TEXT,
                                  'position': VECTOR, 'shape': TEXT, 'size': VECTOR, 'color': VECTOR,
                                  'detail': {'type': ['string', 'null']}, 'source': TEXT,
                                  'sourceQuote': TEXT, 'imageId': TEXT})),
        'camera': array(obj({'sourceCard': {'type': 'integer'}, 'area': TEXT, 'mode': TEXT,
                             'origin': VECTOR, 'target': VECTOR, 'actorHold': NUMBER})),

    }),
})
SCENE_SCHEMA['properties']['spatialContext']['properties']['setGeometry']['properties']['camera']['items']['properties']['targetId'] = TEXT
_room_rect = {**array(NUMBER), 'minItems': 4, 'maxItems': 4}
SCENE_SCHEMA['properties']['spatialContext']['properties']['connectedStage'] = obj({
    'rooms': {'type': 'object', 'additionalProperties': _room_rect},
    'connections': array(obj({'id': TEXT, 'from': TEXT, 'to': TEXT,
                             'aperture': {**array({**array(NUMBER), 'minItems': 2, 'maxItems': 2}),
                                          'minItems': 2, 'maxItems': 2},
                             'vertical': {**array(NUMBER), 'minItems': 2, 'maxItems': 2}})),
})
SCENE_SCHEMA['properties']['spatialContext']['required'] = []
SCENE_SCHEMA['properties']['spatialContext']['properties']['setGeometry']['required'] = ['floorBounds', 'walls']
# Optional for archived executions; required by the new authored wire schema.
SCENE_SCHEMA['properties']['subjects']['items']['properties']['initialState'] = obj({
    'posture': {'type':['string','null'], 'enum':[None,'standing','sitting','floor_sitting','crouching','lying_down','prone','kneeling']},
    'facingTarget': {'type':['string','null']},
})
SCENE_SCHEMA['properties']['subjects']['items']['properties']['initialState']['properties']['supportTarget'] = TEXT
SCENE_SCHEMA['properties']['subjects']['items']['properties']['initialState']['properties']['facingPart']={
    'type':['string','null'],'enum':[None,'body','head']}
SCENE_SCHEMA['properties']['tracks'].update(maxItems=160)
SCENE_SCHEMA['properties']['scenes'].update(minItems=1, maxItems=40)
CAMERA['properties']['focus'].update(minItems=1, maxItems=24)
# Optional for legacy tracks; new authored directions receive deterministic channels.
SCENE_SCHEMA['properties']['tracks']['items']['properties']['channel'] = {'type': 'string', 'enum': ['movement', 'posture', 'gesture', 'vocal', 'gaze', 'expression']}
SCENE_SCHEMA['properties']['tracks']['items']['properties']['bowAngle'] = {'type': 'number', 'minimum': 0, 'maximum': 90}
SCENE_SCHEMA['properties']['tracks']['items']['properties'].update({
    'bodyPart':{'type':['string','null'],'enum':[None,'body','head']},
    'tracking':{'type':['string','null'],'enum':[None,'once','continuous']},
    'headAngle':{'type':['number','null'],'minimum':-70,'maximum':70},
    'handPosition':{**VECTOR,'type':['array','null']},

    'motion':{**obj({'reference':{'type':'string','enum':['absolute','target']},
        'distance':{'type':['number','null'],'minimum':0},
        'evidence':{'type':['string','null']}}),'type':['object','null']},
    'hand':{'type':['string','null'],'enum':[None,'left','right']},
    'ownership':{'type':['string','null'],'enum':[None,'keep','release','transfer']},
    'releaseTarget':{'type':['string','null']},
    'interactionTarget':{'type':['string','null']},

})
SCENE_SCHEMA['properties']['initialOwnership']=array(obj({'prop':TEXT,'owner':TEXT,
    'hand':{'type':'string','enum':['left','right']},'evidence':TEXT}))
SCENE_SCHEMA['properties']['executionConstraints']=obj({'distances':array(obj({
    'subject':TEXT,'target':TEXT,'distance':NUMBER}))})
SCENE_SCHEMA['properties']['tracks']['items']['properties']['initialPosture'] = {'type': 'boolean'}
SCENE_SCHEMA['properties']['tracks']['items']['properties']['locomotionPosture'] = {
    'type': 'string', 'enum': ['crouch'],
}
SCENE_SCHEMA['properties']['tracks']['items']['properties']['motion']['properties']['mode']={
    'type':['string','null'],'enum':[None,'approach','follow','alongside','pass_by','retreat','slow','backward','sideways','detour','stairs_up','stairs_down','ramp','path_follow','within_area','around_object','linear','ballistic','drop','bounce','roll','dribble']}
SCENE_SCHEMA['properties']['tracks']['items']['properties']['motionPath'] = {
    **array({'type':'array','items':{'type':'number','minimum':-50,'maximum':50},'minItems':3,'maxItems':3}),
    'minItems':1,'maxItems':32,
}
SCENE_SCHEMA['properties']['tracks']['items']['properties']['faceCamera'] = {'type': 'boolean'}
SCENE_SCHEMA['properties']['tracks']['items']['properties']['faceCameraTurnFraction'] = {
    'type': 'number', 'minimum': 0, 'maximum': 1,
}
SCENE_SCHEMA['properties']['tracks']['items']['properties']['fixturePose']={
    'type':'object','properties':{
        'pitch':{'type':'number','minimum':-180,'maximum':180},
        'roll':{'type':'number','minimum':-180,'maximum':180},
        'widthScale':{'type':'number','minimum':.08,'maximum':2.},
    },'additionalProperties':False,
}


# Presentation intent is kept separate from measured transforms and voice identity.
APPEARANCE_RECORD = obj({'subject': TEXT, 'attributes': array(obj({'name': TEXT, 'value': TEXT}))})
APPEARANCE_CHANGE = copy.deepcopy(APPEARANCE_RECORD)
APPEARANCE_CHANGE['properties']['sourceQuote'] = TEXT
APPEARANCE_CHANGE['required'].append('sourceQuote')
SCENE_SCHEMA['properties']['appearanceDefaults'] = array(APPEARANCE_RECORD)
SCENE_SCHEMA['properties']['scenes']['items']['properties'].update({
    'appearanceDefaults': array(APPEARANCE_RECORD), 'appearanceChanges': array(APPEARANCE_CHANGE),
})
FLOW = obj({'initialContext':TEXT, 'finalContext':TEXT})
CONTINUITY = obj({'mode':{'type':'string','enum':['continue','time_jump','location_change']},
    'sourceQuote':{'type':['string','null']}, 'outcome':TEXT,
    'endStates':array(obj({'subject':TEXT, 'position':{**VECTOR,'type':['array','null']},
        'target':{'type':['string','null']}, 'offset':{**VECTOR,'type':['array','null']}, 'sourceQuote':TEXT}))})
# Sparse, source-authored possession goals. Older stored scenes omit this field.
CONTINUITY['properties']['heldAfter'] = array(obj({'owner': TEXT, 'prop': TEXT, 'sourceQuote': TEXT}))
SCENE_SCHEMA['properties']['flow'] = FLOW
SCENE_SCHEMA['properties']['scenes']['items']['properties']['continuity'] = CONTINUITY
SCENE_SCHEMA['properties']['flowResolution'] = {'type':'object'}
SCENE_SCHEMA['properties']['tracks']['items']['properties']['flowOwned'] = {'type':'boolean'}
SCENE_SCHEMA['properties']['tracks']['items']['properties']['pickupSupport'] = TEXT
SCENE_SCHEMA['properties']['tracks']['items']['properties']['releasePosition'] = VECTOR
SCENE_SCHEMA['properties']['tracks']['items']['properties']['sourceItem'] = TEXT
SCENE_SCHEMA['properties']['tracks']['items']['properties']['placementReference'] = TEXT
SCENE_SCHEMA['properties']['tracks']['items']['properties']['sourceCard'] = {'type':'integer','minimum':0}
SCENE_SCHEMA['properties']['scenes']['items']['properties']['sourceCard'] = {'type':'integer','minimum':0}
SCENE_SCHEMA['properties']['tracks']['items']['properties']['passage'] = obj({
    'boundary': TEXT, 'sourceQuote': TEXT, 'direction': {'type':'string','enum':['inward','outward','across']},
    'orientation': {'type':'integer','enum':[-1,1]}, 'startPosition': VECTOR, 'endPosition': VECTOR,
})


CAMERA['properties']['interior']=obj({'parent':TEXT,'anchor':TEXT})
SCENE_SCHEMA['properties']['executionLinks']=obj({
    'attachments':array(obj({'subject':TEXT,'parent':TEXT,'offset':VECTOR,'yawOffset':NUMBER,'start':NUMBER,'end':NUMBER})),
    'contacts':array(obj({'subject':TEXT,'target':TEXT,'hand':{'type':'string','enum':['left','right']},'anchor':TEXT,'start':NUMBER,'end':NUMBER,'tolerance':NUMBER})),
    'requirements':array(obj({'kind':TEXT,'subject':TEXT,'target':{'type':['string','null']},'start':NUMBER,'end':NUMBER})),
})
SCENE_SCHEMA['properties']['executionLinks']['properties']['duration']=NUMBER
SCENE_SCHEMA['properties']['executionLinks']['properties']['requirements']['items']['properties']['expectedDistance']=NUMBER
SCENE_SCHEMA['properties']['executionLinks']['properties']['attachments']['items']['properties']['anchor']=TEXT


def action_channel(action, body_part=None):
    if action in EXPRESSION_ACTIONS:
        return 'expression'
    if action in HEAD_ACTIONS or action=='turn' and body_part=='head':
        return 'gaze'
    if action == 'speak':
        return 'vocal'
    if action in HUMAN_POSTURES + ('lie_down',):
        return 'posture'
    if action in ARM_ACTIONS + PROP_ACTIONS + ('bow', 'wave', 'wave_both', 'hand_heart', 'clap', 'raise_hand', 'point', 'reach', 'hold', 'slap', 'salute', 'handshake', 'push', 'pull', 'arms_up'):
        return 'gesture'
    return 'movement'


for _name in ('tracks', 'scenes'):
    SCENE_SCHEMA['properties'][_name]['items']['properties']['sourceBeat'] = {'type': 'integer', 'minimum': 0}


class SceneValidationError(ValueError):
    """All independently detectable issues from one unchanged scene candidate."""

    def __init__(self, issues):
        self.issues = issues
        self.invalid_physical_size = any(issue.get('kind') == 'invalid_physical_size' for issue in issues)
        super().__init__('Scene validation failed:\n' + '\n'.join(
            f"{index}. {issue['path']}: {issue['message']}" for index, issue in enumerate(issues, 1)))


MAX_PHYSICAL_SIZE = 20
MAX_SAND_FOOTPRINT = 50


def physical_size_maximum(subject, axis):
    if axis < 2 and subject.get('kind') == 'prop' and subject.get('sizeMode') == 'dimensions':
        from ..resources.scene_props import scene_environment_type, scene_prop_key
        if scene_prop_key(subject) == 'sand':
            return MAX_SAND_FOOTPRINT
        size = subject.get('size')
        if (subject.get('shape') == 'box' and isinstance(size, list) and len(size) == 3
                and type(size[2]) in (int, float) and 0 < size[2] <= .5
                and scene_environment_type(subject) in ('floor', 'road', 'terrain')):
            return MAX_SAND_FOOTPRINT
    return MAX_PHYSICAL_SIZE


def physical_size_issues(subjects):
    """Dimensions and rig scales must be positive; thin props are not 5cm thick."""
    issues = []
    for index, subject in enumerate(subjects if isinstance(subjects, list) else []):
        if not isinstance(subject, dict):
            continue
        size = subject.get('size')
        if not isinstance(size, list) or len(size) != 3:
            continue  # The structural contract handles missing/malformed vectors.
        for axis, value in enumerate(size):
            maximum = physical_size_maximum(subject, axis)
            if type(value) in (int, float) and math.isfinite(value) and 0 < value <= maximum:
                continue
            ident, label = subject.get('id'), subject.get('label')
            issues.append({'path':f'subjects[{index}].size[{axis}]', 'kind':'invalid_physical_size',
                'subjectId':ident, 'label':label, 'value':value, 'sizeMode':subject.get('sizeMode'),
                'expected':{'exclusiveMinimum':0,'maximum':maximum},
                'message':f'physical size must be finite and 0 < size <= {maximum}; object={ident} ({label}), value={value}; cannot infer geometry or group membership'})
    return issues

def validate_physical_sizes(subjects):
    issues = physical_size_issues(subjects)
    if issues:
        raise SceneValidationError(issues)


DESTINATION_PROP_ACTIONS = ('write', 'pour', 'chop', 'use_cooking_tool', 'toast', 'swing_equipment')
MAX_PREVIS_HUMANS = 15


def cast_capacity_issues(count, *, path='subjects'):
    if count <= MAX_PREVIS_HUMANS:
        return []
    return [{'path': path, 'kind': 'cast_capacity', 'count': count, 'limit': MAX_PREVIS_HUMANS,
             'message': f'인원 {count}명이 프리비즈 최대 인원 {MAX_PREVIS_HUMANS}명을 초과합니다.'}]


def validate_scene(value, duration, scene_count=None):
    """Collect structural and semantic errors before requesting a model revision."""
    issues = []

    def fail(path, message):
        issue = {'path': path, 'message': message}
        if issue not in issues:
            issues.append(issue)

    def finite(v):
        return type(v) in (int, float) and math.isfinite(v)

    def number(v, low, high, path):
        if finite(v) and not low <= v <= high:
            fail(path, 'finite number in ' + str((low, high)))

    def vector(v, low, high, path):
        if isinstance(v, list):
            for i, item in enumerate(v):
                number(item, low, high, f'{path}[{i}]')

    def text(v, maximum, path):
        if isinstance(v, str) and (not v.strip() or len(v) > maximum):
            fail(path, 'nonempty bounded text required')

    def rows(key):
        raw = value.get(key)
        return enumerate(raw) if isinstance(raw, list) else []

    issues.extend(contract_issues(value, SCENE_SCHEMA))
    if not isinstance(value, dict):
        raise SceneValidationError(issues)
    text(value.get('description'), 8000, 'description')
    vector(value.get('background'), 0, 1, 'background')
    ids, kinds, regions = set(), {}, set()
    issues.extend(cast_capacity_issues(sum(isinstance(row, dict) and row.get('kind') == 'human'
                                          for _, row in rows('subjects'))))
    for i, s in rows('subjects'):
        if not isinstance(s, dict):
            continue
        path = f'subjects[{i}]'
        ident = s.get('id')
        if isinstance(ident, str):
            if not re.fullmatch(r'[A-Za-z][A-Za-z0-9_]{0,47}', ident) or ident in ids:
                fail(path + '.id', 'subject id must be unique ASCII identifier')
            ids.add(ident)
            kinds[ident] = s.get('kind')
        if 'propType' in s:
            from ..resources.scene_props import CATALOG
            prop_type = s['propType']
            if (s.get('kind') != 'prop' or not isinstance(prop_type, str)
                    or prop_type not in CATALOG and prop_type not in ('generic','floor','road','ceiling','terrain','room')):
                fail(path + '.propType', 'registered execution prop type required')
        if s.get('geometryRole') == 'region':
            if isinstance(ident, str):
                regions.add(ident)
            if (s.get('kind') != 'prop' or 'propType' in s or s.get('floorContact')
                    or s.get('sizeMode') != 'dimensions'):
                fail(path + '.geometryRole', 'a region requires local dimensions and has no physical prop type or floor contact')
        text(s.get('label'), 120, path + '.label')
        for key, low, high in (('color', 0, 1), ('position', -50, 50)):
            vector(s.get(key), low, high, path + '.' + key)
        pos = s.get('position')
        if isinstance(pos, list) and len(pos) > 2 and finite(pos[2]) and pos[2] < 0:
            fail(path + '.position[2]', 'subject position.z must be at or above ground')
        number(s.get('yaw'), -720, 720, path + '.yaw')
    issues.extend(physical_size_issues(value.get('subjects')))
    links=value.get('executionLinks') if isinstance(value.get('executionLinks'),dict) else {}
    attachments = []
    for n,row in enumerate(links.get('attachments',[]) if isinstance(links.get('attachments',[]),list) else []):
        if not isinstance(row,dict):
            continue
        child,parent=row.get('subject'),row.get('parent')
        if not isinstance(child,str) or not isinstance(parent,str):
            continue
        if child not in ids or parent not in ids or child == parent or {child, parent} & regions:
            fail(f'executionLinks.attachments[{n}]','invalid parent reference')
            continue
        start,end=row.get('start'),row.get('end')
        if not finite(start) or not finite(end) or not 0<=start<end<=duration:
            fail(f'executionLinks.attachments[{n}]','invalid interval')
            continue
        attachments.append((start,end,child,parent))
    for moment in sorted({start for start,_,_,_ in attachments}):
        parent_map={}
        for start,end,child,parent in attachments:
            if start<=moment<end:
                if child in parent_map:
                    fail('executionLinks.attachments','overlapping parent intervals')
                parent_map[child]=parent
        for node in parent_map:
            seen=set()
            while node in parent_map:
                if node in seen:
                    fail('executionLinks.attachments','attachment_cycle')
                    break
                seen.add(node)
                node=parent_map[node]
    for row in links.get('contacts',[]) if isinstance(links.get('contacts',[]),list) else []:
        if not isinstance(row,dict):continue
        if not isinstance(row.get('subject'),str) or not isinstance(row.get('target'),str):continue
        if ({row['subject'], row['target']} & regions or row['subject'] not in ids or row['target'] not in ids):
            fail('executionLinks.contacts','invalid contact reference')
        if finite(row.get('start')) and finite(row.get('end')) and not 0<=row['start']<row['end']<=duration:fail('executionLinks.contacts','invalid interval')
    previous = {}
    gestures = {}
    human_actions = HUMAN_GESTURES + HUMAN_POSTURES + HEAD_ACTIONS + ARM_ACTIONS + PROP_ACTIONS + EXPRESSION_ACTIONS + ('slap', 'point', 'raise_hand', 'wave', 'wave_both', 'hand_heart', 'clap', 'kick', 'stomp', 'dance', 'speak', 'hold', 'reach')
    for i, t in rows('tracks'):
        if not isinstance(t, dict):
            continue
        path = f'tracks[{i}]'
        actor, target = t.get('subject'), t.get('target')
        known_actor = isinstance(actor, str) and actor in ids
        if isinstance(actor, str) and not known_actor:
            fail(path + '.subject', 'unknown subject: ' + actor)
        if isinstance(target, str) and target not in ids and target != 'camera':
            fail(path + '.target', 'unknown target: ' + target)
        action = t.get('action')
        if isinstance(actor, str) and actor in regions:
            fail(path + '.subject', 'a region cannot perform an action')
        if isinstance(target, str) and target in regions and action not in ('walk','run','move','look_forward','turn'):
            fail(path + '.target', 'a region can be a spatial destination or gaze target only')
        for field in ('interactionTarget', 'releaseTarget'):
            ref = t.get(field)
            if isinstance(ref, str) and ref in regions:
                fail(path + '.' + field, 'a region has no physical contact surface')
        interaction_target=t.get('interactionTarget')
        if interaction_target is not None and t.get('action')=='show_phone':
            if not isinstance(interaction_target,str) or kinds.get(interaction_target)!='human' or interaction_target==actor:
                fail(path+'.interactionTarget','show_phone requires a distinct registered viewer')
        elif interaction_target is not None and (not isinstance(interaction_target,str)
                or kinds.get(interaction_target)!='prop' or interaction_target==target
                or (action not in DESTINATION_PROP_ACTIONS and not (action == 'sit' and target is None))):
            fail(path+'.interactionTarget','interaction requires a distinct registered destination or back support prop')
        if t.get('action') in PROP_ACTIONS and (not isinstance(target,str) or kinds.get(target)!='prop'):
            fail(path+'.target','prop interaction requires a registered prop')
        if t.get('action') in ('sit_up','press_pedal') and kinds.get(target) != 'prop':
            fail(path+'.target','supported posture requires a registered prop')
        if t.get('action') in PAIR_ACTIONS + ('listen',) and (not isinstance(target,str) or kinds.get(target)!='human' or target==actor):
            fail(path+'.target','character interaction requires a registered human partner')
        mode=(t.get('motion') or {}).get('mode') if isinstance(t.get('motion'),dict) else None
        if mode in ('ballistic','drop','bounce','roll') and (kinds.get(actor)!='prop' or t.get('action') not in ('move','fly')
                or (t.get('motion') or {}).get('reference')!='absolute' or t.get('motionPath')):
            fail(path+'.motion','object physics requires a prop, absolute endpoints and no intermediate path')
        if mode=='dribble' and (kinds.get(actor)!='prop' or kinds.get(target)!='human'
                or t.get('action')!='move' or t['motion'].get('reference')!='target'):
            fail(path+'.motion','dribble requires a held prop and its registered human owner')
        if mode=='alongside' and (t.get('action') not in ('walk','run','move')
                or not isinstance(target,str) or kinds.get(target)!='human'
                or t['motion'].get('reference')!='target'):
            fail(path+'.motion','alongside requires locomotion relative to a registered human partner')
        if mode == 'pass_by' and (t.get('action') not in ('walk', 'run', 'move')
                or kinds.get(actor) != 'human' or kinds.get(target) != 'human' or actor == target
                or t['motion'].get('reference') != 'target' or t['motion'].get('distance') is not None):
            fail(path+'.motion', 'pass_by requires two distinct people and no AI-authored distance')
        release_target=t.get('releaseTarget')
        if release_target is not None and (not isinstance(release_target,str) or release_target not in ids or kinds.get(release_target)!='prop'
                or t.get('ownership')!='release' or not isinstance(target,str) or kinds.get(target)!='prop' or target==release_target):
            fail(path+'.releaseTarget','release destination requires a registered support prop and release action')
        if t.get('ownership')=='transfer' and (not isinstance(target,str) or kinds.get(target)!='prop' or t.get('action')!='hold'):
            fail(path+'.ownership','transfer requires holding a registered prop, not a human recipient')
        if isinstance(actor, str) and target == actor:
            fail(path + '.target', 'action target must be a different entity')
        if known_actor and kinds[actor] in KINDS and kinds[actor] != 'human' and t.get('action') in human_actions:
            fail(path + '.action', 'this articulated action requires a human proxy')
        start, end = t.get('start'), t.get('end')
        number(start, 0, duration, path + '.start')
        number(end, 0, duration, path + '.end')
        if finite(start) and finite(end):
            key = (actor, t.get('channel', 'legacy'))
            overlap = known_actor and start < previous.get(key, 0) - 1e-6
            if known_actor and key[1]=='gesture':
                prior=gestures.setdefault(actor,[])
                if overlap and prior and start>=prior[-1]['start']-1e-6:
                    overlapping=[row for row in prior if start<row['end']-1e-6]
                    overlap=len(overlapping)!=1 or not independent_gesture_pair(overlapping[0],t)
                prior.append(t)
            if end - start < 1 / 24 - 1e-9 or overlap:
                fail(path, 'actor tracks must be ordered, nonoverlapping and last at least one frame')
            if known_actor:
                previous[key] = max(previous.get(key,0),end)
        vector(t.get('position'), -50, 50, path + '.position')
        pos = t.get('position')
        context = value.get('spatialContext')
        geometry = context.get('setGeometry') if isinstance(context, dict) else None
        grade = geometry.get('floorGrade') if isinstance(geometry, dict) else None
        bounds = geometry.get('floorBounds') if isinstance(geometry, dict) else None
        graded = (isinstance(grade, dict) and finite(grade.get('startY')) and finite(grade.get('slope'))
                  and 0 < grade['slope'] <= .35 and isinstance(bounds, list) and len(bounds) == 4
                  and all(finite(coord) for coord in bounds) and bounds[1] < grade['startY'] < bounds[3])
        if isinstance(pos, list) and len(pos) == 3 and all(finite(coord) for coord in pos):
            floor = (min(0., (pos[1] - grade['startY']) * grade['slope'])
                     if graded and bounds[0] <= pos[0] <= bounds[2] and bounds[1] <= pos[1] <= bounds[3] else 0.)
            if pos[2] < floor - 1e-7:
                fail(path + '.position[2]', 'track.position.z must be at or above ground')
        if t.get('handPosition') is not None:
            vector(t['handPosition'],-50,50,path+'.handPosition')
            if t.get('action') not in ('reach','point','handshake','hold_hands','high_five','fist_bump','shared_heart','link_arms'):
                fail(path+'.handPosition','world hand positions require a supported hand-contact action')
        number(t.get('yaw'), -720, 720, path + '.yaw')
    from .scene_ownership import plan_hand_reservations

    ownership_issues, _ = plan_hand_reservations(value, kinds)
    issues.extend(ownership_issues)
    scenes = value.get('scenes')
    if scene_count and isinstance(scenes, list) and len(scenes) != scene_count:
        fail('scenes', 'scenes must match scenario card count: ' + str(scene_count))
    last = 0
    for i, s in rows('scenes'):
        if not isinstance(s, dict):
            last = None
            continue
        path = f'scenes[{i}]'
        text(s.get('title'), 120, path + '.title')
        text(s.get('description'), 4000, path + '.description')
        start, end = s.get('start'), s.get('end')
        number(start, 0, duration, path + '.start')
        number(end, 0, duration, path + '.end')
        if finite(start) and finite(end) and ((last is not None and abs(start - last) > .001) or end - start < 1 / 24 - 1e-9):
            fail(path, 'scene intervals must continuously cover the duration')
        last = end if finite(end) else None
        c = s.get('camera')
        if not isinstance(c, dict):
            continue
        interior=c.get('interior')
        if isinstance(interior,dict) and isinstance(interior.get('parent'),str) and interior['parent'] not in ids:fail(path+'.camera.interior.parent','unknown interior parent')
        focus = c.get('focus')
        if isinstance(focus, list):
            valid_refs = all(isinstance(v, str) and v in ids and v not in regions for v in focus)
            if not focus or not valid_refs or (valid_refs and len(set(focus)) != len(focus)):
                fail(path + '.camera.focus', 'camera.focus must reference existing unique entities')
        policy = c.get('directionPolicy')
        target = policy.get('panTarget') if isinstance(policy, dict) else None
        if isinstance(target, str) and (target not in ids or c.get('movement') != 'pan'
                                       or target in regions or isinstance(focus, list) and target in focus):
            fail(path + '.camera.directionPolicy.panTarget', 'pan target must be a different registered entity')
        for key in ('azimuth', 'end_azimuth'):
            number(c.get(key), -720, 720, path + '.camera.' + key)
    if last is not None and abs(last - duration) > .001:
        fail('scenes', 'scenes must end at requested duration')
    for i,subject in rows('subjects'):
        if not isinstance(subject,dict):continue
        initial=subject.get('initialState') or {}
        if not isinstance(initial,dict):continue
        support = initial.get('supportTarget')
        if isinstance(support, str) and (
                subject.get('kind') != 'human' or kinds.get(support) != 'prop' or support in regions
                or initial.get('posture') not in ('sitting','lying_down','prone')):
            fail(f'subjects[{i}].initialState.supportTarget','initial posture requires a physical support prop')
        if isinstance(initial.get('facingTarget'),str) and (initial['facingTarget'] not in ids or initial['facingTarget']==subject.get('id')):
            fail(f'subjects[{i}].initialState.facingTarget','unknown or self reference')
    for i,link in rows('initialOwnership'):
        if not isinstance(link,dict) or not all(isinstance(link.get(k),str) for k in ('prop','owner')):continue
        if kinds.get(link.get('prop'))!='prop' or link.get('prop') in regions or kinds.get(link.get('owner'))!='human':
            issues.append({'path':f'initialOwnership[{i}]','message':'ownership requires a registered prop and human owner',
                'value':{'prop':link.get('prop'),'propKind':kinds.get(link.get('prop')),
                         'owner':link.get('owner'),'ownerKind':kinds.get(link.get('owner'))},
                'expected':{'propKind':'prop','ownerKind':'human'}})
    context=value.get('spatialContext');relations=context.get('relations') if isinstance(context,dict) else []
    geometry = context.get('setGeometry') if isinstance(context, dict) else None
    if isinstance(geometry, dict):
        bounds = geometry.get('floorBounds')
        if (isinstance(bounds, list) and len(bounds) == 4 and all(finite(x) for x in bounds)
                and (bounds[0] >= bounds[2] or bounds[1] >= bounds[3])):
            fail('spatialContext.setGeometry.floorBounds', 'ordered floor bounds required')
        grade = geometry.get('floorGrade')
        if (isinstance(grade, dict) and finite(grade.get('startY')) and isinstance(bounds, list)
                and len(bounds) == 4 and all(finite(x) for x in bounds)
                and not bounds[1] < grade['startY'] < bounds[3]):
            fail('spatialContext.setGeometry.floorGrade.startY', 'grade must start inside the floor bounds')
        walls = geometry.get('walls')
        for i, wall in enumerate(walls if isinstance(walls, list) else ()):
            if isinstance(wall, dict):
                size = wall.get('size')
                if isinstance(size, list) and any(finite(x) and x <= 0 for x in size):
                    fail(f'spatialContext.setGeometry.walls[{i}].size', 'positive wall size required')
    for i,relation in enumerate(relations if isinstance(relations,list) else []):
        if not isinstance(relation,dict) or not all(isinstance(relation.get(k),str) for k in ('subject','target')):continue
        if relation.get('subject') not in ids or relation.get('target') not in ids or relation.get('subject')==relation.get('target'):
            fail(f'spatialContext.relations[{i}]','unknown or self reference: '
                +f"subject={relation.get('subject')!r}, target={relation.get('target')!r}, "
                +f"allowedObjectIds={sorted(i for i in ids if isinstance(i,str))!r}")
        if relation.get('kind') in ('supported_by','seated_on','attached_to') and {relation['subject'],relation['target']} & regions:
            fail(f'spatialContext.relations[{i}]', 'a region has no physical support or attachment')
    appearance_groups = [('appearanceDefaults', value.get('appearanceDefaults', []))]
    for index, scene in enumerate(value.get('scenes', [])):
        if isinstance(scene,dict):
            appearance_groups += [(f'scenes[{index}].{key}', scene.get(key, []))
                                  for key in ('appearanceDefaults','appearanceChanges')]
    for path, records in appearance_groups:
        attributes = {}
        for index, record in enumerate(records if isinstance(records,list) else []):
            if not isinstance(record,dict): continue
            ident = record.get('subject')
            if isinstance(ident,str) and ident not in ids:
                fail(f'{path}[{index}].subject', 'unknown appearance object: '+ident)
            for attr in record.get('attributes', []) if isinstance(record.get('attributes'),list) else []:
                if not isinstance(attr,dict) or not isinstance(attr.get('name'),str) or not isinstance(attr.get('value'),str): continue
                if not attr['value'].strip(): continue
                key = (ident,attr['name'])
                if key in attributes and attributes[key]!=attr['value']:
                    fail(f'{path}[{index}].attributes', 'conflicting appearance attribute: '+attr['name'])
                attributes[key] = attr['value']
    if issues:
        raise SceneValidationError(issues)
    return copy.deepcopy(value)


def execution_scene(value, duration, *, titles=(), request=''):
    """After the repair budget, retain the final data with bounded execution defaults.

    This is a local data repair, never another AI call or model-code execution.
    The caller keeps the original candidate and validation errors for inspection.
    """
    source = copy.deepcopy(value) if isinstance(value, dict) else {}
    for subject in source.get('subjects',[]) if isinstance(source.get('subjects'),list) else []:
        if isinstance(subject,dict) and isinstance(subject.get('kind'),str):
            token=subject['kind'].casefold()
            subject['kind']={'person':'human','object':'prop'}.get(token,token)
    supplied_ids=[s.get('id') for s in source.get('subjects',[]) if isinstance(s,dict) and isinstance(s.get('id'),str)] if isinstance(source.get('subjects'),list) else []
    duplicate_ids={ident for ident in supplied_ids if supplied_ids.count(ident)>1}
    for index,link in enumerate(source.get('initialOwnership',[]) if isinstance(source.get('initialOwnership'),list) else []):
        if isinstance(link,dict) and any(isinstance(link.get(k),str) and link[k] in duplicate_ids for k in ('prop','owner')):
            raise SceneValidationError([{'path':f'initialOwnership[{index}]',
                'message':'ownership references a duplicate object ID; cannot select an owner or prop safely','value':copy.deepcopy(link)}])
    from .scene_relations import normalize_initial_ownership
    source, ownership_changes=normalize_initial_ownership(source,request)
    ownership_issues=contract_issues(source['initialOwnership'],SCENE_SCHEMA['properties']['initialOwnership'],'initialOwnership') if 'initialOwnership' in source else []
    if ownership_issues:raise SceneValidationError(ownership_issues)
    repairs = ['initialOwnership: '+str(c) for c in ownership_changes]

    def text(value, default, limit):
        return value.strip()[:limit] if isinstance(value, str) and value.strip() else default[:limit]

    def number(value, low, high, default=0):
        return min(high, max(low, value)) if type(value) in (int, float) and math.isfinite(value) else default

    def vector(value, low, high, default, *, ground=False):
        items = value if isinstance(value, list) else []
        result = [number(items[i] if i < len(items) else None, low, high, default[i]) for i in range(3)]
        if ground:
            result[2] = max(0, result[2])
        return result

    subjects, aliases = [], {}
    supplied = source.get('subjects')
    supplied = [s for s in supplied if isinstance(s, dict)][:24] if isinstance(supplied, list) else []
    validate_physical_sizes(supplied)
    if not supplied:
        supplied = [{}]
        repairs.append('대상 정보 누락: 기본 프리비즈 대상 1개 구성')
    for index, subject in enumerate(supplied):
        raw_id = subject.get('id')
        ident = raw_id if isinstance(raw_id, str) and re.fullmatch(r'[A-Za-z][A-Za-z0-9_]{0,47}', raw_id) else f'subject_{index + 1}'
        known = {s['id'] for s in subjects}
        if ident in known:
            ident = f'subject_{index + 1}'
        suffix = 1
        while ident in known:
            ident = f'subject_{index + 1}_{suffix}'
            suffix += 1
        if isinstance(raw_id, str):
            aliases.setdefault(raw_id, ident)
        subjects.append({'id': ident, 'label': text(subject.get('label'), f'대상 {index + 1}', 120),
            'kind': subject.get('kind') if subject.get('kind') in KINDS else 'human',
            'shape': subject.get('shape') if subject.get('shape') in ('box', 'sphere', 'cylinder') else 'box',
            'color': vector(subject.get('color'), 0, 1, [.4, .5, .7]),
            'size': subject['size'][:] if isinstance(subject.get('size'), list) and len(subject['size']) == 3
                    else vector(subject.get('size'), math.nextafter(0, 1), MAX_PHYSICAL_SIZE, [1, 1, 1]),
            'position': vector(subject.get('position'), -50, 50, [0, 0, 0], ground=True),
            'yaw': number(subject.get('yaw'), -720, 720)})
        initial = subject.get('initialState')
        if type(subject.get('geometryLocked')) is bool:subjects[-1]['geometryLocked']=subject['geometryLocked']
        if isinstance(initial, dict):
            state_schema = SCENE_SCHEMA['properties']['subjects']['items']['properties']['initialState']
            if not contract_issues(initial, state_schema):
                subjects[-1]['initialState'] = copy.deepcopy(initial)
        preserve_optional_fields(subject,subjects[-1],SCENE_SCHEMA['properties']['subjects']['items'],repairs,f'subjects[{index}]')
    ids = {s['id'] for s in subjects}
    kinds = {s['id']: s['kind'] for s in subjects}

    def reference(raw):
        return aliases.get(raw, raw) if isinstance(raw, str) else None

    for subject in subjects:
        initial = subject.get('initialState')
        if initial and initial.get('facingTarget') is not None:
            initial['facingTarget'] = reference(initial['facingTarget'])

    tracks = source.get('tracks')
    tracks = [t for t in tracks if isinstance(t, dict)][:160] if isinstance(tracks, list) else []
    previous, normalized_tracks = {}, []
    for track in sorted(tracks, key=lambda t: number(t.get('start'), 0, duration)):
        subject = reference(track.get('subject'))
        if subject not in ids:
            repairs.append('알 수 없는 대상의 동작 제외')
            continue
        action = track.get('action') if track.get('action') in ACTIONS else 'move'
        if kinds[subject] != 'human' and action in HUMAN_GESTURES + HUMAN_POSTURES + HEAD_ACTIONS + ARM_ACTIONS + PROP_ACTIONS + EXPRESSION_ACTIONS + ('slap', 'point', 'raise_hand', 'wave', 'wave_both', 'hand_heart', 'clap', 'kick', 'stomp', 'dance', 'speak'):
            action = 'move'
        channel = action_channel(action,track.get('bodyPart')) if 'channel' in track or track.get('bodyPart')=='head' or action in HEAD_ACTIONS + ARM_ACTIONS + PROP_ACTIONS + EXPRESSION_ACTIONS else 'legacy'
        key = (subject, channel)
        target = reference(track.get('target'))
        target = target if (target in ids and target != subject) or target == 'camera' else None
        previous_end = previous.get(key, 0)
        if channel=='gesture' and (kinds.get(target)=='prop' or action=='touch_head'):
            candidate={**track,'action':action,'target':target}
            previous_end=max((row['end'] for row in normalized_tracks if row['subject']==subject
                              and row.get('channel')=='gesture' and
                              not independent_gesture_pair(row,candidate)),default=0)
        start = max(previous_end, number(track.get('start'), 0, duration))
        minimum_span = 1 / 24 + 1e-6
        if duration - start < minimum_span:
            repairs.append('출력 길이 밖의 동작 제외')
            continue
        end = number(track.get('end'), start + minimum_span, duration, duration)
        normalized_tracks.append({'subject': subject, 'action': action, 'start': start, 'end': end,
            **{k:track[k] for k in ('bodyPart','tracking','hand','ownership') if track.get(k) in SCENE_SCHEMA['properties']['tracks']['items']['properties'][k]['enum'] and k in track},
            **({'motion':copy.deepcopy(track['motion'])} if isinstance(track.get('motion'),dict) and not contract_issues(track['motion'],SCENE_SCHEMA['properties']['tracks']['items']['properties']['motion']) else {}),
            **({'channel':channel} if channel != 'legacy' else {}),
            **({'sourceBeat':track['sourceBeat']} if type(track.get('sourceBeat')) is int and track['sourceBeat'] >= 0 else {}),
            **({'pickupSupport':track['pickupSupport']} if isinstance(track.get('pickupSupport'),str) else {}),
            **{key:reference(track[key]) for key in ('sourceItem','placementReference')
               if reference(track.get(key)) in ids},
            'position': vector(track.get('position'), -50, 50, [0, 0, 0], ground=True),
            'yaw': number(track.get('yaw'), -720, 720), 'target': target})
        previous[key] = max(previous.get(key,0),end)
        preserve_optional_fields(track,normalized_tracks[-1],SCENE_SCHEMA['properties']['tracks']['items'],repairs,f'tracks[{len(normalized_tracks)-1}]')
    raw_scenes = source.get('scenes')
    raw_scenes = [s for s in raw_scenes if isinstance(s, dict)][:40] if isinstance(raw_scenes, list) else []
    count = len(titles) or len(raw_scenes) or 1
    valid_times = len(raw_scenes) == count
    last = 0
    for s in raw_scenes:
        start, end = s.get('start'), s.get('end')
        if (type(start) not in (int, float) or type(end) not in (int, float)
                or not math.isfinite(start) or not math.isfinite(end)
                or not 0 <= start <= duration or not 0 <= end <= duration
                or abs(start-last) > .001 or end-start < 1/24 or end > duration):
            valid_times = False
            break
        last = end
    valid_times = valid_times and abs(last-duration) <= .001
    description = text(source.get('description'), request or '프리비즈 장면', 8000)
    scenes = []
    for index in range(count):
        interval = raw_scenes[min(index, len(raw_scenes)-1)] if raw_scenes else {}
        camera = interval.get('camera')
        camera = camera if isinstance(camera, dict) else {}
        raw_focus = camera.get('focus')
        focus = list(dict.fromkeys(reference(v) for v in raw_focus if reference(v) in ids)) if isinstance(raw_focus, list) else []
        if isinstance(raw_focus, list) and raw_focus and len(focus) != len(set(map(reference, raw_focus))):
            raise SceneValidationError([{'path': f'scenes[{index}].camera.focus',
                                         'message': 'explicit camera focus requires registered subjects',
                                         'kind': 'unresolved_camera_subject'}])
        scenes.append({'title': titles[index] if titles else text(interval.get('title'), f'장면 {index + 1}', 120),
            'description': text(interval.get('description'), description, 4000),
            'start': interval['start'] if valid_times else duration*index/count,
            'end': interval['end'] if valid_times else duration*(index+1)/count,
            **({'sourceBeat': interval['sourceBeat']} if type(interval.get('sourceBeat')) is int and interval['sourceBeat'] >= 0 else {}),
            'camera': {'transition': camera.get('transition') if camera.get('transition') in ('cut', 'continuous') else 'continuous', 'focus': focus or [s['id'] for s in subjects],
                'framing': camera.get('framing') if camera.get('framing') in FRAMINGS else 'full',
                'movement': camera.get('movement') if camera.get('movement') in MOVEMENTS else 'track',
                'azimuth': number(camera.get('azimuth'), -720, 720),
                'end_azimuth': number(camera.get('end_azimuth'), -720, 720),
                'elevation': number(camera.get('elevation'), CAMERA_ELEVATION['minimum'], CAMERA_ELEVATION['maximum'], 10)}})
        preserve_optional_fields(camera,scenes[-1]['camera'],CAMERA,repairs,f'scenes[{index}].camera')
        preserve_optional_fields(interval,scenes[-1],SCENE_SCHEMA['properties']['scenes']['items'],repairs,f'scenes[{index}]')
    design = {'description': description, 'subjects': subjects, 'tracks': normalized_tracks, 'scenes': scenes,
              'background': vector(source.get('background'), 0, 1, [.12, .14, .18])}
    for key in ('initialOwnership','executionConstraints'):
        if key in source and not contract_issues(source[key],SCENE_SCHEMA['properties'][key]):
            design[key]=copy.deepcopy(source[key])
    context=source.get('spatialContext')
    if isinstance(context,dict) and not contract_issues(context,SCENE_SCHEMA['properties']['spatialContext']):
        design['spatialContext']=copy.deepcopy(context)
    preserve_optional_fields(source,design,SCENE_SCHEMA,repairs)
    def remap_references(value):
        if isinstance(value,list):return [remap_references(v) for v in value]
        if isinstance(value,dict):return {k:reference(v) if k in ('subject','target','owner','prop','facingTarget') and isinstance(v,str)
                                       else remap_references(v) for k,v in value.items()}
        return value
    for key in ('initialOwnership','executionConstraints','spatialContext'):
        if key in design:design[key]=remap_references(design[key])
    if set(source) - set(design):
        repairs.append('지원하지 않는 장면 필드 제외')
    for key in design:
        if design[key] != source.get(key):
            repairs.append(key + ': 실행 가능한 필수값·범위로 보정')
    from .scene_ownership import assign_inferred_operation_hands

    repairs.extend(str(change) for change in assign_inferred_operation_hands(design, request))
    try:
        try:
            return validate_scene(design, duration, len(titles) or None), repairs
        except SceneValidationError as error:
            from .scene_passage import repair_opening_reservations

            changes = repair_opening_reservations(design, request, error.issues)
            from .scene_ownership import repair_inferred_hands

            changes.extend(repair_inferred_hands(design, request))
            if not changes:
                raise
            repairs.extend(str(change) for change in changes)
            return validate_scene(design, duration, len(titles) or None), repairs
    except SceneValidationError as error:
        # Issue indices refer to these sorted and normalized tracks.
        error.execution_candidate = design
        error.execution_repairs = repairs
        raise


def legacy_plan(scene):
    """Keep existing snapshot and video-generation consumers independent of this refactor."""
    timeline = [{'start': s['start'], 'end': s['end'], 'subject_action': s['description'],
                 'camera_goal': s['camera']['framing'] + ' / ' + s['camera']['movement']}
                for s in scene['scenes']]
    camera = '; '.join(s['camera_goal'] for s in timeline)
    return {'scene_action': scene['description'], 'camera': camera, 'motion_detail': 'basic_motion',
            'timeline': timeline, 'preprocessed_prompt': {
                'scene': [scene['description']], 'choreography': [s['description'] for s in scene['scenes']],
                'motion': [t['subject'] + ': ' + t['action'] for t in scene['tracks']] or ['정지'],
                'camera': [camera], 'mood_style': ['편집 가능한 3D 프리비즈']}}
