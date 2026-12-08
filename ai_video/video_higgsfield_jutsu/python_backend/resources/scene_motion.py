"""Pure Python animation sampling; the same code runs locally and in Blender."""
import math as _scene_math


def _scene_mix(a, b, u):
    return [x + (y - x) * u for x, y in zip(a, b)]


def face_camera_yaw(position, camera_position, yaw, weight=1.):
    """+Y is actor front; use evaluated camera XY, preserving vertical pose."""
    dx, dy = camera_position[0] - position[0], camera_position[1] - position[1]
    if dx * dx + dy * dy < 1e-12:
        return yaw
    target = _scene_math.degrees(_scene_math.atan2(-dx, dy))
    delta = (target - yaw + 180) % 360 - 180
    return yaw + delta * max(0., min(1., weight))


def camera_facing_head_yaw(plan,subject,time,head_yaw,weight):
    """A new camera-facing turn supersedes inherited gaze, not explicit head tracking."""
    if any(t['subject']==subject and t.get('bodyPart')=='head' and t.get('target')
           and t['start']<=time<t['end'] for t in plan.get('tracks',[])):
        return head_yaw
    return head_yaw*(1-max(0.,min(1.,weight)))


def held_prop_pose(center,holder_hands,before,after,yaw_deltas):
    """Rotate a held prop around its actual hand(s), keeping left/right distinct."""
    keys=[(owner,hand) for owner,hand in holder_hands.items() if (owner,hand) in before and (owner,hand) in after]
    if not keys:return list(center),0.
    count=len(keys)
    previous=[sum(before[k][i] for k in keys)/count for i in range(3)]
    current=[sum(after[k][i] for k in keys)/count for i in range(3)]
    angle=sum(yaw_deltas.get(k[0],0.) for k in keys)/count
    offset=_scene_rotate_xy([a-b for a,b in zip(center,previous)],angle)
    return [a+b for a,b in zip(current,offset)],angle


def initial_posture_action(subject):
    """Initial poses reuse the same pose states as completed posture actions."""
    if subject.get('kind') != 'human':
        return None
    return {'sitting':'sit', 'crouching':'crouch', 'lying_down':'lie_down'}.get(
        (subject.get('initialState') or {}).get('posture'))


def upper_body_reach_offset(shoulder, target, limit=.15):
    """Small upper-body reach preserves pelvis/support; unreachable goals stay diagnosable."""
    delta=[b-a for a,b in zip(shoulder,target)]
    distance=sum(v*v for v in delta)**.5
    amount=min(limit,max(0.,distance-.56))
    return [v*amount/max(1e-9,distance) for v in delta]


def camera_step(previous, desired, velocity, dt, max_speed, max_acceleration):
    """Continuous camera motion in world units, independent of Blender APIs."""
    def limit(vector, maximum):
        length = sum(v * v for v in vector) ** .5
        return [v * min(1., maximum / max(length, 1e-9)) for v in vector]
    wanted = limit([(b - a) / .25 for a, b in zip(previous, desired)], max_speed)
    change = limit([a - b for a, b in zip(wanted, velocity)], max_acceleration * dt)
    speed = limit([a + b for a, b in zip(velocity, change)], max_speed)
    return [a + b * dt for a, b in zip(previous, speed)], speed


def _scene_target_position(plan, subject_id, time, trail=()):
    """Position-only dependency evaluation never re-enters target-facing headings."""
    if subject_id in trail:raise ValueError('attachment_cycle')
    subject=next(s for s in plan['subjects'] if s['id']==subject_id)
    position=subject['position'][:]
    for track in plan.get('_all_tracks',plan['tracks']):
        if track['subject']!=subject_id or track.get('channel') in ('gesture','vocal','gaze') or track['action']=='idle' or (track['action']=='turn' and not track.get('motion')):continue
        if time<track['start']:break
        u=min(1.,max(0.,(time-track['start'])/(track['end']-track['start'])))
        current=_scene_mix(position,track['position'],u*u*(3-2*u))
        if time<track['end']:
            position=current;break
        position=track['position'][:]
    links=[a for a in plan.get('executionLinks',{}).get('attachments',[]) if a['subject']==subject_id and a['start']<=time<=a['end']]
    if links:
        link=links[0];parent=link['parent']
        point=_scene_target_position(plan,parent,time,(*trail,subject_id))
        tracks=[{**t,'target':None} for t in plan.get('_all_tracks',plan['tracks']) if t['subject']==parent and t.get('channel') not in ('gesture','vocal','gaze')]
        heading=_scene_position_heading(plan,parent,time,(*trail,subject_id))
        return [a+b for a,b in zip(point,_scene_rotate_xy(link['offset'],heading))]
    return position


