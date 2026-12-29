"""Server-owned relationship and timing execution; never requests another model."""
from copy import deepcopy
import math,re
from ..resources.scene_props import scene_prop_key,scene_anchor_definitions,scene_local_prop_parts,CATALOG
from ..resources.scene_motion import sample_track,_scene_rotate_xy,face_camera_yaw
from .scene_contract import action_channel


def _mentions_entity(text,subject):
    terms=[subject['id'],subject['label']]
    key=scene_prop_key(subject) or scene_prop_key(subject.get('label'))
    if key:terms+=list(CATALOG[key][0])
    if subject['kind']=='quadruped':terms+=['반려견','강아지','동물','dog','pet']
    if subject['kind']=='human':
        from ..assets.asset_object_bindings import bilingual_person_names
        from .object_union import lettered_person_alias
        if letter := lettered_person_alias(subject['label']):
            if re.search(r'(?<![\w-])' + letter + r'(?:의|은|는|이|가|을|를|과|와|에게)?(?![\w-])', text):
                return True
        numbered = re.fullmatch(r'([가-힣]{2,})\s*(\d+)', subject['label'])
        if numbered and re.search(r'(?<![\w])' + re.escape(numbered[1]) + r'\s*'
                + re.escape(numbered[2]) + r'(?:의|은|는|이|가|을|를|과|와|에게)?(?![\w])', text):
            return True
        for name in bilingual_person_names(subject['label']):
            if re.search(r'(?<![A-Za-z0-9_가-힣])'+re.escape(name)
                         +r'(?:의|은|는|이|가|을|를|과|와|에게)?(?![A-Za-z0-9_가-힣])',text,re.I):
                return True
        label=subject['label'].lower()
        if re.search(r'(?<![a-z])(?:woman|female)(?![a-z])',label):terms+=['여자','여성']
        elif re.search(r'(?<![a-z])(?:man|male)(?![a-z])',label):terms+=['남자','남성']
    return any(re.search(r'(?<![A-Za-z0-9_])'+re.escape(term)+r'(?![A-Za-z0-9_])',text,re.I) for term in terms if term)


def _authored_seat_links(design,relations,objects,duration):
    """Convert explicit sit/stand windows to ordinary attachment intervals."""
    seats={}
    for row in relations:
        a,b=objects.get(row.get('subject')),objects.get(row.get('target'))
        if (a and b and a['kind']=='human' and b['kind']=='prop' and row.get('kind') in ('inside','rides_with')
                and scene_anchor_definitions(b).get('seat') is not None):
            seats.setdefault(a['id'],set()).add(b['id'])
    links=[]
    consumed=set()
    for actor,parents in seats.items():
        actions=sorted((row for row in design['tracks'] if row['subject']==actor
                        and row['action'] in ('sit','stand_up') and row.get('target') in parents),
                       key=lambda row:row['start'])
        if not actions:
            continue
        initial=(objects[actor].get('initialState') or {}).get('posture')=='sitting'
        active=(actions[0]['target'],0.) if initial and actions[0]['action']=='stand_up' else None
        intervals=[]
        for action in actions:
            target=action['target']
            if action['action']=='sit' and active is None:
                active=(target,action['start'] if action.get('initialPosture') else action['end'])
            elif action['action']=='stand_up' and active and active[0]==target:
                intervals.append((*active,action['start']))
                active=None
        if active:
            intervals.append((*active,duration))
        consumed.update((actor,row['target']) for row in actions)
        for parent,start,end in intervals:
            if end<=start:
                continue
            child,fixture=objects[actor],objects[parent]
            seat=scene_anchor_definitions(fixture)['seat']
            offset=[axis*scale for axis,scale in zip(seat,fixture['size'])]
            offset[2]-=.51*child['size'][2]
            links.append({'subject':actor,'parent':parent,'offset':offset,'yawOffset':0.,
                          'start':start,'end':end,'anchor':'seat'})
    return links,consumed


def _link_driving_controls(plan, relations, objects, request, links, changes):
    from .scene_intent import _camera_source_lines, source_scene_sections

    tracks = plan['tracks']
    sections = source_scene_sections(request)
    if re.search(r'좌표|방위각|\bcoordinates?\b|\d+(?:\.\d+)?\s*(?:m\b|cm\b|미터|센티)', request, re.I):
        return
    for pedal_track in [t for t in tracks if t['action'] == 'press_pedal']:
        actor = objects[pedal_track['subject']]
        pedal = objects.get(pedal_track.get('target'), {})
        if scene_prop_key(pedal.get('label')) != 'pedal' or (actor.get('initialState') or {}).get('posture') != 'sitting':
            continue
        seats = [objects[r['target']] for r in relations if r['subject'] == actor['id']
                 and r['kind'] == 'supported_by' and r.get('evidence') and r['evidence'] in request
                 and scene_prop_key(objects[r['target']].get('label')) == 'driver_seat']
        if len(seats) != 1:
            continue
        seat = seats[0]
        cars = [objects[r['target']] for r in relations if r['subject'] == seat['id']
                and r['kind'] in ('inside','attached_to','moves_with') and r.get('evidence') and r['evidence'] in request
                and scene_prop_key(objects[r['target']].get('label')) == 'car']
        wheel_tracks = [track for track in tracks if track['subject'] == actor['id'] and track['action'] == 'hold'
                        and track.get('ownership') in (None,'keep') and track.get('target') in objects
                        and scene_prop_key(objects[track['target']].get('label')) == 'steering_wheel']
        wheel_ids = {t['target'] for t in wheel_tracks}
        if len(cars) != 1 or len(wheel_ids) > 1:
            continue
        car = cars[0]
        wheel = objects[next(iter(wheel_ids))] if wheel_ids else None
        mirrors = [row for row in objects.values() if row['kind']=='prop'
                   and re.fullmatch(r'거울|룸미러|백미러|(?:rear[- ]?view )?mirror',row['label'],re.I)]
        mirror = mirrors[0] if len(mirrors)==1 and re.search(r'거울을?\s*보며|\blooks? in the mirror\b',request,re.I) else None
        fixtures = [row for row in (seat,pedal,wheel,mirror) if row is not None]
        fixture_ids = {row['id'] for row in fixtures}
        if (any(row.get('geometryLocked') for row in [actor, car, *fixtures])
                or any(l['subject'] in fixture_ids | {actor['id']} and l['parent'] != car['id'] for l in links['attachments'])
                or any(t['subject'] == actor['id'] and t['action'] in ('walk','run','move','stand_up','sit') for t in tracks)):
            continue
        car_anchors = {name:[v*s for v,s in zip(point,car['size'])]
                       for name,point in scene_anchor_definitions(car).items()}
        seat_point = car_anchors['seat']
        seat_point[2] = max(seat_point[2], .51*actor['size'][2]+.001)
        foot = pedal_track.get('hand') or 'right'
        targets = [(seat,'seat',seat_point), (pedal,foot+'_pedal',car_anchors[foot+'_pedal'])]
        if wheel:
            center = [(left+right)/2 for left,right in zip(car_anchors['left_contact'],car_anchors['right_contact'])]
            rim = scene_anchor_definitions(wheel)['right_contact']
            targets.append((wheel,'right_contact',[center[0]+rim[0]*wheel['size'][0],center[1],center[2]]))
        links['attachments'] = [row for row in links['attachments'] if row['subject'] not in fixture_ids]
        for fixture, anchor, point in targets:
            local = scene_anchor_definitions(fixture)[anchor]
            offset = [v-a*s for v,a,s in zip(point,local,fixture['size'])]
            links['attachments'].append({'subject':fixture['id'],'parent':car['id'],'offset':offset,
                                         'yawOffset':0.,'start':0.,'end':links['duration']})
            fixture['yaw'] = car['yaw']
        if mirror:
            windshield = car_anchors['camera']
            links['attachments'].append({'subject':mirror['id'],'parent':car['id'],
                                         'offset':[0.,windshield[1],windshield[2]+.10*car['size'][2]],
                                         'yawOffset':0.,'start':0.,'end':links['duration']})
            mirror['yaw'] = car['yaw']
        seat_anchor = [v*s for v,s in zip(scene_anchor_definitions(seat)['seat'],seat['size'])]
        seat_anchor[2] -= .51*actor['size'][2]
        links['attachments'].append({'subject':actor['id'],'parent':seat['id'],'offset':seat_anchor,'anchor':'seat',
                                     'yawOffset':0.,'start':0.,'end':links['duration']})
        actor['yaw'] = car['yaw']
        for shot in plan['scenes']:
            setup = shot['camera']
            policy = setup.get('directionPolicy') or {}
            people = [ident for ident in setup['focus'] if objects.get(ident,{}).get('kind')=='human']
            card = shot.get('sourceCard')
            if (policy.get('view')=='side' and people==[actor['id']]
                    and type(card) is int and 0<=card<len(sections)
                    and any(re.search(r'조수석\s*(?:방향|쪽|측)|\bpassenger[- ]side\b',line,re.I)
                            for line in _camera_source_lines(sections[card]['text']))):
                setup['focus'] = [actor['id'],*[ident for ident in setup['focus'] if ident!=actor['id']]]
                policy['reference'] = 'subject'
                if not setup.get('interior') and setup['movement']=='locked':
                    anchor='passenger_camera_low' if setup['elevation']<0 else 'passenger_camera'
                    setup['interior']={'parent':car['id'],'anchor':anchor}
        for hold in wheel_tracks:
            hand=hold.get('hand') or 'right'
            links['contacts'].append({'subject':actor['id'],'target':wheel['id'],'hand':hand,
                                      'anchor':hand+'_contact','start':hold['start'],'end':hold['end'],'tolerance':.08})
        changes.append({'subject':actor['id'],'target':car['id'],'reason':'driver_controls_use_vehicle_frame'})
        card = pedal_track.get('sourceCard')
        if (type(card) is int and 0 <= card < len(sections)
                and re.search(r'(?:차량|자동차|차)(?:이|가|는|은)\s*[^.\n]{0,24}(?:나아간다|나아가며|나아가고|전진한다|전진하며)|\bcar\s+(?:moves?|drives?)\s+forward\b',
                              sections[card]['text'],re.I)
                and not any(t['subject']==car['id'] and t['action'] in ('move','walk','run','turn') for t in tracks)):
            if not any(r['subject']==car['id'] and r['kind'] in ('supported_by','inside','attached_to','rides_with') for r in relations):
                car['position'] = [*car['position'][:2],0.]
            distance=1.2*(pedal_track['end']-pedal_track['start'])
            forward=_scene_rotate_xy([0.,distance,0.],car['yaw'])
            destination=[a+b for a,b in zip(car['position'],forward)]
            tracks.append({'subject':car['id'],'action':'move','target':None,'position':destination,'yaw':car['yaw'],
                           'start':pedal_track['start'],'end':pedal_track['end'],'channel':'movement',
                           'sourceCard':card,'sourceBeat':pedal_track.get('sourceBeat',card)})
            changes.append({'subject':car['id'],'reason':'source_pedal_and_vehicle_advance','distance':distance})
        _restore_driver_gaze(plan, actor, sections, changes, mirror=mirror)
        break


