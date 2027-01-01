"""Resolve support and root-state transitions before animation and camera execution."""
from copy import deepcopy
import math
import re
from ..resources.scene_props import scene_terrain_height, scene_environment_type, scene_prop_key, CATALOG, scene_prop_parts, scene_support_bounds, scene_local_prop_parts, scene_seat_xy, scene_support_is_planar, scene_part_bounds
from .scene_contract import action_channel
from ..resources.scene_motion import _scene_rotate_xy, _TERRAIN_MODES, face_camera_yaw, sample_track, execution_sample_frames


def _source_flow_state(plan, scene, goal, source):
    """Choose an existing terminal state when the source specifies no coordinates."""
    from .scene_execution_audit import initial_direction_evidence, source_locomotion_events
    from .scene_execution_links import _mentions_entity
    from .scene_intent import source_scene_sections
    from .scene_relations import source_has_coordinates
    from ..resources.scene_motion import scene_is_gaze

    quote, actor, target = goal.get('sourceQuote'), goal['subject'], goal.get('target')
    position = goal.get('position')
    if not source or not quote or quote not in source or (position is not None and source_has_coordinates(quote, position, source)):
        return None
    card = scene.get('sourceCard', scene.get('sourceBeat', 0))
    cards = source_scene_sections(source) or [{'text': source}]
    if type(card) is not int or not 0 <= card < len(cards) or quote not in cards[card]['text']:
        return None
    objects = {row['id']: row for row in plan['subjects']}
    tracks = [row for row in plan['tracks'] if row['subject'] == actor and
              row['start'] < scene['end'] and row['end'] > scene['start']]
    ending = [row for row in tracks if row['end'] >= scene['end'] - .001]
    if target in objects and goal.get('offset') in (None, [0, 0, 0]):
        if (_mentions_entity(quote, objects[target]) and re.search(r'앉|착석|\b(?:sit\w*|seat\w*)\b', quote, re.I)
                and not re.search(r'않|금지|\b(?:not|never)\b', quote, re.I)
                and any(row['action'] == 'sit' and row.get('target') == target for row in ending)):
            return 'seat', target, None
    if (target in (None, 'camera') and goal.get('offset') in (None, [0, 0, 0])
            and re.search(r'서서|서\s*있|선\s*자세|직립|\bupright\b|\bstanding (?:pose|posture)\b', quote, re.I)
            and not re.search(r'않|금지|이동|다가|걸어|\b(?:not|walk\w*|move\w*)\b', quote, re.I)
            and (any(row['action'] == 'stand_up' for row in ending)
                 or (objects.get(actor, {}).get('initialState') or {}).get('posture') == 'standing'
                 and not any(row.get('channel') in ('movement', 'posture') and row['action'] != 'idle'
                             for row in tracks))):
        return 'upright', None, None
    if target == 'camera' and goal.get('offset') in (None, [0, 0, 0]):
        from .scene_intent import source_quote_match
        cues = initial_direction_evidence(source, cards, [dict(row, required=True) for row in objects.values()])
        if any(cue['kind'] == 'gaze' and cue['actor'] == actor and cue['target'] == 'camera'
               and (source_quote_match(quote, cue['sourceQuote']) or source_quote_match(cue['sourceQuote'], quote))
               for section in cues.get('sceneCues', ()) if section['card'] == card for cue in section['cues']):
            return 'gaze', 'camera', None
    if target or goal.get('offset') is not None:
        return None
    if re.search(r'바라|쳐다|응시|시선|\b(?:look|gaze)\w*\b', quote, re.I):
        cues = initial_direction_evidence(source, cards, [dict(row, required=True) for row in objects.values()]).get('sceneCues', ())
        gaze_targets = {cue['target'] for section in cues if section['card'] == card
                        for cue in section['cues'] if cue['kind'] == 'gaze' and cue['actor'] == actor
                        and quote in cue['sourceQuote']}
        compatible = {row.get('target') for row in ending if scene_is_gaze(row)} & gaze_targets
        if len(compatible) == 1:
            return 'gaze', next(iter(compatible)), None
    events = [event for event in source_locomotion_events(source, list(objects.values()))
              if event['sourceCard'] == card and event['subject'] == actor and not event.get('target')
              and quote in event['sourceQuote']]
    matching = [row for row in ending if not row.get('target') and
                (row.get('motion') or {}).get('reference') not in ('absolute', 'target')
                and any(row['action'] in event['acceptableActions'] for event in events)]
    if len(matching) == 1:
        return 'travel', None, matching[0]['start']
    return None


