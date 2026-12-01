"""Data-only scene direction. No model-provided Python or remote tool arguments."""
import copy
import math
import re
from ai_video.video_higgsfield_jutsu.python_backend.contracts.contract_validation import contract_issues

PROP_ACTIONS = ('pickup', 'place', 'give', 'throw', 'catch', 'lift', 'release')
HUMAN_GESTURES = ('salute', 'handshake', 'push', 'pull', 'arms_up', 'kick_left', 'stomp_left', 'step_side', 'step_back', 'foot_tap') + PROP_ACTIONS
ACTIONS = HUMAN_GESTURES + ('idle', 'speak', 'walk', 'run', 'wave', 'wave_both', 'hand_heart', 'clap', 'kick', 'stomp', 'dance', 'raise_hand', 'point', 'reach', 'hold',
           'slap', 'turn', 'crouch', 'sit', 'jump', 'fall', 'lie_down', 'fly', 'move')
KINDS = ('human', 'quadruped', 'bird', 'prop')
FRAMINGS = ('wide', 'full', 'medium', 'close')
MOVEMENTS = ('locked', 'track', 'orbit', 'push', 'pan', 'pull')


def obj(properties):
    return {'type': 'object', 'properties': properties, 'required': list(properties),
            'additionalProperties': False}


def array(items):
    return {'type': 'array', 'items': items}


TEXT = {'type': 'string'}
NUMBER = {'type': 'number'}
CAMERA_ELEVATION = {**NUMBER, 'minimum': -45, 'maximum': 70}
VECTOR = {**array(NUMBER), 'minItems': 3, 'maxItems': 3}
CAMERA = obj({'focus': array(TEXT), 'framing': {'type': 'string', 'enum': list(FRAMINGS)},
              'movement': {'type': 'string', 'enum': list(MOVEMENTS)},
              'azimuth': NUMBER, 'end_azimuth': NUMBER, 'elevation': CAMERA_ELEVATION})
# Optional for archived scenes; strict authored directions require transition.
CAMERA['properties']['transition'] = {'type': 'string', 'enum': ['cut', 'continuous']}
CAMERA['properties']['lens'] = {'type':'number','minimum':8,'maximum':250}
CAMERA['properties']['minimumOccupancy'] = {'type':'number','minimum':.01,'maximum':.96}
CAMERA['properties']['vehicleRelativeFront']={'type':'boolean'}
for _flag in ('lensRequired','minimumOccupancyRequired'):
    CAMERA['properties'][_flag]={'type':'boolean'}
CAMERA['properties']['numericConstraintEvidence']={'type':'string'}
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
SCENE_SCHEMA['properties']['subjects'].update(minItems=1, maxItems=24)
SCENE_SCHEMA['properties']['subjects']['items']['properties']['heldBy']={'type':['string','null']}
SCENE_SCHEMA['properties']['subjects']['items']['properties']['heldHand']={'type':'string','enum':['L','R','both']}
# Server-owned execution data; excluded from the model's authored schema.
_subject_properties=SCENE_SCHEMA['properties']['subjects']['items']['properties']
_subject_properties['vehiclePath']={**array(obj({'time':NUMBER,'position':VECTOR})), 'minItems':2,'maxItems':162}
_subject_properties['roadPath']={**array(VECTOR),'minItems':2,'maxItems':1442}
_subject_properties['roadPaths']={**array({**array(VECTOR),'minItems':2,'maxItems':1442}),'maxItems':48}
_subject_properties['roadWidth']={**NUMBER,'minimum':.05,'maximum':100}
_subject_properties['roadSupport']=TEXT
_subject_properties['travelFacing']={'type':'boolean'}
SPATIAL_PLAN=obj({'environments':array(obj({'id':TEXT,'objectId':TEXT,'kind':{'type':'string','enum':['corridor','plane']},'width':NUMBER,'surfaceZ':NUMBER})),
    'paths':array(obj({'id':TEXT,'environmentId':TEXT,'points':{**array(VECTOR),'minItems':2,'maxItems':1442}})),
    'motions':array(obj({'objectId':TEXT,'pathId':TEXT,'orientation':{'type':'string','enum':['tangent','authored']},
                         'keys':{**array(obj({'time':NUMBER,'distance':NUMBER,'lateral':NUMBER})),'minItems':2,'maxItems':162}}))})
