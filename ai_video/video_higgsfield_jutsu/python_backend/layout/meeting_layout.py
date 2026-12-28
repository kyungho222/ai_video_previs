"""Source-backed meeting blocking before shared support and animation evaluation."""
from copy import deepcopy
import math
import re

from .prop_layout import default_prop_spec, placement_basis
from ..resources.scene_motion import face_camera_yaw
from ..resources.scene_props import CATALOG, scene_prop_key
from ..scene.scene_contract import SCENE_SCHEMA, action_channel
from ..scene.scene_state import _support_contains, support_top

MEETING = re.compile(r'회의실|회의\s*테이블|미팅룸|\b(?:meeting|conference) room\b', re.I)
PRESENTER = re.compile(r'발표자|발표를 하는|\bpresenter\b', re.I)
PRESENT = re.compile(r'일어나|기립|\bstands? up\b', re.I)
TO_SCREEN = re.compile(r'(?:스크린|화이트보드|화면|칠판)(?:\s*(?:앞|쪽))?.{0,28}(?:이동|걸어|다가)|\b(?:walks?|moves?)\s+to\s+(?:the\s+)?(?:screen|whiteboard)\b', re.I)
POINTING = re.compile(r'가리키|가리켜|짚어\s*설명|\bpoints?\s+(?:to|at)\b', re.I)
EXPLICIT_CAMERA = re.compile(r'단독|클로즈업|원테이크|한\s*쇼트|카메라.{0,15}고정|\b(?:close.up|single take|locked camera)\b', re.I)
TABLE_ITEMS = {'laptop':(-.21,.18), 'document':(.10,.17), 'pen':(.22,.17),
               'bottle':(.34,.03), 'projector':(0,-.27)}
SEATED_AT_TABLE = re.compile(r'(?:테이블|탁자|책상)\s*(?:에\s*둘러|(?:앞|옆|주변)에\s*)앉|'
                            r'\b(?:sit(?:s|ting)?|seated)\s+(?:at|around|beside)\b', re.I)
OPPOSITE_AT_TABLE = re.compile(r'(?:테이블|탁자|책상)\s*(?:에|(?:을|를)?\s*사이에\s*두고|(?:의\s*)?(?:양편|양쪽|맞은편))'
                              r'[^.!?。\n]{0,65}마주\s*앉|'
                              r'\b(?:sit(?:s|ting)?|seated)\b[^.!?\n]{0,55}\b(?:opposite|across from)\b'
                              r'[^.!?\n]{0,55}\btable\b', re.I)
ROUND_TABLE = re.compile(r'원형\s*(?:테이블|식탁|탁자)|둥근\s*(?:테이블|식탁|탁자)|\bround (?:dining )?table\b', re.I)


