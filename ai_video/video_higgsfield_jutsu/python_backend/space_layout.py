"""Source-backed blocking for reusable room, route and workstation layouts."""
from copy import deepcopy
import math
import re

from .resources.scene_motion import face_camera_yaw
from .resources.scene_props import scene_geometry_base, scene_prop_key
from .scene_contract import SCENE_SCHEMA, action_channel
from .scene_relations import source_has_coordinates
from .scene_state import support_top


# Positions are relative to the original actor's ground point. A string in the
# height slot places the item on the top of the named surface.
LAYOUTS = (
    ('bedroom', r'침실|침대.{0,45}(?:협탁|창가)|\bbedroom\b', {
        'bed': (-1.05, -.58, 0), 'nightstand': (.14, -1.14, 0),
        'phone': (.16, -.99, 'nightstand'), 'pillow': (-1.05, -1.17, 'bed'),
        'blanket': (-1.05, -.30, 'bed'), 'cabinet': (-2.5, -1.65, 0),
        'window': (1.72, -1.55, .65), 'curtain': (2.45, -1.61, .69),
        'desk_lamp': (.02, -1.34, 'nightstand'),
    }),
    ('living_room', r'거실|소파.{0,40}(?:TV|리모컨)|\bliving room\b', {
        'sofa': (0, -.48, 0), 'table': (0, -.02, 0), 'tv': (1.75, .70, 0),
        'remote': (-.19, -.15, 'table'), 'cup': (.23, -.18, 'table'),
        'rug': (0, .17, 0), 'pot': (1.30, -.79, 0), 'cushion': (.70, -.71, 'sofa'),
    }),
    ('bathroom', r'욕실|세면대.{0,32}(?:손을 씻|수건)|\bbathroom\b', {
        'sink': (0, .25, 0), 'mirror': (0, .59, 1.11), 'faucet': (0, .43, 'sink'),
        'soap': (-.25, .20, 'sink'), 'towel': (.31, .19, 'sink'),
        'toilet': (-1.53, -.25, 0), 'shower': (1.78, -.68, 0),
    }),
    ('workstation', r'개인\s*책상|책상.{0,55}(?:타이핑|통화|마우스|업무)|\b(?:workstation|personal desk)\b', {
        'table': (0, .22, 0), 'chair': (0, -.34, 0), 'monitor': (0, .44, 'table'),
        'keyboard': (0, -.035, 'table'), 'mouse': (.28, .08, 'table'),
        'phone': (-.25, .04, 'table'), 'desk_lamp': (-.49, .43, 'table'),
        'speaker': (.47, .36, 'table'),
    }),
    ('elevator', r'엘리베이터|승강기|\belevator\b', {
        'lift_cabin': (0, -.65, 0), 'sliding_door': (0, .27, 0), 'button': (.63, .11, 1.12),
        'display': (0, .32, 2.15), 'handrail': (0, -1.52, .87), 'mirror': (0, -1.56, 1.06),
    }),
    ('car_interior', r'자동차\s*(?:내부|실내)|차량\s*내부|안전벨트.{0,35}핸들|\bcar interior\b', {
        'car_cabin': (0, 0, 0), 'driver_seat': (0, -.28, 0), 'steering_wheel': (0, .27, 1.08),
        'seat_belt': (-.18, -.20, .60), 'gearshift': (.46, .09, .56), 'pedal': (0, .50, .10),
        'mirror': (0, .75, 1.50),
    }),
    ('platform', r'지하철\s*플랫폼|승강장.{0,42}(?:열차|스크린도어)|\b(?:subway|train) platform\b', {
        'platform_floor': (0, -.4, 0), 'safety_line': (0, -.32, .04),
        'sliding_door': (0, .34, 0), 'train': (-7, 2.02, 0),
        'bench': (-2.0, -1.40, 0), 'sign': (2.1, -1.33, 0), 'subway_pole': (2.99, .28, 0),
    }),
    ('building', r'빌딩|건물.{0,40}(?:입구|올려다)|\bbuilding entrance\b', {
        'building': (0, 5.1, 0), 'door': (0, 3.75, 0), 'sidewalk': (0, .92, 0),
        'tree': (-2.35, 2.4, 0), 'sign': (1.78, 2.82, 0), 'subway_pole': (1.35, 3.69, 0),
    }),
    ('road', r'(?:도로|차선).{0,70}(?:감속|정차)|(?:감속|정차).{0,40}(?:도로|차선)|\broad.{0,60}(?:brak|stop)', {
        'intersection_road': (0, 0, 0), 'lane_line': (0, 0, .046),
        'guardrail': (-3.05, 0, 0), 'sign': (-3.55, 3.3, 0), 'tree': (3.68, 3.9, 0),
    }),
    ('mountain', r'등산로|등산객|경사진\s*길|\b(?:hiking trail|mountain trail)\b', {
        'ramp': (0, 2.62, 0), 'rock': (-1.26, 2.45, 0), 'tree': (1.72, 4.25, 0),
        'sign': (-.89, 4.7, 0), 'bag': (-.68, -.13, 0), 'trekking_pole': (.74, 0, 0),
    }),
    ('beach', r'해변|모래사장|\bbeach\b', {
        'sand': (0, 0, 0), 'wave_surface': (0, -5.1, 0), 'parasol': (-2.3, -1.25, 0),
        'chair': (-2.0, -.71, 0), 'beach_ball': (2.42, -1.09, 0),
    }),
    ('river', r'강변|강가|강물|\b(?:riverbank|riverside)\b', {
        'water': (0, -4.7, 0), 'walkway': (0, .24, 0), 'handrail': (0, -.88, 0), 'guardrail': (0, -.88, 0),
        'bench': (-3.15, 1.3, 0), 'tree': (3.7, 1.85, 0), 'bicycle': (2.72, 1.48, 0),
    }),
    ('park_pair', r'(?:공원|벤치)[\s\S]*손을?\s*잡|손을?\s*잡[\s\S]*(?:공원|벤치)|\bpark\b[\s\S]*\bhold(?:ing)? hands\b', {
        'bench': (0, -.85, 0), 'tree': (-3.95, -2.4, 0), 'flowerbed': (2.42, -1.46, 0),
        'streetlight': (1.72, -1.62, 0), 'fountain': (3.19, -3.12, 0), 'sign': (-2.4, -1.26, 0),
    }),
    ('stadium', r'경기장|골대.{0,25}(?:슛|차서)|\b(?:stadium|football pitch)\b', {
        'pitch': (0, 1.4, 0), 'ball': (0, -.54, 0), 'goal': (0, 6.2, 0),
        'bleachers': (-4.2, 1.8, 0), 'display': (-3.5, 6.1, 1.7),
    }),
    ('gym', r'헬스장|덤벨.{0,30}(?:들어|랙)|\b(?:gym|fitness room)\b', {
        'dumbbell': (.20, .50, 'weight_rack'), 'weight_rack': (0, .53, 0),
        'barbell': (-1.74, -.17, .22), 'bench': (-1.6, .46, 0),
        'treadmill': (1.91, -.49, 0), 'mirror': (1.81, -1.44, 1.0),
    }),
)


