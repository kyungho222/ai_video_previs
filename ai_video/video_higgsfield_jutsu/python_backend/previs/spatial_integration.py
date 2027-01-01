"""Reconcile spatial roles with the objects and motion already in the scene contract."""
import math
import re

from ..resources.scene_motion import face_camera_yaw, sample_track, _scene_rotate_xy
from ..resources.scene_props import scene_prop_key


_PATH_TYPES = {'walkway', 'sidewalk', 'intersection_road', 'subway_floor'}
_LOCOMOTION = {'walk', 'run', 'move'}
_PATH_WORDS = re.compile(r'따라|따르는|\b(?:along|follow(?:ing)? the path)\b', re.I)
_INSIDE_WORDS = re.compile(r'안에서|내부에서|영역 내|\b(?:within|inside)\b', re.I)
_AROUND_WORDS = re.compile(r'주위를|둘레를|\b(?:around|circl(?:e|ing))\b', re.I)
_CONTINUOUS = re.compile(r'끊김 없이|컷 없이|연속 촬영|원테이크|\b(?:one[- ]take|unbroken|without a cut|continuous shot)\b', re.I)


def resolve_environment_identity(row, objects, rect, source, claimed):
    from ..scene.scene_execution_links import _mentions_entity
    from .space_prototype.space import inside

    explicit = row.get('objectId')
    if explicit:
        item = objects.get(explicit)
        return explicit if item and item['kind']=='prop' and inside(item['position'],rect,.0) else None

    def name(value):
        return re.sub(r'[\W_]+', '', value.casefold())

    label = name(row['label'])
    category = scene_prop_key(row['label'])
    quote = row['sourceQuote']
    same_type = [obj for obj in objects.values() if obj['kind']=='prop'
                 and (name(obj['label'])==label or category and scene_prop_key(obj)==category)
                 and inside(obj['position'], rect)]
    distinct = re.search(r'또\s*다른|다른\s+\S+|추가\s+\S+|\b(?:another|second|additional)\b',
                         row['label']+' '+quote,re.I)
    if distinct:
        return None
    exact = [obj for obj in same_type if name(obj['label'])==label]
    if len(exact)==1 and exact[0]['id'] not in claimed:
        return exact[0]['id']
    # Require the same literal source entity for a cross-language/type alias.
    # Several instances of the same type are never selected by ordering.
    if len(same_type)==1 and quote and quote in source:
        obj = same_type[0]
        quantities = re.search(r'\d+|두\s*개|세\s*개|또\s*다른|\b(?:another|second|two|three)\b',quote,re.I)
        if not quantities and obj['id'] not in claimed and _mentions_entity(quote,obj):
            return obj['id']
    return None


def roles_for(ident, plan):
    roles = set()
    for track in plan['tracks']:
        if ident in (track.get('target'),track.get('interactionTarget'),track.get('releaseTarget')):
            roles.add('movement_reference' if track['action'] in _LOCOMOTION else 'interaction')
    if any(ident in shot['camera']['focus'] for shot in plan['scenes']):
        roles.add('camera_target')
    return roles


def _motion_intent(track, target, source):
    motion = track.get('motion') or {}
    mode = motion.get('mode')
    if (mode in ('path_follow', 'approach') and scene_prop_key(target) not in _PATH_TYPES
            and target.get('geometryRole') != 'region'):
        if (not _PATH_WORDS.search(motion.get('evidence') or '') and target['kind'] == 'prop'):
            return 'approach'
        return None
    if mode in ('path_follow','within_area','around_object'):
        return mode
    evidence = motion.get('evidence') or ''
    if not evidence or evidence not in source:
        return None
    if _PATH_WORDS.search(evidence) and scene_prop_key(target) in _PATH_TYPES:
        return 'path_follow'
    if _INSIDE_WORDS.search(evidence) and target.get('geometryRole')=='region':
        return 'within_area'
    if _AROUND_WORDS.search(evidence) and target['kind']=='prop':
        return 'around_object'
    return None


def _obstacle_route(points, actor, target, subjects, mode, boundary=None):
    from ..resources.scene_props import scene_environment_type
    from .space_prototype.space import blockers, crosses, route

    fixtures=[]
    for obj in subjects.values():
        if (obj['kind']!='prop' or obj.get('geometryRole')=='region'
                or scene_environment_type(obj) in ('floor','road','ceiling','terrain')
                or obj['id']==target['id'] and mode!='around_object'):
            continue
        width,depth,height=obj['size']
        if height<=.15 or obj['position'][2]>1.65:
            continue
        angle=math.radians(obj['yaw'])
        c,s=abs(math.cos(angle)),abs(math.sin(angle))
        fixtures.append({'id':obj['id'],'center':obj['position'][:2],
                         'size':[width*c+depth*s,width*s+depth*c,height]})
    bounds=[min(point[i] for point in points)-3 for i in (0,1)]
    bounds.extend(max(point[i] for point in points)+3 for i in (0,1))
    if mode == 'approach':
        if boundary:
            axis, inward, coordinate = boundary
            bounds[axis if inward > 0 else axis+2] = coordinate
        return route({'bounds': bounds, 'fixtures': fixtures}, points[0], points[-1],
                     max(.18, min(.36, actor['size'][0]*.28)), allow_clearance_exit=True)
    if mode in ('path_follow','within_area') and target.get('sizeMode')=='dimensions' and abs(target['yaw']%90)<1e-6:
        width,depth=target['size'][:2]
        if round(target['yaw']/90)%2:
            width,depth=depth,width
        x,y=target['position'][:2]
        bounds=[x-width/2,y-depth/2,x+width/2,y+depth/2]
    clearance=max(.18,min(.36,actor['size'][0]*.28))
    stage={'bounds':bounds,'fixtures':fixtures}
    obstacles=blockers(stage,clearance)
    path=[points[0]]
    for start,end in zip(points,points[1:]):
        if any(crosses(start,end,rect) for rect in obstacles):
            path.extend(route(stage,start,end,clearance)[1:])
        else:
            path.append(end)
    return path


