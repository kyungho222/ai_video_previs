"""Server-owned Blender renderer for the declarative scene contract.

This file is packaged into a cloud operation, not imported by the web process.
Characters are readable blocking proxies, not finished character assets.
"""


def _scene_primitive(name, shape, position, size, color, parent=None):
    import bpy
    if shape == 'sphere':
        bpy.ops.mesh.primitive_uv_sphere_add(segments=12, ring_count=8, radius=.5)
    elif shape == 'cylinder':
        bpy.ops.mesh.primitive_cylinder_add(vertices=12, radius=.5, depth=1)
    else:
        bpy.ops.mesh.primitive_cube_add(size=1)
    obj = bpy.context.object
    obj.name, obj.parent, obj.location, obj.scale = name, parent, position, size
    mat = bpy.data.materials.new(name + '_material')
    mat.diffuse_color = (*color, 1)
    obj.data.materials.append(mat)
    return obj


def _scene_animal(subject):
    import bpy
    root = bpy.data.objects.new(subject['id'], None)
    bpy.context.collection.objects.link(root)
    parts = {}
    bird = subject['kind'] == 'bird'
    def part(name, position, size):
        parts[name] = _scene_primitive(subject['id'] + '_' + name, 'sphere', position, size, subject['color'], root)
    part('body', (0, 0, .55), (.6, .9, .5))
    part('head', (0, .48, .85), (.38, .38, .38))
    part('nose', (0, .67, .83), (.18, .25, .15))
    part('tail', (0, -.54, .65), (.1, .4, .1))
    for side, sign in (('L', -1), ('R', 1)):
        part(side + '_ear', (sign * .14, .48, 1.06), (.1, .12, .22))
        for end, y in (('front', .28), ('back', -.28)):
            part(side + '_' + end, (sign * .23, y, .25), (.12, .16, .5))
        if bird:
            part(side + '_wing', (sign * .4, 0, .6), (.65, .35, .08))
    return {'root': root, 'parts': parts}


def _scene_apply_human(rig, sample, frame, target=None):
    from mathutils import Vector
    pose = human_pose(sample)
    root, parts = rig['root'], rig['parts']
    root.location = sample['position']
    root.location.z += pose['jump']
    root.rotation_euler = (pose['fall'] * _scene_math.pi / 2, 0, _scene_math.radians(sample['yaw']))
    # Rotate around the grounded pelvis while falling, rather than lifting the feet.
    root.location.z += .1 * pose['fall']
    _pv_key(root, frame)
    parts['Torso'].location.z = 1.25 - pose['crouch']
    parts['Pelvis'].location.z = .93 - pose['crouch']
    for name in ('Head', 'Nose'):
        parts[name].location.z = 1.76 - pose['crouch']
        _pv_key(parts[name], frame)
    _pv_key(parts['Torso'], frame)
    _pv_key(parts['Pelvis'], frame)
    pointing = None
    if target is not None and (sample.get('gesture_action') or sample['action']) == 'point':
        import bpy
        bpy.context.view_layer.update()
        local = root.matrix_world.inverted() @ Vector(target)
        pointing = pointing_goal(list(local), {side:pose['joints'][side+'_Shoulder'] for side in ('L','R')})
    for side, sign in (('L', -1), ('R', 1)):
        j = pose['joints']
        hip, foot = Vector(j[side + '_Hip']), Vector(j[side + '_Foot'])
        if side in sample.get('footGoals',{}):
            foot=root.matrix_world.inverted() @ Vector(sample['footGoals'][side])
        shoulder, hand = Vector(j[side + '_Shoulder']), Vector(j[side + '_Hand'])
        hand_goal=sample.get('handGoals',{}).get(side)
        if hand_goal:
            local=root.matrix_world.inverted() @ Vector(hand_goal['point'])
            hand=hand.lerp(local,hand_goal['weight'])
        elif pointing:
            hand = Vector((sign * .32, 0, .94 - pose['crouch']))
            if side == pointing['side']:
                blend = min(1, sample.get('gesture_phase', sample['phase']) * 3)
                hand = hand.lerp(Vector(pointing['hand']), blend)
        elif side == 'R' and target is not None and (sample.get('gesture_action') or sample['action']) in ('reach', 'hold', 'slap', 'handshake'):
            # World target is converted into this actor's coordinates, including actor scale.
            local = root.matrix_world.inverted() @ Vector(target)
            blend = min(1, sample.get('gesture_phase', sample['phase']) * 3)
            if (sample.get('gesture_action') or sample['action']) == 'handshake':
                phase=sample.get('gesture_phase',sample['phase'])
                blend=max(0,min(1,phase/.2,(1-phase)/.15))
                hand=Vector((.32,0,.94-pose['crouch']))
            hand = hand.lerp(local, blend)
        knee, foot = (Vector(p) for p in _pv_two_bone(hip, foot, .5, .5, (0, 1, 0)))
        elbow, hand = (Vector(p) for p in _pv_two_bone(shoulder, hand, .30, .28, (sign, .2, -.2)))
        if pointing and side == pointing['side']:
            desired, actual = local - shoulder, hand - shoulder
            cosine = max(-1., min(1., desired.dot(actual) / max(1e-9, desired.length * actual.length)))
            rig.setdefault('pointingDiagnostics', []).append({
                'frame':frame, 'side':side, 'targetWorld':list(target),
                'handWorld':list(root.matrix_world @ hand), 'directionErrorDegrees':_scene_math.degrees(_scene_math.acos(cosine)),
                'contactRequired':False, 'targetDistance':pointing['targetDistance'],
                'bodyAvoidanceApplied':pointing['avoidanceApplied'],
                'targetResolution':sample.get('targetResolution', 'camera_position' if action_target(sample) == 'camera' else 'unspecified'),
                'crossesBodyMidline':shoulder.x * hand.x < 0})
        for label, a, b, radius in (
            (side + '_UpperLeg', hip, knee, .072), (side + '_LowerLeg', knee, foot, .058),
            (side + '_UpperArm', shoulder, elbow, .055), (side + '_LowerArm', elbow, hand, .045),
        ):
            obj = parts[label]
            delta = b - a
            obj.location = (a + b) / 2
            obj.scale = (radius, radius, max(.001, delta.length / 2))
            obj.rotation_euler = delta.to_track_quat('Z', 'Y').to_euler()
            _pv_key(obj, frame)
        for label, point in (('Hip', hip), ('Knee', knee), ('Foot', foot),
                             ('Shoulder', shoulder), ('Elbow', elbow), ('Hand', hand)):
            if side + '_' + label in parts:
                parts[side + '_' + label].location = point
                _pv_key(parts[side + '_' + label], frame)


def _scene_apply_nonhuman(rig, sample, frame, target=None):
    root, parts = rig['root'], rig['parts']
    if sample['action'] in ('jump', 'fly'):
        root.location.z += .4 * _scene_math.sin(_scene_math.pi * sample['phase'])
    if sample['action'] in ('fall', 'lie_down'):
        root.rotation_euler.x = sample['phase'] * _scene_math.pi / 2
    gait = sample['action'] in ('walk', 'run', 'fly')
    for name, part in parts.items():
        if 'front' in name or 'back' in name or 'wing' in name:
            phase = (0 if name.startswith('L') else _scene_math.pi) + (0 if 'front' in name else _scene_math.pi)
            part.rotation_euler.x = .5 * _scene_math.sin(sample['seconds'] * 10 + phase) if gait else 0
            _pv_key(part, frame)
    _pv_key(root, frame)


def _scene_apply_proxy_motion(rig, sample, frame, target, plan, ident):
    """Attempt local articulation once; retain keyed blocking after a detail error."""
    action = sample.get('gesture_action') or sample.get('action', 'idle')
    failures = rig.setdefault('detailFallbacks', {})
    if action not in failures and not rig.get('minimalGeometry'):
        # Articulation writes several parts before it can fail. Restore those
        # transforms and overwrite only this frame's partial keys, never clear
        # the actor's existing animation or another object's successful work.
        objects = [rig['root'], *rig['parts'].values()]
        snapshot = [(obj, obj.location.copy(), obj.rotation_euler.copy(), obj.scale.copy()) for obj in objects]
        try:
            apply = _scene_apply_human if rig.get('kind', 'human') == 'human' else _scene_apply_nonhuman
            apply(rig, sample, frame, target)
            return True
        except (ArithmeticError, AttributeError, KeyError, TypeError, ValueError, RuntimeError) as error:
            for obj, location, rotation, scale in snapshot:
                obj.location, obj.rotation_euler, obj.scale = location, rotation, scale
            failures[action] = {'objectId': ident, 'action': action, 'representation': 'minimal',
                                'firstFrame': frame, 'errorType': type(error).__name__,
                                'message': str(error)[:500], 'additionalAiCalls': 0,
                                'preserved': ['identity', 'root_path', 'timing', 'camera'],
                                'instruction': 'Reconstruct this local action naturally; keep the recorded object identity, root path, event timing and camera.'}
    for obj in [rig['root'], *rig['parts'].values()]:
        _pv_key(obj, frame)
    return False


def _scene_deferred_expressions(plan, rigs):
    from copy import deepcopy
    rows = []
    for ident, rig in rigs.items():
        for action, failure in rig.get('detailFallbacks', {}).items():
            events = [deepcopy(t) for t in plan.get('tracks', [])
                      if t.get('subject') == ident and (action == 'geometry' or t.get('action') == action)]
            rows.append({**deepcopy(failure), 'events': events,
                         'status': 'deferred_to_video_model', 'executionConfirmed': False})
    for ident in (plan.get('overlapPlan') or {}).get('hidden', []):
        subject = next(s for s in plan['subjects'] if s['id'] == ident)
        rows.append({'subject':ident, 'reason':'optional_overlap_representation_omitted',
            'originalSubject':deepcopy(subject),
            'relations':[deepcopy(r) for r in (plan.get('overlapPlan') or {}).get('relations', [])
                         if ident in (r.get('subject'), r.get('target'))],
            'events':[deepcopy(t) for t in plan['tracks'] if ident in (t['subject'], t.get('target'))],
            'status':'deferred_to_video_model', 'executionConfirmed':False})
    return rows


def _scene_framing_meshes(meshes, framing):
    """Prefer actual head geometry for close shots; fall back for other models."""
    if framing == 'close':
        heads = [mesh for mesh in meshes if mesh.name.lower().split('_')[-1] == 'head']
        if heads:
            return heads
    return meshes


def _scene_projection_measurements(points, framing):
    minimum = {'close': .50, 'medium': .10, 'full': .08, 'wide': .03}.get(framing, .08)
    result = {'bounds': None, 'width': None, 'height': None, 'minimumSize': minimum,
              'frameMargin': .02, 'behindCameraPoints': sum(p[2] <= 0 for p in points)}
    if points:
        left, right = min(p[0] for p in points), max(p[0] for p in points)
        bottom, top = min(p[1] for p in points), max(p[1] for p in points)
        result.update(bounds={'left': round(left, 5), 'right': round(right, 5),
                              'bottom': round(bottom, 5), 'top': round(top, 5)},
                      width=round(right - left, 5), height=round(top - bottom, 5))
    return result


def _scene_projection_issues(points, framing):
    """Check projected bounds; warnings do not override explicit camera direction."""
    if not points:
        return ['missing_geometry']
    if any(p[2] <= 0 or not (.02 <= p[0] <= .98 and .02 <= p[1] <= .98) for p in points):
        return ['outside_frame']
    width = max(p[0] for p in points) - min(p[0] for p in points)
    height = max(p[1] for p in points) - min(p[1] for p in points)
    minimum = {'close': .50, 'medium': .10, 'full': .08, 'wide': .03}.get(framing, .08)
    return ['too_small'] if max(width, height) < minimum else []


