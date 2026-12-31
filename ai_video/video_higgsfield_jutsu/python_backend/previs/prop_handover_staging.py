"""Schedule a grounded placement, later pickup and a measured handover."""
from copy import deepcopy
import math
import re

from ..resources.scene_motion import _scene_rotate_xy, face_camera_yaw, human_pose, sample_track
from ..resources.scene_props import scene_support_bounds, scene_support_is_planar
from ..scenario.sections import mask_dialogue
from ..scene.scene_contract import SceneValidationError, action_channel, validate_scene
from ..scene.scene_execution_audit import source_handover_requests
from ..scene.scene_execution_links import _is_clause_subject, _mentions_entity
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


def restore_opening_hold(plan, source, owner, item):
    """Recover a uniquely stated starting grip, without inventing a later pickup."""
    cards = source_scene_sections(source)
    objects = {row['id']: row for row in plan['subjects']}
    if not cards or owner not in objects or item not in objects:
        return None
    candidates = []
    for clause in re.split(r'[.!?;\n]', mask_dialogue(cards[0]['text'])):
        if (not _is_clause_subject(clause,objects[owner])
                or re.search(r'집어|잡아|꺼내|들어\s*올리|않|척|시늉',clause)
                or not re.search(re.escape(objects[item]['label']) + r'\s*(?:을|를)\s+들고\s',clause)):
            continue
        candidates.append(clause.strip())
    if len(candidates) != 1:
        return None
    quote, = candidates
    marked = ('left' if '왼손' in quote else 'right' if '오른손' in quote else None)
    occupied = {row.get('hand') or 'right' for row in plan.get('initialOwnership', ()) if row['owner'] == owner}
    hand = next((side for side in ((marked,) if marked else ('right','left')) if side not in occupied),None)
    return {'prop':item,'owner':owner,'hand':hand,'evidence':quote} if hand else None