def resolve_scene_flow(design, *, source=None):
    """Connect source-backed endpoint goals using existing root animation tracks.

    A camera cut is never a transform reset. Legacy scenes without flow goals
    remain untouched. Unsupported discontinuities and conflicts stay explicit.
    """
    from .scene_relations import source_has_coordinates
    result=deepcopy(design)
    report={'changes':deepcopy(design.get('flowResolution',{}).get('changes',[])), 'issues':[], 'aiCalls':0}
    objects={s['id']:s for s in result.get('subjects',[])}
    def issue(index,subject,reason):
        row={'scene':index,'subject':subject,'reason':reason}
        if row not in report['issues']:report['issues'].append(row)
    for index,scene in enumerate(result.get('scenes',[])):
        flow=scene.get('continuity') or {}
        flow_start=min((s['start'] for s in result.get('scenes',[])
                        if scene.get('sourceBeat') is not None and s.get('sourceBeat')==scene['sourceBeat']),default=scene['start'])
        if flow.get('mode','continue')!='continue':
            issue(index,None,'explicit_discontinuity_requires_scene_transition')
            continue
        goals={}; duplicate=set()
        retained=[]
        for goal in flow.get('endStates',[]):
            ident=goal.get('subject')
            transfer=next((t for t in result.get('tracks',[]) if t.get('target')==ident and t.get('ownership')=='transfer'
                and t['start']>=flow_start-1e-6 and t['end']<=scene['end']+1e-6),None)
            quote=goal.get('sourceQuote') or ''
            unsupported_coordinate=(source is not None and quote and quote in source and goal.get('target') is None
                and isinstance(goal.get('position'),list) and not source_has_coordinates(quote,goal['position'],source))
            motion=next((t for t in result.get('tracks',[]) if t['subject']==ident
                and t['action'] in ('walk','run','move') and (t.get('motion') or {}).get('reference')=='target'
                and t.get('target') in objects and (t.get('motion') or {}).get('evidence')==quote
                and t['start']>=flow_start-1e-6 and t['end']<=scene['end']+1e-6),None)
            received=next((t for t in result.get('tracks',[]) if t['subject']==ident
                and t.get('ownership')=='transfer' and t.get('target') in objects
                and t['start']>=flow_start-1e-6 and t['end']<=scene['end']+1e-6),None)
            moving=any(t['subject']==ident and t['action'] in ('walk','run','move','fly')
                and t['start']<scene['end'] and t['end']>flow_start for t in result.get('tracks',[]))
            if unsupported_coordinate and (motion or (received and not moving)):
                receipt={'scene':index,'subject':ident,'before':deepcopy(goal),'after':None,
                    'reason':'nonspatial_goal_uses_motion_track' if motion else 'nonspatial_goal_uses_ownership_track',
                    'motionTarget':motion['target'] if motion else None,
                    'owner':ident if received else None,'prop':received['target'] if received else None,
                    'validation':'existing_measured_target_motion' if motion else 'measured_ownership_transfer_not_world_coordinates'}
                if receipt not in report['changes']:report['changes'].append(receipt)
                continue
            if (source is not None and quote and quote in source and transfer and goal.get('target') is None
                    and isinstance(goal.get('position'),list) and not source_has_coordinates(quote,goal['position'],source)):
                receipt={'scene':index,'reason':'nonspatial_goal_uses_ownership_track','before':deepcopy(goal),'after':None,
                    'subject':ident,'owner':transfer['subject'],'validation':'measured_ownership_transfer_not_world_coordinates'}
                if receipt not in report['changes']:report['changes'].append(receipt)
                continue
            retained.append(goal)
            if ident in goals:duplicate.add(ident)
            goals[ident]=goal
        if 'endStates' in flow:flow['endStates']=retained
        resolved={}
        def endpoint(ident,trail=()):
            if ident in resolved:return resolved[ident]
            if ident not in objects:
                issue(index,ident,'unknown_flow_object');return None
            if ident in trail or ident in duplicate:
                issue(index,ident,'cyclic_flow_end_state' if ident in trail else 'duplicate_flow_end_state');return None
            goal=goals.get(ident)
            if not goal:return sample_track(result,ident,scene['end'])['position'][:]
            if not isinstance(goal.get('sourceQuote'),str) or not goal['sourceQuote'].strip():
                issue(index,ident,'flow_end_state_evidence_missing');return None
            target=goal.get('target');position=goal.get('position');offset=goal.get('offset')
            if _source_flow_state(result, scene, goal, source):
                resolved[ident]=sample_track(result,ident,scene['end'])['position'][:]
                return resolved[ident]
            if source is not None and not target and position is not None:
                if not source_has_coordinates(goal['sourceQuote'],position,source):
                    issue(index,ident,'flow_endpoint_coordinates_unconfirmed');return None
            if target and position is not None or target and offset is None or not target and offset is not None:
                issue(index,ident,'ambiguous_flow_endpoint');return None
            if target:
                anchor=endpoint(target,trail+(ident,))
                if anchor is None:return None
                position=[a+b for a,b in zip(anchor,offset)]
            if position is None:
                issue(index,ident,'flow_endpoint_unspecified');return None
            if (not isinstance(position,list) or len(position)!=3 or
                    any(type(v) not in (int,float) or not math.isfinite(v) for v in position)):
                issue(index,ident,'invalid_flow_endpoint');return None
            roots=[t for t in result['tracks'] if t['subject']==ident and t.get('channel') in ('movement','posture')
                   and t['start']>=flow_start-1e-6 and t['end']<=scene['end']+1e-6]
            current=sample_track(result,ident,scene['end'])['position']
            if math.dist(current,position)>.001:
                movable=[t for t in roots if t['action'] in ('walk','run','move','fly','idle')]
                blocked=(any(t['action'] not in ('walk','run','move','fly','idle') for t in roots)
                    or any(a.get('subject')==ident for a in result.get('executionLinks',{}).get('attachments',[]))
                    or any(a.get('prop')==ident for a in result.get('initialOwnership',[])))
                track=max(movable,key=lambda t:t['end']) if movable else None
                explicit=(track or {}).get('motion') or {}
                explicit_position=(source is None or source_has_coordinates(explicit.get('evidence'),track['position'],source)) if track else False
                if track and not track.get('flowOwned') and explicit.get('reference')=='absolute' and explicit.get('evidence') and explicit_position:
                    issue(index,ident,'explicit_destination_conflict');resolved[ident]=current[:];return current[:]
                start=sample_track(result,ident,flow_start)
                if blocked or track is None and start.get('posture') in ('sit','sitting','lie_down','lying_down','crouch','crouching','lie_prone','prone','kneel','kneeling','lean','bend','floor_sitting'):
                    issue(index,ident,'flow_requires_posture_or_attachment_resolution');return None
                if track is None:
                    if any(t['subject']==ident and t.get('channel') in ('movement','posture')
                           and t['start']<scene['end'] and t['end']>flow_start for t in result['tracks']):
                        issue(index,ident,'cross_scene_root_track_conflict');return None
                    kind=objects[ident]['kind']
                    track={'subject':ident,'action':'walk' if kind in ('human','quadruped') else 'fly' if kind=='bird' else 'move',
                        'start':flow_start,'end':scene['end'],'position':position[:],
                        'yaw':face_camera_yaw(start['position'],position,start['yaw']),
                        'target':None,'channel':'movement','sourceBeat':scene.get('sourceBeat',index),'flowOwned':True}
                    result['tracks'].append(track)
                    result['tracks'].sort(key=lambda t:(t['start'],t['end']))
                    reason='missing_root_travel_approximated_from_explicit_endpoint'
                else:
                    track.update(position=position[:],flowOwned=True)
                    if track['action']=='idle':track['action']='walk' if objects[ident]['kind']=='human' else 'move'
                    reason='flow_endpoint_connected'
                receipt={'scene':index,'subject':ident,'reason':reason,'position':position[:],
                    'field':'position','before':current[:], 'after':position[:]}
                if receipt not in report['changes']:report['changes'].append(receipt)
            resolved[ident]=position[:]
            return position[:]
        for ident in goals:endpoint(ident)
    if any(s.get('continuity') for s in result.get('scenes',[])):
        result['flowResolution']=report
    return result,report


_VISUAL_OUTCOME = re.compile(r'암전|페이드|표정|미소|\b(?:fade\w*|blackout|expression|smil\w*)\b', re.I)
_SPATIAL_OUTCOME = re.compile(
    r'이동|도착|향해|다가|들어|나가|멈|앉|눕|서\s*있|일어|걷|달려|뛰어|돌아|내려|올라|위치|좌표|'
    r'\b(?:move\w*|walk\w*|run\w*|arriv\w*|reach\w*|stop\w*|sit\w*|stand\w*|position|coordinates?)\b', re.I)


