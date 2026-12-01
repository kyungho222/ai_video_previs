"""Shared deterministic clearance solver for authored and evaluated proxy bounds."""
import math as _ov_math


def overlap_bounds(subject, pose):
    """Conservative body bounds, independent of object name or prompt wording."""
    p=pose['position'];size=subject['size'];yaw=_ov_math.radians(pose.get('yaw',subject.get('yaw',0)))
    if subject['kind']=='human':
        scale=size[2];w,d,h=.56*scale,.40*scale,1.94*scale
        if pose.get('action') in ('sit','crouch') or pose.get('posture') in ('sit','crouch'):h-=.42*scale
    else:
        resolver=globals().get('scene_prop_parts')
        if resolver is None:
            from .scene_props import scene_prop_parts as resolver
        parts=resolver(subject.get('label')) if subject['kind']=='prop' else None
        if parts:
            points=[];c,s=_ov_math.cos(yaw),_ov_math.sin(yaw)
            for _,center,extent,_ in parts:
                for a in (-.5,.5):
                    for b in (-.5,.5):
                        for z in (-.5,.5):
                            x,y=(center[0]+a*extent[0])*size[0],(center[1]+b*extent[1])*size[1]
                            points.append([p[0]+c*x-s*y,p[1]+s*x+c*y,p[2]+(center[2]+z*extent[2])*size[2]])
            return [[min(p[i] for p in points) for i in range(3)],[max(p[i] for p in points) for i in range(3)]]
        w,d,h=size
    c,s=abs(_ov_math.cos(yaw)),abs(_ov_math.sin(yaw));x=(c*w+s*d)/2;y=(s*w+c*d)/2
    return [[p[0]-x,p[1]-y,p[2]],[p[0]+x,p[1]+y,p[2]+h]]


def _overlap_frames(plan, requested_times=None):
    sampler=globals().get('sample_track')
    if sampler is None:
        from .scene_motion import sample_track as sampler
    possession=globals().get('sample_actor_objects')
    if possession is None:
        from .actor_object_motion import sample_actor_objects as possession
    duration=max((s['end'] for s in plan['scenes']),default=0)
    times={0.,max(0,duration-1/24)}
    times.update(i/2 for i in range(int(duration*2)+1) if i/2<duration)
    for row in plan.get('tracks',[])+plan.get('scenes',[])+plan.get('interactionEvents',[]):
        for t in (row['start'],(row['start']+row['end'])/2,max(row['start'],row['end']-1/24)):
            if 0<=t<duration:times.add(t)
    frames=[]
    for t in sorted(times if requested_times is None else requested_times):
        poses={s['id']:sampler(plan,s['id'],t) for s in plan['subjects']}
        owners={}
        if any(s.get('heldBy') for s in plan['subjects']) or plan.get('interactionEvents'):
            state=possession(plan,t)
            for key,row in state['objects'].items():
                poses[key]={**poses[key],'position':row['position'],'yaw':row['yaw']}
                if len(row.get('owners',[]))==1:owners[key]=row['owners'][0]
        frames.append(dict(time=t,poses=poses,owners=owners,bounds={s['id']:overlap_bounds(s,poses[s['id']]) for s in plan['subjects']}))
    return frames


def _overlap_owner_map(plan, frame=None):
    ids={s['id'] for s in plan['subjects']}
    owners={s['id']:s['heldBy'] for s in plan['subjects'] if s.get('heldBy') in ids and s['heldBy']!=s['id']}
    if frame is not None:owners.update(frame.get('owners',{}))
    def owner(key):
        seen=set()
        while key in owners and key not in seen:seen.add(key);key=owners[key]
        return key
    return {key:owner(key) for key in ids}