def restore_passage_carry(plan, source, actor, passage, card):
    """Keep a portable prop across an entry if its first authored action is a later put-down."""
    cards = source_scene_sections(source)
    if card != 0 or len(cards) < 2:
        return []
    objects = {row['id']: row for row in plan['subjects']}
    solo = sum(row['kind'] == 'human' for row in objects.values()) == 1
    opening_subject = re.search(r'(?:^|\s)([가-힣]+)(?:이|가|은|는)\s', passage['sourceQuote'])
    existing = {row['prop'] for row in plan.get('initialOwnership', ())}
    occupied = {row.get('hand') or 'right' for row in plan.get('initialOwnership', ()) if row['owner'] == actor}
    free = [hand for hand in ('right', 'left') if hand not in occupied]
    changes = []
    for prop in objects.values():
        ident = prop['id']
        if (ident in existing or ident == passage['boundary'] or prop['kind'] != 'prop'
                or prop.get('geometryLocked') or prop.get('geometryRole') == 'region'
                or max(prop['size']) > 1.
                or not prop['label'] or any(row.get('target') == ident and row.get('sourceCard', 0) <= card
                                            for row in plan['tracks'])):
            continue
        # Do not infer a starting grip for already mentioned items or items with an
        # authored pickup, transfer, or placement before the first release clause.
        named = re.compile(r'(?<![가-힣])' + re.escape(prop['label']), re.I)
        if named.search(mask_dialogue(cards[card]['text'])):
            continue
        first, body = next(((clause.strip(), section['text']) for section in cards[card + 1:]
                      for clause in re.split(r'[.!?;\n]', mask_dialogue(section['text']))
                      if named.search(clause)), ('', ''))
        release = re.search(r'내려\s*놓|내려\s*두|\b(?:puts?|sets?)\s+down\b', first, re.I)
        context = body[:body.find(first) + len(first)] if solo and first in body else first
        same_role = opening_subject and re.search(r'(?<![가-힣])' + re.escape(opening_subject[1])
                                                  + r'(?:이|가|은|는)\s', context)
        release_item = release and re.search(named.pattern + r'\s*(?:을|를)(?![가-힣])',
                                             first[:release.start()], re.I)
        if (release_item and first in source and (_is_clause_subject(first, objects[actor]) or same_role)
                and not re.search(r'집어|잡아|꺼내|올리|받아|않|금지|시늉|척|\b(?:pick|take|not)\b', first, re.I)
                and not any(row.get('target') == ident and row.get('ownership') in ('acquire','transfer')
                            for row in plan['tracks'])):
            changes.append({'prop': ident, 'owner': actor, 'evidence': first})
    if len(changes) > len(free):
        return []
    for row, hand in zip(changes, free):
        plan.setdefault('initialOwnership', []).append({**row, 'hand': hand})
    return changes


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
    intervening_release = any(row.get('target') == item and row.get('ownership') in ('release','transfer')
                              and row.get('sourceCard', card) < card - 1 for row in plan['tracks'])
    restored = restore_opening_hold(plan,source,owner,item) if not initial and not intervening_release else None
    if restored:
        initial = [restored]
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
    if restored:
        result.setdefault('initialOwnership', []).append(restored)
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
    placing_yaw = face_camera_yaw(place_goal,fixture['position'],objects[owner]['yaw'])
    contact = _placement_point(objects[item],fixture,
                               {'position':place_goal,'yaw':placing_yaw,'hand':initial[0]['hand']})
    contact = [*contact, fixture['position'][2]]
    walking(owner,a,placement_time,place_goal,out_path,fixture['position'],place_shots[0],card-1)
    holding(owner,placement_time,b,place_goal,'release',initial[0]['hand'],place_shots[0],card-1,releaseTarget=support)
    if owner_goal:
        walking(owner,c,c+.9,owner_goal[0],owner_goal[1],fixture['position'],pass_shots[0],card)
    walking(giver,c,approach_end,place_goal,pickup_path,contact,pass_shots[0],card)
    walking(receiver,c,receive_start,receive_goal,incoming,place_goal,pass_shots[0],card)
    holding(giver,approach_end,receive_start,place_goal,'keep',None,pass_shots[0],card,
            pickupSupport=support, yaw=face_camera_yaw(place_goal,contact,objects[giver]['yaw']))
    holding(receiver,receive_start,d,receive_goal,'transfer',None,pass_shots[0],card)
    result['tracks'] = sorted(revised,key=lambda t:(t['start'],t['end']))
    try:
        validated = validate_scene(result,duration)
    except SceneValidationError:
        return plan,[]
    return validated,[{'reason':'source_placement_pickup_handover','sourceCard':card,'prop':item,'support':support,
                       'placer':owner,'donor':giver,'receiver':receiver,'placementQuote':placement,'sourceQuote':quote}]


def _supported_relocations(plan, source):
    props = [obj for obj in plan['subjects'] if obj['kind'] == 'prop']
    for card, section in enumerate(source_scene_sections(source)):
        for quote in re.split(r'[.!?;\n]', mask_dialogue(section['text'])):
            pickup = re.search(r'들(?:고|어)|집(?:고|어)', quote)
            if (not pickup or re.search(r'않|금지|척|시늉', quote)
                    or not re.search(r'내려\s*놓|놓는다|올려\s*놓', quote[pickup.end():])):
                continue
            before, after = quote[:pickup.start()], quote[pickup.end():]
            actors = [obj['id'] for obj in plan['subjects'] if obj['kind'] == 'human'
                      and _mentions_entity(before, obj)]
            for item in props:
                for parent in props:
                    if parent is item or not re.search(
                            re.escape(parent['label']) + r'\s*(?:의\s*)?(?:위|상판)\s*(?:에\s*있는\s*)?'
                            + re.escape(item['label']) + r'\s*(?:을|를)', before):
                        continue
                    surfaces = [obj for obj in props if obj not in (parent, item) and _mentions_entity(after, obj)
                                and scene_support_is_planar(obj)]
                    if len(actors) == len(surfaces) == 1:
                        yield card, quote.strip(), actors[0], item, parent, surfaces[0]