def _round_table_seating(plan, links, actors, table, opening, request, report):
    from ..scene.scene_intent import _camera_source_lines, source_scene_sections
    from ..scene.object_union import _neutral_cast_count

    clause = next((line.strip() for line in re.split(r'(?<=[.!?。])\s+|[\r\n]+', opening)
                   if ROUND_TABLE.search(line) and SEATED_AT_TABLE.search(line)
                   and _neutral_cast_count(line) == len(actors)), None)
    if not clause or len(actors) < 3 or any(obj.get('geometryLocked') for obj in (table, *actors)):
        return None
    subjects, tracks = plan['subjects'], plan['tracks']
    chairs = [obj for obj in subjects if obj['kind'] == 'prop' and scene_prop_key(obj) == 'chair']
    seat_ids = {obj['id'] for obj in chairs}
    first = plan['scenes'][0]
    actor_ids = {obj['id'] for obj in actors}
    if any(chair.get('geometryLocked') for chair in chairs) or (
            len(subjects) + max(0, len(actors)-len(chairs)) > SCENE_SCHEMA['properties']['subjects']['maxItems']):
        return None
    old_sits = [row for row in tracks if row['subject'] in actor_ids and row['action'] == 'sit'
                and row['start'] < first['end'] and row.get('target') in seat_ids | {table['id'], None}]
    if len(tracks)-len(old_sits)+len(actors) > SCENE_SCHEMA['properties']['tracks']['maxItems']:
        return None
    tx, ty, floor = table['position']
    table_width, table_depth, height = table['size']
    spacing = max(.7, max(obj['size'][0]*.65 for obj in actors))
    radius = max(max(table_width,table_depth)/2+.46, spacing/(2*math.sin(math.pi/len(actors))))
    diameter = 2*(radius-.46)
    table.update(shape='cylinder',size=[diameter,diameter,height],sizeMode='dimensions')
    dimensions, color = default_prop_spec('chair')
    used = {obj['id'] for obj in subjects}
    chair_index = 0
    while len(chairs) < len(actors):
        chair_index += 1
        ident = f'round_chair_{chair_index}'
        if ident not in used:
            chair = {'id':ident,'kind':'prop','label':f'의자 {chair_index}','shape':'box',
                     'size':dimensions[:],'sizeMode':'dimensions','color':color[:],'position':[tx,ty,floor],'yaw':0.}
            subjects.append(chair)
            chairs.append(chair)
            used.add(ident)
    tracks[:] = [row for row in tracks if row not in old_sits]
    new_links = [row for row in links if not (row.get('subject') in actor_ids
                 and row.get('kind') == 'supported_by' and row.get('target') in seat_ids | {table['id']}
                 and row.get('scope') in ('initial','entire'))]
    ordered = sorted(actors, key=lambda obj: (math.atan2(obj['position'][1]-ty,obj['position'][0]-tx),obj['id']))
    for index,(actor, chair) in enumerate(zip(ordered,chairs)):
        theta = math.tau*(index+.5)/len(actors)
        position = [tx+radius*math.cos(theta),ty+radius*math.sin(theta),floor]
        yaw = face_camera_yaw(position,table['position'],actor['yaw'])
        chair.update(position=position[:],yaw=yaw)
        actor.update(position=position[:],yaw=yaw,initialState={**(actor.get('initialState') or {}),
                     'posture':'sitting','facingTarget':table['id'],'facingPart':'body'})
        for row in tracks:
            if row['subject'] == actor['id'] and row['start'] < first['end'] and row.get('channel') != 'movement':
                row['position'] = position[:]
        tracks.append({'subject':actor['id'],'action':'sit','target':chair['id'],'channel':'posture',
                       'start':first['start'],'end':first['end'],'position':position[:],'yaw':yaw,
                       'sourceCard':first.get('sourceCard',0),'sourceBeat':first.get('sourceBeat',0),'initialPosture':True})
        new_links.append({'subject':actor['id'],'target':chair['id'],'kind':'supported_by','scope':'initial',
                          'referenceFrame':'world','evidence':clause})
        report['changes'].append({'id':actor['id'],'seat':chair['id'],'position':position,
                                  'reason':'distinct_round_table_seat','sourceQuote':clause})
    cards = source_scene_sections(request)
    for shot in plan['scenes']:
        card = shot.get('sourceCard',0)
        if not 0 <= card < len(cards):
            continue
        lines = ' '.join(_camera_source_lines(cards[card]['text']))
        is_group = _neutral_cast_count(cards[card]['text']) == len(actors)
        if (shot is first or is_group and re.search(r'전체|모임|줌\s*아웃|멀어|\b(?:group|pullback|zoom out)\b',lines,re.I)):
            camera = shot['camera']
            if camera['framing'] != 'close' and not EXPLICIT_CAMERA.search(lines):
                camera.update(focus=[obj['id'] for obj in actors]+[table['id']],framing='wide')
    tracks.sort(key=lambda row:row['start'])
    return plan,new_links,report


