"""Shared spatial graph mathematics and measured core spatial checks (no Blender APIs)."""
import math as _space_math


def spatial_path(points):
    clean=[]
    for p in points:
        if not clean or _space_math.dist(clean[-1],p)>1e-7:clean.append(list(p))
    if len(clean)<2:clean=[clean[0], [clean[0][0],clean[0][1]+.1,clean[0][2]]]
    lengths=[0.]
    for a,b in zip(clean,clean[1:]):lengths.append(lengths[-1]+_space_math.dist(a,b))
    return {'points':clean,'lengths':lengths,'length':lengths[-1]}


def spatial_project(path,position):
    best=(float('inf'),0.,0.)
    for i,(a,b) in enumerate(zip(path['points'],path['points'][1:])):
        dx,dy=b[0]-a[0],b[1]-a[1];length=_space_math.hypot(dx,dy)
        if length<1e-8:continue
        u=max(0.,min(1.,((position[0]-a[0])*dx+(position[1]-a[1])*dy)/(length*length)))
        x,y=a[0]+u*dx,a[1]+u*dy;distance=_space_math.hypot(position[0]-x,position[1]-y)
        lateral=((position[0]-x)*(-dy)+(position[1]-y)*dx)/length
        if distance<best[0]:best=(distance,path['lengths'][i]+u*(path['lengths'][i+1]-path['lengths'][i]),lateral)
    return {'error':best[0],'distance':best[1],'lateral':best[2]}


def spatial_path_sample(path,distance,lateral=0.):
    d=max(0.,min(path['length'],distance));lengths=path['lengths']
    index=next((i for i in range(len(lengths)-1) if d<=lengths[i+1]),len(lengths)-2)
    a,b=path['points'][index:index+2];span=lengths[index+1]-lengths[index]
    u=(d-lengths[index])/max(span,1e-9)
    # Blend neighboring segment directions to avoid heading jumps at polyline knots.
    def direction(i):
        p,q=path['points'][max(0,i):max(0,i)+2];dx,dy=q[0]-p[0],q[1]-p[1];l=max(_space_math.hypot(dx,dy),1e-9)
        return [dx/l,dy/l]
    current=direction(index);previous=direction(max(0,index-1));following=direction(min(len(lengths)-2,index+1))
    v=[(previous[i]+current[i])*(1-u)+(current[i]+following[i])*u for i in range(2)]
    norm=max(_space_math.hypot(*v),1e-9);dx,dy=v[0]/norm,v[1]/norm
    p=[a[i]+u*(b[i]-a[i]) for i in range(3)];p[0]-=dy*lateral;p[1]+=dx*lateral
    return {'position':p,'yaw':_space_math.degrees(_space_math.atan2(-dx,dy))}


def motion_graph_sample(graph,object_id,time):
    motion=next((m for m in graph.get('motions',[]) if m['objectId']==object_id),None)
    if motion is None:return None
    path=next(p for p in graph['paths'] if p['id']==motion['pathId'])
    keys=[{'time':k['time'],'position':[k['distance'],k.get('lateral',0),0]} for k in motion['keys']]
    # Same monotone coordinate interpolation used by the legacy single-object route.
    sampler=globals().get('vehicle_path_sample')
    if sampler is None:
        from .road_motion import vehicle_path_sample as sampler
    state=sampler(keys,time)
    distance,lateral=state['position'][:2];sample=spatial_path_sample(path,distance,lateral)
    yaw=sample['yaw']
    # Face the full executed velocity, including lane changes and lateral offsets.
    positions=[]
    for t in (time-.001,time+.001):
        s=sampler(keys,t)['position'];positions.append(spatial_path_sample(path,s[0],s[1])['position'])
    dx,dy=[positions[1][i]-positions[0][i] for i in (0,1)]
    if _space_math.hypot(dx,dy)>1e-9:yaw=_space_math.degrees(_space_math.atan2(-dx,dy))
    sample.update(distance=distance,lateral=lateral,speed=state['velocity'][0],pathId=path['id'],environmentId=motion['environmentId'])
    sample['yaw']=yaw+motion.get('headingOffset',0) if motion['orientation']=='tangent' else None
    if any(r['start']<=time<r['end'] for r in motion.get('authoredIntervals',[])):sample['yaw']=None
    for hold in motion.get('headingHolds',[]):
        if hold['start']<=time<=hold['end']:sample['yaw']=hold['yaw']
    return sample