def _measure_source_flow_state(plan, scene, actor, semantic, frames):
    kind, target, start = semantic
    result = {'status':'unverified', 'basis':kind, 'target':target, 'reason':'terminal_state_not_measured'}
    window = [row for row in frames if scene['start'] <= row['time'] < scene['end']
              and scene['end'] - row['time'] <= 1/12 + 1e-6]
    if not window:
        return result
    frame = max(window, key=lambda row: row['time'])
    subjects = {row['id']:row for row in frame['subjects']}
    sample = subjects.get(actor, {})
    actual = sample.get('worldPosition')
    if not actual:
        return result
    error = math.dist(actual, sample_track(plan, actor, frame['time'])['position'])
    if kind == 'seat':
        from ..resources.scene_visibility_policy import _surface_contains

        contact = sample.get('postureContact')
        surface = subjects.get(target, {}).get('supportSurface') or {}
        if contact is None or not surface.get('footprint') or not isinstance(surface.get('height'), (int, float)):
            return result
        height_error = abs(contact[2] - surface['height'])
        state = sample.get('state') or {}
        seated = state.get('posture') == 'sit'
        if (not seated and state.get('action') == 'sit' and state.get('target') == target
                and state.get('phase', 0.) >= .95):
            # The final visible frame can still carry the in-flight posture label.
            sit_tracks = [track for track in plan['tracks'] if track['subject'] == actor
                          and track['action'] == 'sit' and track.get('target') == target
                          and track['start'] <= frame['time'] < track['end']]
            if len(sit_tracks) == 1:
                start = sit_tracks[0]['start']
                opening = min(frames, key=lambda row: abs(row['time'] - start))
                first = next((row for row in opening['subjects'] if row['id'] == actor), {})
                initial_pelvis = (first.get('joints') or {}).get('Pelvis')
                final_pelvis = (sample.get('joints') or {}).get('Pelvis')
                if initial_pelvis and final_pelvis and abs(opening['time'] - start) <= 1/24 + 1e-6:
                    drop = initial_pelvis[2] - final_pelvis[2]
                    result['pelvisDropMetres'] = drop
                    seated = drop >= .12
        matches = seated and error <= .08 and height_error <= .05 and _surface_contains(contact, surface['footprint'])
        result['supportHeightError'] = height_error
    elif kind == 'upright':
        joints = sample.get('joints') or {}
        head, pelvis = joints.get('Head'), joints.get('Pelvis')
        if not head or not pelvis:
            return result
        dx, dy, dz = (a-b for a,b in zip(head, pelvis))
        angle = math.degrees(math.atan2(math.hypot(dx, dy), dz))
        state = sample.get('state') or {}
        upright = state.get('posture') not in ('sit', 'sit_up', 'kneel', 'crouch', 'lie_down', 'lie_prone')
        if not upright and state.get('action') == 'stand_up' and state.get('phase', 0.) >= .95:
            feet = [joints.get('L_Foot'), joints.get('R_Foot')]
            # The pre-boundary sampler still labels the preceding posture.
            # Confirm extension from evaluated joints before accepting completion.
            upright = all(feet) and dz > 0 and all(pelvis[2] - foot[2] >= .85 * dz for foot in feet)
        matches = error <= .08 and angle <= 12 and upright
        result['inclinationDegrees'] = angle
    elif kind == 'gaze':
        from .scene_measurement_requirements import _measured_state

        angle = _measured_state('gaze', actor, target, sample, {})
        if angle is None:
            return result
        matches = error <= .08 and angle <= 12
        result['angleError'] = angle
    else:
        first = min(frames, key=lambda row: abs(row['time'] - start))
        origin = next((row.get('worldPosition') for row in first['subjects'] if row['id'] == actor), None)
        if origin is None or abs(first['time'] - start) > 1/12 + 1e-6:
            return result
        distance = math.dist(origin[:2], actual[:2])
        matches = error <= .08 and distance >= .15
        result['distanceMetres'] = distance
    return {**result, 'status':'matched' if matches else 'mismatch', 'time':frame['time'],
            'maximumError':error, 'reason':'measured_terminal_state' if matches else 'terminal_state_not_met'}


def validate_scene_flow_measurements(plan, runtime, *, source=None):
    """Use actual near-endpoint samples, never authored goal presence as success."""
    checks=[];issues=[]
    frames=runtime.get('screenComposition',{}).get('samples',[])
    for index,scene in enumerate(plan.get('scenes',[])):
        flow=scene.get('continuity') or {}
        if flow.get('mode')=='location_change':
            issues.append({'scene':index,'status':'unverified','reason':'location_activation_not_measured'})
        for goal in flow.get('endStates',[]):
            quote = goal.get('sourceQuote') or ''
            if (source and quote and quote in source and not goal.get('target')
                    and _VISUAL_OUTCOME.search(quote) and not _SPATIAL_OUTCOME.search(quote)):
                continue
            row={'scene':index,'subject':goal['subject'],'target':goal.get('target'),'status':'unverified'}
            unconfirmed=next((i for i in plan.get('flowResolution',{}).get('issues',[])
                              if i.get('scene')==index and i.get('subject')==goal['subject']
                              and i.get('reason')!='explicit_destination_conflict'),None)
            target, position, offset = goal.get('target'), goal.get('position'), goal.get('offset')
            ambiguous = (target and (position is not None or offset is None)
                         or not target and offset is not None)
            semantic = _source_flow_state(plan, scene, goal, source)
            if semantic and (not unconfirmed or unconfirmed['reason'] in
                             ('ambiguous_flow_endpoint', 'flow_endpoint_coordinates_unconfirmed')):
                row.update(_measure_source_flow_state(plan, scene, row['subject'], semantic, frames))
                checks.append(row)
                if row['status'] != 'matched':
                    issues.append(row)
                continue
            if unconfirmed or ambiguous:
                row['reason'] = unconfirmed['reason'] if unconfirmed else 'ambiguous_flow_endpoint'
                checks.append(row)
                issues.append(row)
                continue
            known={s['id'] for s in plan['subjects']}
            if goal['subject'] not in known or goal.get('target') and goal['target'] not in known:
                checks.append(row);issues.append(row);continue
            samples=[f for f in frames if scene['start']<=f['time']<=scene['end'] and scene['end']-f['time']<=1/12+1e-6]
            if samples and flow.get('mode','continue')=='continue':
                frame=max(samples,key=lambda f:f['time']);objects={s['id']:s for s in frame.get('subjects',[])}
                actual=objects.get(goal['subject'],{}).get('worldPosition')
                # Compare actual positions with the compiled path at the same
                # timestamp; separately check that the path reaches its goal.
                expected=sample_track(plan,goal['subject'],frame['time'])['position']
                target=goal.get('target')
                end=sample_track(plan,goal['subject'],scene['end'])['position']
                desired=goal.get('position')
                if target and target in {s['id'] for s in plan['subjects']}:
                    anchor=sample_track(plan,target,scene['end'])['position']
                    desired=[a+b for a,b in zip(anchor,offset)]
                valid=lambda point: isinstance(point,list) and len(point)==3 and all(type(v) in (int,float) and math.isfinite(v) for v in point)
                actual_target=objects.get(target,{}).get('worldPosition') if target else None
                if valid(actual) and desired is not None and (not target or valid(actual_target)):
                    error=max(math.dist(actual,expected),math.dist(end,desired))
                    if target:
                        expected_target=sample_track(plan,target,frame['time'])['position']
                        error=max(error,math.dist([a-b for a,b in zip(actual,actual_target)],
                                                 [a-b for a,b in zip(expected,expected_target)]))
                    row.update(status='matched' if error<=.08 else 'mismatch',time=frame['time'],maximumError=error)
            checks.append(row)
            if row['status']!='matched':issues.append(row)
    for unresolved in plan.get('flowResolution',{}).get('issues',[]):
        if (unresolved['reason'] in ('ambiguous_flow_endpoint', 'flow_endpoint_coordinates_unconfirmed')
                and any(row.get('scene') == unresolved['scene'] and row.get('subject') == unresolved['subject']
                        and row.get('basis') in ('seat','gaze','travel','upright') for row in checks)):
            continue
        if not any(all(row.get(key) == value for key, value in unresolved.items()) for row in issues):
            issues.append(dict(unresolved, status='unverified'))
    return {'passed':not issues,'status':'mismatch' if any(i.get('status')=='mismatch' for i in issues) else
            'unverified' if issues else 'sampled' if checks else 'not_applicable',
            'checks':checks,'issues':issues,'evidence':'evaluated_blender_flow_samples'}