def _sample_single_track(plan, subject_id, time):
    subject = next(s for s in plan['subjects'] if s['id'] == subject_id)
    position, yaw = subject['position'][:], subject['yaw']
    last_action, last_target = 'idle', None
    posture = initial_posture_action(subject)
    for track in plan['tracks']:
        if track['subject'] != subject_id:
            continue
        if track['action']=='idle':
            continue
        if time < track['start']:
            break
        span = track['end'] - track['start']
        u = min(1., max(0., (time - track['start']) / span))
        smooth = u * u * (3 - 2 * u)
        destination = position if track['action']=='turn' and not track.get('motion') else track['position']
        current = _scene_mix(position, destination, smooth)
        # Wrapped endpoints describe headings; explicitly multi-turn values retain authored rotation.
        endpoint_yaw = track['yaw']
        if (track['action'] == 'turn' and track.get('target') not in (None, 'camera')
                and abs(endpoint_yaw) <= 180):
            observed=track['start'] if track.get('tracking')=='once' else min(time,track['end'])
            target = _scene_target_position(plan, track['target'], observed)
            endpoint_yaw = face_camera_yaw(position if track.get('tracking')=='once' else current, target, yaw)
        delta = endpoint_yaw - yaw
        if abs(track['yaw']) <= 180:
            delta = (delta + 180) % 360 - 180
        current_yaw = yaw + delta * smooth
        if time < track['end']:
            return {'position': current, 'yaw': current_yaw, 'action': track['action'],
                    'phase': 1. if track.get('initialPosture') else u, 'seconds': time - track['start'], 'target': track['target'],
                    'posture': posture if track.get('initialPosture') or track['action'] in ('idle', 'speak', 'turn', 'wave', 'wave_both', 'hand_heart', 'clap', 'salute', 'handshake', 'push', 'pull', 'arms_up', 'raise_hand', 'point', 'reach', 'hold', 'slap') else None}
        position, yaw = destination[:], yaw + delta
        last_action, last_target = track['action'], track['target']
        if last_action in ('sit', 'crouch', 'fall', 'lie_down'):
            posture = last_action
        elif last_action in ('move', 'walk', 'run', 'jump', 'fly'):
            posture = None
    # Pose states persist between action intervals; cyclic gestures stop at the endpoint.
    action = last_action if last_action in ('sit', 'crouch', 'fall', 'lie_down', 'hold', 'raise_hand', 'hand_heart', 'arms_up', 'point', 'reach') else 'idle'
    return {'position': position, 'yaw': yaw, 'action': action, 'phase': 1., 'seconds': 0., 'target': last_target, 'posture': posture}


def sample_track(plan, subject_id, time):
    tracks = [t for t in plan['tracks'] if t.get('subject') == subject_id]
    if not any('channel' in t for t in tracks):
        return linked_root_sample(plan, subject_id, time)
    root_tracks = [t for t in tracks if t.get('channel') in ('movement', 'posture')]
    # Upper-body gestures and speech never own translation or root heading.
    # With no root channel, sample the authored initial transform unchanged.
    primary = linked_root_sample(plan, subject_id, time)
    subject=next(s for s in plan['subjects'] if s['id']==subject_id)
    initial=subject.get('initialState') or {}
    initial_head=None
    if initial.get('facingPart')=='head' and initial.get('facingTarget'):
        initial_head=face_camera_yaw(subject['position'],_scene_target_position(plan,initial['facingTarget'],0),subject['yaw'])
        local=(initial_head-primary['yaw']+180)%360-180
        primary.update(headYaw=max(-85.,min(85.,local)),headApproximate=abs(local)>85)
    for channel in ('gesture', 'vocal'):
        channel_tracks = [t for t in tracks if t.get('channel') == channel]
        active = [t for t in channel_tracks if t['start'] <= time < t['end']]
        if channel_tracks and time >= channel_tracks[0]['start']:
            sample = _sample_single_track({**plan, 'tracks': channel_tracks}, subject_id, time)
            persistent = channel == 'gesture' and sample['action'] in ('hold', 'raise_hand', 'hand_heart', 'arms_up', 'point', 'reach')
            if not active and not persistent:
                continue
            primary[channel + '_action'] = sample['action']
            primary[channel + '_phase'] = sample['phase']
            primary[channel + '_seconds'] = sample['seconds']
            if channel == 'gesture':
                primary['gesture_target'] = sample['target']
                current=active[0] if active else [t for t in channel_tracks if t['start']<=time][-1]
                primary['gesture_hand']=current.get('hand') or 'right'
                primary['ownership']=current.get('ownership')
                primary['releaseTarget']=current.get('releaseTarget')
                if active and sample['seconds'] < .15:
                    current = active[0]
                    previous = [t for t in channel_tracks if t['end'] <= current['start']]
                    if previous and not current.get('target') and not previous[-1].get('target'):
                        prior = previous[-1]
                        primary['gesture_from'] = {'action': prior['action'], 'phase': 1.,
                            'seconds': prior['end'] - prior['start']}
                        u = min(1., sample['seconds'] / min(.15, (current['end']-current['start'])/3))
                        primary['gesture_blend'] = u*u*(3-2*u)
    gaze=[t for t in tracks if t['start']<=time and (t.get('channel')=='gaze' or
        (t.get('tracking') in ('once','continuous') and t.get('target') not in (None,'camera')
         and t['action']!='turn'))]
    if gaze:
        world_yaw=initial_head
        for t in gaze:
            endpoint=min(time,t['end'])
            moving=t.get('tracking')=='continuous'
            observed=endpoint if moving else t['start']
            root_plan={**plan,'tracks':root_tracks,'_all_tracks':plan['tracks']}
            origin=linked_root_sample(plan,subject_id,observed)
            start=linked_root_sample(plan,subject_id,t['start'])
            before=start['yaw'] if world_yaw is None else world_yaw
            target=t.get('target')
            if target=='camera':primary['headUnverified']=True
            desired=(face_camera_yaw(origin['position'],_scene_target_position(plan,target,observed),before)
                     if target not in (None,'camera') else t['yaw'])
            span=min(.35,t['end']-t['start']) if moving else t['end']-t['start']
            u=max(0.,min(1.,(endpoint-t['start'])/span))
            world_yaw=before+((desired-before+180)%360-180)*u*u*(3-2*u)
        local=(world_yaw-primary['yaw']+180)%360-180
        if gaze[-1].get('bodyPart')=='body':
            primary['yaw']=world_yaw
            primary['bodyTracking']=True
        else:
            primary['headYaw']=max(-85.,min(85.,local))
            primary['headApproximate']=abs(local)>85
        primary['gazeTarget']=gaze[-1].get('target')
        primary['tracking']=gaze[-1].get('tracking')
    return primary