def _surface_approaches(surface, origin):
    x, y, _ = surface['position']
    width, depth = surface['size'][:2]
    poses = []
    for side in (-1, 1):
        for margin in (.24, .32):
            for offset in (-.40, -.20, 0., .20, .40):
                for local in ([offset * width, side * (depth * .5 + margin), 0.],
                              [side * (width * .5 + margin), offset * depth, 0.]):
                    u, v, _ = _scene_rotate_xy(local, surface['yaw'])
                    poses.append([x + u, y + v, origin[2]])
    return sorted(poses, key=lambda pose: math.dist(pose, origin))


def _placement_point(parent, surface, place):
    side = (place.get('hand') or 'right')[0].upper()
    shoulder = human_pose({'action':'idle','phase':0.,'seconds':0.})['joints'][side + '_Shoulder']
    rel = [a+b-c for a,b,c in zip(place['position'],_scene_rotate_xy(shoulder,place['yaw']),surface['position'])]
    local = _scene_rotate_xy(rel, -surface['yaw'])
    low, high = scene_support_bounds(surface)
    turn = math.radians(parent['yaw'] - surface['yaw'])
    for axis, span in enumerate((high[i]-low[i] for i in (0,1))):
        extent = abs(math.cos(turn))*parent['size'][axis] + abs(math.sin(turn))*parent['size'][1-axis]
        inset = min(span, extent / surface['size'][axis]) / 2
        local[axis] = max(low[axis]+inset,min(high[axis]-inset,local[axis]/surface['size'][axis]))
        local[axis] *= surface['size'][axis]
    offset = _scene_rotate_xy(local,surface['yaw'])
    return [surface['position'][i]+offset[i] for i in (0,1)]


def align_handover_pickup(plan, source):
    """Face the last placed contact point while keeping the validated paths and ownership."""
    objects = {row['id']: row for row in plan['subjects']}
    actors = [row for row in objects.values() if row['kind'] == 'human']
    props = [row for row in objects.values() if row['kind'] == 'prop']
    changes = []
    for card, section in enumerate(source_scene_sections(source)):
        for quote, giver, receiver, item in source_handover_requests(section['text'], actors, props):
            incoming = [row for row in plan['tracks'] if row['subject'] == receiver
                        and row.get('target') == item and row.get('ownership') == 'transfer'
                        and row.get('sourceCard') == card]
            pickups = [row for row in plan['tracks'] if row['subject'] == giver and row.get('target') == item
                       and row.get('pickupSupport') and row.get('sourceCard') == card]
            if len(incoming) != 1 or len(pickups) != 1:
                continue
            pickup, = pickups
            support = pickup['pickupSupport']
            placed = [row for row in plan['tracks'] if row.get('target') == item and row.get('releaseTarget') == support
                      and row.get('ownership') == 'release' and row['end'] <= pickup['start']]
            approaches = [row for row in plan['tracks'] if row['subject'] == giver
                          and row['action'] in ('walk','move') and row.get('sourceCard') == card
                          and row.get('target') in (None,support,item) and not row.get('passage')
                          and abs(row['end']-pickup['start']) < 1e-6]
            if not placed or len(approaches) != 1 or support not in objects:
                continue
            release = max(placed,key=lambda row:row['end'])
            placing = sample_track(plan,release['subject'],max(release['start'],release['end']-1/24))
            contact = _placement_point(objects[item],objects[support],{**release,'yaw':placing['yaw']})
            approach, = approaches
            yaw = face_camera_yaw(approach['position'],[*contact,approach['position'][2]],approach['yaw'])
            before = approach['yaw']
            if abs((yaw-before+180)%360-180) < .1:
                continue
            approach['yaw'] = pickup['yaw'] = yaw
            changes.append({'reason':'handover_pickup_follows_support_contact','subject':giver,'target':item,
                            'sourceQuote':quote,'sourceCard':card,'previousYaw':before,'yaw':yaw})
    return changes


