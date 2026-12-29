"""Resolve source-backed ensemble blocking before camera evaluation."""
from copy import deepcopy
from itertools import combinations
import math
import re

from ..resources.scene_motion import _scene_rotate_xy, face_camera_yaw, sample_track
from ..resources.scene_props import scene_prop_key, scene_seat_xy, scene_support_bounds
from ..scenario.sections import mask_dialogue
from ..scene.object_union import (
    _ENGLISH_QUANTITIES, _KOREAN_QUANTITIES, _PERSON_QUANTITY, _neutral_cast_count, numbered_cast_group_members,
)
from ..scene.scene_contract import SCENE_SCHEMA, action_channel
from ..scene.scene_execution_links import _mentions_entity
from ..scene.scene_intent import _camera_source_lines, source_scene_sections
from .spatial_integration import _CONTINUOUS, _LOCOMOTION, _PATH_TYPES, _obstacle_route

_MOVE = re.compile(r'걷|걸어|걸으며|산책하|이동하|\b(?:walk\w*|stroll\w*|move\w*)\b', re.I)
_SIT = re.compile(r'앉|착석|\b(?:sit\w*|seated)\b', re.I)
_BOW = re.compile(r'고개(?:를)?\s*숙|목례|\bbow\w*\b', re.I)
_SEATING = {'chair','bench','sofa','subway_seat','swivel_chair'}
_WAVE = re.compile(r'손(?:을)?\s*흔들|손인사|\bwave\w*\b', re.I)
_ABREAST = re.compile(r'나란히|옆으로\s*나란히|\b(?:abreast|side.by.side)\b', re.I)
_COLLECTIVE = re.compile(r'모두|전원|일행|함께|나란히|\b(?:everyone|all|together|side.by.side)\b', re.I)
_NEGATED = re.compile(r'걷지\s*않|이동하지\s*않|\b(?:never|do not|without walking)\b', re.I)
_SINGULAR = re.compile(r'단독|한\s*명만|한\s*사람만|투\s*샷|\b(?:solo|only|two[- ]shot)\b', re.I)


_EN_COUNT = r"\d+|" + "|".join(_ENGLISH_QUANTITIES)
_RANK_CUES = (
    (r'앞서가는|앞에서\s*걷는|선두의?', r'앞서|앞에서|선두에서', r'first|front|leading', r'lead|walk\s+ahead'),
    (r'뒤따르는|뒤에서\s*걷는|후속의?', r'뒤따|뒤에서', r'last|rear|trailing|following', r'follow|walk\s+behind'),
)


def _travel_ranks(body, count):
    ranks = []
    for pre, post, english, verb in _RANK_CUES:
        pattern = (rf'(?:{pre})\s*({_PERSON_QUANTITY})\s*(?:명|인)'
                   rf'|({_PERSON_QUANTITY})\s*(?:명|인)(?:이|가|은|는)?\s*(?:{post})'
                   rf'|\b(?:{english})\s+({_EN_COUNT})\b'
                   rf'|\b({_EN_COUNT})(?:\s+\w+)?\s+(?:{verb})\b')
        matches = list(re.finditer(pattern, body, re.I))
        if len(matches)!=1:
            return None
        word = next(value.casefold() for value in matches[0].groups() if value is not None)
        ranks.append(int(word) if word.isdecimal() else (_KOREAN_QUANTITIES.get(word) or _ENGLISH_QUANTITIES.get(word)))
    return ranks if all(ranks) and sum(ranks)==count else None


def _members(clause, actors, declared_groups, *, fallback=()):
    shorthand = numbered_cast_group_members(clause, actors.values())
    named = [ident for ident, actor in actors.items() if ident in shorthand or _mentions_entity(clause, actor)]
    count = _neutral_cast_count(clause)
    if len(named) >= 2 and (not count or count == len(named)):
        return named
    matching = {group for quote, group in declared_groups if quote in clause and len(group) >= 2
                and (not count or count == len(group))}
    if len(matching) == 1:
        return [ident for ident in actors if ident in next(iter(matching))]
    if not named and count == len(actors):
        return list(actors)
    if not named and not count and _COLLECTIVE.search(clause):
        return list(fallback)
    return []