SPATIAL_PLAN['properties']['motions']['items']['properties']['headingOffset']=NUMBER
SPATIAL_PLAN['properties']['environments']['items']['properties']['centerlines']={**array({**array(VECTOR),'minItems':2,'maxItems':1442}),'maxItems':48}
SCENE_SCHEMA['properties']['spatialPlan']=SPATIAL_PLAN
# Fully normalized, server-owned graph includes derived geometry and audit constraints.
SCENE_SCHEMA['properties']['motionGraph']={'type':'object'}
SCENE_SCHEMA['properties']['relationshipPlan']={'type':'object'}
SCENE_SCHEMA['properties']['overlapPlan']={'type':'object'}
SCENE_SCHEMA['properties']['executionRequirements']={'type':'array','items':{'type':'object'}}
SCENE_SCHEMA['properties']['tracks'].update(maxItems=160)
SCENE_SCHEMA['properties']['scenes'].update(minItems=1, maxItems=40)
CAMERA['properties']['focus'].update(minItems=1, maxItems=24)
# Optional for legacy tracks; new authored directions receive deterministic channels.
SCENE_SCHEMA['properties']['tracks']['items']['properties']['channel'] = {'type': 'string', 'enum': ['movement', 'posture', 'gesture', 'vocal']}
SCENE_SCHEMA['properties']['tracks']['items']['properties']['initialPosture'] = {'type': 'boolean'}
SCENE_SCHEMA['properties']['tracks']['items']['properties']['faceCamera'] = {'type': 'boolean'}
SCENE_SCHEMA['properties']['tracks']['items']['properties']['faceTarget'] = {'type': ['string','null']}
SCENE_SCHEMA['properties']['tracks']['items']['properties']['hand'] = {'type':'string','enum':['L','R','both']}
SCENE_SCHEMA['properties']['tracks']['items']['properties']['recipient'] = {'type':['string','null']}
SCENE_SCHEMA['properties']['interactionEvents'] = array(obj({
    'kind': {'type':'string','enum':list(PROP_ACTIONS)}, 'object':TEXT, 'actors':array(TEXT),
    'recipient':{'type':['string','null']}, 'hand':{'type':'string','enum':['L','R','both']},
    'start':NUMBER,'end':NUMBER,'destination':VECTOR,'height':NUMBER}))
SCENE_SCHEMA['properties']['actionExpectations'] = array(obj({
    'kind':TEXT,'object':{'type':['string','null']},'actors':array(TEXT),'start':NUMBER,'end':NUMBER,
    'source':TEXT,'quote':TEXT,'eventIndex':{'type':['integer','null']},'planned':{'type':'boolean'}}))


def action_channel(action):
    if action in PROP_ACTIONS:
        return 'gesture'
    if action == 'speak':
        return 'vocal'
    if action in ('sit', 'crouch', 'lie_down'):
        return 'posture'
    if action in ('wave', 'wave_both', 'hand_heart', 'clap', 'raise_hand', 'point', 'reach', 'hold', 'slap', 'salute', 'handshake', 'push', 'pull', 'arms_up'):
        return 'gesture'
    return 'movement'


for _name in ('tracks', 'scenes'):
    SCENE_SCHEMA['properties'][_name]['items']['properties']['sourceBeat'] = {'type': 'integer', 'minimum': 0}


