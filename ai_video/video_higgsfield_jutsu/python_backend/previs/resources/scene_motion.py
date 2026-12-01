"""Pure Python animation sampling; the same code runs locally and in Blender."""
import math as _scene_math


def execution_capture_frames(plan, first, last, fps=24):
    frames=set(range(first,last+1,max(1,round(fps/2))))|{first,last}
    for row in plan.get('scenes',[])+plan.get('tracks',[])+plan.get('interactionEvents',[]):
        if all(type(row.get(k)) in (int,float) for k in ('start','end')):
            frames.add(int((row['start']+row['end'])*fps/2)+1)
        for key in ('start','end'):
            if type(row.get(key)) in (int,float):
                boundary=int(row[key]*fps)+1
                frames.update((boundary-1,boundary,boundary+1))
    return sorted(f for f in frames if first<=f<=last)


def fixed_camera_scenes(scenes):
    from copy import deepcopy
    result=deepcopy(scenes);start=0
    while start<len(result):
        base=result[start]['camera'];end=start+1
        if base['movement']=='locked':
            while end<len(result):
                other=result[end]['camera']
                if other.get('transition')=='cut' or other['movement']!='locked' or any(
                        base.get(k)!=other.get(k) for k in ('framing','azimuth','end_azimuth','elevation','lens','minimumOccupancy')):break
                end+=1
            focus=sorted({key for s in result[start:end] for key in s['camera']['focus']})
            for s in result[start:end]:s['camera'].update(focus=focus[:],lockGroup=start)
        start=end
    return result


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


def camera_step(previous, desired, velocity, dt, max_speed, max_acceleration):
    """Continuous camera motion in world units, independent of Blender APIs."""
    def limit(vector, maximum):
        length = sum(v * v for v in vector) ** .5
        return [v * min(1., maximum / max(length, 1e-9)) for v in vector]
    wanted = limit([(b - a) / .25 for a, b in zip(previous, desired)], max_speed)
    change = limit([a - b for a, b in zip(wanted, velocity)], max_acceleration * dt)
    speed = limit([a + b for a, b in zip(velocity, change)], max_speed)
    return [a + b * dt for a, b in zip(previous, speed)], speed


def _sample_single_track(plan, subject_id, time):
    subject = next(s for s in plan['subjects'] if s['id'] == subject_id)
    position, yaw = subject['position'][:], subject['yaw']
    last_action, last_target = 'idle', None
    posture = None
    for track in plan['tracks']:
        if track['subject'] != subject_id:
            continue
        if time < track['start']:
            break
        span = track['end'] - track['start']
        u = min(1., max(0., (time - track['start']) / span))
        smooth = u * u * (3 - 2 * u)
        current = _scene_mix(position, track['position'], smooth)
        current_yaw = yaw + (track['yaw'] - yaw) * smooth
        if time < track['end']:
            return {'position': current, 'yaw': current_yaw, 'action': track['action'],
                    'phase': 1. if track.get('initialPosture') else u, 'seconds': time - track['start'], 'target': track['target'],
                    'posture': posture if track['action'] in ('idle', 'speak', 'turn', 'wave', 'wave_both', 'hand_heart', 'clap', 'salute', 'handshake', 'push', 'pull', 'arms_up', 'raise_hand', 'point', 'reach', 'hold', 'slap') else None}
        position, yaw = track['position'][:], track['yaw']
        last_action, last_target = track['action'], track['target']
        if last_action in ('sit', 'crouch'):
            posture = last_action
        elif last_action in ('move', 'walk', 'run', 'jump', 'fall', 'lie_down', 'fly'):
            posture = None
    # Pose states persist between action intervals; cyclic gestures stop at the endpoint.
    action = last_action if last_action in ('sit', 'crouch', 'fall', 'lie_down', 'hold', 'raise_hand', 'hand_heart', 'arms_up', 'point', 'reach') else 'idle'
    return {'position': position, 'yaw': yaw, 'action': action, 'phase': 1., 'seconds': 0., 'target': last_target, 'posture': posture}