def action_target(sample):
    # An empty gesture target is intentional; do not inherit the posture target.
    if sample.get('gesture_action') is not None:
        return sample.get('gesture_target')
    return sample.get('target')


def execution_shot_index(plan, time):
    """Use the same actual frame time for camera keys and measurement labels."""
    return next((i for i, shot in enumerate(plan['scenes']) if time < shot['end']-1e-6),
                len(plan['scenes']) - 1)


def camera_lock_intervals(plan,index):
    """A leading cut establishes a locked shot; continuous cards retain its fit."""
    scenes=plan['scenes']
    def signature(i):
        value={k:v for k,v in scenes[i]['camera'].items() if k!='transition'}
        if value.get('directionPolicy',{}).get('reference')!='subject':
            value['focus']=sorted(value.get('focus',[]))
        return value
    key=signature(index);first=last=index
    while first>0 and scenes[first]['camera'].get('transition')!='cut' and signature(first-1)==key:
        first-=1
    while last+1<len(scenes) and scenes[last+1]['camera'].get('transition')!='cut' and signature(last+1)==key:
        last+=1
    return list(range(first,last+1))


def execution_sample_frames(plan, first, last, fps=24):
    """Include camera/action boundaries, not only a few arbitrary fractions."""
    frames = {first, last}
    for row in [*plan.get('scenes', []), *plan.get('tracks', [])]:
        start, end = row['start'], row['end']
        for time in (start, (start + end) / 2, end):
            frame = int(round(time * fps)) + first
            frames.update((max(first, min(last, frame)), max(first, min(last, frame - 1))))
    return sorted(frames)


def _scene_rotate_xy(vector, yaw):
    angle = _scene_math.radians(yaw)
    c, s = _scene_math.cos(angle), _scene_math.sin(angle)
    return [vector[0]*c-vector[1]*s, vector[0]*s+vector[1]*c, vector[2]]


def held_prop_targets(plan, samples, links):
    """Existing measured grips follow holders; all holder proposals have equal weight."""
    subjects = {s['id']: s for s in plan['subjects']}
    targets = {}
    for prop, link in links.items():
        proposals, headings = [], []
        for actor, grip in link['holders'].items():
            sample = samples[actor]
            offset = _scene_rotate_xy(grip['offset'], sample['yaw'])
            crouch = human_pose(sample)['crouch']
            offset[2] += (grip['crouch']-crouch) * subjects[actor]['size'][2]
            proposals.append([a+b for a,b in zip(sample['position'], offset)])
            headings.append(sample['yaw']+grip['yawOffset'])
        if proposals:
            yaw = headings[0] + sum((h-headings[0]+180)%360-180 for h in headings)/len(headings)
            targets[prop] = {'position':[sum(p[i] for p in proposals)/len(proposals) for i in range(3)], 'yaw':yaw}
    return targets


