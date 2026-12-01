"""Compile per-actor manipulation into shared prop state, without AI calls."""
from copy import deepcopy
import math
import re
from ai_video.video_higgsfield_jutsu.python_backend.previs.resources.scene_motion import sample_track
from ai_video.video_higgsfield_jutsu.python_backend.previs.resources.actor_object_motion import sample_actor_objects
from ai_video.video_higgsfield_jutsu.python_backend.previs.resources.actor_navigation import (
    actor_obstacle,
    route_actor,
    timed_route,
    route_scene_tracks,
    is_ground_surface,
)
from ai_video.video_higgsfield_jutsu.python_backend.previs.resources.actor_action_audit import (
    build_action_expectations,
    summarize_action_coverage,
)
from ai_video.video_higgsfield_jutsu.python_backend.contracts.scene_contract import PROP_ACTIONS


def compile_actor_objects(design, request):
    plan=deepcopy(design);subjects={s['id']:s for s in plan['subjects']}
    people={key:s for key,s in subjects.items() if s['kind']=='human'}
    props={key:s for key,s in subjects.items() if s['kind']=='prop'}
    report={'actors':{key:{'hands':{'L':[],'R':[]}} for key in people},
            'events':[],'changes':[],'warnings':[],'aiCalls':0}
    if plan.get('interactionEvents') and not any(t['action'] in PROP_ACTIONS for t in plan['tracks']):
        report.update(events=deepcopy(plan['interactionEvents']),reused=True)
        for event in plan['interactionEvents']:
            for actor in event['actors']+([event['recipient']] if event['recipient'] in people else []):
                for side in (('L','R') if event['hand']=='both' else (event['hand'],)):
                    report['actors'][actor]['hands'][side].append({'object':event['object'],'kind':event['kind'],
                                                                'start':event['start'],'end':event['end']})
        report['actionCoverage']=summarize_action_coverage(plan.get('actionExpectations',[]))
        return plan,report
    left=next((s for s in people.values() if re.search(r'left|왼',s['label']+' '+s['id'],re.I)),None)
    right=next((s for s in people.values() if re.search(r'right|오른',s['label']+' '+s['id'],re.I)),None)
    if left and right and plan.get('scenes') and not re.search(r'world|[XYZ]축|절대\s*좌표',str(request),re.I):
        az=math.radians(plan['scenes'][0]['camera']['azimuth']);axis=[-math.cos(az),math.sin(az)]
        projection=lambda p:sum(x*y for x,y in zip(p[:2],axis))
        if projection(left['position'])>projection(right['position']):
            mid=(projection(left['position'])+projection(right['position']))/2
            for row in list(subjects.values())+plan['tracks']:
                p=row['position'];delta=2*(projection(p)-mid)
                row['position']=[p[0]-delta*axis[0],p[1]-delta*axis[1],p[2]]
                yaw=math.radians(row['yaw']);forward=[-math.sin(yaw),math.cos(yaw)]
                dot=sum(x*y for x,y in zip(forward,axis));forward=[x-2*dot*y for x,y in zip(forward,axis)]
                row['yaw']=math.degrees(math.atan2(-forward[0],forward[1]))
            report['changes'].append({'reason':'viewer_left_right_roles','subjects':[left['id'],right['id']]})
    events=[];removed=set();explicit_hands=set()
    def add(kind,obj,actors,start,end,recipient=None,hand='R',destination=None,height=.6):
        if obj not in props or not actors or any(a not in people for a in actors) or end-start<1/24:
            report['warnings'].append({'reason':'unresolved_manipulation','kind':kind,'object':obj,'actors':actors})
            return
        if kind in ('give','throw') and recipient not in people:
            report['warnings'].append({'reason':'recipient_not_identified','kind':kind,'object':obj});return
        event=dict(kind=kind,object=obj,actors=list(dict.fromkeys(actors)),start=start,end=end,
                   recipient=recipient,hand=hand,destination=deepcopy(destination or props[obj]['position']),height=height)
        events.append(event)
    original=list(plan['tracks'])
    # Explicit verbs are the primary contract. Actors own actions, props own state.
    for i,t in enumerate(original):
        if t['subject'] in people and t['action'] in PROP_ACTIONS and t.get('target') in props:
            recipient=t.get('recipient');destination=None
            if t['action']=='place' and recipient in props:destination=props[recipient]['position'][:]
            add(t['action'],t['target'],[t['subject']],t['start'],t['end'],recipient,
                t.get('hand','both' if t['action']=='lift' else 'R'),destination)
            if events and 'hand' in t:explicit_hands.add(id(events[-1]))
            removed.add(i)
    # Legacy scenes: derive only when scoped intent and object-ID links agree.
    for shot in plan.get('scenes',[]):
        indices=[i for i,t in enumerate(original) if
            (t.get('sourceBeat')==shot.get('sourceBeat') if 'sourceBeat' in shot else
             t['start']<shot['end'] and t['end']>shot['start'])]
        if any(i in removed for i in indices):continue
        rows=[original[i] for i in indices];text=shot.get('description','')
        a,b=shot['start'],shot['end'];span=b-a
        obj_ids={t['subject'] for t in rows if t['subject'] in props}
        obj_ids.update(t['target'] for t in rows if t['subject'] in people and t.get('target') in props)
        for obj in sorted(obj_ids):
            links=[t for t in rows if t['subject'] in people and t.get('target')==obj]
            holds=[t['subject'] for t in links if t['action']=='hold']
            reaches=[t['subject'] for t in links if t['action']=='reach']
            move=next((t for t in rows if t['subject']==obj and t.get('target') in people),None)
            recognized=False
            if re.search(r'throw|던지|던진',text,re.I) and move:
                recipient=move['target'];donors=[t['subject'] for t in rows if t['subject'] in people
                    and t.get('target')==recipient and t['subject']!=recipient]
                if len(set(donors))==1:
                    add('throw',obj,[donors[0]],a,a+span*.5,recipient)
                    add('catch',obj,[recipient],a+span*.5,a+span*.7)
                    if re.search(r'put|place|내려놓|놓는',text,re.I):
                        support=next((props[t['target']] for t in rows if t['subject']==obj and t.get('target') in props),None)
                        add('place',obj,[recipient],a+span*.7,b,recipient=support['id'] if support else None,
                            destination=support['position'][:] if support else None)
                    recognized=True
            elif re.search(r'pick\w* up|집어|집는|집고',text,re.I) and reaches:
                donor=reaches[0];receivers=[x for x in holds if x!=donor]
                if re.search(r'hand\w* (?:it |the .* )?to|건네|전달',text,re.I) and len(set(receivers))==1:
                    add('pickup',obj,[donor],a,a+span*.5)
                    add('give',obj,[donor],a+span*.5,b,receivers[0]);recognized=True
                elif not receivers:
                    add('pickup',obj,[donor],a,b);recognized=True
            elif re.search(r'lift|들어\s*올|들어올',text,re.I):
                owners=list(dict.fromkeys(t['subject'] for t in links))
                if owners:
                    add('lift',obj,owners,a,b,hand='both');recognized=True
            if recognized:
                for i in indices:
                    t=original[i]
                    if t['subject']==obj or (t['subject'] in people and t.get('target')==obj):removed.add(i)
    # Coalesce simultaneous owners into a single shared lift event.
    merged=[]
    for event in sorted(events,key=lambda e:(e['start'],e['end'])):
        same=next((e for e in merged if e['kind']=='lift' and event['kind']=='lift' and
                   e['object']==event['object'] and e['start']==event['start'] and e['end']==event['end']),None)
        if same:same['actors']=list(dict.fromkeys(same['actors']+event['actors']))
        else:merged.append(event)
    events=merged
    # One object has one chronological state; receiving cannot precede flight.
    ordered=[]
    priority={'pickup':0,'give':1,'throw':2,'catch':3,'place':4,'lift':5,'release':6}
    for obj in sorted({e['object'] for e in events}):
        rows=sorted((e for e in events if e['object']==obj),key=lambda e:(e['start'],priority[e['kind']]))
        groups=[]
        for event in rows:
            if groups and event['start']<max(e['end'] for e in groups[-1])-1e-8:groups[-1].append(event)
            else:groups.append([event])
        for group in groups:
            if len(group)>1:
                begin=min(e['start'] for e in group);finish=max(e['end'] for e in group)
                group.sort(key=lambda e:priority[e['kind']])
                span=(finish-begin)/len(group)
                for index,event in enumerate(group):
                    event['start']=begin+span*index;event['end']=begin+span*(index+1)
                report['changes'].append({'object':obj,'reason':'sequential_object_phases','kinds':[e['kind'] for e in group]})
            ordered.extend(group)
    events=sorted(ordered,key=lambda e:(e['start'],e['end']))
    plan['tracks']=[t for i,t in enumerate(original) if i not in removed]
    # Object movement is now derived from ownership, never parallel free sliding.
    controlled={e['object'] for e in events}
    controlled.update(key for key,s in props.items() if s.get('heldBy') in people)
    plan['tracks']=[t for t in plan['tracks'] if t['subject'] not in controlled]
    plan['interactionEvents']=[]
    tables=[s for s in props.values() if re.search(r'desk|table|책상|테이블',s['label'],re.I)]
    def support_point(obj,actor,support_id=None):
        choices=[props[support_id]] if support_id in props else tables
        if not choices:return props[obj]['position'][:]
        table=min(choices,key=lambda s:math.dist(s['position'][:2],props[obj]['position'][:2]))
        p=sample_track(plan,actor,0)['position'];dx=p[0]-table['position'][0];dy=p[1]-table['position'][1]
        theta=math.radians(table['yaw']);c,s=math.cos(theta),math.sin(theta);dx,dy=c*dx+s*dy,-s*dx+c*dy
        if abs(dx)>abs(dy):
            gx,gy=math.copysign(max(.05,table['size'][0]/2-props[obj]['size'][0]),dx),0
        else:gx,gy=0,math.copysign(max(.05,table['size'][1]/2-props[obj]['size'][1]),dy or 1)
        return [table['position'][0]+c*gx-s*gy,table['position'][1]+s*gx+c*gy,table['position'][2]+table['size'][2]]
    for obj in controlled:
        first=next((e for e in events if e['object']==obj),None)
        if first is None:continue
        if first['kind'] in ('give','throw','place') and props[obj].get('heldBy') is None:
            props[obj].update(heldBy=first['actors'][0],heldHand=first['hand'] if first['hand']!='both' else 'R')
            report['changes'].append({'object':obj,'owner':first['actors'][0],'reason':'initial_action_possession_precondition'})
        if first['kind']=='pickup' and tables:
            before=props[obj]['position'][:];props[obj]['position']=support_point(obj,first['actors'][0])
            report['changes'].append({'object':obj,'before':before,'after':props[obj]['position'][:],
                                      'reason':'reachable_support_surface'})
        if first['kind']=='lift':
            nonowners=[s for key,s in people.items() if key not in first['actors']]
            before=props[obj]['position'][:]
            for _ in range(8):
                if all(math.dist(props[obj]['position'][:2],s['position'][:2])>=1.3*s['size'][2] for s in nonowners):break
                props[obj]['position'][1]+=.4
            if before!=props[obj]['position']:
                report['changes'].append({'object':obj,'before':before,'after':props[obj]['position'][:],
                                          'reason':'shared_action_space_clearance'})
    def root_motion(actor,start,end,destination,look_at,action='move'):
        if end-start<1/24:return
        current=sample_track(plan,actor,start)['position']
        theta=math.degrees(math.atan2(-(look_at[0]-destination[0]),look_at[1]-destination[1]))
        kept=[]
        for row in plan['tracks']:
            if row['subject']==actor and row.get('channel','movement') in ('movement','posture') and row['start']<end and row['end']>start:
                if start-row['start']>=1/24:
                    prior=deepcopy(row);prior['end']=start;prior['position']=current[:];kept.append(prior)
                if (row['end']-end>=1/24 and row['action'] in ('walk','run','move')
                        and row.get('target')!=obj):
                    following=deepcopy(row);following['start']=end;kept.append(following)
                continue
            kept.append(row)
        obstacles=[]
        possession=sample_actor_objects(plan,start)['objects']
        if math.dist(current[:2],destination[:2])>.02:
            for key,s in subjects.items():
                if key in (actor,obj) or is_ground_surface(s) or (s['kind']=='prop' and (s['size'][2]<.25 or
                        actor in possession.get(key,{}).get('owners',[]))):continue
                obstacles.append(actor_obstacle(s,sample_track(plan,key,start)['position'],.23*people[actor]['size'][2]))
            path,penetrations=route_actor(current,destination,obstacles)
            if penetrations:report['warnings'].append({'reason':'initial_body_penetration','actor':actor,'obstacles':penetrations})
            if path is None:
                report['warnings'].append({'reason':'approach_route_unresolved','actor':actor,'object':obj})
                path=[current,destination]
            elif len(path)>2 or math.dist(path[-1],destination)>.001:
                report['changes'].append({'reason':'approach_routed','actor':actor,'object':obj,'waypoints':path})
        else:path=[current,destination]
        segments=timed_route(path,start,end)
        if segments is None:
            report['warnings'].append({'reason':'route_time_insufficient','actor':actor,'start':start,'end':end})
            segments=[(start,end,destination)]
        for index,(cursor,finish,point) in enumerate(segments):
            last=index==len(segments)-1
            kept.append(dict(subject=actor,action=action if last else 'walk',channel='posture' if action=='crouch' else 'movement',
                             start=cursor,end=finish,position=point,yaw=theta,target=None))
        plan['tracks']=sorted(kept,key=lambda t:(t['start'],t['subject'],t.get('channel','')))
    for event in events:
        obj=event['object'];kind=event['kind'];a,b=event['start'],event['end'];span=b-a
        state=sample_actor_objects(plan,a);location=state['objects'].get(obj,{}).get('position',props[obj]['position'])[:]
        held=state['objects'].get(obj)
        if kind in ('give','throw','place','release') and held and event['actors'][0] in held['owners']:
            if id(event) not in explicit_hands:
                event['hand']=held['hand']
            elif event['hand']!=held['hand']:
                report['warnings'].append({'reason':'held_hand_mismatch','event':deepcopy(event),'actualHand':held['hand']})
                continue
        if kind in ('give','throw','place') and obj in state['objects'] and event['actors'][0] not in state['objects'][obj]['owners']:
            report['warnings'].append({'reason':'ownership_precondition_not_met','event':deepcopy(event),
                                       'actualOwners':state['objects'][obj]['owners']})
            continue
        receivers=event['actors'] if kind in ('pickup','catch','lift') else [event['recipient']] if kind=='give' else []
        def conflicts(side,start,end):
            snapshot=sample_actor_objects(plan,start)
            busy=[{'actor':actor,'object':other} for actor in receivers for other,row in snapshot['objects'].items()
                  if other!=obj and actor in row['owners'] and
                  (side=='both' or row['hand']=='both' or row['hand']==side)]
            busy.extend({'actor':actor,'object':reservation['object']} for actor in receivers
                for h in (('L','R') if side=='both' else (side,))
                for reservation in report['actors'][actor]['hands'][h]
                if reservation['object']!=obj and reservation['start']<end and reservation['end']>start)
            return busy
        occupied=conflicts(event['hand'],a,b)
        if occupied and id(event) not in explicit_hands and kind in ('pickup','catch'):
            alternative='L' if event['hand']=='R' else 'R'
            if not conflicts(alternative,a,b):
                report['changes'].append({'reason':'free_hand_selected','object':obj,'before':event['hand'],'after':alternative})
                event['hand']=alternative;occupied=[]
        if occupied:
            limit=min([s['end'] for s in plan['scenes'] if s['end']==max(s['end'] for s in plan['scenes'])]+
                      [e['start'] for e in events if e is not event and e['object']==obj and e['start']>=b])
            candidates=sorted({e['end'] for e in plan['interactionEvents'] if e['end']>a})
            for start in candidates:
                end=start+span
                if end<=limit and not conflicts(event['hand'],start,end):
                    report['changes'].append({'reason':'hand_action_delayed','object':obj,'before':[a,b],'after':[start,end]})
                    a,b=start,end;event.update(start=a,end=b);occupied=[]
                    state=sample_actor_objects(plan,a)
                    location=state['objects'].get(obj,{}).get('position',props[obj]['position'])[:]
                    break
        if occupied:
            report['warnings'].append({'reason':'hand_already_occupied','event':deepcopy(event),'occupied':occupied})
            continue
        if kind in ('pickup','place'):
            actor=event['actors'][0]
            if kind=='place':location=support_point(obj,actor,event['recipient'])
            p=sample_track(plan,actor,a)['position'];dx=p[0]-location[0];dy=p[1]-location[1];norm=math.hypot(dx,dy) or 1
            scale=people[actor]['size'][2]
            extent=(min(props[obj]['size'][:2])/2 if props[obj]['shape']=='box' else 0.)
            stand_off=.28*scale+extent
            destination=[location[0]+dx/norm*stand_off,location[1]+dy/norm*stand_off,p[2]]
            root_motion(actor,a,a+span*.35,destination,location)
            if kind=='place':event['destination']=location
        elif kind=='give':
            donor=event['actors'][0];recipient=event['recipient']
            ap=sample_track(plan,donor,a)['position'];bp=sample_track(plan,recipient,a)['position']
            dx,dy=ap[0]-bp[0],ap[1]-bp[1];norm=math.hypot(dx,dy) or 1
            spacing=.4*(people[donor]['size'][2]+people[recipient]['size'][2])
            destination=[bp[0]+dx/norm*spacing,bp[1]+dy/norm*spacing,ap[2]]
            root_motion(donor,a,a+span*.35,destination,bp)
            root_motion(recipient,a,a+span*.35,bp[:],destination)
        elif kind=='throw':
            donor=event['actors'][0];recipient=event['recipient']
            ap=sample_track(plan,donor,a)['position'];bp=sample_track(plan,recipient,a)['position']
            root_motion(donor,a,a+span*.15,ap[:],bp)
            root_motion(recipient,a,a+span*.15,bp[:],ap)
            delta=[bp[i]-ap[i] for i in range(2)];length=sum(v*v for v in delta)
            for spectator in people:
                if spectator in (donor,recipient) or length<1e-6:continue
                p=sample_track(plan,spectator,a)['position']
                fraction=sum((p[i]-ap[i])*delta[i] for i in range(2))/length
                closest=[ap[i]+fraction*delta[i] for i in range(2)]
                if .1<fraction<.9 and math.dist(p[:2],closest)<.45:
                    event['height']=max(event['height'],1.1*people[spectator]['size'][2])
        elif kind=='lift':
            event['destination']=props[obj]['position'][:]
            event['start']=a+span*.3
            owners=event['actors'];center=props[obj]['position']
            ranked=sorted(owners,key=lambda actor:math.atan2(people[actor]['position'][1]-center[1],
                                                            people[actor]['position'][0]-center[0]))
            step=2*math.pi/max(1,len(ranked))
            offsets=[math.atan2(people[actor]['position'][1]-center[1],people[actor]['position'][0]-center[0])-step*index
                     for index,actor in enumerate(ranked)]
            offset=math.atan2(sum(math.sin(x) for x in offsets),sum(math.cos(x) for x in offsets))
            slots={actor:offset+step*index for index,actor in enumerate(ranked)}
            for index,actor in enumerate(owners):
                angle=slots[actor];dx,dy=math.cos(angle),math.sin(angle)
                norm=math.hypot(dx,dy) or 1;nx,ny=dx/norm,dy/norm
                theta=math.radians(props[obj]['yaw']);c,s=math.cos(theta),math.sin(theta)
                lx,ly=c*nx+s*ny,-s*nx+c*ny
                extent=min(props[obj]['size'][0]/2/max(abs(lx),1e-9),props[obj]['size'][1]/2/max(abs(ly),1e-9))
                p=sample_track(plan,actor,a)['position']
                destination=[center[0]+nx*(extent+.3),center[1]+ny*(extent+.3),p[2]]
                root_motion(actor,a,event['start'],destination,center,'crouch')
        plan['interactionEvents'].append(event)
        for actor in event['actors']+([event['recipient']] if event['recipient'] in people else []):
            for side in (('L','R') if event['hand']=='both' else (event['hand'],)):
                report['actors'][actor]['hands'][side].append({'object':obj,'kind':kind,'start':a,'end':b})
    report['events']=deepcopy(plan['interactionEvents'])
    plan,route_changes,route_warnings=route_scene_tracks(plan,sample_track)
    report['changes'].extend(route_changes);report['warnings'].extend(route_warnings)
    from ai_video.video_higgsfield_jutsu.python_backend.previs.motion.scene_interactions import stabilize_handshake_roots
    plan,contact_changes,contact_warnings=stabilize_handshake_roots(plan)
    report['changes'].extend(contact_changes);report['warnings'].extend(contact_warnings)
    plan['actionExpectations']=build_action_expectations(request,original,plan)
    report['actionCoverage']=summarize_action_coverage(plan['actionExpectations'])
    missing=[r for r in report['actionCoverage']['requirements'] if r['status']=='missing']
    if missing:report['warnings'].append({'reason':'requested_actions_missing','actions':missing})
    if (re.search(r'고정|fixed|locked',str(request),re.I) and re.search(r'와이드|wide',str(request),re.I)
            and re.search(r'모든\s*인물|모든\s*동작|all\s+(?:people|characters|subjects)',str(request),re.I)):
        camera=deepcopy(plan['scenes'][0]['camera'])
        camera.update(focus=list(subjects),framing='wide',movement='locked',transition='continuous')
        for shot in plan['scenes']:shot['camera']=deepcopy(camera)
        report['changes'].append({'reason':'fixed_wide_all_subjects'})
    return plan,report
