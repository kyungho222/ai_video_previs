"""Server-owned relationship and timing execution; never requests another model."""
from copy import deepcopy
import math,re
from .resources.scene_props import scene_prop_key,scene_anchor_definitions,scene_local_prop_parts,CATALOG
from .resources.scene_motion import sample_track,_scene_rotate_xy,face_camera_yaw
from .scene_contract import action_channel


def _mentions_entity(text,subject):
    terms=[subject['id'],subject['label']]
    key=scene_prop_key(subject.get('label'))
    if key:terms+=list(CATALOG[key][0])
    if subject['kind']=='quadruped':terms+=['반려견','강아지','동물','dog','pet']
    if subject['kind']=='human':
        from .asset_object_bindings import bilingual_person_names
        numbered = re.fullmatch(r'([가-힣]{2,})\s*(\d+)', subject['label'])
        if numbered and re.search(r'(?<![\w])' + re.escape(numbered[1]) + r'\s*'
                + re.escape(numbered[2]) + r'(?:의|은|는|이|가|을|를|과|와|에게)?(?![\w])', text):
            return True
        for name in bilingual_person_names(subject['label']):
            if re.search(r'(?<![A-Za-z0-9_가-힣])'+re.escape(name)
                         +r'(?:의|은|는|이|가|을|를|과|와|에게)?(?![A-Za-z0-9_가-힣])',text,re.I):
                return True
        label=subject['label'].lower()
        if re.search(r'(?<![a-z])(?:woman|female)(?![a-z])',label):terms+=['여자','여성']
        elif re.search(r'(?<![a-z])(?:man|male)(?![a-z])',label):terms+=['남자','남성']
    return any(re.search(r'(?<![A-Za-z0-9_])'+re.escape(term)+r'(?![A-Za-z0-9_])',text,re.I) for term in terms if term)


def _authored_seat_links(design,relations,objects,duration):
    """Convert explicit sit/stand windows to ordinary attachment intervals."""
    seats={}
    for row in relations:
        a,b=objects.get(row.get('subject')),objects.get(row.get('target'))
        if (a and b and a['kind']=='human' and b['kind']=='prop' and row.get('kind') in ('inside','rides_with')
                and scene_anchor_definitions(b).get('seat') is not None):
            seats.setdefault(a['id'],set()).add(b['id'])
    links=[]
    consumed=set()
    for actor,parents in seats.items():
        actions=sorted((row for row in design['tracks'] if row['subject']==actor
                        and row['action'] in ('sit','stand_up') and row.get('target') in parents),
                       key=lambda row:row['start'])
        if not actions:
            continue
        initial=(objects[actor].get('initialState') or {}).get('posture')=='sitting'
        active=(actions[0]['target'],0.) if initial and actions[0]['action']=='stand_up' else None
        intervals=[]
        for action in actions:
            target=action['target']
            if action['action']=='sit' and active is None:
                active=(target,action['start'] if action.get('initialPosture') else action['end'])
            elif action['action']=='stand_up' and active and active[0]==target:
                intervals.append((*active,action['start']))
                active=None
        if active:
            intervals.append((*active,duration))
        consumed.update((actor,row['target']) for row in actions)
        for parent,start,end in intervals:
            if end<=start:
                continue
            child,fixture=objects[actor],objects[parent]
            seat=scene_anchor_definitions(fixture)['seat']
            offset=[axis*scale for axis,scale in zip(seat,fixture['size'])]
            offset[2]-=.51*child['size'][2]
            links.append({'subject':actor,'parent':parent,'offset':offset,'yawOffset':0.,
                          'start':start,'end':end,'anchor':'seat'})
    return links,consumed


