"""Schedule a grounded placement, later pickup and a measured handover."""
from copy import deepcopy
import math
import re

from ..resources.scene_motion import face_camera_yaw, sample_track
from ..resources.scene_props import scene_support_is_planar
from ..scenario.sections import mask_dialogue
from ..scene.scene_contract import SceneValidationError, action_channel, validate_scene
from ..scene.scene_execution_audit import source_handover_requests
from ..scene.scene_execution_links import _is_clause_subject
from ..scene.scene_intent import source_scene_sections
from .locomotion_repair import _space
from .space_prototype.space import route


def _placed_before(source, item, actors, props):
    for clause in re.split(r'[.!?;\n]', mask_dialogue(source)):
        if (not re.search(r'내려\s*놓|(?<![가-힣])놓(?:는다|은|고)',clause)
                or re.search(r'않|금지|척|시늉',clause)
                or not re.search(re.escape(item['label'])+r'(?:을|를)(?![가-힣])',clause)):
            continue
        people = [row for row in actors if _is_clause_subject(clause,row)]
        fixtures = [row for row in props if row['id']!=item['id']
                    and re.search(re.escape(row['label'])+r'\s*(?:의\s*)?(?:상판|위)\s*에',clause)
                    and scene_support_is_planar(row)]
        if len(people)==len(fixtures)==1:
            yield people[0]['id'],fixtures[0]['id'],clause.strip()


def _route(plan, actor, begin, stop, destination, *, ignore=()):
    space = _space(plan,actor,begin,stop)
    if not space:
        return None
    space['fixtures'] = [row for row in space['fixtures'] if row['id'] not in ignore]
    origin = sample_track(plan,actor,begin)['position']
    try:
        points = route(space,origin,destination,.19,allow_clearance_exit=True)
    except ValueError:
        return None
    if sum(math.dist(a,b) for a,b in zip(points,points[1:])) > (stop-begin)*1.45:
        return None
    return points