def _restore_driver_gaze(plan, actor, sections, changes, *, mirror=None):
    from ..scenario.contract import scene_directive

    active = plan['tracks']
    for card, section in enumerate(sections):
        shots = [s for s in plan['scenes'] if s.get('sourceCard') == card]
        if not shots:
            continue
        action_text = ' '.join(directive[1] for line in section['text'].splitlines()
                               if (directive := scene_directive(line.strip().removeprefix('- ')))
                               and directive[0] == 'action' and _is_clause_subject(directive[1],actor))
        if not action_text:
            continue
        start,end=min(s['start'] for s in shots),max(s['end'] for s in shots)
        if end-start < .75:
            continue
        owned = [t for t in active if t['subject']==actor['id'] and t['start']<end and t['end']>start]
        gaze = [t for t in owned if action_channel(t['action'],t.get('bodyPart'))=='gaze']
        base={'subject':actor['id'],'target':None,'position':actor['position'][:],'yaw':actor['yaw'],
              'channel':'gaze','sourceCard':card,'sourceBeat':shots[0].get('sourceBeat',card),'end':end}
        if re.search(r'(?:전방|정면)을?\s*(?:응시|주시)',action_text) and not gaze:
            if mirror and re.search(r'거울을?\s*보며|\blooks? in the mirror\b',action_text,re.I):
                cutoff=start+min(.65,(end-start)/3)
                active.append({**base,'action':'turn','target':mirror['id'],'bodyPart':'head',
                               'tracking':'continuous','start':start,'end':cutoff})
                start=cutoff
            active.append({**base,'action':'look_forward','start':start})
        elif re.search(r'창밖을?\s*내다보',action_text) and len(gaze)==1 and gaze[0]['action']=='head_tilt':
            tilt=gaze[0]
            cutoff=start+min(.6,(end-start)/3)
            tilt['start']=cutoff
            active.append({**base,'action':'avert_gaze','headAngle':40.,'start':start,'end':cutoff})
        elif re.search(r'(?:잠깐|잠시)[^.\n]{0,18}(?:윙크|바라|응시)[^.\n]{0,24}다시\s*(?:정면|전방)',action_text):
            looks=[t for t in owned if t['action']=='turn' and t.get('target')=='camera'
                   and t['start']==start and t['end']==end]
            if len(looks)!=1 or gaze and gaze!=looks:
                continue
            cutoff=start+min(.65,(end-start)/3)
            looks[0].update(end=cutoff,bodyPart='head',channel='gaze',faceCamera=False,tracking='continuous')
            active.append({**base,'action':'look_forward','start':cutoff})
        else:
            continue
        changes.append({'subject':actor['id'],'card':card,'reason':'source_driver_gaze_window'})
    active.sort(key=lambda t:t['start'])


def _prepare_camera_bows(plan, request, changes):
    from .scene_intent import _faces_camera, source_scene_sections

    sections = source_scene_sections(request)
    people = {s['id']: s for s in plan['subjects'] if s['kind'] == 'human'}
    props = {s['id'] for s in plan['subjects'] if s['kind'] == 'prop'}
    tracks = plan['tracks']
    for bow in tuple(tracks):
        actor = people.get(bow['subject'])
        card = bow.get('sourceCard')
        if (not actor or bow['action'] != 'bow' or bow.get('target') not in (None, 'camera')
                or type(card) is not int or not 0 <= card < len(sections)):
            continue
        initial = actor.get('initialState') or {}
        if initial.get('facingPart') != 'body' or initial.get('facingTarget') not in props:
            continue
        text = re.sub(r'["“][^"”]*["”]', '', sections[card]['text'])
        direct = re.search(r'(?:카메라|렌즈)(?:를|을)?\s*향해\s*(?:정중하게\s*|천천히\s*)?(?:고개를\s*숙|인사)|'
                           r'\bbows?\s+(?:to|toward)\s+(?:the\s+)?camera\b', text, re.I)
        named = [ident for ident, person in people.items() if _mentions_entity(text, person)]
        if len(people) > 1 and named != [actor['id']]:
            continue
        if re.search(r'고개를\s*숙이지\s*(?:않|말)|인사하지\s*(?:않|말)|\b(?:do not|never)\s+bow', text, re.I):
            continue
        start, end = bow['start'], bow['end']
        owned = [t for t in tracks if t['subject'] == actor['id'] and t['start'] < end and start < t['end']]
        head = any(t.get('target') == 'camera' and t.get('bodyPart') == 'head' for t in owned)
        if not (direct or (head and _faces_camera(text))):
            continue
        if end - start < 6 / 24 or any(
                action_channel(t['action'], t.get('bodyPart')) in ('movement', 'posture') for t in owned):
            continue
        # Reserve the opening of the existing bow window for body alignment.
        # Keep following the camera through the bow so the inherited yaw cannot snap back.
        lead = min(.5, (end - start) * .33)
        turn = {key: bow[key] for key in ('subject', 'position', 'yaw', 'sourceBeat', 'sourceCard') if key in bow}
        turn.update(action='turn', target='camera', bodyPart='body', channel='movement',
                    start=start, end=end, faceCamera=True, faceCameraTurnFraction=lead / (end - start))
        tracks.append(turn)
        bow['start'] = start + lead
        changes.append({'reason': 'camera_bow_body_alignment', 'subject': actor['id'],
                        'sourceCard': card, 'ready': bow['start']})