def _sample_channels(plan, subject_id, time):
    tracks = [t for t in plan['tracks'] if t.get('subject') == subject_id]
    if not any('channel' in t for t in tracks):
        return _sample_single_track(plan, subject_id, time)
    root_tracks = [t for t in tracks if t.get('channel') in ('movement', 'posture')]
    # Upper-body gestures and speech never own translation or root heading.
    # With no root channel, sample the authored initial transform unchanged.
    primary = _sample_single_track({**plan, 'tracks': root_tracks}, subject_id, time)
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
            if channel=='gesture':
                selected=next((t for t in active if t.get('hand') in ('L','R','both')),None)
                if selected:primary['gesture_hand']=selected['hand']
            if channel == 'gesture':
                primary['gesture_target'] = sample['target']
    return primary


def _sample_track_unbound(plan, subject_id, time):
    primary = _sample_channels(plan, subject_id, time)
    subject=next(s for s in plan['subjects'] if s['id']==subject_id)
    if subject.get('vehiclePath') and not plan.get('motionGraph'):
        vehicle_sampler=globals().get('vehicle_path_sample')
        if vehicle_sampler is None:
            from ai_video.video_higgsfield_jutsu.python_backend.previs.resources.road_motion import vehicle_path_sample as vehicle_sampler
        road_sample=vehicle_sampler(subject['vehiclePath'],time)
        primary['position']=road_sample['position']
        if subject.get('travelFacing') and road_sample['yaw'] is not None:
            primary['yaw']=road_sample['yaw']
    if plan.get('motionGraph'):
        graph_sampler=globals().get('motion_graph_sample')
        if graph_sampler is None:
            from ai_video.video_higgsfield_jutsu.python_backend.previs.resources.spatial_motion import motion_graph_sample as graph_sampler
        spatial=graph_sampler(plan['motionGraph'],subject_id,time)
        if spatial:
            primary['position']=spatial['position']
            if spatial['yaw'] is not None:primary['yaw']=spatial['yaw']
    started = [t for t in plan['tracks'] if t.get('subject') == subject_id and t['start'] <= time]
    latest = max((t['start'] for t in started), default=None)
    # Facing persists across an idle gap, but a later unbound instruction ends it.
    facing = [t for t in started if t['start'] == latest and t.get('faceTarget')]
    if facing:
        track = max(facing, key=lambda t: t['start'])
        target_id = track['faceTarget']
        if target_id != subject_id and any(s['id'] == target_id for s in plan['subjects']):
            # Sample target root motion without recursively evaluating its gaze.
            target = _sample_channels(plan, target_id, time)
            weight = 1.
            if track['action'] == 'turn':
                u = min(1., (time - track['start']) / max(1 / 24, track['end'] - track['start'] - 1 / 24))
                weight = u * u * (3 - 2 * u)
            primary['yaw'] = face_camera_yaw(primary['position'], target['position'], primary['yaw'], weight)
            primary['facing_target'] = target_id
            primary['facing_weight'] = weight
    return primary


def sample_track(plan, subject_id, time):
    if not (plan.get('relationshipPlan') or {}).get('links'):
        return _sample_track_unbound(plan,subject_id,time)
    resolve=globals().get('sample_relationship_pose')
    if resolve is None:
        from ai_video.video_higgsfield_jutsu.python_backend.previs.resources.relationship_motion import sample_relationship_pose as resolve
    return resolve(plan,subject_id,time,_sample_track_unbound)


def action_target(sample):
    # An empty gesture target is intentional; do not inherit the posture target.
    if sample.get('gesture_action') is not None:
        return sample.get('gesture_target')
    return sample.get('target')