def _cue_rows(plan, actors, source, direction):
    groups = [(r['sourceQuote'], frozenset(r['subjects'])) for r in direction.get('requirements', ())
              if r.get('kind') == 'setting' and r.get('value') == 'cast_group'
              and r.get('sourceQuote') and r['sourceQuote'] in source and r.get('subjects')
              and set(r['subjects']) <= actors.keys()]
    for card, section in enumerate(source_scene_sections(source)):
        shots = [s for i, s in enumerate(plan['scenes']) if s.get('sourceCard', i) == card]
        if not shots:
            continue
        cohort = ()
        lines = _camera_source_lines(section['text'])
        body = mask_dialogue(section['text'])
        for line in lines:
            body = body.replace(line, '')
        for clause in re.split(r'[.!?。\n]+', body):
            members = _members(clause, actors, groups, fallback=cohort)
            if members:
                cohort = members
            if not members or _NEGATED.search(clause):
                continue
            if _WAVE.search(clause):
                yield card, shots, members, 'wave', clause.strip(), lines, None
            elif _BOW.search(clause):
                yield card, shots, members, 'bow', clause.strip(), lines, None
            if _SIT.search(clause):
                yield card, shots, members, 'sit', clause.strip(), lines, None
            if _MOVE.search(clause):
                yield card, shots, members, 'walk', clause.strip(), lines, _travel_ranks(body, len(members))
                break


def _room_can_fit(layout, point):
    rooms = layout.get('rooms', {})
    return not rooms or any(rect[0] + .22 <= point[0] <= rect[2] - .22 and
                            rect[1] + .22 <= point[1] <= rect[3] - .22 for rect in rooms.values())