def resolve_spatial_tracks(plan, source, *, window_placements=()):
    """Compute target-relative path segments before the room envelope and camera."""
    from ..scene.scene_execution_links import _mentions_entity
    from ..scene.scene_intent import source_scene_sections

    subjects = {row['id']:row for row in plan['subjects']}
    indoor = {row['id']: (row['axis'], row['inward'], row['plane'])
              for row in window_placements}
    cards = source_scene_sections(source)
    changes = []
    for track in plan['tracks']:
        actor,target = subjects[track['subject']],subjects.get(track.get('target'))
        if track['action'] not in _LOCOMOTION or actor['kind']!='human' or track.get('passage'):
            continue
        motion = track.get('motion') or {}
        card = track.get('sourceCard')
        if type(card) is int and 0<=card<len(cards) and not motion.get('evidence'):
            clauses = [part.strip() for part in re.split(r'[.!?\n]+',cards[card]['text'])
                       if _PATH_WORDS.search(part) and re.search(r'걷|달리|산책하|\b(?:walk\w*|run\w*)\b',part,re.I)]
            candidates = [(obj,quote) for obj in ([target] if target else subjects.values())
                          if scene_prop_key(obj) in _PATH_TYPES
                          for quote in clauses if _mentions_entity(quote,obj)]
            if len({obj['id'] for obj,_ in candidates})==1:
                target,quote = candidates[0]
                track.update(target=target['id'],motion={'distance':None,**motion,'reference':'target','evidence':quote})
        if not target:
            continue
        mode = _motion_intent(track,target,source)
        if not mode:
            continue
        origin = sample_track(plan,actor['id'],track['start'])['position']
        current = track['position']
        motion = track.get('motion') or {}
        angle = target['yaw']
        offset = [a-b for a,b in zip(origin,target['position'])]
        local = _scene_rotate_xy(offset,-angle)
        scale = target['size'] if target.get('sizeMode')=='dimensions' else [2.,2.,1.]
        axis = int(scale[1]>scale[0])
        if (mode=='path_follow' and not target.get('geometryLocked') and not track.get('motionPath')
                and abs(local[1-axis])>scale[1-axis]/2 and math.hypot(*offset[:2])<=scale[axis]/2-.30
                and not re.search(r'동쪽|서쪽|남쪽|북쪽|좌표|\b(?:north|south|east|west|coordinates?)\b',source,re.I)):
            # The actor is outside an inferred path's narrow edge but inside its
            # longitudinal extent. Align the surface to the existing approach.
            angle = face_camera_yaw(target['position'],origin,angle) - (0 if axis==1 else 90)
            target['yaw'] = (angle+180)%360-180
            local = _scene_rotate_xy(offset,-angle)
        fallback = _scene_rotate_xy([a-b for a,b in zip(current,origin)],-angle)
        length = motion.get('distance') or math.dist(origin[:2],current[:2]) or (track['end']-track['start'])*1.1
        if mode == 'approach':
            from ..resources.scene_props import scene_local_prop_parts, scene_part_bounds

            low, high = scene_part_bounds(scene_local_prop_parts(target))
            limits = [(low[i]*target['size'][i], high[i]*target['size'][i]) for i in (0, 1)]
            ends = []
            for axis in (0, 1):
                other = 1-axis
                for edge, sign in ((0, -1), (1, 1)):
                    point = local[:]
                    point[axis] = limits[axis][edge] + sign*.35
                    point[other] = max(limits[other][0], min(limits[other][1], local[other]))
                    delta = _scene_rotate_xy(point, angle)
                    end = [target['position'][0]+delta[0], target['position'][1]+delta[1], origin[2]]
                    if math.dist(origin[:2], end[:2]) < .05:
                        continue
                    try:
                        path = _obstacle_route([origin, end], actor, target, subjects, mode, indoor.get(target['id']))
                    except ValueError:
                        continue
                    ends.append(path)
            if not ends:
                changes.append({'subject': actor['id'], 'target': target['id'], 'mode': mode,
                                'status': 'unresolved', 'reason': 'No reachable approach point.'})
                continue
            path = min(ends, key=lambda route: sum(math.dist(a, b) for a, b in zip(route, route[1:])))
            track.update(position=path[-1], yaw=face_camera_yaw(origin, path[1], track['yaw']),
                         motion={**motion, 'reference': 'target', 'mode': mode})
            if len(path)>2:
                track['motionPath'] = path[1:-1]
            else:
                track.pop('motionPath', None)
            changes.append({'subject': actor['id'], 'target': target['id'], 'mode': mode,
                            'origin': origin, 'destination': path[-1], 'status': 'resolved'})
            continue
        if mode=='around_object':
            radius = max(math.hypot(*local[:2]),math.hypot(*scale[:2])/2+.40)
            heading = math.atan2(local[1],local[0])
            arc = min(math.pi,length/radius)
            points = [[radius*math.cos(heading+t*arc),radius*math.sin(heading+t*arc),local[2]] for t in (.25,.5,.75,1)]
        else:
            # Preserve an authored heading if it traverses the reference. With no
            # usable direction, travel along the long axis of the walkable surface.
            axis = max(range(2),key=lambda i:abs(fallback[i])) if math.hypot(*fallback[:2])>.30 else int(scale[1]>scale[0])
            if mode=='path_follow' and max(scale[:2])>2*min(scale[:2]):
                axis = int(scale[1]>scale[0])
            other = 1-axis
            end = local[:]
            limit = max(.15,scale[axis]/2-.30)
            cross = max(.10,scale[other]/2-.30)
            end[other] = max(-cross,min(cross,end[other]))
            direction = -1. if fallback[axis]<-.05 else 1.
            available = limit-direction*local[axis]
            if available<min(length,.50):
                direction *= -1
                available = limit-direction*local[axis]
            end[axis] = max(-limit,min(limit,local[axis]+direction*min(length,max(0.,available))))
            points = [end]
        world = []
        for point in points:
            delta = _scene_rotate_xy(point,angle)
            world.append([target['position'][0]+delta[0],target['position'][1]+delta[1],origin[2]])
        if math.dist(origin[:2],world[-1][:2])<.05:
            changes.append({'subject':actor['id'],'target':target['id'],'mode':mode,'status':'unresolved'})
            continue
        try:
            world = _obstacle_route([origin,*world],actor,target,subjects,mode)[1:]
        except ValueError as error:
            changes.append({'subject':actor['id'],'target':target['id'],'mode':mode,
                            'status':'unresolved','reason':str(error)})
            continue
        track.update(position=world[-1], yaw=face_camera_yaw(origin,world[0],track['yaw']),
                     motion={**motion,'reference':'target','mode':mode})
        if len(world)>1:
            track['motionPath'] = world[:-1]
        else:
            track.pop('motionPath',None)
        changes.append({'subject':actor['id'],'target':target['id'],'mode':mode,'origin':origin,'destination':world[-1],'status':'resolved'})
    return changes