def handshake_goal(a, b, scale_a=1., scale_b=1.):
    return [(a[0]+b[0])/2, (a[1]+b[1])/2, (a[2]+b[2])/2+1.35*(scale_a+scale_b)/2]


def interaction_frame_issues(samples, scales, contacts=()):
    """Use evaluated world roots/hands; collect all faults in the same frame."""
    issues=[]
    keys=sorted(scales)
    for i,a in enumerate(keys):
        for b in keys[i+1:]:
            ap,bp=samples[a]['position'],samples[b]['position']
            gap=_scene_math.hypot(ap[0]-bp[0],ap[1]-bp[1])
            minimum=.24*(scales[a]+scales[b])
            if abs(ap[2]-bp[2])<1.5*min(scales[a],scales[b]) and gap<minimum*.95:
                issues.append({'kind':'body_overlap','subjects':[a,b],'distance':gap,'minimum':minimum})
    for actor,sample in samples.items():
        target=sample.get('facing_target')
        if target not in samples:continue
        if sample.get('facing_weight',1.)<.99:continue
        desired=face_camera_yaw(sample['position'],samples[target]['position'],sample['yaw'])
        error=abs((desired-sample['yaw']+180)%360-180)
        if error>10:
            issues.append({'kind':'facing_error','subject':actor,'target':target,'degrees':error})
    for contact in contacts:
        if .2<=contact['phase']<=.85:
            gap=sum((a-b)**2 for a,b in zip(contact['hand'],contact['goal']))**.5
            if gap>.05:
                issues.append({'kind':'hand_contact_gap','subject':contact['subject'],'target':contact['target'],
                               'distance':gap,'maximum':.05})
    for i,a in enumerate(contacts):
        for b in contacts[i+1:]:
            if (a['subject']==b['target'] and a['target']==b['subject']
                    and all(.2<=row['phase']<=.85 for row in (a,b))):
                gap=sum((x-y)**2 for x,y in zip(a['hand'],b['hand']))**.5
                if gap>.05:
                    issues.append({'kind':'right_hand_separation','subjects':[a['subject'],b['subject']],
                                   'distance':gap,'maximum':.05})
    return issues


def pointing_goal(target, shoulders, reach=.56):
    """Select a reachable arm endpoint on the ray from shoulder to target."""
    side = min(shoulders, key=lambda key: sum((a-b)**2 for a,b in zip(target,shoulders[key])))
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
    crouch=max(crouch,sample.get('interaction_crouch',0))
    arm_action = sample.get('gesture_action') or (sample.get('vocal_action') if action in ('idle', 'sit', 'crouch', 'walk', 'run', 'move', 'turn') else None) or action
    arm_u = sample.get('gesture_phase', sample.get('vocal_phase', u))
    arm_seconds = sample.get('gesture_seconds', sample.get('vocal_seconds', seconds))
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
        if arm_action=='wave':
            selected=sample.get('gesture_hand','R')
            if selected in (side,'both'):
                hand=[sign*(.4+.12*_scene_math.sin(arm_seconds*10)),.08,.94+lift*.96-crouch]
            else:hand=[sign*.32,-step*.6,.94-crouch]
        if arm_action == 'throw' and sample.get('interaction_hand','R') in (side,'both'):
            if arm_u<.2:
                v=arm_u/.2;hand=[sign*.25,.30-.45*v,1.2+.35*v-crouch]
            elif arm_u<.5:
                v=(arm_u-.2)/.3;hand=[sign*.25,-.15+.65*v,1.55-.2*v-crouch]
            else:
                v=(arm_u-.5)/.5;hand=[sign*(.25+.07*v),.5*(1-v),1.35-.41*v-crouch]
        joints[side + '_Hand'] = hand
    return {'joints': joints, 'crouch': crouch,
            'jump': .45 * _scene_math.sin(_scene_math.pi * u) if action == 'jump' else 0,
            'fall': min(1, u * 1.5) if action in ('fall', 'lie_down') else 0}