def _scene_required_framing_issues(plan, index, time, issues):
    # Legacy public helper: only the bounded transition may lack final occupancy.
    setup=plan['scenes'][index]['camera'];shot=plan['scenes'][index]
    if index==0 or setup.get('transition')=='cut' or setup['movement']=='locked':return issues
    previous=plan['scenes'][index-1]['camera']
    if previous['framing']==setup['framing']:return issues
    settling=min(max(0,shot['end']-shot['start']-1/24),min(.9,(shot['end']-shot['start'])*.5)+2/24)
    if 0<=time-shot['start']<settling:return [r for r in issues if r!='too_small']
    return issues


def _scene_framing_evaluation(scene, rigs, plan, index, time, focus=None, framing=None):
    import bpy
    from bpy_extras.object_utils import world_to_camera_view
    setup=plan['scenes'][index]['camera'];focus=list(focus or setup['focus']);framing=framing or setup['framing']
    visible=[key for key in focus if key in rigs and any(not o.hide_render for o in rigs[key]['parts'].values())]
    values=[];individuals={}
    for key in visible:
        points=_scene_bounds([rigs[key]['root']],scene,framing)
        views=[world_to_camera_view(scene,scene.camera,p) for p in points]
        row=[(p.x,p.y,p.z) for p in views];values.extend(row)
        individuals[key]={**_scene_projection_measurements(row,framing),'issues':_scene_projection_issues(row,framing)}
    raw={**_scene_projection_measurements(values,framing),'source':'evaluated_blender_geometry',
        'framing':framing,'focus':focus,'missingFocus':[k for k in focus if k not in visible],
        'individuals':individuals,'rawIssues':_scene_projection_issues(values,framing)}
    if 'camera_framing_result' not in globals():
        from ai_video.video_higgsfield_jutsu.python_backend.previs.resources import scene_motion as policy_module
        return policy_module.camera_framing_result(raw,policy_module.camera_framing_policy(plan,index,time,framing))
    return camera_framing_result(raw,camera_framing_policy(plan,index,time,framing))


def _scene_fit_points(actual_points, transition_points):
    """Fit the visible subject as well as the interpolated transition target."""
    return actual_points if actual_points is transition_points else list(actual_points) + list(transition_points)


def _scene_bounds(roots, scene, framing='full', include_hidden=False):
    import bpy
    from mathutils import Vector
    depsgraph = bpy.context.evaluated_depsgraph_get()
    points = []
    for root in roots:
        meshes = [o for o in [root, *root.children_recursive] if o.type == 'MESH' and (include_hidden or not o.hide_render)]
        # Context props need their whole display surface, not a human upper-body crop.
        object_framing = 'full' if root.get('previs_kind') == 'prop' else framing
        selected = _scene_framing_meshes(meshes, object_framing)
        head_based = object_framing == 'close' and selected is not meshes
        current = [o.evaluated_get(depsgraph).matrix_world @ Vector(c) for o in selected for c in o.bound_box]
        if not current:
            raise ValueError(('physical' if include_hidden else 'visible')+' subject geometry is missing: '+root.name)
        if root.get('previs_kind')=='prop':
            # A world-axis box around a turned long vehicle has phantom corners.
            # Fitting/projecting those corners makes it shrink as it turns.
            points.extend(current)
            continue
        lo = Vector(tuple(min(p[i] for p in current) for i in range(3)))
        hi = Vector(tuple(max(p[i] for p in current) for i in range(3)))
        # Close/medium target actual upper geometry, never the subject's ground-level origin.
        if object_framing in ('medium', 'close') and not head_based:
            fraction = .55 if object_framing == 'medium' else .24
            lo.z = hi.z - (hi.z - lo.z) * fraction
            if object_framing == 'close':
                center_x = (lo.x + hi.x) / 2
                half = max(.12, (hi.z - lo.z) * .7)
                lo.x, hi.x = center_x - half, center_x + half
        points.extend(Vector((x, y, z)) for x in (lo.x, hi.x) for y in (lo.y, hi.y) for z in (lo.z, hi.z))
    return points


def _scene_floor_safe_position(position, floor_z, clearance=.1):
    position = list(position)
    minimum = floor_z + clearance
    if position[2] < minimum:
        position[2] = minimum
        return position, True
    return position, False


def _scene_support_floor(focus_bases, surface_bounds, default=-.02, tolerance=.05):
    """Measured support beneath feet, not the tallest object in the scene."""
    height = default
    for base in focus_bases:
        for low, high in surface_bounds:
            if (low[0] - .01 <= base[0] <= high[0] + .01
                    and low[1] - .01 <= base[1] <= high[1] + .01
                    and abs(base[2] - high[2]) <= tolerance):
                height = max(height, high[2])
    return height


def _scene_focus_support_height(scene, rigs, plan, focus):
    bases, surfaces = [], []
    for subject in plan['subjects']:
        if subject['kind'] == 'prop':
            root = rigs[subject['id']]['root']
            points = _scene_bounds([root], scene, 'full', include_hidden=True)
            if points:
                surfaces.append(([min(p[i] for p in points) for i in range(3)],
                                 [max(p[i] for p in points) for i in range(3)]))
    if not surfaces:
        return -.02
    for subject in plan['subjects']:
        if subject['id'] in focus and subject['kind'] != 'prop':
            bases.append(list(rigs[subject['id']]['root'].matrix_world.translation))
    return _scene_support_floor(bases, surfaces)


def _scene_camera_pose(camera, scene, points, setup, phase):
    from mathutils import Vector
    low = Vector(tuple(min(p[i] for p in points) for i in range(3)))
    high = Vector(tuple(max(p[i] for p in points) for i in range(3)))
    target = (low + high) / 2
    angle = setup['azimuth']
    if setup['movement'] == 'orbit':
        angle += (setup['end_azimuth'] - angle) * phase
    az, el = _scene_math.radians(angle), _scene_math.radians(setup['elevation'])
    # +Y is the subject's visible front. Zero azimuth looks from +Y toward the subject.
    outward = Vector((_scene_math.sin(az) * _scene_math.cos(el),
                      _scene_math.cos(az) * _scene_math.cos(el), _scene_math.sin(el)))
    rotation = (-outward).to_track_quat('-Z', 'Y')
    inverse = rotation.inverted()
    corners = camera.data.view_frame(scene=scene)
    tan_x = max(abs(p.x / p.z) for p in corners)
    tan_y = max(abs(p.y / p.z) for p in corners)
    margin = .70 if setup['framing'] == 'wide' else .86
    distance = .5
    for p in points:
        local = inverse @ (p - target)
        distance = max(distance, local.z + abs(local.x) / (tan_x * margin),
                       local.z + abs(local.y) / (tan_y * margin))
    if setup['movement'] == 'push':
        distance *= 1.3 - .3 * phase
    elif setup['movement'] == 'pull':
        distance *= 1. + .3 * phase
    return target + outward * distance, target


def _scene_camera_aim(camera, scene, points):
    """Capture the measured view ray after repair, not the previous target cache."""
    from mathutils import Vector
    position=camera.matrix_world.translation.copy()
    forward=camera.matrix_world.to_quaternion() @ Vector((0,0,-1))
    center=sum(points,Vector())/max(1,len(points))
    distance=max(.01,(center-position).dot(forward))
    return {'position':list(position),'target':list(position+forward*distance),
            'rotation':list(camera.rotation_euler),'lens':camera.data.lens}