def repair_placed_handover(plan, source, duration):
    sections = source_scene_sections(source)
    actors = [row for row in plan['subjects'] if row['kind']=='human']
    props = [row for row in plan['subjects'] if row['kind']=='prop']
    objects = {row['id']:row for row in plan['subjects']}
    matches = []
    for card in range(1,len(sections)):
        for quote,giver,receiver,item in source_handover_requests(sections[card]['text'],actors,props):
            for owner,support,placement in _placed_before(sections[card-1]['text'],objects[item],actors,props):
                matches.append((card,giver,receiver,item,owner,support,placement,quote))
    if len(matches)!=1:
        return plan,[]
    card,giver,receiver,item,owner,support,placement,quote = matches[0]
    initial = [r for r in plan.get('initialOwnership',()) if r['prop']==item]
    if len(initial)!=1 or initial[0]['owner']!=owner or any(objects[k].get('geometryLocked') for k in (giver,receiver,owner,item,support)):
        return plan,[]
    place_shots = [row for row in plan['scenes'] if row.get('sourceCard')==card-1]
    pass_shots = [row for row in plan['scenes'] if row.get('sourceCard')==card]
    if not place_shots or not pass_shots:
        return plan,[]
    a,b = place_shots[0]['start'],place_shots[-1]['end']
    c,d = pass_shots[0]['start'],pass_shots[-1]['end']
    if min(b-a,d-c)<2.5 or abs(b-c)>.001:
        return plan,[]
    fixture = objects[support]
    angle = math.radians(fixture['yaw'])
    x_axis,y_axis = (math.cos(angle),math.sin(angle)),(-math.sin(angle),math.cos(angle))
    placement_time, approach_end, receive_start = b-.95,c+(d-c)*.53,c+(d-c)*.78
    selected = None
    for axis,cross,width in ((y_axis,x_axis,fixture['size'][1]),(x_axis,y_axis,fixture['size'][0])):
        for sign in (1,-1):
            edge = [fixture['position'][i]+sign*axis[i]*(width*.5+.34) for i in range(2)]
            place_goal = [*edge,0.]
            for approach in (*[tuple(side*v for v in cross) for side in (-1,1)],
                             tuple(sign*v for v in axis)):
                incoming_goal = [edge[i]+approach[i]*.68 for i in range(2)]+[0.]
                out_path = _route(plan,owner,a,placement_time,place_goal,ignore=(item,))
                pickup_path = _route(plan,giver,c,approach_end,place_goal,ignore=(item,owner))
                incoming = _route(plan,receiver,c,receive_start,incoming_goal,ignore=(item,giver,owner))
                if not all(path is not None for path in (out_path,pickup_path,incoming)):
                    continue
                owner_goal = None
                if owner != giver:
                    for side in (-1,1):
                        standby = [edge[i]+cross[i]*side*.70+axis[i]*sign*.38 for i in range(2)]+[0.]
                        if math.dist(standby,incoming_goal) < .66:
                            continue
                        # After placement the outgoing actor clears the pickup slot
                        # while the next actor approaches, preserving the placed item.
                        shifted = {**plan,'subjects':[dict(row,position=place_goal) if row['id']==owner else row
                                                       for row in plan['subjects']],
                                   'tracks':[t for t in plan['tracks'] if t['subject']!=owner]}
                        clearance = _route(shifted,owner,c,c+.9,standby,ignore=(item,giver,receiver))
                        if clearance:
                            owner_goal = standby, clearance
                            break
                    if owner_goal is None:
                        continue
                selected = place_goal,incoming_goal,out_path,pickup_path,incoming,owner_goal
                break
            if selected:
                break
        if selected:
            break
    if selected is None:
        return plan,[]
    place_goal,receive_goal,out_path,pickup_path,incoming,owner_goal = selected
    result = deepcopy(plan)
    occupants = {owner:{card-1,card}, giver:{card}, receiver:{card}}
    if giver==owner or receiver==owner:
        occupants[owner] = {card-1,card}
    revised = []
    for track in result['tracks']:
        actor,k = track['subject'],track.get('sourceCard')
        if k not in occupants.get(actor,()):
            revised.append(track)
        elif action_channel(track['action'],track.get('bodyPart')) in ('movement','posture'):
            if (track['action'] not in ('walk','move','idle','turn') or track.get('passage')
                    or track.get('target') not in (None,support,item,owner,giver,receiver)):
                return plan,[]
        elif track.get('target')!=item:
            if action_channel(track['action'],track.get('bodyPart'))=='gesture':
                return plan,[]
            revised.append(track)
    def walking(actor,start,end,goal,path,look,shot,scene):
        if math.dist(path[0],goal)<.12:
            return
        track={'subject':actor,'action':'walk','channel':'movement','target':None,'start':start,'end':end,
               'sourceCard':scene,'sourceBeat':shot['sourceBeat'],'position':goal,
               'yaw':face_camera_yaw(goal,look,objects[actor]['yaw'])}
        if len(path)>2:
            track['motionPath']=path[1:-1]
        revised.append(track)
    def holding(actor,start,end,pos,ownership,hand,shot,scene,**fields):
        revised.append({'subject':actor,'action':'hold','channel':'gesture','target':item,
                        'start':start,'end':end,'position':pos,'yaw':objects[actor]['yaw'],
                        'ownership':ownership,'sourceCard':scene,'sourceBeat':shot['sourceBeat'],
                        **({'hand':hand} if hand else {}),**fields})
    walking(owner,a,placement_time,place_goal,out_path,fixture['position'],place_shots[0],card-1)
    holding(owner,placement_time,b,place_goal,'release',initial[0]['hand'],place_shots[0],card-1,releaseTarget=support)
    if owner_goal:
        walking(owner,c,c+.9,owner_goal[0],owner_goal[1],fixture['position'],pass_shots[0],card)
    walking(giver,c,approach_end,place_goal,pickup_path,fixture['position'],pass_shots[0],card)
    walking(receiver,c,receive_start,receive_goal,incoming,place_goal,pass_shots[0],card)
    holding(giver,approach_end,receive_start,place_goal,'keep',None,pass_shots[0],card,pickupSupport=support)
    holding(receiver,receive_start,d,receive_goal,'transfer',None,pass_shots[0],card)
    result['tracks'] = sorted(revised,key=lambda t:(t['start'],t['end']))
    try:
        validated = validate_scene(result,duration)
    except SceneValidationError:
        return plan,[]
    return validated,[{'reason':'source_placement_pickup_handover','sourceCard':card,'prop':item,'support':support,
                       'placer':owner,'donor':giver,'receiver':receiver,'placementQuote':placement,'sourceQuote':quote}]