def camera_transition(index, elapsed, duration, transition):
    """A cut is instantaneous on the boundary, with no interpolation of old bounds."""
    if not index or transition == 'cut':
        return bool(index and elapsed < 1 / 24 - 1e-8 and transition == 'cut'), 1.
    blend = max(0., min(1., elapsed / max(1 / 24, min(.9, duration * .5))))
    return False, blend * blend * (3 - 2 * blend)


def camera_quality(samples, projection_warnings):
    """Aggregate measurable geometry failures; never compare fixed poses across cuts."""
    issues = []
    grouped = {}
    for warning in projection_warnings:
        key = (tuple(warning.get('focus', [])), tuple(warning.get('issues', [])))
        group = grouped.setdefault(key, {'kind': 'framing', 'subjects': list(key[0]),
                                        'reasons': list(key[1]), 'frames': []})
        group['frames'].append(warning['frame'])
    issues.extend(grouped.values())
    anchors, drift = {}, {}
    for sample in samples:
        if sample.get('movement') != 'locked' or sample.get('transitioning'):
            continue
        shot = sample.get('shot', 0)
        anchor = anchors.setdefault(shot, sample)
        displacement = sum((a-b)**2 for a,b in zip(sample['position'], anchor['position'])) ** .5
        rotation=0; lens_delta=0
        if isinstance(sample.get('rotation'),list) and isinstance(anchor.get('rotation'),list):
            rotation=max(abs((a-b+_scene_math.pi)%(2*_scene_math.pi)-_scene_math.pi) for a,b in zip(sample['rotation'],anchor['rotation']))
            lens_delta=abs(sample.get('lens',50)-anchor.get('lens',50))
        else:
            # Archived samples without an evaluated pose retain their previous
            # check. With a pose, target depth is not a camera transform.
            displacement=max(displacement,sum((a-b)**2 for a,b in zip(sample['target'],anchor['target'])) ** .5)
        if displacement > .02 or rotation>.002 or lens_delta>.002:
            previous=drift.setdefault(shot,{'distance':0,'rotationRadians':0,'lensDelta':0})
            previous.update(distance=max(previous['distance'],displacement),rotationRadians=max(previous['rotationRadians'],rotation),lensDelta=max(previous['lensDelta'],lens_delta))
    issues.extend({'kind': 'locked_drift', 'shot': shot, **measurements} for shot, measurements in drift.items())
    return {'status': 'mismatch' if issues else ('matched' if samples else 'unknown'), 'issues': issues,
            'frames': len(samples)}


def camera_framing_policy(plan, index, time, framing=None):
    """Shared timed composition goals; never waive missing/clipped geometry."""
    shot=plan['scenes'][index]; setup=shot['camera'];framing=framing or setup['framing']
    minimum={'close':.5,'medium':.1,'full':.08,'wide':.03}.get(framing,.08)
    explicit=setup.get('minimumOccupancy')
    phase=max(0.,min(1.,(time-shot['start'])/max(1/24,shot['end']-shot['start']-1/24)))
    ease=phase*phase*(3-2*phase)
    movement=setup.get('movement','locked');transition=setup.get('transition','continuous')
    transition_span=min(.9,(shot['end']-shot['start'])*.5)
    transition_phase=min(1.,max(0.,(time-shot['start'])/max(1/24,transition_span)))
    active=minimum
    if movement!='locked' and transition!='cut':
        if movement=='push':active=minimum/(1.3-.3*ease)
        elif movement in ('pull','retreat'):active=minimum/(1.+.3*ease)
    if index and transition!='cut' and transition_phase<1:
        previous=plan['scenes'][index-1]['camera']
        previous_min={'close':.5,'medium':.1,'full':.08,'wide':.03}.get(previous['framing'],.08)
        active=min(active,previous_min+(minimum-previous_min)*transition_phase)
    is_explicit=setup.get('minimumOccupancyRequired') is True and type(explicit) in (int,float) and 0<explicit<=1
    if is_explicit:active=explicit
    return {'version':1,'movement':movement,'transition':transition,'phase':round(phase,6),
        'minimumSize':active,'goalSize':minimum,'thresholdSource':'explicit_numeric' if is_explicit else 'internal_default',
        'individualMinimum':active*.5/max(1,len(setup.get('focus',[]))**.5),
        'scope':'individual_and_group','transitionComplete':not index or transition_phase>=1 or transition=='cut'}