def _scene_build_camera(scene, rigs, plan):
    import bpy
    from mathutils import Vector
    from bpy_extras.object_utils import world_to_camera_view
    camera = bpy.data.objects.new('CAM_main', bpy.data.cameras.new('CAM_main'))
    scene.collection.objects.link(camera)
    scene.camera = camera
    camera.data.lens = 50
    camera.data.clip_start, camera.data.clip_end = .01, 500
    setups = fixed_camera_scenes(plan['scenes'])
    previous_rotation = None
    previous_position = previous_target = None
    position_velocity = target_velocity = [0., 0., 0.]
    motion_warnings = []
    floor_adjusted_shots = set()
    locked = {}
    locked_geometry = {}
    locked_support = {}
    transition_anchors = {}
    camera_samples = []
    projection_warnings = []
    for frame in range(scene.frame_start, scene.frame_end + 1):
        scene.frame_set(frame)
        time = (frame - 1) / 24
        index = next((i for i, s in enumerate(setups) if time < s['end']), len(setups) - 1)
        beat = setups[index]
        setup = beat['camera']
        camera.data.lens=setup.get('lens',50)
        roots = [rigs[key]['root'] for key in setup['focus']]
        if setup.get('vehicleRelativeFront') and roots:
            angle=_scene_math.atan2(sum(_scene_math.sin(r.rotation_euler.z) for r in roots),sum(_scene_math.cos(r.rotation_euler.z) for r in roots))
            setup=dict(setup,azimuth=-_scene_math.degrees(angle))
        points = _scene_bounds(roots, scene, setup['framing'])
        actual_points = points
        # The region of interest itself must change continuously. Switching from
        # head-only to full-body bounds in one frame defeats every pose smoother
        # because the mandatory framing refit immediately moves the camera back.
        elapsed = time - beat['start']
        is_cut, blend = camera_transition(index, elapsed, beat['end'] - beat['start'], setup.get('transition', 'continuous'))
        is_cut = index > 0 and setup.get('transition') == 'cut' and camera_samples[-1]['shot'] != index
        if is_cut:
            previous_position = previous_target = previous_rotation = None
            position_velocity = target_velocity = [0., 0., 0.]
        if index and blend < 1:
            previous_setup = setups[index - 1]['camera']
            previous_roots = [rigs[key]['root'] for key in previous_setup['focus']]
            previous_points = _scene_bounds(previous_roots, scene, previous_setup['framing'])
            if len(previous_points) == len(points):
                points = [a.lerp(b, blend) for a, b in zip(previous_points, points)]
        u = max(0, min(1, (time - beat['start']) / (beat['end'] - beat['start'])))
        if setup['movement'] in ('locked', 'pan'):
            lock_key = json.dumps(setup, sort_keys=True) + (':' + str(index) if setup.get('transition') == 'cut' else '')
            if setup['movement']=='locked':lock_key='fixed-group:'+str(setup['lockGroup'])
            if lock_key not in locked:
                # Fit the entire interval's moving envelope once; a fixed shot stays fixed.
                # Identical locked setups across scenario cards are one continuous shot.
                envelope = []
                envelope_support = []
                intervals = ([s for s in setups if s['camera'].get('lockGroup')==setup['lockGroup']]
                             if setup['movement']=='locked' else [beat] if setup.get('transition') == 'cut' else [s for s in setups if s['camera'] == setup])
                frames = [f for s in intervals for f in range(
                    max(1, int(s['start'] * 24) + 1), min(scene.frame_end, int(s['end'] * 24)) + 1)]
                for f in frames:
                    scene.frame_set(f)
                    envelope.extend(_scene_bounds(roots, scene, setup['framing']))
                    envelope_support.append(_scene_focus_support_height(scene, rigs, plan, setup['focus']))
                scene.frame_set(frame)
                # frame_set evaluates existing lens F-curves while sampling the
                # envelope. Restore this shot's lens before computing its fixed pose.
                camera.data.lens = setup.get('lens', 50)
                locked[lock_key] = _scene_camera_pose(camera, scene, envelope, setup, 0)
                locked_geometry[lock_key] = envelope
                locked_support[lock_key] = max(envelope_support,default=-.02)
            position, target = locked[lock_key]
            if setup['movement'] == 'pan':
                from mathutils import Vector
                # A pan rotates about a fixed camera origin to follow the focus geometry.
                low = Vector(tuple(min(p[i] for p in points) for i in range(3)))
                high = Vector(tuple(max(p[i] for p in points) for i in range(3)))
                target = (low + high) / 2
        else:
            position, target = _scene_camera_pose(camera, scene, points, setup, u)
        fixed_transition=(setup['movement']=='locked' and index>0 and setup.get('transition','continuous')!='cut' and blend<1)
        if fixed_transition and previous_position is not None:
            anchor=transition_anchors.setdefault(index,(previous_position.copy(),previous_target.copy()))
            position=anchor[0].lerp(position,blend)
            target=anchor[1].lerp(target,blend)
        # Scenario cards are not cuts. Limit motion throughout the entire path,
        # including changes of framing, not just the first .3 seconds of a card.
        if previous_position is not None and setup['movement']!='locked':
            speed_limit = max(2., (position - target).length * 2.)
            if setup['movement']=='track':
                position,target,position_velocity=tracking_camera_step(previous_position,previous_target,
                    position,target,position_velocity,1/24,speed_limit,camera_step)
            else:
                position, position_velocity = camera_step(previous_position, position, position_velocity,
                                                           1 / 24, speed_limit, speed_limit * 4)
                target, target_velocity = camera_step(previous_target, target, target_velocity,
                                                       1 / 24, 3., 12.)
            position, target = Vector(position), Vector(target)
        smoothed_position = position.copy()
        # Fit the actual new subject as well as the interpolated region. Fitting
        # only the latter can hide clipping during an otherwise smooth transition.
        fit_points = _scene_fit_points(actual_points, points)
        support_floor = _scene_focus_support_height(scene, rigs, plan, setup['focus'])
        if setup['movement']=='locked':
            # Solve against the whole fixed interval, including floor clearance.
            # Previous-shot smoothing and per-frame fitting must not turn a
            # fixed shot into a tracking camera.
            fit_points = locked_geometry[lock_key]
            support_floor = locked_support[lock_key]
        # Ensure all intended focus geometry is inside frame even through transitions.
        for _ in range(16):
            # ENV_floor has its top at z=-.02. Keep the camera above it even
            # when low elevation or the framing refit moves it below ground.
            safe_position, floor_adjusted = _scene_floor_safe_position(position, support_floor)
            position = Vector(safe_position)
            if floor_adjusted and index not in floor_adjusted_shots:
                motion_warnings.append({'frame': frame, 'reason': 'floor_clearance', 'shot': index,
                                        'supportTop': support_floor, 'minimumCameraHeight': support_floor + .1})
                floor_adjusted_shots.add(index)
            rotation = (target - position).to_track_quat('-Z', 'Y')
            camera.location = position
            camera.rotation_euler = rotation.to_euler('XYZ', previous_rotation) if previous_rotation is not None else rotation.to_euler('XYZ')
            bpy.context.view_layer.update()
            views = [world_to_camera_view(scene, camera, point) for point in fit_points]
            if all(p.z > 0 and .02 <= p.x <= .98 and .02 <= p.y <= .98 for p in views):
                break
            # Compute the required fit distance instead of jumping back 15%.
            # Coarse multiplicative steps caused visible single-frame pops.
            outward = (position - target).normalized()
            inverse = rotation.inverted()
            corners = camera.data.view_frame(scene=scene)
            tan_x = max(abs(p.x / p.z) for p in corners)
            tan_y = max(abs(p.y / p.z) for p in corners)
            distance = (position - target).length
            for point in fit_points:
                local = inverse @ (point - target)
                distance = max(distance, local.z + abs(local.x) / (tan_x * .959),
                               local.z + abs(local.y) / (tan_y * .959), local.z + .02)
            position = target + outward * distance
        else:
            motion_warnings.append({'frame': frame, 'shot': index, 'reason': 'framing_fit_incomplete'})
            position = Vector(_scene_floor_safe_position(position, support_floor)[0])
            camera.location = position
            camera.rotation_euler = (target - position).to_track_quat('-Z', 'Y').to_euler('XYZ')
            bpy.context.view_layer.update()
        # Framing takes precedence over motion limits. Report exceptional refits
        # rather than claiming continuity when geometry forced a camera jump.
        actual_views = [world_to_camera_view(scene, camera, point) for point in actual_points]
        if setup['movement']=='locked' and not fixed_transition:
            locked[lock_key] = (position.copy(),target.copy())
        projection_issues = _scene_projection_issues([(p.x, p.y, p.z) for p in actual_views], setup['framing'])
        if projection_issues:
            projection_warnings.append({'frame': frame, 'issues': projection_issues, 'focus': list(setup['focus']),
                'framing': setup['framing'],
                'measurements': _scene_projection_measurements([(p.x, p.y, p.z) for p in actual_views], setup['framing']),
                'cameraPosition': [round(v, 5) for v in position],
                'cameraTarget': [round(v, 5) for v in target]})
        refit_distance = (position - smoothed_position).length
        if refit_distance > .05:
            motion_warnings.append({'frame': frame, 'reason': 'framing_refit',
                                    'distance': round(refit_distance, 4)})
        if previous_position is not None:
            position_velocity = list((position - previous_position) * 24)
            if setup['movement']=='track':
                position_velocity=list((position-previous_position-(target-previous_target))*24)
        _pv_key(camera, frame)
        camera.data.keyframe_insert(data_path='lens',frame=frame)
        previous_rotation = camera.rotation_euler.copy()
        previous_position, previous_target = position.copy(), target.copy()
        camera_samples.append({'frame': frame, 'shot': index, 'movement': setup['movement'],
                               'transitioning': blend < 1 or (setup.get('transition', 'continuous') != 'cut' and elapsed < .9), 'focus': setup['focus'], 'framing': setup['framing'],
                               'position': list(position), 'target': list(target), 'supportTop': support_floor})
    primary_ids = set(scene_visibility_roles(plan)['primary'])
    intervals = []
    for s in setups:
        focus_ids = set(s['camera']['focus'])
        subjects = [rigs[key]['root'].name for key in sorted((primary_ids & focus_ids) or focus_ids)]
        intervals.append({'start': round(s['start'] * 24) + 1, 'end': round(s['end'] * 24), 'subjects': subjects})
    # Furniture/wall props must remain occluders, not be exempted as actor geometry.
    camera['previs_framing_subjects'] = json.dumps(sorted({key for s in intervals for key in s['subjects']}))
    camera['previs_focus_intervals'] = json.dumps(intervals)
    camera['previs_declarative_framing_checked'] = True
    camera['previs_motion_warnings'] = json.dumps(motion_warnings)
    camera['previs_projection_warnings'] = json.dumps(projection_warnings)
    _pv_linear([camera])
    return camera_samples



def _scene_correct_camera(scene, rigs, plan, selected_shots=None):
    """One deterministic camera-only repair; roots, meshes and actions are reused."""
    import bpy
    from mathutils import Vector
    camera=scene.camera;old_frame=scene.frame_current
    rows=[];changed=[];unresolved=[]
    for frame in range(scene.frame_start,scene.frame_end+1):
        time=(frame-1)/24
        index=next((i for i,s in enumerate(plan['scenes']) if time<s['end']),len(plan['scenes'])-1)
        if selected_shots is not None and index not in selected_shots:continue
        scene.frame_set(frame);bpy.context.view_layer.update()
        measured=_scene_framing_evaluation(scene,rigs,plan,index,time)
        if measured['missingFocus']:
            unresolved.append({'shot':index,'frame':frame,'issues':['missing_focus']});continue
        individual=measured['individuals'];minimum=measured['policy']['minimumSize']
        gain=max([1.,minimum/max(measured['width'] or 0,measured['height'] or 0,1e-6)]+
            [measured['policy']['individualMinimum']/max(v['width'] or 0,v['height'] or 0,1e-6) for v in individual.values()])
        bounds=measured['bounds'] or {};cx=(bounds.get('left',0)+bounds.get('right',1))/2;cy=(bounds.get('bottom',0)+bounds.get('top',1))/2
        half=max(abs(bounds.get('left',0)-.5),abs(bounds.get('right',1)-.5),abs(bounds.get('bottom',0)-.5),abs(bounds.get('top',1)-.5),1e-6)
        fit=.479/half
        gain=min(gain*1.015 if gain>1 else 1.,fit)
        centers={key:((v['bounds']['left']+v['bounds']['right'])/2) for key,v in individual.items() if v.get('bounds')}
        rows.append({'frame':frame,'shot':index,'measurement':measured,'position':list(camera.location),
                     'rotation':list(camera.rotation_euler),'lens':camera.data.lens,'gain':gain,'centers':centers,
                     'points':_scene_bounds([rigs[k]['root'] for k in plan['scenes'][index]['camera']['focus']],scene,plan['scenes'][index]['camera']['framing'])})
    failed_shots={r['shot'] for r in rows if r['measurement']['issues']}
    # Fixed shots use a single lens correction, never per-frame camera drift.
    locked_gains={}
    locked_refits={}
    for index in failed_shots:
        if plan['scenes'][index]['camera']['movement']=='locked':
            group=[r for r in rows if r['shot']==index]
            locked_gains[index]=min(max(r['gain'] for r in group), min(
                .479/max(abs(r['measurement']['bounds'][k]-.5) for k in ('left','right','bottom','top'))
                for r in group if r['measurement'].get('bounds')))
            # A wrong center or fixed explicit lens cannot be repaired by zoom
            # alone. Fit the evaluated interval envelope once, keeping it fixed.
            setup=plan['scenes'][index]['camera']
            camera.data.lens=setup.get('lens',group[0]['lens'])
            points=[point for r in group for point in r['points']]
            if points:
                locked_refits[index]=(*_scene_camera_pose(camera,scene,points,setup,0),camera.data.lens)
    # Lens animation is new in older projects. Anchor untouched frames so the
    # first inserted key cannot leak into other shots through extrapolation.
    if failed_shots:
        for row in rows:
            camera.data.lens=row['lens']
            camera.data.keyframe_insert(data_path='lens',frame=row['frame'])
    for row in rows:
        if row['shot'] not in failed_shots:continue
        frame=row['frame'];index=row['shot'];scene.frame_set(frame);bpy.context.view_layer.update()
        setup=plan['scenes'][index]['camera'];before=row['measurement'];gain=locked_gains.get(index,row['gain'])
        lens_before=row['lens'];position_before=row['position'];rotation_before=row['rotation']
        camera.location=position_before;camera.rotation_euler=rotation_before
        # Original motion path and azimuth remain intact; lens is the least
        # invasive fit correction. Explicit focal lengths are never overwritten.
        if not setup.get('lensRequired'):camera.data.lens=max(8.,min(250.,lens_before*gain))
        else:camera.data.lens=setup['lens']
        bpy.context.view_layer.update()
        after=_scene_framing_evaluation(scene,rigs,plan,index,(frame-1)/24)
        if (after['issues'] or index in locked_refits) and not after['missingFocus']:
            if index in locked_refits:
                position,center,focal=locked_refits[index];camera.data.lens=focal
            else:
                phase=max(0,min(1,((frame-1)/24-plan['scenes'][index]['start'])/max(1/24,plan['scenes'][index]['end']-plan['scenes'][index]['start'])))
                position,center=_scene_camera_pose(camera,scene,row['points'],setup,phase)
            position=Vector(_scene_floor_safe_position(position,_scene_focus_support_height(scene,rigs,plan,setup['focus']))[0])
            camera.location=position
            camera.rotation_euler=(center-position).to_track_quat('-Z','Y').to_euler('XYZ')
            bpy.context.view_layer.update()
            after=_scene_framing_evaluation(scene,rigs,plan,index,(frame-1)/24)
        order_changed=False
        for a,va in row['centers'].items():
            for b,vb in row['centers'].items():
                if a>=b or abs(va-vb)<.015:continue
                na=after['individuals'].get(a,{}).get('bounds');nb=after['individuals'].get(b,{}).get('bounds')
                if na and nb and (va-vb)*((na['left']+na['right'])-(nb['left']+nb['right']))<0:order_changed=True
        if order_changed or any(r in after['issues'] for r in ('outside_frame','individual_outside_frame','missing_focus','missing_geometry')):
            camera.location=position_before;camera.rotation_euler=rotation_before;camera.data.lens=lens_before
            bpy.context.view_layer.update();after=before
            if order_changed:after={**before,'issues':sorted(set(before['issues']+['screen_order_changed']))}
        altered=(abs(camera.data.lens-lens_before)>1e-5 or (camera.location-Vector(position_before)).length>1e-5 or
                 any(abs(a-b)>1e-5 for a,b in zip(camera.rotation_euler,rotation_before)))
        if altered:
            _pv_key(camera,frame);camera.data.keyframe_insert(data_path='lens',frame=frame)
            changed.append({'frame':frame,'shot':index,'before':before,'after':after,'lensBefore':lens_before,'lensAfter':camera.data.lens,
                            'positionBefore':position_before,'positionAfter':list(camera.location)})
        if after['issues']:unresolved.append({'frame':frame,'shot':index,'issues':after['issues'],'measurement':after})
    # Only continuous boundaries touching a repaired shot need a connection pass.
    # Cuts remain cuts and unrelated shots retain their exact keys.
    linked=[]
    for index in range(1,len(plan['scenes'])):
        shot=plan['scenes'][index]
        if shot['camera'].get('transition')=='cut' or not ({index-1,index}&failed_shots):continue
        start=max(scene.frame_start,round(shot['start']*24)+1)
        span=max(1,round(min(.9,(shot['end']-shot['start'])*.5)*24))
        scene.frame_set(max(scene.frame_start,start-1));bpy.context.view_layer.update()
        anchor=camera.location.copy();rotation=camera.rotation_euler.to_quaternion()
        targets=[]
        for frame in range(start,min(scene.frame_end,start+span)+1):
            scene.frame_set(frame);bpy.context.view_layer.update()
            targets.append((frame,camera.location.copy(),camera.rotation_euler.copy(),camera.data.lens))
        for frame,position,orientation,lens in targets:
            scene.frame_set(frame);u=min(1,(frame-start+1)/span);u=u*u*(3-2*u)
            camera.location=anchor.lerp(position,u)
            camera.rotation_euler=rotation.slerp(orientation.to_quaternion(),u).to_euler('XYZ')
            camera.data.lens=lens;bpy.context.view_layer.update()
            measured=_scene_framing_evaluation(scene,rigs,plan,index,(frame-1)/24)
            if measured['issues']:
                camera.location=position;camera.rotation_euler=orientation
                unresolved.append({'frame':frame,'shot':index,'issues':['continuous_repair_unresolved'],'measurement':measured})
            else:
                _pv_key(camera,frame);camera.data.keyframe_insert(data_path='lens',frame=frame)
                linked.append({'frame':frame,'shot':index,'reason':'connected_camera_transition'})
    changed.extend(linked)
    _pv_linear([camera]);scene.frame_set(old_frame);bpy.context.view_layer.update()
    return {'version':1,'additionalAiCalls':0,'scope':'camera_only','shots':sorted(failed_shots),
            'connectedShots':sorted({r['shot'] for r in linked}),
            'changes':changed,'unresolved':unresolved,'passed':not unresolved,'originalObjectsReused':True,
            'actorAnimationChanged':False}


