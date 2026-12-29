"""Blend grounded prop travel with a source-directed oral pickup."""
from copy import deepcopy
import math
import re

from ..resources.scene_animals import animal_geometry
from ..resources.scene_motion import face_camera_yaw, sample_track
from ..scene.scene_contract import SceneValidationError, validate_scene
from ..scene.scene_execution_audit import _source_prop_displacement
from ..scene.scene_execution_links import _mentions_entity
from ..scene.scene_intent import source_scene_sections
from ..scenario.sections import mask_dialogue
from .locomotion_repair import _space
from .space_prototype.space import route

_ORAL = re.compile(r'입(?:으로|에)\s*(?:집|물|문|잡|받)|\b(?:picks? up|grabs?)\b.{0,35}\b(?:its|the) mouth\b', re.I)
_NEGATION = re.compile(r'않|금지|시늉|척|\b(?:not|never)\b', re.I)


def _roll_pairs(plan, sections):
    humans = [row for row in plan['subjects'] if row['kind'] == 'human']
    props = [row for row in plan['subjects'] if row['kind'] == 'prop']
    animals = [row for row in plan['subjects'] if row['kind'] == 'quadruped']
    pending = {}
    for card, scene in enumerate(sections):
        for clause in re.split(r'[.!?。;\n]+', mask_dialogue(scene['text'])):
            oral = _ORAL.search(clause)
            before_pickup = clause[:oral.start()] if oral else clause
            for quote, participants, item, mode in _source_prop_displacement(before_pickup, humans, props):
                if (mode == 'roll' and len(participants) == 1
                        and re.search(r'바닥|지면|\b(?:floor|ground)\b', quote, re.I)):
                    pending[item] = card, participants[0], quote
                else:
                    pending.pop(item, None)
            if not oral or _NEGATION.search(clause):
                continue
            items = [row['id'] for row in props if _mentions_entity(clause, row)]
            # The action's subject must be unique even when both actors share a sentence.
            candidates = [row for row in animals if _mentions_entity(clause, row)]
            if len(items) == len(candidates) == 1 and items[0] in pending:
                item = items[0]
                roll_card, roller, quote = pending.pop(item)
                if card - roll_card <= 1:
                    yield roll_card, card, roller, item, candidates[0]['id'], quote, clause.strip()


def _paths(plan, roller, prop, carrier, start, arrival, chase_start):
    space = _space(plan, roller, start, arrival)
    if not space:
        return None
    item, animal = prop['id'], carrier['id']
    space['fixtures'] = [row for row in space['fixtures'] if row['id'] not in (item,animal)]
    human = sample_track(plan,roller,start)
    actor = sample_track(plan, animal, chase_start)['position']
    roll_origin = sample_track(plan, item, start - 1e-6)['position'] if start else None
    if roll_origin and (math.dist(roll_origin[:2], human['position'][:2]) > .85
                        or abs(roll_origin[2] - human['position'][2]) > .10):
        return None
    nose = animal_geometry(carrier['kind'],carrier['label'])['nose'][0]
    gap = max(.20,nose[1]*carrier['size'][1])
    for delta in (0,28,-28,52,-52,75,-75):
        angle = math.radians(human['yaw']+delta)
        axis = (-math.sin(angle),math.cos(angle))
        origin = roll_origin or [human['position'][i]+axis[i]*.48 for i in range(2)]+[human['position'][2]]
        for length in (1.65,1.15,.80):
            end = [origin[i]+axis[i]*length for i in range(2)]+[origin[2]]
            distance = math.dist(actor[:2],end[:2])
            if distance <= gap+.22:
                continue
            near = [end[i]+(actor[i]-end[i])*gap/distance for i in range(2)]+[actor[2]]
            try:
                rolling = route(space,origin,end,max(prop['size'][:2])/2)
                walking = route(space,actor,near,.20)
            except ValueError:
                continue
            if len(rolling)==2 and sum(math.dist(a,b) for a,b in zip(walking,walking[1:])) <= (arrival-chase_start)*1.3:
                return origin,end,near,walking
    return None