def camera_framing_result(measurement, policy):
    """Identical decision for spatial validation and final requirement auditing."""
    from copy import deepcopy
    result=deepcopy(measurement)
    raw=list(result.get('rawIssues',result.get('issues',[])))
    issues=[r for r in raw if r not in ('too_small','individual_too_small')]
    if result.get('missingFocus'):issues.append('missing_focus')
    if max(result.get('width') or 0,result.get('height') or 0)+1e-5<policy['minimumSize']:issues.append('too_small')
    individuals=result.get('individuals') or {}
    for ident,item in individuals.items():
        if any(r in ('outside_frame','missing_geometry') for r in item.get('issues',[])):
            issues.append('individual_outside_frame')
        if len(individuals)>1 and max(item.get('width') or 0,item.get('height') or 0)+1e-5<policy['individualMinimum']:
            issues.append('individual_too_small')
    result.update(rawIssues=raw,issues=sorted(set(issues)),policy=deepcopy(policy),
                  individualCheck='measured' if individuals else 'not_available_legacy')
    return result


def camera_motion_verdict(samples, movement, subjects=()):
    """Measured motion checks, independent of the authored movement label."""
    import math
    poses=[]
    for sample in samples:
        camera=sample.get('camera') or {};position=camera.get('position');rotation=camera.get('rotation')
        actors=[o.get('worldPosition') for o in sample.get('subjects',[]) if not subjects or o.get('id') in subjects]
        if not isinstance(position,list) or len(position)!=3 or not actors or any(not isinstance(p,list) or len(p)!=3 for p in actors):continue
        target=[sum(p[i] for p in actors)/len(actors) for i in range(3)]
        poses.append((position,target,rotation))
    if len(poses)<2:return 'unverified',{'sampleCount':len(poses),'reason':'insufficient_measured_camera_motion'}
    first,last=poses[0],poses[-1]
    travel=sum(math.dist(a[0],b[0]) for a,b in zip(poses,poses[1:]))
    start_distance=math.dist(first[0],first[1]);end_distance=math.dist(last[0],last[1])
    angles=[math.atan2(p[0][0]-p[1][0],p[0][1]-p[1][1]) for p in poses]
    angular_travel=sum(abs((b-a+math.pi)%(2*math.pi)-math.pi) for a,b in zip(angles,angles[1:]))
    rotation_change=None
    if isinstance(first[2],list) and isinstance(last[2],list):rotation_change=max(abs((b-a+math.pi)%(2*math.pi)-math.pi) for a,b in zip(first[2],last[2]))
    tolerance=max(.02,start_distance*.03)
    passed=(end_distance<start_distance-tolerance if movement=='push' else
            end_distance>start_distance+tolerance if movement=='pull' else
            angular_travel>math.radians(3) and travel>.02 if movement=='orbit' else
            travel>.02 if movement=='track' else
            travel<=.02 and rotation_change is not None and rotation_change>.01 if movement=='pan' else None)
    return ('unverified' if passed is None else 'fulfilled' if passed else 'unmet'),{
        'sampleCount':len(poses),'travel':travel,'startDistance':start_distance,'endDistance':end_distance,
        'angularTravelRadians':angular_travel,'rotationChangeRadians':rotation_change,'passed':passed,
        'source':'evaluated_camera_and_object_positions','toleranceSource':'internal_motion_detection'}