class SceneValidationError(ValueError):
    """All independently detectable issues from one unchanged scene candidate."""

    def __init__(self, issues):
        self.issues = issues
        super().__init__('Scene validation failed:\n' + '\n'.join(
            f"{index}. {issue['path']}: {issue['message']}" for index, issue in enumerate(issues, 1)))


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
    ids, kinds = set(), {}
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
        text(s.get('label'), 120, path + '.label')
        for key, low, high in (('color', 0, 1), ('size', .005, 20), ('position', -50, 50)):
            vector(s.get(key), low, high, path + '.' + key)
        pos = s.get('position')
        if isinstance(pos, list) and len(pos) > 2 and finite(pos[2]) and pos[2] < 0:
            fail(path + '.position[2]', 'subject position.z must be at or above ground')
        number(s.get('yaw'), -720, 720, path + '.yaw')
    for i,s in rows('subjects'):
        if not isinstance(s,dict):continue
        path=f'subjects[{i}]'
        keys=s.get('vehiclePath')
        if isinstance(keys,list):
            last=-1.
            for j,key in enumerate(keys):
                if not isinstance(key,dict):continue
                t=key.get('time');number(t,0,duration,f'{path}.vehiclePath[{j}].time')
                if finite(t):
                    if t<=last:fail(path+'.vehiclePath','times must be strictly increasing')
                    last=t
                vector(key.get('position'),-100,100,f'{path}.vehiclePath[{j}].position')
            support=s.get('roadSupport')
            if not isinstance(support,str) or support not in ids or support==s.get('id'):
                fail(path+'.roadSupport','vehiclePath requires a valid distinct support reference')
        road=s.get('roadPath')
        if isinstance(road,list):
            if not finite(s.get('roadWidth')) or s.get('roadWidth',0)<=0:fail(path+'.roadWidth','roadPath requires a positive finite width')
            for j,p in enumerate(road):vector(p,-100,100,f'{path}.roadPath[{j}]')
            if len(road)>1 and not any(math.dist(a[:2],b[:2])>1e-8 for a,b in zip(road,road[1:])
                                       if isinstance(a,list) and isinstance(b,list) and len(a)==len(b)==3
                                       and all(finite(x) for x in a+b)):
                fail(path+'.roadPath','road must have nonzero planar extent')
        if 'roadWidth' in s and 'roadPath' not in s:fail(path+'.roadPath','roadWidth requires roadPath')
    previous = {}
    human_actions = HUMAN_GESTURES + ('slap', 'point', 'raise_hand', 'wave', 'wave_both', 'hand_heart', 'clap', 'kick', 'stomp', 'dance', 'sit', 'speak')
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
        recipient=t.get('recipient')
        if isinstance(recipient,str) and recipient not in ids:
            fail(path+'.recipient','unknown recipient: '+recipient)
        if isinstance(actor, str) and target == actor:
            fail(path + '.target', 'action target must be a different entity')
        if known_actor and kinds[actor] in KINDS and kinds[actor] != 'human' and t.get('action') in human_actions:
            fail(path + '.action', 'this articulated action requires a human proxy')
        start, end = t.get('start'), t.get('end')
        number(start, 0, duration, path + '.start')
        number(end, 0, duration, path + '.end')
        if finite(start) and finite(end):
            key = (actor, t.get('channel', 'legacy'))
            if end - start < 1 / 24 or (known_actor and start < previous.get(key, 0) - 1e-6):
                fail(path, 'actor tracks must be ordered, nonoverlapping and last at least one frame')
            if known_actor:
                previous[key] = end
        vector(t.get('position'), -50, 50, path + '.position')
        pos = t.get('position')
        if isinstance(pos, list) and len(pos) > 2 and finite(pos[2]) and pos[2] < 0:
            fail(path + '.position[2]', 'track.position.z must be at or above ground')
        number(t.get('yaw'), -720, 720, path + '.yaw')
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
        if finite(start) and finite(end) and ((last is not None and abs(start - last) > .001) or end - start < 1 / 24):
            fail(path, 'scene intervals must continuously cover the duration')
        last = end if finite(end) else None
        c = s.get('camera')
        if not isinstance(c, dict):
            continue
        focus = c.get('focus')
        if isinstance(focus, list):
            valid_refs = all(isinstance(v, str) and v in ids for v in focus)
            if not focus or not valid_refs or (valid_refs and len(set(focus)) != len(focus)):
                fail(path + '.camera.focus', 'camera.focus must reference existing unique entities')
        for key in ('azimuth', 'end_azimuth'):
            number(c.get(key), -720, 720, path + '.camera.' + key)
    if last is not None and abs(last - duration) > .001:
        fail('scenes', 'scenes must end at requested duration')
    from ai_video.video_higgsfield_jutsu.python_backend.previs.motion.spatial_motion import spatial_graph_issues
    for key in ('spatialPlan','motionGraph'):
        if key in value:
            issues.extend(spatial_graph_issues(value[key],{s['id']:s for s in value.get('subjects',[]) if isinstance(s,dict) and isinstance(s.get('id'),str)},duration,authored=key=='spatialPlan'))
    if issues:
        raise SceneValidationError(issues)
    return copy.deepcopy(value)