def _overlap_relation(plan, relations, a, b, t):
    # Same-parent siblings are deliberately not exempt.
    for row in plan.get('tracks',[]):
        if row.get('action')=='sit' and {row.get('subject'),row.get('target')}=={a,b} and row['start']<=t:
            later=[r for r in plan['tracks'] if r['subject']==row['subject'] and row['start']<r['start']<=t
                   and r['action'] in ('walk','run','move','jump','fly','fall')]
            if not later:return 'contained'  # A seat contacts the pelvis, not a full root-volume exclusion.
            if len(later)==1 and later[0]['start']<=t<later[0]['end']:
                # Leaving a seat necessarily begins inside its contact volume.
                # Permit only this outbound interval with a geometrically clear
                # endpoint; stationary/blocked exits are still real overlaps.
                objects={s['id']:s for s in plan.get('subjects',[])}
                actor=objects.get(row['subject']);seat=objects.get(row['target'])
                if actor and seat:
                    destination=later[0].get('position')
                    if isinstance(destination,list):
                        aa=overlap_bounds(actor,{'position':destination,'yaw':later[0].get('yaw',actor.get('yaw',0))})
                        bb=overlap_bounds(seat,{'position':seat['position'],'yaw':seat.get('yaw',0)})
                        if any(aa[1][k]<=bb[0][k]+.005 or bb[1][k]<=aa[0][k]+.005 for k in range(3)):
                            return 'contained'
    for event in plan.get('interactionEvents',[]):
        if event.get('object') in (a,b) and (b if event['object']==a else a) in event.get('actors',[]):
            if event['start']<=t<event['end']:return 'contained'
    for row in list(relations)+(plan.get('relationshipPlan') or {}).get('links',[]):
        if {row.get('subject'),row.get('target')}!={a,b}:continue
        if not (row.get('start') or 0)<=t<(float('inf') if row.get('end') is None else row['end']):continue
        if row.get('kind') in ('inside','parented_to','attached_to'):return 'contained'
        if row.get('kind') in ('touching','supported_by'):return 'contact'
    return None


def _overlap_optional_ids(plan):
    roles=globals().get('scene_visibility_roles')
    if roles is None:
        from .scene_visibility_policy import scene_visibility_roles as roles
    protected={key for shot in plan['scenes'] for key in shot['camera']['focus']}
    protected.update(r['target'] for r in (plan.get('relationshipPlan') or {}).get('links',[]) if r.get('bind'))
    protected.update(key for r in plan.get('executionRequirements',[]) if r.get('priority')=='required' for key in r.get('subjects',[]))
    used={t['subject'] for t in plan['tracks']}|{t.get('target') for t in plan['tracks']}
    return set(roles(plan)['secondary'])-protected-used-{s['id'] for s in plan['subjects'] if s.get('heldBy')}


def _overlap_hits(plan, frames, relations, shifts):
    owners=_overlap_owner_map(plan);objects={s['id']:s for s in plan['subjects']};keys=sorted(objects)
    hidden=set((plan.get('overlapPlan') or {}).get('hidden',[])) & _overlap_optional_ids(plan);found={}
    ground=globals().get('is_ground_surface')
    if ground is None:
        from .actor_navigation import is_ground_surface as ground
    for index,frame in enumerate(frames):
        owners=_overlap_owner_map(plan,frame)
        for i,a in enumerate(keys):
            if a in hidden or ground(objects[a]) or a not in frame['bounds']:continue
            for b in keys[i+1:]:
                if b in hidden or ground(objects[b]) or b not in frame['bounds'] or owners[a]==owners[b]:continue
                relation=_overlap_relation(plan,relations,a,b,frame['time'])
                if relation=='contained':continue
                aa=[[v+shifts.get(owners[a],[0,0,0])[k] for k,v in enumerate(p)] for p in frame['bounds'][a]]
                bb=[[v+shifts.get(owners[b],[0,0,0])[k] for k,v in enumerate(p)] for p in frame['bounds'][b]]
                penetration=[min(aa[1][k]-bb[0][k],bb[1][k]-aa[0][k]) for k in range(3)]
                tolerance=.03 if relation=='contact' else .005
                if min(penetration)<=tolerance:continue
                depth=min(penetration)
                key=(a,b)
                if key not in found or depth>found[key]['depth']:
                    found[key]=dict(kind='unintended_overlap',objects=[a,b],time=frame['time'],frameIndex=index,
                        depth=depth,boxes=[aa,bb],severity='core')
    return list(found.values())