def _prepare_object_bows(plan, sections, changes):
    from ..scenario.sections import mask_dialogue

    objects = {row['id']: row for row in plan['subjects']}
    tracks = plan['tracks']
    turns = []
    for bow in tuple(tracks):
        card, target = bow.get('sourceCard'), objects.get(bow.get('target'))
        if (bow['action'] not in ('bend', 'bow') or not target or target['kind'] != 'prop'
                or objects[bow['subject']]['kind'] != 'human' or type(card) is not int or not 0 <= card < len(sections)):
            continue
        text = mask_dialogue(sections[card]['text'])
        clauses = re.split(r'(?<!\d)\.|\.(?!\d)|[!?。\n]', text)
        evidence = [line for line in clauses if _mentions_entity(line, target) and re.search(
            r'(?:허리|상체).{0,12}(?:굽|숙)|\bbow(?:s|ed|ing)?\b', line, re.I)
            and not re.search(r'숙이지|굽히지|인사하지|\b(?:never|do not)\b', line, re.I)]
        if len(evidence) != 1 or (bow['action'] == 'bend' and not re.search(r'인사|절을|\bbow', evidence[0], re.I)):
            continue
        angles = re.findall(r'(\d+(?:\.\d+)?)\s*(?:도|°|degrees?\b)', evidence[0], re.I)
        start, end = bow['start'], bow['end']
        related = [row for row in tracks if row is not bow and row['subject'] == bow['subject']
                   and row['start'] < end and row['end'] > start]
        if any(action_channel(row['action'], row.get('bodyPart')) in ('movement', 'posture', 'gesture') for row in related):
            continue
        turn_requested = any(_mentions_entity(line, target) and re.search(
            r'(?:몸(?:통)?|상체)\s*(?:을|를)?\s*돌|\bturn(?:s|ed|ing)?\s+(?:(?:her|his|their)\s+body\s+)?(?:to|toward|around)',
            line, re.I) for line in clauses)
        if turn_requested and end - start >= 6 / 24:
            turn_end = start + min(.75, (end - start) / 3)
            turn = {key: bow[key] for key in ('subject', 'target', 'position', 'sourceBeat', 'sourceCard') if key in bow}
            turns.append({**turn, 'action': 'turn', 'channel': 'movement', 'bodyPart': 'body',
                          'yaw': 0, 'tracking': 'once', 'start': start, 'end': turn_end})
            for gaze in related:
                if gaze['action'] == 'look_around' and gaze.get('target') == bow['target']:
                    bow['start'] = turn_end + min(.5, (end - turn_end) / 3)
                    gaze.update(action='turn', bodyPart='head', channel='gaze', tracking='once',
                                start=turn_end, end=bow['start'])
            bow['start'] = max(bow['start'], turn_end)
            changes.append({'reason': 'object_bow_body_alignment', 'subject': bow['subject'],
                            'target': bow['target'], 'sourceCard': card, 'ready': turn_end})
        bow.update(action='bow', channel='gesture')
        if len(angles) == 1 and 0 < float(angles[0]) <= 90:
            bow['bowAngle'] = float(angles[0])
    if turns:
        tracks.extend(turns)
        tracks.sort(key=lambda row: row['start'])


def _prepare_fixed_camera(plan, sections, changes):
    from .scene_intent import _source_camera_movement

    scenes = plan['scenes']
    for index, scene in enumerate(scenes):
        card = scene.get('sourceCard')
        if type(card) is not int or not 0 <= card < len(sections):
            continue
        text = sections[card]['text']
        if not any(re.search(r'카메라|\bcamera\b', line, re.I)
                   and not re.search(r'고정하지|고정\s*금지|\bnot\s+(?:static|locked)', line, re.I)
                   and (_source_camera_movement(line) == 'locked' or re.search(r'(?:카메라(?:는|가)?\s+제자리|\bcamera\s+stays?\s+in\s+place)', line, re.I))
                   for line in text.splitlines()):
            continue
        camera = scene['camera']
        if camera.get('movement') != 'locked':
            continue
        policy = camera.get('directionPolicy', {})
        first = index
        while first > 0 and scenes[first]['camera'].get('transition') != 'cut':
            prior = scenes[first - 1]['camera']
            prior_policy = prior.get('directionPolicy', {})
            if (prior.get('movement') != 'locked' or prior['framing'] != camera['framing']
                    or prior.get('elevation') != camera.get('elevation')
                    or any(prior_policy.get(key) != policy.get(key) for key in ('view', 'offset', 'stageFront'))
                    or (prior_policy.get('reference') == 'world') != (policy.get('reference') == 'world')):
                break
            first -= 1
        group = scenes[first:index + 1]
        focus = list(dict.fromkeys(ident for shot in group for ident in shot['camera']['focus']))
        shared = {**camera, 'movement': 'locked', 'focus': focus,
                  'directionPolicy': {'reference': 'group' if len(focus) > 1 else 'subject', 'view': 'front',
                                      'allowOcclusion': False, **policy, 'lockPosition': True}}
        for shot in group:
            shot['camera'] = {**shared, 'transition': shot['camera'].get('transition', 'continuous')}
        changes.append({'reason': 'source_fixed_camera_position', 'sourceCard': card, 'shots': [first, index]})