def meeting_seat_count(request):
    if not MEETING.search(request):
        return 0
    counts = {'두':2,'세':3,'네':4,'다섯':5,'여섯':6,'two':2,'three':3,'four':4,'five':5,'six':6}
    match = re.search(r'(?<![\w])('+'|'.join(counts)+r'|[2-6])\s*(?:사람|명|인|(?:people|participants)\b)'
                      r'[^.!?\n]{0,75}(?:앉아\s*있|착석|seated|are sitting)',request,re.I)
    if not match:
        return 0
    token = match[1].casefold()
    return int(token) if token.isdigit() else counts[token]


def bind_opening_table_posture(direction, source):
    from ..scene.scene_execution_links import _mentions_entity
    from ..scene.scene_intent import source_scene_sections

    if not isinstance(direction, dict):
        return
    cards = source_scene_sections(source)
    actors = {row['id']: row for row in direction.get('subjects', ())
              if row.get('kind') == 'human' and (row.get('initialState') or {}).get('posture') == 'sitting'}
    chairs = [row for row in direction.get('subjects', ()) if scene_prop_key(row) == 'chair']
    if not cards or len(actors) != 2 or len(chairs) != 1:
        return
    if not any(OPPOSITE_AT_TABLE.search(clause) and all(_mentions_entity(clause, actor) for actor in actors.values())
               for clause in re.split(r'[.!?。\n]', cards[0]['text'])):
        return
    for beat in direction.get('beats', ()):
        if beat.get('card') != 0:
            continue
        for action in beat.get('actions', ()):
            if action.get('subject') in actors and action.get('action') == 'idle' and not action.get('target'):
                action.update(action='sit', target=chairs[0]['id'])


def _xy(obj, x, y):
    angle = math.radians(obj['yaw'])
    c, s = math.cos(angle), math.sin(angle)
    return [obj['position'][0]+c*x-s*y, obj['position'][1]+s*x+c*y]