def _spatial_boxes_overlap(a,b,sa,sb):
    # Separating axis test of actual root-oriented footprints; people use torso width.
    def box(row,s):
        angle=_space_math.radians(row.get('yaw',0));c,sn=_space_math.cos(angle),_space_math.sin(angle)
        axes=[(c,sn),(-sn,c)];half=[v*.47 for v in s['size'][:2]]
        if s['kind']=='human':half=[.20*s['size'][2],.16*s['size'][2]]
        return axes,half
    aa,ha=box(a,sa);ab,hb=box(b,sb);delta=[b['position'][i]-a['position'][i] for i in range(2)]
    for axis in aa+ab:
        projection=abs(sum(x*y for x,y in zip(delta,axis)))
        radius=sum(h*abs(sum(x*y for x,y in zip(v,axis))) for h,v in zip(ha,aa))+sum(h*abs(sum(x*y for x,y in zip(v,axis))) for h,v in zip(hb,ab))
        if projection>=radius:return False
    return abs(a['position'][2]-b['position'][2])<max(sa['size'][2],sb['size'][2])*.7


def spatial_contact_depth(a,b,sa,sb):
    """Signed rigid OBB penetration: zero is surface contact, negative is separation."""
    def box(row,s):
        angle=_space_math.radians(row.get('yaw',0));c,n=_space_math.cos(angle),_space_math.sin(angle)
        return [(c,n),(-n,c)],[v/2 for v in s['size'][:2]]
    aa,ha=box(a,sa);ab,hb=box(b,sb);delta=[b['position'][i]-a['position'][i] for i in (0,1)];overlaps=[]
    for axis in aa+ab:
        radius=sum(h*abs(sum(x*y for x,y in zip(v,axis))) for h,v in zip(ha,aa))+sum(h*abs(sum(x*y for x,y in zip(v,axis))) for h,v in zip(hb,ab))
        overlaps.append(radius-abs(sum(x*y for x,y in zip(delta,axis))))
    overlaps.append(min(a['position'][2]+sa['size'][2],b['position'][2]+sb['size'][2])-max(a['position'][2],b['position'][2]))
    return min(overlaps)


def spatial_hull(points):
    points=sorted(set((p[0],p[1]) for p in points))
    if len(points)<3:return [list(p) for p in points]
    def cross(a,b,c):return (b[0]-a[0])*(c[1]-a[1])-(b[1]-a[1])*(c[0]-a[0])
    def half(rows):
        result=[]
        for p in rows:
            while len(result)>1 and cross(result[-2],result[-1],p)<=0:result.pop()
            result.append(p)
        return result
    return [list(p) for p in half(points)[:-1]+half(reversed(points))[:-1]]


def spatial_polygon_contains(polygon,point,tolerance=.01):
    # Convex support footprints come from evaluated top-surface mesh corners.
    if len(polygon)<3:return False
    area=abs(sum(a[0]*b[1]-b[0]*a[1] for a,b in zip(polygon,polygon[1:]+polygon[:1])))
    if area<1e-10:return False
    sign=None
    for a,b in zip(polygon,polygon[1:]+polygon[:1]):
        dx,dy=b[0]-a[0],b[1]-a[1];cross=dx*(point[1]-a[1])-dy*(point[0]-a[0])
        if abs(cross)<=tolerance*max(_space_math.hypot(dx,dy),1e-9):continue
        current=cross>0
        if sign is not None and current!=sign:return False
        sign=current
    return True


