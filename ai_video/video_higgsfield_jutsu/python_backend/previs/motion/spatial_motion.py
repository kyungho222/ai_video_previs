"""Independent environments, spatial paths, and per-object progress schedules."""
from copy import deepcopy
import math
import re
from ai_video.video_higgsfield_jutsu.python_backend.previs.resources.spatial_motion import (
    spatial_path,
    spatial_project,
    motion_graph_sample,
)
from ai_video.video_higgsfield_jutsu.python_backend.previs.resources.road_motion import vehicle_path_sample
from ai_video.video_higgsfield_jutsu.python_backend.previs.resources.scene_props import (
    CATALOG,
    scene_prop_parts,
)

FOLLOW=re.compile(r'같은.{0,12}경로|동일.{0,12}경로|따라|대열|앞뒤.{0,15}간격|same\s+(?:path|route)|follow|convoy',re.I)
SEPARATE=re.compile(r'서로\s*다른.{0,8}경로|교차|차선\s*변경|추월|cross|lane\s*chang|overtak|different\s+(?:paths|routes)',re.I)
INTENTIONAL_HEADING=re.compile(r'드리프트|미끄러|옆으로|drift|slide|sideways',re.I)
KEEP_GAP=re.compile(r'간격.{0,10}유지|일정.{0,10}간격|constant.{0,10}(?:gap|distance)|maintain.{0,12}(?:gap|distance)',re.I)
SPATIAL_POLICY='grounded-requested-contact-v2'


def _sample_route(subject,tracks):
    keys=[dict(time=tracks[0]['start'],position=subject['position'][:])]
    for track in tracks:
        if track['start']>keys[-1]['time']+1e-6:keys.append(dict(time=track['start'],position=keys[-1]['position'][:]))
        keys.append(dict(time=track['end'],position=track['position'][:]))
    # Spatial interpolation uses arc stations, NEVER object timestamps.
    geometry=[dict(time=0.,position=keys[0]['position'][:])]
    for key in keys[1:]:
        distance=math.dist(geometry[-1]['position'],key['position'])
        if distance>1e-7:geometry.append(dict(time=geometry[-1]['time']+distance,position=key['position'][:]))
    if len(geometry)>1:
        length=geometry[-1]['time'];count=max(24,min(360,math.ceil(length*8)))
        points=[vehicle_path_sample(geometry,length*i/count)['position'] for i in range(count+1)]
    else:points=[keys[0]['position'][:],keys[0]['position'][:]]
    if math.dist(points[0],points[-1])<1e-6 and all(math.dist(p,points[0])<1e-6 for p in points):
        angle=math.radians(subject['yaw']);offset=max(subject['size'][:2])
        points=[[points[0][0]+math.sin(angle)*offset,points[0][1]-math.cos(angle)*offset,points[0][2]],
                [points[0][0]-math.sin(angle)*offset,points[0][1]+math.cos(angle)*offset,points[0][2]]]
    return keys,spatial_path(points)


def _shared_path(routes):
    # Reconstruct a spatial corridor from ALL route geometries, independent of clocks.
    direction=[sum(p['points'][-1][i]-p['points'][0][i] for p in routes) for i in (0,1)]
    length=math.hypot(*direction)
    if length<1e-7:return None
    forward=[v/length for v in direction];side=[-forward[1],forward[0]];projected=[]
    for path in routes:
        rows=[(sum(p[i]*forward[i] for i in (0,1)),sum(p[i]*side[i] for i in (0,1)),p[2]) for p in path['points']]
        if any(b[0]<a[0]-1e-6 for a,b in zip(rows,rows[1:])):return None
        projected.append(rows)
    low=min(r[0][0] for r in projected);high=max(r[-1][0] for r in projected);points=[]
    for index in range(161):
        station=low+(high-low)*index/160;cross=[]
        for rows in projected:
            a,b=next(((a,b) for a,b in zip(rows,rows[1:]) if a[0]-1e-7<=station<=b[0]+1e-7),(rows[-2],rows[-1]))
            if station<rows[0][0]:a,b=rows[:2]
            # All geometric routes contribute over the common range. Extrapolated
            # endpoint tangents avoid a discontinuity when one route ends first.
            u=(station-a[0])/max(b[0]-a[0],1e-9)
            cross.append((a[1]+u*(b[1]-a[1]),a[2]+u*(b[2]-a[2])))
        if cross:
            lateral=sum(r[0] for r in cross)/len(cross);z=sum(r[1] for r in cross)/len(cross)
            points.append([forward[i]*station+side[i]*lateral for i in (0,1)]+[z])
    return spatial_path(points)