def prepare_execution_links(design,*,relations,request,duration,authored_direction=False):
    result=deepcopy(design);report={'changes':[],'issues':[],'aiCalls':0}
    from .scene_relations import prepare_initial_ownership
    result,relations,ownership=prepare_initial_ownership(result,relations,request)
    report['changes'].extend(ownership['changes'])
    report['issues'].extend(ownership['warnings'])
    _prepare_camera_bows(result, request, report['changes'])
    from .scene_intent import source_scene_sections
    source_cards = source_scene_sections(request)
    _prepare_object_bows(result, source_cards, report['changes'])
    _prepare_fixed_camera(result, source_cards, report['changes'])
    if 'executionLinks' in result:
        links=result['executionLinks'];old=links.get('duration')
        if old and old!=duration:
            for key in ('attachments','contacts','requirements'):
                for row in links[key]:
                    row['start']*=duration/old;row['end']*=duration/old
            links['duration']=duration
            report['changes'].append({'field':'executionLinks.duration','before':old,'after':duration,'reason':'execution_link_retiming'})
        result,refresh=refresh_execution_links(result);report['changes'].extend(refresh['changes'])
        return result,report
    normalize_object_sizes(result,request,report['changes'])
    objects={s['id']:s for s in result['subjects']}
    links={'attachments':[],'contacts':[],'requirements':[],'duration':duration};result['executionLinks']=links
    sections=re.split(r'(?:장면|scene)\s*\d+[^\n]*\n',request,flags=re.I)[1:]
    candidates=[]
    handled=set()
    if authored_direction:
        authored,handled=_authored_seat_links(result,relations,objects,duration)
        links['attachments'].extend(authored)
        if authored:
            report['changes'].extend({'subject':link['subject'],'target':link['parent'],
                                      'reason':'authored_seat_interval','start':link['start'],'end':link['end']}
                                     for link in authored)
    for relation in relations:
        a,b=objects.get(relation.get('subject')),objects.get(relation.get('target'))
        if not a or not b or (a['id'],b['id']) in handled:continue
        kind=relation.get('kind');kind='attached_to' if kind=='moves_with' else kind;anchors=scene_anchor_definitions(b)
        seated=(a.get('initialState') or {}).get('posture')=='sitting'
        evidence=relation.get('evidence','')
        clauses=[line for line in request.splitlines() if _mentions_entity(line,a)]
        if evidence and evidence in request:clauses.append(evidence)
        seat_evidence=any(re.search(r'운전석|탑승|승객|운전자|driver|passenger|aboard|sit[^.\n]*inside',line,re.I) for line in clauses)
        if kind=='supported_by' and (authored_direction or not(seated and seat_evidence and anchors.get('seat'))):continue
        if kind not in ('inside','attached_to','rides_with','supported_by'):continue
        candidates.append((a,b,kind,seated,anchors))
    parents={};invalid=False
    for a,b,kind,seated,anchors in candidates:
        if a['id'] in parents and parents[a['id']]!=b['id']:
            report['issues'].append({'kind':'conflicting_parents','subject':a['id']});invalid=True
        parents[a['id']]=b['id']
    for child in parents:
        chain=set();node=child
        while node in parents:
            if node in chain:
                report['issues'].append({'kind':'attachment_cycle','subject':child});invalid=True;break
            chain.add(node);node=parents[node]
    if invalid:
        links['requirements']=[{'kind':'unsupported_'+i['kind'],'subject':i['subject'],'target':None,'start':0,'end':duration} for i in report['issues']]
        return result,report
    seats=set()
    for a,b,kind,seated,anchors in candidates:
        if seated and b['id'] in seats:
            report['issues'].append({'kind':'seat_anchor_conflict','subject':a['id'],'target':b['id']});continue
        if kind in ('inside','supported_by','rides_with') and not anchors.get('seat'):
            report['issues'].append({'kind':'anchor_unavailable','subject':a['id'],'target':b['id'],'anchor':'seat'});continue
        initial_yaw=b['yaw'];offset=_scene_rotate_xy([x-y for x,y in zip(a['position'],b['position'])],-initial_yaw)
        if seated and anchors.get('seat'):
            seats.add(b['id'])
            offset=[x*y for x,y in zip(anchors['seat'],b['size'])];offset[2]-=.51*a['size'][2]
            if offset[2]<0 and a.get('sizeMode') is None and max(a['size'])==min(a['size']) and not re.search(r'(?:키|height)\s*[:=]?\s*\d|배율|\d\s*배로|scale|giant|거인',request,re.I):
                # A legacy generated scalar may be height rather than scale. Resolve only
                # when the explicit seated enclosure rules out the original interpretation.
                height=a['size'][2];candidate=height/1.94;seat=anchors['seat'][2]*b['size'][2]
                parts=scene_local_prop_parts(b)
                top=max((p[1][2]+p[2][2]/2 for p in parts),default=0)*b['size'][2]
                if 1.3<=height<=2.5 and seat>=.51*candidate and top-seat>=1.01*candidate:
                    before=a['size'][:];a['size']=[candidate]*3;a['sizeMode']='scale';offset[2]=seat-.51*candidate
                    report['changes'].append({'subject':a['id'],'field':'size','before':before,'after':a['size'][:],'reason':'seated_enclosure_resolves_legacy_height','evidence':request})
            if offset[2]<0:
                report['issues'].append({'kind':'seat_size_unsupported','subject':a['id'],'target':b['id']});continue
            before=a['position'][:];a['position']=[x+y for x,y in zip(b['position'],_scene_rotate_xy(offset,initial_yaw))];a['yaw']=initial_yaw
            report['changes'].append({'subject':a['id'],'field':'position','before':before,'after':a['position'][:],'reason':'parent_seat_anchor'})
        link={'subject':a['id'],'parent':b['id'],'offset':offset,'yawOffset':a['yaw']-b['yaw'],'start':0,'end':duration}
        if seated and anchors.get('seat'):link['anchor']='seat'
        if scene_prop_key(b.get('label'))=='car' and a['kind']=='human':
            actor_tracks=[track for track in result['tracks'] if track['subject']==a['id']]
            entries=[track for track in actor_tracks if track['action']=='sit'
                     and track.get('target')==b['id']]
            exits=[track for track in actor_tracks if track['action']=='stand_up'
                   and track.get('target')==b['id']]
            if len(entries)<=1 and len(exits)<=1 and (entries or seated and exits):
                if entries and not seated:
                    entry=entries[0]
                    parent_pose=sample_track(result,b['id'],entry['end'])
                    offset=[axis*scale for axis,scale in zip(anchors['seat'],b['size'])]
                    offset[2]=max(0.,offset[2]-.51*a['size'][2])
                    entry['position']=[x+y for x,y in zip(parent_pose['position'],
                                   _scene_rotate_xy(offset,parent_pose['yaw']))]
                    entry['yaw']=parent_pose['yaw']
                    link.update(start=entry['end'],offset=offset,yawOffset=0.,anchor='seat')
                if exits and exits[0]['start']>link['start']:
                    link['end']=exits[0]['start']
                report['changes'].append({'subject':a['id'],'field':'attachmentInterval',
                    'after':[link['start'],link['end']],'reason':'authored_vehicle_seat_timeline'})
        if link['end']>link['start'] and link not in links['attachments']:
            links['attachments'].append(link)
        windows=() if authored_direction else _contact_windows(request,a,b,result['scenes'],duration)
        for begin,finish in windows:
            for hand in ('left','right'):
                key=hand+'_contact'
                if key in anchors:links['contacts'].append({'subject':a['id'],'target':b['id'],'hand':hand,'anchor':key,'start':begin,'end':finish,'tolerance':.08})
                else:report['issues'].append({'kind':'anchor_unavailable','subject':a['id'],'target':b['id'],'anchor':key})
        for shot in result['scenes']:
            section=sections[shot.get('sourceBeat',-1)] if sections and 0<=shot.get('sourceBeat',-1)<len(sections) else request
            if shot['camera']['focus']==[a['id']] and re.search(r'내부|inside|interior',section,re.I):
                if 'camera' in anchors:shot['camera']['interior']={'parent':b['id'],'anchor':'camera'}
                else:report['issues'].append({'kind':'anchor_unavailable','subject':a['id'],'target':b['id'],'anchor':'camera'})
    if authored_direction:
        _link_driving_controls(result,relations,objects,request,links,report['changes'])
    for track in result['tracks']:
        actor=objects[track['subject']]
        if track.get('tracking')=='once' and track.get('target') in objects and any(_mentions_entity(line,actor) and re.search(r'계속.*바라|continuously.*look|keep.*looking',line,re.I) for line in request.splitlines()):
            before=deepcopy(track);track['tracking']='continuous'
            report['changes'].append({'subject':actor['id'],'before':before,'after':deepcopy(track),'reason':'source_continuous_gaze'})
    # Keep source-backed motion spanning cuts; use original section boundaries.
    sections=re.split(r'(?:장면|scene)\s*\d+[^\n]*\n',request,flags=re.I)[1:]
    tracks=result['tracks']
    for beat,section in enumerate(sections):
        for actor in objects.values():
            if actor['kind']=='quadruped' and any(_mentions_entity(line,actor) and re.search(r'꼬리.*흔|wag.*tail',line,re.I) for line in section.splitlines()):
                shot=next((s for s in result['scenes'] if s.get('sourceBeat')==beat),None)
                if shot:links['requirements'].append({'kind':'tail_wag','subject':actor['id'],'target':None,'start':shot['start'],'end':shot['end']})
    for track in list(tracks):
        if track['action'] not in ('move','walk','run','fly'):continue
        actor=objects[track['subject']];beat=track.get('sourceBeat');before=deepcopy(track)
        if isinstance(beat,int) and beat+1<len(sections):
            next_shot=next((s for s in result['scenes'] if s.get('sourceBeat')==beat+1),None)
            continued=any(_mentions_entity(line,actor) and re.search(r'계속.*(?:이동|전진)|continue.*(?:mov|driv)|maintain.*course',line,re.I) for line in sections[beat+1].splitlines())
            if next_shot and continued and not any(t is not track and t['subject']==track['subject'] and t.get('channel',action_channel(t['action'])) in ('movement','posture') and t['start']<next_shot['end'] and t['end']>track['end'] and t['action']!='idle' for t in tracks):
                track['end']=next_shot['end']
                for idle in list(tracks):
                    if idle is track or idle['subject']!=track['subject'] or idle['action']!='idle' or idle.get('channel')!='movement':continue
                    if idle['start']<track['end'] and idle['end']>before['end']:
                        old_idle=deepcopy(idle)
                        if idle['end']<=track['end']:tracks.remove(idle)
                        else:idle['start']=track['end']
                        report['changes'].append({'subject':idle['subject'],'before':old_idle,'after':deepcopy(idle) if idle in tracks else None,'reason':'source_continuation_supersedes_idle'})
        own=sections[beat] if isinstance(beat,int) and beat<len(sections) else ''
        stop=any(_mentions_entity(line,actor) and re.search(r'(?:뒤|후|then|after).*(?:멈|정지|stop)',line,re.I) for line in own.splitlines())
        if stop and not (track.get('target') and (track.get('motion') or {}).get('reference')=='target'):
            origin=sample_track(result,track['subject'],track['start'])['position'];distance=math.dist(origin,track['position']);end=track['end'];span=end-track['start']
            speed=2.4 if track['action']=='run' else .9
            moving=min(span*.8,max(1/24,distance/speed))
            if span-moving>=1/24:
                track['end']=track['start']+moving
                tracks.append({**track,'action':'idle','start':track['end'],'end':end})
                links['requirements'].append({'kind':'stop','subject':track['subject'],'target':None,'start':track['end'],'end':end})
        if before!=track:report['changes'].append({'subject':track['subject'],'before':before,'after':deepcopy(track),'reason':'source_backed_timeline_preservation'})
    if any(c.get('reason')=='source_backed_timeline_preservation' for c in report['changes']):
        tracks.sort(key=lambda t:(t['start'],t.get('channel',''),t['subject']))
    if authored_direction:
        from ..layout.vehicle_motion import restore_straight_vehicle_motion
        vehicle_changes = restore_straight_vehicle_motion(result, request, relations)
        if vehicle_changes:
            report['changes'].extend(vehicle_changes)
            tracks.sort(key=lambda t: (t['start'], t.get('channel', ''), t['subject']))
    links['requirements'] += [{'kind':'contact','subject':c['subject'],'target':c['target'],'start':c['start'],'end':c['end']} for c in links['contacts']]
    first_shot=result['scenes'][0]
    if sections and re.search(r'준비|자료.*검토|prepare|review.*documents',sections[0],re.I) and not re.search(r'동시에|simultaneously',sections[0],re.I):
        for actor in objects.values():
            if actor['kind']=='human':links['requirements'].append({'kind':'preparation','subject':actor['id'],'target':None,'start':first_shot['start'],'end':first_shot['end']})
    for track in tracks:
        beat=track.get('sourceBeat');actor=objects[track['subject']]
        if track['action']=='idle' and isinstance(beat,int) and beat<len(sections) and any(_mentions_entity(line,actor) and re.search(r'멈|정차|stop',line,re.I) for line in sections[beat].splitlines()):
            req={'kind':'stop','subject':actor['id'],'target':None,'start':track['start'],'end':track['end']}
            if req not in links['requirements']:links['requirements'].append(req)
        if track.get('channel',action_channel(track['action']))=='gesture' and track.get('target') in parents and re.search(r'(?:정차|멈춘).*?(?:뒤|후)|after.*stop',request,re.I):
            links['requirements'].append({'kind':'after_stop','subject':track['subject'],'target':parents[track['target']],'start':track['start'],'end':track['end']})
    for actor in objects.values():
        if any(_mentions_entity(line,actor) and re.search(r'바닥|도로|ground|road',line,re.I) and re.search(r'뜨지|통과하지|접지|위에서 이동|not float|grounded',line,re.I) for line in request.splitlines()):
            links['requirements'].append({'kind':'ground','subject':actor['id'],'target':None,'start':0,'end':duration})
    # Required contact survives model relationship/anchor omissions.
    for actor in objects.values():
        if actor['kind']!='human':continue
        contact_requested=any(_mentions_entity(line,actor) and re.search(r'양손|both hands',line,re.I) and re.search(r'잡|접촉|hold|grip|touch',line,re.I) for line in request.splitlines())
        if contact_requested and not any(c['subject']==actor['id'] for c in links['contacts']) and not any(i.get('subject')==actor['id'] for i in report['issues']):
            report['issues'].append({'kind':'contact_target_unresolved','subject':actor['id']})
    collision_lines = [line for line in request.splitlines()
                       if re.search(r'충돌하지|no collision|not collide',line,re.I)]
    for actor in sorted(objects.values(),key=lambda a:a['kind']=='prop'):
        if actor['kind']=='quadruped' and any(_mentions_entity(line,actor) and re.search(r'도로.*진입하지|not enter.*road|stay.*walkway',line,re.I) for line in request.splitlines()):
            report['issues'].append({'kind':'movement_region_unresolved','subject':actor['id']})
        for target in objects.values():
            if target['id']==actor['id']:continue
            if any(_mentions_entity(line,actor) and _mentions_entity(line,target) for line in collision_lines):
                if not any(v['kind']=='collision_free' and {v['subject'],v['target']}=={actor['id'],target['id']} for v in links['requirements']):
                    links['requirements'].append({'kind':'collision_free','subject':actor['id'],'target':target['id'],'start':0,'end':duration})
    for attachment in links['attachments']:
        if any(t['subject']==attachment['parent'] and t['action']=='turn' and t.get('target') is not None for t in tracks):
            report['issues'].append({'kind':'target_dependent_parent_heading','subject':attachment['subject'],'target':attachment['parent']})
    for issue in report['issues']:
        links['requirements'].append({'kind':'unsupported_'+issue['kind'],'subject':issue['subject'],'target':issue.get('target'),'start':0,'end':duration})
    report['attachments']=deepcopy(links['attachments'])
    if not any(links[k] for k in ('attachments','contacts','requirements')):result.pop('executionLinks')
    return result,report