def _group_paths(plan, actors, scoped, members, start, end, clause):
    objects = {obj['id']: obj for obj in plan['subjects']}
    paths = [obj for obj in objects.values() if scene_prop_key(obj) in _PATH_TYPES]
    named = [path for path in paths if _mentions_entity(clause, path)]
    path = named[0] if len(named) == 1 else paths[0] if len(paths) == 1 else None
    existing = [t for t in scoped if t['action'] in _LOCOMOTION and t['subject'] in members]
    if any(t.get('passage') or t.get('flowOwned') for t in existing):
        return None
    origins = {ident: sample_track(plan, ident, start)['position'] for ident in members}
    if any(t['action'] in _LOCOMOTION and t not in existing and t['subject'] in members
           and t['start'] < end and t['end'] > start for t in plan['tracks']):
        return None
    if any(t['action'] in _LOCOMOTION and abs(t['start'] - start) > .05 for t in existing):
        return None
    if existing and all(any(t['subject'] == ident and math.dist(origins[ident], t['position']) > .12
                            and (t.get('motion') or {}).get('mode') not in ('follow', 'alongside')
                            for t in existing) for ident in members) and all(
            math.dist(a['position'], b['position']) >= .36 for i, a in enumerate(existing) for b in existing[i+1:]):
        return existing
    template = next(iter(existing), None)
    destination = objects.get((template or {}).get('target'))
    layout = plan.get('spatialContext', {}).get('connectedStage', {})
    held = {r['prop'] for r in plan.get('initialOwnership', ())}
    static = {key: obj for key, obj in objects.items() if key not in held}
    distance = min(4., .72 * (end - start))

    alternatives = []
    if path:
        yaw = path['yaw']
        size = path['size']
        axis = int(size[1] > size[0])
        local = {ident: _scene_rotate_xy([a-b for a,b in zip(origin,path['position'])], -yaw)
                 for ident, origin in origins.items()}
        longitudinal = [p[axis] for p in local.values()]
        limit = size[axis] / 2 - .28
        center = (min(longitudinal) + max(longitudinal)) / 2
        heading = 1. if center <= 0 else -1.
        if template and (template.get('motion') or {}).get('evidence'):
            delta = [a-b for a,b in zip(template['position'], origins[template['subject']])]
            authored = _scene_rotate_xy(delta,-yaw)[axis]
            if abs(authored) > .15:
                heading = math.copysign(1., authored)
        available = limit - max(heading*x for x in longitudinal)
        advance = min(distance, available) * heading
        if abs(advance) < .15 or available < .15:
            return None
        lateral = [p[1-axis] for p in local.values()]
        cross = max(.12, size[1-axis] / 2 - .28)
        shift = -max(lateral)-cross if max(lateral) < -cross else cross-min(lateral) if min(lateral)>cross else 0.
        goals = {}
        for ident,p in local.items():
            p[axis] += advance
            p[1-axis] = max(-cross, min(cross, p[1-axis] + shift))
            delta = _scene_rotate_xy(p, yaw)
            goals[ident] = [path['position'][0]+delta[0], path['position'][1]+delta[1], origins[ident][2]]
        if _ABREAST.search(clause):
            spacing = max(.56, max(actors[key]['size'][0]*.56 for key in members))
            columns = min(len(members), 1+int(2*cross/spacing))
            if columns > 1:
                order = sorted(members,key=lambda key:heading*local[key][axis],reverse=True)
                front = max(heading*local[key][axis] for key in members)
                formation = {}
                alternatives.append(formation)
                for i,key in enumerate(order):
                    rank, lane = divmod(i,columns)
                    row_size = min(columns,len(members)-rank*columns)
                    offset = [0.,0.,0.]
                    offset[axis] = heading*(front-rank*spacing*1.5)
                    offset[1-axis] = (lane-(row_size-1)/2)*spacing
                    delta = _scene_rotate_xy(offset,yaw)
                    formation[key] = [path['position'][0]+delta[0],path['position'][1]+delta[1],origins[key][2]]
        alternatives.append(goals)
    else:
        reference = template['subject'] if template else members[0]
        origin = origins[reference]
        approach = destination is not None and destination['kind'] == 'prop'
        endpoint = destination['position'] if approach else template['position'] if template else origin
        delta = [endpoint[i]-origin[i] for i in range(2)]
        length = math.hypot(*delta)
        if length < .25 and not approach:
            yaw = math.radians(actors[reference]['yaw'])
            delta = [-math.sin(yaw),math.cos(yaw)]
            length = 1.
            advance = distance
        else:
            advance = min(distance,max(0.,length-(.65 if approach else 0.)))
        if advance < .15:
            return None
        shift = [value * advance / length for value in delta]
        authored = (template or {}).get('motion') or {}
        angles = (0,) if approach or authored.get('evidence') else (0,45,-45,90,-90)
        for adjustment in angles:
            x,y,_ = _scene_rotate_xy([*shift,0],adjustment)
            alternatives.append({ident:[origin[0]+x,origin[1]+y,origin[2]] for ident,origin in origins.items()})

    for destinations in alternatives:
        if any(math.dist(a,b)<.36 for a,b in combinations(destinations.values(),2)):
            continue
        routes = {}
        for ident in members:
            origin, goal = origins[ident], destinations[ident]
            if not _room_can_fit(layout, goal) or math.dist(origin, goal) < .15:
                break
            try:
                routes[ident] = _obstacle_route([origin, goal], actors[ident], path or destination or actors[ident],
                                               static, 'group')
            except ValueError:
                break
        if len(routes) != len(members):
            continue
        tracks = []
        for ident, points in routes.items():
            prior = next((t for t in existing if t['subject']==ident),None)
            track = {'subject':ident,'action':prior['action'] if prior else 'walk',
                     'target':path['id'] if path else None,'channel':'movement','start':start,'end':end,
                     'position':points[-1],'yaw':face_camera_yaw(points[0],points[1],actors[ident]['yaw']),
                     'motion':{'reference':'absolute','mode':'linear','distance':None,'evidence':clause}}
            if len(points)>2:
                track['motionPath'] = points[1:-1]
            tracks.append(track)
        if any(t.get('motionPath') for t in tracks) or len(alternatives)>1:
            # Independent detours can otherwise put two roots on the same corner.
            # Sampling a member can follow an attachment to a nonmember.
            trial_tracks = [t for t in plan['tracks'] if t['subject'] not in origins] + tracks
            trial = {**plan, 'tracks': sorted(trial_tracks, key=lambda t: t['start']),
                     'subjects': [{**row, 'position': origins[row['id']]} if row['id'] in origins else row
                                  for row in plan['subjects']]}
            sampled = ([sample_track(trial,key,start+(end-start)*i/20)['position'] for key in members]
                       for i in range(21))
            if any(math.dist(a,b)<.42 for frame in sampled for a,b in combinations(frame,2)):
                continue
        return tracks
    return None