def bind_window_interaction_arrivals(plan, placements, source=''):
    from ..scene.scene_execution_audit import source_locomotion_events
    from ..scene.scene_intent import non_owning_hand_action, source_scene_sections

    cards = source_scene_sections(source)
    by_window = {}
    for row in placements:
        by_window.setdefault(row['window'], set()).add(row['id'])
    for track in plan['tracks']:
        objects = by_window.get(track.get('target'))
        if not objects or track['action'] not in _LOCOMOTION or track.get('passage'):
            continue
        contacts = {row['target'] for row in plan['tracks'] if row['subject'] == track['subject']
                    and row.get('sourceCard') == track.get('sourceCard')
                    and row.get('target') in objects and row['action'] in ('reach','hold','gesture')
                    and 0 <= row['start']-track['end'] <= .35}
        card = track.get('sourceCard')
        if not contacts and type(card) is int and 0 <= card < len(cards) and track['end']-track['start'] >= 1.5:
            isolated = [row for row in placements if row['id'] in objects
                        and row.get('sourceQuote') and row['sourceQuote'] in cards[card]['text']
                        and non_owning_hand_action(row['sourceQuote'])]
            source_events = [row for row in source_locomotion_events(source, plan['subjects'])
                             if row['sourceCard'] == card and row['subject'] == track['subject']]
            end = track['end']
            contact_start = end - .75
            if (len(isolated) == len(source_events) == 1 and not any(
                    row['subject'] == track['subject'] and row.get('channel') == 'gesture'
                    and row['start'] < end and row['end'] > contact_start for row in plan['tracks'])):
                prop = isolated[0]['id']
                plan['tracks'].append({**{key:track[key] for key in ('subject','position','yaw','sourceCard','sourceBeat')
                                          if key in track}, 'action':'reach','channel':'gesture','target':prop,
                                       'start':contact_start,'end':end})
                track['end'] = contact_start
                contacts.add(prop)
        if len(contacts) == 1:
            track['target'] = next(iter(contacts))
            track['motion'] = {**(track.get('motion') or {}), 'reference': 'target', 'mode':'approach'}
            track['motion'].setdefault('distance', None)
            track['motion'].setdefault('evidence', None)
    if not source or not placements:
        return
    nearby = {row['id'] for row in placements}
    events = list(source_locomotion_events(source, plan['subjects']))
    for event in events:
        actor, card = event['subject'], event['sourceCard']
        if sum(row['subject'] == actor and row['sourceCard'] == card for row in events) != 1:
            continue
        scoped = [row for row in plan['tracks'] if row['subject'] == actor and row.get('sourceCard') == card]
        idle = [row for row in scoped if row['action'] == 'idle' and not row.get('target')]
        reach = [row for row in scoped if row['action'] == 'reach' and row.get('target') in nearby]
        if len(idle) != 1 or len(reach) != 1 or any(row['action'] in _LOCOMOTION for row in scoped):
            continue
        move, contact = idle[0], reach[0]
        end = min(move['end'], contact['end']-.6, max(contact['start'], move['end']-.6))
        if end-move['start'] < .5 or any(
                row is not move and row.get('channel') in ('movement','posture')
                and row['start'] < end and row['end'] > move['start'] for row in scoped):
            continue
        move.update(action=event['action'], channel='movement', target=contact['target'], end=end,
                    motion={'mode':'approach','reference':'target','distance':None,'evidence':event['sourceQuote']})
        contact['start'] = max(contact['start'], end)
    plan['tracks'].sort(key=lambda row: row['start'])