def revalidate_existing_scene(plan, names):
    """Read-only evaluated geometry check under current Python dependencies."""
    import bpy
    scene=bpy.context.scene;old=scene.frame_current;rigs={}
    for subject in plan['subjects']:
        ident=subject['id'];root=bpy.data.objects.get(names.get(ident,''))
        if root is None:raise ValueError('Missing existing object: '+ident)
        rigs[ident]={'root':root,'kind':subject['kind'],
            'parts':{o.name.removeprefix(ident+'_'):o for o in root.children_recursive if o.type=='MESH'}}
    try:
        spatial,environment=_scene_validate_spatial(scene,rigs,plan)
        overlap=scene_overlap_issues(plan,relations=(plan.get('overlapPlan') or {}).get('relations',[]),
                                     measured_frames=_scene_overlap_frames(scene,rigs,plan))
        camera_issues=[r for r in spatial.get('issues',[]) if r.get('kind') in ('fixed_camera_moved','required_camera_framing','camera_subject_outside','camera_front_direction_mismatch')]
        camera_issues.extend({'kind':'framing','shot':r['shot'],'reasons':r['issues']} for r in spatial.get('cameraFraming',[]) if r.get('issues'))
        return {'spatial':spatial,'environment':environment,'composition':_scene_capture_composition(scene,rigs,plan),
                'camera':{'passed':not camera_issues,'issues':camera_issues,'source':'evaluated_geometry_revalidation'},
                'visibility':previs_validate_visibility({}),
                'overlap':{'passed':not overlap,'verified':True,'frames':scene.frame_end-scene.frame_start+1,
                           'unresolved':overlap,'scope':'remeasure_existing_geometry'}}
    finally:scene.frame_set(old)


def repair_existing_scene_camera(plan, previous):
    import bpy
    from copy import deepcopy
    scene=bpy.context.scene;old=previous['serverCorrection'];rigs={}
    for subject in plan['subjects']:
        ident=subject['id'];root=bpy.data.objects.get(old['objectPositions'][ident]['rootName'])
        if root is None:raise ValueError('Missing existing object: '+ident)
        rigs[ident]={'root':root,'parts':{o.name.removeprefix(ident+'_'):o for o in root.children_recursive if o.type=='MESH'},'kind':subject['kind']}
    report=_scene_correct_camera(scene,rigs,plan)
    # Camera repair must not reauthor actor roots, pointing poses or contacts.
    result=deepcopy(previous);runtime=result['serverCorrection'];validation=result['declarativeValidation']
    runtime['cameraRecovery']=report
    if report['changes']:
        overlap=scene_overlap_issues(plan,relations=(plan.get('overlapPlan') or {}).get('relations',[]),measured_frames=_scene_overlap_frames(scene,rigs,plan))
        runtime.setdefault('overlapRecovery',{}).update(passed=not overlap,verified=True,frames=scene.frame_end-scene.frame_start+1,unresolved=overlap)
        validation['overlap']={k:v for k,v in runtime['overlapRecovery'].items() if k!='executionPlan'}
    # Dependent gestures keep their existing animation; remeasure rather than
    # reauthoring the actors to match a camera-only correction.
    actions={s['frame']:s.get('actions',[]) for s in old.get('screenComposition',{}).get('samples',[])}
    runtime['screenComposition']=_scene_capture_composition(scene,rigs,plan,actions)
    spatial,environment=_scene_validate_spatial(scene,rigs,plan)
    runtime.update(spatialValidation=spatial,environmentExecution=environment)
    validation.update(spatial=spatial,visibility=previs_validate_visibility({}))
    samples=[];projection=[]
    for frame in range(scene.frame_start,scene.frame_end+1):
        scene.frame_set(frame);time=(frame-1)/24
        index=next((i for i,s in enumerate(plan['scenes']) if time<s['end']),len(plan['scenes'])-1);setup=plan['scenes'][index]['camera']
        measured=_scene_framing_evaluation(scene,rigs,plan,index,time)
        old_sample=next((s for s in old.get('cameraSamples',[]) if s['frame']==frame),{})
        samples.append({**old_sample,'frame':frame,'shot':index,'movement':setup['movement'],'focus':setup['focus'],'framing':setup['framing'],
                        **_scene_camera_aim(scene.camera,scene,_scene_bounds([rigs[k]['root'] for k in setup['focus']],scene,setup['framing']))})
        if measured['issues']:projection.append({'frame':frame,'issues':measured['issues'],'measurements':measured})
    runtime.update(cameraSamples=samples,projectionWarnings=projection,cameraQuality=camera_quality(samples,projection))
    scene.camera['previs_projection_warnings']=json.dumps(projection)
    validation['camera']={'passed':runtime['cameraQuality']['status']=='matched','issues':runtime['cameraQuality']['issues']}
    validation['passed']=all(v.get('passed') is not False for v in validation.values() if isinstance(v,dict))
    scene.frame_set(1)
    return result


def _scene_secondary_visibility(scene, rigs, plan, before):
    import bpy
    names={}
    for ident,rig in rigs.items():
        for obj in [rig['root'], *rig['root'].children_recursive]:
            names[obj.name]=ident
    fps=scene.render.fps / getattr(scene.render,'fps_base',1)
    candidates=secondary_occlusion_candidates(plan,before,fps,names)
    report={'roles':scene_visibility_roles(plan),'candidates':candidates,'hidden':[],
            'phase':'after_geometry_and_placement_correction','rechecked':False,
            'policy':{'minimumBodyOcclusionSeconds':.5,'frequentFrameRatio':.3,
                      'sustainedSeconds':1,'sustainedMinimumRatio':.1}}
    if not candidates:
        return before,report
    previous=[]
    try:
        for row in candidates:
            root=rigs[row['id']]['root']
            for obj in [root,*root.children_recursive]:
                previous.append((obj,obj.hide_render))
                obj.hide_render=True
        bpy.context.view_layer.update()
        after=previs_validate_visibility({})
        report['rechecked']=True
        primary=set(report['roles']['primary'])
        def blocked(value):
            return sum(row.get('blockedBodyFrames',0) for row in value.get('subjects',[])
                       if names.get(row.get('subject'),row.get('subject')) in primary)
        report.update(blockedFramesBefore=blocked(before),blockedFramesAfter=blocked(after))
        if blocked(after)<blocked(before):
            report['hidden']=[row['id'] for row in candidates]
            return after,report
        report['reason']='no_primary_visibility_improvement'
    except Exception as error:
        report['reason']='visibility_recheck_failed'
        report['errorType']=type(error).__name__
    for obj,hidden in previous:
        obj.hide_render=hidden
    bpy.context.view_layer.update()
    # Restore the quality-check state as well as render flags after rollback.
    return previs_validate_visibility({}),report


def _scene_capture_window(start, end, first_frame, last_frame, fps=24):
    """Frame f belongs to a half-open shot iff start <= (f-1)/fps < end."""
    import math
    first=max(first_frame,math.ceil(start*fps-1e-9)+1)
    last=min(last_frame,math.ceil(end*fps-1e-9))
    return first,last