def prepare_space_layout(design, relations, request, generated):
    report = {'changes': [], 'issues': [], 'aiCalls': 0}
    candidates = [(name, fixtures) for name, pattern, fixtures in LAYOUTS if re.search(pattern, request, re.I)]
    # An intersection already has its own traffic choreography.
    if re.search(r'횡단보도|교차로|사거리|\bcrosswalk\b', request, re.I):
        candidates = [item for item in candidates if item[0] != 'road']
    if len(candidates) != 1 or len(design['scenes']) != 1:
        return design, relations, report
    name, fixtures = candidates[0]
    if any(source_has_coordinates(request, subject['position'], request) for subject in design['subjects']):
        return design, relations, report

    result = deepcopy(design)
    people = [row for row in result['subjects'] if row['kind'] == 'human']
    origin = people[0]['position'][:2] if people else [0., 0.]
    groups = {}
    for row in result['subjects']:
        if row['kind'] == 'prop':
            groups.setdefault(scene_prop_key(row['label']), []).append(row)
    props = {key: rows[0] for key, rows in groups.items() if len(rows) == 1}
    equivalents = {'bedroom': {'cabinet': ('wardrobe',)}, 'bathroom': {'sink': ('basin',)},
                   'workstation': {'chair': ('swivel_chair',)}, 'car_interior': {'driver_seat': ('chair',)},
                   'gym': {'bench': ('exercise_bench',)}}
    for canonical, aliases in equivalents.get(name, {}).items():
        available = [props[key] for key in (canonical, *aliases) if key in props]
        if len(available) == 1:
            props[canonical] = available[0]
        elif len(available) > 1:
            props.pop(canonical, None)
    if name in ('elevator', 'platform') and 'sliding_door' not in props and 'sliding_door' not in groups:
        if 'door' in props and props['door']['id'] in generated:
            props['sliding_door'] = props.pop('door')
            props['sliding_door']['label'] = '자동문'
    # Ambiguous duplicate roles keep their original identities and coordinates.
    related = {row['subject'] for row in relations}
    animated = {track['subject'] for track in result['tracks'] if track['action'] != 'idle'}
    movable = set(generated) - related - animated
    alt = name == 'workstation' and bool(re.search(r'\bALT\b|다른\s*배치|대체\s*배치', request, re.I))
    staged_relations = []
    fixture_order = sorted(fixtures.items(), key=lambda item: isinstance(item[1][2], str))
    for key, (x, y, height) in fixture_order:
        obj = props.get(key)
        if obj is None or obj['id'] not in movable or obj.get('geometryLocked'):
            continue
        if alt and key in ('monitor', 'keyboard', 'mouse', 'phone', 'speaker', 'desk_lamp'):
            x = -x + .09
        if isinstance(height, str):
            support = props.get(height)
            if support is None:
                continue
            local_x, local_y, _ = fixtures[height]
            radians = math.radians(support['yaw'])
            dx, dy = x-local_x, y-local_y
            xy = [support['position'][0]+math.cos(radians)*dx-math.sin(radians)*dy,
                  support['position'][1]+math.sin(radians)*dx+math.cos(radians)*dy]
            z = support_top(support)-scene_geometry_base(support)
            if key not in ('pillow', 'blanket', 'cushion'):
                staged_relations.append({'subject': obj['id'], 'target': support['id'],
                                         'kind': 'supported_by', 'scope': 'initial',
                                         'referenceFrame': 'world', 'evidence': request})
        else:
            xy, z = [origin[0]+x, origin[1]+y], height
        if key == 'ramp':
            obj['size'] = [1.35, 4.9, 1.13]
        if key == 'table' and name == 'living_room':
            obj['size'] = [1.16, .56, .67]
        if key == 'speaker' and name == 'workstation':
            obj['size'] = [.14, .13, .22]
        obj.update(position=[*xy, z], yaw=support['yaw'] if isinstance(height, str) else 0)
        report['changes'].append({'id': obj['id'], 'reason': name+'_fixture', 'position': obj['position']})

    relations = [*relations, *staged_relations]
    duration = result['scenes'][0]['end']
    if (duration < 5 or any(row['id'] in related or row['id'] in animated or row.get('initialState')
                            for row in people)
            or re.search(r'\d(?:\.\d+)?\s*초\s*(?:부터|까지|에)|\d\s*[~–-]\s*\d', request)):
        return result, relations, report
    if result.get('initialOwnership'):
        return result, relations, report
    actions = []
    placements = []

    def target(key):
        return props[key]['id']

    def track(obj, action, start, end, position=None, goal=None, **options):
        yaw = options.pop('yaw', obj['yaw'])
        actions.append({'subject': obj['id'], 'action': action, 'channel': action_channel(action, options.get('bodyPart')),
                        'target': target(goal) if goal else None, 'start': round(duration*start, 6),
                        'end': round(duration*end, 6), 'position': (position or obj['position'])[:],
                        'yaw': yaw, **options})

    def place(actor, position, state=None):
        placements.append((actor, position, state))

    def seat(actor, key, end):
        p = [*props[key]['position'][:2], 0]
        place(actor, p, {'posture': 'sitting', 'facingTarget': None})
        track(actor, 'sit', 0, end, p, key, initialPosture=True)
        return p

    def grip(actor, key, start, end, position, hand='right', **options):
        track(actor, 'hold', start, end, position, key, hand=hand, **options)

    def walk(actor, start, end, here, there, **options):
        track(actor, 'walk', start, end, there, yaw=face_camera_yaw(here, there, actor['yaw']), **options)

    def aim(actor, start, end, key, position, pitch=None, tracking='continuous'):
        track(actor, 'turn', start, end, position, key, bodyPart='head', tracking=tracking,
              **({'headAngle': pitch} if pitch is not None else {}))

    p = [*origin, 0.]
    actor = people[0] if len(people) == 1 else None
    available = props.keys()
    ownership = []
    delayed_door = None
    camera_focus = None
    if name == 'bedroom' and actor and {'bed', 'phone', 'window'} <= available and re.search(r'일어|wake', request, re.I):
        bed = [*props['bed']['position'][:2], 0]
        phone = props['phone']['position']
        bedside = [phone[0]+.19, phone[1]+.46, 0]
        pickup_yaw = face_camera_yaw(bedside, phone, actor['yaw'])
        window = props['window']['position']
        place(actor, bed, {'posture': 'lying_down', 'facingTarget': None})
        track(actor, 'lie_down', 0, .16, bed, 'bed', initialPosture=True)
        track(actor, 'sit', .16, .28, bed, 'bed')
        track(actor, 'stand_up', .28, .39, bed)
        walk(actor, .40, .56, bed, bedside,
             motionPath=[[bed[0]+props['bed']['size'][0]/2+.21, bed[1]+.11, 0]])
        track(actor, 'turn', .56, .62, bedside, yaw=pickup_yaw)
        track(actor, 'bend', .62, .76, bedside, 'nightstand' if 'nightstand' in props else None,
              yaw=pickup_yaw)
        grip(actor, 'phone', .64, .76, bedside, ownership='keep', yaw=pickup_yaw)
        track(actor, 'stand_up', .76, .84, bedside, yaw=pickup_yaw)
        track(actor, 'use_phone', .77, .88, bedside, 'phone', yaw=pickup_yaw)
        walk(actor, .88, .99, bedside, [window[0], window[1]+.59, 0],
             motionPath=[[bedside[0]+.49, bedside[1]+.10, 0]])
    elif name == 'living_room' and actor and {'sofa', 'tv', 'remote', 'cup', 'table'} <= available and re.search(r'내려놓|put.*down', request, re.I):
        p = seat(actor, 'sofa', .99)
        ownership.append({'prop': target('remote'), 'owner': actor['id'], 'hand': 'left', 'evidence': request})
        aim(actor, .03, .32, 'tv', p, tracking='once')
        grip(actor, 'remote', .32, .52, p, hand='left', ownership='release', releaseTarget=target('table'))
        grip(actor, 'cup', .57, .74, p, ownership='keep')
        track(actor, 'drink', .74, .99, p, 'cup')
    elif name == 'bathroom' and actor and {'sink', 'towel'} <= available and re.search(r'씻|wash', request, re.I):
        sink = props['sink']
        p = [sink['position'][0], sink['position'][1]-sink['size'][1]/2-.08, 0]
        if sink['id'] in movable:
            sink['yaw'] = 180
        place(actor, p)
        track(actor, 'bend', .11, .49, p, 'sink')
        track(actor, 'wash_hands', .15, .47, p, 'sink')
        track(actor, 'stand_up', .50, .63, p)
        grip(actor, 'towel', .66, .78, p, ownership='keep')
        track(actor, 'wipe_face', .78, .96, p, 'towel')
        report['issues'].append({'kind': 'mirror_reflection_and_water_detail_deferred'})
    elif name == 'workstation' and actor and {'table', 'chair', 'monitor', 'keyboard'} <= available:
        p = seat(actor, 'chair', .99)
        aim(actor, .01, .86, 'monitor', p, tracking='once')
        track(actor, 'type_keyboard', .04, .34, p, 'keyboard')
        yaw = math.radians(actor['yaw'])
        def ready_hand(key):
            x, y, _ = props[key]['position']
            lateral = math.cos(yaw)*(x-p[0])+math.sin(yaw)*(y-p[1])
            return 'left' if lateral < 0 else 'right'
        if 'mouse' in props:
            track(actor, 'use_mouse', .36, .55, p, 'mouse', hand=ready_hand('mouse'))
        if 'phone' in props and re.search(r'전화|통화|call', request, re.I):
            hand = ready_hand('phone')
            grip(actor, 'phone', .57, .72, p, ownership='keep', hand=hand)
            track(actor, 'answer_phone', .72, .99, p, 'phone', hand=hand)
    elif name == 'elevator' and actor and {'sliding_door', 'button'} <= available and re.search(r'누르|누른|press', request, re.I):
        door, button = props['sliding_door'], props['button']
        cabin = [door['position'][0], door['position'][1]-.66, 0]
        p = [cabin[0], door['position'][1]+1.12, 0]
        button_side = [button['position'][0]-.30, cabin[1]+.17, 0]
        place(actor, p)
        walk(actor, .05, .24, p, cabin,
             motionPath=[[door['position'][0], door['position'][1], 0]])
        walk(actor, .25, .39, cabin, button_side, motionPath=[[cabin[0], button_side[1], 0]])
        track(actor, 'turn', .39, .45, button_side,
              yaw=face_camera_yaw(button_side, button['position'], actor['yaw']))
        track(actor, 'press_button', .45, .55, button_side, 'button', hand='right')
        delayed_door = (door, .05, .22, .64)
        walk(actor, .78, .99, button_side, p,
             motionPath=[[cabin[0], cabin[1], 0], [cabin[0], door['position'][1]+.31, 0]])
    elif name == 'car_interior' and actor and {'driver_seat', 'steering_wheel'} <= available:
        p = seat(actor, 'driver_seat', .99)
        if 'seat_belt' in props and re.search(r'안전벨트|seat belt', request, re.I):
            track(actor, 'reach', .07, .30, p, 'seat_belt', hand='right')
            report['issues'].append({'kind': 'seat_belt_fastening_approximated_by_reach'})
        wheel = props['steering_wheel']['position']
        for start, end, hand, offset in ((.35, .61, 'left', -.15), (.62, .97, 'right', .15)):
            track(actor, 'reach', start, end, p, 'steering_wheel', hand=hand,
                  handPosition=[wheel[0]+offset, wheel[1], wheel[2]+.16])
        if 'mirror' in props:
            aim(actor, .70, .94, 'mirror', p, 12)
    elif name == 'platform' and actor and {'sliding_door', 'train', 'safety_line'} <= available and re.search(r'탑승|board', request, re.I):
        door, train, line = (props[key] for key in ('sliding_door', 'train', 'safety_line'))
        if train['id'] in animated:
            return result, relations, report
        p = [door['position'][0], line['position'][1]-.43, .04]
        place(actor, p)
        track(train, 'move', .0, .48, [door['position'][0], train['position'][1], 0])
        delayed_door = (door, None, None, .53)
        walk(actor, .69, .98, p, [door['position'][0], door['position'][1]+1.1, .04],
             motionPath=[[door['position'][0], door['position'][1], .04]])
    elif name == 'building' and actor and 'door' in props and re.search(r'걸|walk', request, re.I):
        door = props['door']['position']
        end = [door[0], door[1]-.75, 0]
        walk(actor, .03, .77, p, end)
        aim(actor, .79, .99, 'building' if 'building' in props else 'door', end, 25, tracking='once')
    elif name == 'road' and 'car' in props and 'intersection_road' in props and props['car']['id'] not in animated:
        car, road = props['car'], props['intersection_road']
        x, y, _ = road['position']
        lane = x-.98 if car['id'] in movable else car['position'][0]
        start = y-6.4 if car['id'] in movable else car['position'][1]
        if abs(lane-x) > road['size'][0]/2-car['size'][0]/2 or not y-road['size'][1]/2 <= start < y:
            return result, relations, report
        if car['id'] in movable:
            place(car, [lane, start, support_top(road)])
        track(car, 'move', .01, .78, [lane, y+2.25, support_top(road)],
              motion={'mode':'slow', 'reference':'absolute', 'distance':None, 'evidence':None})
        if not people:
            camera_focus = [car['id']]
    elif name == 'mountain' and actor and 'ramp' in props and re.search(r'올라|오르|ascend|climb', request, re.I):
        x, y, _ = props['ramp']['position']
        _, length, height = props['ramp']['size']
        start = [x, y-length*.43, height*.07]
        end = [x, y+length*.42, height*.92]
        place(actor, start)
        walk(actor, .04, .78, start, end, goal='ramp', motion={'mode':'ramp', 'reference':'absolute', 'distance':None, 'evidence':None},
             motionPath=[[x, y, height*.5]])
    elif name == 'beach' and people and len(people) <= 2 and re.search(r'걷|걸|walk', request, re.I):
        for index, walker in enumerate(people):
            start = [origin[0]-1.8, origin[1]+index*.72, 0]
            end = [origin[0]+1.6, start[1], 0]
            place(walker, start)
            walk(walker, .03, .70, start, end)
            if 'wave_surface' in props:
                sea_yaw = face_camera_yaw(end, props['wave_surface']['position'], walker['yaw'])
                track(walker, 'turn', .71, .81, end, yaw=sea_yaw)
                aim(walker, .82, .99, 'wave_surface', end, tracking='once')
    elif name == 'river' and actor and {'guardrail', 'handrail'} & available and re.search(r'기대|leans?', request, re.I):
        rail_key = 'handrail' if 'handrail' in props else 'guardrail'
        rail = props[rail_key]['position']
        end = [rail[0], rail[1]+.40, 0]
        start = [end[0]-2.30, end[1]+.40, 0]
        place(actor, start)
        walk(actor, .03, .70, start, end)
        track(actor, 'lean', .73, .99, end, rail_key, yaw=face_camera_yaw(end, rail, actor['yaw']))
        if 'water' in props:
            aim(actor, .79, .99, 'water', end)
    elif name == 'park_pair' and len(people) == 2 and 'bench' in props and re.search(r'앉|sit', request, re.I):
        bench = props['bench']
        for index, walker in enumerate(people):
            offset = (-.28, .28)[index]
            x, y, _ = bench['position']
            start, end = [x+offset-2.6, y+.68, 0], [x+offset, y+.45, 0]
            place(walker, start)
            walk(walker, .03, .55, start, end)
            track(walker, 'sit', .60, .99, [x+offset,y,0], 'bench')
        actor = people[0]
        actions.append({'subject': actor['id'], 'action': 'hold_hands', 'channel': 'gesture',
                        'target': people[1]['id'], 'start': round(duration*.10, 6),
                        'end': round(duration*.50, 6), 'position': actions[0]['position'][:], 'yaw': 0})
        for index, walker in enumerate(people):
            track(walker, 'speak', .76+index*.10, .86+index*.10)
    elif name == 'stadium' and actor and {'ball', 'goal'} <= available and re.search(r'슛|공.{0,15}(?:차|몰)|shoot|kick', request, re.I):
        ball, goal = props['ball'], props['goal']
        if ball['id'] in animated:
            return result, relations, report
        x, y, _ = goal['position']
        start, end = [x, y-8.0, .04], [x, y-3.15, .04]
        place(actor, start)
        place(ball, [x+.12, start[1]+.32, .04])
        track(actor, 'run', .03, .62, end)
        track(ball, 'move', .05, .62, [x+.12, end[1]+.34, .04])
        track(actor, 'kick', .63, .74, end, 'ball')
        track(ball, 'move', .685, .93, [x+.12, y+.12, .04])
    elif name == 'gym' and actor and {'dumbbell', 'weight_rack'} <= available and re.search(r'들|lift', request, re.I):
        rack = props['weight_rack']['position']
        p = [rack[0], rack[1]-.46, 0]
        place(actor, p)
        track(actor, 'bend', .05, .28, p, 'weight_rack')
        grip(actor, 'dumbbell', .08, .28, p, ownership='keep')
        track(actor, 'stand_up', .28, .37, p)
        track(actor, 'curl_weight', .37, .77, p, 'dumbbell', hand='right')
        track(actor, 'bend', .79, .99, p, 'weight_rack')
        grip(actor, 'dumbbell', .81, .98, p, ownership='release', releaseTarget=target('weight_rack'))

    if len(result['tracks'])+len(actions) > SCENE_SCHEMA['properties']['tracks']['maxItems'] or not actions:
        return result, relations, report
    for obj, position, state in placements:
        obj['position'] = position
        if state:
            obj['initialState'] = state
    if delayed_door:
        door, initially_open, close, reopen = delayed_door
        door.update(doorOpenAt=duration*reopen, doorOpenDuration=duration*.1)
        if initially_open is not None:
            door.update(doorInitialOpen=True, doorCloseAt=duration*(close+.03),
                        doorCloseDuration=duration*.12)
    if ownership:
        result.setdefault('initialOwnership', []).extend(ownership)
    result['tracks'].extend(actions)
    result['tracks'].sort(key=lambda row: row['start'])
    camera = result['scenes'][0]['camera']
    if camera_focus:
        camera['focus'] = camera_focus
    side_view = {'bedroom':85, 'building':85, 'platform':180, 'elevator':74}
    if name in side_view and not re.search(r'카메라|촬영|구도|\bcamera\b|\bshot\b', request, re.I):
        if not camera.get('directionPolicy') and camera['movement'] == 'locked':
            # A side view remains outside the headboard or facade silhouette.
            camera.update(azimuth=side_view[name], end_azimuth=side_view[name])
    report['changes'].append({'reason': name+'_blocking', 'trackCount': len(actions)})
    return result, relations, report