def resolve_seat_facing(plan,source):
    # A chair back is a structural support, not a body gaze destination.
    # Explicit sideways/reversed seating remains an authored constraint.
    if re.search(r'거꾸로\s*앉|등받이를\s*향해|옆으로\s*앉|\bsit\w*\s+(?:backwards|sideways)\b',source,re.I):
        return []
    subjects={row['id']:row for row in plan['subjects']}
    changes=[]
    for track in plan['tracks']:
        support=subjects.get(track.get('target'))
        if (track['action']!='sit' or not support
                or scene_prop_key(support) not in ('chair','bench','sofa','swivel_chair','subway_seat')):
            continue
        actor=subjects[track['subject']]
        state=actor.get('initialState') or {}
        if (not track.get('initialPosture') or state.get('facingTarget')!=support['id']
                or state.get('facingPart')!='body' or abs((track['yaw']-support['yaw']+180)%360-180)<=90):
            continue
        before=track['yaw']
        track['yaw']=actor['yaw']=support['yaw']
        state.update(facingTarget=None,facingPart=None)
        changes.append({'subject':actor['id'],'target':support['id'],'beforeYaw':before,'afterYaw':support['yaw'],
                        'reason':'seated_body_facing_support_back'})
    return changes


def _tracking_request(text):
    return bool(re.search(r'트래킹|추적 촬영|카메라[^.\n]{0,80}따라(?:가|간|이동)|'
                          r'\b(?:tracking|track the|follow shot|camera follows)\b', text, re.I))


def restore_tracking_path(plan, source):
    """Restore a source-linked path only when the acting slot and path are unique."""
    from ..scene.scene_execution_links import _mentions_entity
    from ..scene.scene_intent import source_scene_sections
    from ..scenario.sections import mask_dialogue

    people = {obj['id'] for obj in plan['subjects'] if obj['kind'] == 'human'}
    paths = [obj for obj in plan['subjects'] if obj['kind'] == 'prop' and scene_prop_key(obj) in _PATH_TYPES]
    for index, card in enumerate(source_scene_sections(source)):
        text = card['text']
        if not _tracking_request(text):
            continue
        scoped = [row for row in plan['tracks'] if row.get('sourceCard') == index and row['subject'] in people]
        if any(row['action'] in _LOCOMOTION for row in scoped):
            continue
        idle = [row for row in scoped if row['action'] == 'idle' and row.get('target') is None]
        literal = [(obj['id'], part.strip()) for obj in paths
                   for part in re.split(r'[.!?\n]+', mask_dialogue(text))
                   if _PATH_WORDS.search(part) and _mentions_entity(part, obj)
                   and re.search(r'걷|\bwalk(?:s|ing)?\b', part, re.I)
                   and not re.search(r'제자리|않|금지|\b(?:not|never|in place)\b', part, re.I)]
        if len(idle) != 1 or len(set(literal)) != 1:
            continue
        track = idle[0]
        if any(row is not track and row['subject'] == track['subject']
               and row.get('channel') in ('movement', 'posture')
               and row['start'] < track['end'] and row['end'] > track['start'] for row in plan['tracks']):
            continue
        target, quote = literal[0]
        track.update(action='walk', channel='movement', target=target,
                     motion={'reference': 'target', 'mode': 'path_follow', 'distance': None, 'evidence': quote})


def resolve_tracking_direction(plan,source):
    from ..scene.scene_intent import source_scene_sections

    cards=source_scene_sections(source)
    updates=[]
    for shot in plan['scenes']:
        card=shot.get('sourceCard')
        if type(card) is not int or not 0<=card<len(cards):
            continue
        evidence=cards[card]['text']
        if not _tracking_request(evidence):
            continue
        camera=shot['camera']
        from ..scene.scene_execution_links import _mentions_entity
        by_id = {row['id']: row for row in plan['subjects'] if row['kind'] == 'human'}
        events = [track for track in plan['tracks'] if track['subject'] in by_id
                  and track['action'] in _LOCOMOTION and track['start'] < shot['end'] and track['end'] > shot['start']
                  and (track.get('motionPath') or track.get('passage') or
                       math.dist(sample_track(plan,track['subject'],track['start'])['position'][:2],
                                 track['position'][:2]) > .05)]
        camera_clauses = [line for line in re.split(r'[.!?\n]+', evidence) if _tracking_request(line)]
        named = {ident for ident,obj in by_id.items() if any(_mentions_entity(line,obj) for line in camera_clauses)}
        movers = {track['subject'] for track in events}
        selected = (named & movers) if named else movers
        if not selected:
            continue
        if len(selected) > 1:
            selected &= set(camera['focus'])
        rear = any(re.search(r'뒤(?:를\s*따라|에서)|후방|\b(?:from behind|rear tracking)\b', line, re.I)
                   for line in camera_clauses)
        if rear and selected:
            leaders = {row['target'] for row in events if row.get('target') in selected
                       and row['subject'] in selected}
            lead = next(iter(leaders)) if len(leaders) == 1 else next(
                ident for ident in by_id if ident in selected)
            focus = [lead, *(ident for ident in (*camera['focus'], *by_id)
                            if ident in selected and ident != lead)]
            camera.update(movement='track', focus=list(dict.fromkeys(focus)), directionPolicy={
                'reference': 'subject', 'view': 'back', 'followHeading': True,
                'offset': 145 if len(focus) > 1 else 180, 'allowOcclusion': False,
            })
            updates.append({'sourceCard': card, 'time': shot['start'], 'reason': 'source_rear_tracking', 'subject': lead})
            continue
        if len(selected) != 1:
            continue
        actor = next(iter(selected))
        active = [track for track in events if track['subject'] == actor]
        before=(camera['movement'],camera['azimuth'],tuple(camera['focus']))
        camera['movement']='track'
        if actor not in camera['focus']:
            camera['focus'] = [actor]
        if re.search(r'옆모습|측면|\b(?:side view|profile)\b',evidence,re.I):
            track=active[0]
            start=sample_track(plan,track['subject'],track['start'])['position']
            dx,dy=[track['position'][i]-start[i] for i in (0,1)]
            if math.hypot(dx,dy)>.05:
                side=math.degrees(math.atan2(dx,dy))+90
                angle=min((side,side+180),key=lambda v:abs((v-camera['azimuth']+180)%360-180))
                camera.update(azimuth=angle,end_azimuth=angle)
                camera.setdefault('directionPolicy',{}).update(reference='world',view='side')
        after=(camera['movement'],camera['azimuth'],tuple(camera['focus']))
        if before!=after:
            updates.append({'sourceCard':card,'time':shot['start'],'before':before,'after':after,
                            'reason':'source_tracking_shot'})
    return updates