def repair_roll_acquisition(plan, source, duration):
    sections = source_scene_sections(source)
    pairs = list(_roll_pairs(plan,sections))
    if len(pairs)!=1:
        return plan,[]
    card, pickup_card, roller, item, animal, quote, pickup_quote = pairs[0]
    result = deepcopy(plan)
    scenes = [row for row in result['scenes'] if row.get('sourceCard') == card]
    pickup_scenes = [row for row in result['scenes'] if row.get('sourceCard') == pickup_card]
    if not scenes or not pickup_scenes:
        return plan, []
    subjects = {row['id']: row for row in result['subjects']}
    prop, carrier = subjects[item], subjects[animal]
    start, roll_end = scenes[0]['start'], scenes[-1]['end']
    pickup_end = pickup_scenes[-1]['end']
    initial = [row for row in result.get('initialOwnership', ()) if row['prop'] == item]
    links = result.setdefault('executionLinks', {'attachments': [], 'contacts': [], 'requirements': []})
    if (prop.get('geometryLocked') or carrier.get('geometryLocked') or max(prop['size']) > .38
            or any(row['owner'] != roller for row in initial)
            or any(row['subject'] == item and row['start'] < pickup_end and start < row['end']
                   for row in links.get('attachments', ()))
            or any(row['kind'] in ('oral_pickup', 'ground_roll') and item in (row['subject'], row['target'])
                   for row in links['requirements'])):
        return plan, []
    same_scene = card == pickup_card
    pickup_start = start + (roll_end-start)*.60 if same_scene else pickup_scenes[0]['start']
    arrival = pickup_start if same_scene else pickup_start + min(.75, (pickup_end-pickup_start)*.30)
    chase_start = start + min(.65, (pickup_start-start)*.25)
    finish = min(pickup_start-.4, roll_end, start+1.65)
    if finish-start < .65 or pickup_end-arrival < .70:
        return plan, []
    preceding_approaches = [track for track in result['tracks']
                            if track['subject'] == animal and track.get('target') == item
                            and (track.get('motion') or {}).get('mode') == 'approach'
                            and not track.get('passage') and start <= track['start'] < chase_start
                            and track.get('sourceCard') == card and track['end'] >= chase_start - 1/24]
    if preceding_approaches:
        # The source asks for one uninterrupted pursuit of a moving target.
        # Fold an immediately preceding approach into that pursuit.
        chase_start = min(track['start'] for track in preceding_approaches)
    tracks = []
    for track in result['tracks']:
        subject, action = track['subject'], track['action']
        if subject == item and action in ('move', 'idle'):
            window = start, pickup_end
        elif subject == roller and track.get('target') == item and action == 'hold':
            window = start, finish
        elif subject == animal and action in ('walk', 'run', 'move', 'idle'):
            window = chase_start, arrival
        else:
            tracks.append(track)
            continue
        low, high = window
        if track['end'] <= low or track['start'] >= high:
            tracks.append(track)
        elif action == 'idle':
            if low - track['start'] >= 1 / 24:
                tracks.append({**track, 'end': low})
        elif track['start'] < start or track['end'] > pickup_end:
            # Keep previously authored motion across the repair boundary intact.
            return plan, []
    paths = _paths({**result, 'tracks': tracks}, roller, prop, carrier, start, arrival, chase_start)
    if not paths:
        return plan, []
    origin, goal, near, walking = paths
    if not start:
        prop['position'] = origin
        result['initialOwnership'] = [row for row in result.get('initialOwnership', ()) if row['prop'] != item]
    common = {'sourceCard': card, 'sourceBeat': scenes[0]['sourceBeat'], 'channel': 'movement'}
    tracks.append({**common, 'subject': item, 'action': 'move', 'target': None, 'position': goal,
                   'yaw': prop['yaw'], 'start': start, 'end': finish,
                   'motion': {'mode': 'roll', 'reference': 'absolute', 'distance': None, 'evidence': quote}})
    chase = {**common, 'subject': animal, 'action': 'run', 'target': None, 'position': near,
             'start': chase_start, 'end': arrival, 'yaw': face_camera_yaw(near, goal, carrier['yaw'])}
    if len(walking)>2:
        chase['motionPath'] = walking[1:-1]
    result['tracks'] = sorted([*tracks,chase],key=lambda t:(t['start'],t['end']))
    carry = pickup_card+1<len(sections) and any(
        not _NEGATION.search(line) and re.search(r'들고|문\s*채|물고|\bcarry\w*',line,re.I)
        and _mentions_entity(line,carrier) and _mentions_entity(line,prop)
        for line in re.split(r'[.!?;\n]',mask_dialogue(sections[pickup_card+1]['text'])))
    links = result.setdefault('executionLinks',{'attachments':[],'contacts':[],'requirements':[]})
    links['requirements'].extend([
        {'kind':'oral_pickup','subject':animal,'target':item,'start':arrival,'end':duration if carry else pickup_end},
        {'kind':'ground_roll','subject':item,'target':None,'start':start,'end':finish,'expectedDistance':math.dist(origin,goal)},
    ])
    try:
        validated = validate_scene(result,duration)
    except SceneValidationError:
        return plan,[]
    return validated,[{'reason':'source_roll_then_oral_pickup','prop':item,'roller':roller,'carrier':animal,
                        'roll':quote,'pickup':pickup_quote,'distance':math.dist(origin,goal)}]