def prepare_execution_links(design,*,relations,request,duration,authored_direction=False):
    result=deepcopy(design);report={'changes':[],'issues':[],'aiCalls':0}
    from .scene_relations import prepare_initial_ownership
    result,relations,ownership=prepare_initial_ownership(result,relations,request)
    report['changes'].extend(ownership['changes'])
    report['issues'].extend(ownership['warnings'])
    if 'executionLinks' in result:
        links=result['executionLinks'];old=links.get('duration')
        if old and old!=duration:
            for key in ('attachments','contacts','requirements'):
                for row in links[key]:
                    row['start']*=duration/old;row['end']*=duration/old
            links['duration']=duration
            report['changes'].append({'field':'executionLinks.duration','before':old,'after':duration,'reason':'execution_link_retiming'})
        result,refresh=refresh_execution_links(result);report['changes'].extend(refresh['changes'])
        return result,report
    normalize_object_sizes(result,request,report['changes'])
    objects={s['id']:s for s in result['subjects']}
    links={'attachments':[],'contacts':[],'requirements':[],'duration':duration};result['executionLinks']=links
    sections=re.split(r'(?:장면|scene)\s*\d+[^\n]*\n',request,flags=re.I)[1:]
    candidates=[]
    handled=set()
    if authored_direction:
        authored,handled=_authored_seat_links(result,relations,objects,duration)
        links['attachments'].extend(authored)
        if authored:
            report['changes'].extend({'subject':link['subject'],'target':link['parent'],
                                      'reason':'authored_seat_interval','start':link['start'],'end':link['end']}
                                     for link in authored)
    for relation in relations:
        a,b=objects.get(relation.get('subject')),objects.get(relation.get('target'))
        if not a or not b or (a['id'],b['id']) in handled:continue
        kind=relation.get('kind');kind='attached_to' if kind=='moves_with' else kind;anchors=scene_anchor_definitions(b)
        seated=(a.get('initialState') or {}).get('posture')=='sitting'
        evidence=relation.get('evidence','')
        clauses=[line for line in request.splitlines() if _mentions_entity(line,a)]
        if evidence and evidence in request:clauses.append(evidence)
        seat_evidence=any(re.search(r'운전석|탑승|승객|운전자|driver|passenger|aboard|sit[^.\n]*inside',line,re.I) for line in clauses)
        if kind=='supported_by' and (authored_direction or not(seated and seat_evidence and anchors.get('seat'))):continue
        if kind not in ('inside','attached_to','rides_with','supported_by'):continue
        candidates.append((a,b,kind,seated,anchors))
    parents={};invalid=False
    for a,b,kind,seated,anchors in candidates:
        if a['id'] in parents and parents[a['id']]!=b['id']:
            report['issues'].append({'kind':'conflicting_parents','subject':a['id']});invalid=True
        parents[a['id']]=b['id']
    for child in parents:
        chain=set();node=child
        while node in parents:
            if node in chain:
                report['issues'].append({'kind':'attachment_cycle','subject':child});invalid=True;break
            chain.add(node);node=parents[node]
    if invalid:
        links['requirements']=[{'kind':'unsupported_'+i['kind'],'subject':i['subject'],'target':None,'start':0,'end':duration} for i in report['issues']]
        return result,report
    seats=set()
    for a,b,kind,seated,anchors in candidates:
        if seated and b['id'] in seats:
            report['issues'].append({'kind':'seat_anchor_conflict','subject':a['id'],'target':b['id']});continue
        if kind in ('inside','supported_by','rides_with') and not anchors.get('seat'):
            report['issues'].append({'kind':'anchor_unavailable','subject':a['id'],'target':b['id'],'anchor':'seat'});continue
        initial_yaw=b['yaw'];offset=_scene_rotate_xy([x-y for x,y in zip(a['position'],b['position'])],-initial_yaw)
        if seated and anchors.get('seat'):
            seats.add(b['id'])
            offset=[x*y for x,y in zip(anchors['seat'],b['size'])];offset[2]-=.51*a['size'][2]
            if offset[2]<0 and a.get('sizeMode') is None and max(a['size'])==min(a['size']) and not re.search(r'(?:키|height)\s*[:=]?\s*\d|배율|\d\s*배로|scale|giant|거인',request,re.I):
                # A legacy generated scalar may be height rather than scale. Resolve only
                # when the explicit seated enclosure rules out the original interpretation.
                height=a['size'][2];candidate=height/1.94;seat=anchors['seat'][2]*b['size'][2]
                parts=scene_local_prop_parts(b)
                top=max((p[1][2]+p[2][2]/2 for p in parts),default=0)*b['size'][2]
                if 1.3<=height<=2.5 and seat>=.51*candidate and top-seat>=1.01*candidate:
                    before=a['size'][:];a['size']=[candidate]*3;a['sizeMode']='scale';offset[2]=seat-.51*candidate
                    report['changes'].append({'subject':a['id'],'field':'size','before':before,'after':a['size'][:],'reason':'seated_enclosure_resolves_legacy_height','evidence':request})
            if offset[2]<0:
                report['issues'].append({'kind':'seat_size_unsupported','subject':a['id'],'target':b['id']});continue
            before=a['position'][:];a['position']=[x+y for x,y in zip(b['position'],_scene_rotate_xy(offset,initial_yaw))];a['yaw']=initial_yaw
            report['changes'].append({'subject':a['id'],'field':'position','before':before,'after':a['position'][:],'reason':'parent_seat_anchor'})
        link={'subject':a['id'],'parent':b['id'],'offset':offset,'yawOffset':a['yaw']-b['yaw'],'start':0,'end':duration}
        if seated and anchors.get('seat'):link['anchor']='seat'
        if scene_prop_key(b.get('label'))=='car' and a['kind']=='human':
            actor_tracks=[track for track in result['tracks'] if track['subject']==a['id']]
            entries=[track for track in actor_tracks if track['action']=='sit'
                     and track.get('target')==b['id']]
            exits=[track for track in actor_tracks if track['action']=='stand_up'
                   and track.get('target')==b['id']]
            if len(entries)<=1 and len(exits)<=1 and (entries or seated and exits):
                if entries and not seated:
                    entry=entries[0]
                    parent_pose=sample_track(result,b['id'],entry['end'])
                    offset=[axis*scale for axis,scale in zip(anchors['seat'],b['size'])]
                    offset[2]=max(0.,offset[2]-.51*a['size'][2])
                    entry['position']=[x+y for x,y in zip(parent_pose['position'],
                                   _scene_rotate_xy(offset,parent_pose['yaw']))]
                    entry['yaw']=parent_pose['yaw']
                    link.update(start=entry['end'],offset=offset,yawOffset=0.,anchor='seat')
                if exits and exits[0]['start']>link['start']:
                    link['end']=exits[0]['start']
                report['changes'].append({'subject':a['id'],'field':'attachmentInterval',
                    'after':[link['start'],link['end']],'reason':'authored_vehicle_seat_timeline'})
        if link['end']>link['start'] and link not in links['attachments']:
            links['attachments'].append(link)
        windows=() if authored_direction else _contact_windows(request,a,b,result['scenes'],duration)
        for begin,finish in windows:
            for hand in ('left','right'):
                key=hand+'_contact'
                if key in anchors:links['contacts'].append({'subject':a['id'],'target':b['id'],'hand':hand,'anchor':key,'start':begin,'end':finish,'tolerance':.08})
                else:report['issues'].append({'kind':'anchor_unavailable','subject':a['id'],'target':b['id'],'anchor':key})
        for shot in result['scenes']:
            section=sections[shot.get('sourceBeat',-1)] if sections and 0<=shot.get('sourceBeat',-1)<len(sections) else request
            if shot['camera']['focus']==[a['id']] and re.search(r'내부|inside|interior',section,re.I):
                if 'camera' in anchors:shot['camera']['interior']={'parent':b['id'],'anchor':'camera'}
                else:report['issues'].append({'kind':'anchor_unavailable','subject':a['id'],'target':b['id'],'anchor':'camera'})
    for track in result['tracks']:
        actor=objects[track['subject']]
        if track.get('tracking')=='once' and track.get('target') in objects and any(_mentions_entity(line,actor) and re.search(r'계속.*바라|continuously.*look|keep.*looking',line,re.I) for line in request.splitlines()):
            before=deepcopy(track);track['tracking']='continuous'
            report['changes'].append({'subject':actor['id'],'before':before,'after':deepcopy(track),'reason':'source_continuous_gaze'})
    # Keep source-backed motion spanning cuts; use original section boundaries.
    sections=re.split(r'(?:장면|scene)\s*\d+[^\n]*\n',request,flags=re.I)[1:]
    tracks=result['tracks']
    for beat,section in enumerate(sections):
        for actor in objects.values():
            if actor['kind']=='quadruped' and any(_mentions_entity(line,actor) and re.search(r'꼬리.*흔|wag.*tail',line,re.I) for line in section.splitlines()):
                shot=next((s for s in result['scenes'] if s.get('sourceBeat')==beat),None)
                if shot:links['requirements'].append({'kind':'tail_wag','subject':actor['id'],'target':None,'start':shot['start'],'end':shot['end']})
    for track in list(tracks):
        if track['action'] not in ('move','walk','run','fly'):continue
        actor=objects[track['subject']];beat=track.get('sourceBeat');before=deepcopy(track)
        if isinstance(beat,int) and beat+1<len(sections):
            next_shot=next((s for s in result['scenes'] if s.get('sourceBeat')==beat+1),None)
            continued=any(_mentions_entity(line,actor) and re.search(r'계속.*(?:이동|전진)|continue.*(?:mov|driv)|maintain.*course',line,re.I) for line in sections[beat+1].splitlines())
            if next_shot and continued and not any(t is not track and t['subject']==track['subject'] and t.get('channel',action_channel(t['action'])) in ('movement','posture') and t['start']<next_shot['end'] and t['end']>track['end'] and t['action']!='idle' for t in tracks):
                track['end']=next_shot['end']
                for idle in list(tracks):
                    if idle is track or idle['subject']!=track['subject'] or idle['action']!='idle' or idle.get('channel')!='movement':continue
                    if idle['start']<track['end'] and idle['end']>before['end']:
                        old_idle=deepcopy(idle)
                        if idle['end']<=track['end']:tracks.remove(idle)
                        else:idle['start']=track['end']
                        report['changes'].append({'subject':idle['subject'],'before':old_idle,'after':deepcopy(idle) if idle in tracks else None,'reason':'source_continuation_supersedes_idle'})
        own=sections[beat] if isinstance(beat,int) and beat<len(sections) else ''
        stop=any(_mentions_entity(line,actor) and re.search(r'(?:뒤|후|then|after).*(?:멈|정지|stop)',line,re.I) for line in own.splitlines())
        if stop and not (track.get('target') and (track.get('motion') or {}).get('reference')=='target'):
            origin=sample_track(result,track['subject'],track['start'])['position'];distance=math.dist(origin,track['position']);end=track['end'];span=end-track['start']
            speed=2.4 if track['action']=='run' else .9
            moving=min(span*.8,max(1/24,distance/speed))
            if span-moving>=1/24:
                track['end']=track['start']+moving
                tracks.append({**track,'action':'idle','start':track['end'],'end':end})
                links['requirements'].append({'kind':'stop','subject':track['subject'],'target':None,'start':track['end'],'end':end})
        if before!=track:report['changes'].append({'subject':track['subject'],'before':before,'after':deepcopy(track),'reason':'source_backed_timeline_preservation'})
    if any(c.get('reason')=='source_backed_timeline_preservation' for c in report['changes']):
        tracks.sort(key=lambda t:(t['start'],t.get('channel',''),t['subject']))
    links['requirements'] += [{'kind':'contact','subject':c['subject'],'target':c['target'],'start':c['start'],'end':c['end']} for c in links['contacts']]
    first_shot=result['scenes'][0]
    if sections and re.search(r'준비|자료.*검토|prepare|review.*documents',sections[0],re.I) and not re.search(r'동시에|simultaneously',sections[0],re.I):
        for actor in objects.values():
            if actor['kind']=='human':links['requirements'].append({'kind':'preparation','subject':actor['id'],'target':None,'start':first_shot['start'],'end':first_shot['end']})
    for track in tracks:
        beat=track.get('sourceBeat');actor=objects[track['subject']]
        if track['action']=='idle' and isinstance(beat,int) and beat<len(sections) and any(_mentions_entity(line,actor) and re.search(r'멈|정차|stop',line,re.I) for line in sections[beat].splitlines()):
            req={'kind':'stop','subject':actor['id'],'target':None,'start':track['start'],'end':track['end']}
            if req not in links['requirements']:links['requirements'].append(req)
        if track.get('channel',action_channel(track['action']))=='gesture' and track.get('target') in parents and re.search(r'(?:정차|멈춘).*?(?:뒤|후)|after.*stop',request,re.I):
            links['requirements'].append({'kind':'after_stop','subject':track['subject'],'target':parents[track['target']],'start':track['start'],'end':track['end']})
    for actor in objects.values():
        if any(_mentions_entity(line,actor) and re.search(r'바닥|도로|ground|road',line,re.I) and re.search(r'뜨지|통과하지|접지|위에서 이동|not float|grounded',line,re.I) for line in request.splitlines()):
            links['requirements'].append({'kind':'ground','subject':actor['id'],'target':None,'start':0,'end':duration})
    # Required contact survives model relationship/anchor omissions.
    for actor in objects.values():
        if actor['kind']!='human':continue
        contact_requested=any(_mentions_entity(line,actor) and re.search(r'양손|both hands',line,re.I) and re.search(r'잡|접촉|hold|grip|touch',line,re.I) for line in request.splitlines())
        if contact_requested and not any(c['subject']==actor['id'] for c in links['contacts']) and not any(i.get('subject')==actor['id'] for i in report['issues']):
            report['issues'].append({'kind':'contact_target_unresolved','subject':actor['id']})
    for actor in sorted(objects.values(),key=lambda a:a['kind']=='prop'):
        if actor['kind']=='quadruped' and any(_mentions_entity(line,actor) and re.search(r'도로.*진입하지|not enter.*road|stay.*walkway',line,re.I) for line in request.splitlines()):
            report['issues'].append({'kind':'movement_region_unresolved','subject':actor['id']})
        for target in objects.values():
            if target['id']==actor['id']:continue
            if any(_mentions_entity(line,actor) and _mentions_entity(line,target) and re.search(r'충돌하지|no collision|not collide',line,re.I) for line in request.splitlines()):
                if not any(v['kind']=='collision_free' and {v['subject'],v['target']}=={actor['id'],target['id']} for v in links['requirements']):
                    links['requirements'].append({'kind':'collision_free','subject':actor['id'],'target':target['id'],'start':0,'end':duration})
    for attachment in links['attachments']:
        if any(t['subject']==attachment['parent'] and t['action']=='turn' and t.get('target') is not None for t in tracks):
            report['issues'].append({'kind':'target_dependent_parent_heading','subject':attachment['subject'],'target':attachment['parent']})
    for issue in report['issues']:
        links['requirements'].append({'kind':'unsupported_'+issue['kind'],'subject':issue['subject'],'target':issue.get('target'),'start':0,'end':duration})
    report['attachments']=deepcopy(links['attachments'])
    if not any(links[k] for k in ('attachments','contacts','requirements')):result.pop('executionLinks')
    return result,report


