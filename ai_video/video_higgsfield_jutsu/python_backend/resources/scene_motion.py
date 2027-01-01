"""Pure Python animation sampling; the same code runs locally and in Blender."""
import math as _scene_math

if globals().get('__package__'):
    from .object_motion import previs_ballistic_between, previs_bounce_sample

OBJECT_FLIGHT_MODES = ('ballistic', 'drop', 'bounce', 'roll')


def gravity_drop_position(origin, destination, elapsed, available):
    """Drop from rest and stop at the first lower endpoint."""
    height = origin[2] - destination[2]
    if height <= 0:
        return list(origin)
    travel = min(available, (2 * height / 9.81) ** .5)
    if travel <= 0 or elapsed >= travel:
        return list(destination)
    progress = (max(0., elapsed) / travel) ** 2
    return [start + (end - start) * progress for start, end in zip(origin, destination)]


def rebase_motion_position(position, planned_start, executed_start, progress):
    """Join the previous evaluated pose to the authored path and endpoint."""
    weight = 1. - progress * progress * (3. - 2. * progress)
    return [point + (actual - planned) * weight
            for point, planned, actual in zip(position, planned_start, executed_start)]


EXPRESSION_ACTIONS = ('smile','laugh','sad','cry','angry','surprised','embarrassed','thoughtful','tense','neutral')
_TRANSIENT_EXPRESSIONS = ('laugh','cry','surprised')

ENVIRONMENT_PROP_ACTIONS = ('wash_hands','brush_teeth','brush_hair','wipe_face','use_cooking_tool','remove_blanket',
    'remove_bag','grab_overhead','fasten_belt','unfasten_belt','steer','shift_gear','pole_plant','curl_weight',
    'bench_press','open_slide','close_slide')
PROP_ACTIONS = ('open_door','close_door','open_drawer','close_drawer','press_button','selfie','toast','swing_equipment',
                'use_phone','zoom_phone','show_phone','answer_phone','read_book','turn_page','close_book','write','type_keyboard',
                'use_mouse','drink','eat','pour','wear_bag','chop') + ENVIRONMENT_PROP_ACTIONS
PROP_INTERACTION_ACTIONS = PROP_ACTIONS + ('push', 'pull')
MUTUAL_PAIR_ACTIONS = ('handshake','hold_hands','hug','high_five','fist_bump','shared_heart','link_arms')
PAIR_ACTIONS = MUTUAL_PAIR_ACTIONS[1:] + ('pat_shoulder','assist','shoulder_link','pat_head')
ARM_ACTIONS = ('lower_arms','gesture','cross_arms','clasp_hands','hands_in_pockets',
               'touch_head','rest_chin','cover_face','hands_on_hips','stretch','balance','wash_face','throw_arm','cradle') + PAIR_ACTIONS
_ARM_HELD = ('hold','raise_hand','hand_heart','arms_up','point','reach',
             'lower_arms','cross_arms','clasp_hands','hands_in_pockets','touch_head','rest_chin','cover_face','hands_on_hips')
_ARM_REPEATING = ('wave','wave_both','gesture','clap','stretch','balance','wash_face','throw_arm')
_TERRAIN_MODES = ('stairs_up', 'stairs_down', 'ramp')
_HELD_POSTURES = ('sit', 'crouch', 'kneel', 'lie_down', 'lie_prone', 'lean', 'bend', 'fall')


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