def audit_motion_frame(plan,time,measured,issues,previous=None):
    graph=plan.get('motionGraph') or {};objects={s['id']:s for s in plan['subjects']}
    expected={};tolerance=.05
    def issue(kind,ids,**detail):issues.append({'kind':kind,'objects':ids,'time':round(time,6),'severity':'core',**detail})
    for env in graph.get('environments',[]):
        observed=measured.get(env['objectId']);pose=env.get('objectPose')
        if observed and pose and (_space_math.dist(observed['position'],pose['position'])>.02 or abs((observed.get('yaw',0)-pose['yaw']+180)%360-180)>1
                or observed.get('size') and max(abs(x-y) for x,y in zip(observed['size'],pose['size']))>.002):
            issue('environment_transform_changed',[env['objectId']])
    for motion in graph.get('motions',[]):
        ident=motion['objectId'];row=measured.get(ident)
        if row is None:issue('missing_execution_object',[ident]);continue
        sample=motion_graph_sample(graph,ident,time);expected[ident]=sample
        position=row['position'];environment=next(e for e in graph['environments'] if e['id']==motion['environmentId'])
        path=next(p for p in graph['paths'] if p['id']==motion['pathId'])
        error=_space_math.dist(position,sample['position'])
        if error>tolerance:issue('path_deviation',[ident],error=round(error,4))
        footprint=row.get('footprint')
        if not footprint:
            # Pure-data callers still use the entire oriented rigid footprint.
            width,depth=objects[ident]['size'][:2]
            if objects[ident]['kind']=='human':width=depth=.4*objects[ident]['size'][2]
            angle=_space_math.radians(row.get('yaw',0));c,s=_space_math.cos(angle),_space_math.sin(angle)
            footprint=[[position[0]+c*x-s*y,position[1]+s*x+c*y] for x in (-width/2,width/2) for y in (-depth/2,depth/2)]
        observed_environment=measured.get(environment['objectId'])
        if not observed_environment or 'surfaceTop' not in observed_environment:
            issue('missing_environment_evidence',[environment['objectId']])
        elif abs(observed_environment['surfaceTop']-environment['surfaceZ'])>.02:
            issue('environment_surface_mismatch',[environment['objectId']],expected=environment['surfaceZ'],observed=observed_environment['surfaceTop'])
        if environment['kind']=='corridor':
            polygons=(observed_environment or {}).get('surfacePolygons')
            if polygons:inside=all(any(spatial_polygon_contains(p,corner) for p in polygons) for corner in footprint)
            else:
                surfaces=[spatial_path(p) for p in environment.get('surfacePaths',[])] or [p for p in graph['paths'] if p['environmentId']==environment['id']]
                inside=all(min(spatial_project(p,corner)['error'] for p in surfaces)<=environment['width']/2+.02 for corner in footprint)
        else:
            polygons=(observed_environment or {}).get('surfacePolygons')
            polygon=(observed_environment or {}).get('surfacePolygon')
            if polygons:inside=all(any(spatial_polygon_contains(face,p) for face in polygons) for p in footprint)
            elif polygon:inside=all(spatial_polygon_contains(polygon,p) for p in footprint)
            else:inside=False
        if not inside:issue('outside_environment',[ident,environment['objectId']])
        actual_surface=(observed_environment or {}).get('surfaceTop',environment['surfaceZ'])
        gap=abs(row.get('bottomZ',position[2])-actual_surface)
        if gap>max(.06,objects[ident]['size'][2]*.08):issue('support_gap',[ident,environment['objectId']],error=round(gap,4))
        if sample['yaw'] is not None:
            delta=abs((row.get('yaw',0)-sample['yaw']+180)%360-180)
            if delta>12:issue('heading_path_mismatch',[ident],degrees=round(delta,3))
        if previous and ident in previous.get('objects',{}):
            dt=time-previous['time'];prior=previous['objects'][ident]
            wanted=motion_graph_sample(graph,ident,previous['time'])
            actual_delta=[position[i]-prior['position'][i] for i in range(3)]
            expected_delta=[sample['position'][i]-wanted['position'][i] for i in range(3)]
            if _space_math.dist(actual_delta,expected_delta)>.08:issue('temporal_discontinuity',[ident])
    ids=list(expected)
    for i,a in enumerate(ids):
        for b in ids[i+1:]:
            contact=next((e for e in graph.get('contactEvents',[]) if set(e['objects'])=={a,b} and e['start']-e.get('onsetTolerance',0)<=time<=e['end']),None)
            depth=spatial_contact_depth(measured[a],measured[b],objects[a],objects[b])
            if contact and depth>contact['maxPenetration']:
                issue('contact_penetration',[a,b],depth=round(depth,4),eventId=contact['id'])
            elif contact and depth>=-contact['tolerance']:
                issues.append(dict(kind='requested_contact_observed',objects=[a,b],time=round(time,6),severity='evidence',eventId=contact['id'],depth=round(depth,4)))
            elif _spatial_boxes_overlap(measured[a],measured[b],objects[a],objects[b]):issue('object_collision',[a,b])
            if previous and a in previous['objects'] and b in previous['objects']:
                pa,pb=previous['objects'][a],previous['objects'][b]
                origin=[pa['position'][i]-pb['position'][i] for i in (0,1)]
                change=[(measured[a]['position'][i]-measured[b]['position'][i])-origin[i] for i in (0,1)]
                norm=sum(x*x for x in change);u=max(0,min(1,-sum(x*y for x,y in zip(origin,change))/max(norm,1e-12)))
                def between(old,new):return {'position':[x+(y-x)*u for x,y in zip(old['position'],new['position'])],
                    'yaw':old.get('yaw',0)+((new.get('yaw',0)-old.get('yaw',0)+180)%360-180)*u}
                if not contact and _spatial_boxes_overlap(between(pa,measured[a]),between(pb,measured[b]),objects[a],objects[b]):issue('swept_object_collision',[a,b])
                if contact and spatial_contact_depth(between(pa,measured[a]),between(pb,measured[b]),objects[a],objects[b])>contact['maxPenetration']:
                    issue('contact_swept_penetration',[a,b],eventId=contact['id'])
    for relation in graph.get('relations',[])+graph.get('requestedRelations',[]):
        a,b=relation['subject'],relation['target']
        if a in expected and b in expected:
            path=next(p for p in graph['paths'] if p['id']==expected[a]['pathId'])
            gap=spatial_project(path,measured[b]['position'])['distance']-spatial_project(path,measured[a]['position'])['distance']
            if gap<relation.get('minGap',0) or abs(gap-relation.get('gap',gap))>max(.1,relation.get('gap',0)*.08):issue('following_order_or_gap',[a,b],gap=round(gap,4))


def summarize_motion_audit(issues,frames,planning_issues=(),contact_events=()):
    groups={}
    contacts=[]
    for event in contact_events:
        observed=[r for r in issues if r.get('eventId')==event['id'] and r.get('severity')=='evidence']
        contacts.append(dict(eventId=event['id'],objects=event['objects'],status='observed' if observed else 'missing',
                             firstContactTime=observed[0]['time'] if observed else None,lastContactTime=observed[-1]['time'] if observed else None))
        if not observed and event.get('required'):issues=issues+[dict(kind='required_contact_missing',objects=event['objects'],severity='core',eventId=event['id'])]
    for row in list(planning_issues)+issues:
        if row.get('severity')=='evidence':continue
        key=(row['kind'],tuple(row.get('objects',[])))
        item=groups.setdefault(key,{**row,'firstTime':row.get('time'),'lastTime':row.get('time'),'occurrences':0})
        item['occurrences']+=1;item['lastTime']=row.get('time')
    return {'version':1,'passed':not groups,'status':'passed' if not groups else 'failed','issues':list(groups.values()),
            'frames':frames,'source':'evaluated_world_geometry','contacts':contacts,'checks':['path','environment','support','heading','collision','following','continuity','requested_contact']}