def build_motion_graph(design,supports,request):
    value=deepcopy(design);value.pop('motionGraph',None)
    for subject in value['subjects']:
        for field in ('vehiclePath','roadSupport','travelFacing','roadPath','roadPaths','roadWidth'):subject.pop(field,None)
    objects={s['id']:s for s in value['subjects']};changes=[];warnings=[]
    graph={'version':1,'policy':SPATIAL_POLICY,'interpolation':'piecewise-linear spatial paths; monotone cubic progress with harmonic interior slopes and endpoint secants; heading from full velocity',
           'environments':[],'paths':[],'motions':[],'relations':[],'planningIssues':[]}
    authored=value.get('spatialPlan')
    if authored and not any(authored.get(k) for k in ('environments','paths','motions')):authored=None
    if authored:
        graph.update(deepcopy(authored));graph['version']=1
        for env in graph['environments']:
            env['source']='authored_environment'
            obj=objects[env['objectId']]
            # A base-vs-top ambiguity is deterministic. An arbitrary declared
            # floating elevation remains invalid and must not be normalized away.
            if env['kind']=='plane' and abs(env['surfaceZ']-obj['position'][2])<1e-7:
                from ai_video.video_higgsfield_jutsu.python_backend.previs.planning.scene_state import support_top
                top=support_top(obj);base=env['surfaceZ']
                paths=[p for p in graph['paths'] if p['environmentId']==env['id']]
                if paths and all(abs(p[2]-base)<1e-7 for path in paths for p in path['points']) and abs(top-base)>1e-7:
                    env['surfaceZ']=top
                    for path in paths:
                        for point in path['points']:point[2]=top
                    changes.append(dict(environmentId=env['id'],reason='base_anchor_to_support_surface',before=base,after=top))
            if env['kind']=='plane':
                obj=objects[env['objectId']];x,y=obj['position'][:2];w,d=obj['size'][:2];env['bounds']=[x-w/2,y-d/2,x+w/2,y+d/2]
        for path in graph['paths']:path.update(spatial_path(path['points']))
        for motion in graph['motions']:
            path=next(p for p in graph['paths'] if p['id']==motion['pathId']);motion['environmentId']=path['environmentId']
            motion.setdefault('headingOffset',0)
    else:
        candidates={}
        road_ids=[s['id'] for s in value['subjects'] if s['kind']=='prop' and scene_prop_parts(s.get('label'))==CATALOG['road'][1]]
        phases={}
        for subject in value['subjects']:
            tracks=sorted((t for t in value['tracks'] if t['subject']==subject['id'] and t.get('channel','movement') in ('movement','legacy')),key=lambda t:t['start'])
            if not tracks or any(t['action'] not in ('move','walk','run','idle','turn') for t in tracks):continue
            targets={r['target'] for r in supports if r.get('subject')==subject['id'] and r.get('target') in objects}
            if not targets and len(road_ids)==1 and subject['id'] not in road_ids:targets={road_ids[0]}
            if len(targets)!=1:continue
            support=objects[next(iter(targets))]
            if any(t['subject']==support['id'] and t['position']!=support['position'] for t in value['tracks']):
                graph['planningIssues'].append(dict(kind='moving_support_unresolved',objects=[subject['id'],support['id']],severity='core'));continue
            from ai_video.video_higgsfield_jutsu.python_backend.previs.planning.scene_state import support_top
            z=support_top(support)
            subject['position'][2]=z
            for track in tracks:track['position'][2]=z
            keys,path=_sample_route(subject,tracks)
            phases[subject['id']]=[dict(start=t['start'],end=t['end']) for t in tracks if t['action']=='turn']
            candidates.setdefault(support['id'],[]).append((subject,keys,path))
        for support_id,rows in candidates.items():
            support=objects[support_id];corridor=scene_prop_parts(support.get('label'))==CATALOG['road'][1]
            env={'id':'env_'+support_id,'objectId':support_id,'kind':'corridor' if corridor else 'plane',
                 'surfaceZ':rows[0][1][0]['position'][2],'width':max(.1,min(support['size'][:2])),
                 'source':'all_routes_envelope' if corridor else 'authored_support_geometry'}
            x,y=support['position'][:2];w,d=support['size'][:2];env['bounds']=[x-w/2,y-d/2,x+w/2,y+d/2]
            graph['environments'].append(env)
            shared=len(rows)>1 and FOLLOW.search(request) and not SEPARATE.search(request)
            common=_shared_path([r[2] for r in rows]) if shared else None
            if shared and common is None:
                graph['planningIssues'].append(dict(kind='shared_route_geometry_unresolved',objects=[r[0]['id'] for r in rows],severity='core'))
            if common:
                common.update(id='path_'+support_id,environmentId=env['id']);graph['paths'].append(common)
            for index,(subject,keys,route) in enumerate(rows):
                path=common or dict(route,id='path_'+support_id+'_'+str(index),environmentId=env['id'])
                if not common:graph['paths'].append(path)
                is_vehicle=scene_prop_parts(subject.get('label'))==CATALOG['car'][1]
                progress=[dict(time=k['time'],distance=spatial_project(path,k['position'])['distance'],lateral=0.) for k in keys]
                motion=dict(objectId=subject['id'],environmentId=env['id'],pathId=path['id'],keys=progress,
                            orientation='tangent' if is_vehicle and not INTENTIONAL_HEADING.search(request) else 'authored',headingOffset=0.)
                if phases.get(subject['id']):motion['authoredIntervals']=phases[subject['id']]
                if re.search(r'후진|reverse|backwards',request,re.I):motion['orientation']='authored'
                graph['motions'].append(motion)
            if common:
                bound=[m for m in graph['motions'] if m['environmentId']==env['id']]
                bound.sort(key=lambda m:m['keys'][0]['distance'],reverse=True);leader=bound[0]
                original={m['objectId']:m['keys'][0]['distance'] for m in bound}
                for prior,motion in zip(bound,bound[1:]):
                    gap=original[leader['objectId']]-original[motion['objectId']]
                    if KEEP_GAP.search(request):motion['keys']=[dict(time=k['time'],distance=k['distance']-gap,lateral=0.) for k in leader['keys']]
                    pair_gap=original[prior['objectId']]-original[motion['objectId']]
                    graph['relations'].append(dict(subject=motion['objectId'],target=prior['objectId'],kind='follow',**({'gap':pair_gap} if KEEP_GAP.search(request) else {}),
                        minGap=(objects[prior['objectId']]['size'][1]+objects[motion['objectId']]['size'][1])*.55))
    for env in graph['environments']:
        surface=objects[env['objectId']];paths=[p for p in graph['paths'] if p['environmentId']==env['id']]
        env['objectPose']={k:deepcopy(surface[k]) for k in ('position','size','yaw')}
        if env['kind']=='corridor' and paths:
            # Environment geometry persists regardless of object clocks. Extend ends
            # by the largest bound footprint so roots at endpoints remain supported.
            extension=0 if env['source']=='authored_environment' else max((max(objects[m['objectId']]['size'][:2]) for m in graph['motions'] if m['environmentId']==env['id']),default=1)
            drawing=[]
            geometry_paths=[spatial_path(p) for p in env.get('centerlines',[])] or paths
            for p in geometry_paths:
                pts=deepcopy(p['points'])
                for end,neighbor in ((0,1),(-1,-2)):
                    dx,dy=pts[end][0]-pts[neighbor][0],pts[end][1]-pts[neighbor][1];norm=math.hypot(dx,dy)
                    if norm and extension>1e-8:
                        extra=[pts[end][0]+dx/norm*extension,pts[end][1]+dy/norm*extension,env['surfaceZ']]
                        if end==0:pts.insert(0,extra)
                        else:pts.append(extra)
                drawing.append(pts)
            surface['roadPaths']=drawing;surface['roadPath']=drawing[0];surface['roadWidth']=env['width']
            env['surfacePaths']=deepcopy(drawing)
            all_points=[p for path in drawing for p in path];env['bounds']=[min(p[0] for p in all_points)-env['width']/2,min(p[1] for p in all_points)-env['width']/2,max(p[0] for p in all_points)+env['width']/2,max(p[1] for p in all_points)+env['width']/2]
    from ai_video.video_higgsfield_jutsu.python_backend.previs.motion.requested_contacts import attach_requested_contacts
    attach_requested_contacts(value,graph,request,changes)
    for motion in graph['motions']:
        obj=objects[motion['objectId']];sample=motion_graph_sample(graph,obj['id'],motion['keys'][0]['time'])
        obj['position']=sample['position']
        if sample['yaw'] is not None:obj['yaw']=sample['yaw']
        # Keep legacy metadata readable, but the graph is the runtime authority.
        if scene_prop_parts(obj.get('label'))==CATALOG['car'][1]:
            obj['vehiclePath']=[dict(time=k['time'],position=motion_graph_sample(graph,obj['id'],k['time'])['position']) for k in motion['keys']]
            obj['roadSupport']=next(e['objectId'] for e in graph['environments'] if e['id']==motion['environmentId'])
            obj['travelFacing']=motion['orientation']=='tangent'
        changes.append(dict(subject=obj['id'],reason='environment_path_progress_bound',pathId=motion['pathId']))
    if graph['motions'] or graph['planningIssues']:value['motionGraph']=graph
    return value,dict(changes=changes,warnings=warnings,aiCalls=0)