def refresh_execution_links(design):
    result=deepcopy(design);objects={s['id']:s for s in result['subjects']};changes=[]
    for link in result.get('executionLinks',{}).get('attachments',[]):
        child,parent=objects[link['subject']],objects[link['parent']]
        if link.get('anchor')=='seat':
            anchor=scene_anchor_definitions(parent).get('seat')
            if anchor:
                link['offset']=[x*y for x,y in zip(anchor,parent['size'])];link['offset'][2]-=.51*child['size'][2]
                if link['start']>0 and scene_prop_key(parent.get('label'))=='car':
                    link['offset'][2]=max(0.,link['offset'][2])
        if link['start']==0:
            expected=sample_track(result,child['id'],0)
            if child['position']!=expected['position']:
                changes.append({'subject':child['id'],'field':'position','before':child['position'][:],'after':expected['position'][:],'reason':'dependent_transform_recalculation'})
                child['position']=expected['position'][:]
    return result,{'changes':changes,'aiCalls':0}


def _detour_routes(origin,destination,low,high):
    """Candidate routes around both sides of an inflated obstacle footprint."""
    from itertools import permutations
    corners=[[x,y,origin[2]] for x in (low[0],high[0]) for y in (low[1],high[1])]
    candidates=[[p] for p in corners]+[list(pair) for pair in permutations(corners,2)]
    return sorted(candidates,key=lambda route:sum(
        math.dist(a,b) for a,b in zip([origin,*route],[*route,destination])))


def _pass_by_routes(origin, target, boxes, clearance):
    """Build routes on either side of the other person's swept footprint."""
    delta = [target[i] - origin[i] for i in (0, 1)]
    length = math.hypot(*delta)
    if length <= .1:
        return []
    axis = [value / length for value in delta]
    side = [-axis[1], axis[0]]
    corners = [(x - origin[0], y - origin[1]) for low, high in boxes
               for x in (low[0], high[0]) for y in (low[1], high[1])]

    def projected(vector):
        return [sum(a*b for a,b in zip(point, vector)) for point in corners]

    def point(forward, lateral):
        return [origin[i] + axis[i]*forward + side[i]*lateral for i in (0, 1)] + [origin[2]]

    longitudinal, lateral = projected(axis), projected(side)
    margin = clearance + .1
    entry = max(0., min(longitudinal) - margin)
    exit_at = max(longitudinal) + margin
    offsets = sorted((min(lateral) - margin, max(lateral) + margin), key=abs)
    return [(point(exit_at, offset), [point(entry, offset)]) for offset in offsets]


def original_approach(track):
    motion = track.get('motion') or {}
    evidence = motion.get('evidence') or ''
    fixed_distance = motion.get('distance') is not None and re.search(
        r'\d\s*(?:m\b|미터|걸음)|한\s*걸음|one\s+step', evidence, re.I)
    return motion.get('reference') == 'target' and motion.get('mode') in (None, 'approach', 'slow') and not fixed_distance


def _stage_pickup_support(plan, actor, item, support, track, request):
    """Recover a usable interior surface when the source names the container."""
    from .scene_intent import source_scene_sections

    card = track.get('sourceCard')
    sections = source_scene_sections(request)
    if type(card) is not int or not 0 <= card < len(sections):
        return None
    clause = sections[card]['text']
    if (not _mentions_entity(clause, item) or not _mentions_entity(clause, support)
            or not re.search(r'에서|\b(?:from|out of)\b', clause, re.I)
            or any(link.get('subject') == item['id'] and link.get('kind') in ('inside','supported_by','attached_to')
                   for link in (plan.get('spatialContext') or {}).get('relations', ()))
            or any(row.get('prop') == item['id'] for row in plan.get('initialOwnership', ()))
            or any(row['subject'] == item['id'] or row.get('target') == item['id'] and row['action'] == 'hold'
                   for row in plan['tracks'] if row['start'] < track['start'])):
        return None
    # Wide thin parts at multiple heights identify an open storage fixture.
    surfaces = [(center, size) for shape, center, size, _ in scene_local_prop_parts(support)
                if shape == 'box' and min(size[0]*support['size'][0], size[1]*support['size'][1]) > .15
                and size[2]*support['size'][2] < .18]
    if len(surfaces) < 2:
        return None
    before = item['position'][:]
    if any(math.dist(before[:2], s['position'][:2]) < .3 for s in plan['subjects']
           if s['id'] not in (item['id'], support['id']) and s['kind'] == 'prop' and s['size'][2] > .35):
        return None
    subject_height = actor['size'][2]
    def height(surface):
        center, size = surface
        return support['position'][2] + (center[2] + size[2]/2) * support['size'][2]
    surface = min(surfaces, key=lambda part: abs(height(part) - 1.15 * subject_height))
    z = height(surface)
    if not .75 * subject_height <= z <= 1.40 * subject_height:
        return None
    center, size = surface
    facing = _scene_rotate_xy([0., 1., 0.], support['yaw'])
    origin = sample_track(plan, actor['id'], track['start'])['position']
    side = 1 if sum((origin[i]-support['position'][i])*facing[i] for i in (0,1)) >= 0 else -1
    reach_edge = max(0., size[1]*support['size'][1]/2 - max(item['size'][0], item['size'][1])/2)
    local = [center[0]*support['size'][0], center[1]*support['size'][1]+side*reach_edge, 0.]
    dx, dy, _ = _scene_rotate_xy(local, support['yaw'])
    item['position'] = [support['position'][0]+dx, support['position'][1]+dy, z]
    return {'subject': item['id'], 'target': support['id'], 'before': before, 'after': item['position'][:],
            'reason': 'registered_item_placed_on_accessible_storage_surface'}