def repair_supported_relocations(plan, source, duration):
    """Recover a source-backed pickup off another object and a measured placement."""
    changes = []
    for card, quote, actor, item, parent, dest in _supported_relocations(plan, source):
        ident, carrier, support = item['id'], parent['id'], dest['id']
        shots = [row for row in plan['scenes'] if row.get('sourceCard') == card]
        placements = [row for row in plan['tracks'] if row.get('sourceCard') == card
                      and row.get('target') == carrier and row.get('releaseTarget') and row.get('ownership') == 'release']
        if not shots or len(placements) != 1:
            continue
        # A bare hold over the entire clause is a design placeholder. Preserve
        # an independently staged pickup, a known grip, and authored contacts.
        item_tracks = [row for row in plan['tracks'] if row.get('target') == ident or row['subject'] == ident]
        placeholders = [row for row in item_tracks if row['subject'] == actor and row.get('sourceCard') == card
                        and row['action'] in ('hold','reach') and not any(row.get(key) for key in
                        ('pickupSupport','releaseTarget','ownership','hand','handPosition','interactionTarget'))]
        if len(item_tracks) != len(placeholders) or len(placeholders) > 1:
            continue
        place, = placements
        if place['subject'] == actor or any(row['prop'] == ident for row in plan.get('initialOwnership', ())):
            continue
        if any(row['subject'] == ident for row in plan.get('executionLinks', {}).get('attachments', ())):
            continue
        start, end = shots[0]['start'], shots[-1]['end']
        old = [row for row in plan['tracks'] if row not in placeholders
               and row['subject'] == actor and row.get('sourceCard') == card
               and row.get('channel') in ('movement', 'posture', 'gesture')]
        if any(row['action'] not in ('walk','move','idle') or row.get('target') not in (None, carrier, support)
               or row.get('passage') for row in old):
            continue
        arrivals = [row for row in plan['tracks'] if row['subject'] == place['subject'] and row.get('sourceCard') == card
                    and row['action'] in ('walk', 'move') and abs(row['end'] - place['start']) < 1e-6]
        if len(arrivals) != 1:
            continue
        arrival, = arrivals
        candidate = deepcopy(plan)
        revised = [row for row in candidate['tracks'] if row not in old and row not in placeholders]
        candidate['tracks'] = revised
        arrival, place = (next(row for row in revised if row == target) for target in (arrival, place))
        carry_origin = sample_track(plan, place['subject'], arrival['start'])['position']
        approach_points = [carry_origin, *arrival.get('motionPath', ()), arrival['position']]
        approach_time = sum(math.dist(a, b) for a, b in zip(approach_points, approach_points[1:])) / 1.15
        arrival['end'] = min(arrival['end'], arrival['start'] + max(.35, approach_time))
        place_duration = place['end'] - place['start']
        place['start'] = arrival['end']
        place['end'] = place['start'] + place_duration
        later = [row for row in revised if row['subject'] == place['subject'] and row['action'] == 'walk'
                 and row.get('sourceCard') == card + 1 and abs(row['start'] - end) < 1e-6
                 and not row.get('target') and not row.get('passage') and not row.get('eventIds')]
        if len(later) == 1 and later[0]['end'] - later[0]['start'] < end - place['end']:
            departure, = later
            surface = next(obj for obj in candidate['subjects'] if obj['id'] == place['releaseTarget'])
            away = [place['position'][i] - surface['position'][i] for i in (0,1)]
            length = math.hypot(*away)
            travel_time = departure['end'] - departure['start']
            if length > .20 and not departure.get('motionPath'):
                normal = [value / length for value in away]
                tangent = [-normal[1], normal[0]]
                for distance in (.95, .75):
                    for offset in (0., .43, -.43, .86, -.86):
                        standby = [place['position'][i]+normal[i]*distance+tangent[i]*offset for i in (0,1)]
                        standby.append(place['position'][2])
                        path = _route(candidate,place['subject'],place['end'],place['end']+1.25,standby,
                                      ignore=(ident,carrier))
                        if path:
                            departure['position'] = standby
                            if len(path)>2:
                                departure['motionPath'] = path[1:-1]
                            travel_time = max(.45, sum(math.dist(a,b) for a,b in zip(path,path[1:]))/1.4)
                            break
                    else:
                        continue
                    break
            departure.update(start=place['end'] + 1/24, end=place['end'] + 1/24 + travel_time,
                             sourceCard=card, sourceBeat=shots[0]['sourceBeat'])
        origin = sample_track(candidate, actor, start)['position']
        surface = next(obj for obj in candidate['subjects'] if obj['id'] == place['releaseTarget'])
        contact = _placement_point(parent,surface,place)
        selected = None
        for goal in _surface_approaches(surface, origin):
            if math.dist(goal[:2], contact) > .59:
                continue
            path = _route(candidate, actor, start, end - 1.5, goal, ignore=(ident, carrier, place['subject']))
            if not path:
                continue
            travel_time = sum(math.dist(a,b) for a,b in zip(path,path[1:])) / 1.4
            put_at = end - .76
            for delay in (0., .35, .7, 1.05):
                begin = start + delay
                reach_at = max(place['end'] + 1/24, begin + travel_time)
                carry_at = reach_at + .58
                if carry_at >= put_at:
                    break
                approach = {'subject':actor,'action':'walk','channel':'movement','target':None,'start':begin,
                            'end':reach_at,'position':goal,'yaw':face_camera_yaw(goal,[*contact,goal[2]],0),
                            'sourceCard':card,'sourceBeat':shots[0]['sourceBeat']}
                if len(path) > 2:
                    approach['motionPath'] = path[1:-1]
                trial = {**candidate, 'tracks': [*revised, approach]}
                if any(math.dist(sample_track(trial, actor, frame / 24)['position'][:2],
                                 sample_track(trial, place['subject'], frame / 24)['position'][:2]) < .40
                       for frame in range(math.ceil(start*24), math.ceil(carry_at*24))):
                    continue
                for destination in _surface_approaches(dest, goal):
                    onward = _route(trial, actor, carry_at, put_at, destination, ignore=(ident,carrier))
                    if onward:
                        selected = approach, carry_at, put_at, onward
                        break
                if selected:
                    break
            if selected:
                break
        if selected is None:
            continue
        approach, carry_at, put_at, onward = selected
        shared = {'subject':actor,'sourceCard':card,'sourceBeat':shots[0]['sourceBeat']}
        goal, destination = approach['position'], onward[-1]
        yaw = face_camera_yaw(destination,dest['position'],approach['yaw'])
        pickup = {**shared,'action':'hold','channel':'gesture','target':ident,'ownership':'keep',
                  'pickupSupport':carrier,'start':approach['end'],'end':carry_at,'position':goal,'yaw':approach['yaw']}
        carry = {**shared,'action':'walk','channel':'movement','target':support,
                 'start':carry_at,'end':put_at,'position':destination,'yaw':yaw}
        events = list(dict.fromkeys(event for row in old if row.get('target') == support
                                    for event in row.get('eventIds', ())))
        if events:
            carry['eventIds'] = events
        if placeholders and (events := placeholders[0].get('eventIds')):
            pickup['eventIds'] = events[:]
        if len(onward) > 2:
            carry['motionPath'] = onward[1:-1]
        release = {**shared,'action':'hold','channel':'gesture','target':ident,'ownership':'release',
                   'releaseTarget':support,'start':put_at,'end':end-.12,'position':destination,'yaw':yaw}
        candidate['tracks'] = sorted([*revised, approach, pickup, carry, release],key=lambda row:(row['start'],row['end']))
        links = candidate.setdefault('executionLinks', {'contacts': [], 'requirements': []})
        height = scene_support_bounds(parent)[1][2] * parent['size'][2]
        links.setdefault('attachments', []).append(
            {'subject':ident,'parent':carrier,'offset':[0.,0.,height],'yawOffset':0.,'start':0.,'end':pickup['start']})
        links['requirements'] = [row for row in links.get('requirements', ())
                                 if not (row['kind'] == 'unsupported_detour_route_unresolved'
                                         and row.get('subject') == actor and row.get('target') == support
                                         and start <= row['start'] < end)]
        try:
            plan = validate_scene(candidate,duration)
        except SceneValidationError:
            continue
        changes.append({'reason':'source_supported_pickup_and_place','sourceCard':card,'subject':actor,
                        'target':ident,'parent':carrier,'releaseTarget':support,'sourceQuote':quote})
    return plan,changes