def _staged_ranks(plan, actors, scoped, members, start, end, clause, ranks, source):
    """Lay out two source-authorized walking rows on a clear strip of the existing path."""
    from ..scene.scene_relations import source_has_coordinates

    objects = {row['id']:row for row in plan['subjects']}
    paths = [row for row in objects.values() if scene_prop_key(row) in _PATH_TYPES]
    named = [row for row in paths if _mentions_entity(clause,row)]
    path = named[0] if len(named)==1 else paths[0] if len(paths)==1 else None
    if not path or any(actors[key].get('geometryLocked') or
                       source_has_coordinates(source,actors[key]['position'],source) for key in members):
        return None
    context = plan.get('spatialContext') or {}
    if any(t['subject'] in members and t['start']<start and t['action']!='idle'
           and action_channel(t['action'],t.get('bodyPart')) in ('movement','posture') for t in plan['tracks']):
        return None
    if any(row.get('subject') in members and row.get('kind') in ('inside','on','supported_by','rides_with','attached_to')
           for row in context.get('relations', ())) or any(t.get('passage') or t.get('flowOwned') for t in scoped):
        return None

    yaw = path['yaw']
    axis = int(path['size'][1]>path['size'][0])
    lateral = 1-axis
    local = {key:_scene_rotate_xy([a-b for a,b in zip(actors[key]['position'],path['position'])],-yaw)
             for key in members}
    forward = 1 if sum(point[axis] for point in local.values())<=0 else -1
    spacing = max(.56,max(actors[key]['size'][0]*.56 for key in members))
    gap = spacing*4.25
    limit = path['size'][axis]/2-.30
    if (max(ranks)-1)*spacing > path['size'][lateral]-.56 or 2*limit<=gap+.75:
        return None
    # Preserve the existing conversation pairing when it identifies the leading row.
    vocal = {key for t in scoped if t['action'] in ('speak','laugh')
             for key in (t['subject'],t.get('target')) if key in members}
    order = sorted(members,key=lambda key:(-forward*local[key][axis],local[key][lateral],key))
    leading = [key for key in order if key in vocal] if len(vocal)==ranks[0] else order[:ranks[0]]
    trailing = [key for key in order if key not in leading]
    held = {r['prop'] for r in plan.get('initialOwnership', ())}
    static = {key:row for key,row in objects.items() if key not in held}
    layout = context.get('connectedStage') or {}
    offsets = [-limit+(2*limit-gap-.75)*i/24 for i in range(25)]
    offsets.sort(key=lambda value:abs(value-min(forward*p[axis] for p in local.values())))
    for rear in offsets:
        travel = min(.72*(end-start),limit-rear-gap)
        if travel < min(.55*(end-start),2.):
            continue
        positions, goals = {}, {}
        for rank,group in ((1,leading),(0,trailing)):
            for lane,key in enumerate(sorted(group,key=lambda ident:local[ident][lateral])):
                point = [0.,0.,0.]
                point[axis] = forward*(rear+rank*gap)
                point[lateral] = (lane-(len(group)-1)/2)*spacing
                destination = point[:]
                destination[axis] += forward*travel
                a,b = (_scene_rotate_xy(v,yaw) for v in (point,destination))
                positions[key] = [path['position'][0]+a[0],path['position'][1]+a[1],actors[key]['position'][2]]
                goals[key] = [path['position'][0]+b[0],path['position'][1]+b[1],actors[key]['position'][2]]
        if not all(_room_can_fit(layout,point) for point in (*positions.values(),*goals.values())):
            continue
        try:
            routes = [_obstacle_route([positions[key],goals[key]],actors[key],path,static,'group') for key in members]
        except ValueError:
            continue
        if any(len(route)!=2 for route in routes):
            continue
        tracks = [{'subject':key,'target':path['id'],'action':'walk','channel':'movement','start':start,'end':end,
                   'position':goals[key],'yaw':face_camera_yaw(positions[key],goals[key],actors[key]['yaw']),
                   'motion':{'reference':'absolute','mode':'linear','distance':None,'evidence':clause}}
                  for key in members]
        return tracks,positions,{'front':leading,'rear':trailing,'longitudinalGap':gap}
    return None