def enforce_motion_clearance(design,request=''):
    """Resolve walking obstacles and validate explicit collision-free pairs.

    Validate the complete remaining timeline, reserving room for subsequent motion.
    Root origins, camera, timing, independent gestures and unrelated pairs are unchanged.
    """
    import time
    from ..resources.scene_motion import linked_root_sample
    from .scene_passage import passage_path, prepare_passage_tracks
    start=time.perf_counter();result=deepcopy(design)
    changes, issues = prepare_passage_tracks(result, request, mentions=_mentions_entity)
    pairs=[v for v in result.get('executionLinks',{}).get('requirements',[]) if v['kind']=='collision_free']
    detours=[t for t in result['tracks'] if (t.get('motion') or {}).get('mode')=='detour'
             and t['action'] in ('walk','run')]
    passes = [t for t in result['tracks'] if (t.get('motion') or {}).get('mode') == 'pass_by']
    from ..layout.office_layout import AISLE, OFFICE
    kind_by_id = {row['id']: row['kind'] for row in result['subjects']}
    office_aisle = bool(OFFICE.search(request) and AISLE.search(request))
    walking = [t for t in result['tracks']
               if t['action'] in ('walk','run','move')
               and kind_by_id.get(t['subject']) == 'human'
               and (t.get('passage') or not t.get('motionPath'))
               and (t.get('passage') or (t.get('motion') or {}).get('mode') in (None,'approach','slow','backward','sideways'))
               and t not in detours and t not in passes]
    if not pairs and not detours and not walking and not passes:
        return result,{'changes':changes,'issues':issues,'seconds':time.perf_counter()-start,'aiCalls':0}
    objects={s['id']:s for s in result['subjects']};end=max(s['end'] for s in result['scenes'])
    bounds={}
    for ident,actor in objects.items():
        if actor['kind']=='prop':
            parts=scene_local_prop_parts(actor)
            low=[min(p[1][i]-p[2][i]/2 for p in parts)*actor['size'][i] for i in range(3)]
            high=[max(p[1][i]+p[2][i]/2 for p in parts)*actor['size'][i] for i in range(3)]
        else:
            low,high=([-1,-.6,0],[1,.8,1.94]) if actor['kind']=='human' else ([-.4,-.8,0],[.4,.85,1.17])
            low=[v*s for v,s in zip(low,actor['size'])];high=[v*s for v,s in zip(high,actor['size'])]
        bounds[ident]=(low,high)
    def world_box(ident,t):
        pose=linked_root_sample(result,ident,t);low,high=bounds[ident]
        if objects[ident]['kind']=='human':
            from ..resources.scene_motion import human_pose
            joints=list(human_pose(pose)['joints'].values())+[[0,.18,1.76]]
            low=[(min(v[i] for v in joints)-.10)*objects[ident]['size'][i] for i in range(3)]
            high=[(max(v[i] for v in joints)+.10)*objects[ident]['size'][i] for i in range(3)]
            low[2]=0
        points=[_scene_rotate_xy([x,y,z],pose['yaw']) for x in (low[0],high[0]) for y in (low[1],high[1]) for z in (low[2],high[2])]
        return ([min(p[i] for p in points)+pose['position'][i] for i in range(3)],
                [max(p[i] for p in points)+pose['position'][i] for i in range(3)])
    moving_obstacles = {t['subject'] for t in result['tracks'] if t.get('action') not in (None, 'idle')}
    moving_obstacles.update(link['subject'] for link in result.get('executionLinks',{}).get('attachments',[]))
    routes_to_check = sorted([*detours, *walking, *passes], key=lambda row: row['start']) if passes else [*detours, *walking]
    for track in routes_to_check:
        automatic = track in walking
        passing = (track.get('motion') or {}).get('mode') == 'pass_by'
        actor=track['subject']
        target=track.get('target')
        candidates=[ident for ident,obj in objects.items() if ident!=actor
                    and obj.get('geometryRole') != 'region'
                    and (obj['kind']!='prop' or obj['size'][2]>.35)
                    and scene_prop_key(obj.get('label')) not in ('floor','road','stage','terrain','stairs','ramp')]
        passage = track.get('passage')
        if passage:
            candidates = [key for key in candidates if key != passage['boundary']]
            automatic = True
            passing = False
        if automatic:
            candidates = [key for key in candidates if objects[key]['kind'] == 'prop'
                          and key not in moving_obstacles]
            if not candidates:
                continue
        elif target not in objects or target==actor or target=='camera':
            issues.append({'kind':'detour_target_unresolved','subject':actor,
                           'requestedDestination':track['position'][:]})
            track.pop('motionPath',None)
            track['position']=sample_track(result,actor,track['start'])['position']
            continue
        if not automatic and target not in candidates:
            candidates.append(target)
        times=[track['start']+i*(track['end']-track['start'])/max(1,round((track['end']-track['start'])*24))
               for i in range(max(1,round((track['end']-track['start'])*24))+1)]
        clearance=.48*objects[actor]['size'][0]
        start_pose=sample_track(result,actor,track['start'])
        start_position=start_pose['position']
        end_position=track['position']
        if automatic and math.dist(start_position[:2], end_position[:2]) < .05:
            continue
        foreign={ident: [world_box(ident,t) for t in times] if ident in moving_obstacles
                 else [world_box(ident,times[0])]*len(times) for ident in candidates}
        # A parked chair has a narrower obstruction at hip height than a full desk
        # or partition. The generic explicit-detour envelope remains unchanged.
        contact_targets = {step['releaseTarget'] for step in result['tracks']
                              if automatic and step['subject'] == actor and step.get('releaseTarget')
                              and step.get('ownership') == 'release'
                              and abs(step['start']-track['end']) <= 1/24}
        contact_targets.update(link['target'] for link in result.get('spatialContext', {}).get('relations', [])
                                  if link.get('kind') == 'supported_by' and link['subject'] in contact_targets)
        contact_targets.update(step['target'] for step in result['tracks']
                               if automatic and step['subject'] == actor and step.get('target')
                               and step['action'] in ('open_door', 'open_drawer')
                               and abs(step['start']-track['end']) <= 1/24)
        margins = {ident: min(clearance, .28) if automatic and
                   (ident in contact_targets or scene_prop_key(objects[ident]['label']) == 'chair')
                   else clearance for ident in candidates}
        def penetration(position, box, margin):
            x,y,z=position;low,high=box
            if low[2] >= z+1.94*objects[actor]['size'][2] or high[2] <= z+.04:
                return 0
            return max(0,min(x-low[0]+margin,high[0]+margin-x,
                             y-low[1]+margin,high[1]+margin-y))

        def blockers():
            hits = set()
            previous = {ident:penetration(start_position,foreign[ident][0],margins[ident])
                        if automatic else 0 for ident in candidates}
            for index,t in enumerate(times):
                state=sample_track(result,actor,t)
                for ident in candidates:
                    depth=penetration(state['position'],foreign[ident][index],margins[ident])
                    # A seated actor may already touch the clearance margin.
                    if depth > previous[ident]+1e-6:
                        hits.add(ident)
                    previous[ident]=min(previous[ident],depth)
            return hits

        if passing:
            from .scene_execution_audit import pass_by_crossed
            target_start = linked_root_sample(result, target, track['start'])['position']
            target_end = linked_root_sample(result, target, track['end'])['position']
            before = deepcopy(track)
            for endpoint, route in _pass_by_routes(start_position, target_start, foreign[target], clearance):
                if any(abs(value) > 50 for point in [endpoint, *route] for value in point):
                    continue
                track.update(position=endpoint, motionPath=route,
                             yaw=face_camera_yaw(route[-1], endpoint, start_pose['yaw']))
                if (pass_by_crossed(start_position, target_start, endpoint, target_end) and not blockers()):
                    changes.append({'subject': actor, 'target': target, 'before': before,
                                    'after': deepcopy(track), 'reason': 'pass_by_route_resolved'})
                    break
            else:
                track.pop('motionPath', None)
                track.update(position=start_position[:], yaw=start_pose['yaw'])
                issues.append({'kind': 'pass_by_route_unresolved', 'subject': actor, 'target': target,
                               'start': track['start'], 'end': track['end']})
            continue

        # Use the actual manipulated object for the final approach when the
        # walk is paired with one pickup. The container remains an obstacle.
        pickup = {step['target'] for step in result['tracks']
                  if automatic and original_approach(track) and step['subject'] == actor
                  and step.get('sourceBeat') == track.get('sourceBeat')
                  and step['action'] == 'hold' and step.get('ownership') in (None, 'keep')
                  and step.get('target') in objects and objects[step['target']]['kind'] == 'prop'
                  and any(reach['action'] == 'reach' and reach['subject'] == actor
                          and reach.get('target') == step['target'] and reach.get('sourceBeat') == step.get('sourceBeat')
                          for reach in result['tracks'])}
        if len(pickup) == 1:
            item = next(iter(pickup))
            placement = (_stage_pickup_support(result, objects[actor], objects[item], objects[target], track, request)
                         if target in objects and target != item and objects[target]['kind'] == 'prop' else None)
            position = linked_root_sample(result, item, track['end'])['position']
            initial = deepcopy(track)
            previous_margin = margins.get(target)
            if placement and previous_margin is not None:
                # The stationary pickup faces the fixture. Use a face-on torso envelope
                # at this fixture while preserving normal clearance at other obstacles.
                margins[target] = min(previous_margin, .32 * objects[actor]['size'][0])
            routes = []
            for step in range(16):
                angle = step * math.tau / 16
                for radius in (.40, .46, .52):
                    endpoint = [position[0] + radius * objects[actor]['size'][0] * math.cos(angle),
                                position[1] + radius * objects[actor]['size'][1] * math.sin(angle), start_position[2]]
                    if any(penetration(endpoint, foreign[key][-1], margins[key]) > 0 for key in candidates):
                        continue
                    routes.append((endpoint, []))
                    # Use independent obstacle footprints to avoid blocking off the gap between furniture.
                    for key in candidates:
                        lo, hi = foreign[key][-1]
                        margin = margins[key] + .04
                        routes.extend((endpoint, route) for route in _detour_routes(
                            start_position, endpoint, [v-margin for v in lo], [v+margin for v in hi]))
            routes.sort(key=lambda row: sum(math.dist(a,b) for a,b in
                        zip([start_position,*row[1]], [*row[1],row[0]])))
            for endpoint, route in routes[:64]:
                track.update(position=endpoint, yaw=face_camera_yaw(endpoint, position, start_pose['yaw']))
                if route:
                    track['motionPath'] = route
                else:
                    track.pop('motionPath', None)
                if blockers():
                    continue
                for idle in result['tracks']:
                    if (idle['subject'] == actor and idle['action'] == 'idle'
                            and idle.get('sourceBeat') == track.get('sourceBeat')
                            and abs(idle['start'] - track['end']) <= 1e-6):
                        idle.update(position=endpoint[:], yaw=track['yaw'])
                changes.append({'subject': actor, 'target': item, 'before': initial, 'after': deepcopy(track),
                                'reason': 'pickup_approach_resolved'})
                break
            else:
                track.clear()
                track.update(initial)
            if track != initial:
                if placement:
                    changes.append(placement)
                    for hold in result['tracks']:
                        if (hold['subject'] == actor and hold.get('sourceBeat') == track.get('sourceBeat')
                                and hold.get('action') == 'hold' and hold.get('target') == item
                                and hold.get('ownership') in (None, 'keep')):
                            hold['pickupSupport'] = target
                continue
            if placement:
                objects[item]['position'] = placement['before']
            if previous_margin is not None:
                margins[target] = previous_margin

        passage_path_before = track.get('motionPath') if passage else None
        if not passage:
            track.pop('motionPath',None)
        direct_hits = blockers()
        if not direct_hits:
            continue
        before_detour = deepcopy(track)
        original_motion = track.get('motion')
        blocked_end = automatic and any(
            penetration(end_position,foreign[key][-1],margins[key])>0 for key in direct_hits)
        explicit_coordinate = blocked_end and re.search(
            r'(?:좌표|coordinates?)\s*(?:[:=]\s*)?[\[(]\s*-?\d', request, re.I)
        if blocked_end and not passage and not target and not explicit_coordinate and not any(
                (original_motion or {}).get(k) is not None for k in ('distance','evidence','reference')):
            dx,dy=[b-a for a,b in zip(start_position,end_position)][:2]
            for x,y in ((-dy,dx),(dy,-dx),(-dx,-dy)):
                destination=[start_position[0]+x,start_position[1]+y,end_position[2]]
                if (any(abs(value)>50 for value in destination) or any(
                        penetration(destination,foreign[key][-1],margins[key])>0 for key in candidates)):
                    continue
                track['position']=destination
                if not blockers():
                    track['yaw']=face_camera_yaw(start_position,destination,start_pose['yaw'])
                    changes.append({'subject':actor,'field':'position','before':end_position,
                                    'after':destination,'reason':'open_walk_avoids_obstacle',
                                    'obstacles':sorted(direct_hits)})
                    break
            else:
                track['position']=end_position
            if track['position'] != end_position:
                continue
        if automatic:
            track['motion'] = {**(original_motion or {'reference':'absolute','distance':None,'evidence':None}),
                               'mode':'detour'}
        boxes = [box for key in direct_hits for box in foreign[key]] if automatic else foreign[target]
        low=[min(box[0][i] for box in boxes)-clearance-.1 for i in (0,1)]
        high=[max(box[1][i] for box in boxes)+clearance+.1 for i in (0,1)]
        routes = [(end_position, route) for route in _detour_routes(start_position,end_position,low,high)] if not blocked_end else []
        if (blocked_end and not passage and not explicit_coordinate and target in objects and original_motion
                and original_motion.get('reference')=='target'
                and not (original_motion.get('distance') is not None and re.search(
                    r'\d\s*(?:m\b|미터|걸음)|한\s*걸음|one\s+step', original_motion.get('evidence') or '', re.I))
                and original_motion.get('mode') in (None,'approach','slow')
                and original_motion.get('evidence') and original_motion['evidence'] in request):
            goal = sample_track(result,target,track['end'])['position']
            # Prefer stopping on the approach ray. Crossing to the far side
            # changes the staging and can put the destination in front of the actor.
            def clear_endpoint(position):
                return not any(penetration(position, foreign[key][-1], margins[key]) > 0
                               for key in candidates)

            if clear_endpoint(start_position):
                lo, hi = 0., 1.
                for _ in range(20):
                    mid = (lo + hi) / 2
                    candidate = [a + (b - a) * mid for a, b in zip(start_position, end_position)]
                    if clear_endpoint(candidate):
                        lo = mid
                    else:
                        hi = mid
                near = [a + (b - a) * lo for a, b in zip(start_position, end_position)]
                if math.dist(near[:2], start_position[:2]) >= .05:
                    routes.append((near, []))
            alternatives = [end_position[:axis]+[side]+end_position[axis+1:]
                            for axis in (0,1) for side in (low[axis],high[axis])]
            for endpoint in sorted(alternatives,key=lambda p:math.dist(p[:2],goal[:2])):
                if (math.dist(endpoint[:2],goal[:2]) >= math.dist(start_position[:2],goal[:2])
                        or any(penetration(endpoint,foreign[key][-1],margins[key])>0 for key in candidates)
                        or math.dist(endpoint[:2],goal[:2]) < max(.2,(objects[actor]['size'][0]+objects[target]['size'][0])*.25+.15)):
                    continue
                routes.extend((endpoint,route) for route in [[],*_detour_routes(start_position,endpoint,low,high)])
        for endpoint,route in routes:
            if passage and passage_path(objects[passage['boundary']], [start_position, *route, endpoint]) != passage['orientation']:
                continue
            if any(abs(value)>50 for point in [endpoint,*route] for value in point):
                continue
            track['position']=endpoint
            if route:
                track['motionPath']=route
            else:
                track.pop('motionPath',None)
            if not blockers():
                if automatic and original_motion and original_motion.get('mode')!='detour':
                    changes.append({'subject':actor,'field':'motion.mode','before':original_motion.get('mode'),
                                    'after':'detour','reason':'obstacle_detour_uses_safe_path'})
                if endpoint != end_position:
                    track['yaw']=face_camera_yaw(endpoint,goal,track['yaw'])
                    for hold in result['tracks']:
                        if (hold['subject']==actor and hold['action']=='idle'
                                and hold['start']==track['end'] and hold['position']==end_position):
                            hold.update(position=endpoint[:],yaw=track['yaw'])
                    changes.append({'subject':actor,'target':target,'field':'position','before':end_position,
                                    'after':endpoint,'reason':'relative_approach_ends_clear_of_obstacle'})
                changes.append({'subject':actor,'before':before_detour,'after':deepcopy(track),
                                'reason':'obstacle_detour_uses_safe_path'})
                changes.append({'subject':actor,'target':target,'field':'motionPath',
                                'after':deepcopy(route),'reason':('relative_approach_detour' if endpoint!=end_position else
                                'office_aisle_detour' if automatic and office_aisle else 'obstacle_detour_preserves_destination'),
                                **({'obstacles':sorted(direct_hits)} if automatic else {})})
                break
        else:
            track.pop('motionPath',None)
            issues.append({'kind':'office_aisle_route_unresolved' if automatic and office_aisle else 'detour_route_unresolved',
                           'subject':actor,'target':target,'requestedDestination':end_position[:],
                           'start':track['start'],'end':track['end'],
                           **({'obstacles':sorted(direct_hits)} if automatic else {})})
            if automatic:
                if original_motion is None:
                    track.pop('motion',None)
                else:
                    track['motion'] = original_motion
                track['yaw']=start_pose['yaw']
            if passage:
                track['position'] = passage['endPosition'][:]
                if passage_path_before:
                    track['motionPath'] = passage_path_before
                issues[-1].update(kind='boundary_crossing_clearance_unresolved', target=passage['boundary'])
                continue
            track['position']=start_position[:]
            # The compiler emits a trailing idle at the same planned destination.
            # Keep it at the reachable position when clearance cancels the move.
            for hold in result['tracks']:
                if (hold['subject']==actor and hold['action']=='idle'
                        and hold.get('sourceBeat')==track.get('sourceBeat')
                        and abs(hold['start']-track['end'])<=1e-6
                        and hold['position']==end_position):
                    hold.update(position=start_position[:], yaw=track['yaw'])
    for track in result['tracks']:
        if track['action'] not in ('move','walk','run','fly'):continue
        relevant=[v for v in pairs if track['subject'] in (v['subject'],v['target'])]
        if not relevant:continue
        parents={v['subject']:v['parent'] for v in result.get('executionLinks',{}).get('attachments',[])
                 if v['start']<track['end'] and v['end']>track['start']}
        def depends(child,parent):
            seen=set()
            while child in parents and child not in seen:
                seen.add(child);child=parents[child]
                if child==parent:return True
            return False
        if any(depends(v['target'],v['subject']) or depends(v['subject'],v['target']) for v in relevant):
            issues.append({'kind':'collision_attachment_conflict','subject':track['subject']});continue
        origin=sample_track(result,track['subject'],track['start'])['position'];before=deepcopy(track);destination=track['position'][:]
        times=[f/24 for f in range(round(track['start']*24),round(end*24))]
        others={v['target'] if v['subject']==track['subject'] else v['subject'] for v in relevant}
        foreign={other:[world_box(other,t) for t in times] for other in others}
        def safe(fraction):
            track['position']=[a+(b-a)*fraction for a,b in zip(origin,destination)]
            for index,t in enumerate(times):
                low,high=world_box(track['subject'],t)
                for other in others:
                    a,b=foreign[other][index]
                    if any(v['start']<=t<v['end'] and other in (v['subject'],v['target']) for v in relevant) and all(min(high[i],b[i])-max(low[i],a[i])>-.03 for i in range(3)):return False
            return True
        if safe(1):continue
        if (track.get('motion') or {}).get('mode') in ('detour','follow'):
            issues.append({'kind':'clearance_path_conflict','subject':track['subject']});continue
        if not safe(0):
            track['position']=destination
            issues.append({'kind':'no_clear_start_for_requested_motion','subject':track['subject']});continue
        lo,hi=0.,1.
        for _ in range(18):
            mid=(lo+hi)/2
            if safe(mid):lo=mid
            else:hi=mid
        safe(lo);after=deepcopy(track)
        for hold in result['tracks']:
            if hold['subject']==track['subject'] and hold['action']=='idle' and hold['start']>=track['end'] and hold['position']==destination:hold['position']=track['position'][:]
        changes.append({'subject':track['subject'],'field':'position','before':before,'after':after,'reason':'explicit_collision_clearance'})
        explicit=[line for line in request.splitlines() if _is_clause_subject(line,objects[track['subject']]) and re.search(r'\d+(?:\.\d+)?\s*(?:m|미터)|한\s*걸음|두\s*걸음|one step|two steps',line,re.I)]
        if explicit and lo<.95:
            expected=math.dist(origin,destination)
            result['executionLinks']['requirements'].append({'kind':'motion_distance_shortfall','subject':track['subject'],'target':None,'start':track['start'],'end':track['end'],'expectedDistance':expected})
    if issues:
        links=result.setdefault('executionLinks',{'attachments':[],'contacts':[],'requirements':[]})
        for issue in issues:
            requirement={'kind':'unsupported_'+issue['kind'],'subject':issue['subject'],
                         'target':issue.get('target'),'start':issue.get('start',0),'end':issue.get('end',end)}
            if requirement not in links['requirements']:
                links['requirements'].append(requirement)
    return result,{'changes':changes,'issues':issues,'seconds':time.perf_counter()-start,'aiCalls':0}