def camera_facing_head_yaw(plan,subject,time,head_yaw,weight,*,align_to_camera=False):
    """A new camera-facing turn supersedes inherited gaze, not explicit head tracking."""
    if any(t['subject']==subject and t.get('bodyPart')=='head' and t.get('target')
           and not (align_to_camera and t['target']=='camera')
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
    return {'sitting':'sit', 'floor_sitting':'sit', 'crouching':'crouch', 'lying_down':'lie_down',
            'prone':'lie_prone', 'kneeling':'kneel'}.get(
        (subject.get('initialState') or {}).get('posture'))


def upper_body_reach_offset(shoulder, target, limit=.15):
    """Small upper-body reach preserves pelvis/support; unreachable goals stay diagnosable."""
    delta=[b-a for a,b in zip(shoulder,target)]
    distance=sum(v*v for v in delta)**.5
    amount=min(limit,max(0.,distance-.56))
    return [v*amount/max(1e-9,distance) for v in delta]


def supported_reach_lowering(shoulder, target, limit=.36):
    """Lower the torso only as much as needed to reach down with a bent arm."""
    planar = _scene_math.dist(shoulder[:2], target[:2])
    vertical_reach = max(0., .54**2 - planar**2)**.5
    return min(limit, max(0., shoulder[2] - target[2] - vertical_reach))


def camera_step(previous, desired, velocity, dt, max_speed, max_acceleration):
    """Continuous camera motion in world units, independent of Blender APIs."""
    def limit(vector, maximum):
        length = sum(v * v for v in vector) ** .5
        return [v * min(1., maximum / max(length, 1e-9)) for v in vector]
    wanted = limit([(b - a) / .25 for a, b in zip(previous, desired)], max_speed)
    change = limit([a - b for a, b in zip(wanted, velocity)], max_acceleration * dt)
    speed = limit([a + b for a, b in zip(velocity, change)], max_speed)
    return [a + b * dt for a, b in zip(previous, speed)], speed


def interaction_scopes(plan):
    """Collect object participation across real space/time changes, not camera cuts."""
    ranges = []
    for shot in plan.get('scenes', ()):
        discontinuity = (shot.get('continuity') or {}).get('mode') in ('time_jump', 'location_change')
        if not ranges or discontinuity:
            ranges.append([shot['start'], shot['end'], set()])
        scope = ranges[-1]
        scope[1] = shot['end']
        scope[2].update(shot.get('camera', {}).get('focus', ()))
    for start, end, participants in ranges:
        participants.update(row['subject'] for row in plan['tracks']
                            if row['start'] < end and row['end'] > start)
    known = set().union(*(row[2] for row in ranges))
    return ranges, known


def interaction_track_enabled(scopes, track, time):
    ranges, known = scopes
    if len(ranges) < 2:
        return True
    active = next((row for row in ranges if row[0] <= time < row[1]), None)
    if active is None or not active[0] <= track['start'] < active[1]:
        return False
    participants = active[2]
    return all(not ref or ref not in known or ref in participants
               for ref in (track.get('target'), track.get('interactionTarget'), track.get('releaseTarget')))


def _active_attachments(plan, subject, time):
    intervals = [a for a in plan.get('executionLinks', {}).get('attachments', []) if a['subject']==subject]
    active = [a for a in intervals if a['start'] <= time < a['end']]
    if active:
        return active
    terminal = max((shot['end'] for shot in plan.get('scenes', ())), default=None)
    return [a for a in intervals if a['end']==time==terminal]


def _scene_target_position(plan, subject_id, time, trail=()):
    """Position-only dependency evaluation never re-enters target-facing headings."""
    if subject_id in trail:raise ValueError('attachment_cycle')
    subject=next(s for s in plan['subjects'] if s['id']==subject_id)
    position=subject['position'][:]
    attachments = plan.get('executionLinks', {}).get('attachments', ())
    departed = max((row for row in attachments if row['subject'] == subject_id and row['end'] <= time),
                   key=lambda row: row['end'], default=None)
    if departed:
        prior = _scene_math.nextafter(departed['end'], float('-inf'))
        parent = departed['parent']
        point = _scene_target_position(plan, parent, prior, (*trail, subject_id))
        heading = _scene_position_heading(plan, parent, prior)
        position = [a + b for a,b in zip(point,_scene_rotate_xy(departed['offset'],heading))]
    for track in plan.get('_all_tracks',plan['tracks']):
        if track['subject']!=subject_id or track.get('channel') in ('gesture','vocal','gaze','expression') or scene_is_head_only(track) or track['action'] in ARM_ACTIONS+PROP_ACTIONS+EXPRESSION_ACTIONS or track['action']=='idle' or (track['action']=='turn' and not track.get('motion')):continue
        if departed and track['start'] < departed['end']:
            continue
        if time<track['start']:break
        u=min(1.,max(0.,(time-track['start'])/(track['end']-track['start'])))
        destination = _scene_action_destination(position, track)
        position = _scene_segment_position(plan,subject,track,position,destination,u,trail)
        if time<track['end']:break
    links=_active_attachments(plan,subject_id,time)
    if links:
        link=links[0];parent=link['parent']
        point=_scene_target_position(plan,parent,time,(*trail,subject_id))
        tracks=[{**t,'target':None} for t in plan.get('_all_tracks',plan['tracks']) if t['subject']==parent and t.get('channel') not in ('gesture','vocal','gaze','expression')]
        heading=_scene_position_heading(plan,parent,time,(*trail,subject_id))
        return [a+b for a,b in zip(point,_scene_rotate_xy(link['offset'],heading))]
    return position


def _scene_action_destination(position, track):
    if (track['action'] in ('sit_up', 'press_pedal')
            or track['action'] in ('lean', 'bend') and not (track.get('motion') or track.get('motionPath'))):
        return position[:]
    if track['action'] == 'stand_up' and not track.get('motionPath'):
        return [*position[:2], track['position'][2]]
    return track['position']


def _scene_segment_position(plan, actor, track, origin, destination, u, trail=()):
    motion = track.get('motion') or {}
    mode = motion.get('mode')
    progress = u*u*(3-2*u)
    if actor['kind']=='prop' and mode in OBJECT_FLIGHT_MODES:
        duration=track['end']-track['start']
        if mode=='ballistic':
            return list(previs_ballistic_between(origin,destination,duration,u*duration)['position'])
        if mode == 'drop':
            return gravity_drop_position(origin, destination, u * duration, duration)
        if mode=='bounce' and abs(origin[2]-destination[2])<=1e-6:
            radius=max(.005,actor['size'][2]*.5)
            restitution=.55
            velocity=[(destination[i]-origin[i])/duration for i in (0,1)]
            velocity.append(.5*9.81*duration/(1+restitution))
            center=[origin[0],origin[1],origin[2]+radius]
            result=previs_bounce_sample(center,velocity,u*duration,radius=radius,
                                        floor=origin[2],restitution=restitution)
            x,y,z=result['position']
            return [x,y,max(origin[2],z-radius)]
        if mode=='roll':
            progress=u*(2-u)
    if mode=='linear':
        progress=u
    elif actor['kind']=='human' and track['action']=='jump':
        progress = min(1.,max(0.,(u-.18)/.64))
    elif mode=='slow':
        # A trapezoid gives steady cruise with a short ease at either end.
        edge = .15
        if u < edge:
            progress = u*u/(2*edge*(1-edge))
        elif u > 1-edge:
            progress = 1-(1-u)**2/(2*edge*(1-edge))
        else:
            progress = (u-edge/2)/(1-edge)
    target = track.get('target')
    if mode in ('follow','alongside') and target and target!='camera' and target not in (*trail, actor['id']):
        dependencies=(*trail,actor['id'])
        start = _scene_target_position(plan,target,track['start'],dependencies)
        now = _scene_target_position(plan,target,track['start']+u*(track['end']-track['start']),dependencies)
        offset = [origin[i]-start[i] for i in range(2)]
        initial_gap = _scene_math.hypot(*offset)
        requested = motion.get('distance')
        if requested is not None and initial_gap>1e-6:
            gap_weight = min(1.,u*4)
            offset = [v*(1+gap_weight*(requested/initial_gap-1)) for v in offset]
        return [now[0]+offset[0],now[1]+offset[1],origin[2]]
    if u>=1:
        return destination[:]
    if track.get('motionPath'):
        points = [origin,*track['motionPath'],destination]
        lengths = [_scene_math.dist(a[:2],b[:2]) for a,b in zip(points,points[1:])]
        remaining = progress*sum(lengths)
        for a,b,length in zip(points,points[1:],lengths):
            if length>1e-8 and remaining<=length:
                return _scene_mix(a,b,remaining/length)
            remaining-=length
        return destination[:]
    return _scene_mix(origin,destination,progress)


def _sample_single_track(plan, subject_id, time, release=None):
    subject = next(s for s in plan['subjects'] if s['id'] == subject_id)
    position, yaw = subject['position'][:], subject['yaw']
    last_action, last_target = 'idle', None
    posture = initial_posture_action(subject)
    posture_target = (subject.get('initialState') or {}).get('supportTarget')
    terrain_target = None
    floor_seat = (subject.get('initialState') or {}).get('posture') == 'floor_sitting'
    for track in plan['tracks']:
        if track['subject'] != subject_id:
            continue
        if track['action']=='idle':
            continue
        if time < track['start']:
            break
        if release and track['start']>=release[0]:
            position,yaw=release[1:]
            release=None
        span = track['end'] - track['start']
        u = min(1., max(0., (time - track['start']) / span))
        smooth = u * u * (3 - 2 * u)
        destination = position if track['action']=='turn' and not track.get('motion') else _scene_action_destination(position, track)
        current = _scene_segment_position(plan,subject,track,position,destination,u)
        # Wrapped endpoints describe headings; explicitly multi-turn values retain authored rotation.
        mode = (track.get('motion') or {}).get('mode')
        preserve_heading = (track['action'] in ('stand_up', 'sit_up', 'press_pedal')
                            or track['action'] in ('lean', 'bend') and not (track.get('motion') or track.get('motionPath'))
                            or mode in ('backward', 'sideways'))
        endpoint_yaw = yaw if preserve_heading else track['yaw']
        if (track['action'] == 'turn' and track.get('target') not in (None, 'camera')
                and abs(endpoint_yaw) <= 180):
            observed=track['start'] if track.get('tracking')=='once' else min(time,track['end'])
            target = _scene_target_position(plan, track['target'], observed)
            endpoint_yaw = face_camera_yaw(position if track.get('tracking')=='once' else current, target, yaw)
        delta = endpoint_yaw - yaw
        if abs(track['yaw']) <= 180:
            delta = (delta + 180) % 360 - 180
        if track['action'] == 'sit' and track.get('interactionTarget') and not track.get('target'):
            turn = min(1., max(0., (time - track['start']) / .55))
            smooth = turn * turn * (3 - 2 * turn)
        current_yaw = yaw + delta * smooth
        if 0<u<1 and (mode in ('follow','alongside') or mode in ('detour','pass_by') and track.get('motionPath')):
            ahead=_scene_segment_position(plan,subject,track,position,destination,min(1.,u+.09))
            behind=_scene_segment_position(plan,subject,track,position,destination,max(0.,u-.09))
            current_yaw=face_camera_yaw(behind,ahead,current_yaw,min(1.,u*8,(1-u)*8))
        locomotion_posture = track.get('locomotionPosture') if track['action'] in ('walk', 'move', 'run') else None
        if time < track['end']:
            return {'position': current, 'yaw': current_yaw, 'action': track['action'],
                    'rootMotion': (track['start'], track['end']),
                    'phase': 1. if track.get('initialPosture') else u, 'seconds': time - track['start'], 'target': track['target'],
                    'posture': locomotion_posture or (None if track['action'] in ('move','walk','run','jump','fly') else posture),
                    **({'locomotionPosture': locomotion_posture} if locomotion_posture else {}),
                    'postureTarget': posture_target, 'floorSeat': floor_seat,
                    'pedalSide': track.get('hand') or 'right',
                    **({'seatBackrest': track['interactionTarget']} if track['action'] == 'sit'
                       and track.get('interactionTarget') and not track.get('target') else {}),
                    'terrainTravel': mode in _TERRAIN_MODES and bool(track.get('motionPath'))}
        position, yaw = current, yaw + delta
        last_action, last_target = track['action'], track['target']
        if mode in _TERRAIN_MODES and track.get('motionPath'):
            terrain_target=last_target
        elif last_action in ('walk','run','jump','fly','move'):
            terrain_target=None
        if last_action == 'sit_up':
            posture, posture_target, floor_seat = 'sit', last_target, False
        elif last_action in ('lean', 'bend') and posture == 'sit':
            pass  # An upper-body pose does not release the seat.
        elif last_action in _HELD_POSTURES:
            posture, posture_target = last_action, last_target
            floor_seat = last_action == 'sit' and last_target is None
        elif last_action in ('stand_up', 'move', 'walk', 'run', 'jump', 'fly'):
            posture, posture_target, floor_seat = locomotion_posture, None, False
    if release:
        position,yaw=release[1:]
    # Pose states persist between action intervals; cyclic gestures stop at the endpoint.
    action = last_action if last_action in (*_HELD_POSTURES, *_ARM_HELD) else 'idle'
    return {'position': position, 'yaw': yaw, 'action': action, 'phase': 1., 'seconds': 0., 'target': last_target, 'posture': posture,
            'postureTarget': posture_target, 'floorSeat': floor_seat, 'terrainTarget': terrain_target}


def scene_sample_expression(tracks, time):
    previous='neutral'
    for track in tracks:
        action=track['action']
        if action not in EXPRESSION_ACTIONS:
            continue
        start,end=track['start'],track['end']
        if time<start:
            break
        transient=action in _TRANSIENT_EXPRESSIONS
        if time<end:
            elapsed=time-start
            edge=min(.28,(end-start)/3)
            u=min(1.,elapsed/edge,(end-time)/edge if transient else 1.)
            blend=u*u*(3-2*u)
            weights={previous:1.}
            if previous!=action:
                weights={name:weight for name,weight in ((previous,1-blend),(action,blend)) if weight>0}
            return {'expression_action':action,'expressionWeights':weights,'expressionSeconds':elapsed}
        if not transient:
            previous=action
    return {'expression_action':previous,'expressionWeights':{previous:1.}} if previous!='neutral' or any(
        t['action']=='neutral' and t['start']<=time for t in tracks) else {}


def independent_hold_pair(first, second):
    return (all(row.get('action')=='hold' and row.get('hand') in ('left','right')
                and row.get('ownership') in (None,'keep') and isinstance(row.get('target'),str)
                for row in (first,second))
            and first['hand']!=second['hand'] and first['target']!=second['target'])


def bimanual_hold_pair(first, second):
    return ({first.get('hand'), second.get('hand')} == {'left', 'right'}
            and first.get('action') == second.get('action') == 'hold'
            and isinstance(first.get('target'), str)
            and all(first.get(key) == second.get(key) for key in (
                'subject', 'target', 'start', 'end', 'position', 'yaw', 'motion',
                'ownership', 'releaseTarget', 'handPosition', 'interactionTarget', 'bodyPart'))
            and (first.get('ownership') in (None, 'keep')
                 or first.get('ownership') == 'release' and bool(first.get('releaseTarget'))))


def independent_gesture_pair(first, second):
    if independent_hold_pair(first,second) or bimanual_hold_pair(first, second):
        return True
    if _independent_hold_and_head_touch(first, second):
        return True
    paired=(*PAIR_ACTIONS,'handshake')
    one_hand=('reach','point','wave','raise_hand','throw_arm','hold')
    return (first.get('target') is not None and second.get('target') is not None
            and first.get('hand') in ('left','right') and second.get('hand') in ('left','right')
            and first['hand']!=second['hand']
            and ((first['action'] in paired and first['action']!='hug' and second['action'] in one_hand)
                 or (second['action'] in paired and second['action']!='hug' and first['action'] in one_hand)))


def _independent_hold_and_head_touch(first, second):
    hold, touch = (first, second) if first.get('action') == 'hold' else (second, first)
    return (hold.get('action') == 'hold' and touch.get('action') == 'touch_head'
            and hold.get('ownership') in (None, 'keep') and isinstance(hold.get('target'), str)
            and {hold.get('hand'), touch.get('hand')} == {'left', 'right'})


def sample_track(plan, subject_id, time, *, gaze_observer=None):
    tracks = [t for t in plan['tracks'] if t.get('subject') == subject_id]
    primary = linked_root_sample(plan, subject_id, time)
    subject = next(s for s in plan['subjects'] if s['id']==subject_id)
    for channel in ('gesture', 'vocal'):
        channel_tracks = [t for t in tracks if t.get('channel')==channel or (
            channel=='gesture' and 'channel' not in t and t['action'] in ARM_ACTIONS+PROP_ACTIONS)]
        active = [t for t in channel_tracks if t['start'] <= time < t['end']]
        if channel=='gesture' and len(active)==2 and _independent_hold_and_head_touch(*active):
            hold=next(t for t in active if t['action']=='hold')
            primary['parallelHold']={'target':hold['target'],'hand':hold['hand'],
                'phase':(time-hold['start'])/(hold['end']-hold['start'])}
            channel_tracks=[t for t in channel_tracks if t is not hold]
            active=[t for t in active if t is not hold]
        bimanual = channel == 'gesture' and len(active) == 2 and bimanual_hold_pair(*active)
        if bimanual:
            active.sort(key=lambda track: track['hand'] != 'right')
        parallel_holds = bimanual or (
            channel == 'gesture' and len(active) == 2 and independent_hold_pair(*active))
        if channel=='gesture' and len(active)==2 and independent_gesture_pair(*active) and not parallel_holds:
            paired=next(t for t in active if t['action'] in (*PAIR_ACTIONS,'handshake'))
            channel_tracks=[t for t in channel_tracks if t is not paired]
            active=[t for t in active if t is not paired]
        if channel_tracks and time >= channel_tracks[0]['start']:
            sample = _sample_single_track({**plan, 'tracks': channel_tracks}, subject_id, time)
            last = active[0] if active else next(t for t in reversed(channel_tracks) if t['start'] <= time)
            persistent = (channel == 'gesture' and sample['action'] in _ARM_HELD
                          and last.get('ownership') != 'release')
            release_endpoint = (channel == 'gesture' and not active and last.get('ownership') == 'release'
                                and (last.get('releaseTarget') or last.get('releasePosition'))
                                and last['end'] <= time < last['end'] + 1/24 - 1e-8)
            if not active and not persistent and not release_endpoint:
                continue
            primary[channel + '_action'] = sample['action']
            primary[channel + '_phase'] = sample['phase']
            primary[channel + '_seconds'] = sample['seconds']
            if channel == 'gesture':
                primary['gesture_target'] = sample['target']
                current=last
                if current.get('bowAngle') is not None:
                    primary['bowAngle'] = current['bowAngle']
                primary['gesture_hand']=current.get('hand') or 'right'
                primary['gesture_hand_specified']=current.get('hand')
                primary['handPosition']=current.get('handPosition')
                primary['interactionTarget']=current.get('interactionTarget')
                primary['gesture_motion']=current.get('motion')
                primary['gesture_yaw']=current['yaw']
                primary['sourceBeat']=current.get('sourceBeat')
                primary['gesture_start']=current['start']
                if current.get('pickupSupport'):
                    primary['pickupSupport']=current['pickupSupport']
                primary['gesture_duration']=current['end']-current['start']
                if not active:
                    primary['gesture_seconds']=primary['gesture_duration']
                primary['ownership']=current.get('ownership')
                primary['releaseTarget']=current.get('releaseTarget')
                primary['releasePosition']=current.get('releasePosition')
                if parallel_holds:
                    second=active[1]
                    primary['parallelHold']={'target':second['target'],'hand':second['hand'],
                        'phase':(time-second['start'])/(second['end']-second['start'])}
                previous=[t for t in channel_tracks if t['end']<=current['start']]
                lowering=current['action']=='lower_arms'
                if previous and (lowering or active and sample['seconds']<.15
                                 and not current.get('target') and not previous[-1].get('target')):
                    prior=previous[-1]
                    if abs(prior['end']-current['start'])<1e-6 or prior['action'] in _ARM_HELD:
                        primary['gesture_from']={'action':prior['action'],'hand':prior.get('hand'),
                            'duration':prior['end']-prior['start']}
                        u=sample['phase'] if lowering else min(1.,sample['seconds']/min(.15,primary['gesture_duration']/3))
                        primary['gesture_blend']=u*u*(3-2*u)
    front = scene_stage_front_actor(plan, subject, tracks, time)
    if front:
        primary['yaw'] = 0.
    primary.update(scene_sample_gaze(plan, subject, tracks, time, primary, gaze_observer))
    if front and gaze_observer and 'headYaw' not in primary and primary.get('gesture_action') != 'bow':
        if points := gaze_observer(subject_id, 'camera', time):
            origin, target = points
            primary.update(headYaw=0., headWorldAim=scene_gaze_angles(
                [b-a for a,b in zip(origin,target)]), gazeTarget='camera', gazeObservedAt=time, gazeActive=True)
    primary.update(scene_sample_expression(tracks,time))
    return primary


def scene_stage_front_actor(plan, actor, tracks, time):
    if actor['kind'] != 'human' or not plan.get('scenes'):
        return False
    camera = plan['scenes'][execution_shot_index(plan, time)]['camera']
    if not (camera.get('directionPolicy', {}).get('stageFront') and actor['id'] in camera['focus']):
        return False
    initial = actor.get('initialState') or {}
    if initial.get('facingPart') == 'body' and initial.get('facingTarget') not in (None, 'camera'):
        return False
    if initial.get('posture') in ('sitting', 'lying', 'prone') and initial.get('supportTarget'):
        return False
    return not any(
        track['start'] <= time < track['end']
        and (track.get('channel') == 'movement' and track['action'] not in ('idle', 'stand')
             or track['action'] in PAIR_ACTIONS + ('handshake',)
             or track.get('bodyPart') == 'body' and track.get('target') not in (None, 'camera'))
        for track in tracks
    )


HEAD_ACTIONS = ('listen','look_forward','head_down','head_up','nod','shake_head',
                       'head_tilt','avert_gaze','look_around')


def scene_is_head_only(track):
    return (track.get('channel')=='gaze' or track['action'] in HEAD_ACTIONS
            or track.get('bodyPart')=='head' and track['action']=='turn')


def scene_is_gaze(track):
    return (scene_is_head_only(track) or track['action'] in ('read_book','use_phone','zoom_phone','show_phone','selfie') and track.get('target') or track.get('tracking') in ('once','continuous') and track.get('target') is not None
        and track['action']!='turn')


def scene_gaze_angles(direction):
    dx,dy,dz=direction
    return (_scene_math.degrees(_scene_math.atan2(-dx,dy)),
            _scene_math.degrees(_scene_math.atan2(dz,_scene_math.hypot(dx,dy))))


def scene_neck_limits(yaw,pitch,roll):
    return tuple(max(-limit,min(limit,value)) for value,limit in zip((yaw,pitch,roll),(85.,60.,40.)))


def _scene_estimated_look(plan, actor, target, time):
    source=linked_root_sample(plan,actor['id'],time)
    origin=source['position'][:]
    origin[2]+=(1.76-human_pose(source)['crouch'])*actor.get('size',[1,1,1])[2]
    subject=next(o for o in plan['subjects'] if o['id']==target)
    point=_scene_target_position(plan,target,time)
    if subject['kind']=='human':
        state=linked_root_sample(plan,target,time)
        height=1.76-human_pose(state)['crouch']
    else:
        height=.65 if subject['kind'] in ('bird','quadruped') else .5
    return origin,[*point[:2],point[2]+height*subject.get('size',[1,1,1])[2]]


def scene_sample_gaze(plan, actor, tracks, time, current, observe=None):
    """Evaluate authored head motion independently of locomotion and vocal tracks."""
    initial=actor.get('initialState') or {}
    primary=[t for t in tracks if scene_is_head_only(t)]
    gaze=[t for t in tracks if t['start']<=time and scene_is_gaze(t)
          and (scene_is_head_only(t) or not any((row['start'],row['end'])==(t['start'],t['end'])
                                               for row in primary))]
    if initial.get('facingPart')=='head' and initial.get('facingTarget'):
        gaze.insert(0, {'action':'turn','start':0,'end':0,'target':initial['facingTarget'],
                        'tracking':'once','bodyPart':'head','yaw':actor['yaw']})
    if not gaze:
        return {}
    prior=(0.,0.,0.)
    world=False
    metadata={}
    body={}
    for track in gaze:
        start=track['start']; end=track['end']
        elapsed=max(0.,min(time,end)-start)
        duration=end-start
        moving=track.get('tracking')=='continuous' or track['action'] in ('read_book','use_phone','zoom_phone','show_phone','selfie','listen') and track.get('tracking') is None
        observed=min(time,end) if moving else start
        active_body=track.get('bodyPart')=='body' and track['action'] not in HEAD_ACTIONS
        command=track['action'];target=track.get('target')
        start_yaw=linked_root_sample(plan,actor['id'],start)['yaw']
        angle=track.get('headAngle')
        before_world=(prior[0]+(0 if world else start_yaw),*prior[1:])
        missing=False
        aim=None
        targeted_look = command == 'look_forward' and target is not None
        if target and (targeted_look or command not in HEAD_ACTIONS or command in ('avert_gaze','listen')):
            pair=observe(actor['id'],target,observed) if observe else None
            if observe is None and target!='camera':
                pair=_scene_estimated_look(plan,actor,target,observed)
            if pair:
                vector=[b-a for a,b in zip(*pair)]
                if _scene_math.hypot(*vector)>1e-8:
                    aim=scene_gaze_angles(vector)
            missing=aim is None
        if active_body:
            desired=aim[0] if aim else track['yaw']
            span=min(.35,duration) if moving else duration
            u=1. if span<=0 else min(1.,elapsed/span)
            body={'yaw':start_yaw+((desired-start_yaw+180)%360-180)*u*u*(3-2*u),
                  'bodyTracking':True}
            continue

        u=1. if duration<=0 else min(1.,elapsed/(min(.35,duration) if moving else duration))
        eased=u*u*(3-2*u)
        if command in ('nod','shake_head','look_around'):
            # Expressions are offsets; the previous fixation resumes after their interval.
            progress=1. if duration<=0 else elapsed/duration
            repetitions=max(1,min(6,round(duration/.75)))
            cycle=2*_scene_math.pi*repetitions*progress
            if command=='nod':
                delta=(0.,-min(35.,abs(angle) if angle is not None else 23.)*(1-_scene_math.cos(cycle))/2,0.)
            elif command=='shake_head':
                delta=(min(40.,abs(angle) if angle is not None else 29.)*
                       _scene_math.sin(cycle)*_scene_math.sin(_scene_math.pi*progress),0.,0.)
            else:
                stops=(0,-38,-38,42,42,-22,0)
                step=min(len(stops)-2,int(progress*(len(stops)-1)))
                blend=progress*(len(stops)-1)-step
                turn=stops[step]+(stops[step+1]-stops[step])*blend*blend*(3-2*blend)
                delta=(turn,5*_scene_math.sin(2*_scene_math.pi*progress),0.)
            if time<end:
                prior=tuple(a+b for a,b in zip(prior,delta))
                metadata={'headMotion':command}
            elif not metadata:
                metadata={'headMotion':'look_forward'}
            continue

        world=targeted_look or command not in HEAD_ACTIONS or command=='listen'
        if world:
            goal=(*aim,0.) if aim else (track['yaw'],0.,0.)
            if command=='listen' and aim and 0<elapsed<duration:
                cycle=2*_scene_math.pi*elapsed/duration
                goal=(goal[0],goal[1]-2*(1-_scene_math.cos(cycle)),0.)
            before=before_world
        else:
            before=((before_world[0]-start_yaw+180)%360-180,*before_world[1:])
            amount=abs(angle) if angle is not None else 30.
            if command=='head_down':
                goal=(before[0],-amount,0.)
            elif command=='head_up':
                goal=(before[0],amount,0.)
            elif command=='head_tilt':
                goal=(before[0],before[1],angle if angle is not None else 24.)
            elif command=='avert_gaze':
                reference=(aim[0]-start_yaw+180)%360-180 if aim else before[0]
                side=1 if (angle is not None and angle>=0 or angle is None and reference<=0) else -1
                goal=(reference+side*(abs(angle) if angle is not None else 42.),-16.,0.)
            else:
                goal=(0.,0.,0.)
        yaw=before[0]+((goal[0]-before[0]+180)%360-180)*eased
        prior=(yaw,*[a+(b-a)*eased for a,b in zip(before[1:],goal[1:])])
        metadata={'headMotion':command,
                  'gazeTarget':target if world else None,'tracking':('continuous' if moving else track.get('tracking')) if world else None}
        if missing:
            metadata['headUnverified']=True
        settled=min(.35,duration) if moving else max(0.,duration-1/24)
        if world and aim and target and elapsed>=settled-1e-6:
            metadata['gazeObservedAt']=observed
            metadata['gazeActive']=time<=end

    if not metadata:
        return body
    yaw=(prior[0]-(body.get('yaw',current['yaw']) if world else 0)+180)%360-180
    angles=(yaw,*prior[1:])
    clamped=scene_neck_limits(*angles)
    result={**body,**metadata,'headYaw':clamped[0],'headPitch':clamped[1],'headRoll':clamped[2],
            'headApproximate':any(abs(a-b)>1e-6 for a,b in zip(angles,clamped))}
    if world and (metadata.get('gazeTarget') or metadata.get('headMotion')!='turn'):
        result['headWorldAim']=list(prior[:2])
    return result


def action_target(sample):
    # An empty gesture target is intentional; do not inherit the posture target.
    if sample.get('gesture_action') is not None:
        return sample.get('gesture_target')
    return sample.get('target')


_SHOT_BOUNDARY_EPSILON = 1e-6


def execution_shot_index(plan, time):
    """Use the same actual frame time for camera keys and measurement labels."""
    return next((i for i, shot in enumerate(plan['scenes']) if time < shot['end'] - _SHOT_BOUNDARY_EPSILON),
                len(plan['scenes']) - 1)


def camera_lock_intervals(plan,index):
    """A leading cut establishes a locked shot; continuous cards retain its fit."""
    scenes=plan['scenes']
    def signature(i):
        value={k:v for k,v in scenes[i]['camera'].items() if k!='transition'}
        if value.get('directionPolicy',{}).get('reference')!='subject':
            value['focus']=sorted(value.get('focus',[]))
        if 'directionPolicy' in value:
            value['directionPolicy'] = {k:v for k,v in value['directionPolicy'].items() if k != 'reframeAtStart'}
        return value
    def continuous(i):
        camera = scenes[i]['camera']
        return camera.get('transition') != 'cut' and not camera.get('directionPolicy',{}).get('reframeAtStart')
    key=signature(index);first=last=index
    while first>0 and continuous(first) and signature(first-1)==key:
        first-=1
    while last+1<len(scenes) and continuous(last+1) and signature(last+1)==key:
        last+=1
    return list(range(first,last+1))


def camera_lock_frames(plan, interval_indices, first_frame, last_frame):
    """Use exactly the frames keyed to this continuous camera setup."""
    scenes = plan['scenes']
    first_shot, last_shot = interval_indices[0], interval_indices[-1]

    def boundary(end):
        return _scene_math.ceil((end - _SHOT_BOUNDARY_EPSILON) * 24) + 1

    start = boundary(scenes[first_shot - 1]['end']) if first_shot else first_frame
    stop = boundary(scenes[last_shot]['end']) if last_shot < len(scenes) - 1 else last_frame + 1
    return range(max(first_frame, start), min(last_frame + 1, stop))


def scene_travel_heading(plan, subject, time, fallback):
    """Use the local path tangent without mixing in an adjacent shot's reversal."""
    track = next((row for row in plan['tracks'] if row['subject'] == subject
                  and row['action'] in ('walk', 'run', 'move')
                  and row['start'] <= time < row['end']), None)
    if track is None:
        return fallback
    before = linked_root_sample(plan, subject, max(track['start'], time - .12))['position']
    after = linked_root_sample(plan, subject, min(track['end'], time + .12))['position']
    if _scene_math.dist(before[:2], after[:2]) < 1e-5:
        return fallback
    return face_camera_yaw(before, after, fallback)


def execution_sample_frames(plan, first, last, fps=24):
    """Include camera/action boundaries, not only a few arbitrary fractions."""
    frames = {first, last}
    for row in [*plan.get('scenes', []), *plan.get('tracks', []),
                *(plan.get('executionLinks') or {}).get('contacts', []),
                *(row for row in (plan.get('executionLinks') or {}).get('requirements', ())
                  if row['kind'] in ('oral_pickup','ground_roll'))]:
        start, end = row['start'], row['end']
        # A rounded start may land before a fractional-frame boundary.
        # Include the first rendered frame inside the interval as evidence.
        inside = first + _scene_math.ceil(start * fps - 1e-9)
        frames.add(max(first, min(last, inside)))
        for time in (start, (start + end) / 2, end):
            frame = int(round(time * fps)) + first
            frames.update((max(first, min(last, frame)), max(first, min(last, frame - 1))))
    for track in plan.get('tracks', []):
        if track['action']=='speak':
            for time in (track['start'],track['end']):
                boundary=first+_scene_math.ceil(time*fps-1e-9)
                frames.update(max(first,min(last,f)) for f in (boundary-1,boundary,boundary+1))
        elif track['action']=='hold':
            start,end=track['start'],track['end']
            for time in (start+.25*(end-start),start+.75*(end-start),end):
                frame=first+_scene_math.ceil(time*fps-1e-9)-1
                frames.add(max(first,min(last,frame)))
    return sorted(frames)


def _scene_rotate_xy(vector, yaw):
    angle = _scene_math.radians(yaw)
    c, s = _scene_math.cos(angle), _scene_math.sin(angle)
    return [vector[0]*c-vector[1]*s, vector[0]*s+vector[1]*c, vector[2]]


def apply_locomotion_pose(plan, subject_id, time, sample, terrain_height=None, foot_anchor=None, terrain_gradient=0.):
    """Place steps in world space without changing the authored root trajectory."""
    action = sample['action']
    if action not in ('walk','run','turn','idle') or sample.get('parentId') or sample.get('bodyTracking'):
        return
    subject = next(s for s in plan['subjects'] if s['id'] == subject_id)
    if subject['kind']!='human' or sample.get('posture'):
        return
    sz = subject['size'][2]
    sole_offset=.08*sz*_scene_math.hypot(1.,terrain_gradient)
    if action=='idle':
        if not terrain_height:
            return
        _scene_place_idle_feet(sample, subject['size'], terrain_height, foot_anchor, sole_offset)
        return
    track = next((t for t in plan['tracks'] if t['subject'] == subject_id and t['action'] == action
                  and t['start'] <= time < t['end'] and t.get('channel') in (None, 'movement')), None)
    if track is None or track.get('faceCamera') or track.get('target') == 'camera':
        return
    _scene_place_travel_feet(plan, subject_id, time, sample, track, subject['size'],
                             terrain_height, foot_anchor, terrain_gradient, sole_offset)


def _scene_place_idle_feet(sample, size, terrain_height, foot_anchor, sole_offset):
    sx, sy, sz = size
    feet={}
    for side,sign in (('L',-1),('R',1)):
        offset=_scene_rotate_xy([sign*.13*sx,0,0],sample['yaw'])
        point=[a+b for a,b in zip(sample['position'],offset)]
        if foot_anchor:
            point[:2]=foot_anchor(point,.175*sz)
        point[2]=terrain_height(*point[:2])+sole_offset
        x,y,z=_scene_rotate_xy([a-b for a,b in zip(point,sample['position'])],-sample['yaw'])
        feet[side]=[x/sx,y/sy,z/sz]
    sample['locomotionFeet']=feet


def _scene_place_travel_feet(plan, subject_id, time, sample, track, size, terrain_height,
                             foot_anchor, terrain_gradient, sole_offset):
    sx, sy, sz = size
    action = sample['action']
    start, end = track['start'], track['end']
    duration = end - start
    initial = linked_root_sample(plan, subject_id, start)
    final = linked_root_sample(plan, subject_id, max(start, end - 1e-7))
    if initial.get('parentId') or final.get('parentId'):
        return
    mode = (track.get('motion') or {}).get('mode')
    stride = (.50 if action=='run' else .19 if mode=='sideways' else
              .23 if mode in ('slow','backward',*_TERRAIN_MODES) else .30) * min(sx,sy,sz)
    route = [initial['position'],*track.get('motionPath',[]),final['position']]
    distance = sum(_scene_math.dist(a[:2],b[:2]) for a,b in zip(route,route[1:]))
    turn = final['yaw'] - initial['yaw']
    if distance < .01 and abs(turn) < 1:
        return
    # Alternate complete pairs so both feet settle in the authored end stance.
    pairs = max(1, _scene_math.ceil(max(distance / stride, abs(turn) / 45) / 2))
    # Very short/fast actions cannot fit arbitrary steps at 24 fps.
    count = 2 * min(pairs, max(1, int(duration * 3)))
    progress = min(count - 1e-9, (time - start) * count / duration)
    step = int(progress)
    if mode=='sideways':
        travel=_scene_rotate_xy([b-a for a,b in zip(initial['position'],final['position'])],-initial['yaw'])
        lead='R' if travel[0]>0 else 'L'
    else:
        lead='R' if turn < -1 else 'L'
    other = 'L' if lead == 'R' else 'R'
    swing = lead if step % 2 == 0 else other
    swing_phase = min(1., max(0., (progress - step - .08) / .84))
    weight = swing_phase ** 2 * (3 - 2 * swing_phase)
    lift = _scene_math.sin(_scene_math.pi * swing_phase) ** 2

    def anchor(index, side):
        if index < 0:
            state = initial
        elif index >= count - 2:
            state = final
        else:
            state = linked_root_sample(plan, subject_id, start + duration * (index + 1.7) / count)
        lateral = (-.13 if side == 'L' else .13) * sx
        offset = _scene_rotate_xy([lateral, 0, .08 * sz], state['yaw'])
        point = [a+b for a,b in zip(state['position'],offset)]
        if terrain_height:
            if foot_anchor:
                point[:2]=foot_anchor(point,.175*sz)
            point[2]=terrain_height(*point[:2])+sole_offset
        return point, state['yaw']

    feet, yaws = {}, {}
    for side in (lead, other):
        if side == swing:
            before, angle = anchor(step - 2, side)
            after, next_angle = anchor(step, side)
            point = _scene_mix(before, after, weight)
            if terrain_height:
                surface=terrain_height(*point[:2])
                if foot_anchor and not terrain_gradient:
                    # A shoe can meet the riser before its centre reaches the next tread.
                    for direction in range(8):
                        angle=_scene_math.pi*direction/4
                        x=point[0]+.174*sz*_scene_math.cos(angle)
                        y=point[1]+.174*sz*_scene_math.sin(angle)
                        surface=max(surface,terrain_height(x,y))
                point[2]=max(point[2],surface+sole_offset)
            point[2] += (.18 if action=='run' else .16 if terrain_height else .08 if action=='turn' else .10)*sz*lift
            angle += ((next_angle - angle + 180) % 360 - 180) * weight
        else:
            point, angle = anchor(step - 1, side)
        if action=='run':
            flight = max(0., 1 - abs(progress-step-.89)/.21)
            point[2]+=.11*sz*flight
        delta = [a - b for a, b in zip(point, sample['position'])]
        xyz = _scene_rotate_xy(delta, -sample['yaw'])
        feet[side] = [xyz[0] / sx, xyz[1] / sy, xyz[2] / sz]
        yaws[side] = (angle - sample['yaw'] + 180) % 360 - 180
    if mode=='sideways':
        stance='R' if swing=='L' else 'L'
        boundary=feet[stance][0]+(-.10 if swing=='L' else .10)
        feet[swing][0]=(min if swing=='L' else max)(feet[swing][0],boundary)
    envelope = min(1., progress * 2, (count - progress) * 2)
    sample['locomotionFeet'] = feet
    sample['locomotionFootYaw'] = yaws
    lowering=(.035 if action=='turn' else .072)*envelope
    # Keep walk weight transfer subtle while the opposite foot is planted.
    lateral_weight_shift = .012 if action == 'walk' else .032
    shift = (lateral_weight_shift if swing == 'L' else -lateral_weight_shift) * lift
    if terrain_height:
        for side,(x,y,z) in feet.items():
            hip_x=shift+(.13 if side=='R' else -.13)
            reach_squared=.845**2-(x-hip_x)**2-y*y
            lowering=max(lowering,min(.26,.93-z-_scene_math.sqrt(max(0.,reach_squared))))
    sample['locomotionLowering']=lowering
    sample['locomotionShift']=shift
    sample['locomotionArmStep'] = (.25 if action=='run' else .16) * (1 if swing=='L' else -1) * lift
    sample['locomotionLean'] = (.16 if action=='run' else .10 if mode=='stairs_up' else
                                -.06 if mode=='stairs_down' else .06 if mode=='ramp' else 0.) * envelope


def held_prop_targets(plan, samples, links, time=None):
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
            if time is not None and 'pickupAt' in grip:
                u=max(0.,min(1.,(time-grip['pickupAt'])/.34))
                lift=.13*subjects[actor]['size'][2]*u*u*(3-2*u)
                offset[2]+=lift-grip.get('pickupLift',0.)
                grip['pickupLift']=lift
            proposals.append([a+b for a,b in zip(sample['position'], offset)])
            headings.append(sample['yaw']+grip['yawOffset'])
        if proposals:
            yaw = headings[0] + sum((h-headings[0]+180)%360-180 for h in headings)/len(headings)
            targets[prop] = {'position':[sum(p[i] for p in proposals)/len(proposals) for i in range(3)], 'yaw':yaw}
    return targets


def available_prop_hands(actor, prop, preferred, occupied, reserved):
    """Return eligible sides in preference order, preserving an authored side."""
    return tuple(side for side in ((preferred,) if preferred else ('right', 'left'))
                 if (actor, side) not in reserved and occupied.get((actor, side), prop) == prop)


def update_prop_grips(plan, samples, links, hands, contact_points, time, *, placement_ready=None,
                      transfer_ready=None, final_time=None):
    """Maintain confirmed ownership until a matching release or handover."""
    subjects = {s['id']:s for s in plan['subjects']}
    moving = {t['subject'] for t in plan['tracks'] if t['start'] <= time < t['end']
              and t['action'] in ('move','walk','run','fly','jump','fall','turn')
              and (t.get('motion') or {}).get('mode') != 'dribble'}
    active = {}
    for prop,link in links.items():
        if prop in moving:
            continue
        for actor,grip in link['holders'].items():
            hand=grip['hand']
            released=any(t['subject']==actor and t.get('target')==prop and t.get('ownership')=='release'
                and t.get('hand') in (None,hand)
                and grip.get('acquiredAt',0) <= (
                    t['end'] if t.get('releaseTarget') or t.get('releasePosition') else t['start']
                ) <= (final_time if final_time is not None and
                      (t.get('releaseTarget') or t.get('releasePosition')) else time)
                and (not (t.get('releaseTarget') or t.get('releasePosition'))
                     or placement_ready is None or (prop,actor) in placement_ready)
                for t in plan['tracks'])
            if not released:
                active.setdefault(prop,set()).add(actor)
    candidates={}
    occupied={(actor,grip['hand']):prop for prop,link in links.items()
              for actor,grip in link['holders'].items() if actor in active.get(prop,())}
    for actor, sample in samples.items():
        target = action_target(sample)
        if ((sample.get('gesture_action') or sample['action']) == 'hold' and sample.get('ownership')!='release' and subjects[actor]['kind']=='human'
                and target in subjects and subjects[target]['kind']=='prop' and target not in moving
                and not sample.get('pickupHandUnavailable')
                and (sample.get('gesture_start') is None
                     or time < sample['gesture_start'] + sample['gesture_duration'] - 1e-8)):
            if actor in links.get(target,{}).get('releasedHolders',[]) and sample.get('ownership')!='transfer':continue
            if sample.get('ownership')=='transfer' and not links.get(target,{}).get('holders'):continue
            active.setdefault(target, set()).add(actor)
            candidates[(target,actor)]=(sample.get('gesture_hand') or 'right',sample.get('ownership'))
        if parallel:=sample.get('parallelHold'):
            target,side=parallel['target'],parallel['hand']
            # A second hand on the same prop guides the pose. The primary
            # hand owns the prop and controls acquisition and release.
            if target != action_target(sample) and target not in moving and actor not in links.get(target,{}).get('releasedHolders',[]):
                active.setdefault(target,set()).add(actor)
                candidates[(target,actor)]=(side,None)
    for contact in plan.get('executionLinks',{}).get('contacts',[]):
        if contact['start'] <= time < contact['end']:
            target, actor = contact['target'], contact['subject']
            if target not in links and candidates.get((target,actor), (None,))[0] == contact['hand']:
                candidates.pop((target,actor))
                active[target].discard(actor)
    result = {}
    for prop, holders in active.items():
        previous = links.get(prop, {}).get('holders', {})
        released=set(links.get(prop,{}).get('releasedHolders',[]))
        confirmed = {actor:previous[actor] for actor in holders if actor in previous}
        for actor in sorted(holders-set(confirmed)):
            side,ownership=candidates[(prop,actor)]
            if occupied.get((actor,side),prop)!=prop:continue
            hand=hands.get((actor,side))
            if hand is None and side=='right':
                hand=hands.get(actor)
            contact=contact_points.get(prop)
            if ownership != 'transfer' and confirmed:
                continue
            if ownership=='transfer':
                if not set(confirmed)-{actor} or transfer_ready is not None and (prop,actor) not in transfer_ready:
                    continue
                if contact is not None and transfer_ready is not None:
                    offset=links[prop].get('contactOffset',[0,0,0])
                    contact=[a-b for a,b in zip(contact,offset)]
            if hand is None or contact is None or sum((a-b)**2 for a,b in zip(hand,contact)) > .08**2:
                continue
            sample = samples[actor]
            offset = [a-b for a,b in zip(samples[prop]['position'], sample['position'])]
            confirmed[actor] = {'offset':_scene_rotate_xy(offset, -sample['yaw']),
                'yawOffset':samples[prop]['yaw']-sample['yaw'], 'crouch':human_pose(sample)['crouch'],'hand':side,'acquiredAt':time}
            occupied[(actor,side)]=prop
            if ownership=='transfer':
                released.update(set(previous)-{actor});released.discard(actor)
                confirmed={actor:confirmed[actor]}
                break
        if confirmed:
            result[prop] = {'holders':confirmed, 'contactOffset':links.get(prop,{}).get('contactOffset',[0,0,0]),
                'releasedHolders':sorted(released),
                **({'initial':True} if links.get(prop,{}).get('initial') else {})}
    return result


def measured_contact_validation(plan, frames, pair_reports=(), grip_history=()):
    checks = []
    pairs={(row['subject'],row['target'],row['action'],row['start'],row['end']):row for row in pair_reports}
    for index, track in enumerate(plan['tracks']):
        key=tuple(track.get(field) for field in ('subject','target','action','start','end'))
        pair=pairs.get(key)
        if pair is None and key[2] in MUTUAL_PAIR_ACTIONS:
            pair=pairs.get((key[1],key[0],*key[2:]))
        if pair or track['action'] in PAIR_ACTIONS:
            status=pair['status'] if pair else 'unverified'
            checks.append({'track':index,'subject':key[0],'target':key[1],'kind':key[2],
                           'status':{'matched':'observed','mismatch':'missing'}.get(status,status)})
            continue
        if track['action'] not in ('hold', 'handshake') or not track.get('target'):
            continue
        observed = [contact for row in frames if track['start'] <= row['time'] < track['end']
                    for obj in row['subjects'] if obj['id']==track['subject']
                    for contact in obj.get('contacts', []) if contact['target']==track['target']
                    and (track.get('hand') is None or contact.get('hand') == track['hand'])]
        reached = sum(c['distance'] <= .08 for c in observed)
        status = 'observed' if reached else 'missing' if observed else 'unverified'
        if track.get('ownership') == 'transfer':
            receiver = track['subject']
            changed = any(event['prop'] == track['target'] and track['start'] <= event['time'] < track['end']
                          and event['before'] and receiver not in event['before'] and event['after'] == [receiver]
                          and all(event.get('contactDistances', {}).get(actor, float('inf')) <= .08
                                  for actor in (*event['before'], receiver))
                          for event in grip_history)
            status = 'observed' if changed else 'missing' if observed else 'unverified'
        checks.append({'track':index, 'subject':track['subject'], 'target':track['target'],
                       'measuredSamples':len(observed), 'contactSamples':reached,'status':status})
    for track in plan['tracks']:
        floor_goal = (track.get('releasePosition') if track.get('ownership') == 'release'
                      and not track.get('releaseTarget') else None)
        if not track.get('releaseTarget') and not floor_goal:continue
        until=min((t['start'] for t in plan['tracks'] if t['subject']==track['target']
            and t['start']>=track['end'] and t['action'] in ('move','walk','fly','fall')),default=float('inf'))
        closing = frames[-1]['time'] if frames else -1.
        terminal_release = (
            track['end'] > closing
            and any(event['prop'] == track['target'] and track['subject'] in event['before']
                    and not event['after'] and abs(event['time'] - closing) <= 1e-6
                    and event.get('placementReleaseTime') == track['end'] for event in grip_history)
        )
        first_time = closing if terminal_release else track['end']
        rows=[r for r in frames if first_time-1e-6<=r['time']<until]
        receivers = {}
        for later in plan['tracks']:
            if (later.get('action') == 'hold' and later.get('ownership') != 'release'
                    and later.get('target') == track['target'] and later['start'] >= track['end']):
                actor = later['subject']
                receivers[actor] = min(receivers.get(actor, float('inf')), later['start'])
        measured=0;matched=0
        # A supported prop must stay on the surface until a later hold is
        # confirmed by the measured grip, even when it has no prop motion track.
        contact_times = []
        observed_rows = 0
        for row in rows:
            objects={v['id']:v for v in row['subjects']}
            prop=objects.get(track['target'],{})
            if any(owner in prop.get('ownership', []) for owner in receivers
                   if receivers[owner] <= row['time']):
                break
            observed_rows += 1
            bounds=prop.get('worldBounds')
            if floor_goal:
                if not bounds:continue
                measured+=1
                center=[(a+b)/2 for a,b in zip(bounds['min'],bounds['max'])]
                if (prop.get('placedOn') == 'floor' and prop.get('ownership') == []
                        and abs(bounds['min'][2]-floor_goal[2])<=.06
                        and _scene_math.dist(center[:2], floor_goal[:2])<=.12):
                    matched+=1
                    contact_times.append(row['time'])
                continue
            surface=objects.get(track['releaseTarget'],{}).get('supportSurface')
            if not bounds or not surface:continue
            footprint=surface.get('footprint',[])
            if len(footprint)<3:continue
            point=[(a+b)/2 for a,b in zip(bounds['min'],bounds['max'])]
            crosses=[(b[0]-a[0])*(point[1]-a[1])-(b[1]-a[1])*(point[0]-a[0])
                for a,b in zip(footprint,footprint[1:]+footprint[:1])]
            inside=all(v>=-.01 for v in crosses) or all(v<=.01 for v in crosses)
            measured+=1
            if (inside and prop.get('placedOn') == track['releaseTarget'] and not prop.get('ownership')
                    and abs(bounds['min'][2]-surface['height'])<=.06):
                matched+=1
                contact_times.append(row['time'])
        checks.append({'kind':'release_support','subject':track['target'],'target':track.get('releaseTarget') or 'floor',
            'releaseTime':track['end'], 'contactTimes':contact_times,
            'measuredSamples':measured,'contactSamples':matched,
            'status':'unverified' if measured!=observed_rows or measured<(1 if terminal_release else 2)
            else 'observed' if matched==measured else 'missing'})
    for link in plan.get('executionLinks',{}).get('contacts',[]):
        required=[row for row in frames if link['start']<=row['time']<link['end']]
        values=[c['distance'] for row in required for obj in row['subjects'] if obj['id']==link['subject'] for c in obj.get('anchorContacts',[]) if c['target']==link['target'] and c['hand']==link['hand'] and c['anchor']==link['anchor']]
        checks.append({'subject':link['subject'],'target':link['target'],'hand':link['hand'],'measuredSamples':len(values),
            'status':'unverified' if not required or len(values)!=len(required) else 'observed' if max(values)<=link['tolerance'] else 'missing'})
    for requirement in plan.get('executionLinks',{}).get('requirements',[]):
        kind = requirement['kind']
        first, last = requirement['start'], requirement['end']
        actor, target = requirement['subject'], requirement['target']
        if kind == 'oral_pickup':
            contact = next((event for event in grip_history if event['prop']==target
                            and event.get('evidence')=='measured_muzzle_contact'
                            and event.get('after')==[actor] and first <= event['time'] < last
                            and event.get('contactDistances',{}).get(actor,float('inf')) <= .055),None)
            samples = [(row['time'], item.get('ownership')) for row in frames
                       if first <= row['time'] < last for item in row['subjects'] if item['id']==target]
            after = [owners for t,owners in samples if contact and t>=contact['time']]
            status = ('observed' if contact and after and all(owners==[actor] for owners in after)
                      else 'missing' if samples and (not contact or after) else 'unverified')
            checks.append({'kind':kind,'subject':actor,'target':target,'status':status,
                           'measuredSamples':len(samples),'contactAt':contact['time'] if contact else None})
        elif kind == 'ground_roll':
            samples = [(row['time'], item['worldPosition'], item['worldBounds']['min'][2]-row.get('groundHeight',0.), item.get('ownership'))
                       for row in frames if first-1e-6 <= row['time'] <= last+1/24+1e-6
                       for item in row['subjects'] if item['id']==actor and item.get('worldBounds')]
            covered = len(samples)>=2 and samples[0][0]-first <= .12 and last-samples[-1][0] <= .12
            distance = _scene_math.dist(samples[0][1][:2],samples[-1][1][:2]) if len(samples)>=2 else 0.
            ground = bool(samples) and all(not owners and abs(z)<.065 for _,_,z,owners in samples)
            status = ('observed' if ground and distance>=requirement['expectedDistance']-.12 else 'missing'
                      ) if covered else 'unverified'
            checks.append({'kind':kind,'subject':actor,'target':target,'status':status,
                           'measuredSamples':len(samples),'distance':distance})
        if requirement['kind'].startswith('unsupported_') and any(k in requirement['kind'] for k in ('contact','anchor','seat')):
            checks.append({'subject':requirement['subject'],'target':requirement['target'],'status':'unsupported','reason':requirement['kind']})
    return {'passed':all(c['status']=='observed' for c in checks), 'checks':checks,
            'status':'sampled' if checks else 'not_applicable', 'evidence':'evaluated_hand_to_target_distance'}


def _measure_spatial_path_position(check,t,actor,target,subjects,time,mode):
    if mode in ('path_follow','within_area','around_object') and target:
        obj=subjects[t['target']]
        local=_scene_rotate_xy([a-b for a,b in zip(actor['worldPosition'],target['worldPosition'])],-obj['yaw'])
        limits=obj['size']
        in_bounds=all(abs(local[i])<=limits[i]*.5+.08 for i in (0,1))
        outside=_scene_math.hypot(*local[:2])>=_scene_math.hypot(*limits[:2])*.5+.15
        check('spatial_path_position',time,'observed' if (outside if mode=='around_object' else in_bounds) else 'missing',
              subject=t['subject'],target=t['target'],mode=mode,localPosition=local[:2])


def _measure_spatial_path_progress(plan,frames,check):
    for t in plan['tracks']:
        mode=(t.get('motion') or {}).get('mode')
        if mode not in ('path_follow','within_area','around_object'):continue
        rows=[actor['worldPosition'] for frame in frames if t['start']<=frame['time']<t['end']
              for actor in frame['subjects'] if actor['id']==t['subject']]
        if len(rows)<2:
            check('spatial_path_progress',t['end'],'unverified',subject=t['subject'],mode=mode)
            continue
        distance=sum(_scene_math.dist(a[:2],b[:2]) for a,b in zip(rows,rows[1:]))
        end_error=_scene_math.dist(t['position'][:2],rows[-1][:2])
        direction=[t['position'][i]-rows[0][i] for i in (0,1)]
        length=_scene_math.hypot(*direction)
        advancement=sum((rows[-1][i]-rows[0][i])*direction[i] for i in (0,1))/max(.001,length)
        check('spatial_path_progress',t['end'],'observed' if distance>=.05 and advancement>.02 and end_error<=.15 else 'missing',
              subject=t['subject'],target=t['target'],mode=mode,distance=distance,forwardDistance=advancement,
              endpointError=end_error)


def validate_execution_continuity(plan,frames,*,grip_history=()):
    """Independent execution checks: no AI requirements needed to measure state."""
    checks=[];subjects={s['id']:s for s in plan['subjects']}
    if not frames and (plan.get('initialOwnership') or plan.get('executionConstraints',{}).get('distances') or any(
            t.get('tracking') or t.get('motion') for t in plan['tracks'])):
        return {'passed':False,'status':'unverified','checks':[],'issues':[{'reason':'execution_measurements_missing'}]}
    def check(kind,time,status,**facts):checks.append({'kind':kind,'time':time,'status':status,**facts})
    scenic = {row['sourceCard']:row for row in plan.get('spatialContext', {}).get('setGeometry', {}).get('camera', ())}
    for row in frames:
        time=row['time'];objects={s['id']:s for s in row['subjects']}
        shot_index=execution_shot_index(plan,time)
        scene=plan['scenes'][shot_index];shot=scene['camera']
        _,blend=camera_transition(shot_index,time-scene['start'],scene['end']-scene['start'],shot.get('transition','continuous'))
        policy=shot.get('directionPolicy') or {}
        environment = scenic.get(scene.get('sourceCard', shot_index))
        held = not environment or time-scene['start'] < (scene['end']-scene['start'])*environment['actorHold']
        for ident in shot['focus'] if held else ():
            if shot_index and blend<1 and ident not in plan['scenes'][shot_index-1]['camera']['focus']:
                continue  # Newly revealed subjects become mandatory at transition completion.
            actor=objects.get(ident)
            intentional=policy.get('allowOcclusion',False)
            if subjects[ident]['kind']=='human' and not intentional and (shot['framing'] in ('close','medium') or len(shot['focus'])>1):
                check('focus_head_visibility',time,'observed' if actor and actor.get('headVisible') is True else 'unverified' if not actor or actor.get('headVisible') is None else 'missing',subject=ident)
            stage_front = policy.get('stageFront') and scene_stage_front_actor(
                plan, subjects[ident], [t for t in plan['tracks'] if t['subject'] == ident], time)
            if (blend >= 1 and (stage_front or
                    (subjects[ident]['kind']=='human' and len(shot['focus'])==1 and
                     policy.get('reference')=='subject' and policy.get('view')=='front' and
                     policy.get('requireFacing', True)))):
                body_front=stage_front or policy.get('frontAnchor')=='body'
                angle=(actor or {}).get('bodyAngle' if body_front else 'faceAngle')
                limit=30 if body_front else 70
                check('body_direction' if body_front else 'face_direction',time,
                      'unverified' if angle is None else 'observed' if angle<=limit else 'missing',
                      subject=ident,angle=angle,maximumAngle=limit)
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
            # Once the original owner physically handed the prop over, a
            # recipient's later placement must not restore the opening grip.
            transferred = any(change['prop'] == link['prop'] and change['time'] <= time + 1e-6
                              and change.get('evidence') == 'measured_hand_contact'
                              and link['owner'] in change['before'] and change['after']
                              and link['owner'] not in change['after'] for change in grip_history)
            if released or transferred or prop.get('bodyAttachment')==link['owner']:continue
            hand=owner.get('joints',{}).get('L_Hand' if link['hand']=='left' else 'R_Hand')
            bounds=prop.get('worldBounds');center=[(a+b)/2 for a,b in zip(bounds['min'],bounds['max'])] if bounds else None
            error=_scene_math.dist(hand,center) if hand and center else None
            check('initial_ownership',time,'observed' if owned and error is not None and error<.08 else 'missing',
                  subject=link['prop'],owner=link['owner'],hand=link['hand'],distance=error)
        for t in plan['tracks']:
            if not t['start']<=time<t['end']:continue
            actor=objects.get(t['subject']);target=objects.get(t.get('target'))
            if not actor:continue
            if t.get('tracking')=='continuous' and time>=t['start']+min(.35,t['end']-t['start']):
                measured=actor.get('gazeMeasurement') or {}
                head_only=t.get('bodyPart')!='body' and scene_is_gaze(t) and t['action']!='avert_gaze'
                error=None
                if head_only and measured.get('target')==t.get('target'):
                    error=measured.get('errorDegrees')
                elif target:
                    desired=face_camera_yaw(actor['worldPosition'],target['worldPosition'],actor['worldYaw'])
                    yaw=actor.get('headWorldYaw') if head_only else actor['worldYaw']
                    if yaw is not None:
                        error=abs((yaw-desired+180)%360-180)
                if error is not None or head_only and t.get('target')=='camera':
                    check('continuous_facing',time,'unverified' if error is None else 'observed' if error<12 else 'missing',
                          subject=t['subject'],target=t['target'],angleError=error)
            crossing = (t.get('passage') or {}).get('boundary') == t.get('target')
            mode=(t.get('motion') or {}).get('mode')
            _measure_spatial_path_position(check,t,actor,target,subjects,time,mode)
            if (isinstance(t.get('motion'),dict) and t['motion'].get('reference')=='target' and target and not crossing
                    and mode not in ('path_follow','within_area','around_object')):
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
    _measure_spatial_path_progress(plan,frames,check)
    focus_checks = {}
    for sample in checks:
        if sample['kind'] == 'focus_head_visibility':
            focus_checks.setdefault(sample['subject'], []).append(sample)
    for samples in focus_checks.values():
        previous = None
        pending = []
        for sample in samples:
            if sample['status'] == 'missing':
                pending.append(sample)
            else:
                if (sample['status'] == 'observed' and previous is not None and pending
                        and sample['time'] - previous <= 3 / 24 + 1e-5):
                    for brief in pending:
                        brief['status'] = 'transient'
                previous = sample['time'] if sample['status'] == 'observed' else None
                pending = []
    issues=[c for c in checks if c['status'] not in ('observed', 'transient')]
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


_HEAD_HAND_OFFSETS={'touch_head':(.188,.025,.040),
                    'rest_chin':(.080,.111,-.176),'cover_face':(.086,.177,-.040)}


def scene_arm_uses_side(action,side,sample):
    selected='L' if sample.get('gesture_hand')=='left' else 'R'
    if action in ('raise_hand','wave','touch_head','rest_chin','point','reach','throw_arm'):
        return side==selected
    if action in ('hands_in_pockets','cover_face','hands_on_hips','gesture','lower_arms'):
        return not sample.get('gesture_hand_specified') or side==selected
    return True


def scene_arm_weight(action,sample,seconds,phase):
    duration=sample.get('gesture_duration')
    ramp=min(.20,duration*.25) if duration else None
    blend=min(1.,seconds/ramp) if ramp else min(1.,phase*3)
    if ramp and action in _ARM_REPEATING:
        blend=min(blend,max(0.,(duration-seconds)/ramp))
    return blend*blend*(3-2*blend)


def scene_arm_pose(action, side, rest, sample, crouch, seconds, phase):
    """Return a proxy palm and wrist pose in the actor's unbent local frame."""
    if not scene_arm_uses_side(action,side,sample):
        return rest,[0.,0.,0.]
    sign=-1 if side=='L' else 1
    weight=scene_arm_weight(action,sample,seconds,phase)
    wrist=[0.,0.,0.]
    if action in ('raise_hand','arms_up','wave','wave_both'):
        wave=_scene_math.sin(seconds*11+(.85 if side=='L' and action=='wave_both' else 0.)) if action in ('wave','wave_both') else 0.
        goal=[sign*(.38+.085*wave),.12,1.96]
        wrist=[-.10,sign*.6*wave,0.]
    elif action=='stretch':
        goal=[sign*(.45+.12*_scene_math.sin(phase*_scene_math.pi)),.12,1.99]
    elif action=='balance':
        sway=_scene_math.sin(seconds*3)
        goal=[sign*(.59+.09*sway),.13,1.37+.09*sign*sway]
    elif action=='wash_face':
        rub=_scene_math.sin(seconds*13)
        goal=[sign*(.098+.025*rub),.18,1.68+.07*rub]
    elif action=='throw_arm':
        swing=_scene_math.cos(phase*_scene_math.pi)
        goal=[sign*.32,-.33*swing,1.65+.28*_scene_math.sin(phase*_scene_math.pi)]
    elif action=='clap':
        pulse=max(0.,(_scene_math.sin(_scene_math.pi*2.5*seconds)**2-.12)/.88)
        goal=[sign*(.064+.21*pulse),.35,1.34]
    elif action=='clasp_hands':
        goal=[sign*.062,.32,1.27]
    elif action=='cross_arms':
        goal=[-sign*.15,.24,1.27+sign*.05]
    elif action=='hands_in_pockets':
        goal=[sign*.153,.15,.94]
        wrist=[.28,sign*.08,0.]
    elif action=='hands_on_hips':
        goal=[sign*.237,.025,.99]
        wrist=[0.,sign*.35,0.]
    elif action in _HEAD_HAND_OFFSETS:
        x,y,z=_HEAD_HAND_OFFSETS[action]
        goal=[sign*x,y,1.76+z]
    elif action=='gesture' and side in (sample.get('hybridHands') or {}):
        offset = sample['hybridHands'][side]
        return [coord + delta for coord, delta in zip(rest, offset)], wrist
    elif action=='gesture':
        beat=seconds*7+(0 if side=='R' else 1.2)
        motion=.5+.5*_scene_math.sin(beat)
        goal=[sign*(.26+.12*motion),.18+.22*motion,1.15+.22*motion]
        wrist=[.25*motion,sign*.32*_scene_math.cos(beat),0.]
    else:
        return rest,wrist
    goal[2]-=crouch
    return _scene_mix(rest,goal,weight),[v*weight for v in wrist]


def _scene_human_gait(action, u, seconds, treadmill):
    gait = _scene_math.sin(seconds * (13 if action == 'run' else 8)) if action in ('walk', 'run') else 0
    if treadmill:
        gait*=max(0.,_scene_math.sin(_scene_math.pi*u))**.3
    return gait


def _scene_jump_pose(action, u, crouch):
    jump = 0.
    if action=='jump':
        if .18<u<.82:
            flight=(u-.18)/.64
            jump=.45*4*flight*(1-flight)
        elif u<=.18:
            crouch+=.16*_scene_math.sin(_scene_math.pi*u/.18)
        elif u<1:
            crouch+=.18*_scene_math.sin(_scene_math.pi*(u-.82)/.18)
    return crouch, jump


def human_pose(sample):
    """Return connected joint targets in local metres; shoulders/hips never detach."""
    action, u, seconds = sample['action'], sample['phase'], sample['seconds']
    gait = _scene_human_gait(action, u, seconds, sample.get('treadmill'))
    previous = sample.get('posture')
    if action == 'sit_up':
        current = 'sit'
    elif action in ('lean', 'bend') and previous == 'sit':
        current = previous
    elif action in _HELD_POSTURES:
        current = action
    elif action in (
        'stand_up', 'move', 'walk', 'run', 'jump', 'fly'):
        current = sample.get('locomotionPosture')
    else:
        current = previous
    if action == 'sit' and previous != 'sit' and sample.get('seatHeight') == 0:
        u = max(u, min(1., seconds / .85))
    blend = u * u * (3 - 2 * u) if current != previous else 1.
    rising = action == 'stand_up' and previous in ('sit', 'crouch', 'kneel')
    if rising:
        # Bring the centre of mass towards the feet before extending the legs.
        extend = max(0., (u - .12) / .88)
        blend = extend * extend * (3 - 2 * extend)
    before, after = 1 - blend, blend
    prior_seat = sample.get('previousSeatHeight', 0. if sample.get('floorSeat') else .51)
    seat = sample.get('seatHeight', prior_seat)
    # Seat height measures the surface; the pelvis joint is above the mesh contact.
    prior_contact = 'previousSeatHeight' in sample or sample.get('floorSeat')
    seat_contact = 'seatHeight' in sample or prior_contact
    lowering = {'sit': max(0., .93 - seat - (.14 if seat_contact else 0.)),
                'crouch': .52, 'kneel': .45}
    prior_lowering = max(0., .93 - prior_seat - (.14 if prior_contact else 0.))
    crouch = before * (prior_lowering if previous == 'sit' else lowering.get(previous, 0.))
    crouch += after * lowering.get(current, 0.) + sample.get('locomotionLowering', 0.)
    crouch, jump = _scene_jump_pose(action, u, crouch)
    floor_sitting = before * (previous == 'sit' and prior_seat < .15) + after * (current == 'sit' and seat < .15)
    kneeling = before * (previous == 'kneel') + after * (current == 'kneel')
    seated = before * (previous == 'sit' and 'previousSeatHeight' in sample and prior_seat >= .15)
    seated += after * (current == 'sit' and 'seatHeight' in sample and seat >= .15)
    neutral = before * (previous is None) + after * (current is None)
    hip_back = -.16 * (before * (previous == 'crouch') + after * (current == 'crouch'))
    shift = sample.get('locomotionShift', .018 * neutral if action in (
        'idle', 'stand_up', 'sit', 'crouch', 'kneel') else 0.)
    arm_action = sample.get('gesture_action') or ('idle' if action == 'speak' else action)
    arm_u = sample.get('gesture_phase', u)
    arm_seconds = sample.get('gesture_seconds', seconds)
    bow_arc = max(0., _scene_math.sin(_scene_math.pi * arm_u)) if arm_action == 'bow' else 0.
    # A standing greeting uses a shallow bend; a bow from a kneeling pose
    # lowers the torso far enough to read as a distinct action from the front.
    bow = (_scene_math.radians(sample['bowAngle']) if 'bowAngle' in sample else .55 + .65 * kneeling) * bow_arc
    if arm_action == 'bow' and kneeling:
        crouch += .16 * kneeling * bow_arc
    angles = {'bend': .78, 'crouch': .26, 'lean': sample.get('leanAngle', 0.)}
    bow += before * angles.get(previous, 0.) + after * angles.get(current, 0.) + sample.get('locomotionLean',0.)
    if sample.get('seatBackrest'):
        bow -= .16 * floor_sitting
    if current == previous == 'sit' and action in ('lean', 'bend'):
        bow += angles[action] * u * u * (3 - 2 * u)
    if rising:
        bow += .32 * _scene_math.sin(_scene_math.pi * u ** .72)
    horizontal = {'lie_down': 1., 'lie_prone': -1., 'fall': 1.}
    fall = before * horizontal.get(previous, 0.) + after * horizontal.get(current, 0.)
    if action == 'fall':
        fall = min(1., u * 1.5)
    lying = current in ('lie_down', 'lie_prone') or previous in ('lie_down', 'lie_prone')
    pitch = fall * _scene_math.pi / 2
    # Lower the pelvis while rotating so the body arrives at the support plane.
    # Torso back and face front use different rig depths.
    depth = .16 if pitch >= 0 else .195
    lift = depth * _scene_math.sin(pitch) ** 2
    root_lift = lift if lying else .1 * fall
    joints = {}
    for side, sign in (('L', -1), ('R', 1)):
        step = sign * sample.get('locomotionArmStep', gait * (.27 if action == 'run' else .16))
        joints[side + '_Hip'] = [sign * .13 + shift, hip_back, .93 - crouch]
        joints[side + '_Foot'] = [sign * .13, step, .08 + max(0, step) * .6]
        if seated:
            joints[side + '_Foot'][1] += .38 * seated
        floor_pose = floor_sitting + kneeling
        if floor_pose:
            kneel_weight = kneeling / floor_pose
            knee = _scene_mix([sign * .38, .25, .15], [sign * .13, .08, .075], kneel_weight)
            floor_foot = _scene_mix([sign * .17, .44, .08], [sign * .13, -.45, .08], kneel_weight)
            joints[side + '_Knee'] = knee
            joints[side + '_Foot'] = _scene_mix(joints[side + '_Foot'], floor_foot, floor_pose)
        if sample.get('locomotionFeet') and not sample.get('treadmill'):
            joints[side + '_Foot'] = sample['locomotionFeet'][side]
        if side == 'R' and action in ('kick', 'stomp'):
            arc = max(0., _scene_math.sin(_scene_math.pi * u))
            joints[side + '_Foot'] = [sign * .13, .42 * arc if action == 'kick' else 0, .08 + (.25 if action == 'kick' else .22) * arc]
        elif side == 'L' and action in ('kick_left', 'stomp_left', 'step_side', 'step_back', 'foot_tap'):
            arc = max(0., _scene_math.sin(_scene_math.pi * u))
            x = sign * (.13 + (.22 * arc if action == 'step_side' else 0))
            y = (.42 * arc if action == 'kick_left' else -.28 * arc if action == 'step_back' else .12 * arc if action == 'foot_tap' else 0)
            height = .25 if action == 'kick_left' else .22 if action == 'stomp_left' else .10
            joints[side + '_Foot'] = [x, y, .08 + height * arc]
        elif action == 'press_pedal' and side.lower() == sample.get('pedalSide','right')[0]:
            pressure=max(0.,_scene_math.sin(_scene_math.pi*u))
            joints[side+'_Foot'][1]+=.14*pressure
            joints[side+'_Foot'][2]+=.065*pressure
        elif action == 'dance':
            sway = _scene_math.sin(seconds * 6 + (0 if side == 'R' else _scene_math.pi))
            joints[side + '_Foot'] = [sign * (.13 + .1 * max(0, sway)), .12 * sway, .08 + .08 * max(0, sway)]
        joints[side + '_Shoulder'] = [sign * .29, 0, 1.48 - crouch]
        hand = [sign * .32, -step * .6, .94 - crouch]
        if seated and arm_action in ('idle', 'sit', 'stand_up', 'look', 'turn'):
            # Follow the seated blend. Explicit gestures and occupied hands keep their own targets.
            lap = [sign * .19, .28, 1.02 - crouch]
            hand = _scene_mix(hand, lap, min(1., seated))
        lift = min(1, arm_u * 3)
        if arm_action == 'hand_heart':
            hand = [sign * (.32 - .28 * lift), .38 * lift, .94 + .48 * lift - crouch]
        elif arm_action == 'dance':
            hand = [sign * (.32 + .18 * (.5 + .5 * _scene_math.sin(arm_seconds * 6))), .12, 1.15 + .35 * _scene_math.sin(arm_seconds * 6 + sign) - crouch]
        elif arm_action in ('push', 'pull'):
            arc = max(0., _scene_math.sin(_scene_math.pi * arm_u))
            reach = .55 * arc if arm_action == 'push' else .55 * (1 - arc) * lift
            hand = [sign * .28, reach, .94 + .44 * lift - crouch]
        if arm_action in ('point','reach','hold') and side==('L' if sample.get('gesture_hand')=='left' else 'R'):
            hand = [sign*.29,lift*.48,.94+lift*.45-crouch]
        if side == 'R':
            if arm_action == 'slap':
                swing = max(0, min(1, (arm_u - .3) / .4))
                hand = [.55 - .9 * swing, .16 + .27 * _scene_math.sin(swing * _scene_math.pi), 1.48 - crouch]
            elif arm_action == 'salute':
                hand = [.32 - .10 * lift, .15 * lift, .94 + .85 * lift - crouch]
            elif arm_action == 'handshake':
                hand = [.32 - .03 * lift, .5 * lift, .94 + .25 * lift + .05 * lift * _scene_math.sin(arm_seconds * 8) - crouch]
        joints[side+'_Hand'], wrist=scene_arm_pose(arm_action,side,hand,sample,crouch,arm_seconds,arm_u)
        joints[side+'_Wrist']=wrist
    if sample.get('gesture_from'):
        prior=sample['gesture_from']
        old_pose=human_pose({**sample,'gesture_from':None,'gesture_action':prior['action'],
            'gesture_phase':1.,'gesture_seconds':prior['duration'],'gesture_duration':prior['duration'],
            'gesture_hand':prior['hand'] or 'right','gesture_hand_specified':prior['hand']})
        for side in ('L','R'):
            key=side+'_Hand'
            selected=sample.get('gesture_hand_specified')
            weight=0. if arm_action=='lower_arms' and selected and selected[0].upper()!=side else sample['gesture_blend']
            joints[key]=_scene_mix(old_pose['joints'][key],joints[key],weight)
            key=side+'_Wrist'
            joints[key]=_scene_mix(old_pose['joints'][key],joints[key],weight)
    if abs(bow) > 1e-8:
        for name in ('L_Shoulder','R_Shoulder','L_Hand','R_Hand'):
            x,y,z=joints[name];height=z-(.93-crouch)
            joints[name]=[x,y*_scene_math.cos(bow)+height*_scene_math.sin(bow),
                          .93-crouch+height*_scene_math.cos(bow)-y*_scene_math.sin(bow)]
    if hip_back:
        for name in ('L_Shoulder','R_Shoulder','L_Hand','R_Hand'):
            joints[name][1] += hip_back
    support_progress = after * (current in ('lie_down','lie_prone')) + before * (previous in ('lie_down','lie_prone'))
    return {'joints': joints, 'crouch': crouch,'pelvisShift':shift,'pelvisBack':hip_back,'legLength':.4255, 'bow':bow,
            'jump':jump,
            'fall':fall, 'pitch':pitch, 'rootLift':root_lift, 'kneeBlend':floor_sitting+kneeling,
            'supportProgress':support_progress}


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
    anchors, drift, lens_drift, pans, pan_errors = {}, {}, {}, {}, {}
    for sample in samples:
        if sample.get('transitioning') and 'lockGroup' not in sample:
            continue
        shot = sample.get('shot', 0)
        if sample.get('movement') in ('pan','tilt'):
            movement = sample['movement']
            if 'panTargetError' in sample:
                pan_errors[shot] = sample['panTargetError']
            position, target = sample['position'], sample['target']
            dx, dy = target[0] - position[0], target[1] - position[1]
            if _scene_math.hypot(dx, dy) > 1e-6:
                angle = (_scene_math.atan2(dx,dy) if movement=='pan'
                         else _scene_math.atan2(target[2]-position[2],_scene_math.hypot(dx,dy)))
                pans.setdefault((shot,movement), []).append(_scene_math.degrees(angle))
            continue
        if sample.get('movement') != 'locked':
            continue
        anchor = anchors.setdefault(('lock', sample['lockGroup']) if 'lockGroup' in sample else shot, sample)
        keys=('relativePosition','relativeTarget') if sample.get('reference') and sample.get('reference')==anchor.get('reference') and all(k in sample and k in anchor for k in ('relativePosition','relativeTarget')) else ('position','target')
        displacement = max(sum((a-b)**2 for a,b in zip(sample[k], anchor[k])) ** .5 for k in keys)
        if displacement > .02:
            drift[shot] = max(drift.get(shot, 0), displacement)
        if 'lockGroup' in sample and all(type(row.get('lensMm')) in (int, float) for row in (sample, anchor)):
            change = abs(sample['lensMm'] - anchor['lensMm'])
            if change > .1:
                group = sample['lockGroup']
                lens_drift[group] = max(lens_drift.get(group, 0), change)
    issues.extend({'kind': 'locked_lens_drift', 'lockGroup': group, 'maximumLensChangeMm': change}
                  for group, change in lens_drift.items())
    issues.extend({'kind': 'locked_drift', 'shot': shot, 'distance': distance} for shot, distance in drift.items())
    for (shot,movement), headings in pans.items():
        if len(headings) < 2:
            continue
        travel = sum(abs((current - previous + 180) % 360 - 180)
                     for previous, current in zip(headings, headings[1:]))
        if travel < .25:
            issues.append({'kind': movement+'_motion_unobserved', 'shot': shot, 'degrees': round(travel, 3)})
    issues.extend({'kind': 'pan_target_unreached', 'shot': shot, 'degrees': round(error, 3)}
                  for shot, error in pan_errors.items() if error > 8)
    optical_shots = {}
    for sample in samples:
        if sample.get('movement') in ('zoom_in', 'zoom_out', 'push', 'pull') and sample.get('opticsEvidence'):
            optical_shots.setdefault((sample['shot'], sample['movement']), []).append(sample)
    optics = []
    for (shot, movement), frames in optical_shots.items():
        first, last = frames[0], frames[-1]
        travel = max(_scene_math.dist(first['position'], frame['position']) for frame in frames)
        lens_variation = max(abs(frame['lensMm'] - first['lensMm']) for frame in frames)
        lens_delta = last['lensMm'] - first['lensMm']
        initial_distance = _scene_math.dist(first['position'], first['target'])
        radial_change = _scene_math.dist(last['position'], first['target']) - initial_distance
        zoom = movement in ('zoom_in', 'zoom_out')
        if zoom:
            correct = travel <= .02 and lens_delta * (1 if movement == 'zoom_in' else -1) > .1
        else:
            correct = lens_variation <= .1 and radial_change * (-1 if movement == 'push' else 1) > .02
        finding = dict(shot=shot, movement=movement, status='matched' if correct else 'mismatch',
                       positionTravelMetres=travel, radialChangeMetres=radial_change,
                       startLensMm=first['lensMm'], endLensMm=last['lensMm'],
                       maximumLensChangeMm=lens_variation, evidence=first['opticsEvidence'])
        optics.append(finding)
        if not correct:
            issues.append({'kind': 'camera_technique_mismatch', **finding})
    return {'status': 'mismatch' if issues else ('matched' if samples else 'unknown'), 'issues': issues,
            'frames': len(samples), 'optics': optics}


def linked_root_sample(plan,subject_id,time,trail=()):
    if subject_id in trail:raise ValueError('attachment_cycle')
    subject=next(s for s in plan['subjects'] if s['id']==subject_id)
    tracks=[t for t in plan['tracks'] if t['subject']==subject_id and (t.get('channel') in ('movement','posture') or 'channel' not in t and not scene_is_head_only(t) and t['action'] not in ARM_ACTIONS+PROP_ACTIONS+EXPRESSION_ACTIONS)]
    attachments=[a for a in plan.get('executionLinks',{}).get('attachments',[]) if a['subject']==subject_id]
    links=_active_attachments(plan,subject_id,time)
    ended=[a for a in attachments if a not in links and a['end']<=time]
    release=None
    if ended:
        departed=max(ended,key=lambda a:a['end'])
        before=_scene_math.nextafter(departed['end'],float('-inf'))
        parent=linked_root_sample(plan,departed['parent'],before)
        point=[a+b for a,b in zip(parent['position'],_scene_rotate_xy(departed['offset'],parent['yaw']))]
        release=(departed['end'],point,parent['yaw']+departed['yawOffset'])
    result=_sample_single_track({**plan,'tracks':tracks,'_all_tracks':plan['tracks']},subject_id,time,release)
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
    links=_active_attachments(plan,subject_id,time)
    if links:
        return _scene_position_heading(plan,links[0]['parent'],time,(*trail,subject_id))+links[0]['yawOffset']
    tracks=[{**t,'target':None} for t in plan.get('_all_tracks',plan['tracks']) if t['subject']==subject_id and t.get('channel') not in ('gesture','vocal','gaze','expression') and not scene_is_head_only(t)]
    return _sample_single_track({**plan,'tracks':tracks},subject_id,time)['yaw']
