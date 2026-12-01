"""Deterministic proxy clearance and visibility-graph routing in the floor plane."""
import math as _nav_math
import heapq as _nav_heap
import re as _nav_re


def is_ground_surface(subject):
    return subject.get('kind')=='prop' and any(_nav_re.search(
        r'(?:^|[\s_])(?:floor|ground|바닥|지면)(?:$|[_ -](?:prop[_ -]|part[_ -])?\d+$)',
        str(subject.get(key,'')),_nav_re.I) for key in ('label','id'))


def actor_obstacle(subject,position,padding):
    theta=_nav_math.radians(subject['yaw']);c,s=_nav_math.cos(theta),_nav_math.sin(theta)
    half=([.25*subject['size'][2]]*2 if subject['kind']=='human' else [v/2 for v in subject['size'][:2]])
    return dict(id=subject['id'],position=position[:2],half=[v+padding for v in half],c=c,s=s)


def _nav_local(point,obstacle):
    dx,dy=point[0]-obstacle['position'][0],point[1]-obstacle['position'][1]
    return [obstacle['c']*dx+obstacle['s']*dy,-obstacle['s']*dx+obstacle['c']*dy]


def obstacle_contains(point,obstacle):
    return all(abs(v)<h-1e-7 for v,h in zip(_nav_local(point,obstacle),obstacle['half']))


def _nav_clear(a,b,obstacles):
    for obstacle in obstacles:
        p,q=_nav_local(a,obstacle),_nav_local(b,obstacle);lo,hi=0.,1.
        for x,y,h in zip(p,q,obstacle['half']):
            d=y-x;h-=1e-7
            if abs(d)<1e-12:
                if abs(x)>=h:lo,hi=1.,0.;break
            else:
                u,v=sorted(((-h-x)/d,(h-x)/d));lo=max(lo,u);hi=min(hi,v)
        if lo<hi and hi>0 and lo<1:return False
    return True


def route_actor(start,destination,obstacles):
    destination=destination[:];ignored=[]
    # An authored penetration is diagnosed, never fixed with an instant jump.
    usable=[]
    for obstacle in obstacles:
        if obstacle_contains(start,obstacle):ignored.append(obstacle['id'])
        else:usable.append(obstacle)
    for _ in range(max(1,len(usable)*2)):
        hits=[o for o in usable if obstacle_contains(destination,o)]
        if not hits:break
        o=hits[0];p=_nav_local(destination,o);axis=min(range(2),key=lambda i:o['half'][i]-abs(p[i]))
        p[axis]=_nav_math.copysign(o['half'][axis]+.02,p[axis] or 1)
        destination[:2]=[o['position'][0]+o['c']*p[0]-o['s']*p[1],o['position'][1]+o['s']*p[0]+o['c']*p[1]]
    nodes=[start[:],destination]
    for o in usable:
        for x,y in ((-1,-1),(-1,1),(1,-1),(1,1)):
            x*=o['half'][0]+.02;y*=o['half'][1]+.02
            p=[o['position'][0]+o['c']*x-o['s']*y,o['position'][1]+o['s']*x+o['c']*y,start[2]]
            if not any(obstacle_contains(p,other) for other in usable):nodes.append(p)
    queue=[(0.,0)];distance={0:0.};previous={}
    while queue:
        cost,i=_nav_heap.heappop(queue)
        if cost>distance[i]+1e-9:continue
        if i==1:
            path=[nodes[i]]
            while i: i=previous[i];path.append(nodes[i])
            return list(reversed(path)),ignored
        for j,p in enumerate(nodes):
            if i==j or not _nav_clear(nodes[i],p,usable):continue
            candidate=cost+_nav_math.dist(nodes[i],p)
            if candidate<distance.get(j,float('inf')):
                distance[j]=candidate;previous[j]=i;_nav_heap.heappush(queue,(candidate,j))
    return None,ignored


def timed_route(path,start,end):
    count=len(path)-1;minimum=1/24+1e-7
    if count>1 and end-start<count*minimum:return None
    lengths=[_nav_math.dist(a,b) for a,b in zip(path,path[1:])];total=sum(lengths) or 1.
    remaining=max(0,end-start-count*minimum);cursor=start;rows=[]
    for i,(point,length) in enumerate(zip(path[1:],lengths)):
        finish=end if i==count-1 else cursor+minimum+remaining*length/total
        rows.append((cursor,finish,point));cursor=finish
    return rows


def route_scene_tracks(plan,sampler):
    from copy import deepcopy
    from .actor_object_motion import sample_actor_objects
    result=deepcopy(plan);changes=[];warnings=[]
    people={s['id']:s for s in result['subjects'] if s['kind']=='human'}
    for track in sorted(plan['tracks'],key=lambda t:(t['start'],t['subject'])):
        actor=track['subject']
        if actor not in people or track['action'] not in ('walk','run','move','crouch'):continue
        start,end=track['start'],track['end'];current=sampler(result,actor,start)['position']
        if _nav_math.dist(current,track['position'])<.02:continue
        possession=sample_actor_objects(result,start)['objects'];obstacles=[]
        for subject in result['subjects']:
            key=subject['id']
            if key==actor or is_ground_surface(subject) or (subject['kind']=='prop' and (subject['size'][2]<.25 or
                    actor in possession.get(key,{}).get('owners',[]))):continue
            position=sampler(result,key,start)['position']
            obstacles.append(actor_obstacle(subject,position,.23*people[actor]['size'][2]))
        path,penetrations=route_actor(current,track['position'],obstacles)
        if penetrations:warnings.append({'reason':'initial_body_penetration','actor':actor,'obstacles':penetrations})
        if path is None:
            warnings.append({'reason':'authored_motion_route_unresolved','actor':actor,'start':start});continue
        if len(path)==2 and _nav_math.dist(path[-1],track['position'])<.001:continue
        timed=timed_route(path,start,end)
        if timed is None:
            warnings.append({'reason':'route_time_insufficient','actor':actor,'start':start,'end':end,'waypoints':path});continue
        replacement=[]
        for index,(a,b,point) in enumerate(timed):
            row=deepcopy(track);row.update(start=a,end=b,position=point)
            if track['action']=='crouch' and index<len(timed)-1:row['action']='walk'
            replacement.append(row)
        result['tracks']=[t for t in result['tracks'] if t!=track]+replacement
        result['tracks'].sort(key=lambda t:(t['start'],t['subject'],t.get('channel','')))
        changes.append({'reason':'authored_motion_routed','actor':actor,'start':start,'waypoints':path})
    return result,changes,warnings