def _contact_windows(request,actor,parent,scenes,duration):
    windows=[];beat=None
    for line in request.splitlines():
        heading=re.search(r'(?:장면|scene)\s*(\d+)',line,re.I)
        if heading:beat=int(heading[1])-1
        if re.search(r'^\s*#*\s*(?:공통|common)',line,re.I):beat=None
        if not (_mentions_entity(line,actor) and re.search(r'양손|both hands',line,re.I) and re.search(r'잡|접촉|hold|grip|touch',line,re.I)):continue
        target_known=_mentions_entity(line,parent) or (scene_prop_key(parent.get('label'))=='car' and re.search(r'운전대|steering',line,re.I))
        if not target_known:continue
        shot=next((s for s in scenes if s.get('sourceBeat')==beat),None) if beat is not None else None
        windows.append([shot['start'],shot['end']] if shot else [0,duration])
    merged=[]
    for start,end in sorted(windows):
        if merged and start<=merged[-1][1]+1e-8:merged[-1][1]=max(merged[-1][1],end)
        else:merged.append([start,end])
    return merged


def _is_clause_subject(line,actor):
    # A referenced target is not the subject of a movement/size requirement.
    prefix=re.split(r'(?:은|는|이|가)(?=\s)|\b(?:moves?|walks?|runs?|is|has|drives?)\b',line,maxsplit=1,flags=re.I)[0]
    return _mentions_entity(prefix,actor)