def scene_overlap_issues(plan, *, relations=(), measured_frames=None):
    frames=measured_frames if measured_frames is not None else _overlap_frames(plan)
    return _overlap_hits(plan,frames,relations,{})


def _overlap_apply(plan, shifts):
    from copy import deepcopy
    result=deepcopy(plan);owners=_overlap_owner_map(plan)
    delta={key:shifts.get(owner,[0.,0.,0.]) for key,owner in owners.items()}
    for s in result['subjects']:s['position']=[v+d for v,d in zip(s['position'],delta[s['id']])]
    for t in result['tracks']:t['position']=[v+d for v,d in zip(t['position'],delta[t['subject']])]
    for link in (result.get('relationshipPlan') or {}).get('links',[]):
        # Parents serving as containment/support anchors are held fixed by the solver.
        d=delta.get(link['subject'],[0,0,0]);parent=next(s for s in result['subjects'] if s['id']==link['target'])
        yaw=_ov_math.radians(-parent['yaw']);c,s=_ov_math.cos(yaw),_ov_math.sin(yaw)
        link['offset']=[link['offset'][0]+c*d[0]-s*d[1],link['offset'][1]+s*d[0]+c*d[1],link['offset'][2]+d[2]]
    for field in ('spatialPlan','motionGraph'):
        graph=result.get(field)
        if not graph:continue
        routes={p['id']:p for p in graph.get('paths',[])}
        translated={}
        for motion in graph.get('motions',[]):
            d=delta.get(motion['objectId'],[0,0,0])
            if max(abs(v) for v in d)<1e-8:continue
            source=routes[motion['pathId']];path=deepcopy(source)
            cache_key=(source['id'],tuple(d))
            if cache_key in translated:
                motion['pathId']=translated[cache_key]
                continue
            exclusive=sum(m['pathId']==source['id'] for m in graph['motions'])==1
            if exclusive:
                source['points']=[[v+n for v,n in zip(p,d)] for p in source['points']]
                translated[cache_key]=source['id']
                continue
            ident=source['id']+'_clear_'+str(len(graph['paths']))
            while ident in routes:ident+='_'
            path['id']=ident;path['points']=[[v+n for v,n in zip(p,d)] for p in path['points']]
            graph['paths'].append(path);routes[ident]=path;motion['pathId']=ident
            translated[cache_key]=ident
    return result


