"""Typed, model-authored meaning lowered to shared Python execution capabilities.

No prose matching is performed here. Prose is provenance and final-model detail;
capability IDs, references and phases determine execution.
"""
from copy import deepcopy
import math

from ai_video.video_higgsfield_jutsu.python_backend.contracts.scene_contract import ACTIONS, action_channel


def structured_plan_schema():
    from .production_plan import PLAN_SCHEMA, obj, array, TEXT, TEXTS
    from ai_video.video_higgsfield_jutsu.python_backend.previs.planning.scene_direction import DIRECTION_SCHEMA
    def enum(values): return {'type':'string','enum':list(values)}
    ref={'type':['string','null']}
    schema=deepcopy(PLAN_SCHEMA)
    initial=schema['properties']['objects']['items']['properties']['initialState']['properties']
    initial['posture']=enum(('standing','seated','crouched','lying','unchanged'))
    initial['location']=obj({'relation':enum(('none','near','supported_by','left_of','right_of','behind','in_front_of')),
        'target':ref,'description':TEXT})
    initial['direction']=obj({'type':enum(('front','target','unchanged')),'target':ref,'description':TEXT})
    schema['properties']['relations']['items']['properties']['meaning']=obj({
        'type':enum(('near','supported_by','left_of','right_of','behind','in_front_of','touching','social','unsupported')),
        'description':TEXT})
    segment=schema['properties']['segments']['items']['properties']
    segment['actions']['items']['properties']['action']=obj({'description':TEXT,'components':array(obj({
        'operation':enum((*ACTIONS,'stand','face','approach','contact','perform','unsupported')),
        'target':ref,'phase':{'type':'integer','minimum':0,'maximum':15},
        'effector':enum(('root','head','left_hand','right_hand','both_hands','upper_body')),'sourceQuote':TEXT}))})
    segment['camera']=obj({'shots':array(obj({'phase':{'type':'integer','minimum':0,'maximum':15},
        'subjects':TEXTS,'framing':enum(('close','medium','full','wide')),
        'movement':enum(('locked','track','orbit','push','pull','pan','unsupported')),
        'direction':enum(('front','left','right','rear')),
        'directionSource':enum(('default','explicit')),
        'transition':enum(('cut','continuous','fade')),'sourceQuote':TEXT}))})
    segment['stateChanges']=array(obj({'subject':ref,'target':ref,'phase':{'type':'integer','minimum':0,'maximum':15},
        'property':enum(('posture','facing','support','ownership','visibility','lighting','scene')),
        'value':TEXT,'sourceQuote':TEXT}))
    # These stay semantic references/quotes; numeric measurements remain Python-owned.
    schema['properties']['requirements']=deepcopy(DIRECTION_SCHEMA['properties']['requirements'])
    for spec in (segment['actions']['items']['properties']['action']['properties']['components'],segment['camera']['properties']['shots']):
        spec.update(minItems=1,maxItems=24)
    # Strict wire contracts require every declared property, including check
    # values added to the shared requirement schema. Archived inputs remain
    # accepted by the common normalizer rather than this generation schema.
    def require_properties(node):
        if isinstance(node, dict):
            if node.get('type') == 'object' and 'properties' in node:
                node['required'] = list(node['properties'])
            for value in node.values():
                require_properties(value)
        elif isinstance(node, list):
            for value in node:
                require_properties(value)
    require_properties(schema)
    return schema


STRUCTURED_INSTRUCTIONS = """
Return atomic structured meaning, using capability IDs from the supplied schema.
Do not encode an executable operation only in descriptive text. Each independent
action has its own component. Equal phase numbers mean simultaneous; increasing
phases mean sequential within a segment. Split compound acts into root movement,
facing, posture, vocal and gesture components, keeping all supported parts.
An approach names its target; a face names the object to look at. A stand ends a
seated state. Add explicit posture changes needed by the requested events. Contact
or perform expresses coarse upper-body/hand blocking, retaining exact acting in
sourceQuote/finalDetails. Never substitute idle for unknown meaning: use unsupported.
Initial location/support and direction use explicit object references; include
required objects rather than hiding them in location descriptions. Do not invent
attachment for social relations. Preserve the user's event order and original
source quotes. For detailed choreography, compose existing capabilities and keep
precision details for final delivery. No coordinates or dimensions.
Camera shots have independent explicit subjects, framing, movement, direction and
transition. Split close-to-wide moves and alternating individual shots into phases;
do not include every cast member in an individual shot. Use orbit for explicit
rotation, pull for retreat, and unsupported for genuinely unrepresentable motion.
Mark directionSource explicit only when the source specifies that exact direction;
default frontal cameras may use a bounded front-side visibility offset, explicit
directions must never be relaxed to clear an occluder.
Requirements retain original source quotes, segment indices, object IDs and typed
values. Include each core action/relation/camera requirement; final sound, emotions
and fine articulation stay final/presentation, not falsely verified by the proxy.
Python repairs recoverable data first. Only unresolved core meaning may use the single shared supplement budget; do not rely on a later full redesign.
"""


