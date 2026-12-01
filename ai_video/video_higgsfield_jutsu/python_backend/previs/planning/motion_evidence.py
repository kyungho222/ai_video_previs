"""Restore schedules only from existing coordinates, keyframes and authored beats."""
from copy import deepcopy
import math
from ai_video.video_higgsfield_jutsu.python_backend.previs.resources.spatial_motion import spatial_path, spatial_project


def recover_motion_sources(design,duration):
    value=deepcopy(design);changes=[];unresolved=[]
    objects={s['id']:s for s in value.get('subjects',[]) if isinstance(s,dict) and isinstance(s.get('id'),str)}
    vector=lambda p:isinstance(p,list) and len(p)==3 and all(type(v) in (int,float) and math.isfinite(v) for v in p)
    tracks=value.get('tracks',[])
    if not isinstance(tracks,list):return value,dict(changes=[],unresolved=['invalid_tracks'],aiCalls=0)
    # Keyframes may be supplied globally or on an object; preserve source in the
    # raw model response and record every conversion in normalizationChanges.
    keys=list(value.pop('keyframes',[]) or [])
    for subject in objects.values():
        for key in subject.pop('keyframes',[]) or []:keys.append(dict(key,subject=subject['id']))
    for ident in objects:
        rows=sorted((k for k in keys if isinstance(k,dict) and k.get('subject')==ident
            and type(k.get('time')) in (int,float) and math.isfinite(k['time']) and 0<=k['time']<=duration
            and vector(k.get('position'))),key=lambda k:k['time'])
        for a,b in zip(rows,rows[1:]):
            if b['time']-a['time']<1/24:continue
            if any(t.get('subject')==ident and max(t.get('start',0),a['time'])<min(t.get('end',0),b['time'])
                   and t.get('channel','movement') in ('movement','legacy') for t in tracks):
                unresolved.append(dict(subject=ident,reason='keyframes_overlap_authored_movement'));continue
            # Starting pose is needed by the existing continuous track sampler.
            prior=[t for t in tracks if t.get('subject')==ident and t.get('end',0)<=a['time']]
            start_position=max(prior,key=lambda t:t['end'])['position'] if prior else objects[ident]['position']
            if math.dist(start_position,a['position'])>1e-6:
                unresolved.append(dict(subject=ident,reason='keyframe_start_pose_conflict'));continue
            tracks.append(dict(subject=ident,action='move',channel='movement',start=a['time'],end=b['time'],
                position=b['position'][:],yaw=b.get('yaw',objects[ident]['yaw']),target=None))
            changes.append(dict(subject=ident,reason='movement_from_explicit_keyframes',start=a['time'],end=b['time']))
    if keys:value['tracks']=tracks
    events=list(tracks)
    beats=value.get('beats',[])
    if beats and isinstance(beats,list):
        explicit=sum(b['seconds'] for b in beats if type(b.get('seconds')) in (int,float))
        weight=sum(b.get('weight',1) for b in beats if b.get('seconds') is None)
        time=0.
        for beat in beats:
            seconds=beat.get('seconds')
            seconds=seconds if type(seconds) in (int,float) else max(0,duration-explicit)*beat.get('weight',1)/max(weight,1e-9)
            for action in beat.get('actions',[]):
                events.append(dict(action,start=time,end=time+seconds))
            time+=seconds
    spatial=value.get('spatialPlan')
    if not isinstance(spatial,dict):return value,dict(changes=changes,unresolved=unresolved,aiCalls=0)
    for field in ('environments','paths','motions'):
        if field not in spatial:
            spatial[field]=[];changes.append(dict(path='spatialPlan.'+field,reason='missing_collection_from_existing_sources'))
    paths={p.get('id'):p for p in spatial['paths'] if isinstance(p,dict)}
    for path in paths.values():
        if 'environmentId' not in path and len(spatial['environments'])==1:
            path['environmentId']=spatial['environments'][0]['id']
            changes.append(dict(pathId=path.get('id'),reason='unique_existing_environment_reference'))
    for motion in spatial['motions']:
        ident=motion.get('objectId');path=paths.get(motion.get('pathId'))
        if ident not in objects or not path or not all(vector(p) for p in path.get('points',[])) or len(path['points'])<2:continue
        if 'orientation' not in motion:
            motion['orientation']='authored';changes.append(dict(objectId=ident,reason='preserve_authored_heading'))
        if motion.get('keys'):continue
        movement=sorted((t for t in events if t.get('subject')==ident and t.get('action') in ('move','walk','run','idle','turn')
            and vector(t.get('position')) and type(t.get('start')) in (int,float) and type(t.get('end')) in (int,float)),key=lambda t:t['start'])
        if not movement:unresolved.append(dict(objectId=ident,reason='spatial_schedule_evidence_missing'));continue
        geometry=spatial_path(path['points']);position=objects[ident]['position'];schedule=[]
        for event in movement:
            for time,point in ((event['start'],position),(event['end'],event['position'])):
                projected=spatial_project(geometry,point)
                if projected['error']>.03:
                    unresolved.append(dict(objectId=ident,reason='track_path_geometry_conflict'));schedule=[];break
                row=dict(time=time,distance=projected['distance'],lateral=0)
                if schedule and schedule[-1]['time']==time:
                    if schedule[-1]!=row:
                        unresolved.append(dict(objectId=ident,reason='conflicting_motion_boundary'));schedule=[];break
                else:schedule.append(row)
            if not schedule:break
            position=event['position']
        if len(schedule)>=2:
            motion['keys']=schedule;changes.append(dict(objectId=ident,reason='spatial_schedule_from_existing_movement'))
    return value,dict(changes=changes,unresolved=unresolved,aiCalls=0)