def resolve_group_actions(plan, source, direction):
    actors = {s['id']:s for s in plan['subjects'] if s['kind']=='human'}
    tracks, scenes = plan['tracks'], plan['scenes']
    changes, issues = [], []
    for card, shots, members, action, clause, camera_lines, ranks in _cue_rows(plan, actors, source, direction):
        start, end = shots[0]['start'], shots[-1]['end']
        scoped = [t for t in tracks if t.get('sourceCard')==card and t['subject'] in members]
        if action == 'walk':
            staged = _staged_ranks(plan,actors,scoped,members,start,end,clause,ranks,source) if ranks else None
            candidates = staged[0] if staged else _group_paths(plan, actors, scoped, members, start, end, clause)
            if ranks and not staged:
                issues.append({'kind':'ensemble_formation_unresolved','sourceCard':card,'sourceQuote':clause,
                               'subjects':members,'requestedRanks':ranks,'completionTarget':'final_video_model'})
            if candidates is None:
                issues.append({'kind':'ensemble_route_unresolved','sourceCard':card,'sourceQuote':clause,
                               'subjects':members,'completionTarget':'final_video_model'})
                continue
            if candidates and candidates[0] in scoped:
                changes.append({'sourceCard':card,'action':'travel','subjects':members,
                                'destinations':{t['subject']:t['position'] for t in candidates}})
            elif candidates:
                movement = [t for t in scoped if action_channel(t['action'])=='movement' and t['action']!='turn']
                if len(tracks)-len(movement)+len(candidates)>SCENE_SCHEMA['properties']['tracks']['maxItems']:
                    issues.append({'kind':'ensemble_track_limit','sourceCard':card,'subjects':members,
                                   'sourceQuote':clause,'completionTarget':'final_video_model'})
                    continue
                tracks[:] = [t for t in tracks if t not in movement]
                if staged:
                    for key,position in staged[1].items():
                        actors[key]['position'] = position[:]
                    for t in tracks:
                        if t['subject'] in staged[1] and t['start']<=start and action_channel(t['action'])!='movement':
                            t['position'] = staged[1][t['subject']][:]
                for t in candidates:
                    t.update(sourceCard=card, sourceBeat=shots[0].get('sourceBeat', card))
                tracks.extend(candidates)
                changes.append({'sourceCard':card,'action':'travel','subjects':members,
                                'destinations':{t['subject']:t['position'] for t in candidates},
                                **({'formation':staged[2]} if staged else {})})
        elif action == 'sit':
            seats = [s for s in plan['subjects'] if scene_prop_key(s) in _SEATING and _mentions_entity(clause,s)]
            if len(seats)!=1:
                continue
            support = seats[0]
            for ident in members:
                if any(t['subject']==ident and action_channel(t['action'])=='posture' for t in scoped):
                    continue
                if len(tracks) >= SCENE_SCHEMA['properties']['tracks']['maxItems']:
                    break
                tracks.append({'subject':ident,'action':'sit','target':support['id'],'channel':'posture',
                               'position':support['position'][:],'yaw':support['yaw'],'start':start,'end':end,
                               'sourceCard':card,'sourceBeat':shots[0].get('sourceBeat',card)})
        elif action == 'bow':
            channel = action_channel(action)
            for ident in members:
                if any(t['subject']==ident and action_channel(t['action'])==channel for t in scoped):
                    continue
                if len(tracks) >= SCENE_SCHEMA['properties']['tracks']['maxItems']:
                    break
                pose = sample_track(plan,ident,start)
                tracks.append({'subject':ident,'action':'bow','target':None,'channel':channel,
                               'position':pose['position'],'yaw':pose['yaw'],'bowAngle':20,
                               'start':start,'end':end,'sourceCard':card,'sourceBeat':shots[0].get('sourceBeat',card)})
        else:
            hands = {ident: {r['hand'] for r in plan.get('initialOwnership', ()) if r['owner']==ident}
                     for ident in members}
            for ident in members:
                if any(t['subject']==ident and action_channel(t['action'])=='gesture' for t in scoped):
                    continue
                free = next((hand for hand in ('right','left') if hand not in hands[ident]
                             and 'both' not in hands[ident]),None)
                if len(tracks)>=SCENE_SCHEMA['properties']['tracks']['maxItems'] or free is None:
                    continue
                pose = sample_track(plan,ident,start)
                tracks.append({'subject':ident,'action':'wave','target':None,'channel':'gesture','hand':free,
                               'position':pose['position'],'yaw':pose['yaw'],'start':start,'end':end,
                               'sourceCard':card,'sourceBeat':shots[0].get('sourceBeat',card)})
                changes.append({'sourceCard':card,'action':'wave','subject':ident})
        for shot in shots:
            camera = shot['camera']
            if not any(_SINGULAR.search(line) for line in camera_lines) and (
                    len(camera['focus'])>1 or any(_neutral_cast_count(line)==len(members) for line in camera_lines)):
                camera['focus'] = list(members)
        tracks.sort(key=lambda t:(t['start'],t['subject'],t['channel'] if 'channel' in t else ''))
    return changes, issues