def is_structured(plan):
    return any(isinstance(a.get('action'),dict) and 'components' in a['action']
        for s in plan.get('segments',[]) for a in s.get('actions',[])) or any(
        isinstance(s.get('camera'),dict) and 'shots' in s['camera'] for s in plan.get('segments',[]))


def compile_meaning(plan,audit,legacy,*,baseline=None,reference_camera=None):
    from .production_plan import semantic_camera
    seed=deepcopy(plan)
    for row in seed['objects']:
        initial=row.get('initialState') or {}
        for field in ('location','direction'):
            if isinstance(initial.get(field),dict):initial[field]=''
    for segment in seed['segments']:
        segment['actions']=[]
        segment['camera']={'subjects':[], 'framing':'full','movement':'locked','direction':'front','transition':'cut'}
        segment['stateChanges']=[]
    seed['relations']=[];seed['requirements']=[]
    base=legacy(seed,{'changes':[],'deferredExpressions':[],'unresolved':[],'relations':[],'dialogue':[]},baseline=baseline,reference_camera=reference_camera)
    subjects=base['subjects']; by_id={s['id']:s for s in subjects}
    ids={o['id']:s['id'] for o,s in zip(plan['objects'],subjects)}
    def ref(value):
        if value is None:return None
        if value=='camera':return value
        if value not in ids:raise ValueError('Structured meaning references unknown object: '+str(value))
        return ids[value]
    audit.update(objectIds=ids,focus=[],initialPostureSegments=[],initialPostures={},capabilities=[],
        requirementBindings=[],geometryReuse={'reused':[],'rejected':[]},effectivePlan=deepcopy(plan),compiler='typed_capabilities_v1')
    postures={}; supports={}; facing={}
    def yaw_towards(a,b):
        dx=b[0]-a[0];dy=b[1]-a[1]
        return math.degrees(math.atan2(-dx,dy)) if dx*dx+dy*dy>1e-10 else 0
    def place(a,b,relation):
        actor,target=by_id[a],by_id[b];p=target['position'][:]
        gap=(actor['size'][0]+target['size'][0])*.5+.35
        if relation=='supported_by':
            # Feet anchor compensates for the bent legs in the common sit proxy.
            p[2]+=max(0,target['size'][2]*.5-.45*actor['size'][2]);supports[a]=b
        elif relation in ('left_of','right_of'):p[0]+=gap*(1 if relation=='left_of' else -1)
        elif relation in ('near','in_front_of'):p[1]+=gap
        elif relation=='behind':p[1]-=gap
        actor['position']=p
    # Object order cannot change the meaning of a reference chain.
    pending=[]
    for obj in plan['objects']:
        a=ref(obj['id']);initial=obj.get('initialState') or {};posture=initial.get('posture')
        postures[a]={'seated':'sit','crouched':'crouch','lying':'lie_down'}.get(posture)
        if postures[a]:audit['initialPostures'][a]=postures[a]
        location=initial.get('location')
        if isinstance(location,dict) and location.get('target'):
            pending.append((a,ref(location['target']),location.get('relation')))
        direction=initial.get('direction')
        if isinstance(direction,dict) and direction.get('type')=='target':facing[a]=ref(direction.get('target'))
    for relation in plan.get('relations',[]):
        meaning=relation.get('meaning')
        if isinstance(meaning,dict) and meaning.get('type') in ('near','supported_by','left_of','right_of','behind','in_front_of'):
            pending.append((ref(relation['subject']),ref(relation['target']),meaning['type']))
    anchors={a:b for a,b,rel in pending if rel=='supported_by'}
    remaining=[]
    for a,b,rel in pending:
        if rel!='supported_by' and a in anchors:
            root=a;seen=set()
            while root in anchors:
                if root in seen:raise ValueError('Cyclic structured support references')
                seen.add(root);root=anchors[root]
            audit['changes'].append({'reason':'spatial_constraint_moves_support_assembly','subject':a,'support':root,'target':b,'relation':rel})
            a=root
        remaining.append((a,b,rel))
    while remaining:
        progressed=False
        for item in remaining[:]:
            a,b,rel=item
            if any(other[0]==b and other!=item for other in remaining):continue
            place(a,b,rel);remaining.remove(item);progressed=True
            audit['changes'].append({'reason':'typed_initial_relation','subject':a,'target':b,'relation':rel,'position':by_id[a]['position'][:]})
        if not progressed:
            if all(rel=='supported_by' for _,_,rel in remaining):raise ValueError('Cyclic structured support references: '+str(remaining))
            spatial=[row for row in remaining if row[2]!='supported_by']
            for a,b,rel in spatial:
                audit['deferredExpressions'].append({'objects':[a,b],'instruction':rel,'representation':'cyclic_spatial_constraints',
                    'status':'unverified','executionConfirmed':False,'reason':'existing_geometry_retained_without_guessing'})
                remaining.remove((a,b,rel))
    for a,b in facing.items():
        if b:by_id[a]['yaw']=yaw_towards(by_id[a]['position'],by_id[b]['position'])
    states={s['id']:{'position':s['position'][:],'yaw':s['yaw']} for s in subjects}
    beats=[];bindings=[]
    def capability(segment,phase,subject,op,quote,status,**extra):
        row={'segment':segment,'phase':phase,'objectId':subject,'operation':op,'instruction':quote,
             'status':status,'executionConfirmed':False,**extra}
        audit['capabilities'].append(row)
        if status in ('unimplemented','delegated','approximate'):
            audit['deferredExpressions'].append({**row,'representation':'typed_capability','status':'deferred_to_video_model'})
        return row
    for index,segment in enumerate(plan['segments']):
        components=[]
        for action in segment.get('actions',[]):
            value=action.get('action')
            if not isinstance(value,dict) or 'components' not in value:
                capability(index,0,ref(action['subject']),'unsupported',str(value),'unimplemented');continue
            for component in value['components']:
                op=component.get('operation');phase=component.get('phase')
                if type(phase) is not int or not 0<=phase<=15:raise ValueError('Invalid semantic action phase')
                components.append({**component,'subject':ref(action['subject']),'target':ref(component.get('target') or action.get('target'))})
        for change in segment.get('stateChanges') or []:
            if not isinstance(change,dict):
                capability(index,0,None,'state_change',str(change),'delegated');continue
            a=ref(change.get('subject'));b=ref(change.get('target'));prop=change.get('property');value=change.get('value')
            op={'standing':'stand','seated':'sit','crouched':'crouch','lying':'lie_down'}.get(value) if prop=='posture' else 'face' if prop=='facing' else 'sit' if prop=='support' else None
            if op and a:
                components.append({'subject':a,'target':b,'operation':op,'phase':change['phase'],'effector':'root','sourceQuote':change.get('sourceQuote','')})
            else:capability(index,change.get('phase',0),a,prop,change.get('sourceQuote',''),'delegated')
        shots=(segment.get('camera') or {}).get('shots') or []
        phases=sorted({c['phase'] for c in components}|{s['phase'] for s in shots}) or [0]
        if len(phases)+len(beats)>40:raise ValueError('Structured meaning exceeds common 40-beat limit')
        for phase in phases:
            before=deepcopy(states);actions=[];entries=[c for c in components if c['phase']==phase];blocked=set()
            # Root endpoints and orientation are resolved before any vocal/gesture
            # overlay, so parallel channels always refer to the same transform.
            for c in entries:
                a,b,op=c['subject'],c['target'],c['operation']
                if op in ('approach','walk','run','move','fly'):
                    if not b or b=='camera':
                        capability(index,phase,a,op,c['sourceQuote'],'unimplemented',reason='missing_movement_target');blocked.add(id(c));continue
                    target=before[b]['position'];start=before[a]['position'];dx=start[0]-target[0];dy=start[1]-target[1];length=math.hypot(dx,dy)
                    if length<1e-6:dx,dy,length=1,0,1
                    gap=(by_id[a]['size'][0]+by_id[b]['size'][0])*.5+.15
                    reciprocal=any(other['subject']==b and other.get('target')==a and other['operation'] in ('approach','walk','run','move','fly') for other in entries)
                    share=.5 if reciprocal else 1
                    distance=max(0,length-gap)*share
                    states[a]['position']=[start[0]-dx/length*distance,start[1]-dy/length*distance,target[2]]
                    states[a]['yaw']=yaw_towards(start,target);postures[a]=None;supports.pop(a,None)
                if op=='stand':
                    support=by_id.get(supports.get(a))
                    if support:
                        from ai_video.video_higgsfield_jutsu.python_backend.previs.resources.actor_navigation import actor_obstacle,obstacle_contains
                        candidates=[]
                        for axis,sign in ((0,-1),(0,1),(1,1),(1,-1)):
                            point=support['position'][:];point[2]=0
                            point[axis]+=sign*(support['size'][axis]/2+.4*by_id[a]['size'][2]+.15)
                            if not any(obstacle_contains(point,actor_obstacle(other,states[other['id']]['position'],.3*by_id[a]['size'][2]))
                                for other in subjects if other['id'] not in (a,support['id'])):candidates.append(point)
                        if candidates:
                            states[a]['position']=min(candidates,key=lambda p:math.dist(p,states[a]['position']))
                            audit['changes'].append({'segment':index,'phase':phase,'subject':a,'reason':'leave_support_before_standing',
                                'support':support['id'],'after':states[a]['position'][:]})
                        else:
                            capability(index,phase,a,op,c['sourceQuote'],'unimplemented',reason='no_clear_support_exit')
                            blocked.add(id(c));continue
                    postures[a]=None;supports.pop(a,None)
                if op=='contact' and b and b!='camera':
                    target=states[b]['position'];start=states[a]['position'];dx=start[0]-target[0];dy=start[1]-target[1];length=math.hypot(dx,dy)
                    # Coarse body/hand contact uses the common actor reach envelope.
                    # This is explicitly approximate, never a precise embrace verdict.
                    reach_gap=(by_id[a]['size'][0]+by_id[b]['size'][0])*.42
                    if length>reach_gap+.02:
                        states[a]['position']=[target[0]+dx/length*reach_gap,target[1]+dy/length*reach_gap,target[2]]
                        postures[a]=None;supports.pop(a,None)
                        actions.append({'subject':a,'action':'walk','target':b,**deepcopy(states[a]),'role':'performer'})
                        audit['changes'].append({'segment':index,'phase':phase,'subject':a,'reason':'interaction_reach_prerequisite',
                            'before':start[:],'after':states[a]['position'][:]})
            for c in entries:
                a,b,op=c['subject'],c['target'],c['operation']
                if op=='face' and b and b!='camera':
                    states[a]['yaw']=yaw_towards(states[a]['position'],states[b]['position']);facing[a]=b
            for c in entries:
                if id(c) in blocked:continue
                a,b,op=c['subject'],c['target'],c['operation'];quote=c.get('sourceQuote') or ''
                action=op;status='implemented'
                if op in ('sit','crouch','lie_down','stand') and c.get('effector') in ('head','left_hand','right_hand','both_hands'):
                    capability(index,phase,a,op,quote,'unimplemented',reason='effector_scope_conflict',
                               effector=c['effector'],preservedPosture=postures.get(a))
                    continue
                if op in ('unsupported',) or op not in (*ACTIONS,'stand','face','approach','contact','perform'):
                    capability(index,phase,a,op,quote,'unimplemented');continue
                if op=='face':
                    if not b:capability(index,phase,a,op,quote,'unimplemented',reason='missing_facing_target');continue
                    action='turn'
                    if any(x['subject']==a and x['operation'] in ('approach','walk','run','move','fly','stand','contact') for x in entries):
                        cap=capability(index,phase,a,op,quote,status,target=b)
                        bindings.append({'capability':len(audit['capabilities'])-1,'beat':len(beats),'subject':a,'action':'turn'})
                        continue
                elif op=='stand':action='move' # zero-distance root motion clears the common seated state
                elif op=='approach':
                    if not b:continue
                    action='walk'
                elif op in ('contact','perform'):
                    if not b:capability(index,phase,a,op,quote,'unimplemented',reason='missing_interaction_target');continue
                    action='reach';status='approximate'
                if action in ('walk','run','move','fly') and op!='stand' and not b:continue
                if action in ('sit','crouch','lie_down'):
                    postures[a]=action
                    if b and by_id[b]['kind']=='prop':
                        original_position=by_id[a]['position'][:]
                        place(a,b,'supported_by');states[a]['position']=by_id[a]['position'][:]
                        by_id[a]['position']=original_position
                item={'subject':a,'action':action,'target':b,'position':states[a]['position'][:],'yaw':states[a]['yaw'],
                    'role':'speaker' if action=='speak' else 'performer'}
                if a in facing:item['faceTarget']=facing[a]
                if op=='face' and b=='camera':item['faceCamera']=True
                hand={'left_hand':'L','right_hand':'R','both_hands':'both','upper_body':'both'}.get(c.get('effector'))
                if hand:item['hand']=hand
                channel=action_channel(action)
                if any(x['subject']==a and action_channel(x['action'])==channel for x in actions):
                    capability(index,phase,a,op,quote,'unimplemented',reason='conflicting_parallel_channel');continue
                actions.append(item)
                cap=capability(index,phase,a,op,quote,status,executionAction=action,target=b)
                bindings.append({'capability':len(audit['capabilities'])-1,'beat':len(beats),'subject':a,'action':action})
                if quote:base['requirements'].append({'id':f'component_{index}_{phase}_{len(bindings)}','kind':'action','subjects':[a],
                    'value':action,'sourceQuote':quote,'beats':[len(beats)],'stage':'previs','purpose':'structure','priority':'recommended'})
            # Inherit posture through vocal/gesture phases. Movement explicitly
            # clears it; resting posture is never allowed to erase a movement.
            for a,posture in postures.items():
                if posture and not any(x['subject']==a and action_channel(x['action']) in ('movement','posture') for x in actions):
                    actions.append({'subject':a,'action':posture,'target':supports.get(a),**deepcopy(states[a]),'role':'performer'})
                    if a in audit['initialPostures']:audit['initialPostureSegments'].append({'segment':len(beats),'objectId':a})
            # No action is invented for an unsupported act. A necessary static
            # timeline anchor is explicitly observer-only and not its execution.
            if not actions:
                a=subjects[0]['id'];actions=[{'subject':a,'action':'idle','target':None,**deepcopy(states[a]),'role':'observer'}]
            matching=[s for s in shots if s['phase']==phase]
            if len(matching)>1:raise ValueError('Multiple camera shots require distinct phases')
            shot=matching[0] if matching else next((s for s in reversed(shots) if s['phase']<=phase),None)
            if shot:
                focus=[ref(s) for s in shot['subjects']]
                if not focus:raise ValueError('Structured camera requires explicit subjects')
                motion=shot['movement']
                if motion=='unsupported':
                    capability(index,phase,None,'camera',shot.get('sourceQuote',''),'unimplemented')
                    camera=deepcopy(beats[-1]['camera']) if beats else semantic_camera({'framing':shot['framing']})
                else:
                    azimuth={'front':0,'left':-90,'right':90,'rear':180}[shot['direction']]
                    if len(focus)==1 and by_id[focus[0]]['kind']=='human' and motion!='orbit':
                        # Semantic front/side is relative to the named subject,
                        # not an unrelated fixed world axis. A small front-side
                        # offset may clear another actor without changing either
                        # actor or adding the blocker to the camera focus.
                        actor=focus[0];azimuth-=states[actor]['yaw']
                        if shot['direction']=='front' and shot.get('directionSource')!='explicit':
                            def occluded(angle):
                                r=math.radians(angle);view=(math.sin(r),math.cos(r))
                                for poses in (before,states):
                                    origin=poses[actor]['position']
                                    for other in subjects:
                                        if other['id']==actor:continue
                                        p=poses[other['id']]['position'];dx=p[0]-origin[0];dy=p[1]-origin[1]
                                        along=dx*view[0]+dy*view[1];lateral=abs(dx*view[1]-dy*view[0])
                                        radius=max(other['size'][:2])*.35+.12
                                        if .05<along<3 and lateral<radius:return True
                                return False
                            before_angle=azimuth
                            for delta in (0,20,-20,35,-35,50,-50):
                                if not occluded(before_angle+delta):azimuth=before_angle+delta;break
                            if azimuth!=before_angle:audit['changes'].append({'segment':index,'phase':phase,'reason':'individual_front_visibility_offset',
                                'subject':actor,'before':before_angle,'after':azimuth,'measurement':'predicted_root_clearance','executionConfirmed':False})
                    elif shot['direction']=='front' and shot.get('directionSource')!='explicit' and len(focus)>1 and all(by_id[a]['kind']=='human' for a in focus):
                        def pair_visibility(angle):
                            r=math.radians(angle);score=0
                            for poses in (before,states):
                                for i,a in enumerate(focus):
                                    for b in focus[i+1:]:
                                        dx=poses[a]['position'][0]-poses[b]['position'][0];dy=poses[a]['position'][1]-poses[b]['position'][1]
                                        gap=abs(dx*math.cos(r)-dy*math.sin(r))
                                        score+=max(0,(by_id[a]['size'][2]+by_id[b]['size'][2])*.25-gap)
                            return score
                        candidate=min((0,20,-20,35,-35,50,-50),key=pair_visibility)
                        if pair_visibility(candidate)<pair_visibility(0)-.01:
                            azimuth=candidate
                            audit['changes'].append({'segment':index,'phase':phase,'reason':'group_front_visibility_offset',
                                'before':0,'after':azimuth,'measurement':'predicted_root_clearance','executionConfirmed':False})
                    camera={'scope':'performers','framing':shot['framing'],'movement':motion,'azimuth':azimuth,
                        'end_azimuth':azimuth+(120 if motion=='orbit' else 0),'elevation':10,
                        'transition':'continuous' if shot['transition']=='continuous' else 'cut','directionEvidence':shot.get('sourceQuote') or None}
                if shot['transition']=='fade':capability(index,phase,None,'fade',shot.get('sourceQuote',''),'delegated')
            else:
                # Mixed legacy archives keep their supported camera behavior.
                camera=semantic_camera(segment.get('camera'));focus=[ref(s) for s in (segment.get('camera') or {}).get('subjects',[])] or [s['id'] for s in subjects if s['kind']=='human']
            audit['focus'].append(focus)
            camera['focus']=focus[:]
            beats.append({'card':index,'purpose':'performance','intent':segment.get('intent') or plan.get('description',''),
                'weight':1/len(phases),'seconds':None,'actions':actions,'camera':camera,
                'sceneId':segment.get('sceneId') or 'scene_1','sceneChangeEvidence':None})
        audit['dialogue'].extend({'segment':index,**deepcopy(d)} for d in segment.get('dialogue',[]))
    # Preserve author requirements including legacy textual requirements. Unknown
    # text is a retained unverified requirement, not a discarded validation target.
    for index,row in enumerate(plan.get('requirements') or []):
        if isinstance(row,dict):
            row=deepcopy(row);old=row.get('beats') or []
            row['beats']=[i for i,b in enumerate(beats) if b['card'] in old] if old else []
        else:row={'id':f'semantic_{index}','kind':'setting','sourceQuote':str(row),'value':str(row),'subjects':[],'beats':[],
                  'stage':'final','purpose':'presentation','priority':'recommended'}
        base['requirements'].append(row)
    audit['requirementBindings']=bindings
    audit['deferredExpressions'].extend({'instruction':str(s),'representation':'final_direction','status':'deferred_to_video_model','executionConfirmed':False} for s in plan.get('finalDetails',[]))
    base.update(subjects=subjects,beats=beats,relations=[])
    return base