def repair_scene_overlaps(plan, *, relations=(), limits=None, measured_frames=None, allow_hide=False):
    """Minimum bounded constant offsets preserve trajectories and event timing.

    Measured input stays unverified until Blender evaluates the corrected keys.
    No random placement, scene-specific ID rules, or model calls are used.
    """
    from copy import deepcopy
    value=deepcopy(plan);frames=measured_frames if measured_frames is not None else _overlap_frames(value)
    if (value.get('overlapPlan') or {}).get('hidden'):
        value['overlapPlan']['hidden']=sorted(set(value['overlapPlan']['hidden']) & _overlap_optional_ids(value))
    report=dict(changes=[],unresolved=[],hidden=[],aiCalls=0,verified=False,
        source='evaluated_blender_geometry' if measured_frames is not None else 'predicted_proxy_bounds',checkedFrames=len(frames))
    objects={s['id']:s for s in value['subjects']};owners=_overlap_owner_map(value);limits=limits or {};shifts={}
    if measured_frames is not None and _overlap_hits(value,frames,relations,{}):
        expected=_overlap_frames(value,[f['time'] for f in frames])
        if not _overlap_hits(value,expected,relations,{}):
            for ident in objects:
                if all(ident in a['poses'] and ident in b['poses'] for a,b in zip(expected,frames)):
                    deltas=[[a['poses'][ident]['position'][i]-b['poses'][ident]['position'][i] for i in range(3)] for a,b in zip(expected,frames)]
                    if max(_ov_math.dist(d,[0,0,0]) for d in deltas)>.001:
                        report['changes'].append(dict(subject=ident,delta=deltas[0],reason='restore_authored_motion_after_execution_overwrite'))
            if report['changes']:
                report['predictedClear']=True
                return value,report
    anchors={r['target'] for r in (value.get('relationshipPlan') or {}).get('links',[]) if r.get('bind')}
    anchors.update(e['objectId'] for e in (value.get('motionGraph') or value.get('spatialPlan') or {}).get('environments',[]))
    def allowed(candidate):
        for ident in objects:
            d=candidate.get(owners[ident],[0,0,0])
            policy=limits.get(ident,{})
            if (ident in anchors or policy.get('locked')) and any(abs(v)>1e-8 for v in d):return False
            if policy.get('maxTranslation') is not None and _ov_math.dist(d,[0,0,0])>policy['maxTranslation']+1e-8:return False
        for frame in frames:
            frame_owners=_overlap_owner_map(value,frame)
            for ident,pose in frame['poses'].items():
                d=candidate.get(frame_owners[ident],[0,0,0])
                if any(abs(p+n)>50 for p,n in zip(pose['position'],d)):return False
            graph=value.get('motionGraph') or value.get('spatialPlan') or {}
            for motion in graph.get('motions',[]):
                ident=motion['objectId'];d=candidate.get(frame_owners[ident],[0,0,0])
                if max(abs(v) for v in d)<1e-8:continue
                env=next(e for e in graph['environments'] if e['id']==motion['environmentId'])
                box=frame['bounds'][ident]
                footprint=[[box[x][0]+d[0],box[y][1]+d[1],box[0][2]+d[2]] for x in (0,1) for y in (0,1)]
                if env['kind']=='corridor':
                    make_path=globals().get('spatial_path');project=globals().get('spatial_project')
                    if make_path is None:
                        from .spatial_motion import spatial_path as make_path, spatial_project as project
                    surfaces=[make_path(p) for p in env.get('surfacePaths',[])] or [p for p in graph['paths'] if p['environmentId']==env['id']]
                    if any(min(project(p,corner)['error'] for p in surfaces)>env['width']/2+.02 for corner in footprint):return False
                elif env.get('bounds'):
                    lo_x,lo_y,hi_x,hi_y=env['bounds']
                    if any(not(lo_x-.02<=p[0]<=hi_x+.02 and lo_y-.02<=p[1]<=hi_y+.02) for p in footprint):return False
            for link in (value.get('relationshipPlan') or {}).get('links',[]):
                if link['kind'] not in ('inside','supported_by'):continue
                if not link['start']<=frame['time']<link['end']:continue
                child,parent=link['subject'],link['target']
                if child not in frame['bounds'] or parent not in frame['bounds']:continue
                a,b=frame['bounds'][child],frame['bounds'][parent];d=candidate.get(frame_owners[child],[0,0,0])
                if link['kind']=='inside' and any(a[0][i]+d[i]<b[0][i]-.03 or a[1][i]+d[i]>b[1][i]+.03 for i in range(3)):return False
                if link['kind']=='supported_by' and any(a[0][i]+d[i]<b[0][i]-.03 or a[1][i]+d[i]>b[1][i]+.03 for i in (0,1)):return False
            for row in relations:
                if row.get('kind') not in ('left_of','right_of','behind','in_front_of'):continue
                if row.get('scope')=='initial' and frame['time']>1e-8:continue
                a,b=row.get('subject'),row.get('target')
                if a not in frame['poses'] or b not in frame['poses']:continue
                axis=0 if row['kind'] in ('left_of','right_of') else 1
                sign=-1 if row['kind'] in ('left_of','behind') else 1
                angle=0
                if row.get('referenceFrame')=='screen':
                    angle=_ov_math.radians(value['scenes'][0]['camera']['azimuth'])
                    vector=[-_ov_math.cos(angle),_ov_math.sin(angle)] if axis==0 else [_ov_math.sin(angle),_ov_math.cos(angle)]
                elif row.get('referenceFrame')=='object':
                    angle=_ov_math.radians(frame['poses'][b].get('yaw',0))
                    vector=[_ov_math.cos(angle),_ov_math.sin(angle)] if axis==0 else [-_ov_math.sin(angle),_ov_math.cos(angle)]
                else:vector=[1,0] if axis==0 else [0,1]
                delta=[frame['poses'][a]['position'][i]+candidate.get(owners[a],[0,0,0])[i]-frame['poses'][b]['position'][i]-candidate.get(owners[b],[0,0,0])[i] for i in (0,1)]
                if sign*sum(x*y for x,y in zip(delta,vector))<-.001:return False
        return True
    for _ in range(max(8,min(96,len(objects)*8))):
        hits=_overlap_hits(value,frames,relations,shifts)
        if not hits:break
        hit=max(hits,key=lambda r:r['depth']);a,b=hit['objects'];pair_owners=_overlap_owner_map(value,frames[hit['frameIndex']]);oa,ob=pair_owners[a],pair_owners[b];aa,bb=hit['boxes'];candidates=[]
        axes=(0,1)
        pa,pb=frames[0]['poses'][a]['position'],frames[0]['poses'][b]['position']
        if hit['frameIndex']==0 and _ov_math.dist(pa[:2],pb[:2])<1e-8:
            authored=[objects[a]['position'][i]-objects[b]['position'][i] for i in (0,1)]
            if max(abs(v) for v in authored)>1e-8:axes=(max((0,1),key=lambda i:abs(authored[i])),)
            else:
                angle=_ov_math.radians(value['scenes'][0]['camera']['azimuth'])
                axes=(0,) if abs(_ov_math.cos(angle))>=abs(_ov_math.sin(angle)) else (1,)
        for axis in axes:
            for direction in (-1,1):
                distance=(bb[1][axis]-aa[0][axis]+.02 if direction>0 else aa[1][axis]-bb[0][axis]+.02)
                for fraction in (.5,1.,0.):
                    candidate=deepcopy(shifts);da=candidate.setdefault(oa,[0.,0.,0.]);db=candidate.setdefault(ob,[0.,0.,0.])
                    da[axis]+=direction*distance*fraction;db[axis]-=direction*distance*(1-fraction)
                    if not allowed(candidate):continue
                    remaining=_overlap_hits(value,frames,relations,candidate)
                    pair=[r for r in remaining if set(r['objects'])=={a,b}]
                    cost=sum(sum(v*v for v in d) for d in candidate.values())
                    candidates.append(((len(remaining),sum(r['depth'] for r in remaining),len(pair),cost),candidate))
        if not candidates:break
        score,candidate=min(candidates,key=lambda r:r[0])
        if candidate==shifts:break
        shifts=candidate
    fixed=_overlap_apply(value,shifts) if shifts else value
    for ident,d in shifts.items():
        if max(abs(v) for v in d)>1e-8:report['changes'].append(dict(subject=ident,delta=d[:],reason='minimum_proxy_clearance'))
    unresolved=_overlap_hits(value,frames,relations,shifts)
    if unresolved and allow_hide:
        optional=_overlap_optional_ids(fixed)
        for issue in unresolved:
            eligible=[k for k in issue['objects'] if k in optional]
            if eligible:
                ident=sorted(eligible)[0]
                fixed.setdefault('overlapPlan',{}).setdefault('hidden',[]).append(ident);report['hidden'].append(ident)
        # Check all remaining pairs, including overlaps unrelated to the hidden prop.
        unresolved=_overlap_hits(fixed,frames,relations,shifts)
    report['unresolved']=unresolved;report['predictedClear']=not unresolved
    return fixed,report