def resolve_initial_states(design):
    """Resolve semantic facing only after layout/support correction, without a turn interval."""
    result = deepcopy(design)
    objects = {s['id']:s for s in result['subjects']}
    report = {'subjects':[], 'changes':[], 'warnings':[], 'aiCalls':0}
    for actor in result['subjects']:
        initial = actor.get('initialState')
        if not isinstance(initial, dict):
            continue
        target_id = initial.get('facingTarget')
        before = actor['yaw']
        row = {'subject':actor['id'], 'posture':initial.get('posture'),
               'facingTarget':target_id, 'position':actor['position'][:],
               'beforeYaw':before, 'afterYaw':before, 'status':'resolved'}
        if target_id is not None:
            target = objects.get(target_id)
            reason = ('invalid_facing_target' if target is None or target_id == actor['id'] else
                      'coincident_facing_target' if math.dist(actor['position'][:2],target['position'][:2]) < 1e-6 else None)
            if reason:
                row.update(status='unresolved', reason=reason)
                report['warnings'].append({'stage':'initial_state','subject':actor['id'],
                    'target':target_id,'reason':reason})
            else:
                if initial.get('facingPart')=='head':
                    row.update(facingPart='head',headYaw=face_camera_yaw(actor['position'],target['position'],before)-before)
                    report['subjects'].append(row)
                    continue
                actor['yaw'] = face_camera_yaw(actor['position'],target['position'],before)
                row.update(afterYaw=actor['yaw'],targetPosition=target['position'][:])
                # Inherited idle/movement headings must not rotate back to the AI placeholder.
                # A later authored turn or a different heading remains an explicit state change.
                for track in sorted((t for t in result['tracks'] if t['subject']==actor['id']),key=lambda t:t['start']):
                    if track.get('channel') in ('gesture','vocal','gaze','expression'):
                        continue
                    if track['action']=='turn':
                        # A source turn follows the corrected initial orientation.
                        # Target-facing turns derive their heading at runtime instead.
                        if (not track.get('target') and not track.get('motion')
                                and abs((track['yaw']-actor['yaw']+180)%360-180)<1e-6
                                and abs(abs((track['yaw']-before+180)%360-180)-180)<1e-6):
                            track['yaw'] += actor['yaw']-before
                        break
                    if abs(track['yaw']-before)>1e-6:
                        break
                    track['yaw'] = actor['yaw']
                if abs(actor['yaw']-before)>1e-6:
                    report['changes'].append({'subject':actor['id'],'field':'yaw','before':before,
                        'after':actor['yaw'],'target':target_id,'reason':'initial_facing_from_corrected_positions'})
        report['subjects'].append(row)
    return result, report


def normalize_support_relations(design, relations, request):
    objects = {s['id']: s for s in design['subjects']}
    supports, spatial, changes = [], [], []
    for original in relations:
        relation = deepcopy(original)
        target = objects.get(relation.get('target'), {})
        evidence = relation.get('evidence', '')
        parts = scene_prop_parts(target.get('label'))
        surface = next((key for key in ('stage', 'table') if parts == CATALOG[key][1]), None)
        aliases = CATALOG[surface][0] if surface else ()
        explicit_support = (surface and isinstance(evidence, str) and evidence and evidence in request and any(
            re.search(re.escape(alias) + r'(?:에서|\s*위(?:에|에서)?)', evidence, re.I)
            or re.search(r'\bon\s+(?:the\s+)?' + re.escape(alias) + r'\b', evidence, re.I)
            for alias in aliases))
        if relation.get('kind') == 'supported_by':
            subject = objects.get(relation.get('subject'), {})
            if (relation.get('scope') == 'initial' and subject.get('kind') == 'prop'
                    and target.get('kind') == 'human'
                    and any(o.get('prop') == subject['id'] and o.get('owner') == target['id']
                            and o.get('hand') in ('left', 'right') for o in design.get('initialOwnership', []))):
                changes.append({'before': deepcopy(original), 'after': None,
                                'reason': 'initial_support_provided_by_registered_hand'})
                continue
            def names_surface(obj):
                key = scene_prop_key(obj.get('label'))
                names = (*CATALOG[key][0], obj.get('label')) if key else (obj.get('label'),)
                return any(name and re.search(r'(?:' + re.escape(name) + r'\s*(?:위|상판|바닥)|'
                                                r'\bon\s+(?:top\s+of\s+)?(?:the\s+)?' + re.escape(name) + r'\b)',
                                                evidence, re.I) for name in names)
            # Shape alone cannot disambiguate two boxes. Require a unique
            # source-named supporting surface before reversing either pair.
            if (subject.get('kind') == 'prop' and scene_support_is_planar(subject)
                    and isinstance(evidence,str) and evidence and evidence in request
                    and names_surface(subject) and not names_surface(target)):
                relation['subject'], relation['target'] = relation['target'], relation['subject']
                changes.append({'before':deepcopy(original),'after':deepcopy(relation),
                                'reason':'source_confirmed_support_direction'})
            supports.append(relation)
        elif explicit_support and relation.get('kind') in ('in_front_of', 'behind'):
            relation.update(kind='supported_by', referenceFrame='world')
            supports.append(relation)
            changes.append({'before':deepcopy(original), 'after':deepcopy(relation),
                            'reason':'support_evidence_is_not_depth'})
        else:
            spatial.append(relation)
    return supports, spatial, changes