def resolve_camera_cuts(plan, source):
    if _CONTINUOUS.search(source):
        return []
    changes = []
    for previous,current in zip(plan['scenes'],plan['scenes'][1:]):
        before,after=previous['camera'],current['camera']
        if after.get('transition')!='continuous':
            continue
        focus = set(after['focus'])
        reason = None
        if (current.get('sourceCard')!=previous.get('sourceCard')
                and set(before['focus']).isdisjoint(focus)):
            reason = 'independent_shots_with_disjoint_focus'
        if reason:
            after['transition']='cut'
            changes.append({'sourceCard':current.get('sourceCard'),'time':current['start'],'reason':reason})
    return changes


_LEVEL_WALK = re.compile(r'계단|경사|공중|공중으로|층간|단차|높이|\b(?:stairs?|ramp|slope|airborne|elevated|upstairs)\b', re.I)
_MUTUAL_LOOK = re.compile(r'서로(?:를|의)?[^.!?\n]{0,32}(?:바라|쳐다|응시|눈)|눈(?:을)?\s*마주|\b(?:look\w* at each other|meet each other.s gaze|eye contact)\b', re.I)


def ground_unsupported_walks(plan, source):
    """Resolve inherited floating roots only on a source-grounded walking surface."""
    from ..scene.scene_intent import source_scene_sections
    from ..scene.scene_relations import source_has_coordinates
    from ..scene.scene_execution_links import _mentions_entity

    cards = source_scene_sections(source)
    context = plan['spatialContext']
    support = {row['subject'] for row in context.get('relations',())
               if row.get('kind') in ('supported_by','inside','on')}
    support.update(row['child'] for row in plan.get('executionLinks',{}).get('attachments',()) if row.get('child'))
    surfaces = [row for row in plan['subjects'] if scene_prop_key(row) in _PATH_TYPES]
    changes=[]
    for actor in plan['subjects']:
        ident=actor['id']
        height=actor['position'][2]
        if actor['kind']!='human' or ident in support or height<=.20 or source_has_coordinates(source,actor['position'],source):
            continue
        tracks=[row for row in plan['tracks'] if row['subject']==ident]
        walk=next((row for row in tracks if row['action'] in _LOCOMOTION),None)
        if not walk or any(row['action'] in ('fly','jump','fall','lie_down','sit') or row.get('passage')
                           for row in tracks):
            continue
        card=walk.get('sourceCard')
        if type(card) is not int or not 0<=card<len(cards) or _LEVEL_WALK.search(cards[card]['text']):
            continue
        anchor=[row for row in surfaces if abs(row['position'][2])<=.20
                and _mentions_entity(cards[card]['text'],row)]
        if len(anchor)!=1:
            continue
        base=anchor[0]['position'][2]
        actor['position'][2]=base
        for row in tracks:
            for point in (row['position'],*row.get('motionPath',())):
                if abs(point[2]-height)<=.04:
                    point[2]=base
        changes.append({'subject':ident,'surface':anchor[0]['id'],'beforeZ':height,'afterZ':base})
    return changes


def ground_unsupported_seating(plan, source):
    from .posture_support import _valid_target
    from ..scene.scene_execution_links import _mentions_entity
    from ..scene.scene_intent import source_scene_sections
    from ..scene.scene_relations import source_has_coordinates

    cards = source_scene_sections(source)
    objects = {row['id']: row for row in plan['subjects']}
    actors = {row['id'] for row in plan['subjects'] if row['kind'] == 'human'}
    changes = []
    for track in plan['tracks']:
        if track['subject'] not in actors or track['action'] != 'sit' or track.get('initialPosture'):
            continue
        card = track.get('sourceCard')
        scope = cards[card]['text'] if type(card) is int and 0 <= card < len(cards) else source
        if (_LEVEL_WALK.search(scope) or source_has_coordinates(source, track['position'], scope)
                or re.search(r'떠\s*있|높은|위에\s*앉|\b(?:floating|on top|levitat\w*)\b', scope, re.I)):
            continue
        target = objects.get(track.get('target'))
        if target and (target['kind'] != 'prop' or _valid_target(objects, track['subject'], target['id'], 'sit', False)
                       or any(_mentions_entity(line, target) and re.search(
                           r'(?:위|위쪽)에\s*앉|\bsit\w*\s+(?:on|upon)\b', line, re.I)
                           for line in re.split(r'[.!?\n]+', scope))):
            continue
        prior = sample_track(plan, track['subject'], max(0, track['start']-1e-5))['position']
        if abs(prior[2]) > .2:
            continue
        before = track['position'][:]
        previous_move = any(row['subject'] == track['subject'] and row['action'] in _LOCOMOTION
                            and 0 <= track['start']-row['end'] <= 1.25 for row in plan['tracks'])
        if (not target and abs(before[2]-prior[2]) <= .2
                and not (previous_move and math.dist(before[:2], prior[:2]) > .2)):
            continue
        track['target'] = None
        track['position'] = prior[:]
        track.pop('motionPath', None)
        contacts = [row for row in plan['tracks'] if row['subject'] == track['subject']
                    and row.get('sourceCard') == card and row['action'] in ('reach', 'hold')
                    and abs(row['start']-track['start']) < 1/24 and row['end']-row['start'] >= 1.5]
        if (len(contacts) == 1 and track['end']-track['start'] >= 1.5
                and re.search(r'앉아[^.!?\n]{0,55}(?:만지|만진|만져|손|잡)|\b(?:sits? down|sits?)\b[^.!?\n]{0,55}'
                              r'\b(?:then|and)\s+(?:touch\w*|reach\w*|grasp\w*)\b', scope, re.I)):
            track['end'] = contacts[0]['start'] = track['start'] + .8
        for shot in plan['scenes']:
            for state in (shot.get('continuity') or {}).get('endStates', ()):
                if (shot.get('sourceCard') == card and state.get('subject') == track['subject']
                        and state.get('position') == before):
                    state['position'] = prior[:]
        changes.append({'subject': track['subject'], 'sourceCard': card, 'before': before,
                        'after': prior, 'reason': 'unsupported_seated_root'})
    if changes:
        plan['tracks'].sort(key=lambda row: row['start'])
    return changes