def update_prop_grips(plan, samples, links, hands, contact_points, time):
    """Acquire only observed reachable contact; explicit prop motion wins over carrying."""
    subjects = {s['id']:s for s in plan['subjects']}
    moving = {t['subject'] for t in plan['tracks'] if t['start'] <= time < t['end']
              and t['action'] in ('move','walk','run','fly','jump','fall','turn')}
    active = {}
    # Initial possession is state, not a repeated reach/hold gesture. Preserve it
    # until an explicit release/transfer or independent prop motion.
    for prop,link in links.items():
        if prop not in moving:
            releasing={t['subject'] for t in plan['tracks'] if t.get('target')==prop
                       and t.get('ownership')=='release' and t.get('releaseTarget')
                       and t['start']<=time<t['end']}
            # Preserve only already measured holders during the placement arc.
            # New possession still requires observed hand contact below.
            held=releasing.intersection(link.get('holders',{}))
            if held:active.setdefault(prop,set()).update(held)
        if link.get('initial') and prop not in moving:
            ended=any(t['subject']==prop and t['action'] in ('move','fly','fall') and t['start']<=time for t in plan['tracks'])
            ended=ended or any(t.get('target')==prop and t.get('ownership')=='release'
                and (t['end'] if t.get('releaseTarget') else t['start'])<=time for t in plan['tracks'])
            if not ended:
                active[prop]=set(link['holders'])
    for actor, sample in samples.items():
        target = action_target(sample)
        if ((sample.get('gesture_action') or sample['action']) == 'hold' and sample.get('ownership')!='release' and subjects[actor]['kind']=='human'
                and target in subjects and subjects[target]['kind']=='prop' and target not in moving):
            if actor in links.get(target,{}).get('releasedHolders',[]) and sample.get('ownership')!='transfer':continue
            active.setdefault(target, set()).add(actor)
    result = {}
    for prop, holders in active.items():
        previous = links.get(prop, {}).get('holders', {})
        released=set(links.get(prop,{}).get('releasedHolders',[]))
        confirmed = {actor:previous[actor] for actor in holders if actor in previous}
        for actor in holders - set(confirmed):
            side=samples[actor].get('gesture_hand') or previous.get(actor,{}).get('hand','right')
            hand, contact = hands.get((actor,side),hands.get(actor)), contact_points.get(prop)
            if hand is None or contact is None or sum((a-b)**2 for a,b in zip(hand,contact)) > .08**2:
                continue
            sample = samples[actor]
            offset = [a-b for a,b in zip(samples[prop]['position'], sample['position'])]
            confirmed[actor] = {'offset':_scene_rotate_xy(offset, -sample['yaw']),
                'yawOffset':samples[prop]['yaw']-sample['yaw'], 'crouch':human_pose(sample)['crouch'],'hand':side}
            if sample.get('ownership')=='transfer':
                released.update(set(previous)-{actor});released.discard(actor)
                confirmed={actor:confirmed[actor]}
                break
        if confirmed:
            result[prop] = {'holders':confirmed, 'contactOffset':links.get(prop,{}).get('contactOffset',[0,0,0]),
                'releasedHolders':sorted(released),
                **({'initial':True} if links.get(prop,{}).get('initial') else {})}
    return result


def measured_contact_validation(plan, frames):
    checks = []
    for index, track in enumerate(plan['tracks']):
        if track['action'] not in ('hold', 'handshake') or not track.get('target'):
            continue
        observed = [contact for row in frames if track['start'] <= row['time'] < track['end']
                    for obj in row['subjects'] if obj['id']==track['subject']
                    for contact in obj.get('contacts', []) if contact['target']==track['target']]
        reached = sum(c['distance'] <= .08 for c in observed)
        checks.append({'track':index, 'subject':track['subject'], 'target':track['target'],
                       'measuredSamples':len(observed), 'contactSamples':reached,
                       'status':'observed' if reached else 'missing' if observed else 'unverified'})
    for track in plan['tracks']:
        if not track.get('releaseTarget'):continue
        until=min((t['start'] for t in plan['tracks'] if t['subject']==track['target']
            and t['start']>=track['end'] and t['action'] in ('move','walk','fly','fall')),default=float('inf'))
        rows=[r for r in frames if track['end']-1e-6<=r['time']<until]
        measured=0;matched=0
        for row in rows:
            objects={v['id']:v for v in row['subjects']}
            bounds=objects.get(track['target'],{}).get('worldBounds')
            surface=objects.get(track['releaseTarget'],{}).get('supportSurface')
            if not bounds or not surface:continue
            footprint=surface.get('footprint',[])
            if len(footprint)<3:continue
            point=[(a+b)/2 for a,b in zip(bounds['min'],bounds['max'])]
            crosses=[(b[0]-a[0])*(point[1]-a[1])-(b[1]-a[1])*(point[0]-a[0])
                for a,b in zip(footprint,footprint[1:]+footprint[:1])]
            inside=all(v>=-.01 for v in crosses) or all(v<=.01 for v in crosses)
            measured+=1
            matched+=bool(inside and abs(bounds['min'][2]-surface['height'])<=.06)
        checks.append({'kind':'release_support','subject':track['target'],'target':track['releaseTarget'],
            'measuredSamples':measured,'contactSamples':matched,
            'status':'unverified' if measured!=len(rows) or measured<2 else 'observed' if matched==measured else 'missing'})
    for link in plan.get('executionLinks',{}).get('contacts',[]):
        required=[row for row in frames if link['start']<=row['time']<link['end']]
        values=[c['distance'] for row in required for obj in row['subjects'] if obj['id']==link['subject'] for c in obj.get('anchorContacts',[]) if c['target']==link['target'] and c['hand']==link['hand'] and c['anchor']==link['anchor']]
        checks.append({'subject':link['subject'],'target':link['target'],'hand':link['hand'],'measuredSamples':len(values),
            'status':'unverified' if not required or len(values)!=len(required) else 'observed' if max(values)<=link['tolerance'] else 'missing'})
    for requirement in plan.get('executionLinks',{}).get('requirements',[]):
        if requirement['kind'].startswith('unsupported_') and any(k in requirement['kind'] for k in ('contact','anchor','seat')):
            checks.append({'subject':requirement['subject'],'target':requirement['target'],'status':'unsupported','reason':requirement['kind']})
    return {'passed':all(c['status']=='observed' for c in checks), 'checks':checks,
            'status':'sampled' if checks else 'not_applicable', 'evidence':'evaluated_hand_to_target_distance'}


