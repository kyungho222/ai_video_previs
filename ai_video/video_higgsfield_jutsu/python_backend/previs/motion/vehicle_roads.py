"""Vehicle proxy adapters; environment/path ownership lives in spatial_motion."""
from copy import deepcopy
import re
from ai_video.video_higgsfield_jutsu.python_backend.previs.resources.scene_props import (
    CATALOG,
    scene_prop_parts,
)
from ai_video.video_higgsfield_jutsu.python_backend.previs.motion.spatial_motion import build_motion_graph


def prepare_vehicle_roads(design,supports,request):
    value=deepcopy(design);changes=[];warnings=[]
    for obj in value['subjects']:
        if obj.get('kind')!='prop' or scene_prop_parts(obj.get('label'))!=CATALOG['car'][1]:continue
        if obj['size'][0]>obj['size'][1]*1.5:
            before=obj['size'][:];obj['size'][:2]=obj['size'][1::-1]
            changes.append(dict(subject=obj['id'],reason='vehicle_long_axis_y',before=before,after=obj['size'][:]))
        if any(t['subject']==obj['id'] and t['action'] in ('fly','jump','fall','throw') for t in value['tracks']):
            warnings.append(dict(subject=obj['id'],reason='explicit_airborne_vehicle_path_preserved'))
    value,report=build_motion_graph(value,supports,request)
    fixed_wide=any(re.search(r'카메라|camera|shot',s,re.I) and re.search(r'고정|fixed|locked|static',s,re.I)
        and re.search(r'와이드|wide|전신|full',s,re.I) and not re.search(r'고정하지|not\s+fixed|마지막|처음|first|last',s,re.I)
        for s in re.split(r'[.!?\n]',request))
    explicit_moving=re.search(r'(?:카메라|camera)[^.!?\n]{0,50}(?:추적|트래킹|줌|팬|돌리|\btrack\b|\bzoom\b|\bpan\b)',request,re.I)
    if fixed_wide and not explicit_moving and value.get('scenes'):
        first=value['scenes'][0]['camera'];focus=list(dict.fromkeys(i for s in value['scenes'] for i in s['camera']['focus']))
        for shot in value['scenes']:
            shot['camera'].update(movement='locked',framing='wide',focus=focus[:],transition='continuous',
                azimuth=first['azimuth'],end_azimuth=first['azimuth'],elevation=first['elevation'])
        report['changes'].append(dict(reason='source_global_fixed_wide',source='user'))
    bound={m['objectId'] for m in value.get('motionGraph',{}).get('motions',[])}
    for shot in value.get('scenes',[]):
        camera=shot['camera'];focus=camera.get('focus',[])
        if (camera['movement']=='track' and focus and all(i in bound for i in focus)
                and re.search(r'정면|\bfront\b',request,re.I)
                and not re.search(r'측면|옆모습|후면|side\s*view|rear\s*view',request,re.I)):
            camera.update(vehicleRelativeFront=True,azimuth=0,end_azimuth=0)
            changes.append(dict(shotStart=shot['start'],reason='front_tracking_relative_to_group_heading',focus=focus[:]))
    report['changes']=changes+report['changes'];report['warnings']=warnings+report['warnings']
    return value,report