def refresh_execution_links(design):
    result=deepcopy(design);objects={s['id']:s for s in result['subjects']};changes=[]
    for link in result.get('executionLinks',{}).get('attachments',[]):
        child,parent=objects[link['subject']],objects[link['parent']]
        if link.get('anchor')=='seat':
            anchor=scene_anchor_definitions(parent).get('seat')
            if anchor:
                link['offset']=[x*y for x,y in zip(anchor,parent['size'])];link['offset'][2]-=.51*child['size'][2]
                if link['start']>0 and scene_prop_key(parent.get('label'))=='car':
                    link['offset'][2]=max(0.,link['offset'][2])
        if link['start']==0:
            expected=sample_track(result,child['id'],0)
            if child['position']!=expected['position']:
                changes.append({'subject':child['id'],'field':'position','before':child['position'][:],'after':expected['position'][:],'reason':'dependent_transform_recalculation'})
                child['position']=expected['position'][:]
    return result,{'changes':changes,'aiCalls':0}


def _detour_routes(origin,destination,low,high):
    """Candidate routes around both sides of an inflated obstacle footprint."""
    from itertools import permutations
    corners=[[x,y,origin[2]] for x in (low[0],high[0]) for y in (low[1],high[1])]
    candidates=[[p] for p in corners]+[list(pair) for pair in permutations(corners,2)]
    return sorted(candidates,key=lambda route:sum(
        math.dist(a,b) for a,b in zip([origin,*route],[*route,destination])))