def validate_execution_continuity(plan,frames):
    """Independent execution checks: no AI requirements needed to measure state."""
    checks=[];subjects={s['id']:s for s in plan['subjects']}
    if not frames and (plan.get('initialOwnership') or plan.get('executionConstraints',{}).get('distances') or any(
            t.get('tracking') or t.get('motion') for t in plan['tracks'])):
        return {'passed':False,'status':'unverified','checks':[],'issues':[{'reason':'execution_measurements_missing'}]}
    def check(kind,time,status,**facts):checks.append({'kind':kind,'time':time,'status':status,**facts})
    for row in frames:
        time=row['time'];objects={s['id']:s for s in row['subjects']}
        shot_index=execution_shot_index(plan,time)
        scene=plan['scenes'][shot_index];shot=scene['camera']
        _,blend=camera_transition(shot_index,time-scene['start'],scene['end']-scene['start'],shot.get('transition','continuous'))
        policy=shot.get('directionPolicy') or {}
        for ident in shot['focus']:
            if shot_index and blend<1 and ident not in plan['scenes'][shot_index-1]['camera']['focus']:
                continue  # Newly revealed subjects become mandatory at transition completion.
            actor=objects.get(ident)
            intentional=policy.get('allowOcclusion',False)
            if subjects[ident]['kind']=='human' and not intentional and (shot['framing'] in ('close','medium') or len(shot['focus'])>1):
                check('focus_head_visibility',time,'observed' if actor and actor.get('headVisible') is True else 'unverified' if not actor or actor.get('headVisible') is None else 'missing',subject=ident)
            if (subjects[ident]['kind']=='human' and len(shot['focus'])==1 and
                    policy.get('reference')=='subject' and policy.get('view')=='front'):
                angle=(actor or {}).get('faceAngle')
                check('face_direction',time,'unverified' if angle is None else 'observed' if angle<=70 else 'missing',
                      subject=ident,angle=angle,maximumAngle=70)
        for relation in plan.get('executionConstraints',{}).get('distances',[]):
            if time>1/24:continue
            a=objects.get(relation['subject']);b=objects.get(relation['target'])
            distance=_scene_math.dist(a['worldPosition'][:2],b['worldPosition'][:2]) if a and b else None
            check('initial_distance',time,'observed' if distance is not None and abs(distance-relation['distance'])<.03 else 'missing',
                  subject=relation['subject'],target=relation['target'],measured=distance,expected=relation['distance'])
        for link in plan.get('initialOwnership',[]):
            prop=objects.get(link['prop']);owner=objects.get(link['owner'])
            if not prop or not owner:
                check('initial_ownership',time,'unverified',subject=link['prop']);continue
            owned=link['owner'] in prop.get('ownership',[])
            # Independent prop motion is an explicit release, not a missed grip.
            released=any(t['subject']==link['prop'] and t['start']<=time and t['action'] in ('move','fly','fall') for t in plan['tracks'])
            released=released or any(t.get('target')==link['prop'] and (t['end'] if t.get('releaseTarget') and t.get('ownership')=='release' else t['start'])<=time and
                (t.get('ownership')=='release' or (t.get('ownership')=='transfer' and t['subject'] in prop.get('ownership',[]))) for t in plan['tracks'])
            if released:continue
            hand=owner.get('joints',{}).get('L_Hand' if link['hand']=='left' else 'R_Hand')
            bounds=prop.get('worldBounds');center=[(a+b)/2 for a,b in zip(bounds['min'],bounds['max'])] if bounds else None
            error=_scene_math.dist(hand,center) if hand and center else None
            check('initial_ownership',time,'observed' if owned and error is not None and error<.08 else 'missing',
                  subject=link['prop'],owner=link['owner'],hand=link['hand'],distance=error)
        for t in plan['tracks']:
            if not t['start']<=time<t['end']:continue
            actor=objects.get(t['subject']);target=objects.get(t.get('target'))
            if not actor:continue
            if t.get('tracking') in ('once','continuous') and target:
                desired=face_camera_yaw(actor['worldPosition'],target['worldPosition'],actor['worldYaw'])
                yaw=actor.get('headWorldYaw') if t.get('bodyPart')=='head' or (t.get('bodyPart')!='body' and t['action']!='turn') else actor['worldYaw']
                if yaw is not None and t.get('tracking')=='continuous' and time>=t['start']+.35:
                    error=abs((yaw-desired+180)%360-180)
                    check('continuous_facing',time,'observed' if error<12 else 'missing',subject=t['subject'],target=t['target'],angleError=error)
            if isinstance(t.get('motion'),dict) and t['motion'].get('reference')=='target' and target:
                distance=_scene_math.dist(actor['worldPosition'][:2],target['worldPosition'][:2])
                clearance=max(.2,(subjects[t['subject']]['size'][0]+subjects[t['target']]['size'][0])*.25+.15)
                check('approach_clearance',time,'observed' if distance>=clearance-.03 else 'missing',
                      subject=t['subject'],target=t['target'],distance=distance,clearance=clearance)
    for t in plan['tracks']:
        if not isinstance(t.get('motion'),dict) or t['motion'].get('reference')!='target':continue
        # A scenario/camera boundary does not end the actor's stationary state.
        # Stop at the next actual root change, never at the movement's own scene end.
        finish=max((s['end'] for s in plan['scenes']),default=t['end'])
        changes=[x['start'] for x in plan['tracks'] if x['subject']==t['subject'] and x['start']>=t['end']-1e-6
                 and x is not t and x.get('channel', 'movement') in ('movement','posture')
                 and (x['action'] not in ('idle',) or _scene_math.dist(x['position'],t['position'])>.001)]
        hold_end=min(changes,default=finish)
        if hold_end<=t['end']+1e-6:
            endpoint=[o for row in frames if 0<=t['end']-row['time']<=1/24+1e-5
                      for o in row['subjects'] if o['id']==t['subject'] and o.get('worldPosition')]
            error=min((_scene_math.dist(o['worldPosition'],t['position']) for o in endpoint),default=None)
            check('movement_endpoint',t['end'],'observed' if error is not None and error<.03 else 'missing' if error is not None else 'unverified',
                  subject=t['subject'],positionError=error,stopHold='not_applicable_no_hold_interval')
            continue
        observed=[o for row in frames if t['end']<=row['time']<hold_end
                  for o in row['subjects'] if o['id']==t['subject']]
        error=max((_scene_math.dist(o['worldPosition'],t['position']) for o in observed),default=None)
        check('approach_stop',t['end'],'observed' if len(observed)>=2 and error<.03 else 'missing' if error is not None and error>=.03 else 'unverified',
              subject=t['subject'],positionError=error,measuredSamples=len(observed),holdEnd=hold_end)
    issues=[c for c in checks if c['status']!='observed']
    return {'passed':not issues,'status':'sampled' if checks else 'not_applicable','checks':checks,'issues':issues,
            'evidence':'evaluated_blender_geometry'}