def support_graph_issues(supports):
    targets = {}
    for row in supports:
        targets.setdefault(row['subject'], set()).add(row['target'])
    issues = {subject:'multiple_support_targets' for subject, parents in targets.items() if len(parents)>1}
    for subject in targets:
        pending, visited = list(targets[subject]), set()
        while pending:
            parent = pending.pop()
            if parent == subject:
                issues[subject] = 'cyclic_support_relations'
                break
            if parent not in visited:
                visited.add(parent)
                pending.extend(targets.get(parent, ()))
    return issues


def validated_support_relations(design, supports, generated=()):
    from ..resources.scene_props import scene_environment_type
    objects={row['id']:row for row in design['subjects']}
    eligible, issues = [], []
    for relation in supports:
        target=objects.get(relation['target'],{})
        size=target.get('size')
        key=scene_prop_key(target.get('label'))
        known_surface=(scene_environment_type(target.get('label')) in ('floor','road','terrain','room')
                       or key in ('stage','table','counter','retail_shelf','fridge','cutting_board','podium',
                                  'chair','subway_seat','sofa','bench','bed','nightstand','sink','weight_rack'))
        irregular_size=(size and size[2]>2*min(size[:2]) and key not in ('retail_shelf','fridge','podium'))
        if (target.get('kind')!='prop' or not scene_support_is_planar(target)
                or (relation['target'] in generated and not known_surface) or irregular_size):
            issues.append({'stage':'support_geometry','subject':relation['subject'],'target':relation['target'],
                           'size':size,'reason':'support_axes_or_placeholder_geometry_unconfirmed'})
        else:
            eligible.append(relation)
    graph_issues=support_graph_issues(eligible)
    issues.extend({'stage':'support_geometry','subject':r['subject'],'target':r['target'],
                   'reason':graph_issues[r['subject']]} for r in eligible if r['subject'] in graph_issues)
    return [r for r in eligible if r['subject'] not in graph_issues],issues


def support_top(subject):
    top = scene_support_bounds(subject)[1][2]
    return subject['position'][2] + subject['size'][2] * top


def _support_contains(subject, position, *, bounds=None):
    angle=math.radians(-subject.get('yaw',0))
    dx,dy=position[0]-subject['position'][0],position[1]-subject['position'][1]
    x=(math.cos(angle)*dx-math.sin(angle)*dy)/subject['size'][0]
    y=(math.sin(angle)*dx+math.cos(angle)*dy)/subject['size'][1]
    low,high=bounds or scene_support_bounds(subject)
    return low[0]-.02<=x<=high[0]+.02 and low[1]-.02<=y<=high[1]+.02


def _lying_support_xy(support, actor, track):
    """Fit the length of the proxy to the support in its own coordinates."""
    reach = actor['size'][2]
    low, high = [list(v) for v in scene_support_bounds(support)]
    for shape, center, size, _ in scene_local_prop_parts(support):
        if shape != 'box' or center[2] + size[2]/2 <= high[2] + .09*reach/support['size'][2]:
            continue
        for axis in (0,1):
            if size[1-axis] < .6 * (high[1-axis] - low[1-axis]):
                continue
            begin, end = center[axis] - size[axis]/2, center[axis] + size[axis]/2
            if begin <= low[axis] + 1e-6 < end < high[axis]:
                low[axis] = end
            if end >= high[axis] - 1e-6 > begin > low[axis]:
                high[axis] = begin
    yaw = math.radians(support['yaw'])
    c, s = math.cos(yaw), math.sin(yaw)
    dx, dy = (a-b for a,b in zip(track['position'][:2],support['position'][:2]))
    xy = [c*dx+s*dy, -s*dx+c*dy]
    delta = math.radians(track['yaw']-support['yaw'])
    axis = [-math.sin(delta),math.cos(delta)]
    perp = [math.cos(delta),math.sin(delta)]
    sign = -1 if track['action'] == 'lie_down' else 1
    for dim in (0,1):
        head = sign * 1.94 * reach * axis[dim]
        foot = -sign * .02 * reach * axis[dim]
        width = .31 * reach * abs(perp[dim])
        lower = low[dim]*support['size'][dim] - min(head,foot) + width
        upper = high[dim]*support['size'][dim] - max(head,foot) - width
        if lower > upper + 1e-8:
            return None
        xy[dim] = max(lower,min(upper,xy[dim]))
    return [support['position'][0]+c*xy[0]-s*xy[1],support['position'][1]+s*xy[0]+c*xy[1]]


def _supported_prop_xy(support, prop, *, bounds=None):
    """Clamp the prop footprint into the local axes of its planar support."""
    angle = math.radians(support.get('yaw', 0))
    c, s = math.cos(angle), math.sin(angle)
    sx, sy = support['position'][:2]
    dx, dy = prop['position'][0] - sx, prop['position'][1] - sy
    local = [c * dx + s * dy, -s * dx + c * dy]
    relative = math.radians(prop.get('yaw', 0)) - angle
    rc, rs = math.cos(relative), math.sin(relative)
    prop_low, prop_high = scene_part_bounds(scene_local_prop_parts(prop))
    corners = [(x*rc-y*rs,x*rs+y*rc)
               for x in (prop_low[0]*prop['size'][0],prop_high[0]*prop['size'][0])
               for y in (prop_low[1]*prop['size'][1],prop_high[1]*prop['size'][1])]
    low, high = bounds or scene_support_bounds(support)
    for axis in range(2):
        start = low[axis] * support['size'][axis] - min(corner[axis] for corner in corners)
        end = high[axis] * support['size'][axis] - max(corner[axis] for corner in corners)
        if start > end:
            return prop['position'][:2]
        local[axis] = max(start, min(end, local[axis]))
    x, y = local
    return [round(sx + c * x - s * y, 6), round(sy + s * x + c * y, 6)]