def enforce_motion_clearance(design,request=''):
    """Resolve walking obstacles and validate explicit collision-free pairs.

    Validate the complete remaining timeline, reserving room for subsequent motion.
    Root origins, camera, timing, independent gestures and unrelated pairs are unchanged.
    """
    import time
    start=time.perf_counter();result=deepcopy(design);changes=[];issues=[]
    doors = {row['id']: row for row in result['subjects'] if row['kind']=='prop' and scene_prop_key(row.get('label'))=='door'}
    crossings = {}
    for track in result['tracks']:
        door = doors.get(track.get('target'))
        evidence = (track.get('motion') or {}).get('evidence')
        if (track['action'] != 'walk' or not door or door.get('geometryLocked')
                or not isinstance(evidence, str) or evidence not in request
                or not re.search(r'열린\s*뒤.{0,45}통과', evidence)
                or door['size'][0] < .78 or any(t.get('subject')==door['id'] and t['action']!='idle' for t in result['tracks'])):
            continue
        openings = [t for t in result['tracks'] if t.get('target')==door['id'] and t['action'] in ('open_door','close_door')
                    and t['start'] < track['end']]
        if len(openings)!=1 or openings[0]['action']!='open_door' or openings[0]['end'] > track['start'] + 1e-6:
            continue
        origin = sample_track(result, track['subject'], track['start'])['position']
        local = _scene_rotate_xy([a-b for a,b in zip(origin,door['position'])], -door['yaw'])
        if abs(local[1]) <= door['size'][1]/2 or abs(local[2]) > .12:
            continue
        actor = next(row for row in result['subjects'] if row['id'] == track['subject'])
        opening = openings[0]
        roots_before = [t for t in result['tracks'] if t['subject'] == actor['id'] and t['action'] in ('move','walk','run','turn')
                        and t['start'] < opening['start']]
        if (opening['subject'] == actor['id'] and not roots_before and not actor.get('geometryLocked')
                and not re.search(r'\[\s*-?\d+[^\]]*,[^\]]*\]|\d+(?:\.\d+)?\s*(?:m\b|cm\b|미터|센티)', request)):
            # Match the catalog handle side and keep the body outside the hinge sweep.
            stance = _scene_rotate_xy([.34 * door['size'][0], math.copysign(.30,local[1]),local[2]], door['yaw'])
            origin = [a+b for a,b in zip(door['position'],stance)]
            before = actor['position']
            actor['position'] = origin
            actor['yaw'] = door['yaw'] + (180 if local[1] > 0 else 0)
            opening.update(position=origin[:], yaw=actor['yaw'])
            changes.append({'subject':actor['id'],'target':door['id'],'before':before,
                            'after':origin,'reason':'stationary_door_handle_stance'})
        offset = _scene_rotate_xy([0, -math.copysign(max(.65,abs(local[1])),local[1]),0], door['yaw'])
        destination = [door['position'][0]+offset[0],door['position'][1]+offset[1],origin[2]]
        stops = [t for t in result['tracks'] if t['subject'] == track['subject'] and t['action'] == 'idle'
                 and abs(t['start'] - track['end']) < 1e-6]
        if len(stops) == 1:
            stop = stops[0]
            desired_end = track['start'] + math.dist(origin, destination) / .85
            new_end = max(track['end'], min(desired_end, stop['end'] - 1/24))
            track['end'] = stop['start'] = new_end
        track['position'] = destination
        track['yaw'] = face_camera_yaw(origin,destination,track['yaw'])
        track['motion'] = {**track['motion'], 'reference':'absolute', 'distance':None}
        crossings[id(track)] = door['id']
        changes.append({'subject':track['subject'],'target':door['id'],'start':track['start'],
                        'after':destination,'reason':'walk_through_previously_opened_door'})
    pairs=[v for v in result.get('executionLinks',{}).get('requirements',[]) if v['kind']=='collision_free']
    detours=[t for t in result['tracks'] if (t.get('motion') or {}).get('mode')=='detour'
             and t['action'] in ('walk','run')]
    from .office_layout import AISLE, OFFICE
    kind_by_id = {row['id']: row['kind'] for row in result['subjects']}
    office_aisle = bool(OFFICE.search(request) and AISLE.search(request))
    walking = [t for t in result['tracks']
               if t['action'] in ('walk','run','move')
               and kind_by_id.get(t['subject']) == 'human'
               and not t.get('motionPath')
               and (t.get('motion') or {}).get('mode') in (None,'approach','slow','backward','sideways')]
    if not pairs and not detours and not walking:
        return result,{'changes':[],'issues':[],'seconds':time.perf_counter()-start,'aiCalls':0}
    objects={s['id']:s for s in result['subjects']};end=max(s['end'] for s in result['scenes'])
    bounds={}
    for ident,actor in objects.items():
        if actor['kind']=='prop':
            parts=scene_local_prop_parts(actor)
            low=[min(p[1][i]-p[2][i]/2 for p in parts)*actor['size'][i] for i in range(3)]
            high=[max(p[1][i]+p[2][i]/2 for p in parts)*actor['size'][i] for i in range(3)]
        else:
            low,high=([-1,-.6,0],[1,.8,1.94]) if actor['kind']=='human' else ([-.4,-.8,0],[.4,.85,1.17])
            low=[v*s for v,s in zip(low,actor['size'])];high=[v*s for v,s in zip(high,actor['size'])]
        bounds[ident]=(low,high)
    def world_box(ident,t):
        from .resources.scene_motion import linked_root_sample
        pose=linked_root_sample(result,ident,t);low,high=bounds[ident]
        if objects[ident]['kind']=='human':
            from .resources.scene_motion import human_pose
            joints=list(human_pose(pose)['joints'].values())+[[0,.18,1.76]]
            low=[(min(v[i] for v in joints)-.10)*objects[ident]['size'][i] for i in range(3)]
            high=[(max(v[i] for v in joints)+.10)*objects[ident]['size'][i] for i in range(3)]
            low[2]=0
        points=[_scene_rotate_xy([x,y,z],pose['yaw']) for x in (low[0],high[0]) for y in (low[1],high[1]) for z in (low[2],high[2])]
        return ([min(p[i] for p in points)+pose['position'][i] for i in range(3)],
                [max(p[i] for p in points)+pose['position'][i] for i in range(3)])
    moving_obstacles = {t['subject'] for t in result['tracks'] if t.get('action') not in (None, 'idle')}
    moving_obstacles.update(link['subject'] for link in result.get('executionLinks',{}).get('attachments',[]))
    for track in [*detours, *walking]:
        automatic = track in walking
        actor=track['subject']
        target=track.get('target')
        candidates=[ident for ident,obj in objects.items() if ident!=actor
                    and (obj['kind']!='prop' or obj['size'][2]>.35)
                    and scene_prop_key(obj.get('label')) not in ('floor','road','stage','terrain','stairs','ramp')]
        if automatic:
            candidates = [key for key in candidates if objects[key]['kind'] == 'prop'
                          and key not in moving_obstacles and key != crossings.get(id(track))]
            if not candidates:
                continue
        elif target not in objects or target==actor or target=='camera':
            issues.append({'kind':'detour_target_unresolved','subject':actor,
                           'requestedDestination':track['position'][:]})
            track.pop('motionPath',None)
            track['position']=sample_track(result,actor,track['start'])['position']
            continue
        if not automatic and target not in candidates:
            candidates.append(target)
        times=[track['start']+i*(track['end']-track['start'])/max(1,round((track['end']-track['start'])*24))
               for i in range(max(1,round((track['end']-track['start'])*24))+1)]
        clearance=.48*objects[actor]['size'][0]
        start_pose=sample_track(result,actor,track['start'])
        start_position=start_pose['position']
        end_position=track['position']
        if automatic and math.dist(start_position[:2], end_position[:2]) < .05:
            continue
        foreign={ident: [world_box(ident,t) for t in times] if ident in moving_obstacles
                 else [world_box(ident,times[0])]*len(times) for ident in candidates}
        # A parked chair has a narrower obstruction at hip height than a full desk
        # or partition. The generic explicit-detour envelope remains unchanged.
        contact_targets = {step['releaseTarget'] for step in result['tracks']
                              if automatic and step['subject'] == actor and step.get('releaseTarget')
                              and step.get('ownership') == 'release'
                              and abs(step['start']-track['end']) <= 1/24}
        contact_targets.update(link['target'] for link in result.get('spatialContext', {}).get('relations', [])
                                  if link.get('kind') == 'supported_by' and link['subject'] in contact_targets)
        contact_targets.update(step['target'] for step in result['tracks']
                               if automatic and step['subject'] == actor and step.get('target')
                               and step['action'] in ('open_door', 'open_drawer')
                               and abs(step['start']-track['end']) <= 1/24)
        margins = {ident: min(clearance, .28) if automatic and
                   (ident in contact_targets or scene_prop_key(objects[ident]['label']) == 'chair')
                   else clearance for ident in candidates}
        def penetration(position, box, margin):
            x,y,z=position;low,high=box
            if low[2] >= z+1.94*objects[actor]['size'][2] or high[2] <= z+.04:
                return 0
            return max(0,min(x-low[0]+margin,high[0]+margin-x,
                             y-low[1]+margin,high[1]+margin-y))

        def blockers():
            hits = set()
            previous = {ident:penetration(start_position,foreign[ident][0],margins[ident])
                        if automatic else 0 for ident in candidates}
            for index,t in enumerate(times):
                state=sample_track(result,actor,t)
                for ident in candidates:
                    depth=penetration(state['position'],foreign[ident][index],margins[ident])
                    # A seated actor may already touch the clearance margin.
                    if depth > previous[ident]+1e-6:
                        hits.add(ident)
                    previous[ident]=min(previous[ident],depth)
            return hits

        track.pop('motionPath',None)
        direct_hits = blockers()
        if not direct_hits:
            continue
        before_detour = deepcopy(track)
        original_motion = track.get('motion')
        # Test a seat-aligned approach before sending adjacent walkers around
        # the same obstacle corner. Keep each actor's lateral offset.
        seats = [row for row in result['tracks'] if row['subject'] == actor and row['action'] == 'sit'
                 and abs(row['start'] - track['end']) < 1e-6 and row.get('target') in objects]
        if (automatic and len(seats) == 1 and original_motion and original_motion.get('distance')
                and original_motion.get('evidence') is None):
            seat = objects[seats[0]['target']]
            local_delta = _scene_rotate_xy([b - a for a, b in zip(start_position, end_position)], -seat['yaw'])
            lane = _scene_rotate_xy([0., local_delta[1], 0.], seat['yaw'])
            waypoint = [start_position[i] + lane[i] for i in range(2)] + [end_position[2]]
            track['motionPath'] = [waypoint]
            if not blockers():
                changes.append({'subject': actor, 'target': seat['id'], 'field': 'motionPath',
                                'after': [waypoint], 'reason': 'seat_aligned_approach_preserves_lane'})
                continue
            track.pop('motionPath')

        blocked_end = automatic and any(
            penetration(end_position,foreign[key][-1],margins[key])>0 for key in direct_hits)
        explicit_coordinate = blocked_end and re.search(
            r'(?:좌표|coordinates?)\s*(?:[:=]\s*)?[\[(]\s*-?\d', request, re.I)
        if blocked_end and not target and not explicit_coordinate and not any(
                (original_motion or {}).get(k) is not None for k in ('distance','evidence','reference')):
            dx,dy=[b-a for a,b in zip(start_position,end_position)][:2]
            for x,y in ((-dy,dx),(dy,-dx),(-dx,-dy)):
                destination=[start_position[0]+x,start_position[1]+y,end_position[2]]
                if (any(abs(value)>50 for value in destination) or any(
                        penetration(destination,foreign[key][-1],margins[key])>0 for key in candidates)):
                    continue
                track['position']=destination
                if not blockers():
                    track['yaw']=face_camera_yaw(start_position,destination,start_pose['yaw'])
                    changes.append({'subject':actor,'field':'position','before':end_position,
                                    'after':destination,'reason':'open_walk_avoids_obstacle',
                                    'obstacles':sorted(direct_hits)})
                    break
            else:
                track['position']=end_position
            if track['position'] != end_position:
                continue
        if automatic:
            track['motion'] = {**(original_motion or {'reference':'absolute','distance':None,'evidence':None}),
                               'mode':'detour'}
        boxes = [box for key in direct_hits for box in foreign[key]] if automatic else foreign[target]
        low=[min(box[0][i] for box in boxes)-clearance-.1 for i in (0,1)]
        high=[max(box[1][i] for box in boxes)+clearance+.1 for i in (0,1)]
        routes = [(end_position, route) for route in _detour_routes(start_position,end_position,low,high)] if not blocked_end else []
        if (blocked_end and not explicit_coordinate and target in objects and original_motion
                and original_motion.get('reference')=='target' and original_motion.get('distance') is None
                and original_motion.get('mode') in (None,'approach','slow')
                and original_motion.get('evidence') and original_motion['evidence'] in request):
            goal = sample_track(result,target,track['end'])['position']
            alternatives = [end_position[:axis]+[side]+end_position[axis+1:]
                            for axis in (0,1) for side in (low[axis],high[axis])]
            for endpoint in sorted(alternatives,key=lambda p:math.dist(p[:2],goal[:2])):
                if (math.dist(endpoint[:2],goal[:2]) >= math.dist(start_position[:2],goal[:2])
                        or any(penetration(endpoint,foreign[key][-1],margins[key])>0 for key in candidates)
                        or math.dist(endpoint[:2],goal[:2]) < max(.2,(objects[actor]['size'][0]+objects[target]['size'][0])*.25+.15)):
                    continue
                routes.extend((endpoint,route) for route in [[],*_detour_routes(start_position,endpoint,low,high)])
        for endpoint,route in routes:
            if any(abs(value)>50 for point in [endpoint,*route] for value in point):
                continue
            track['position']=endpoint
            if route:
                track['motionPath']=route
            else:
                track.pop('motionPath',None)
            if not blockers():
                if automatic and original_motion and original_motion.get('mode')!='detour':
                    changes.append({'subject':actor,'field':'motion.mode','before':original_motion.get('mode'),
                                    'after':'detour','reason':'obstacle_detour_uses_safe_path'})
                if endpoint != end_position:
                    track['yaw']=face_camera_yaw(endpoint,goal,track['yaw'])
                    for hold in result['tracks']:
                        if (hold['subject']==actor and hold['action']=='idle'
                                and hold['start']==track['end'] and hold['position']==end_position):
                            hold.update(position=endpoint[:],yaw=track['yaw'])
                    changes.append({'subject':actor,'target':target,'field':'position','before':end_position,
                                    'after':endpoint,'reason':'relative_approach_ends_clear_of_obstacle'})
                changes.append({'subject':actor,'before':before_detour,'after':deepcopy(track),
                                'reason':'obstacle_detour_uses_safe_path'})
                changes.append({'subject':actor,'target':target,'field':'motionPath',
                                'after':deepcopy(route),'reason':('relative_approach_detour' if endpoint!=end_position else
                                'office_aisle_detour' if automatic and office_aisle else 'obstacle_detour_preserves_destination'),
                                **({'obstacles':sorted(direct_hits)} if automatic else {})})
                break
        else:
            track.pop('motionPath',None)
            issues.append({'kind':'office_aisle_route_unresolved' if automatic and office_aisle else 'detour_route_unresolved',
                           'subject':actor,'target':target,'requestedDestination':end_position[:],
                           'start':track['start'],'end':track['end'],
                           **({'obstacles':sorted(direct_hits)} if automatic else {})})
            if automatic:
                if original_motion is None:
                    track.pop('motion',None)
                else:
                    track['motion'] = original_motion
                track['yaw']=start_pose['yaw']
            track['position']=start_position[:]
    for track in result['tracks']:
        if track['action'] not in ('move','walk','run','fly'):continue
        relevant=[v for v in pairs if track['subject'] in (v['subject'],v['target'])]
        if not relevant:continue
        parents={v['subject']:v['parent'] for v in result.get('executionLinks',{}).get('attachments',[])
                 if v['start']<track['end'] and v['end']>track['start']}
        def depends(child,parent):
            seen=set()
            while child in parents and child not in seen:
                seen.add(child);child=parents[child]
                if child==parent:return True
            return False
        if any(depends(v['target'],v['subject']) or depends(v['subject'],v['target']) for v in relevant):
            issues.append({'kind':'collision_attachment_conflict','subject':track['subject']});continue
        origin=sample_track(result,track['subject'],track['start'])['position'];before=deepcopy(track);destination=track['position'][:]
        times=[f/24 for f in range(round(track['start']*24),round(end*24))]
        others={v['target'] if v['subject']==track['subject'] else v['subject'] for v in relevant}
        foreign={other:[world_box(other,t) for t in times] for other in others}
        def safe(fraction):
            track['position']=[a+(b-a)*fraction for a,b in zip(origin,destination)]
            for index,t in enumerate(times):
                low,high=world_box(track['subject'],t)
                for other in others:
                    a,b=foreign[other][index]
                    if any(v['start']<=t<v['end'] and other in (v['subject'],v['target']) for v in relevant) and all(min(high[i],b[i])-max(low[i],a[i])>-.03 for i in range(3)):return False
            return True
        if safe(1):continue
        if (track.get('motion') or {}).get('mode') in ('detour','follow'):
            issues.append({'kind':'clearance_path_conflict','subject':track['subject']});continue
        if not safe(0):
            track['position']=destination
            issues.append({'kind':'no_clear_start_for_requested_motion','subject':track['subject']});continue
        lo,hi=0.,1.
        for _ in range(18):
            mid=(lo+hi)/2
            if safe(mid):lo=mid
            else:hi=mid
        safe(lo);after=deepcopy(track)
        for hold in result['tracks']:
            if hold['subject']==track['subject'] and hold['action']=='idle' and hold['start']>=track['end'] and hold['position']==destination:hold['position']=track['position'][:]
        changes.append({'subject':track['subject'],'field':'position','before':before,'after':after,'reason':'explicit_collision_clearance'})
        explicit=[line for line in request.splitlines() if _is_clause_subject(line,objects[track['subject']]) and re.search(r'\d+(?:\.\d+)?\s*(?:m|미터)|한\s*걸음|두\s*걸음|one step|two steps',line,re.I)]
        if explicit and lo<.95:
            expected=math.dist(origin,destination)
            result['executionLinks']['requirements'].append({'kind':'motion_distance_shortfall','subject':track['subject'],'target':None,'start':track['start'],'end':track['end'],'expectedDistance':expected})
    first_arrival = {}
    for track in [*detours, *walking]:
        actor = track['subject']
        first_arrival[actor] = min(track['end'], first_arrival.get(actor, track['end']))
    for hold in result['tracks']:
        ident = hold['subject']
        if hold['action'] != 'idle' or ident not in first_arrival or hold['start'] < first_arrival[ident]:
            continue
        position = sample_track(result, ident, hold['start'])['position']
        if position != hold['position']:
            changes.append({'subject': ident, 'field': 'position', 'start': hold['start'], 'end': hold['end'],
                            'before': hold['position'], 'after': position, 'reason': 'idle_inherits_evaluated_root'})
            hold['position'] = position
    if issues:
        links=result.setdefault('executionLinks',{'attachments':[],'contacts':[],'requirements':[]})
        for issue in issues:
            requirement={'kind':'unsupported_'+issue['kind'],'subject':issue['subject'],
                         'target':issue.get('target'),'start':issue.get('start',0),'end':issue.get('end',end)}
            if requirement not in links['requirements']:
                links['requirements'].append(requirement)
    return result,{'changes':changes,'issues':issues,'seconds':time.perf_counter()-start,'aiCalls':0}


