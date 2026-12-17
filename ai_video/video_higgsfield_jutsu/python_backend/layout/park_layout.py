"""Source-backed outdoor blocking for a walk ending at a park bench."""
from copy import deepcopy
import math
import re

from .prop_layout import default_prop_spec, placement_basis
from ..resources.scene_motion import face_camera_yaw
from ..resources.scene_props import CATALOG, scene_prop_key
from ..scene.scene_contract import SCENE_SCHEMA, action_channel
from ..scene.scene_relations import source_has_coordinates
from ..scene.scene_state import support_top

PARK = re.compile(r'공원|\b(?:public|city|outdoor)\s+park\b|\bin (?:a|the) park\b', re.I)
WALK = re.compile(r'걷|걸어|산책하|\bwalk', re.I)
SIT = re.compile(r'벤치.{0,22}앉|\b(?:sits?|sit down)\b.{0,24}\bbench\b', re.I)
POINT = re.compile(r'가리키|가리킨|가리켜|\bpoints?\b', re.I)
WOMAN = re.compile(r'여성|여자|\b(?:female|woman)\b', re.I)
MAN = re.compile(r'남성|남자|\b(?:male|man)\b', re.I)
FIXED_CAMERA = re.compile(r'카메라.{0,14}고정|고정\s*(?:샷|촬영|카메라)|\b(?:locked|static|fixed)\s+(?:shot|camera)\b', re.I)
FIXTURES = {
    'streetlight':(-.22,-.19),'tree':(-.35,-.35),'flowerbed':(.03,-.24),
    'trash_bin':(.30,-.22),'sign':(-.34,-.16),'bicycle':(.38,-.25),
    'fountain':(.37,-.41),'fence':(.09,-.46),
}


def _xy(anchor,x,y):
    angle=math.radians(anchor['yaw'])
    c,s=math.cos(angle),math.sin(angle)
    return [anchor['position'][0]+c*x-s*y,anchor['position'][1]+s*x+c*y]