def _scene_capture_composition(scene, rigs, plan, applied_actions=None):
    """Measure final keyed geometry; projected presence is not occlusion visibility."""
    import bpy
    from bpy_extras.object_utils import world_to_camera_view
    samples = []
    old_frame = scene.frame_current
    capture_frames=execution_capture_frames(plan,scene.frame_start,scene.frame_end)
    try:
        for index, shot in enumerate(plan['scenes']):
            first,last=_scene_capture_window(shot['start'],shot['end'],scene.frame_start,scene.frame_end)
            for frame in sorted({first, (first + last) // 2, last}|{f for f in capture_frames if first<=f<=last}):
                scene.frame_set(frame)
                bpy.context.view_layer.update()
                camera = scene.camera
                objects = []
                for ident, rig in rigs.items():
                    if all(obj.hide_render for obj in rig['parts'].values()):
                        objects.append({'id':ident,'center':None,'bbox':None,'inFront':None,
                                        'intersectsFrame':False,'rendered':False})
                        continue
                    points = _scene_bounds([rig['root']], scene, 'full')
                    projected = [world_to_camera_view(scene, camera, point) for point in points]
                    front = bool(projected) and all(p.z > camera.data.clip_start for p in projected)
                    box = ([min(p.x for p in projected), 1 - max(p.y for p in projected),
                            max(p.x for p in projected), 1 - min(p.y for p in projected)] if front else None)
                    objects.append({'id':ident, 'center':[round((box[0]+box[2])/2,4),round((box[1]+box[3])/2,4)] if box else None,
                        'bbox':[round(float(v),4) for v in box] if box else None,
                        'cameraDepth':round(sum(p.z for p in projected)/len(projected),4) if projected else None,
                        'inFront':front, 'intersectsFrame':bool(box and box[2]>0 and box[0]<1 and box[3]>0 and box[1]<1), 'rendered':True,
                        'worldPosition':[round(float(v),4) for v in rig['root'].matrix_world.translation],
                        'worldYaw':round(_scene_math.degrees(rig['root'].matrix_world.to_euler().z),3)})
                focus = [key for key in shot['camera']['focus'] if key in rigs]
                visible_focus = [key for key in focus if not all(obj.hide_render for obj in rigs[key]['parts'].values())]
                framing = shot['camera']['framing']
                focus_points = _scene_bounds([rigs[key]['root'] for key in visible_focus], scene, framing) if visible_focus else []
                focus_views = [world_to_camera_view(scene, camera, point) for point in focus_points]
                focus_values = [(p.x, p.y, p.z) for p in focus_views]
                framing_projection = {**_scene_projection_measurements(focus_values, framing),
                    'focus': focus, 'framing': framing, 'source': 'evaluated_blender_geometry',
                    'missingFocus': [key for key in focus if key not in visible_focus],
                    'issues': _scene_projection_issues(focus_values, framing)}
                framing_projection=_scene_framing_evaluation(scene,rigs,plan,index,(frame-1)/24)
                by_requirement={}
                for requirement in plan.get('executionRequirements',[]):
                    if requirement.get('kind')!='camera' or requirement.get('value')!=framing:continue
                    if requirement.get('beats') and shot.get('sourceBeat') not in requirement['beats']:continue
                    requested=requirement.get('subjects') or focus
                    if not requested or not set(requested)<=set(focus):continue
                    visible=[key for key in requested if key in visible_focus]
                    required_points=_scene_bounds([rigs[key]['root'] for key in visible],scene,framing) if visible else []
                    views=[world_to_camera_view(scene,camera,p) for p in required_points]
                    values=[(p.x,p.y,p.z) for p in views]
                    raw_issues=_scene_projection_issues(values,framing)
                    by_requirement[requirement['id']]={**_scene_projection_measurements(values,framing),
                        'source':'evaluated_blender_geometry','framing':framing,'focus':list(requested),
                        'missingFocus':[key for key in requested if key not in visible],
                        'rawIssues':raw_issues,'issues':raw_issues}
                    by_requirement[requirement['id']]=_scene_framing_evaluation(scene,rigs,plan,index,(frame-1)/24,requested,framing)
                samples.append({'frame':frame, 'time':round((frame-1)/24,6), 'shot':index,
                    'framingProjection': framing_projection,'framingByRequirement':by_requirement,
                    'actions':(applied_actions or {}).get(frame,[]),
                    'camera':{'name':camera.name, 'position':[round(float(v),4) for v in camera.matrix_world.translation],
                              'rotation':[round(float(v),4) for v in camera.matrix_world.to_euler()],
                              'lens':float(camera.data.lens)}, 'subjects':objects})
    finally:
        scene.frame_set(old_frame)
    return {'version':4, 'source':'evaluated_blender_geometry', 'samplePolicy':'2Hz_plus_action_and_shot_boundaries',
            'coordinates':'viewer_screen_xy_top_left; offscreen values are not clamped',
            'visibility':'projection_only; occlusion_unknown', 'samples':samples}


def _scene_validate_spatial(scene,rigs,plan):
    """Audit the FINAL keyed scene, after facing/camera-target correction passes."""
    import bpy
    from mathutils import Vector
    from bpy_extras.object_utils import world_to_camera_view
    graph=plan.get('motionGraph') or {'motions':[],'environments':[],'paths':[]}
    issues=[];previous=None;old_frame=scene.frame_current;geometry=[];fixed_poses={};relation_counts={};relation_transitions=[];framing_checks={}
    try:
        for frame in range(scene.frame_start,scene.frame_end+1):
            scene.frame_set(frame);bpy.context.view_layer.update();time=(frame-1)/24
            measured={};depsgraph=bpy.context.evaluated_depsgraph_get()
            required_ids={m['objectId'] for m in graph['motions']}
            required_ids.update(i for r in (plan.get('relationshipPlan') or {}).get('links',[]) for i in (r['subject'],r['target']))
            required_ids.update(i for shot in plan['scenes'] for i in shot['camera']['focus'])
            for ident in required_ids:
                rig=rigs[ident];root=rig['root']
                visible=list(rig['parts'].values())
                if not visible:
                    issues.append({'kind':'missing_execution_geometry','objects':[ident],'time':time,'severity':'core'});continue
                points=[o.evaluated_get(depsgraph).matrix_world@Vector(c) for o in visible for c in o.bound_box]
                # Foot-support geometry, not raised hands, defines human grounding.
                feet=[o for name,o in rig['parts'].items() if name.endswith('_Foot') and not o.hide_render]
                footprint_points=[o.evaluated_get(depsgraph).matrix_world@Vector(c) for o in feet for c in o.bound_box] if feet else points
                measured[ident]={'position':list(root.matrix_world.translation),'yaw':_scene_math.degrees(root.rotation_euler.z),
                    'bottomZ':min(p.z for p in points),'topZ':max(p.z for p in points),
                    'bounds':[[min(p[i] for p in points) for i in range(3)],[max(p[i] for p in points) for i in range(3)]],
                    'footprint':spatial_hull(footprint_points)}
            for env in graph['environments']:
                rig=rigs[env['objectId']];root=rig['root'];visible=[o for o in rig['parts'].values() if not o.hide_render]
                if env['kind']=='corridor' and 'surface' in rig['parts']:visible=[rig['parts']['surface']]
                evaluated=[o.evaluated_get(depsgraph) for o in visible]
                points=[o.matrix_world@v.co for o in evaluated for v in o.data.vertices]
                if not points:
                    issues.append({'kind':'missing_environment_geometry','objects':[env['objectId']],'time':time,'severity':'core'});continue
                top=max(p.z for p in points)
                polygons=[]
                for obj in evaluated:
                    for face in obj.data.polygons:
                        vertices=[obj.matrix_world@obj.data.vertices[i].co for i in face.vertices]
                        if all(abs(p.z-top)<1e-5 for p in vertices):polygons.append([[float(p.x),float(p.y)] for p in vertices])
                polygon=spatial_hull([p for face in polygons for p in face]) if polygons else []
                if not polygons:issues.append({'kind':'missing_flat_support_surface','objects':[env['objectId']],'time':time,'severity':'core'})
                measured[env['objectId']]={**measured.get(env['objectId'],{}),'position':list(root.matrix_world.translation),'yaw':_scene_math.degrees(root.rotation_euler.z),
                    'surfaceTop':top,'surfacePolygon':polygon,'surfacePolygons':polygons,'size':list(root.scale)}
                if env['kind']=='corridor' and 'surface' in rig['parts']:
                    obj=rig['parts']['surface'].evaluated_get(depsgraph);mesh=obj.data
                    measured[env['objectId']]['surfacePolygons']=[[[float(v) for v in obj.matrix_world@mesh.vertices[i].co][:2] for i in face.vertices] for face in mesh.polygons]
                if frame==scene.frame_start:geometry.append({'environmentId':env['id'],'objectId':env['objectId'],
                    'surfaceTop':top,'footprint':polygon,'worldBounds':[[min(p[i] for p in points),max(p[i] for p in points)] for i in range(3)]})
            index=next((i for i,s in enumerate(plan['scenes']) if time<s['end']),len(plan['scenes'])-1)
            camera_setup=plan['scenes'][index]['camera'];camera=scene.camera
            focus_points=_scene_bounds([rigs[i]['root'] for i in camera_setup['focus']],scene,camera_setup['framing'])
            focus_views=[world_to_camera_view(scene,camera,p) for p in focus_points]
            focus_values=[(p.x,p.y,p.z) for p in focus_views]
            framing_measurement=_scene_framing_evaluation(scene,rigs,plan,index,time)
            framing_issues=framing_measurement['issues']
            framing=framing_checks.setdefault(index,dict(shot=index,focus=camera_setup['focus'],framing=camera_setup['framing'],
                source='evaluated_blender_geometry',testedFrames=0,failedFrames=0,issues=[],firstFailureFrame=None))
            framing['testedFrames']+=1
            if framing_issues:
                framing['failedFrames']+=1
                if framing['firstFailureFrame'] is None:framing['firstFailureFrame']=frame
                framing['issues']=sorted(set(framing['issues']+framing_issues))
            framing['lastMeasurement']=framing_measurement
            for requirement in plan.get('executionRequirements',[]):
                if requirement.get('kind')!='camera' or requirement.get('priority')!='required':continue
                if requirement.get('value') not in ('close','medium','full','wide'):continue
                if requirement.get('beats') and plan['scenes'][index].get('sourceBeat') not in requirement['beats']:continue
                if requirement.get('subjects') and set(requirement['subjects'])!=set(camera_setup['focus']):continue
                required_framing_issues=_scene_framing_evaluation(scene,rigs,plan,index,time,requirement.get('subjects'),requirement['value'])['issues']
                if required_framing_issues or requirement['value']!=camera_setup['framing']:
                    issues.append(dict(kind='required_camera_framing',objects=camera_setup['focus'],time=time,severity='core',
                        requirementId=requirement['id'],reasons=required_framing_issues or ['requested_framing_not_executed']))
            pose=list(camera.matrix_world.translation)+list(camera.matrix_world.to_quaternion())
            if camera_setup['movement']=='locked' and framing_measurement['policy']['transitionComplete']:
                initial=fixed_poses.setdefault(index,pose)
                if max(abs(a-b) for a,b in zip(initial,pose))>.002:
                    issues.append({'kind':'fixed_camera_moved','objects':camera_setup['focus'],'time':time,'severity':'core'})
            for ident in camera_setup['focus']:
                if ident not in measured:continue
                if camera_setup.get('vehicleRelativeFront'):
                    p=measured[ident]['position'];origin=camera.matrix_world.translation
                    front=_scene_math.degrees(_scene_math.atan2(-(origin.x-p[0]),origin.y-p[1]))
                    error=abs((front-measured[ident]['yaw']+180)%360-180)
                    if error>65:issues.append({'kind':'camera_front_direction_mismatch','objects':[ident],'time':time,'severity':'core','degrees':error})
                points=_scene_bounds([rigs[ident]['root']],scene,camera_setup['framing'])
                views=[world_to_camera_view(scene,camera,p) for p in points]
                box=[min(p.x for p in views),min(p.y for p in views),max(p.x for p in views),max(p.y for p in views)]
                if any(p.z<=0 for p in views) or box[2]<0 or box[0]>1 or box[3]<0 or box[1]>1:
                    issues.append({'kind':'camera_subject_outside','objects':[ident],'time':time,'severity':'core'})
            audit_relationship_frame(plan,time,measured,issues)
            for link in (plan.get('relationshipPlan') or {}).get('links',[]):
                active=link['start']<=time<link['end']
                if active and all(i in measured for i in (link['subject'],link['target'])):
                    relation_counts[link['id']]=relation_counts.get(link['id'],0)+1
                for boundary,state in ((link['start'],'bound'),(link['end'],'released')):
                    if abs(time-boundary)<1/48 and link['subject'] in measured:
                        relation_transitions.append(dict(relationId=link['id'],subject=link['subject'],target=link['target'],
                            state=state,frame=frame,time=time,worldPosition=measured[link['subject']]['position'][:],source='evaluated_world_geometry'))
            audit_motion_frame(plan,time,measured,issues,previous);previous={'time':time,'objects':measured}
        planning=graph.get('planningIssues',[])+(plan.get('relationshipPlan') or {}).get('issues',[])
        report=summarize_motion_audit(issues,scene.frame_end,planning,graph.get('contactEvents',[]))
        report['relationships']=[]
        for link in (plan.get('relationshipPlan') or {}).get('links',[]):
            expected=sum(link['start']<=(frame-1)/24<link['end'] for frame in range(scene.frame_start,scene.frame_end+1))
            failures=[i for i in issues if i.get('objects')==[link['subject'],link['target']] and link['start']<=i.get('time',-1)<link['end']]
            count=relation_counts.get(link['id'],0)
            report['relationships'].append(dict(subject=link['subject'],target=link['target'],kind=link['kind'],
                start=link['start'],end=link['end'],testedFrames=count,expectedFrames=expected,
                passed=count==expected and expected>0 and not failures,source='evaluated_world_geometry'))
        report['relationshipTransitions']=relation_transitions
        report['cameraFraming']=list(framing_checks.values())
        executed=dict(graph,evidence='final_evaluated_world_geometry',measuredEnvironments=geometry)
        return report,executed
    finally:scene.frame_set(old_frame)


def _scene_build_subject_proxy(subject, scene):
    import bpy
    before = {obj.name for obj in bpy.data.objects}
    try:
        rig=_scene_build_subject(subject, scene)
        root=rig['root']
        if not any(o.type=='MESH' and len(o.data.vertices)>0 for o in [root,*root.children_recursive]):
            raise ValueError('Subject factory returned no mesh geometry: '+subject['id'])
        return rig
    except (ArithmeticError, AttributeError, KeyError, TypeError, ValueError, RuntimeError) as error:
        # Remove only this factory's incomplete objects, preserving built peers.
        for obj in list(bpy.data.objects):
            if obj.name not in before:
                bpy.data.objects.remove(obj, do_unlink=True)
        root = bpy.data.objects.new(subject['id'], None)
        scene.collection.objects.link(root)
        definitions = {'body': ((0, 0, .5), (1, 1, 1))}
        if subject['kind'] == 'human':
            definitions = {'Torso': ((0, 0, 1.25), (.45, .25, .6)),
                           'Pelvis': ((0, 0, .93), (.35, .25, .2)),
                           'Head': ((0, 0, 1.76), (.3, .3, .35)),
                           'Nose': ((0, .18, 1.76), (.08, .08, .08))}
            for side, sign in (('L', -1), ('R', 1)):
                for name, position in {'Hand': (sign*.35, 0, .95), 'Shoulder': (sign*.25, 0, 1.5),
                                       'Elbow': (sign*.35, 0, 1.2), 'Hip': (sign*.12, 0, .9),
                                       'Knee': (sign*.12, 0, .45), 'Foot': (sign*.12, .05, .03)}.items():
                    definitions[side+'_'+name] = (position, (.04, .04, .04))
        parts = {name: _scene_primitive(subject['id']+'_'+name, 'box', position, size, subject['color'], root)
                 for name, (position, size) in definitions.items()}
        return {'root': root, 'parts': parts, 'minimalGeometry': True,
                'detailFallbacks': {'geometry': {'objectId': subject['id'], 'action': 'geometry',
                    'representation': 'proxy', 'errorType': type(error).__name__, 'message': str(error)[:500],
                    'additionalAiCalls': 0, 'preserved': ['identity', 'root_path', 'timing', 'camera'],
                    'instruction': 'Replace this basic geometry proxy with its registered asset; reconstruct the listed events.'}}}


def _scene_build_subject(s, scene):
    import bpy
    if s['kind'] == 'human':
        rig = previs_humanoid(s['id'], (0, 0, 0), (*s['color'], 1))
    elif s['kind'] in ('quadruped', 'bird'):
        rig = _scene_animal(s)
    else:
        root = bpy.data.objects.new(s['id'], None)
        scene.collection.objects.link(root)
        definitions = scene_prop_parts(s['label'])
        if definitions is None:
            definitions = [(s['shape'], (0, 0, .5), (1, 1, 1), 1)]
        parts = {}
        for index, (shape, position, size, shade) in enumerate(definitions):
            color = tuple(max(0, min(1, channel * shade)) for channel in s['color'])
            parts['part_' + str(index)] = _scene_primitive(
                s['id'] + '_part_' + str(index), shape, position, size, color, root)
        if s.get('roadPath'):
            for obj in parts.values():bpy.data.objects.remove(obj,do_unlink=True)
            parts=_scene_road_mesh(s,root)
        rig = {'root': root, 'parts': parts}
    return rig


def _scene_overlap_frames(scene, rigs, plan):
    """Measure evaluated body meshes at every rendered frame, not just root counts."""
    import bpy
    from mathutils import Vector
    rows=[];old=scene.frame_current
    try:
        for frame in range(scene.frame_start,scene.frame_end+1):
            scene.frame_set(frame);bpy.context.view_layer.update();deps=bpy.context.evaluated_depsgraph_get()
            poses={};bounds={}
            for subject in plan['subjects']:
                ident=subject['id'];rig=rigs[ident];root=rig['root']
                meshes=[o for o in rig['parts'].values() if o.type=='MESH' and not o.hide_render]
                if subject['kind']=='human':
                    body=[o for o in meshes if o.name.lower().split('_')[-1] in ('torso','pelvis','head')]
                    if body:meshes=body
                points=[obj.evaluated_get(deps).matrix_world@Vector(corner)
                        for obj in meshes for corner in obj.evaluated_get(deps).bound_box]
                if not points:continue
                poses[ident]={'position':list(root.matrix_world.translation),'yaw':_scene_math.degrees(root.rotation_euler.z)}
                bounds[ident]=[[min(p[i] for p in points) for i in range(3)],[max(p[i] for p in points) for i in range(3)]]
            state=sample_actor_objects(plan,(frame-1)/24)
            owners={key:r['owners'][0] for key,r in state['objects'].items() if len(r.get('owners',[]))==1}
            rows.append(dict(time=(frame-1)/24,poses=poses,bounds=bounds,owners=owners))
    finally:scene.frame_set(old)
    return rows


def _scene_repair_overlaps(scene, rigs, plan):
    """Rebake only affected roots/owned props/poses; keep existing mesh objects."""
    import bpy
    from mathutils import Vector
    hidden=set((plan.get('overlapPlan') or {}).get('hidden',[])) & _overlap_optional_ids(plan)
    for ident in hidden:
        for mesh in rigs[ident]['parts'].values():mesh.hide_render=True
    before=_scene_overlap_frames(scene,rigs,plan)
    policy=plan.get('overlapPlan') or {}
    repaired,report=repair_scene_overlaps(plan,relations=policy.get('relations',[]),
        limits=policy.get('limits',{}),measured_frames=before,allow_hide=True)
    affected={r['subject'] for r in report['changes']}
    for _ in range(len(plan['subjects'])):
        added={s['id'] for s in plan['subjects'] if s.get('heldBy') in affected}
        added.update(r['subject'] for r in (plan.get('relationshipPlan') or {}).get('links',[]) if r.get('target') in affected)
        if added<=affected:break
        affected.update(added)
    if affected or report['hidden']:
        plan.clear();plan.update(repaired)
        for ident in report['hidden']:
            for mesh in rigs[ident]['parts'].values():mesh.hide_render=True
        for frame in range(scene.frame_start,scene.frame_end+1):
            scene.frame_set(frame);time=(frame-1)/24
            samples={s['id']:sample_track(plan,s['id'],time) for s in plan['subjects']}
            state=sample_actor_objects(plan,time)
            for ident,row in state['objects'].items():samples[ident].update(position=row['position'],yaw=row['yaw'])
            for actor,row in state.get('actors',{}).items():samples[actor].update(row)
            for actor,hands in state.get('hands',{}).items():samples[actor]['handGoals']=hands
            for actor,feet in state.get('feet',{}).items():samples[actor]['footGoals']=feet
            for actor,pose in state.get('poses',{}).items():samples[actor]['interaction_crouch']=pose['crouch']
            for ident in affected:
                root=rigs[ident]['root'];root.location=samples[ident]['position']
                root.rotation_euler.z=_scene_math.radians(samples[ident]['yaw']);_pv_key(root,frame)
            bpy.context.view_layer.update()
            for subject in plan['subjects']:
                ident=subject['id']
                if ident not in affected:continue
                rig=rigs[ident];sample=samples[ident];target=None;target_id=action_target(sample)
                if target_id=='camera' and scene.camera:target=scene.camera.matrix_world.translation.copy()
                elif target_id in rigs:
                    points=_scene_bounds([rigs[target_id]['root']],scene,'full',include_hidden=True)
                    target=Vector(tuple((min(p[i] for p in points)+max(p[i] for p in points))/2 for i in range(3)))
                    if (sample.get('gesture_action') or sample['action'])=='handshake':
                        other=next(s for s in plan['subjects'] if s['id']==target_id)
                        target=Vector(handshake_goal(sample['position'],samples[target_id]['position'],subject['size'][2],other['size'][2]))
                _scene_apply_proxy_motion(rig,sample,frame,target,plan,ident)
        for ident in affected:_pv_linear([rigs[ident]['root'],*rigs[ident]['parts'].values()])
    after=_scene_overlap_frames(scene,rigs,plan)
    report['unresolved']=scene_overlap_issues(plan,relations=policy.get('relations',[]),measured_frames=after)
    report.update(verified=True,passed=not report['unresolved'],rebaked=sorted(affected),frames=scene.frame_end-scene.frame_start+1)
    if report['changes'] or report['hidden']:report['executionPlan']=plan.copy()
    return report


def _scene_reapply_camera_dependencies(scene, rigs, plan):
    """Reevaluate camera-relative facing and gestures after root/camera repair."""
    import bpy
    facing=[t for t in plan['tracks'] if t.get('faceCamera') and t['action']=='turn']
    targets={t['subject'] for t in plan['tracks'] if t.get('target')=='camera' and t['action'] in ('point','reach')}
    if not facing and not targets:return
    for frame in range(scene.frame_start,scene.frame_end+1):
        scene.frame_set(frame);bpy.context.view_layer.update();time=(frame-1)/24
        for track in facing:
            if not track['start']<=time<track['end']:continue
            root=rigs[track['subject']]['root'];before=sample_track(plan,track['subject'],time)['yaw']
            u=min(1.,(time-track['start'])/max(1/24,track['end']-track['start']-1/24))
            root.rotation_euler.z=_scene_math.radians(face_camera_yaw(root.matrix_world.translation,
                scene.camera.matrix_world.translation,before,u*u*(3-2*u)))
            root.keyframe_insert(data_path='rotation_euler',frame=frame)
        bpy.context.view_layer.update()
        for ident in targets:
            sample=sample_track(plan,ident,time)
            if action_target(sample)=='camera' and (sample.get('gesture_action') or sample['action']) in ('point','reach'):
                sample['yaw']=_scene_math.degrees(rigs[ident]['root'].rotation_euler.z)
                _scene_apply_proxy_motion(rigs[ident],sample,frame,scene.camera.matrix_world.translation.copy(),plan,ident)
    for ident in targets|{t['subject'] for t in facing}:_pv_linear([rigs[ident]['root'],*rigs[ident]['parts'].values()])


def repair_existing_scene_overlaps(plan, previous):
    """Patch an existing project without recreating its objects or materials."""
    import bpy
    from copy import deepcopy
    scene=bpy.context.scene
    old_runtime=previous['serverCorrection'];rigs={}
    for subject in plan['subjects']:
        ident=subject['id'];root=bpy.data.objects.get(old_runtime['objectPositions'][ident]['rootName'])
        if root is None:raise ValueError('Missing existing object: '+ident)
        parts={o.name.removeprefix(ident+'_'):o for o in root.children_recursive if o.type=='MESH'}
        if not parts:raise ValueError('Missing existing geometry: '+ident)
        rigs[ident]={'root':root,'parts':parts,'kind':subject['kind']}
    report=_scene_repair_overlaps(scene,rigs,plan)
    if report['changes'] or report['hidden']:
        old_camera=scene.camera
        samples=_scene_build_camera(scene,rigs,plan)
        if old_camera and old_camera!=scene.camera:bpy.data.objects.remove(old_camera,do_unlink=True)
        _scene_reapply_camera_dependencies(scene,rigs,plan)
    else:samples=old_runtime['cameraSamples']
    report['unresolved']=scene_overlap_issues(plan,relations=(plan.get('overlapPlan') or {}).get('relations',[]),
        measured_frames=_scene_overlap_frames(scene,rigs,plan))
    report['passed']=not report['unresolved']
    result=deepcopy(previous);runtime=result['serverCorrection'];validation=result['declarativeValidation']
    runtime.update(overlapRecovery=report,cameraSamples=samples)
    spatial,environment=_scene_validate_spatial(scene,rigs,plan)
    runtime.update(spatialValidation=spatial,environmentExecution=environment)
    validation.update(spatial=spatial,overlap={k:v for k,v in report.items() if k!='executionPlan'})
    # Composition is remeasured. Action dispatch labels retain their provenance;
    # translating a root is not proof of a newly performed semantic action.
    actions={s['frame']:s.get('actions',[]) for s in old_runtime.get('screenComposition',{}).get('samples',[])}
    runtime['screenComposition']=_scene_capture_composition(scene,rigs,plan,actions)
    visibility=previs_validate_visibility({})
    validation['visibility']=visibility
    projection=json.loads(scene.camera.get('previs_projection_warnings','[]'))
    quality=camera_quality(samples,projection)
    runtime.update(cameraQuality=quality,projectionWarnings=projection)
    validation['camera']={'passed':quality['status']=='matched','issues':quality['issues']}
    for ident,rig in rigs.items():
        for frame,key in ((1,'final'),(scene.frame_end,'motionEnd')):
            scene.frame_set(frame);bpy.context.view_layer.update()
            runtime['objectPositions'][ident][key]=list(rig['root'].matrix_world.translation)
    scene.frame_set(1)
    deferred=_scene_deferred_expressions(plan,rigs)
    runtime['deferredExpressions']=list(old_runtime.get('deferredExpressions',[]))+deferred
    result['deferredExpressions']=runtime['deferredExpressions']
    interactions=validation.get('interactions') or {}
    if report['passed']:
        interactions['issues']=[r for r in interactions.get('issues',[]) if r.get('kind') not in ('body_overlap','body_prop_penetration')]
        interactions['passed']=not interactions['issues']
    interactions['overlapRepairScope']='root translation; other action evidence retained from original execution'
    validation['passed']=all(check.get('passed') is not False for check in validation.values() if isinstance(check,dict)) and not runtime['deferredExpressions']
    return result


def build_declarative_scene(plan, duration, aspect):
    import bpy
    from mathutils import Vector
    scene = bpy.context.scene
    bpy.ops.object.select_all(action='SELECT')
    bpy.ops.object.delete(use_global=False)
    previs_reset_quality_issues()
    scene.frame_start, scene.frame_end, scene.render.fps = 1, int(duration * 24), 24
    scene.render.fps_base = 1
    aw, ah = (int(v) for v in aspect.split(':'))
    scene.render.resolution_x = 640 if aw >= ah else round(640 * aw / ah)
    scene.render.resolution_y = 640 if ah > aw else round(640 * ah / aw)
    scene.render.resolution_percentage = 100
    scene.world = bpy.data.worlds.new('SceneWorld')
    scene.world.color = plan['background']
    _scene_primitive('ENV_floor', 'box', (0, 0, -.12), (120, 120, .2), (.28, .3, .33))
    rigs = {}
    for s in plan['subjects']:
        rig = _scene_build_subject_proxy(s, scene)
        rig['kind'] = s['kind']
        rig['root']['previs_entity_id'] = s['id']
        rig['root']['previs_kind'] = s['kind']
        rig['root']['previs_label'] = s['label']
        rig['root'].scale = s['size']
        rig['root'].location = s['position']
        rigs[s['id']] = rig
    bpy.context.view_layer.update()
    def world_positions():
        bpy.context.view_layer.update()
        return {key: [float(v) for v in rig['root'].matrix_world.translation] for key, rig in rigs.items()}
    created_positions = world_positions()
    interaction_issues={}
    interaction_metrics={'minRootGap':None,'maxHandGoalError':0.,'contactSamples':0,'maxFacingErrorDegrees':0.}
    action_evidence={}
    object_metrics={'handObjectSamples':0,'maxHandObjectError':0.}
    ownership_transitions=[];last_owners={}
    applied_actions={}
    spatial_issues=[];spatial_previous=None
    people_scales={s['id']:s['size'][2] for s in plan['subjects'] if s['kind']=='human'}
    for frame in range(1, scene.frame_end + 1):
        t = (frame - 1) / 24
        samples = {s['id']: sample_track(plan, s['id'], t) for s in plan['subjects']}
        object_state=sample_actor_objects(plan,t) if plan.get('interactionEvents') or any(s.get('heldBy') for s in plan['subjects']) or any(t['action']=='handshake' for t in plan['tracks']) else {'actors':{},'objects':{},'hands':{},'poses':{},'conflicts':[]}
        for conflict in object_state['conflicts']:
            key=json.dumps(conflict,sort_keys=True)
            row=interaction_issues.setdefault(key,{**conflict,'firstFrame':frame,'lastFrame':frame,'frames':0})
            row['lastFrame']=frame;row['frames']+=1
        for actor,row in object_state['actors'].items():
            for key in ('gesture_action','gesture_phase','gesture_seconds','interaction_hand'):
                if key in row:samples[actor][key]=row[key]
        for ident,row in object_state['objects'].items():
            samples[ident]['position']=row['position'];samples[ident]['yaw']=row['yaw']
            if last_owners.get(ident)!=row['owners']:
                ownership_transitions.append({'frame':frame,'time':t,'object':ident,'owners':row['owners'][:],
                                              'mode':row['mode'],'position':row['position'][:]})
                last_owners[ident]=row['owners'][:]
        for actor,goals in object_state['hands'].items():samples[actor]['handGoals']=goals
        for actor,goals in object_state.get('feet',{}).items():samples[actor]['footGoals']=goals
        for actor,pose in object_state['poses'].items():samples[actor]['interaction_crouch']=pose['crouch']
        # Resolve every root before contact targets; actor order cannot affect interaction.
        for s in plan['subjects']:
            rig, sample = rigs[s['id']], samples[s['id']]
            rig['root'].location = sample['position']
            rig['root'].rotation_euler = (0, 0, _scene_math.radians(sample['yaw']))
        bpy.context.view_layer.update()
        contacts=[]
        for s in plan['subjects']:
            rig, sample = rigs[s['id']], samples[s['id']]
            target = None
            target_id = action_target(sample)
            if target_id and target_id != 'camera':
                target_root = rigs[target_id]['root']
                from mathutils import Vector
                target = target_root.matrix_world @ Vector((0, 0, .8))
                if (sample.get('gesture_action') or sample['action']) == 'point':
                    bounds = _scene_bounds([target_root], scene, 'full', include_hidden=True)
                    target = Vector(tuple((min(p[i] for p in bounds) + max(p[i] for p in bounds)) / 2 for i in range(3)))
                    sample['targetResolution'] = 'object_center'
                elif (sample.get('gesture_action') or sample['action']) == 'handshake' and target_id in people_scales:
                    target=Vector(handshake_goal(sample['position'],samples[target_id]['position'],
                                                people_scales[s['id']],people_scales[target_id]))
            if s['kind'] == 'human':
                detailed = _scene_apply_proxy_motion(rig, sample, frame, target, plan, s['id'])
                if detailed and target is not None and (sample.get('gesture_action') or sample['action']) == 'handshake':
                    hand=rig['root'].matrix_world @ rig['parts']['R_Hand'].location
                    contacts.append({'subject':s['id'],'target':target_id,
                        'phase':sample.get('gesture_phase',sample['phase']),'hand':list(hand),'goal':list(target)})
            else:
                _scene_apply_proxy_motion(rig, sample, frame, None, plan, s['id'])
        bpy.context.view_layer.update()
        evaluated={ident:{**samples[ident],
                   'position':list(rigs[ident]['root'].matrix_world.translation),
                   'yaw':_scene_math.degrees(rigs[ident]['root'].rotation_euler.z)} for ident in people_scales}
        for actor,row in evaluated.items():
            for side,goal in object_state.get('feet',{}).get(actor,{}).items():
                actual=rigs[actor]['root'].matrix_world @ rigs[actor]['parts'][side+'_Foot'].location
                error=(actual-Vector(goal)).length
                object_metrics['maxFootPlantError']=max(object_metrics.get('maxFootPlantError',0.),error)
                if error>.025*people_scales[actor]:
                    key='foot-slide:'+actor+':'+side
                    issue=interaction_issues.setdefault(key,{'kind':'foot_plant_gap','subject':actor,'side':side,
                        'firstFrame':frame,'lastFrame':frame,'frames':0,'worstError':0.})
                    issue['lastFrame']=frame;issue['frames']+=1;issue['worstError']=max(issue['worstError'],error)
            for prop in plan['subjects']:
                if prop['kind']!='prop' or is_ground_surface(prop) or prop['size'][2]<.25:continue
                if actor in object_state['objects'].get(prop['id'],{}).get('owners',[]):continue
                position=samples[prop['id']]['position']
                if position[2]>=row['position'][2]+1.8*people_scales[actor]:continue
                obstacle=actor_obstacle(prop,position,.18*people_scales[actor])
                if obstacle_contains(row['position'],obstacle):
                    key='body-prop:'+actor+':'+prop['id']
                    issue=interaction_issues.setdefault(key,{'kind':'body_prop_penetration','subject':actor,
                        'object':prop['id'],'firstFrame':frame,'lastFrame':frame,'frames':0})
                    issue['lastFrame']=frame;issue['frames']+=1
        valid_hands=set()
        for actor,goals in object_state['hands'].items():
            for side,goal in goals.items():
                if goal['weight']<.99:continue
                actual=rigs[actor]['root'].matrix_world @ rigs[actor]['parts'][side+'_Hand'].location
                from mathutils import Vector
                contact=rigs[goal['object']]['root'].matrix_world @ Vector(goal['localContact'])
                error=(actual-contact).length
                prop=next(s for s in plan['subjects'] if s['id']==goal['object'])
                actual_local=rigs[goal['object']]['root'].matrix_world.inverted() @ actual
                surface_error=prop_grip_surface_error(prop['shape'],prop['size'],actual_local)
                if error<=.05 and surface_error<=.08:valid_hands.add((actor,goal['object']))
                if surface_error>.08:
                    key='grip-surface:'+actor+':'+side+':'+goal['object']
                    row=interaction_issues.setdefault(key,{'kind':'prop_grip_surface_gap','subject':actor,'hand':side,
                        'object':goal['object'],'firstFrame':frame,'lastFrame':frame,'frames':0,
                        'worstError':0.,'maximum':.08,'source':'declared_proxy_shape'})
                    row['lastFrame']=frame;row['frames']+=1;row['worstError']=max(row['worstError'],surface_error)
                object_metrics['handObjectSamples']+=1
                object_metrics['maxHandObjectError']=max(object_metrics['maxHandObjectError'],error)
                if error>.05:
                    key='object-contact:'+actor+':'+side+':'+goal['object']
                    row=interaction_issues.setdefault(key,{'kind':'hand_object_gap','subject':actor,'hand':side,
                        'object':goal['object'],'firstFrame':frame,'lastFrame':frame,'frames':0,'worstError':0.,'maximum':.05})
                    row['lastFrame']=frame;row['frames']+=1;row['worstError']=max(row['worstError'],error)
        measured_roots={ident:{'position':list(rig['root'].matrix_world.translation)} for ident,rig in rigs.items()}
        record_action_evidence(plan,t,frame,object_state['objects'],valid_hands,contacts,measured_roots,action_evidence,scope='contacts')
        keys=sorted(evaluated)
        for i,a in enumerate(keys):
            for b in keys[i+1:]:
                ap,bp=evaluated[a]['position'],evaluated[b]['position']
                gap=_scene_math.hypot(ap[0]-bp[0],ap[1]-bp[1])
                previous=interaction_metrics['minRootGap']
                interaction_metrics['minRootGap']=gap if previous is None else min(previous,gap)
        for actor,row in evaluated.items():
            partner=row.get('facing_target')
            if partner in evaluated and row.get('facing_weight',1.)>=.99:
                desired=face_camera_yaw(row['position'],evaluated[partner]['position'],row['yaw'])
                error=abs((desired-row['yaw']+180)%360-180)
                interaction_metrics['maxFacingErrorDegrees']=max(interaction_metrics['maxFacingErrorDegrees'],error)
        for row in contacts:
            if .2<=row['phase']<=.85:
                error=sum((x-y)**2 for x,y in zip(row['hand'],row['goal']))**.5
                interaction_metrics['maxHandGoalError']=max(interaction_metrics['maxHandGoalError'],error)
                interaction_metrics['contactSamples']+=1
        for issue in interaction_frame_issues(evaluated,people_scales,contacts):
            key=json.dumps([issue['kind'],issue.get('subjects'),issue.get('subject'),issue.get('target')])
            row=interaction_issues.setdefault(key,{**issue,'firstFrame':frame,'lastFrame':frame,'frames':0})
            row['lastFrame']=frame;row['frames']+=1
            error=(issue['minimum']-issue['distance'] if issue['kind']=='body_overlap'
                   else issue.get('degrees',issue.get('distance',0)))
            row['worstError']=max(row.get('worstError',0),error)
        applied_actions[frame]=[{'subject':ident,**{k:sample[k] for k in
            ('action','gesture_action','vocal_action','target','gesture_target','vocal_target') if k in sample},
            'evidence':'runtime_dispatch'} for ident,sample in samples.items()]
    for rig in rigs.values():
        _pv_linear([rig['root'], *rig['parts'].values()])
    overlap_recovery=_scene_repair_overlaps(scene,rigs,plan)
    if overlap_recovery['passed']:
        interaction_issues={k:v for k,v in interaction_issues.items() if v.get('kind') not in ('body_overlap','body_prop_penetration')}
    scene.frame_set(1)
    motion_start = world_positions()
    scene.frame_set(scene.frame_end)
    motion_end = world_positions()
    samples = _scene_build_camera(scene, rigs, plan)
    facing_diagnostics = []
    facing_tracks = [t for t in plan['tracks'] if t.get('faceCamera') and t.get('action') == 'turn']
    if facing_tracks:
        from mathutils import Vector
        from bpy_extras.object_utils import world_to_camera_view
        updated_projection = []
        for frame in range(scene.frame_start, scene.frame_end + 1):
            scene.frame_set(frame)
            bpy.context.view_layer.update()
            time = (frame - 1) / 24
            for track in facing_tracks:
                if not track['start'] <= time < track['end']:
                    continue
                root = rigs[track['subject']]['root']
                before = _scene_math.degrees(root.rotation_euler.z)
                u = min(1., (time - track['start']) / max(1 / 24, track['end'] - track['start'] - 1 / 24))
                weight = u * u * (3 - 2 * u)
                after = face_camera_yaw(root.matrix_world.translation, scene.camera.matrix_world.translation, before, weight)
                root.rotation_euler.z = _scene_math.radians(after)
                root.keyframe_insert(data_path='rotation_euler', frame=frame)
                desired = face_camera_yaw(root.matrix_world.translation, scene.camera.matrix_world.translation, after)
                facing_diagnostics.append({'frame': frame, 'subject': track['subject'], 'beforeYaw': before,
                    'afterYaw': after, 'remainingAngle': abs((desired - after + 180) % 360 - 180), 'weight': weight})
            bpy.context.view_layer.update()
            # Facing changes evaluated geometry: do not reuse pre-correction
            # projection evidence as if it measured the final actor orientation.
            shot = samples[frame - scene.frame_start]
            points = _scene_bounds([rigs[key]['root'] for key in shot['focus']], scene, shot['framing'])
            views = [world_to_camera_view(scene, scene.camera, p) for p in points]
            values = [(p.x, p.y, p.z) for p in views]
            issues = _scene_projection_issues(values, shot['framing'])
            if issues:
                updated_projection.append({'frame': frame, 'issues': issues, 'focus': shot['focus'],
                    'framing': shot['framing'], 'measurements': _scene_projection_measurements(values, shot['framing']),
                    'cameraPosition': shot['position'], 'cameraTarget': shot['target'], 'stage': 'after_facing'})
        scene.camera['previs_projection_warnings'] = json.dumps(updated_projection)
        for ident in {t['subject'] for t in facing_tracks}:
            _pv_linear([rigs[ident]['root']])
    # Camera is keyed after character roots. Apply camera-targeted gestures in
    # a second pass against the evaluated camera at each frame.
    camera_targets = {t['subject'] for t in plan['tracks'] if t.get('target') == 'camera' and t.get('action') in ('point', 'reach')}
    if camera_targets:
        for frame in range(scene.frame_start, scene.frame_end + 1):
            scene.frame_set(frame)
            bpy.context.view_layer.update()
            for ident in camera_targets:
                sample = sample_track(plan, ident, (frame - 1) / 24)
                if action_target(sample) == 'camera' and (sample.get('gesture_action') or sample.get('action')) in ('point', 'reach'):
                    sample['yaw'] = _scene_math.degrees(rigs[ident]['root'].rotation_euler.z)
                    _scene_apply_proxy_motion(rigs[ident], sample, frame, scene.camera.matrix_world.translation.copy(), plan, ident)
        for ident in camera_targets:
            _pv_linear([rigs[ident]['root'], *rigs[ident]['parts'].values()])
    # Measure named facing and arm gestures after camera-relative orientation
    # has been applied, using evaluated joints rather than authored action names.
    if any(r['kind'] in ('turn','wave','arms_up') for r in plan.get('actionExpectations',[])):
        for frame in range(scene.frame_start,scene.frame_end+1):
            scene.frame_set(frame);bpy.context.view_layer.update();time=(frame-1)/24
            measured={'camera':{'position':list(scene.camera.matrix_world.translation)}}
            for ident in people_scales:
                rig=rigs[ident];sample=sample_track(plan,ident,time)
                measured[ident]={'position':list(rig['root'].matrix_world.translation),
                    'yaw':_scene_math.degrees(rig['root'].rotation_euler.z),'gesture_hand':sample.get('gesture_hand','R'),
                    'hands':{s:list(rig['parts'][s+'_Hand'].matrix_world.translation) for s in ('L','R')},
                    'shoulders':{s:list(rig['parts'][s+'_Shoulder'].matrix_world.translation) for s in ('L','R')}}
            record_action_evidence(plan,time,frame,{},set(),[],measured,action_evidence,scope='gestures')
    final_overlap=_scene_repair_overlaps(scene,rigs,plan)
    if final_overlap['changes'] or final_overlap['hidden']:
        old_camera=scene.camera
        samples=_scene_build_camera(scene,rigs,plan)
        if old_camera and old_camera!=scene.camera:bpy.data.objects.remove(old_camera,do_unlink=True)
        _scene_reapply_camera_dependencies(scene,rigs,plan)
        overlap_recovery['changes'].extend(final_overlap['changes'])
        overlap_recovery['hidden'].extend(final_overlap['hidden'])
        overlap_recovery['executionPlan']=plan.copy()
    final_issues=scene_overlap_issues(plan,relations=(plan.get('overlapPlan') or {}).get('relations',[]),
        measured_frames=_scene_overlap_frames(scene,rigs,plan))
    overlap_recovery.update(passed=not final_issues,unresolved=final_issues,verified=True)
    camera_recovery=_scene_correct_camera(scene,rigs,plan)
    if camera_recovery['changes']:
        checked_overlap=scene_overlap_issues(plan,relations=(plan.get('overlapPlan') or {}).get('relations',[]),measured_frames=_scene_overlap_frames(scene,rigs,plan))
        overlap_recovery.update(passed=not checked_overlap,verified=True,unresolved=checked_overlap)
    visibility = previs_validate_visibility({})
    visibility, visibility_fallback = _scene_secondary_visibility(scene, rigs, plan, visibility)
    screen_composition = _scene_capture_composition(scene, rigs, plan, applied_actions)
    scene.frame_set(1)
    final_positions = world_positions()
    object_positions = {key: {'rootName': rig['root'].name, 'created': created_positions[key],
                              'afterMotionApplied': motion_start[key], 'motionEnd': motion_end[key],
                              'final': final_positions[key], 'sampleFrame': 1, 'motionEndFrame': scene.frame_end}
                        for key, rig in rigs.items()}
    # Exposed to the existing spatial manifest writer and downstream asset matching.
    globals()['subjects'] = [r['root'] for r in rigs.values()]
    scene['declarative_scene_version'] = 1
    projection=[]
    for frame in range(scene.frame_start,scene.frame_end+1):
        scene.frame_set(frame);time=(frame-1)/24
        index=next((i for i,s in enumerate(plan['scenes']) if time<s['end']),len(plan['scenes'])-1)
        measured=_scene_framing_evaluation(scene,rigs,plan,index,time)
        if measured['issues']:projection.append({'frame':frame,'issues':measured['issues'],'measurements':measured})
        setup=plan['scenes'][index]['camera']
        samples[frame-scene.frame_start].update(_scene_camera_aim(scene.camera,scene,
            _scene_bounds([rigs[k]['root'] for k in setup['focus']],scene,setup['framing'])))
    scene.camera['previs_projection_warnings']=json.dumps(projection)
    scene.frame_set(1)
    quality = camera_quality(samples, projection)
    spatial_validation,executed_environment=_scene_validate_spatial(scene,rigs,plan)
    interactions={'passed':not interaction_issues,'issues':list(interaction_issues.values()),
                  'metrics':{**interaction_metrics,**object_metrics},'ownershipTransitions':ownership_transitions,
                  'source':'evaluated_world_geometry'}
    interactions['actionCoverage']=summarize_action_coverage(plan.get('actionExpectations',[]),action_evidence)
    if interactions['actionCoverage']['status']=='warning':
        interactions['passed']=False
        interactions['issues'].append({'kind':'action_execution_unconfirmed','requirements':[
            r for r in interactions['actionCoverage']['requirements'] if r['status']!='matched']})
    deferred = _scene_deferred_expressions(plan, rigs)
    return {'subjectCount': len(rigs), 'deferredExpressions': deferred, 'declarativeValidation': {
        'passed': overlap_recovery['passed'] and not deferred and bool(visibility.get('passed', True)) and quality['status'] == 'matched' and interactions['passed'] and spatial_validation['passed'],
        'overlap':{k:v for k,v in overlap_recovery.items() if k!='executionPlan'},
        'spatial':spatial_validation,
        'interactions':interactions,
        'visibility': visibility, 'camera': {'passed': quality['status'] == 'matched', 'issues': quality['issues']},
        'framingChecked': True, 'frames': len(samples)},
        'serverCorrection': {'cameraRecovery':camera_recovery,'overlapRecovery':overlap_recovery,'deferredExpressions': deferred, 'objectPositions': object_positions, 'cameraQuality': quality, 'cameraMotionWarnings': json.loads(scene.camera['previs_motion_warnings']),
                             'environmentExecution':executed_environment, 'spatialValidation':spatial_validation,
                             'screenComposition': screen_composition,
                             'secondaryVisibility': visibility_fallback,
                             'facingDiagnostics': facing_diagnostics,
                             'interactionDiagnostics':interactions,
                             'pointingDiagnostics': {key:rig.get('pointingDiagnostics', []) for key,rig in rigs.items() if rig.get('pointingDiagnostics')},
                             'cameraSamples': samples,
                             'projectionWarnings': json.loads(scene.camera.get('previs_projection_warnings', '[]'))},
        'sceneIntervals': [{'start': s['start'], 'end': s['end']} for s in plan['scenes']]}