def _contact_windows(request,actor,parent,scenes,duration):
    windows=[];beat=None
    for line in request.splitlines():
        heading=re.search(r'(?:장면|scene)\s*(\d+)',line,re.I)
        if heading:beat=int(heading[1])-1
        if re.search(r'^\s*#*\s*(?:공통|common)',line,re.I):beat=None
        if not (_mentions_entity(line,actor) and re.search(r'양손|both hands',line,re.I) and re.search(r'잡|접촉|hold|grip|touch',line,re.I)):continue
        target_known=_mentions_entity(line,parent) or (scene_prop_key(parent.get('label'))=='car' and re.search(r'운전대|steering',line,re.I))
        if not target_known:continue
        shot=next((s for s in scenes if s.get('sourceBeat')==beat),None) if beat is not None else None
        windows.append([shot['start'],shot['end']] if shot else [0,duration])
    merged=[]
    for start,end in sorted(windows):
        if merged and start<=merged[-1][1]+1e-8:merged[-1][1]=max(merged[-1][1],end)
        else:merged.append([start,end])
    return merged


def _is_clause_subject(line,actor):
    # A referenced target is not the subject of a movement/size requirement.
    prefix=re.split(r'(?:은|는|이|가)(?=\s)|\b(?:moves?|walks?|runs?|is|has|drives?)\b',line,maxsplit=1,flags=re.I)[0]
    return _mentions_entity(prefix,actor)


