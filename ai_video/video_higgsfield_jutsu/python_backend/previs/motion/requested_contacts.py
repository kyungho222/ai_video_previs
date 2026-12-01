"""Evidence-scoped rigid contact planning; never disables general collision checks."""
from copy import deepcopy
import math
import re
from ai_video.video_higgsfield_jutsu.python_backend.previs.resources.spatial_motion import spatial_project,spatial_path_sample

POSITIVE=re.compile(r'충돌(?:한다|하는|할|합니다)|정면충돌|접촉(?:한다|하는)|collid(?:e|es|ing)|\bcrash(?:es|ing)?\b|head.on.{0,15}(?:collision|impact)',re.I)
NEGATIVE=re.compile(r'(?:충돌|접촉)\s*(?:직전|전|하지|없)|(?:충돌|접촉)(?:을|은|는)?\s*(?:피하|피한다|금지|않)|'
                    r'(?:충돌|접촉).{0,8}뻔|(?:avoid|prevent|before|almost|near.miss|\bno\b|without).{0,12}(?:collid\w*|collision|impact|crash\w*)',re.I)


def attach_requested_contacts(value,graph,request,changes):
    evidence=next((s.strip() for s in re.split(r'[\n.!?]+',request) if POSITIVE.search(s) and not NEGATIVE.search(s)),None)
    if not evidence:return
    objects={s['id']:s for s in value['subjects']};motions={m['objectId']:m for m in graph['motions']};paths={p['id']:p for p in graph['paths']}
    events=[]
    for index,shot in enumerate(value.get('scenes',[])):
        description=shot.get('description','')
        if not POSITIVE.search(description) or NEGATIVE.search(description):continue
        pair=[i for i in shot['camera']['focus'] if i in motions]
        if len(pair)!=2:continue  # Ambiguous participants require explicit planning.
        end=shot['end']
        for later in value['scenes'][index+1:]:
            if not re.search(r'사고\s*직후|정지|멈|rest|stop|after\s+(?:impact|collision)',later.get('description',''),re.I):break
            end=later['end']
        tolerance=max(.005,min(.03,min(min(objects[i]['size'][:2]) for i in pair)*.04))
        event=dict(id='contact_'+str(len(events)),objects=pair,start=shot['start'],end=end,kind='impact',required=True,
                   maxPenetration=tolerance,tolerance=tolerance,onsetTolerance=1/24,evidence=evidence,source='positive_user_request_and_scene_window')
        events.append(event)
        # Recover only geometrically unambiguous opposing rigid approaches.
        a,b=[paths[motions[i]['pathId']] for i in pair];ends=[a['points'][-1],b['points'][-1]]
        if math.dist(ends[0],ends[1])>tolerance:continue
        dirs=[]
        for path in (a,b):
            dx,dy=[path['points'][-1][i]-path['points'][-2][i] for i in (0,1)];norm=math.hypot(dx,dy)
            dirs.append([dx/max(norm,1e-9),dy/max(norm,1e-9)])
        if sum(x*y for x,y in zip(*dirs))>-.95:continue
        center=[sum(p[i] for p in ends)/2 for i in range(3)]
        for ident,path,direction in zip(pair,(a,b),dirs):
            motion=motions[ident];obj=objects[ident]
            if motion['orientation']!='tangent':continue
            extent=obj['size'][1]/2
            target=[center[0]-direction[0]*extent,center[1]-direction[1]*extent,center[2]]
            projection=spatial_project(path,target)
            if projection['error']>tolerance:continue
            distance=projection['distance'];old=deepcopy(motion['keys']);start=event['start']
            times={k['time'] for k in old}|{t[k] for t in value['tracks'] if t['subject']==ident for k in ('start','end')}|{start,end}
            times=sorted(t for t in times if old[0]['time']<=t<=value['scenes'][-1]['end'])
            from ai_video.video_higgsfield_jutsu.python_backend.previs.resources.road_motion import vehicle_path_sample
            source=[dict(time=k['time'],position=[k['distance'],k.get('lateral',0),0]) for k in old]
            clearance=max(tolerance*2,obj['size'][1]*.05)
            recoil=bool(re.search(r'밀려|반동|튕|recoil|rebound|bounce',request,re.I));recoil_end=min(end,start+.35)
            if recoil:times=sorted(set(times)|{recoil_end})
            keys=[]
            for time in times:
                raw=vehicle_path_sample(source,time)['position']
                progress=min(raw[0],max(0,distance-clearance)) if time<start else distance
                if recoil and time>=recoil_end:progress=max(0,distance-obj['size'][1]*.05)
                keys.append(dict(time=time,distance=progress,lateral=raw[1]))
            motion['keys']=keys
            yaw=spatial_path_sample(path,distance)['yaw']+motion.get('headingOffset',0)
            motion.setdefault('headingHolds',[]).append(dict(start=start,end=end,yaw=yaw))
            changes.append(dict(subject=ident,reason='rigid_contact_time_and_surface_endpoint',eventId=event['id'],before=old,after=deepcopy(keys)))
    if events:graph['contactEvents']=events