def _handover_roles(source, subjects):
    actors = [row for row in subjects if row.get('kind') == 'human']
    props = [row for row in subjects if row.get('kind') == 'prop']
    for card, section in enumerate(source_scene_sections(source) or [{'text': source}]):
        for quote, donor, receiver, item in source_handover_requests(section['text'], actors, props):
            give, _, receive = re.split(r'(건네고|전달하고|건넨 뒤)', quote, maxsplit=1) if re.search(
                r'건네고|전달하고|건넨 뒤', quote) else (quote, '', '')
            supports = [row['id'] for row in props if row['id'] != item and re.search(
                re.escape(row['label']) + r'\s*(?:위|상판)에\s*(?:내려\s*)?놓', receive)]
            yield dict(sourceCard=card, donor=donor, receiver=receiver, prop=item,
                       support=supports[0] if len(supports) == 1 else None, sourceQuote=quote,
                       donorHand=_specified_hand(give), receiverHand=_specified_hand(receive),
                       restoreInitial=not re.search(r'집어|꺼내|들어 올|줍', give))


def _specified_hand(text):
    hands = re.findall(r'(왼|오른)\s*손으로', text)
    return {'왼': 'left', '오른': 'right'}[hands[0]] if len(set(hands)) == 1 else None


def bind_source_handover_targets(direction, source):
    """Keep the transferred object separate from the actor and placement surface."""
    changes = []
    for roles in _handover_roles(source, direction.get('subjects', ())):
        giver, receiver, prop, support = (roles[key] for key in ('donor', 'receiver', 'prop', 'support'))
        for event in direction.get('eventStates', ()):
            if event.get('sourceCard') != roles['sourceCard']:
                continue
            actor = event.get('actor')
            target = event.get('target')
            if actor == giver and target == receiver:
                event.update(target=prop, recipient=receiver)
                for step in event.get('actions', ()):
                    if step.get('action') in ('hold', 'reach') and step.get('target') in (None, receiver):
                        step['target'] = prop
                changes.append({'reason': 'handover_prop_recipient_separated', **roles})
            elif actor == receiver and support and target == support and event.get('action') == 'place':
                event['target'] = prop
                for step in event.get('actions', ()):
                    if step.get('action') == 'hold' and step.get('target') in (None, support):
                        step.update(target=prop, ownership='release', releaseTarget=support)
                changes.append({'reason': 'handover_prop_placement_support_separated', **roles})
    return changes


