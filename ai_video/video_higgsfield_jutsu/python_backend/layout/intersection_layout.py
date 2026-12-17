"""Block a signal-controlled intersection with explicit stop and crossing order."""
from copy import deepcopy
import re

from .prop_layout import default_prop_spec
from ..resources.scene_props import CATALOG, scene_prop_key
from ..scene.scene_contract import SCENE_SCHEMA
from ..scene.scene_relations import source_has_coordinates
from ..scene.scene_state import support_top

INTERSECTION = re.compile(r'사거리|교차로|\bintersection\b', re.I)
SEQUENCE = re.compile(r'정지선.{0,26}(?:멈|정지)|\bstop\w*\b.{0,24}\bstop line\b', re.I)
CROSS = re.compile(r'횡단보도.{0,25}건너|cross\w* (?:the )?crosswalk', re.I)
FIXTURES = {'streetlight':(-4.0,4.4),'sign':(4.1,-5.6),'bollard':(3.32,-4.95),
            'building':(-7.1,5.5),'guardrail':(4.0,5.8)}


def prepare_intersection_layout(design, relations, request, generated):
    report={'changes':[],'issues':[],'aiCalls':0}
    if not INTERSECTION.search(request) or any(
            source_has_coordinates(request,s['position'],request) for s in design['subjects']):
        return design,relations,report
    result=deepcopy(design)
    objects,tracks=result['subjects'],result['tracks']
    movable=set(generated)-{r['subject'] for r in relations}-{t['subject'] for t in tracks if t['action']!='idle'}
    occupied={obj['id'] for obj in objects}
    props={}
    for obj in objects:
        if obj['kind']=='prop':
            props.setdefault(scene_prop_key(obj['label']),[]).append(obj)

    def one(role):
        items=props.get(role,[])
        return items[0] if len(items)==1 else None

    def add(role):
        if len(objects)>=SCENE_SCHEMA['properties']['subjects']['maxItems']:
            return None
        index=1
        while f'junction_{role}_{index}' in occupied:
            index+=1
        ident=f'junction_{role}_{index}'
        size,color=default_prop_spec(role)
        obj={'id':ident,'label':CATALOG[role][0][0],'kind':'prop','shape':'box','position':[0,0,0],
             'yaw':0,'size':size,'color':color}
        occupied.add(ident)
        movable.add(ident)
        objects.append(obj)
        return obj

    def put(obj,x,y,z=0,yaw=0,size=None):
        if obj is None or obj['id'] not in movable or obj.get('geometryLocked'):
            return
        obj.update(position=[x,y,z],yaw=yaw)
        if size:
            obj['size']=size
        report['changes'].append({'id':obj['id'],'reason':'intersection_fixture_placement'})

    road=one('intersection_road')
    if not road and not props.get('intersection_road') and not any(
            re.search(r'\basphalt\b|도로|차도',s['label'],re.I) and s['kind']=='prop' for s in objects):
        road=add('intersection_road')
    if not road or road['id'] not in movable:
        return result,relations,report
    put(road,0,-2.35,size=[5.8,19,.045])
    side_road=add('intersection_road')
    put(side_road,0,0,.002,size=[16,4.9,.045])
    sidewalk=one('sidewalk')
    if sidewalk and sidewalk['id'] in movable:
        put(sidewalk,-3.55,-6.0,size=[1.3,6.8,.065])
        put(add('sidewalk'),3.55,-6.0,size=[1.3,6.8,.065])
        for x in (-3.55,3.55):
            put(add('sidewalk'),x,5.1,size=[1.3,4.8,.065])

    crossing,stop=one('crosswalk'),one('stop_line')
    put(crossing,0,-3.46,.045,size=[5.8,1.18,.008])
    put(stop,0,-4.40,.045,size=[5.75,.10,.010])
    vehicle_signal,ped_signal=one('traffic_signal'),one('pedestrian_signal')
    put(vehicle_signal,3.63,-4.44,yaw=90)
    put(ped_signal,-3.62,-2.62,yaw=-90)
    for role,(x,y) in FIXTURES.items():
        put(one(role),x,y,yaw=90 if role=='guardrail' else 0)
    if not(SEQUENCE.search(request) and CROSS.search(request)):
        return result,relations,report
    cars=props.get('car',[])
    people=[s for s in objects if s['kind']=='human']
    if len(cars)!=1 or len(people)!=1 or not all((crossing,stop,vehicle_signal,ped_signal,sidewalk)):
        report['issues'].append({'kind':'intersection_crossing_reference_unresolved'})
        return result,relations,report
    car,pedestrian=cars[0],people[0]
    duration=result['scenes'][-1]['end']
    if (duration<6 or len(tracks)+2>SCENE_SCHEMA['properties']['tracks']['maxItems']
            or any(t['subject'] in (car['id'],pedestrian['id']) and t['action']!='idle' for t in tracks)
            or any(r['subject'] in (car['id'],pedestrian['id']) for r in relations)
            or re.search(r'\d(?:\.\d+)?\s*초\s*(?:부터|까지|에)|\d\s*[~–-]\s*\d',request)):
        report['issues'].append({'kind':'intersection_existing_timeline_preserved'})
        return result,relations,report
    if car['id'] in movable:
        car['size']=default_prop_spec('car')[0]
    lane=-1.37
    front_clearance=.34
    car_stop=stop['position'][1]-car['size'][1]/2-front_clearance
    car.update(position=[lane,car_stop-3.45,support_top(road)],yaw=0)
    cross_y=crossing['position'][1]
    sidewalk_z=support_top(sidewalk)
    pedestrian.update(position=[-3.60,cross_y,sidewalk_z],yaw=-90)
    vehicles_stop=.37*duration
    crossing_start=.46*duration
    vehicle_signal['signalSwitchAt']=round(.28*duration,6)
    ped_signal['signalSwitchAt']=round(.42*duration,6)
    tracks.extend([
        {'subject':car['id'],'action':'move','channel':'movement','target':None,'start':0,'end':vehicles_stop,
         'position':[lane,car_stop,support_top(road)],'yaw':0},
        {'subject':pedestrian['id'],'action':'walk','channel':'movement','target':None,
         'start':crossing_start,'end':.94*duration,'position':[3.60,cross_y,sidewalk_z],'yaw':-90,
         'motionPath':[[-2.88,cross_y,support_top(road)],[2.88,cross_y,support_top(road)]]},
    ])
    tracks.sort(key=lambda row:row['start'])
    camera=result['scenes'][0]['camera']
    if not re.search(r'카메라.{0,15}고정|고정\s*샷|\bstatic shot\b',request,re.I):
        camera.update(focus=[car['id'],pedestrian['id']],framing='wide',movement='locked')
    report['changes'].append({'id':crossing['id'],'reason':'intersection_signal_stop_crossing',
                              'vehicleStoppedAt':vehicles_stop,'pedestrianGreenAt':ped_signal['signalSwitchAt'],
                              'pedestrianStartedAt':crossing_start})
    return result,relations,report