def pointing_goal(target, shoulders, reach=.56, hand=None):
    """Select a reachable arm endpoint on the ray from shoulder to target."""
    side = ('L' if hand=='left' else 'R') if hand in ('left','right') else min(shoulders, key=lambda key: sum((a-b)**2 for a,b in zip(target,shoulders[key])))
    shoulder = shoulders[side]
    direction = [a-b for a,b in zip(target, shoulder)]
    distance = sum(v*v for v in direction)**.5
    length = min(reach, distance)
    hand = [a + v * length / max(distance, 1e-9) for a,v in zip(shoulder,direction)]
    def intersects_body(point):
        return abs(point[0]) < .22 and abs(point[1]) < .14 and .9 < point[2] < 1.65
    avoidance = any(intersects_body([a+(b-a)*i/10 for a,b in zip(shoulder,hand)]) for i in range(1,11))
    if avoidance:
        # Keep an obstructed gesture outside the torso. The resulting angular
        # compromise is reported by the renderer rather than moving the actor.
        safe = [-.34 if side == 'L' else .34, .28, max(.9, min(1.7, hand[2]))]
        delta = [b-a for a,b in zip(shoulder,safe)]
        norm = sum(v*v for v in delta)**.5
        hand = [a+v*min(1.,reach/max(norm,1e-9)) for a,v in zip(shoulder,delta)]
    return {'side':side, 'hand':hand, 'targetDistance':distance, 'contactRequired':False,
            'avoidanceApplied':avoidance}


