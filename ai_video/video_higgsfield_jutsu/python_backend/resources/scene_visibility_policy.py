"""Main subjects win over secondary decor; require measured repeated body occlusion."""
import math as _visibility_math


def scene_visibility_roles(plan):
    ids={s['id'] for s in plan['subjects'] if s.get('geometryRole') != 'region'}
    primary={s['id'] for s in plan['subjects'] if s.get('kind')!='prop'}
    primary.update(key for shot in plan.get('scenes',[]) for key in shot.get('camera',{}).get('focus',[]) if key in ids)
    primary.update(t['subject'] for t in plan.get('tracks',[]) if t.get('action') not in (None,'idle'))
    primary.update(t['target'] for t in plan.get('tracks',[]) if t.get('target') in ids)
    primary.update((s.get('initialState') or {}).get('facingTarget') for s in plan['subjects']
                   if (s.get('initialState') or {}).get('facingTarget') in ids)
    # The bundled runtime already contains scene_props helpers; local tests import the same implementation.
    classify=globals().get('scene_environment_type')
    if classify is None:
        from .scene_props import scene_environment_type as classify
    reasons={}
    def protect(ident,reason):
        if ident in ids:reasons.setdefault(ident,set()).add(reason)
    for ident in primary:protect(ident,'primary_or_interaction')
    for subject in plan['subjects']:
        if subject.get('kind')=='prop' and classify(subject):
            protect(subject['id'],'structural_environment')
    geometry = (plan.get('spatialContext') or {}).get('setGeometry') or {}
    for reference in geometry.get('environmentRefs', ()):
        if reference.get('fitInShot'):
            protect(reference['id'], 'source_required_visibility')
    constrained=set()
    for link in plan.get('initialOwnership',[]):
        for ident in (link.get('prop'),link.get('owner')):
            if ident in ids:constrained.add(ident)
            protect(ident,'initial_ownership')
    for relation in (plan.get('spatialContext') or {}).get('relations',[]):
        for ident in (relation.get('subject'),relation.get('target')):
            if ident in ids:constrained.add(ident)
            protect(ident,'support_relation' if relation.get('kind')=='supported_by' else 'spatial_relation')
    return {'primary':sorted(primary & ids), 'secondary':sorted(ids-primary),
            'protected':sorted(reasons),'placementProtected':sorted(constrained | (primary & ids)),
            'protectionReasons':{key:sorted(value) for key,value in sorted(reasons.items())}}


def secondary_occlusion_candidates(plan, report, fps, object_names):
    roles=scene_visibility_roles(plan)
    secondary=set(roles['secondary'])-set(roles['protected']); primary=set(roles['primary'])
    if not report.get('checked') or type(fps) not in (int,float) or not _visibility_math.isfinite(fps) or fps<=0:
        return []
    found={}
    for row in report.get('subjects',[]):
        if object_names.get(row.get('subject'),row.get('subject')) not in primary:
            continue
        tested=row.get('testedFrames',0)
        if type(tested) is not int or tested<=0:
            continue
        counts=row.get('bodyOccluderFrames',{})
        runs=row.get('bodyOccluderLongestRun',{})
        for name,count in counts.items():
            ident=object_names.get(name)
            if ident not in secondary or type(count) is not int:
                continue
            longest=runs.get(name,0)
            repeated=count>=max(2,_visibility_math.ceil(fps*.5)) and (
                count/tested>=.3 or (type(longest) is int and longest>=fps and count/tested>=.1))
            if repeated and (ident not in found or count>found[ident]['blockedFrames']):
                found[ident]={'id':ident,'occluder':name,'blockedFrames':count,'testedFrames':tested,
                              'longestRun':longest,'reason':'repeated_primary_body_occlusion'}
    return [found[key] for key in sorted(found)]


def surface_xy_hull(points):
    """Convex footprint from evaluated mesh corners, including rotated surfaces."""
    points=sorted(set((float(p[0]),float(p[1])) for p in points))
    if len(points)<=2:return [list(p) for p in points]
    def cross(o,a,b):return (a[0]-o[0])*(b[1]-o[1])-(a[1]-o[1])*(b[0]-o[0])
    lower=[];upper=[]
    for p in points:
        while len(lower)>=2 and cross(lower[-2],lower[-1],p)<=0:lower.pop()
        lower.append(p)
    for p in reversed(points):
        while len(upper)>=2 and cross(upper[-2],upper[-1],p)<=0:upper.pop()
        upper.append(p)
    return [list(p) for p in lower[:-1]+upper[:-1]]


def _surface_contains(point,footprint,tolerance=.02):
    if len(footprint)<3:return False
    signs=[]
    for a,b in zip(footprint,footprint[1:]+footprint[:1]):
        edge=_visibility_math.dist(a,b)
        value=(b[0]-a[0])*(point[1]-a[1])-(b[1]-a[1])*(point[0]-a[0])
        if abs(value)>tolerance*max(edge,1e-9):signs.append(value>0)
    return not signs or all(signs) or not any(signs)