def preserve_non_owning_contact(plan, source):
    from ..scene.scene_execution_links import _mentions_entity
    from ..scene.scene_execution_audit import _SOURCE_STAGING
    from ..scene.scene_intent import non_owning_hand_action, source_scene_sections
    from ..scenario.sections import mask_dialogue

    objects = {row['id']: row for row in plan['subjects']}
    cards = source_scene_sections(source)
    if 'initialOwnership' in plan:
        plan['initialOwnership'] = [link for link in plan['initialOwnership']
                                    if not non_owning_hand_action(link.get('evidence'))]
    for shot in plan['scenes']:
        continuity = shot.get('continuity') or {}
        if 'heldAfter' in continuity:
            continuity['heldAfter'] = [goal for goal in continuity['heldAfter']
                                       if not non_owning_hand_action(goal.get('sourceQuote'))]
    for track in plan['tracks']:
        target = objects.get(track.get('target'))
        card = track.get('sourceCard')
        if (track['action'] not in ('hold', 'gesture', 'touch_head', 'rest_chin', 'cover_face')
                or not target or target['kind'] != 'prop'
                or type(card) is not int or not 0 <= card < len(cards)):
            continue
        section = cards[card]
        body = _SOURCE_STAGING.split(section['text'][len(section['heading']):], maxsplit=1)[0]
        clauses = [line for line in re.split(r'[.!?\n]+', mask_dialogue(body))
                   if _mentions_entity(line, target)]
        if not any(non_owning_hand_action(line) for line in clauses) or any(
                re.search(r'잡(?:고|은|는다|아)|집어|꺼내|움켜쥐|들고|소지|\b(?:held|holds?|grip\w*|pick\w* up|carr\w*)\b', line, re.I)
                for line in clauses):
            continue
        track.update(action='reach', channel='gesture')
        for key in ('ownership', 'releaseTarget', 'attachment', 'motionPath', 'bodyPart'):
            track.pop(key, None)


def align_seated_landmark_gaze(plan, source):
    """Aim at a registered landmark without moving the seat or relaxing neck limits."""
    from ..resources.scene_motion import scene_gaze_angles, scene_neck_limits
    from ..scene.scene_execution_audit import initial_direction_evidence
    from ..scene.scene_intent import source_scene_sections

    objects = {row['id']: row for row in plan['subjects']}
    cards = source_scene_sections(source)
    evidence = initial_direction_evidence(source, cards, [dict(row, required=True) for row in objects.values()])
    changes = []
    for card in evidence.get('sceneCues', ()):
        index = card['card']
        scope = cards[index]['text']
        if re.search(r'몸(?:은|을)[^.!?\n]{0,18}(?:고정|그대로|돌리지)|고개만|정면을\s*유지|'
                     r'\b(?:head only|without turning (?:the|their) body|keep facing forward)\b', scope, re.I):
            continue
        for cue in card['cues']:
            if cue['kind'] != 'gaze' or objects[cue['target']]['kind'] != 'prop':
                continue
            actor, target = cue['actor'], objects[cue['target']]
            looks = [row for row in plan['tracks'] if row['subject'] == actor
                     and row.get('sourceCard') == index and row.get('target') == target['id']
                     and row['action'] == 'turn' and row.get('bodyPart') == 'head']
            seats = [row for row in plan['tracks'] if row['subject'] == actor
                     and row.get('sourceCard') == index and row['action'] == 'sit']
            if len(looks) != 1 or len(seats) != 1:
                continue
            look, seat = looks[0], seats[0]
            if look['end'] <= seat['start'] or any(
                    row['subject'] == actor and row is not seat and row['start'] < look['end']
                    and row['end'] > seat['start'] and (row['action'] in _LOCOMOTION
                         or row['action'] in ('stand_up', 'jump', 'fly', 'fall'))
                    for row in plan['tracks']):
                continue
            if any(actor in shot['camera']['focus'] and shot['start'] < look['end'] and shot['end'] > seat['start']
                   and (shot['camera'].get('directionPolicy') or {}).get('frontAnchor') == 'body'
                   for shot in plan['scenes']):
                continue
            delta = [b-a for a,b in zip(seat['position'],target['position'])]
            if math.hypot(*delta[:2]) < .15:
                continue
            yaw, _ = scene_gaze_angles(delta)
            before = seat['yaw']
            relative = (yaw-before+180)%360-180
            limit = scene_neck_limits(180,0,0)[0]
            if abs(relative) <= limit:
                continue
            maximum = 25. if seat.get('target') else 65.
            shift = math.copysign(min(maximum, abs(relative)-limit+17.), relative)
            seat['yaw'] = (before+shift+180)%360-180
            if seat.get('initialPosture') and seat['start'] == 0:
                objects[actor]['yaw'] = seat['yaw']
            changes.append({'subject':actor, 'target':target['id'], 'sourceCard':index,
                            'bodyYawBefore':before, 'bodyYawAfter':seat['yaw'], 'requiredHeadYawBefore':relative})
    return changes