def validate_support_state(design,supports):
    objects={s['id']:s for s in design['subjects']};issues=[];checks=[]
    duration=max((s['end'] for s in design['scenes']),default=0)
    frames=execution_sample_frames(design,1,max(1,round(duration*24)))
    for relation in supports:
        actor=objects.get(relation.get('subject'));target=objects.get(relation.get('target'))
        if not actor or not target:continue
        for frame in frames:
            time=(frame-1)/24
            if relation.get('scope')=='initial' and frame!=1:continue
            state=sample_track(design,actor['id'],time)
            if state['action'] in ('jump','fly','fall','lie_down','lie_prone') or state.get('posture') in ('fall','lie_down','lie_prone'):continue
            seated=state['action']=='sit' or state.get('posture')=='sit'
            height=state['position'][2]
            delta=support_top(target)-height
            contact_can_reach=0<=delta<=.79*actor['size'][2] if seated else abs(delta)<=.06+1e-8
            reason=('outside_support_footprint' if not _support_contains(target,state['position']) else
                    'support_contact_height_mismatch' if not contact_can_reach else None)
            check={'subject':actor['id'],'target':target['id'],'time':time,'status':'mismatch' if reason else 'matched'}
            checks.append(check)
            if reason:issues.append({**check,'stage':'support_revalidation','reason':reason})
    return {'passed':not issues,'status':'sampled' if checks else 'not_applicable',
            'checks':checks,'issues':issues,'evidence':'execution_sampler','aiCalls':0}


def resolve_terrain_paths(design):
    """Keep body paths continuous and foot placement tied to the actual treads."""
    objects={s['id']:s for s in design['subjects']}
    warnings=[];changes=[]
    for track in design['tracks']:
        mode=(track.get('motion') or {}).get('mode')
        if mode not in _TERRAIN_MODES or track['action']!='walk':
            continue
        actor=objects[track['subject']]
        support=objects.get(track.get('target'))
        key='ramp' if mode=='ramp' else 'stairs'
        if (not support or scene_prop_key(support.get('label'))!=key
                or any(row['subject']==support['id'] and row['action']!='idle' for row in design['tracks'])):
            warnings.append({'subject':actor['id'],'reason':'terrain_support_unresolved'})
            continue
        origin=sample_track(design,actor['id'],track['start'])['position']
        end=track['position'][:]
        def local(point):
            return _scene_rotate_xy([a-b for a,b in zip(point,support['position'])],-support['yaw'])
        a,b=local(origin),local(end)
        dy=b[1]-a[1]
        if abs(dy)<.01 or mode=='stairs_up' and dy<0 or mode=='stairs_down' and dy>0:
            warnings.append({'subject':actor['id'],'reason':'terrain_travel_direction_unresolved'})
            continue
        sy=support['size'][1]
        heights=(-.49999,-.4,-.2,0,.2,.4,.49999) if key=='stairs' else (-.49999,0.,.49999)
        ratios=sorted((h*sy-a[1])/dy for h in heights if 1e-6<(h*sy-a[1])/dy<1-1e-6)
        points=[[origin[i]+(end[i]-origin[i])*u for i in range(3)] for u in ratios]
        if (not points or all(abs(local(point)[0])>support['size'][0]/2 for point in points)):
            warnings.append({'subject':actor['id'],'reason':'terrain_path_outside_support'})
            continue
        def surface(point):
            return [*point[:2],scene_terrain_height(support,*point[:2],point[2])]
        start_on_surface=surface(origin)
        if track['start']==0:
            actor['position']=start_on_surface
        elif abs(start_on_surface[2]-origin[2])>.035:
            warnings.append({'subject':actor['id'],'reason':'terrain_entry_height_discontinuity'})
        track['motionPath']=[surface(point) for point in points]
        track['position']=surface(end)
        changes.append({'subject':actor['id'],'start':track['start'],'target':support['id'],
                        'reason':'terrain_surface_path','waypoints':len(points)})
    return {'changes':changes,'warnings':warnings,'aiCalls':0}


def _seat_exit_destination(seat, actor, root, yaw, limits):
    if not _support_contains(seat, root) or abs((yaw-seat['yaw']+180)%360-180)>45:
        return None
    _, high = scene_support_bounds(seat)
    _, local_y, _ = _scene_rotate_xy([root[i]-seat['position'][i] for i in range(3)], -seat['yaw'])
    # The ankle anchor needs room for the heel behind it.
    distance = high[1]*seat['size'][1] + .15*actor['size'][1] - local_y
    maximum = limits.get('maxTranslation')
    if not 0 < distance <= .8*actor['size'][1] or (maximum is not None and distance>maximum):
        return None
    offset = _scene_rotate_xy([0,distance,0], seat['yaw'])
    return [root[i]+offset[i] for i in range(3)]


