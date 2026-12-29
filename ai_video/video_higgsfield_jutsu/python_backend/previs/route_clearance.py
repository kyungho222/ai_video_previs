"""Stage source-directed clearance for a shared travel lane."""
from copy import deepcopy
import math
import re

from ..resources.scene_motion import face_camera_yaw, sample_track
from ..scene.object_union import numbered_cast_group_members
from ..scene.scene_contract import SceneValidationError, validate_scene
from ..scene.scene_execution_links import _is_clause_subject
from ..scene.scene_intent import source_scene_sections
from ..scenario.sections import mask_dialogue
from .locomotion_repair import _space
from .space_prototype.space import route


_CLEAR_LANE = re.compile(
    r'(?:통로|이동로|동선|길|진로)(?:을|를)?\s*(?:비켜|비워|터\s*주)'
    r'|\b(?:clear|make way|step aside)\b[^.!?]{0,35}\b(?:lane|path|aisle|way)\b', re.I)
_NEGATED = re.compile(r'않|말고|금지|\b(?:not|never)\b', re.I)


def _projection(point, start, end):
    dx, dy = end[0] - start[0], end[1] - start[1]
    length = math.hypot(dx, dy)
    if length < .01:
        return None
    along = ((point[0]-start[0])*dx + (point[1]-start[1])*dy) / length
    side = (-dy / length, dx / length)
    signed_distance = sum((point[i]-start[i])*side[i] for i in range(2))
    nearest = [start[0]+dx*max(0.,min(1.,along/length)), start[1]+dy*max(0.,min(1.,along/length))]
    return math.dist(point[:2], nearest), side, signed_distance


def _yield_lane(plan, actors, lanes, start, stop, shot, quote):
    tracks = []
    reserved = []
    for actor in actors:
        ident = actor['id']
        overlapping = [row for row in plan['tracks'] if row['subject'] == ident
                       and row.get('channel', 'movement') in ('movement', 'posture')
                       and row['start'] < stop and start < row['end']]
        if any(row['action'] != 'idle' for row in overlapping):
            continue
        point = sample_track(plan, ident, start)['position']
        projections = [hit for a,b in lanes if (hit := _projection(point,a,b)) is not None]
        if not projections or not (space := _space(plan, ident, start, stop)):
            continue
        _, sideways, side_distance = min(projections, key=lambda hit: hit[0])
        direction = 1 if side_distance >= 0 else -1
        space['fixtures'].extend(reserved)
        for sign in (direction, -direction):
            for distance in (.60, .45, .75):
                goal = [point[i] + sign*distance*sideways[i] for i in range(2)] + [point[2]]
                clearance = [hit[0] for a,b in lanes if (hit := _projection(goal,a,b)) is not None]
                if not clearance or min(clearance) < .52:
                    continue
                try:
                    path = route(space, point, goal, .19, allow_clearance_exit=True)
                except ValueError:
                    continue
                if sum(math.dist(a,b) for a,b in zip(path,path[1:])) > (stop-start)*1.10:
                    continue
                break
            else:
                continue
            break
        else:
            continue
        yaw = face_camera_yaw(point, goal, actor['yaw'])
        row = {'subject': ident, 'action': 'walk', 'channel': 'movement', 'target': None,
               'start': start, 'end': stop, 'yaw': yaw, 'position': goal,
               'sourceCard': shot['sourceCard'], 'sourceBeat': shot['sourceBeat'],
               'motion': {'mode': 'linear', 'reference': 'absolute', 'distance': None, 'evidence': quote}}
        if len(path) > 2:
            row['motionPath'] = path[1:-1]
        tracks.append(row)
        reserved.append({'id': ident, 'center': goal[:2], 'size': [.46,.46,actor['size'][2]], 'yaw': 0})
    return tracks


def repair_requested_lane_clearance(plan, source, duration):
    result = deepcopy(plan)
    people = [row for row in result['subjects'] if row['kind'] == 'human' and not row.get('geometryLocked')]
    notes = []
    for card, section in enumerate(source_scene_sections(source)):
        shots = [row for row in result['scenes'] if row.get('sourceCard') == card]
        if not shots:
            continue
        for clause in re.split(r'[.!?;。\n]', mask_dialogue(section['text'])):
            hit = _CLEAR_LANE.search(clause)
            if not hit or _NEGATED.search(clause):
                continue
            segment = clause[:hit.start()]
            selected = numbered_cast_group_members(segment, people)
            selected.update(row['id'] for row in people if _is_clause_subject(segment, row))
            travel = [row for row in result['tracks'] if row.get('sourceCard') == card and row['subject'] not in selected
                      and row['action'] in ('walk', 'run', 'move') and row.get('channel') == 'movement']
            if not selected or len({row['subject'] for row in travel}) != 1:
                continue
            lanes = []
            for row in travel:
                points = [sample_track(result,row['subject'],row['start'])['position'],
                          *row.get('motionPath',()), row['position']]
                lanes.extend((a,b) for a,b in zip(points,points[1:]) if math.dist(a,b) > .20)
            start = shots[0]['start']
            stop = min(start+1., shots[-1]['end'], min(row['end'] for row in travel))
            if stop-start < .55:
                continue
            rows = _yield_lane(result, [row for row in people if row['id'] in selected],
                               lanes, start, stop, shots[0], clause.strip())
            for row in rows:
                revised = []
                for prior in result['tracks']:
                    if (prior['subject'] == row['subject'] and prior['action'] == 'idle'
                            and prior.get('channel') == 'movement' and prior['start'] < stop and start < prior['end']):
                        if start-prior['start'] >= 1/24:
                            revised.append({**prior,'end':start})
                        if prior['end']-stop >= 1/24:
                            revised.append({**prior,'start':stop,'position':row['position'],'yaw':row['yaw']})
                    else:
                        revised.append(prior)
                result['tracks'] = sorted([*revised,row],key=lambda item:(item['start'],item['end']))
                notes.append({'reason':'source_lane_clearance','subject':row['subject'],
                              'sourceCard':card,'sourceQuote':clause.strip()})
    if not notes:
        return plan, []
    try:
        return validate_scene(result,duration), notes
    except SceneValidationError:
        return plan, []