def resolve_mutual_gaze(plan,source):
    """Share an authored stationary eyeline between root yaw and the head joint."""
    from ..resources.scene_motion import scene_gaze_angles, scene_is_gaze, scene_neck_limits
    from ..scene.scene_intent import source_scene_sections

    cards=source_scene_sections(source)
    people={row['id']:row for row in plan['subjects'] if row['kind']=='human'}
    look_tracks=[t for t in plan['tracks'] if t['subject'] in people and t.get('target') in people
                 and t.get('bodyPart')=='head' and scene_is_gaze(t)]
    changes=[]
    turns=[]
    for look in look_tracks:
        actor,target=look['subject'],look['target']
        card=look.get('sourceCard')
        if type(card) is not int or not 0<=card<len(cards) or not _MUTUAL_LOOK.search(cards[card]['text']):
            continue
        if re.search(r'몸(?:은|을)[^.!?]{0,18}(?:고정|그대로|돌리지)|고개만|\b(?:head only|without turning (?:the|their) body)\b',cards[card]['text'],re.I):
            continue
        partner=next((row for row in look_tracks if row['subject']==target and row['target']==actor
                      and row['start']<look['end'] and row['end']>look['start']),None)
        if partner is None:
            continue
        start=max(look['start'],partner['start'])
        end=min(look['end'],partner['end'])
        settle=min(end,start+.55)
        if settle-start<.15 or any(row['subject']==actor and row['start']<settle and row['end']>start
                                   and row.get('channel') in ('movement','posture') and row['action']!='idle'
                                   for row in (*plan['tracks'],*turns)):
            continue
        if any(shot['start']<settle and shot['end']>start and actor in shot['camera']['focus']
               and ((shot['camera'].get('directionPolicy') or {}).get('stageFront')
                    or (shot['camera'].get('directionPolicy') or {}).get('frontAnchor')=='body')
               for shot in plan['scenes']):
            continue
        own=sample_track(plan,actor,start)
        other=sample_track(plan,target,start)
        delta=[b-a for a,b in zip(own['position'],other['position'])]
        if math.hypot(*delta[:2])<.15:
            continue
        yaw,pitch=scene_gaze_angles(delta)
        relative=(yaw-own['yaw']+180)%360-180
        if abs(relative)<=abs(scene_neck_limits(180,0,0)[0]):
            continue
        shift=relative-math.copysign(65.,relative)
        if own.get('posture')=='sit':
            # Keep the supported lower body on the seat; only a small yaw is
            # allowed and Blender still checks physical support and collision.
            shift=max(-25.,min(25.,shift))
        desired=(own['yaw']+shift+180)%360-180
        turns.append({'subject':actor,'target':None,'action':'turn','channel':'movement','bodyPart':'body',
                      'start':start,'end':settle,'position':own['position'],'yaw':desired,
                      'sourceCard':card,'sourceBeat':look.get('sourceBeat',card)})
        changes.append({'subject':actor,'target':target,'start':start,'end':settle,'bodyYawBefore':own['yaw'],
                        'bodyYawAfter':desired,'requiredHeadYawBefore':relative,'heightDifference':delta[2]})
    if turns:
        plan['tracks'].extend(turns)
        plan['tracks'].sort(key=lambda track:track['start'])
    return changes


def reserve_medium_reframes(plan, source):
    """Refit a medium shot after approach without converting a continuous shot to a cut."""
    from itertools import combinations
    from ..resources.scene_motion import sample_track
    from ..scene.scene_intent import source_scene_sections

    cards = source_scene_sections(source)
    humans = {row['id'] for row in plan['subjects'] if row['kind']=='human'}
    changes = []
    for index,(previous,current) in enumerate(zip(plan['scenes'],plan['scenes'][1:]),1):
        prior,camera = previous['camera'],current['camera']
        card = current.get('sourceCard')
        focus = set(camera['focus'])
        if (type(card) is not int or not 0 <= card < len(cards) or len(focus & humans) < 2
                or focus != set(prior['focus']) or camera['framing'] != 'medium'
                or prior['framing'] != 'medium' or camera['movement'] != 'locked'
                or prior['movement'] != 'locked' or camera.get('transition') == 'cut'):
            continue
        text = cards[card]['text']
        policy = camera.get('directionPolicy') or {}
        if (any(policy.get(key) for key in ('lockPosition','authoredViewPath','stageFront'))
                or re.search(r'카메라[^.!?\n]{0,18}고정|고정\s*(?:샷|카메라)|\b(?:locked|static|fixed)\s+(?:shot|camera)\b',text,re.I)
                or not re.search(r'미디엄|중간\s*샷|\bmedium\s+shot\b',text,re.I)):
            continue
        actors = sorted(focus & humans)
        if not any(t['subject'] in actors and t.get('channel')=='movement' and t['action'] in _LOCOMOTION
                   and t['start'] < current['start'] and previous['start'] < t['end'] <= current['start']+.042
                   for t in plan['tracks']):
            continue
        def max_width(shot):
            times = (shot['start'], (shot['start']+shot['end'])/2, shot['end']-.042)
            return max(math.dist(a[:2],b[:2]) for t in times for a,b in combinations(
                [sample_track(plan, ident, t)['position'] for ident in actors],2))
        before, after = max_width(previous), max_width(current)
        if before < 1.5 * max(after,.55) or before-after < .7:
            continue
        camera['directionPolicy'] = {**policy,'reframeAtStart':True}
        changes.append({'shot':index,'card':card,'fromSpread':round(before,3),'toSpread':round(after,3),
                        'reason':'approach_envelope_ended'})
    return changes