def _card_shots(plan, card):
    return [row for row in plan['scenes'] if row.get('sourceCard', 0) == card]


def _track(actor, shot, action, start, end, position, yaw, **fields):
    if not fields.get('eventIds'):
        fields.pop('eventIds', None)
    if not fields.get('motionPath'):
        fields.pop('motionPath', None)
    fields.setdefault('target', None)
    return dict(subject=actor, action=action, channel=action_channel(action), start=start, end=end, position=position, yaw=yaw,
                sourceCard=shot.get('sourceCard', 0), sourceBeat=shot.get('sourceBeat', 0), **fields)


def _commit_tracks(original, revised, duration, change):
    revised['tracks'].sort(key=lambda row: (row['start'], row['end']))
    try:
        return validate_scene(revised, duration), [change]
    except SceneValidationError:
        return original, []


def repair_received_placement(plan, source, duration):
    """Stage a same-card handover and placement on the explicitly named support."""
    matches = [row for row in _handover_roles(source, plan['subjects'])
               if row['support'] and row['restoreInitial']]
    if len(matches) != 1:
        return plan, []
    roles = matches[0]
    card, giver, receiver, prop, support = (roles[k] for k in ('sourceCard', 'donor', 'receiver', 'prop', 'support'))
    shots = _card_shots(plan, card)
    objects = {row['id']: row for row in plan['subjects']}
    table = objects[support]
    if card != 0 or not shots or not scene_support_is_planar(table):
        return plan, []
    a, d = shots[0]['start'], shots[-1]['end']
    if d-a < 3 or any(objects[k].get('geometryLocked') for k in (giver, receiver)):
        return plan, []
    superseded = [row for row in plan['tracks'] if row.get('sourceCard', 0) == card
                  and row['subject'] in (giver, receiver) and row.get('target') in (prop, receiver, support)
                  and row['action'] in ('hold', 'reach', 'hand_heart', 'unfasten_belt', 'push')]
    if any(row['action'] in ('walk', 'run', 'move', 'turn', 'sit', 'stand_up')
           and row.get('sourceCard', 0) == card and row['subject'] in (giver, receiver) for row in plan['tracks']):
        return plan, []
    if any(link['prop'] == prop and link['owner'] != giver for link in plan.get('initialOwnership', ())):
        return plan, []
    revised = deepcopy(plan)
    objects = {row['id']: row for row in revised['subjects']}
    donor_hand, receiver_hand = roles['donorHand'] or 'right', roles['receiverHand'] or 'left'
    recipient_start = objects[receiver]['position']
    donor_start = objects[giver]['position']
    transfer_end, release_start = a+(d-a)*.43, a+(d-a)*.74
    for goal in _surface_approaches(table, recipient_start):
        if path := _route(plan, receiver, transfer_end, release_start, goal, ignore=(prop,)):
            break
    else:
        return plan, []
    giver_yaw = face_camera_yaw(donor_start, recipient_start, objects[giver]['yaw'])
    receiver_yaw = face_camera_yaw(recipient_start, donor_start, objects[receiver]['yaw'])
    placement_yaw = face_camera_yaw(goal, table['position'], receiver_yaw)
    objects[giver]['yaw'], objects[receiver]['yaw'] = giver_yaw, receiver_yaw
    revised['initialOwnership'] = [row for row in revised.get('initialOwnership', ()) if row['prop'] != prop]
    revised['initialOwnership'].append(dict(owner=giver, prop=prop, hand=donor_hand, evidence=roles['sourceQuote']))
    revised['tracks'] = [row for row in revised['tracks'] if row not in superseded]
    giver_events = sorted({ident for row in superseded if row['subject'] == giver
                           for ident in row.get('eventIds', ())})
    receiver_events = sorted({ident for row in superseded if row['subject'] == receiver
                              for ident in row.get('eventIds', ())})
    revised['tracks'].extend([
        _track(receiver, shots[0], 'hold', a, transfer_end, recipient_start, receiver_yaw,
               target=prop, hand=receiver_hand, ownership='transfer', eventIds=giver_events),
        _track(receiver, shots[0], 'walk', transfer_end, release_start, goal, placement_yaw,
               motionPath=path[1:-1]),
        _track(receiver, shots[-1], 'hold', release_start, d, goal, placement_yaw,
               target=prop, hand=receiver_hand, ownership='release', releaseTarget=support, eventIds=receiver_events),
    ])
    return _commit_tracks(plan, revised, duration, {'reason': 'source_handover_and_placement', **roles})