def resolve_shared_seating(plan):
    subjects = {s['id']:s for s in plan['subjects']}
    clusters = {}
    for track in plan['tracks']:
        support = subjects.get(track.get('target'), {})
        if track['action']=='sit' and scene_prop_key(support) in _SEATING:
            clusters.setdefault((support['id'], track.get('sourceCard', track['start'])), []).append(track)
    changes = []
    for (ident, card), tracks in clusters.items():
        if len({t['subject'] for t in tracks}) < 2:
            continue
        support = subjects[ident]
        if any(subjects[t['subject']].get('geometryLocked') for t in tracks):
            continue
        start, end = min(t['start'] for t in tracks), max(t['end'] for t in tracks)
        if any(t['start'] > start+.08 or t['end'] < end-.08 for t in tracks):
            continue
        angle = support['yaw']
        cx, cy, _ = support['position']
        origins = {t['subject']:sample_track(plan,t['subject'],start)['position'] for t in tracks}
        def local_x(point):
            return _scene_rotate_xy([point[0]-cx,point[1]-cy,0],-angle)[0]
        tracks.sort(key=lambda t: (local_x(origins[t['subject']]),t['subject']))
        low, high = scene_support_bounds(support)
        left, right = low[0]*support['size'][0], high[0]*support['size'][0]
        # Rig size is a scale; the shoulder envelope is about half a meter.
        spacing = max(.5, max(subjects[t['subject']]['size'][0]*.56 for t in tracks))
        capacity = min(len(tracks), max(1, math.floor((right-left)/spacing)))
        if scene_prop_key(support) in {'chair','swivel_chair'}:
            capacity = 1
        first_seat = (len(tracks)-capacity)//2
        center_x = (left+right)/2
        seat_height = support['position'][2]+high[2]*support['size'][2]
        assignments = []
        for i,track in enumerate(tracks):
            actor = subjects[track['subject']]
            offset = (i-first_seat-(capacity-1)/2)*spacing
            seated = first_seat <= i < first_seat+capacity
            x,y,_ = _scene_rotate_xy([offset+center_x,0,0],angle)
            if seated:
                xy = scene_seat_xy(support,[cx+x,cy+y],shared=True)
                z = max(0.,seat_height-.51*actor['size'][2])
            else:
                if i < first_seat:
                    x = left-spacing*(first_seat-i-.4)
                else:
                    x = right+spacing*(i-first_seat-capacity+.6)
                x,y,_ = _scene_rotate_xy([x,support['size'][1]*.5,0],angle)
                xy,z = [cx+x,cy+y],0.
            if not _room_can_fit(plan.get('spatialContext',{}).get('connectedStage',{}),xy):
                assignments = []
                break
            assignments.append((track,[*xy,z],seated))
        if not assignments:
            continue
        # Approach on a movement track; hold the resulting posture through the remainder.
        for track,goal,seated in assignments:
            origin = origins[track['subject']]
            track.update(position=goal,yaw=angle,target=ident if seated else None)
            arrival = min(start+(end-start)*.45,start+math.dist(origin[:2],goal[:2])/1.4)
            already_moving = any(row['subject']==track['subject'] and row['action'] in _LOCOMOTION
                                 and row['start']<arrival and row['end']>start for row in plan['tracks'])
            if track.get('initialPosture') and start == 0:
                subjects[track['subject']].update(position=goal[:],yaw=angle)
            elif arrival>start+.15 and not already_moving and len(plan['tracks'])<SCENE_SCHEMA['properties']['tracks']['maxItems']:
                plan['tracks'].append({'subject':track['subject'],'action':'walk','target':None,
                                       'start':start,'end':arrival,'position':[*goal[:2],origin[2]],
                                       'yaw':face_camera_yaw(origin,goal,angle),'channel':'movement',
                                       'sourceCard':track.get('sourceCard',0),'sourceBeat':track.get('sourceBeat',0)})
                track['start'] = arrival
            changes.append({'sourceCard':card,'subject':track['subject'],'support':ident,'capacity':capacity,
                            'position':goal,'placement':'seat' if seated else 'adjacent_floor'})
    plan['tracks'].sort(key=lambda t:(t['start'],t['subject'],t.get('channel','')))
    return changes


