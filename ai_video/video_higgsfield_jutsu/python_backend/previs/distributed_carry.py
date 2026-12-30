"""Stage source-authored, one-per-person carries between opposite sides."""
from copy import deepcopy
from itertools import product
import math
import re

from ..resources.scene_motion import _scene_rotate_xy, face_camera_yaw, sample_track
from ..scenario.sections import mask_dialogue
from ..scene.object_union import numbered_cast_group_members
from ..scene.scene_contract import SceneValidationError, validate_scene
from ..scene.scene_execution_links import _mentions_entity
from ..scene.scene_intent import source_scene_sections
from .prop_handover_staging import _route


def _carry_clauses(source, subjects):
    humans = [row for row in subjects if row['kind'] == 'human']
    props = [row for row in subjects if row['kind'] == 'prop']
    for card, section in enumerate(source_scene_sections(source)):
        for clause in re.split(r'[.!?;\n]', mask_dialogue(section['text'])):
            pattern = (r'(?P<start>.*?)\s*양(?:쪽|옆)에서\s+(?P<item>.+?)(?:을|를)\s+'
                       r'(?:집어\s*)?들(?:어|고)\s+(?P<end>.+?)\s*양(?:쪽|옆)에\s*내려\s*놓')
            match = re.search(pattern, clause)
            if not match or re.search(r'함께\s*하나|같은\s*물건|않|시늉|척', clause):
                continue
            actors = numbered_cast_group_members(match['start'], humans)
            origin = [obj for obj in props if _mentions_entity(match['start'], obj)]
            destination = [obj for obj in props if _mentions_entity(match['end'], obj)]
            items = [obj for obj in props if obj['label'] == match['item'].strip()]
            if len(actors) == 2 and len(origin) == len(destination) == len(items) == 1:
                yield card, clause.strip(), sorted(actors), items[0], origin[0], destination[0]


def _side_points(fixture, item, axis, sign, along, stance):
    clearance = fixture['size'][axis]/2 + max(item['size'][:2])/2 + .13
    local = [0.,0.,0.]
    local[axis] = sign*clearance
    local[1-axis] = along * fixture['size'][1-axis]
    offset = _scene_rotate_xy(local,fixture['yaw'])
    item_position = [fixture['position'][i]+offset[i] for i in (0,1)] + [0.]
    radial, tangent = stance
    local[axis] += sign*radial
    local[1-axis] += tangent
    offset = _scene_rotate_xy(local,fixture['yaw'])
    actor_position = [fixture['position'][i]+offset[i] for i in (0,1)] + [0.]
    return item_position, actor_position