def human_pose(sample):
    """Return connected joint targets in local metres; shoulders/hips never detach."""
    action, u, seconds = sample['action'], sample['phase'], sample['seconds']
    gait = _scene_math.sin(seconds * (13 if action == 'run' else 8)) if action in ('walk', 'run') else 0
    crouch = .42 * (u if action in ('sit', 'crouch') else 1 if sample.get('posture') in ('sit', 'crouch') else 0)
    arm_action = sample.get('gesture_action') or (sample.get('vocal_action') if action in ('idle', 'sit', 'crouch', 'walk', 'run', 'move', 'turn') else None) or action
    arm_u = sample.get('gesture_phase', sample.get('vocal_phase', u))
    arm_seconds = sample.get('gesture_seconds', sample.get('vocal_seconds', seconds))
    bow = .55 * max(0., _scene_math.sin(_scene_math.pi * arm_u)) if arm_action == 'bow' else 0.
    joints = {}
    for side, sign in (('L', -1), ('R', 1)):
        step = gait * sign * (.27 if action == 'run' else .16)
        joints[side + '_Hip'] = [sign * .13, 0, .93 - crouch]
        joints[side + '_Foot'] = [sign * .13, step, .08 + max(0, step) * .6]
        if side == 'R' and action in ('kick', 'stomp'):
            arc = max(0., _scene_math.sin(_scene_math.pi * u))
            joints[side + '_Foot'] = [sign * .13, .42 * arc if action == 'kick' else 0, .08 + (.25 if action == 'kick' else .22) * arc]
        elif side == 'L' and action in ('kick_left', 'stomp_left', 'step_side', 'step_back', 'foot_tap'):
            arc = max(0., _scene_math.sin(_scene_math.pi * u))
            x = sign * (.13 + (.22 * arc if action == 'step_side' else 0))
            y = (.42 * arc if action == 'kick_left' else -.28 * arc if action == 'step_back' else .12 * arc if action == 'foot_tap' else 0)
            height = .25 if action == 'kick_left' else .22 if action == 'stomp_left' else .10
            joints[side + '_Foot'] = [x, y, .08 + height * arc]
        elif action == 'dance':
            sway = _scene_math.sin(seconds * 6 + (0 if side == 'R' else _scene_math.pi))
            joints[side + '_Foot'] = [sign * (.13 + .1 * max(0, sway)), .12 * sway, .08 + .08 * max(0, sway)]
        joints[side + '_Shoulder'] = [sign * .29, 0, 1.48 - crouch]
        hand = [sign * .32, -step * .6, .94 - crouch]
        lift = min(1, arm_u * 3)
        if arm_action == 'speak':
            hand = [sign * (.32 + .025 * _scene_math.sin(arm_seconds * 3 + sign)),
                    .12 * lift, .94 + .25 * lift + .04 * _scene_math.sin(arm_seconds * 4 + sign) - crouch]
        elif arm_action == 'wave_both':
            hand = [sign * (.4 + .12 * _scene_math.sin(arm_seconds * 10)), .08, .94 + lift * .96 - crouch]
        elif arm_action == 'hand_heart':
            hand = [sign * (.32 - .28 * lift), .38 * lift, .94 + .48 * lift - crouch]
        elif arm_action == 'clap':
            spread = .05 + .26 * (.5 + .5 * _scene_math.cos(arm_seconds * 4))
            hand = [sign * (.32 * (1 - lift) + spread * lift), .38 * lift, .94 + .43 * lift - crouch]
        elif arm_action == 'dance':
            hand = [sign * (.32 + .18 * (.5 + .5 * _scene_math.sin(arm_seconds * 6))), .12, 1.15 + .35 * _scene_math.sin(arm_seconds * 6 + sign) - crouch]
        elif arm_action == 'arms_up':
            hand = [sign * (.32 + .12 * lift), .06 * lift, .94 + .96 * lift - crouch]
        elif arm_action in ('push', 'pull'):
            arc = max(0., _scene_math.sin(_scene_math.pi * arm_u))
            reach = .55 * arc if arm_action == 'push' else .55 * (1 - arc) * lift
            hand = [sign * .28, reach, .94 + .44 * lift - crouch]
        if side == 'R':
            if arm_action in ('raise_hand', 'wave'):
                hand = [.4 + (.12 * _scene_math.sin(arm_seconds * 10) if arm_action == 'wave' else 0), .08, .94 + lift * .96 - crouch]
            elif arm_action in ('point', 'reach', 'hold'):
                hand = [.29, lift * .48, .94 + lift * .45 - crouch]
            elif arm_action == 'slap':
                swing = max(0, min(1, (arm_u - .3) / .4))
                hand = [.55 - .9 * swing, .16 + .27 * _scene_math.sin(swing * _scene_math.pi), 1.48 - crouch]
            elif arm_action == 'salute':
                hand = [.32 - .10 * lift, .15 * lift, .94 + .85 * lift - crouch]
            elif arm_action == 'handshake':
                hand = [.32 - .03 * lift, .5 * lift, .94 + .25 * lift + .05 * lift * _scene_math.sin(arm_seconds * 8) - crouch]
        joints[side + '_Hand'] = hand
    if sample.get('gesture_from'):
        prior = sample['gesture_from']
        before = human_pose({**sample, 'gesture_from': None,
            'gesture_action': prior['action'], 'gesture_phase': prior['phase'], 'gesture_seconds': prior['seconds']})
        for side in ('L', 'R'):
            key = side + '_Hand'
            joints[key] = _scene_mix(before['joints'][key], joints[key], sample['gesture_blend'])
    if bow:
        for name in ('L_Shoulder','R_Shoulder','L_Hand','R_Hand'):
            x,y,z=joints[name];height=z-(.93-crouch)
            joints[name]=[x,y*_scene_math.cos(bow)+height*_scene_math.sin(bow),
                          .93-crouch+height*_scene_math.cos(bow)-y*_scene_math.sin(bow)]
    return {'joints': joints, 'crouch': crouch,'legLength':.4255, 'bow':bow,
            'jump': .45 * _scene_math.sin(_scene_math.pi * u) if action == 'jump' else 0,
            'fall': min(1, u * 1.5) if action in ('fall', 'lie_down') else 1 if sample.get('posture') in ('fall','lie_down') else 0}