def execution_scene(value, duration, *, titles=(), request=''):
    """After the repair budget, retain the final data with bounded execution defaults.

    This is a local data repair, never another AI call or model-code execution.
    The caller keeps the original candidate and validation errors for inspection.
    """
    source = copy.deepcopy(value) if isinstance(value, dict) else {}
    repairs = []
    def rows_for_scale(key):
        value=source.get(key)
        return value if isinstance(value,list) else []
    # One scale preserves distinct waypoints and relative geometry. Per-axis
    # clipping turned 50 -> 100 -> 150 into 50 -> 50 -> 50 (a stopped vehicle).
    finite_vectors=[row.get(key) for row in rows_for_scale('subjects') if isinstance(row,dict)
                    for key in ('position','size')]
    finite_vectors += [row.get('position') for row in rows_for_scale('tracks') if isinstance(row,dict)]
    spatial_source=source.get('spatialPlan')
    if isinstance(spatial_source,dict):
        finite_vectors += [p for path in spatial_source.get('paths',[]) if isinstance(path,dict) for p in path.get('points',[]) if isinstance(p,list)]
    def magnitude(v):
        return max((abs(x) for x in v if type(x) in (int,float) and math.isfinite(x)),default=0) if isinstance(v,list) else 0
    extent=max((magnitude(v) for v in finite_vectors),default=0)
    sizes=max((magnitude(row.get('size')) for row in rows_for_scale('subjects') if isinstance(row,dict)),default=0)
    scale=min(1.,50/max(extent,1),20/max(sizes,1))
    if scale<1:
        for rows,keys in ((rows_for_scale('subjects'),('position','size')),(rows_for_scale('tracks'),('position',))):
            for row in rows:
                if not isinstance(row,dict):continue
                for key in keys:
                    if isinstance(row.get(key),list):
                        row[key]=[x*scale if type(x) in (int,float) and math.isfinite(x) else x for x in row[key]]
        repairs.append({'reason':'uniform_scene_scale','scale':scale,'originalExtent':extent,'originalMaxSize':sizes})
        if isinstance(spatial_source,dict):
            for environment in spatial_source.get('environments',[]):
                for k in ('width','surfaceZ'):
                    if type(environment.get(k)) in (int,float):environment[k]*=scale
            for path in spatial_source.get('paths',[]):path['points']=[[v*scale for v in p] for p in path.get('points',[])]
            for motion in spatial_source.get('motions',[]):
                for key in motion.get('keys',[]):
                    for k in ('distance','lateral'):
                        if type(key.get(k)) in (int,float):key[k]*=scale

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
            'size': vector(subject.get('size'), .005, 20, [1, 1, 1]),
            'position': vector(subject.get('position'), -50, 50, [0, 0, 0], ground=True),
            'yaw': number(subject.get('yaw'), -720, 720)})
    ids = {s['id'] for s in subjects}
    kinds = {s['id']: s['kind'] for s in subjects}

    def reference(raw):
        return aliases.get(raw, raw) if isinstance(raw, str) else None

    for original,subject in zip(supplied,subjects):
        owner=reference(original.get('heldBy'))
        if owner in ids and owner!=subject['id'] and kinds[owner]=='human' and subject['kind']=='prop':
            if sum(row.get('id')==original.get('heldBy') for row in supplied)>1:
                repairs.append('소품 소유자 ID 중복: 소유 관계는 미확정 상태로 보존 필요')
                continue
            subject['heldBy']=owner
            if original.get('heldHand') in ('L','R','both'):subject['heldHand']=original['heldHand']

    tracks = source.get('tracks')
    tracks = [t for t in tracks if isinstance(t, dict)][:160] if isinstance(tracks, list) else []
    previous, normalized_tracks = {}, []
    for track in sorted(tracks, key=lambda t: number(t.get('start'), 0, duration)):
        subject = reference(track.get('subject'))
        if subject not in ids:
            repairs.append('알 수 없는 대상의 동작 제외')
            continue
        action = track.get('action') if track.get('action') in ACTIONS else 'move'
        if kinds[subject] != 'human' and action in HUMAN_GESTURES + ('slap', 'point', 'raise_hand', 'wave', 'wave_both', 'hand_heart', 'clap', 'kick', 'stomp', 'dance', 'sit', 'speak'):
            action = 'move'
        channel = action_channel(action) if 'channel' in track else 'legacy'
        key = (subject, channel)
        start = max(previous.get(key, 0), number(track.get('start'), 0, duration))
        minimum_span = 1 / 24 + 1e-6
        if duration - start < minimum_span:
            repairs.append('출력 길이 밖의 동작 제외')
            continue
        end = number(track.get('end'), start + minimum_span, duration, duration)
        target = reference(track.get('target'))
        target = target if (target in ids and target != subject) or (target == 'camera' and action == 'point') else None
        normalized_tracks.append({'subject': subject, 'action': action, 'start': start, 'end': end,
            **({'initialPosture':track['initialPosture']} if isinstance(track.get('initialPosture'),bool) else {}),
            **({'faceCamera':track['faceCamera']} if isinstance(track.get('faceCamera'),bool) else {}),
            **({'hand':track['hand']} if track.get('hand') in ('L','R','both') else {}),
            **({'recipient':track['recipient']} if isinstance(track.get('recipient'),str) and track['recipient'] in ids else {}),
            **({'faceTarget':track['faceTarget']} if isinstance(track.get('faceTarget'),str)
               and track['faceTarget'] in ids and track['faceTarget'] != subject else {}),
            **({'channel':channel} if channel != 'legacy' else {}),
            **({'sourceBeat':track['sourceBeat']} if type(track.get('sourceBeat')) is int and track['sourceBeat'] >= 0 else {}),
            'position': vector(track.get('position'), -50, 50, [0, 0, 0], ground=True),
            'yaw': number(track.get('yaw'), -720, 720), 'target': target})
        previous[key] = end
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
        scenes.append({'title': titles[index] if titles else text(interval.get('title'), f'장면 {index + 1}', 120),
            'description': text(interval.get('description'), description, 4000),
            'start': interval['start'] if valid_times else duration*index/count,
            'end': interval['end'] if valid_times else duration*(index+1)/count,
            **({'sourceBeat': interval['sourceBeat']} if type(interval.get('sourceBeat')) is int and interval['sourceBeat'] >= 0 else {}),
            **{k:copy.deepcopy(interval[k]) for k in ('sceneId','sceneChangeEvidence') if k in interval},
            'camera': {'transition': camera.get('transition') if camera.get('transition') in ('cut', 'continuous') else 'continuous', 'focus': focus or [s['id'] for s in subjects],
                'framing': camera.get('framing') if camera.get('framing') in FRAMINGS else 'full',
                'movement': camera.get('movement') if camera.get('movement') in MOVEMENTS else 'track',
                'azimuth': number(camera.get('azimuth'), -720, 720),
                'end_azimuth': number(camera.get('end_azimuth'), -720, 720),
                'elevation': number(camera.get('elevation'), CAMERA_ELEVATION['minimum'], CAMERA_ELEVATION['maximum'], 10),
                **{k:camera[k] for k,lo,hi in (('lens',8,250),('minimumOccupancy',.01,.96))
                   if type(camera.get(k)) in (int,float) and math.isfinite(camera[k]) and lo<=camera[k]<=hi}}})
    design = {'description': description, 'subjects': subjects, 'tracks': normalized_tracks, 'scenes': scenes,
              'background': vector(source.get('background'), 0, 1, [.12, .14, .18])}
    if source.get('spatialPlan'):design['spatialPlan']=copy.deepcopy(source['spatialPlan'])
    if set(source) - set(design):
        repairs.append('지원하지 않는 장면 필드 제외')
    for key in design:
        if design[key] != source.get(key):
            repairs.append(key + ': 실행 가능한 필수값·범위로 보정')
    return validate_scene(design, duration, len(titles) or None), repairs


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

for _field in ('sceneId','sceneChangeEvidence'):
    SCENE_SCHEMA['properties']['scenes']['items']['properties'][_field]={'type':['string','null']}