def resolve_scene_state(design, supports, *, source_sections=(), limits=None, floor_seat_fallback=()):
    result = deepcopy(design)
    limits = limits or {}
    objects = {s['id']:s for s in result['subjects']}
    changes, warnings, actors = [], [], {}
    from .scene_execution_links import _mentions_entity
    for card, section in enumerate(source_sections):
        rises = [t for t in result['tracks'] if t.get('sourceCard')==card and t['action']=='stand_up']
        if len(rises)!=2 or rises[0]['start']!=rises[1]['start'] or rises[0]['subject']==rises[1]['subject']:
            continue
        ordered_rises = []
        for line in section['text'].splitlines():
            if not re.match(r'^\s*(?:[-*]\s*)?(?:행동|action)\s*[:：]',line,re.I):
                continue
            if re.search(r'동시에|함께|나란히|simultaneously|together|\d+(?:\.\d+)?\s*초',line,re.I):
                continue
            for clause in re.split(r'[.!?]',line):
                verb = re.search(r'일어나|일어선|\bstands?\s+up\b',clause,re.I)
                if not verb:
                    continue
                named = [t for t in rises if _mentions_entity(clause[:verb.start()],objects[t['subject']])]
                if len(named)==1:
                    ordered_rises.append((named[0],clause.strip()))
        if (len(ordered_rises)!=2 or ordered_rises[0][0] is ordered_rises[1][0]
                or not re.search(r'이후|뒤이어|이어서|이내|결국|\bthen\b|\bfinally\b',ordered_rises[1][1],re.I)):
            continue
        (first,_),(second,quote)=ordered_rises
        split=min(first['end'],first['start']+1)
        if not second['start']+.25 <= split <= second['end']-.25:
            continue
        first_before,second_before=deepcopy(first),deepcopy(second)
        first['end']=split
        second['start']=split
        if re.search(r'벌떡\s*일어나',quote):
            second['end']=min(second['end'],split+.7)
        for track,before in ((first,first_before),(second,second_before)):
            changes.append({'subject':track['subject'],'before':before,'after':deepcopy(track),
                            'reason':'source_ordered_rise','sourceQuote':quote})
    links = {}
    for relation in supports:
        a, b = relation.get('subject'), relation.get('target')
        if a not in objects or b not in objects or a == b:
            warnings.append({'reason':'invalid_support_reference', 'relation':deepcopy(relation)})
            continue
        links.setdefault(a, []).append(b)
    def change(row, position, subject, field, reason):
        before = row['position'][:]
        if before != position:
            row['position'] = position
            changes.append({'subject':subject, 'field':field,'before':before,'after':position[:],'reason':reason})
    dependency_links={key:value[:] for key,value in links.items()}
    for relation in (result.get('spatialContext') or {}).get('relations',[]):
        if relation.get('kind')=='supported_by' and relation.get('subject') in objects and relation.get('target') in objects:
            dependency_links.setdefault(relation['subject'],[])
            if relation['target'] not in dependency_links[relation['subject']]:
                dependency_links[relation['subject']].append(relation['target'])
    ordered=[];visited=set();stack=[];cyclic=set()
    def visit(ident):
        if ident in stack:
            cyclic.update(stack[stack.index(ident):]);return
        if ident in visited:return
        stack.append(ident)
        for target in dependency_links.get(ident,[]):visit(target)
        stack.pop();visited.add(ident);ordered.append(objects[ident])
    for ident in objects:visit(ident)
    for actor in ordered:
        ident = actor['id']
        if ident in cyclic:
            warnings.append({'subject':ident,'reason':'cyclic_support_relations'})
            actors[ident]={'status':'unresolved','transitions':[]}
            continue
        if actor['kind'] != 'human' and ident not in links:
            continue
        tracks = sorted((t for t in result['tracks'] if t['subject'] == ident),
                        key=lambda t:(t['start'],t.get('channel',action_channel(t['action'])) in ('gesture','vocal','gaze','expression')))
        targets = links.get(ident, [])
        support = objects[targets[0]] if len(targets)==1 else None
        if len(targets)>1:
            warnings.append({'subject':ident,'reason':'ambiguous_support'})
        if support and (support.get('kind')!='prop' or support.get('shape')!='box'
                        or any(t['subject']==support['id'] and t['position']!=support['position'] for t in result['tracks'])):
            warnings.append({'subject':ident,'support':support['id'],'reason':'unsupported_moving_or_nonplanar_support'})
            actors[ident]={'rootAnchor':'feet','supportId':support['id'],'status':'unresolved','transitions':[]}
            continue
        initial_seat = next((t for t in tracks if t['start']==0 and t['action']=='sit' and t.get('initialPosture')), None)
        if support and initial_seat and initial_seat.get('target') not in (None,support['id']):
            warnings.append({'subject':ident,'support':support['id'],'seatTarget':initial_seat['target'],
                             'reason':'initial_seat_support_conflict'})
            actors[ident]={'rootAnchor':'feet','supportId':support['id'],'status':'unresolved','transitions':[]}
            continue
        seated_initial=bool(initial_seat or (actor.get('initialState') or {}).get('posture')=='sitting')
        use_floor = (ident in floor_seat_fallback and not targets and initial_seat is None
                     and (actor.get('initialState') or {}).get('posture') in ('sitting', 'floor_sitting'))
        if use_floor:
            change(actor, [*actor['position'][:2], 0], ident, 'position', 'unsupported_seat_uses_floor')
            initial = actor['initialState']
            if initial['posture'] != 'floor_sitting':
                changes.append({'subject':ident,'field':'initialState.posture','before':initial['posture'],
                                'after':'floor_sitting','reason':'unsupported_seat_uses_floor'})
                initial['posture'] = 'floor_sitting'
            seated_initial = True
        surface= support_top(support) if support else None
        offset=.51*actor['size'][2] if seated_initial and scene_environment_type((support or {}).get('label')) != 'floor' else 0
        base = max(0,surface-offset) if support else 0 if initial_seat else actor['position'][2]
        state = {'rootAnchor':'feet', 'supportId':support['id'] if support else None,
                  'supportHeight':surface if support else base, 'status':'resolved' if support or base==0 else 'inherited',
                 'transitions':[]}
        actors[ident]=state
        if support:
            xy=scene_seat_xy(support,actor['position'],shared=sum(support['id'] in values for values in links.values())>1) if seated_initial and any(
                scene_prop_parts(support.get('label'))==CATALOG[k][1] for k in ('chair','bench','sofa','bed')) else actor['position'][:2]
            reason = 'initial_seat_alignment' if xy != actor['position'][:2] else 'support_surface_root'
            support_kind = scene_prop_key(support.get('label'))
            opening = source_sections[0]['text'] if source_sections else ''
            if (seated_initial and actor['kind'] == 'human'
                    and support_kind in ('chair', 'swivel_chair', 'bench', 'sofa', 'subway_seat')
                    and not re.search(r'옆으로\s*앉|거꾸로\s*앉|등받이를\s*향해|몸[^.!?]{0,12}(?:돌려|향해)|'
                                      r'\b(?:sit\w*\s+(?:sideways|backwards)|torso facing)\b', opening, re.I)):
                initial = actor.get('initialState') or {}
                # The seated lower body follows the support. Keep any
                # separately specified look target on the head.
                if initial.get('facingPart') == 'body' and initial.get('facingTarget'):
                    initial['facingPart'] = 'head'
                    changes.append({'subject': ident, 'field': 'initialState.facingPart',
                                    'before': 'body', 'after': 'head', 'reason': 'seated_facing_uses_head'})
                if actor['yaw'] != support['yaw']:
                    changes.append({'subject': ident, 'field': 'yaw', 'before': actor['yaw'],
                                    'after': support['yaw'], 'reason': 'initial_seated_body_faces_support_front'})
                    actor['yaw'] = support['yaw']
                if initial_seat and support_kind in ('chair', 'swivel_chair'):
                    low, high = scene_support_bounds(support)
                    # Leave room behind the pelvis while retaining contact
                    # inside the seat footprint and the same standing exit.
                    depth = (high[1] - low[1]) * support['size'][1]
                    offset = _scene_rotate_xy([0., min(.09 * actor['size'][1], depth * .20), 0.], support['yaw'])
                    xy = [axis + delta for axis, delta in zip(support['position'][:2], offset)]
                    if xy != actor['position'][:2]:
                        reason = 'initial_seat_backrest_clearance'
                for track in tracks:
                    if track['start'] == 0 and track['action'] == 'sit' and track.get('target') == support['id']:
                        track['yaw'] = support['yaw']
                        if track.get('initialPosture'):
                            change(track, [*xy, base], ident, 'track.position', 'initial_seat_backrest_clearance')
            if (actor['kind'] == 'prop' and not actor.get('geometryLocked')
                    and all(track['action'] == 'idle' for track in tracks)
                    and support_kind in ('table', 'bench')):
                xy = _supported_prop_xy(support, actor)
                reason = 'tabletop_prop_placement' if support_kind == 'table' else 'bench_surface_prop_placement'
            change(actor, [*xy, base], ident, 'position', reason)
        seated = seated_initial
        # An initial seat contact is not a permanent platform for standing.
        # Retain an explicit entire-scene support, and inherit the seat's own
        # support when it is on a raised floor instead of dropping to world zero.
        seat_only = bool(support and seated_initial and any(
            scene_prop_parts(support.get('label')) == CATALOG[k][1]
            for k in ('chair','bench','sofa','bed')) and all(
                r.get('scope','entire')=='initial' for r in supports
                if r.get('subject')==ident and r.get('target')==support['id']))
        root_position=actor['position'][:]
        root_yaw=actor['yaw']
        for t in tracks:
            action = t['action']
            released_seat = None
            if action=='idle':
                change(t,root_position[:],ident,'track.position','idle_inherits_root')
                t['yaw']=root_yaw
            elif action=='turn' and not t.get('motion'):
                change(t,root_position[:],ident,'track.position','turn_preserves_root')
            mode = 'grounded'
            if action in ('sit','sit_up'):
                seat=objects.get(t.get('target'))
                if seat and seat['kind']=='prop' and seat.get('shape')=='box' and not any(
                        x['subject']==seat['id'] and x['position']!=seat['position'] for x in result['tracks']):
                    support=seat
                    surface=support_top(seat)
                    seat_only=not any(
                        r.get('subject')==ident and r.get('target')==seat['id']
                        and r.get('scope','entire')!='initial' for r in supports)
                elif not t.get('target') and seat_only:
                    support = None
                    surface = None
                    base = 0
                    seat_only = False
                seated = True
                mode = 'seated'
            elif action in ('fly','fall','lie_down','lie_prone'):
                mode = 'airborne' if action=='fly' else 'special_posture'
                seated = False
                if action in ('lie_down','lie_prone') and t.get('target'):
                    bed = objects.get(t['target'])
                    if bed and bed['kind'] == 'prop' and bed.get('shape') == 'box':
                        xy = _lying_support_xy(bed,actor,t)
                        if xy is not None:
                            change(t,[*xy,t['position'][2]],ident,'track.position','lying_support_fit')
                        else:
                            warnings.append({'subject':ident,'support':bed['id'],'reason':'lying_support_fit_unresolved'})
            elif action == 'jump':
                mode = 'jump_from_support'
                seated = False
            elif action in ('walk','run','move','dance','stand_up','kneel','crouch'):
                seated = False
                if seat_only:
                    previous=support
                    released_seat = previous
                    parents=links.get(previous['id'],[])
                    support=objects[parents[0]] if len(parents)==1 else None
                    surface=support_top(support) if support else None
                    base=max(0,surface) if support else 0
                    changes.append({'subject':ident,'field':'supportId','before':previous['id'],
                        'after':support['id'] if support else None,'start':t['start'],
                        'reason':'initial_seat_support_released'})
                    seat_only=False
                target_support = objects.get(t.get('target')) if action in ('stand_up', 'kneel', 'crouch') else None
                if (target_support and target_support['kind'] == 'prop'
                        and target_support is not released_seat
                        and scene_support_is_planar(target_support)):
                    support = target_support
                    surface = support_top(support)
                    base = max(0, surface)
            elif seated:
                mode = 'seated'
            if action in ('sit_up','press_pedal'):
                change(t,root_position[:],ident,'track.position','supported_posture_preserves_root')
                t['yaw']=root_yaw
            if action == 'stand_up':
                if not t.get('motionPath'):
                    card = t.get('sourceCard', t.get('sourceBeat'))
                    source = source_sections[card]['text'] if isinstance(card,int) and 0<=card<len(source_sections) else ''
                    policy = limits.get(ident,{})
                    destination = (_seat_exit_destination(released_seat,actor,root_position,root_yaw,policy)
                                   if released_seat and not policy.get('locked') and not t.get('motion')
                                   and t.get('target') in (None,released_seat['id']) else None)
                    if destination and (not support or _support_contains(support,destination)):
                        waypoint = [(a+b)*.5 for a,b in zip(root_position,destination)]
                        t['motionPath'] = [waypoint]
                        destination[2] = base
                        change(t,destination,ident,'track.position','stand_up_clears_seat_front')
                        quick_rise = re.search(r'벌떡\s*일어나|\bsprings?\s+(?:up|to (?:his|her|their) feet)\b',source,re.I)
                        if quick_rise:
                            end = min(t['end'],t['start']+.7)
                            if end < t['end']:
                                changes.append({'subject':ident,'start':t['start'],'field':'track.end',
                                                'before':t['end'],'after':end,'reason':'source_quick_rise',
                                                'sourceQuote':quick_rise[0]})
                                t['end'] = end
                    else:
                        change(t,root_position[:],ident,'track.position','stand_up_preserves_foot_placement')
                if t['yaw'] != root_yaw:
                    changes.append({'subject':ident,'field':'yaw','before':t['yaw'],'after':root_yaw,
                                    'reason':'stand_up_preserves_body_heading'})
                    t['yaw']=root_yaw
            grounded = mode in ('grounded','jump_from_support')
            if grounded and support:
                if not _support_contains(support,t['position']):
                    grounded=False
                    mode='unresolved_support_exit'
                    warnings.append({'subject':ident,'start':t['start'],'reason':mode})
            if grounded or (mode=='seated' and (support or use_floor)):
                floor = support and scene_environment_type(support.get('label')) == 'floor'
                offset = .51 * actor['size'][2] if mode == 'seated' and not floor else 0
                desired = surface - offset if support else base
                change(t,[*t['position'][:2],max(0,desired)],ident,'track.position','grounded_root_on_support')
            state['transitions'].append({'start':t['start'],'end':t['end'],'action':action,'mode':mode,
                                         'rootPosition':t['position'][:],
                                         'supportId':support['id'] if support else None})
            if t.get('channel') not in ('gesture','vocal','gaze','expression'):
                root_position=t['position'][:]
                root_yaw=t['yaw']
    return result, {'version':1, 'actors':actors,'supports':deepcopy(supports),
                    'changes':changes,'warnings':warnings,'aiCalls':0}