def camera_transition(index, elapsed, duration, transition):
    """A cut is instantaneous on the boundary, with no interpolation of old bounds."""
    if not index or transition == 'cut':
        return bool(index and elapsed < 1 / 24 - 1e-8 and transition == 'cut'), 1.
    blend = max(0., min(1., elapsed / max(1 / 24, min(.9, duration * .5))))
    return False, blend * blend * (3 - 2 * blend)


def blend_camera_bounds(previous, current, blend):
    """Blend regions even when camera focus changes the number of bound points."""
    if len(previous)==len(current):return [_scene_mix(a,b,blend) for a,b in zip(previous,current)]
    def corners(points):
        low=[min(p[i] for p in points) for i in range(3)]
        high=[max(p[i] for p in points) for i in range(3)]
        return [[x,y,z] for x in (low[0],high[0]) for y in (low[1],high[1]) for z in (low[2],high[2])]
    return [_scene_mix(a,b,blend) for a,b in zip(corners(previous),corners(current))]


def camera_quality(samples, projection_warnings):
    """Aggregate measurable geometry failures; never compare fixed poses across cuts."""
    issues = []
    grouped = {}
    transitions = {s['frame'] for s in samples if s.get('transitioning') and 'frame' in s}
    for warning in projection_warnings:
        reasons = tuple(reason for reason in warning.get('issues', [])
                        if reason != 'too_small' or warning['frame'] not in transitions)
        if not reasons:
            continue
        key = (tuple(warning.get('focus', [])), reasons)
        group = grouped.setdefault(key, {'kind': 'framing', 'subjects': list(key[0]),
                                        'reasons': list(key[1]), 'frames': []})
        group['frames'].append(warning['frame'])
    issues.extend(grouped.values())
    anchors, drift, pans = {}, {}, {}
    for sample in samples:
        if sample.get('transitioning'):
            continue
        shot = sample.get('shot', 0)
        if sample.get('movement') == 'pan':
            position, target = sample['position'], sample['target']
            dx, dy = target[0] - position[0], target[1] - position[1]
            if _scene_math.hypot(dx, dy) > 1e-6:
                pans.setdefault(shot, []).append(_scene_math.degrees(_scene_math.atan2(dx, dy)))
            continue
        if sample.get('movement') != 'locked':
            continue
        anchor = anchors.setdefault(shot, sample)
        keys=('relativePosition','relativeTarget') if sample.get('reference') and sample.get('reference')==anchor.get('reference') and all(k in sample and k in anchor for k in ('relativePosition','relativeTarget')) else ('position','target')
        displacement = max(sum((a-b)**2 for a,b in zip(sample[k], anchor[k])) ** .5 for k in keys)
        if displacement > .02:
            drift[shot] = max(drift.get(shot, 0), displacement)
    issues.extend({'kind': 'locked_drift', 'shot': shot, 'distance': distance} for shot, distance in drift.items())
    for shot, headings in pans.items():
        if len(headings) < 2:
            continue
        travel = sum(abs((current - previous + 180) % 360 - 180)
                     for previous, current in zip(headings, headings[1:]))
        if travel < .25:
            issues.append({'kind': 'pan_motion_unobserved', 'shot': shot, 'degrees': round(travel, 3)})
    return {'status': 'mismatch' if issues else ('matched' if samples else 'unknown'), 'issues': issues,
            'frames': len(samples)}


def linked_root_sample(plan,subject_id,time,trail=()):
    if subject_id in trail:raise ValueError('attachment_cycle')
    subject=next(s for s in plan['subjects'] if s['id']==subject_id)
    tracks=[t for t in plan['tracks'] if t['subject']==subject_id and (t.get('channel') in ('movement','posture') or 'channel' not in t)]
    result=_sample_single_track({**plan,'tracks':tracks,'_all_tracks':plan['tracks']},subject_id,time)
    links=[a for a in plan.get('executionLinks',{}).get('attachments',[]) if a['subject']==subject_id and a['start']<=time<=a['end']]
    if len(links)>1:raise ValueError('conflicting_parents')
    if not links:return result
    link=links[0];parent=linked_root_sample(plan,link['parent'],time,(*trail,subject_id))
    # Linked roots inherit the parent frame. Explicit detach/local locomotion needs a new interval.
    result['position']=[a+b for a,b in zip(parent['position'],_scene_rotate_xy(link['offset'],parent['yaw']))]
    result['yaw']=parent['yaw']+link['yawOffset']
    result['parentId']=link['parent']
    return result


def _scene_position_heading(plan,subject_id,time,trail=()):
    if subject_id in trail:raise ValueError('attachment_cycle')
    links=[a for a in plan.get('executionLinks',{}).get('attachments',[]) if a['subject']==subject_id and a['start']<=time<=a['end']]
    if links:
        return _scene_position_heading(plan,links[0]['parent'],time,(*trail,subject_id))+links[0]['yawOffset']
    tracks=[{**t,'target':None} for t in plan.get('_all_tracks',plan['tracks']) if t['subject']==subject_id and t.get('channel') not in ('gesture','vocal','gaze')]
    return _sample_single_track({**plan,'tracks':tracks},subject_id,time)['yaw']