def _add_lanes(plan, card, shot, actors, items, source_item, origin, destination, axes, signs, offsets, stance):
    start, end = shot['start'], shot['end']
    begin, stop = start + .82, end - .92
    if stop <= begin:
        return None
    ids = {item['id'] for item in items}
    axis, end_axis = axes
    origin_offset, destination_offset = offsets
    targets = {row['id']: row for row in plan['subjects']}
    staged = []
    for actor, item, sign in zip(actors, items, signs):
        pickup, pose = _side_points(origin,item,axis,sign,origin_offset,stance)
        landing, finish = _side_points(destination,item,end_axis,sign,destination_offset,(.28,0.))
        targets[actor]['position'] = pose
        targets[actor]['yaw'] = face_camera_yaw(pose,pickup,targets[actor]['yaw'])
        targets[item['id']]['position'] = pickup
        targets[item['id']].pop('floorContactUntil',None)
        targets[item['id']].pop('floorContact',None)
        staged.append((actor,item,pose,finish,landing))
    moving_people = {row['subject'] for row in plan['tracks'] if row['action'] in ('walk','run','move')
                     and row['start'] < end and row['end'] > start and targets[row['subject']]['kind'] == 'human'}
    for actor,item,stance,finish,landing in staged:
        path = _route(plan,actor,begin,stop,finish,ignore=ids | moving_people)
        if not path or math.dist(stance,finish) < .22:
            return None
        shared = {'subject':actor,'sourceCard':card,'sourceBeat':shot['sourceBeat']}
        yaw = face_camera_yaw(finish,landing,targets[actor]['yaw'])
        root = {**shared,'action':'walk','channel':'movement','target':None,'start':begin,'end':stop,
                'position':finish,'yaw':yaw}
        if len(path)>2:
            root['motionPath'] = path[1:-1]
        plan['tracks'].extend([
            {**shared,'action':'hold','channel':'gesture','target':item['id'],'ownership':'keep',
             'sourceItem':source_item,'pickupSupport':origin['id'],'start':start,'end':begin,
             'position':stance,'yaw':targets[actor]['yaw']},
            root,
            {**shared,'action':'hold','channel':'gesture','target':item['id'],'ownership':'release',
             'sourceItem':source_item,'placementReference':destination['id'],'releasePosition':landing,
             'start':stop,'end':end-.12,'position':finish,'yaw':yaw},
        ])
    people = [row['id'] for row in plan['subjects'] if row['kind'] == 'human']
    for frame in range(0,math.ceil(end*24),3):
        roots = {key:sample_track(plan,key,frame/24)['position'][:2] for key in people}
        if any(math.dist(roots[actor],roots[other]) < .40 for actor in actors for other in people if actor != other):
            return None
    return plan


def repair_distributed_carries(plan, source, duration):
    for card, quote, actors, item, origin, dest in _carry_clauses(source, plan['subjects']):
        cards = [row for row in plan['scenes'] if row.get('sourceCard') == card]
        cast = [row for row in plan['subjects'] if row['id'] in actors]
        if (len(cards) != 1 or any(row.get('geometryLocked') for row in (item, origin, dest, *cast))
                or any((row.get('initialState') or {}).get('posture') not in (None,'standing') for row in cast)):
            continue
        shot, = cards
        relevant = [row for row in plan['tracks'] if row['subject'] in actors or row.get('target') == item['id']]
        def placeholder(row):
            if row['action'] == 'idle':
                return True
            if any(row.get(key) for key in ('ownership','hand','handPosition','pickupSupport','releaseTarget')):
                return False
            return (row['action'] == 'hold' and row.get('target') == item['id']
                    or row['action'] == 'lower_arms' and row.get('target') == dest['id'])

        blockers = [row for row in relevant if (
            row['subject'] not in actors or row.get('sourceCard') != card
            or not placeholder(row))]
        if blockers or any(row.get('owner') in actors or row.get('prop') == item['id']
                           for row in plan.get('initialOwnership', ())):
            continue
        for axes, signs, offsets, stance in product(((1,1),(0,0),(1,0),(0,1)), ((-1,1),(1,-1)),
                                                   product((0.,-.45,.45), repeat=2),
                                                   ((.28,0.),(-.15,.29),(-.15,-.29))):
                candidate = deepcopy(plan)
                index = 2
                taken = {row['id'] for row in plan['subjects']}
                while f"{item['id']}_{index}" in taken:
                    index += 1
                twin = {**deepcopy(item),'id':f"{item['id']}_{index}", 'label':f"{item['label']} {index}"}
                candidate['subjects'].append(twin)
                candidate['tracks'] = [row for row in candidate['tracks'] if row not in relevant]
                first = next(row for row in candidate['subjects'] if row['id'] == item['id'])
                if not _add_lanes(candidate,card,shot,actors,[first,twin],item['id'],origin,dest,axes,signs,offsets,stance):
                    continue
                candidate['tracks'].sort(key=lambda row:(row['start'],row['end']))
                try:
                    candidate = validate_scene(candidate,duration)
                except SceneValidationError:
                    continue
                return candidate,[{'sourceCard':card,'sourceQuote':quote,'actors':actors,
                                   'items':[item['id'],twin['id']],'reason':'distributed_side_pickup_and_carry'}]
    return plan,[]