def _pickup_roles(plan, source):
    from ..scene.scene_execution_audit import source_locomotion_events

    props = [row for row in plan['subjects'] if row['kind'] == 'prop']
    events = list(source_locomotion_events(source, plan['subjects']))
    for event in events:
        quote = event['sourceQuote']
        pickup = re.search(r'(.+?(?:에서|에서부터))\s+(.+?)(?:을|를)\s+(?:집어\s*들|들어|꺼내)', quote)
        if not pickup or not event.get('target') or event['action'] != 'walk':
            continue
        items = [row for row in props if _mentions_entity(pickup[2], row) and row['id'] != event['target']]
        supports = [row for row in props if _mentions_entity(pickup[1], row) and row['id'] != event['target']]
        returns = [row for row in events if row['subject'] == event['subject'] and row.get('returnToOrigin')
                   and row['sourceCard'] == event['sourceCard']+1]
        if len(items) == len(supports) == len(returns) == 1 and items[0] != supports[0] and (
                _mentions_entity(returns[0]['sourceQuote'], items[0])):
            yield event, items[0], supports[0], returns[0]


def repair_supported_carry(plan, source, duration):
    """Stage acquisition before travel and preserve the original departure point."""
    from ..scene.scene_execution_links import _stage_pickup_support
    from .locomotion_repair import _destinations

    matches = list(_pickup_roles(plan, source))
    if len(matches) != 1:
        return plan, []
    event, item, support, returning = matches[0]
    actor, card, item_id, support_id = event['subject'], event['sourceCard'], item['id'], support['id']
    outbound = _card_shots(plan, card)
    inbound = _card_shots(plan, returning['sourceCard'])
    if not outbound or not inbound or item.get('geometryLocked'):
        return plan, []
    a, b, d = outbound[0]['start'], outbound[-1]['end'], inbound[-1]['end']
    if min(b-a, d-b) < 3:
        return plan, []
    allowed = {'idle', 'walk', 'move', 'turn', 'hold', 'reach'}
    tracks = [row for row in plan['tracks'] if row['subject'] == actor and row.get('sourceCard', 0) in
              (card, returning['sourceCard']) and row['action'] in allowed and
              row.get('target') in (None, item_id, event['target'], support_id)]
    if any(row['subject'] == actor and row.get('sourceCard', 0) in (card, returning['sourceCard'])
           and row['action'] in ('walk', 'run', 'move', 'turn', 'sit', 'stand_up') and
           (row not in tracks or row.get('passage')) for row in plan['tracks']):
        return plan, []
    work = deepcopy(plan)
    work['tracks'] = [row for row in work['tracks'] if row not in tracks]
    obj = {row['id']: row for row in work['subjects']}
    origin = sample_track(work, actor, a)['position']
    prior_yaw = sample_track(work, actor, a)['yaw']
    approach_end, pickup_end, turn_end = a+(b-a)*.26, a+(b-a)*.49, b+(d-b)*.22
    cue = {'sourceCard': card, 'start': approach_end}
    if not _stage_pickup_support(work, obj[actor], obj[item_id], obj[support_id], cue, source):
        return plan, []
    item_pos = obj[item_id]['position']
    for pickup in _surface_approaches(support, origin):
        if math.dist(pickup[:2], item_pos[:2]) > .51:
            continue
        if approach := _route(work, actor, a, approach_end, pickup, ignore=(item_id,)):
            break
    else:
        return plan, []
    pickup_yaw = face_camera_yaw(pickup, item_pos, prior_yaw)
    outbound_events = sorted({ident for row in tracks if row.get('sourceCard', 0) == card
                              for ident in row.get('eventIds', ())})
    turn_events = sorted({ident for row in tracks if row.get('sourceCard', 0) == returning['sourceCard']
                          and row['action'] == 'turn' for ident in row.get('eventIds', ())})
    return_events = sorted({ident for row in tracks if row.get('sourceCard', 0) == returning['sourceCard']
                            and row['action'] != 'turn' for ident in row.get('eventIds', ())})
    work['tracks'].extend([
        _track(actor, outbound[0], 'walk', a, approach_end, pickup, pickup_yaw,
               target=support_id, motionPath=approach[1:-1]),
        _track(actor, outbound[0], 'hold', approach_end, pickup_end, pickup, pickup_yaw,
               target=item_id, ownership='keep', pickupSupport=support_id, eventIds=outbound_events),
    ])
    for goal in _destinations(work, event, None, pickup, pickup_yaw, pickup_end, b):
        if outward := _route(work, actor, pickup_end, b, goal, ignore=(item_id,)):
            break
    else:
        return plan, []
    work['tracks'].append(_track(actor, outbound[-1], 'walk', pickup_end, b, goal,
                                 face_camera_yaw(pickup, goal, pickup_yaw),
                                 target=event['target'], motionPath=outward[1:-1], eventIds=outbound_events))
    back = _route(work, actor, turn_end, d, origin, ignore=(item_id,))
    if not back:
        return plan, []
    return_yaw = face_camera_yaw(goal, back[1], pickup_yaw)
    work['tracks'].extend([
        _track(actor, inbound[0], 'turn', b, turn_end, goal, return_yaw, eventIds=turn_events),
        _track(actor, inbound[-1], 'walk', turn_end, d, origin, return_yaw,
               motionPath=back[1:-1], eventIds=return_events),
    ])
    return _commit_tracks(plan, work, duration, {'reason': 'source_pickup_then_travel_and_return',
                                                'subject': actor, 'prop': item_id, 'support': support_id,
                                                'destination': event['target'], 'origin': origin,
                                                'sourceQuote': event['sourceQuote']})