def assess_capabilities(audit,design,runtime):
    """Separate representation from measured execution, including unknowns.

    Runtime dispatch alone is never proof that an action or contact happened.
    Coarse interaction remains approximate even if its reach gesture executed.
    """
    rows=deepcopy(audit.get('capabilities') or [])
    samples=(runtime.get('screenComposition') or {}).get('samples') or []
    bindings={r['capability']:r for r in audit.get('requirementBindings') or []}
    coverage=((runtime.get('interactionDiagnostics') or {}).get('actionCoverage') or {}).get('requirements') or []
    for index,row in enumerate(rows):
        row['representationStatus']=row.get('status','unimplemented')
        if row['representationStatus'] in ('unimplemented','delegated','approximate'):continue
        row.update(status='unverified',executionConfirmed=False)
        binding=bindings.get(index)
        if not binding:continue
        scenes=design.get('scenes') or []
        if not 0<=binding['beat']<len(scenes):continue
        shot=scenes[binding['beat']]
        observed=[]
        for sample in samples:
            if not shot['start']<=sample.get('time',-1)<shot['end']:continue
            subject=next((s for s in sample.get('subjects',[]) if s.get('id')==row['objectId']),None)
            if subject and isinstance(subject.get('worldPosition'),list):observed.append(subject)
        if row.get('operation')=='face' and row.get('target') and len(observed)>=2:
            errors=[]
            for sample in samples:
                if not shot['start']<=sample.get('time',-1)<shot['end']:continue
                by_id={s['id']:s for s in sample.get('subjects',[])}
                a=by_id.get(row['objectId']);b=by_id.get(row['target'])
                if not a or not b or 'worldYaw' not in a:continue
                dx=b['worldPosition'][0]-a['worldPosition'][0];dy=b['worldPosition'][1]-a['worldPosition'][1]
                desired=math.degrees(math.atan2(-dx,dy));errors.append(abs((a['worldYaw']-desired+180)%360-180))
            if len(errors)>=2:
                row['evidence']={'source':'evaluated_world_heading','samples':len(errors),'finalErrorDegrees':errors[-1]}
                if max(errors[-2:])<15:row.update(status='implemented',executionConfirmed=True)
                else:row['status']='unimplemented'
        elif row.get('operation') in ('approach','walk','run','move','fly') and len(observed)>=2:
            distance=max(math.dist(s['worldPosition'],observed[0]['worldPosition']) for s in observed)
            row['evidence']={'source':'evaluated_world_positions','samples':len(observed),'distance':distance}
            if distance>.02:row.update(status='implemented',executionConfirmed=True)
            elif row.get('operation')!='move':row['status']='unimplemented'
        else:
            matched=[r for r in coverage if row.get('objectId') in (r.get('actors') or []) and r.get('kind')==binding['action']
                and r.get('status')=='matched' and (r.get('evidence') or {}).get('confirmed') is True
                and (r.get('evidence') or {}).get('observedFrames',0)>0
                and min(shot['end'],r.get('end',0))>max(shot['start'],r.get('start',0))]
            if matched:row.update(status='implemented',executionConfirmed=True,evidence={'source':'measured_action_coverage','measurements':matched})
    summary={status:sum(r.get('status')==status for r in rows) for status in ('implemented','approximate','delegated','unimplemented','unverified')}
    from ai_video.video_higgsfield_jutsu.python_backend.previs.resources.scene_motion import camera_motion_verdict
    cameras=[]
    for index,shot in enumerate(design.get('scenes') or []):
        selected=[s for s in samples if s.get('shot')==index]
        camera=shot.get('camera') or {}
        status,evidence=camera_motion_verdict(selected,camera['movement'],camera.get('focus',[])) if len(selected)>1 and camera.get('movement') else ('unverified',{})
        if camera.get('movement')=='locked':
            from ai_video.video_higgsfield_jutsu.python_backend.contracts.requirement_ledger import _measured_check
            status,evidence=_measured_check({'kind':'camera','value':'locked','subjects':camera.get('focus',[]),'beats':[index]},design,runtime)
        cameras.append({'shot':index,'expected':deepcopy(camera),'validationStatus':status,'evidence':evidence})
    return {'version':1,'status':'unverified' if not rows else 'partial' if any(r.get('status')!='implemented' for r in rows) else 'implemented',
        'components':rows,'summary':summary,'validationCount':len(rows),'aiCalls':0,
        'cameraExecution':cameras,
        'scope':'measured_proxy_execution; fine articulation and intent equivalence are not certified'}