def prepare_meeting_layout(design, relations, request, generated=(), *, allow_camera_split=True,
                           authored_seating_only=False, registered_chair=None):
    report = {'changes': [], 'issues': [], 'aiCalls': 0}
    count = (sum(row['kind'] == 'human' for row in design['subjects'])
             if authored_seating_only else meeting_seat_count(request))
    if not count:
        return design, relations, report
    from ..scene.scene_relations import source_has_coordinates

    result, links = deepcopy(design), deepcopy(relations)
    subjects, tracks = result['subjects'], result['tracks']
    actors = [row for row in subjects if row['kind'] == 'human']
    tables = [row for row in subjects if row['kind'] == 'prop' and scene_prop_key(row['label']) == 'table']
    initial_source = request
    clauses = ()
    if authored_seating_only:
        from ..scene.scene_intent import source_scene_sections
        sections = source_scene_sections(request)
        initial_source = sections[0]['text'] if sections else request
        clauses = tuple(dict.fromkeys(
            clause.strip() for clause in re.split(r'(?<=[.!?。])\s+|[\r\n]+', initial_source)
            if SEATED_AT_TABLE.search(clause) or OPPOSITE_AT_TABLE.search(clause)
        ))
        if not clauses:
            return design, relations, report
    if len(tables) != 1 or len(actors) != count:
        report['issues'].append({'kind': 'meeting_layout_basis_unresolved',
                                 'expectedPeople': count, 'actualPeople': len(actors), 'tables': len(tables)})
        return result, links, report
    if any(source_has_coordinates(request, row['position'], request) for row in subjects):
        return result, links, report
    table = tables[0]
    if authored_seating_only and (round_seating := _round_table_seating(result,links,actors,table,initial_source,request,report)):
        return round_seating
    authored_supports = {}
    shared_seat = None
    if authored_seating_only:
        for row in links:
            evidence = row.get('evidence')
            if (row.get('kind') != 'supported_by' or row.get('target') != table['id']
                    or row.get('scope') not in ('initial', 'entire') or not isinstance(evidence, str)
                    or not evidence.strip() or evidence not in initial_source):
                continue
            if not (SEATED_AT_TABLE.search(evidence) or OPPOSITE_AT_TABLE.search(evidence)):
                enclosing = [clause for clause in clauses if evidence in clause]
                if len(enclosing) != 1:
                    continue
                row['evidence'] = enclosing[0]
            if row['scope'] == 'entire' and not OPPOSITE_AT_TABLE.search(row['evidence']):
                continue
            authored_supports[row['subject']] = row
        if len(actors) == 2 and not authored_supports:
            from ..scene.scene_execution_links import _mentions_entity

            chair_ids = {obj['id'] for obj in subjects if scene_prop_key(obj) == 'chair'}
            actor_ids = {actor['id'] for actor in actors}
            common = {row['target'] for row in links if row.get('kind') == 'supported_by'
                      and row.get('scope') in ('initial', 'entire') and row.get('target') in chair_ids
                      and row.get('subject') in actor_ids
                      and all(any(link.get('target') == row['target'] and link.get('subject') == actor_id
                                  and link.get('kind') == 'supported_by'
                                  and link.get('scope') in ('initial', 'entire') for link in links)
                              for actor_id in actor_ids)}
            evidence = [clause for clause in clauses if OPPOSITE_AT_TABLE.search(clause)
                        and all(_mentions_entity(clause, actor) for actor in actors)]
            if not common:
                common = {seat for seat in chair_ids if all(any(
                    track['subject'] == actor_id and track.get('target') == seat
                    and track['action'] == 'sit' and track['start'] == 0 for track in tracks)
                    for actor_id in actor_ids)}
            if (len(common) == len(evidence) == 1 and all(
                    not actor.get('geometryLocked') and (actor.get('initialState') or {}).get('posture') == 'sitting'
                    for actor in actors)):
                shared_seat = next(iter(common))
                authored_supports = {actor['id']: {'evidence': evidence[0]} for actor in actors}
        if not authored_supports:
            return design, relations, report
    tx, ty, tz = table['position']
    width, depth, _ = table['size']
    opposite_positions = {}
    if (len(actors) == 2 and all(actor['id'] in authored_supports and
            OPPOSITE_AT_TABLE.search(authored_supports[actor['id']]['evidence']) for actor in actors)):
        angle = math.radians(table['yaw'])
        dx, dy = [actors[1]['position'][i] - actors[0]['position'][i] for i in (0, 1)]
        local = (dx * math.cos(angle) + dy * math.sin(angle), -dx * math.sin(angle) + dy * math.cos(angle))
        axis = (0 if depth > width else 1) if shared_seat else max(range(2), key=lambda i: abs(local[i]))
        if shared_seat or abs(local[axis]) > 0:
            distance = math.copysign((width, depth)[axis] / 2 + .46, local[axis] or 1.)
            offsets = (distance, 0) if axis == 0 else (0, distance)
            opposite_positions = {actors[0]['id']: _xy(table, -offsets[0], -offsets[1]),
                                  actors[1]['id']: _xy(table, *offsets)}
    ids = {row['id'] for row in subjects}
    generated = set(generated)
    labels = {row['id']: scene_prop_key(row['label']) for row in subjects if row['kind']=='prop'}
    presenters = [row for row in actors if PRESENTER.search(row['label'])]
    if not presenters:
        pointing = {t['subject'] for t in tracks if t['action']=='point'}
        presenters = [row for row in actors if row['id'] in pointing]
    presenter = presenters[0] if len(presenters)==1 else None
    panels = [row for row in subjects if labels.get(row['id']) in ('display','blackboard')]
    screens = [row for row in panels if labels[row['id']]=='display'] or panels
    screen = screens[0] if len(screens)==1 else None

    def add(role, position, yaw, *, size=None):
        if len(subjects)>=SCENE_SCHEMA['properties']['subjects']['maxItems']:
            report['issues'].append({'kind':'meeting_object_limit','role':role})
            return None
        index = 1
        while f'meeting_{role}_{index}' in ids:
            index += 1
        ident = f'meeting_{role}_{index}'
        label = f'{CATALOG[role][0][0]} {index}'
        if role == 'chair' and registered_chair and registered_chair['id'] not in ids:
            ident, label = registered_chair['id'], registered_chair['label']
        dims,color = default_prop_spec(role)
        row={'id':ident,'label':label,'kind':'prop','shape':'box',
             'position':position,'yaw':yaw,'size':size or dims,'color':color}
        subjects.append(row)
        ids.add(ident)
        report['changes'].append({'id':ident,'reason':'meeting_geometry_recovery'})
        return row

    if screen and screen['id'] in generated:
        basis=placement_basis(result)
        screen['position']=[tx-basis['depth'][0]*(depth/2+2.3),
                            ty-basis['depth'][1]*(depth/2+2.3),max(tz, .9)]
        screen['yaw']=basis['yaw']
    if (not authored_seating_only and re.search(r'밀폐형|닫힌\s*회의실|enclosed', request, re.I)
            and sum(k=='wall' for k in labels.values())<2):
        basis=placement_basis(result)
        # Leave the camera-facing side open and put a lateral wall outside circulation.
        right, forward = basis['right'], basis['depth']
        side = max(width/2+2.4, basis['width']/2)
        add('wall',[tx+side*right[0]-1.15*forward[0],ty+side*right[1]-1.15*forward[1],tz],
            basis['yaw']-90,size=[5.6,.2,3.2])

    chairs = [row for row in subjects if labels.get(row['id'])=='chair']
    chair_ids={row['id'] for row in chairs}
    used={r.get('target') for r in links if r.get('kind')=='supported_by' and r.get('target') in chair_ids}
    count_by_seat={seat:sum(r.get('target')==seat and r.get('kind')=='supported_by' for r in links) for seat in used}
    listeners=[a for a in actors if a is not presenter]
    ordered=([presenter] if presenter else [])+listeners
    if shared_seat:
        used.discard(shared_seat)
    occupied_seats=[]
    for index,actor in enumerate(ordered):
        ident=actor['id']
        if authored_seating_only and (ident not in authored_supports or actor.get('geometryLocked')
                or (actor.get('initialState') or {}).get('posture') != 'sitting'):
            continue
        if (actor.get('initialState') or {}).get('posture') not in (None,'sitting'):
            continue
        original_links=[r for r in links if r.get('subject')==ident and r.get('kind')=='supported_by']
        valid=next((r for r in original_links if count_by_seat.get(r.get('target'))==1),None)
        if valid:
            seat=next(c for c in chairs if c['id']==valid['target'])
            occupied_seats.append(seat['position'][:2])
            if authored_seating_only:
                links.remove(authored_supports[ident])
        else:
            rear=actor is presenter
            row=index-(1 if presenter else 0)
            side=-1 if rear or (row>=3) else 1
            front_count=max(1,min(3,len(listeners)))
            lateral=(-(width/2+.6) if rear else (row%3-(front_count-1)/2)*min(.78,width/max(front_count,2)))
            seat_xy=_xy(table,lateral,side*(depth/2+.46))
            if (authored_seating_only and not _support_contains(table, actor['position'])
                    and not any(math.dist(actor['position'][:2],xy)<.55 for xy in occupied_seats)):
                seat_xy=actor['position'][:2]
            if shared_seat or _support_contains(table, actor['position']):
                seat_xy = opposite_positions.get(ident, seat_xy)
            candidates=[c for c in chairs if c['id'] not in used and c['id'] not in generated
                        and not _support_contains(table,c['position'])
                        and math.dist(c['position'][:2],seat_xy)<=.6
                        and not any(math.dist(c['position'][:2],xy)<.55 for xy in occupied_seats)]
            seat=min(candidates,key=lambda c:math.dist(c['position'][:2],seat_xy),default=None)
            yaw=face_camera_yaw(seat_xy,table['position'],actor['yaw'])
            if seat is None:
                seat=next((c for c in chairs if c['id'] not in used
                           and (c['id'] in generated or c['id'] == shared_seat and not c.get('geometryLocked'))),None)
                if seat:
                    seat.update(position=[*seat_xy,tz],yaw=yaw)
                else:
                    seat=add('chair',[*seat_xy,tz],yaw)
            if not seat:
                continue
            used.add(seat['id'])
            occupied_seats.append(seat['position'][:2])
            # A table is not the seat when the source says attendees sit around it.
            links=[r for r in links if r not in original_links or r.get('target') not in chair_ids|{table['id']}]
            links.append({'subject':ident,'target':seat['id'],'kind':'supported_by','scope':'initial',
                          'referenceFrame':'world',
                          'evidence':authored_supports[ident]['evidence'] if authored_seating_only else request})
        hip_xy = (_xy(seat, 0., seat['size'][1] * .24) if shared_seat else seat['position'][:2])
        if authored_seating_only:
            first = result['scenes'][0]
            for track in tracks:
                if (track['subject'] == ident and track['action'] == 'sit'
                        and (track['start'] == 0 and track.get('target') in (None, table['id'])
                             or shared_seat and track.get('target') == shared_seat
                             and (track['start'] == 0 or track.get('initialPosture')))):
                    before = deepcopy(track)
                    track['target'] = seat['id']
                    if shared_seat:
                        track['position'] = [*hip_xy, track['position'][2]]
                        track['yaw'] = seat['yaw']
                        if track['start'] == 0:
                            track.update(initialPosture=True, sourceCard=first.get('sourceCard', 0),
                                         sourceBeat=first.get('sourceBeat', 0))
                    report['changes'].append({'subject':ident,'field':'target','before':before,
                        'after':deepcopy(track),'sourceQuote':authored_supports[ident]['evidence'],
                        'reason':'table_seating_uses_chair_support'})
        actor['initialState']={'facingTarget':None, **(actor.get('initialState') or {}), 'posture':'sitting'}
        before = actor['position'][:]
        actor['position']=[*hip_xy,actor['position'][2]]
        if shared_seat and (actor['initialState'].get('facingPart') != 'body'
                            or not actor['initialState'].get('facingTarget')):
            actor['yaw'] = seat['yaw']
        if shared_seat:
            for track in tracks:
                if (track['subject'] == ident and track.get('position') == before
                        and action_channel(track['action'], track.get('bodyPart')) != 'movement'):
                    track['position'] = actor['position'][:]
        if not actor['initialState'].get('facingTarget'):
            actor['yaw']=face_camera_yaw(actor['position'],table['position'],actor['yaw'])
        report['changes'].append({'id':ident,'seat':seat['id'],'reason':'distinct_meeting_seat'})

    active_props={t['subject'] for t in tracks if t['action']!='idle'}
    active_props.update(r['prop'] for r in result.get('initialOwnership',[]))
    for item in subjects:
        role=labels.get(item['id'])
        if authored_seating_only and (role != 'document'
                or not any(t.get('target') == item['id'] and t['action'] == 'turn_page' for t in tracks)
                or not _support_contains(table,item['position'])):
            continue
        if (role not in TABLE_ITEMS or item.get('geometryLocked') or item['id'] in active_props
                or any(r.get('subject')==item['id'] for r in links)):
            continue
        x,y=TABLE_ITEMS[role]
        if item['id'] in generated or not _support_contains(table,item['position']):
            item['position']=[*_xy(table,x*width,y*depth),support_top(table)]
        links.append({'subject':item['id'],'target':table['id'],'kind':'supported_by','scope':'initial',
                      'referenceFrame':'world','evidence':request})
    if not authored_seating_only and presenter and screen:
        _presentation(result,presenter,screen,actors,request,report,allow_camera_split=allow_camera_split)
    return result,links,report