def normalize_object_sizes(design,request,changes):
    """Resolve units against existing assets before support, ownership and camera planning."""
    from .scene_contract import validate_physical_sizes
    validate_physical_sizes(design['subjects'])
    reference_heights={'human':1.94,'quadruped':1.17,'bird':1.17}
    for obj in design['subjects']:
        reference=reference_heights.get(obj['kind'])
        if reference is None:continue  # Prop dimensions already use metres.
        lines=[line for line in re.split(r'[\n;]+',request) if _is_clause_subject(line,obj)]
        heights=[];scales=[]
        for line in lines:
            match=re.search(r'(?:키(?:는|가)?|신장|높이|height(?: is)?)\s*[:=]?\s*(\d+(?:\.\d+)?)\s*(cm|센티미터|m|미터)',line,re.I)
            if match:heights.append(float(match[1])*(.01 if match[2].lower() in ('cm','센티미터') else 1))
            match=re.search(r'(\d+(?:\.\d+)?)\s*(?:배(?:율|로|의)?|times(?:\s+(?:larger|scale))?)|(?:scale|배율)\s*[:=]?\s*(\d+(?:\.\d+)?)',line,re.I)
            if match:scales.append(float(match[1] or match[2]))
        before=obj['size'][:];mode=obj.get('sizeMode');reason=None;after=before
        if heights and min(heights)==max(heights) and not scales:
            after=[heights[0]/reference]*3;reason='source_explicit_height_units'
        elif scales and min(scales)==max(scales) and not heights:
            after=[scales[0]]*3;reason='source_explicit_asset_scale'
        elif mode=='dimensions':
            after=[before[2]/reference]*3;reason='authored_height_metres_to_rig_scale'
        elif (mode=='scale' or mode is None and max(before)==min(before)) and not heights and not scales and not any(re.search(r'거인|소인|거대|아주\s*작|큰|작은|\b(?:giant|tiny|large|small|huge|miniature)\b',line,re.I) for line in lines):
            after=[1.]*3;reason='unrequested_actor_scale_uses_asset_reference'
        if reason:
            validate_physical_sizes([{**s, 'size':after} if s is obj else s for s in design['subjects']])
            obj['size']=after
            if mode is not None or before!=after:obj['sizeMode']='scale'
            if before!=after:changes.append({'subject':obj['id'],'field':'size','before':before,'after':after[:],'reason':reason})
            if mode=='dimensions':changes.append({'subject':obj['id'],'field':'sizeMode','before':mode,'after':'scale','reason':'explicit_dimension_conversion'})