def validate_environment_execution(plan, frames, *, excluded_by_frame=None, rest_dimensions=None, contact_checks=()):
    """Check final measured visibility and support contact; missing evidence never proves success."""
    confirmed_releases = {(row['subject'], row['target'], time): row['releaseTime']
                          for row in contact_checks
                          if row.get('kind') == 'release_support' and row.get('status') == 'observed'
                          for time in row.get('contactTimes', ()) if time >= row['releaseTime']}
    placement_details = {}
    roles=scene_visibility_roles(plan);checks=[]
    relations=(plan.get('spatialContext') or {}).get('relations',[])
    declarations={s['id']:s for s in plan['subjects']}
    if not frames and (roles['protected'] or relations):
        return {'passed':False,'status':'unverified','checks':[],'issues':[{'reason':'environment_measurements_missing'}]}
    if rest_dimensions is not None:
        for subject in declarations.values():
            if subject['kind']!='prop' or subject.get('sizeMode')!='dimensions' or subject.get('geometryRole')=='region':
                continue
            actual=rest_dimensions.get(subject['id'])
            expected=subject['size']
            status=('unverified' if actual is None else 'observed' if
                    all(abs(a-b)<=max(.0001,.002*b) for a,b in zip(actual,expected)) else 'missing')
            checks.append({'kind':'prop_dimensions','subject':subject['id'],'status':status,
                           'expected':expected,'measured':actual,'evidence':'evaluated_mesh_rest_vertices'})
    for frame in frames:
        objects={s['id']:s for s in frame.get('subjects',[])}
        time=frame.get('time',0)
        for ident,declared in declarations.items():
            if not declared.get('floorContact') or time>=declared.get('floorContactUntil',float('inf')):
                continue
            obj=objects.get(ident) or {}
            if obj.get('ownership') or obj.get('bodyAttachment') or obj.get('placedOn') or obj.get('parentId'):continue
            bounds=obj.get('meshBounds')
            ground=frame.get('groundHeight')
            distance=abs(bounds['min'][2]-ground) if bounds and ground is not None else None
            checks.append({'kind':'prop_ground_contact','subject':ident,'time':time,
                           'status':'unverified' if distance is None else 'observed' if distance<=.03 else 'missing',
                           'verticalError':distance})
        collisions={(r['subject'],r['target']) for r in frame.get('collisions',[])
                    if r.get('scope')=='support_contact' and r.get('classification')=='surface_intersection'}
        relations_at_time=[*relations]
        relations_at_time.extend({'subject':o['id'],'target':o['placedOn'],'kind':'supported_by'}
                                 for o in objects.values() if o.get('placedOn') and
                                 not any(r['kind']=='supported_by' and r['subject']==o['id'] and r['target']==o['placedOn']
                                         and (r.get('scope')!='initial' or time<=1/24) for r in relations))
        active_pairs = {(row['subject'], row['target']) for row in relations_at_time
                        if row.get('kind') == 'supported_by' and (row.get('scope') != 'initial' or time <= 1/24)}
        for actor_id, actor in objects.items():
            state = actor.get('state') or {}
            action = state.get('action')
            target = state.get('target')
            if (action in ('sit', 'sit_up', 'kneel', 'crouch', 'lie_down', 'lie_prone', 'stand_up')
                    and target in declarations and declarations[target].get('kind') == 'prop'
                    and state.get('phase', 1) >= .8 and (actor_id, target) not in active_pairs):
                relations_at_time.append({'subject': actor_id, 'target': target, 'kind': 'supported_by'})
        excluded=excluded_by_frame.get(frame.get('frame'),()) if excluded_by_frame else ()
        for ident in roles['protected']:
            if ident in excluded:continue
            obj=objects.get(ident)
            checks.append({'kind':'protected_visibility','subject':ident,'time':time,
                           'status':'observed' if obj and obj.get('rendered') is True else 'missing' if obj else 'unverified'})
        for relation in relations_at_time:
            if relation['subject'] in excluded or relation['target'] in excluded:continue
            if relation.get('scope')=='initial' and time>1/24:continue
            actor=objects.get(relation['subject']);target=objects.get(relation['target'])
            if relation.get('kind') in ('left_of','right_of','behind','in_front_of'):
                position=(actor or {}).get('worldPosition');destination=(target or {}).get('worldPosition')
                status='unverified'
                if position and destination:
                    axis=0 if relation['kind'] in ('left_of','right_of') else 1
                    angle=0;reference=relation.get('referenceFrame','world')
                    if reference=='screen':angle=plan['scenes'][0]['camera']['azimuth']
                    elif reference=='object':angle=(target or {}).get('worldYaw',0)
                    angle=_visibility_math.radians(angle)
                    if reference=='screen':
                        direction=[-_visibility_math.cos(angle),_visibility_math.sin(angle)] if axis==0 else [_visibility_math.sin(angle),_visibility_math.cos(angle)]
                    elif reference=='object':
                        direction=[_visibility_math.cos(angle),_visibility_math.sin(angle)] if axis==0 else [-_visibility_math.sin(angle),_visibility_math.cos(angle)]
                    else:direction=[1,0] if axis==0 else [0,1]
                    separation=sum((position[i]-destination[i])*direction[i] for i in range(2))
                    sign=-1 if relation['kind'] in ('left_of','behind') else 1
                    status='observed' if separation*sign>1e-5 else 'missing'
                checks.append({'kind':'spatial_relation','subject':relation['subject'],'target':relation['target'],
                               'relation':relation['kind'],'time':time,'status':status})
                continue
            if relation.get('kind')!='supported_by':continue
            if actor and actor.get('parentId'):
                continue
            if declarations.get(relation['subject'],{}).get('kind')=='prop' and actor:
                if actor.get('ownership') or actor.get('bodyAttachment'):
                    continue
                if actor.get('placedOn') and actor['placedOn']!=relation['target']:
                    continue
            state=(actor or {}).get('state') or {}
            if state.get('action') in ('jump','fly','fall') or state.get('posture') == 'fall':
                continue
            # The seat is the departure support. As the actor rises, the floor
            # contact check covers the feet instead of comparing them with the seat.
            seated_departure = (state.get('action') == 'stand_up'
                                and state.get('posture') == 'sit'
                                and state.get('target') == relation['target'])
            if seated_departure and state.get('phase', 0) > 0:
                if state['phase'] >= .8:
                    bounds = (actor or {}).get('meshBounds') or {}
                    ground = frame.get('groundHeight')
                    bottom = bounds.get('min')
                    distance = abs(bottom[2] - ground) if bottom and ground is not None else None
                    checks.append({'kind': 'stand_up_ground_contact', 'subject': relation['subject'],
                                   'time': time, 'departedSupport': relation['target'], 'verticalError': distance,
                                   'status': 'unverified' if distance is None else
                                             'observed' if distance <= .06 + 1e-8 else 'missing'})
                continue
            surface=(target or {}).get('supportSurface')
            point=(actor or {}).get('worldPosition')
            if declarations.get(relation['subject'],{}).get('kind')=='prop' and point:
                base=(actor or {}).get('worldBounds',{}).get('min')
                point=[*point[:2],base[2]] if base else None
            posture_contact = ('sit','sit_up','kneel','lie_down','lie_prone')
            if not seated_departure and (state.get('action') in ('crouch', 'stand_up')
                                         or state.get('posture') == 'crouch'):
                bounds = (actor or {}).get('meshBounds') or {}
                point = [*point[:2], bounds['min'][2]] if point and bounds.get('min') else None
            if (seated_departure or state.get('action') in posture_contact
                    or state.get('posture') in posture_contact and state.get('action') not in ('crouch', 'stand_up')):
                point=(actor or {}).get('postureContact')
                if not point and (state.get('action')=='sit' or state.get('posture')=='sit'):
                    # Older recorded samples used the nominal pelvis as their seat point.
                    point=(actor or {}).get('joints',{}).get('Pelvis')
            status='unverified';distance=None
            if point and surface and surface.get('planar',True) and surface.get('horizontal',True) and surface.get('height') is not None:
                distance=abs(point[2]-surface['height'])
                status='observed' if (target.get('rendered') is True and distance<=.06+1e-8
                    and _surface_contains(point,surface.get('footprint',[]))) else 'missing'
            intersection=(relation['subject'],relation['target']) in collisions
            release = confirmed_releases.get((relation['subject'], relation['target'], time))
            if (intersection and status == 'observed' and release is not None
                    and declarations[relation['subject']]['kind'] == 'prop'
                    and actor.get('placedOn') == relation['target']):
                placement_details[(relation['subject'], relation['target'], release)] = {
                    'subject':relation['subject'], 'target':relation['target'], 'time':release}
                intersection = False
            checks.append({'kind':'support_contact','subject':relation['subject'],'target':relation['target'],
                           'time':time,'status':'missing' if intersection else status,'verticalError':distance,
                           **({'reason':'support_mesh_intersection'} if intersection else {})})
    issues=[c for c in checks if c['status']!='observed']
    return {'passed':not issues,'status':'sampled' if checks else 'not_applicable',
            'checks':checks,'issues':issues,'placementDetails':list(placement_details.values()),'evidence':'evaluated_blender_geometry'}