def _presentation(result, presenter, screen, actors, request, report, *, allow_camera_split):
    tracks,scenes=result['tracks'],result['scenes']
    ident=presenter['id']
    duration=scenes[-1]['end']
    limit=SCENE_SCHEMA['properties']['tracks']['maxItems']
    point=next((t for t in sorted(tracks,key=lambda t:t['start'])
                if t['subject']==ident and t['action']=='point'),None)
    if not point and TO_SCREEN.search(request) and POINTING.search(request) and len(tracks)<limit:
        existing_walk_end=max((t['end'] for t in tracks if t['subject']==ident
                               and t['action'] in ('walk','move','run')),default=0)
        start=max(duration*.55, existing_walk_end)
        gesture_conflict=any(t['subject']==ident and t['end']>start
                             and t.get('channel',action_channel(t['action'],t.get('bodyPart')))=='gesture'
                             for t in tracks)
        if 1.6<=start<=duration-.5 and not gesture_conflict:
            point={'subject':ident,'action':'point','channel':'gesture','target':screen['id'],
                   'start':start,'end':duration,'position':presenter['position'][:],'yaw':presenter['yaw']}
            tracks.append(point)
            report['changes'].append({'id':ident,'reason':'meeting_presentation_gesture_restored'})
    if not point:
        report['issues'].append({'kind':'meeting_presentation_timing_unresolved','presenter':ident})
        return
    if not point.get('target'):
        point['target']=screen['id']
    start=point['start']
    walking=[t for t in tracks if t['subject']==ident and t['action'] in ('walk','move','run') and t['start']<start]
    walk=walking[-1] if walking else None
    rise=next((t for t in tracks if t['subject']==ident and t['action']=='stand_up' and t['start']<start),None)
    can_walk=TO_SCREEN.search(request) and start>=1.6 and len(tracks)+2<=limit
    move_start=walk['start'] if walk else max(.85,start-1.65)
    occupied=[t for t in tracks if t['subject']==ident and t.get('channel',action_channel(t['action'])) in ('movement','posture')]
    if not rise and PRESENT.search(request) and move_start>=.48 and len(tracks)<limit:
        begin=move_start-.45
        if not any(t['start']<move_start and t['end']>begin for t in occupied):
            rise={'subject':ident,'action':'stand_up','channel':'posture','target':None,
                  'start':begin,'end':move_start,'position':presenter['position'][:],'yaw':presenter['yaw']}
            tracks.append(rise)
    if not walk and can_walk and rise and not any(t['start']<start and t['end']>move_start for t in occupied):
        # Stand to the side of the panel, leaving both the screen and presenter readable.
        position=[*_xy(screen,-screen['size'][0]/2-.45,.85),presenter['position'][2]]
        yaw=face_camera_yaw(position,screen['position'],presenter['yaw'])
        walk={'subject':ident,'action':'walk','channel':'movement','target':None,'start':move_start,
              'end':start,'position':position,'yaw':yaw}
        tracks.append(walk)
        report['changes'].append({'id':ident,'reason':'meeting_presentation_approach','position':position})
    if TO_SCREEN.search(request) and not walk:
        report['issues'].append({'kind':'meeting_presentation_approach_unresolved','presenter':ident})
    for listener in actors:
        if listener is presenter or len(tracks)>=limit:
            continue
        if any(t['subject']==listener['id'] and t.get('channel',action_channel(t['action'],t.get('bodyPart')))
               in ('movement','gaze') and t['end']>start for t in tracks):
            continue
        tracks.append({'subject':listener['id'],'action':'turn','channel':'gaze','bodyPart':'head',
                       'tracking':'continuous','target':ident,'start':start,'end':duration,
                       'position':listener['position'][:],'yaw':listener['yaw']})
    if not EXPLICIT_CAMERA.search(request):
        if allow_camera_split and len(scenes)==1 and .5<=start<=duration-.5:
            opening=scenes[0]
            presentation=deepcopy(opening)
            opening['end']=start
            presentation['start']=start
            presentation['camera']['transition']='continuous'
            scenes.append(presentation)
        for shot in scenes:
            shot['camera']['focus']=[actor['id'] for actor in actors] if shot['start']<start else [ident,screen['id']]
    tracks.sort(key=lambda t:t['start'])