def normalize_object_sizes(design,request,changes):
    """Resolve units against existing assets before support, ownership and camera planning."""
    from .scene_contract import validate_physical_sizes
    from ..resources.scene_animals import animal_geometry, animal_reference_height

    validate_physical_sizes(design['subjects'])
    for obj in design['subjects']:
        kind = obj['kind']
        if kind == 'prop' or kind != 'human' and obj.get('geometryLocked'):
            continue
        reference = 1.94 if kind == 'human' else max(
            center[2] + size[2] / 2 for center, size in animal_geometry(kind, obj['label']).values())
        lines=[line for line in re.split(r'[\n;]+',request) if _is_clause_subject(line,obj)]
        heights=[];scales=[]
        for line in lines:
            match=re.search(r'(?:키(?:는|가)?|신장|높이|height(?: is)?)\s*[:=]?\s*(\d+(?:\.\d+)?)\s*(cm|센티미터|m|미터)',line,re.I)
            if match:heights.append(float(match[1])*(.01 if match[2].lower() in ('cm','센티미터') else 1))
            match=re.search(r'(\d+(?:\.\d+)?)\s*(?:배(?:율|로|의)?|times(?:\s+(?:larger|scale))?)|(?:scale|배율)\s*[:=]?\s*(\d+(?:\.\d+)?)',line,re.I)
            if match:scales.append(float(match[1] or match[2]))
        before=obj['size'][:];mode=obj.get('sizeMode');reason=None;after=before
        if heights and min(heights)==max(heights) and not scales:
            after=[heights[0]/reference]*3;reason='source_explicit_height_units'
        elif scales and min(scales)==max(scales) and not heights:
            after=[scales[0]]*3;reason='source_explicit_asset_scale'
        elif (not heights and not scales and kind == 'quadruped'
                and (natural := animal_reference_height(kind, obj['label']))
                and not re.search(r'새끼|아기|어린|성체|성장|거대|작은|큰|키|크기|배율|'
                                  r'\b(?:baby|young|tiny|giant|height|scale)\b',
                                  ' '.join([obj['label'], *lines]), re.I)):
            after = [natural / reference] * 3
            reason = 'unspecified_animals_use_species_proportions'
        elif mode=='dimensions':
            after=[before[2]/reference]*3;reason='authored_height_metres_to_rig_scale'
        elif (mode=='scale' or mode is None and max(before)==min(before)) and not heights and not scales and not any(re.search(r'거인|소인|거대|아주\s*작|큰|작은|\b(?:giant|tiny|large|small|huge|miniature)\b',line,re.I) for line in lines):
            after=[1.]*3;reason='unrequested_actor_scale_uses_asset_reference'
        if reason:
            validate_physical_sizes([{**s, 'size':after} if s is obj else s for s in design['subjects']])
            obj['size']=after
            if mode is not None or before!=after:obj['sizeMode']='scale'
            if before!=after:changes.append({'subject':obj['id'],'field':'size','before':before,'after':after[:],'reason':reason})
            if mode=='dimensions':changes.append({'subject':obj['id'],'field':'sizeMode','before':mode,'after':'scale','reason':'explicit_dimension_conversion'})