def preserve_group_camera(plan, source, group_changes, seating):
    cards = source_scene_sections(source)
    travel = {row['sourceCard']: row for row in group_changes if row['action']=='travel'}
    seats = {row['sourceCard'] for row in seating}
    shots = plan['scenes']
    for index,shot in enumerate(shots[:]):
        card = shot.get('sourceCard',index)
        if not 0 <= card < len(cards):
            continue
        lines = ' '.join(_camera_source_lines(cards[card]['text']))
        camera = shot['camera']
        if card in travel and not _SINGULAR.search(lines) and re.search(r'트래킹|추적|tracking|follow',lines,re.I):
            camera.update(movement='track',focus=travel[card]['subjects'])
            if re.search(r'로우\s*앵글|낮은\s*각도|low[- ]angle',lines,re.I):
                camera.update(elevation=-7,framing='full')
            policy = camera.setdefault('directionPolicy',{})
            offset, view = None, None
            if re.search(r'측후방|후방|뒤에서|rear|from behind',lines,re.I):
                offset, view = (145 if '측후방' in lines else 180), 'back'
            elif re.search(r'측면|옆에서|side view|from the side|profile',lines,re.I):
                offset, view = 90, 'side'
            elif re.search(r'정면|전방|front',lines,re.I):
                offset, view = 0, 'front'
            if travel[card].get('formation'):
                if offset is None:
                    offset, view = 60, 'any'
                if index and shots[index-1].get('sourceCard',index-1)!=card and not _CONTINUOUS.search(source):
                    camera['transition'] = 'cut'
            if offset is not None:
                headings = [t['yaw'] for t in plan['tracks'] if t.get('sourceCard')==card
                            and t['subject'] in travel[card]['subjects'] and t['action'] in _LOCOMOTION]
                azimuth = (offset-(headings[0] if headings else 0)+180)%360-180
                camera.update(azimuth=azimuth,end_azimuth=azimuth)
                policy.update(reference='world',view=view)
        if (card in seats and len([s for n,s in enumerate(shots) if s.get('sourceCard',n)==card]) == 1
                and re.search(r'클로즈업|close[- ]up',lines,re.I) and re.search(r'미디엄|medium',lines,re.I)
                and re.search(r'교차|번갈아|alternat',lines,re.I)):
            cut = deepcopy(shot)
            midpoint = shot['start']+(shot['end']-shot['start'])*.62
            shot['end'],cut['start'] = midpoint,midpoint
            camera.update(framing='medium')
            cut['camera'].update(framing='close',transition='cut')
            shots.insert(shots.index(shot)+1,cut)