def frame_required_runs(plan, source, events):
    """Keep an inferred tracking crop wide enough to see the running gait."""
    from ..scene.scene_intent import _camera_source_lines, _source_camera_framing, source_scene_sections

    runners = {(row['sourceCard'], row['subject']) for row in events if row['action'] == 'run'}
    if not runners:
        return []
    cards = source_scene_sections(source)
    changes = []
    for index, shot in enumerate(plan['scenes']):
        camera, card = shot['camera'], shot.get('sourceCard')
        if (type(card) is not int or not 0 <= card < len(cards)
                or camera['framing'] not in ('close', 'medium')
                or camera['movement'] not in ('track', 'handheld')):
            continue
        lines = _camera_source_lines(cards[card]['text'])
        if any(_source_camera_framing(line, inferred_two_shot=True)
               or re.search(r'클로즈\s*업|얼굴|상반신|허리\s*위|바스트|미디엄|와이드|풀\s*샷|'
                            r'\b(?:close[ -]?up|face|upper body|waist up|medium|wide|full[ -]body)\b',
                            line, re.I) for line in lines):
            continue
        visible_run = any(
            track['action'] == 'run' and track.get('sourceCard') == card
            and (card, track['subject']) in runners and track['subject'] in camera['focus']
            and min(track['end'], shot['end']) - max(track['start'], shot['start'])
                >= .5 * (shot['end'] - shot['start'])
            for track in plan['tracks']
        )
        if visible_run:
            changes.append({'shot': index, 'card': card, 'before': camera['framing'], 'after': 'full',
                            'reason': 'required_running_gait_visible'})
            camera['framing'] = 'full'
    return changes


def preserve_source_floor_seats(plan, source, event_states=()):
    """Recover explicit floor seating if upstream geometry removed its proxy."""
    from ..resources.scene_motion import sample_track
    from ..scene.scene_intent import source_floor_seat_evidence, source_scene_sections

    changes = []
    for card, section in enumerate(source_scene_sections(source)):
        shots = [shot for shot in plan['scenes'] if shot.get('sourceCard') == card]
        if not shots:
            continue
        opening, end = shots[0]['start'], shots[-1]['end']
        for actor, quote in source_floor_seat_evidence(section['text'], plan['subjects']).items():
            backrest = next((fact['value'] for row in event_states
                             if row['sourceCard'] == card and row['actor'] == actor and row['action'] == 'sit'
                             for fact in row['endState'] if fact['entity'] == actor
                             and fact['property'] == 'backrest'), None)
            roots = [track for track in plan['tracks'] if track['subject'] == actor
                     and track['start'] < end and track['end'] > opening
                     and track.get('channel') in ('posture', 'movement') and track['action'] != 'idle']
            sit = next((track for track in roots if track['action'] == 'sit'), None)
            if sit is not None:
                _face_away_from_backrest(sit, plan['subjects'], quote, backrest)
                continue
            start = max((track['end'] for track in roots), default=opening)
            if end - start < .75:
                continue
            state = sample_track(plan, actor, start)
            shot = next(shot for shot in shots if shot['start'] <= start < shot['end'])
            seat = {'subject': actor, 'action': 'sit', 'channel': 'posture',
                    'start': start, 'end': end, 'position': state['position'][:],
                    'yaw': state['yaw'], 'target': None, 'sourceCard': card,
                    'sourceBeat': shot.get('sourceBeat', card)}
            _face_away_from_backrest(seat, plan['subjects'], quote, backrest)
            plan['tracks'].append(seat)
            changes.append({'subject': actor, 'sourceCard': card, 'start': start, 'end': end,
                            'sourceQuote': quote, 'reason': 'restored_source_floor_seat_track'})
    if changes:
        plan['tracks'].sort(key=lambda track: track['start'])
    return changes


def source_backrests(subjects, quote):
    from ..resources.scene_props import scene_environment_type
    from ..scene.scene_execution_links import _mentions_entity

    if not re.search(
            r'등.{0,16}기대|\bback\s+against\b|\blean\w*\s+back\s+against\b', quote, re.I):
        return []
    return [wall for wall in subjects if scene_environment_type(wall.get('label')) == 'wall'
            and _mentions_entity(quote, wall)]


def _face_away_from_backrest(seat, subjects, quote, backrest=None):
    from ..resources.scene_motion import _scene_rotate_xy, face_camera_yaw

    walls = source_backrests(subjects, quote)
    if backrest is not None:
        walls = [wall for wall in walls if wall['id'] == backrest] or walls
    if seat.get('target') is not None or len(walls) != 1:
        return
    wall = walls[0]
    root = seat['position']
    local = _scene_rotate_xy([a-b for a,b in zip(root, wall['position'])], -wall['yaw'])
    thin = min(range(2), key=lambda i: wall['size'][i])
    wide = 1 - thin
    if abs(local[wide]) > wall['size'][wide] / 2 or not 0 < abs(local[thin]) < 1.25:
        return
    back = local[:]
    back[thin] = 0.
    world = [a+b for a,b in zip(wall['position'], _scene_rotate_xy(back, wall['yaw']))]
    seat['yaw'] = face_camera_yaw(world, root, seat['yaw'])
    seat['interactionTarget'] = wall['id']