def spatial_graph_issues(graph,objects,duration,*,authored=False):
    """Reject malformed references/timing before any Blender mutation."""
    errors=[]
    def fail(message):errors.append({'path':'spatialPlan' if authored else 'motionGraph','message':message})
    if not isinstance(graph,dict):return [{'path':'motionGraph','message':'graph must be an object'}]
    def rows(key):
        result=graph.get(key)
        if not isinstance(result,list) or len(result)>64 or any(not isinstance(r,dict) for r in result):fail(key+' must be a bounded array of objects');return []
        return result
    environments=rows('environments');paths=rows('paths');motions=rows('motions')
    def index(rows,key):
        values=[r.get(key) for r in rows]
        if any(not isinstance(v,str) or not v for v in values) or len(set(v for v in values if isinstance(v,str)))!=len(values):fail('unique nonempty '+key+' required')
        return {r[key]:r for r in rows if isinstance(r.get(key),str)}
    envs=index(environments,'id');routes=index(paths,'id');index(motions,'objectId')
    finite=lambda x:type(x) in (int,float) and math.isfinite(x)
    for env in environments:
        if not isinstance(env.get('objectId'),str) or env.get('objectId') not in objects:fail('environment object does not exist')
        if env.get('kind') not in ('plane','corridor'):fail('unknown environment kind')
        if not finite(env.get('width')) or not .05<=env['width']<=100:fail('invalid environment width')
        if not finite(env.get('surfaceZ')) or not 0<=env['surfaceZ']<=100:fail('invalid support surface height')
        if env.get('centerlines'):
            lines=env['centerlines']
            if not isinstance(lines,list) or len(lines)>48 or any(not isinstance(line,list) or not 2<=len(line)<=1442
                or any(not isinstance(p,list) or len(p)!=3 or any(not finite(v) or abs(v)>100 for v in p) for p in line) for line in lines):fail('invalid environment centerlines')
    for path in paths:
        if not isinstance(path.get('environmentId'),str) or path.get('environmentId') not in envs:fail('path environment does not exist')
        points=path.get('points')
        if not isinstance(points,list) or not 2<=len(points)<=1442 or any(not isinstance(p,list) or len(p)!=3 or any(not finite(x) or abs(x)>100 for x in p) for p in points):fail('invalid path points');continue
        if sum(math.dist(a,b) for a,b in zip(points,points[1:]))<1e-6:fail('path must have nonzero spatial extent')
    for motion in motions:
        if not isinstance(motion.get('objectId'),str) or motion.get('objectId') not in objects:fail('motion object does not exist')
        if not isinstance(motion.get('pathId'),str) or motion.get('pathId') not in routes:fail('motion path does not exist')
        if motion.get('orientation') not in ('authored','tangent'):fail('invalid orientation mode')
        if 'headingOffset' in motion and (not finite(motion['headingOffset']) or abs(motion['headingOffset'])>720):fail('invalid heading offset')
        keys=motion.get('keys');last=-1
        route=routes.get(motion.get('pathId')) if isinstance(motion.get('pathId'),str) else None
        route_length=None
        if route and isinstance(route.get('points'),list) and all(isinstance(p,list) and len(p)==3 and all(finite(x) for x in p) for p in route['points']):
            route_length=sum(math.dist(a,b) for a,b in zip(route['points'],route['points'][1:]))
        if not isinstance(keys,list) or not 2<=len(keys)<=162:fail('invalid motion timing keys');continue
        for key in keys:
            if not isinstance(key,dict) or any(not finite(key.get(k,0 if k=='lateral' else None)) for k in ('time','distance','lateral')):fail('invalid progress key');continue
            if not 0<=key['time']<=duration or key['time']<=last:fail('strictly increasing bounded motion times required')
            last=key['time']
            if abs(key['distance'])>500 or abs(key.get('lateral',0))>100:fail('invalid progress or lateral offset')
            if route_length is not None and not -.0001<=key['distance']<=route_length+.0001:fail('motion progress exceeds the spatial path; endpoint clamping is not a valid repair')
    return errors