def prepare_park_layout(design, relations, request, generated):
    report={'changes':[],'issues':[],'aiCalls':0}
    if not PARK.search(request) or any(
            source_has_coordinates(request,s['position'],request) for s in design['subjects']):
        return design, relations, report
    result=deepcopy(design)
    subjects,tracks=result['subjects'],result['tracks']
    props={}
    actors=[s for s in subjects if s['kind']=='human']
    for s in subjects:
        if s['kind']=='prop':
            props.setdefault(scene_prop_key(s['label']),[]).append(s)
    movable=set(generated)-{r['subject'] for r in relations}-{t['subject'] for t in tracks
                                                            if t['action']!='idle'}

    def unique(items):
        return items[0] if len(items)==1 else None

    walkway=unique(props.get('walkway',[]))
    bench=unique(props.get('bench',[]))
    if not walkway:
        return result,relations,report
    duration=result['scenes'][-1]['end']

    def place(obj, xy, z, yaw, reason):
        obj.update(position=[*xy,z],yaw=yaw)
        report['changes'].append({'id':obj['id'],'reason':reason,'position':[*xy,z]})

    if walkway['id'] in movable:
        basis=placement_basis(result)
        center=[basis['center']*r+basis['centerDepth']*d for r,d in zip(basis['right'],basis['depth'])]
        walkway['size']=[max(10,min(18,duration*1.15)),1.88,.04]
        place(walkway,center,0,0,'park_walkway')
    width,depth,_=walkway['size']
    if width<4 or depth<1.35:
        report['issues'].append({'kind':'park_path_too_narrow_for_paired_walk'})
        return result,relations,report

    lawn=unique(props.get('lawn',[]))
    if lawn and lawn['id'] in movable:
        lawn['size']=[width+4,max(9,depth+8),.018]
        place(lawn,walkway['position'][:2],walkway['position'][2],walkway['yaw'],'park_lawn')
    floor=support_top(lawn) if lawn else walkway['position'][2]
    base=support_top(walkway)
    if bench and bench['id'] in movable:
        place(bench,_xy(walkway,width*.26,-depth/2-.45),floor,walkway['yaw'],'park_bench_bay')
    for role,(x,y) in FIXTURES.items():
        for index,obj in enumerate(props.get(role,[])):
            if obj['id'] not in movable:
                continue
            spread=(index//2+1)*2.2*(-1 if index%2 else 1) if index else 0
            right=max(-width*.48,min(width*.48,width*x+spread))
            beyond=-(depth/2+max(.5,abs(y)*8+obj['size'][1]/2))
            place(obj,_xy(walkway,right,beyond),floor,walkway['yaw'],'park_pathside_fixture')
    trees=props.get('tree',[])
    if (len(trees)==1 and trees[0]['id'] in movable
            and re.search(r'수목|나무들이|여러\s*나무|\btrees\b',request,re.I)
            and not re.search(r'한\s*그루|나무\s*1\s*그루|\bone tree\b',request,re.I)
            and len(subjects)<SCENE_SCHEMA['properties']['subjects']['maxItems']):
        ident='park_rear_tree'
        ids={s['id'] for s in subjects}
        while ident in ids:
            ident+='_1'
        size,color=default_prop_spec('tree')
        tree={'id':ident,'label':CATALOG['tree'][0][0]+' 2','kind':'prop','shape':'box',
              'size':[v*.77 for v in size],'color':color,'position':[0,0,0],'yaw':0}
        subjects.append(tree)
        place(tree,_xy(walkway,width*.29,-depth/2-4.65),floor,0,'park_rear_tree')

    if not all(pattern.search(request) for pattern in (WALK,SIT,POINT)):
        return result,relations,report
    woman=unique([a for a in actors if WOMAN.search(a['label'])])
    man=unique([a for a in actors if MAN.search(a['label'])])
    if not bench or not woman or not man or woman is man:
        report['issues'].append({'kind':'park_bench_action_reference_unresolved'})
        return result,relations,report
    people={woman['id'],man['id']}
    if (duration<5 or len(tracks)+5>SCENE_SCHEMA['properties']['tracks']['maxItems']
            or any(t['subject'] in people and t['action']!='idle' for t in tracks)
            or any(a.get('initialState') for a in (woman,man))
            or any(r['subject'] in people for r in relations)
            or re.search(r'\d(?:\.\d+)?\s*초\s*(?:부터|까지|에)|\d\s*[~–-]\s*\d',request)):
        report['issues'].append({'kind':'park_walk_timeline_not_inferred'})
        return result,relations,report

    angle=math.radians(walkway['yaw'])
    dx,dy=[a-b for a,b in zip(bench['position'],walkway['position'])][:2]
    bench_x=math.cos(angle)*dx+math.sin(angle)*dy
    bench_y=-math.sin(angle)*dx+math.cos(angle)*dy
    if bench_y>0 or abs(bench_y+depth/2)>.85 or abs(bench_x)>.39*width:
        report['issues'].append({'kind':'park_bench_outside_walkway_bay','object':bench['id']})
        return result,relations,report

    stop_x=bench_x
    stop_y=max(-depth/2+.09,bench_y+.45)
    start_x=max(-width*.43,stop_x-min(duration*.72,width*.66))
    stand_x=min(width*.44,bench_x+bench['size'][0]/2+.50)
    stand_y=min(depth*.28,stop_y+.52)
    woman_start=[*_xy(walkway,start_x,-depth*.22),base]
    man_start=[*_xy(walkway,start_x+.28,depth*.22),base]
    woman_stop=[*_xy(walkway,stop_x,stop_y),base]
    man_stop=[*_xy(walkway,stand_x,stand_y),base]
    scenery=[*_xy(walkway,stand_x+max(4.,width*.42),stand_y+2.35),base+1.52]
    walk_yaw=face_camera_yaw(woman_start,woman_stop,woman['yaw'])
    man_yaw=face_camera_yaw(man_stop,scenery,walk_yaw)
    place(woman,woman_start[:2],base,walk_yaw,'park_walking_start')
    place(man,man_start[:2],base,walk_yaw,'park_walking_start')

    def add(actor, action, a,b,pos,yaw,target=None,**kwargs):
        tracks.append({'subject':actor['id'],'action':action,'channel':action_channel(action),
                       'target':target,'start':round(duration*a,6),'end':round(duration*b,6),
                       'position':pos[:],'yaw':yaw,**kwargs})

    # Both lanes use the same path axis and separate only near the stopping bay.
    for actor,start,destination,yaw in ((woman,woman_start,woman_stop,bench['yaw']),
                                         (man,man_start,man_stop,man_yaw)):
        lane_y=(-.22 if actor is woman else .22)*depth
        later_x=stop_x if actor is woman else stand_x
        waypoint=[*_xy(walkway,later_x-.8,lane_y),base]
        add(actor,'walk',.03,.67,destination,yaw,motionPath=[waypoint])
    add(woman,'sit',.68,.83,bench['position'],bench['yaw'],bench['id'])
    fountain=unique(props.get('fountain',[]))
    point_at_fountain=fountain and re.search(r'분수.{0,12}가리|\bpoints? at (?:the )?fountain\b',request,re.I)
    add(man,'point',.73,.98,man_stop,man_yaw,fountain['id'] if point_at_fountain else None,
        **({} if point_at_fountain else {'handPosition':scenery}),hand='right')
    tracks.sort(key=lambda t:t['start'])
    if len(result['scenes'])==1 and not FIXED_CAMERA.search(request):
        camera=result['scenes'][0]['camera']
        if camera['movement'] in ('locked','track'):
            camera.update(movement='track',focus=[woman['id'],man['id']])
    report['changes'].append({'id':walkway['id'],'reason':'park_two_lane_walk_to_bench',
                              'walkingDistance':round(math.dist(woman_start[:2],woman_stop[:2]),2)})
    return result,relations,report
