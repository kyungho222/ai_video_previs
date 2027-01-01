"""Server-owned Blender renderer for the declarative scene contract.

This file is packaged into a cloud operation, not imported by the web process.
Characters are readable blocking proxies, not finished character assets.
"""


def _scene_primitive(name, shape, position, size, color, parent=None):
    import bpy
    if shape == 'wedge':
        mesh = bpy.data.meshes.new(name)
        mesh.from_pydata([(-.5,-.5,-.5),(.5,-.5,-.5),(.5,.5,-.5),(-.5,.5,-.5),
                          (-.5,.5,.5),(.5,.5,.5)], [],
                         [(0,3,2,1),(3,4,5,2),(0,1,5,4),(0,4,3),(1,2,5)])
        mesh.update()
        obj = bpy.data.objects.new(name,mesh)
        bpy.context.collection.objects.link(obj)
    elif shape == 'sphere':
        bpy.ops.mesh.primitive_uv_sphere_add(segments=12, ring_count=8, radius=.5)
    elif shape == 'cylinder':
        bpy.ops.mesh.primitive_cylinder_add(vertices=12, radius=.5, depth=1)
    else:
        bpy.ops.mesh.primitive_cube_add(size=1)
    if shape != 'wedge':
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
    geometry = animal_geometry(subject['kind'], subject['label'])
    parts = {name: _scene_primitive(subject['id'] + '_' + name, 'sphere', position, size,
                                   subject['color'], root)
             for name, (position, size) in geometry.items()}
    return {'root': root, 'parts': parts, 'animalGeometry': geometry}


def _scene_pose_animal(rig, kind, sample, frame):
    from mathutils import Euler, Vector
    geometry = rig['animalGeometry']
    head = Vector(geometry['head'][0])
    gaze = Euler(tuple(_scene_math.radians(sample.get(key, 0))
                       for key in ('headPitch', 'headRoll', 'headYaw')))
    for name, part in rig['parts'].items():
        position, size = geometry[name]
        if name in ('head', 'nose', 'comb', 'trunk') or name.endswith(('_ear', '_antler')):
            part.location = head + gaze.to_matrix() @ (Vector(position) - head)
            part.rotation_euler = gaze
        elif name.endswith(('_wing', '_leg')):
            angle = animal_gait(kind, name, sample['action'], sample['seconds'])
            if name.endswith('_wing'):
                side = -1 if name.startswith('L') else 1
                half = side * size[0] / 2
                part.location.x = position[0] + half * (_scene_math.cos(angle) - 1)
                part.location.z = position[2] - half * _scene_math.sin(angle)
                part.rotation_euler.y = angle
            else:
                half = size[2] / 2
                part.location.y = position[1] + half * _scene_math.sin(angle)
                part.location.z = position[2] + half * (1 - _scene_math.cos(angle))
                part.rotation_euler.x = angle
        else:
            # Oral reaches add offsets to these parts after posing. Rebuild
            # their rest transforms before solving the next frame.
            part.location = position
            part.rotation_euler = (0., 0., 0.)
        _pv_key(part, frame)


def _scene_ground_animal(rig, floor):
    from mathutils import Vector
    # A nose, neck, or wing moving below its rest height is not a foothold.
    feet = [part for name, part in rig['parts'].items() if name.endswith('_leg')]
    if feet:
        bottom = min((part.matrix_world @ Vector(corner)).z for part in feet for corner in part.bound_box)
        rig['root'].location.z += max(0., floor - bottom)


def _scene_apply_head(parts, sample, crouch, frame, *, center=None, bend=0., root=None):
    if center is not None:
        from mathutils import Euler, Quaternion, Vector
        base=Quaternion((1,0,0),bend)
        angles=(sample.get('headYaw',0.),sample.get('headPitch',0.),sample.get('headRoll',0.))
        if root is not None and sample.get('headWorldAim') is not None:
            yaw,pitch=map(_scene_math.radians,sample['headWorldAim'])
            vector=Vector((-_scene_math.sin(yaw)*_scene_math.cos(pitch),
                            _scene_math.cos(yaw)*_scene_math.cos(pitch),_scene_math.sin(pitch)))
            local=(root.matrix_world.to_quaternion() @ base).inverted() @ vector
            angles=(*scene_gaze_angles(local),angles[2])
        yaw,pitch,roll=map(_scene_math.radians,scene_neck_limits(*angles))
        orientation=base @ Euler((pitch,0,yaw),'XYZ').to_quaternion() @ Quaternion((0,1,0),roll)
        parts['Head'].location=center
        parts['Nose'].location=Vector(center)+orientation @ Vector((0,.13,0))
        for name in ('Head','Nose'):
            part=parts[name]
            part.rotation_euler=orientation.to_euler('XYZ',part.rotation_euler)
            _pv_key(part,frame)
        return tuple(map(_scene_math.degrees,(yaw,pitch,roll)))
    angle=_scene_math.radians(sample.get('headYaw',0))
    for name in ('Head','Nose'):
        parts[name].location.z=1.76-crouch
        parts[name].rotation_euler.z=angle
        if name=='Nose':
            parts[name].location.x=-.13*_scene_math.sin(angle)
            parts[name].location.y=.13*_scene_math.cos(angle)
        _pv_key(parts[name],frame)


def _scene_locomotion(plan,subjects,ident,time,sample):
    terrain_id=sample.get('target') if sample.get('terrainTravel') else sample.get('terrainTarget')
    ground=subjects.get(terrain_id)
    if not ground:
        apply_locomotion_pose(plan,ident,time,sample)
        return
    gradient=ground['size'][2]/ground['size'][1] if scene_prop_key(ground)=='ramp' else 0.
    apply_locomotion_pose(plan,ident,time,sample,lambda x,y:scene_terrain_height(ground,x,y),
                          lambda point,pad:scene_terrain_foot_xy(ground,point,pad),gradient)
    if gradient:
        sample['rampSlope']=(ground['yaw'],gradient)


def _scene_posture_support(plan, subjects, ident, time, sample):
    """Use the existing proxy surface at the authored posture target."""
    action, previous = sample['action'], sample.get('posture')
    if action == 'sit_up':
        action = 'sit'
    relevant = ('sit', 'lie_down', 'lie_prone', 'lean')
    if action not in relevant and previous not in relevant:
        return
    actor = subjects[ident]
    scale = actor['size'][2]
    inherited = sample.get('postureTarget')
    if not inherited and previous in ('sit', 'lie_down', 'lie_prone') and not sample.get('floorSeat'):
        supports = {r['target'] for r in plan.get('spatialContext', {}).get('relations', [])
                    if r.get('kind') == 'supported_by' and r.get('subject') == ident}
        if len(supports) == 1:
            inherited = next(iter(supports))

    current_target = sample.get('target') if action in relevant else inherited
    if action == previous and not current_target:
        current_target = inherited
    for posture, target_id, seat_key in (
            (previous, inherited, 'previousSeatHeight'), (action, current_target, 'seatHeight')):
        support = subjects.get(target_id)
        if posture == 'sit' and not target_id and (sample.get('floorSeat') or seat_key == 'seatHeight'):
            sample[seat_key] = 0.
        if support is None or support['kind'] != 'prop':
            continue
        vehicle_seat = (scene_anchor_definitions(support).get('seat')
                        if posture == 'sit' and scene_prop_key(support)=='car' else None)
        if not vehicle_seat and not scene_support_is_planar(support):
            continue
        origin = _scene_target_position(plan, target_id, time)
        height=(vehicle_seat[2]*support['size'][2] if vehicle_seat else
                support['size'][2]*scene_support_bounds(support)[1][2])
        surface=origin[2]+height
        if posture == 'sit':
            sample[seat_key] = max(0., (surface - sample['position'][2]) / scale)
        elif posture in ('lie_down', 'lie_prone'):
            sample['lyingSurface'] = max(0., surface - sample['position'][2])
    if action != 'lean' and previous != 'lean':
        return
    target_id = current_target if action == 'lean' else inherited
    support = subjects.get(target_id)
    if support is None or support['kind'] != 'prop':
        sample['leanIssue'] = 'lean_support_missing'
        return
    origin = _scene_target_position(plan, target_id, time)
    yaw = _scene_position_heading(plan, target_id, time)
    local = _scene_rotate_xy([a-b for a,b in zip(sample['position'], origin)], -yaw)
    rear = _scene_rotate_xy([0,-1,0], sample['yaw'] - yaw)
    parts = scene_local_prop_parts(support)
    distances = []
    for shape, center, size, _ in parts:
        low = [(c - d/2) * k for c,d,k in zip(center,size,support['size'])]
        high = [(c + d/2) * k for c,d,k in zip(center,size,support['size'])]
        if not low[2] <= local[2] + 1.21 * scale <= high[2]:
            continue
        if shape == 'cylinder':
            # Intersect the rear-facing ray with the column's horizontal section.
            radii = [(high[i]-low[i])/2 for i in (0,1)]
            offset = [(local[i]-(low[i]+high[i])/2)/radii[i] for i in (0,1)]
            direction = [rear[i]/radii[i] for i in (0,1)]
            a = sum(v*v for v in direction)
            b = sum(v*w for v,w in zip(offset,direction))
            c = sum(v*v for v in offset) - 1
            discriminant = b*b - a*c
            if c >= 0 and b < 0 and discriminant >= 0:
                distances.append((-b - _scene_math.sqrt(discriminant)) / (a*scale))
            continue
        if shape != 'box':
            continue
        for axis in (0,1):
            if abs(rear[axis]) < 1e-6:
                continue
            face = high[axis] if rear[axis] < 0 else low[axis]
            distance = (face - local[axis]) / rear[axis]
            offset = local[1-axis] + distance * rear[1-axis]
            if distance >= 0 and low[1-axis] <= offset <= high[1-axis]:
                distances.append(distance / scale)
    if not distances or not .15 <= min(distances) <= .27:
        sample['leanIssue'] = 'lean_support_out_of_reach'
        return
    distance = min(distances)
    low, high = 0., .4
    for _ in range(12):
        angle = (low + high) / 2
        sine, cosine = _scene_math.sin(angle), _scene_math.cos(angle)
        depth = .32 * sine + _scene_math.hypot(.16 * cosine, .34 * sine)
        if depth < distance:
            low = angle
        else:
            high = angle
    sample['leanAngle'] = -(low + high) / 2


def _scene_human_root_height(rig, sample, pose):
    return (pose['jump'] + pose['rootLift'] * rig['root'].scale.z
            + sample.get('lyingSurface', 0.) * pose['supportProgress'])


def _scene_human_root(rig, sample, pose):
    root = rig['root']
    root.location = sample['position']
    root.location.z += _scene_human_root_height(rig, sample, pose)
    root.rotation_euler = (pose['pitch'], 0, _scene_math.radians(sample['yaw']))


def _scene_head_palm(head, action, side):
    from mathutils import Vector
    x,y,z=_HEAD_HAND_OFFSETS[action]
    return head.location+head.rotation_euler.to_quaternion() @ Vector((-x if side=='L' else x,y,z))


def _scene_vocal_grip_weight(intervals, time, duration):
    for start, end in intervals:
        if start <= time < end:
            ease_in = (time - start) / .32
            ease_out = (end - time) / .28 if end < duration else 1.
            return _prop_ease(min(ease_in, ease_out))
    return 0.


def _scene_pin_vocal_prop(scene, prop, actor, side, weight, frame):
    import bpy
    from mathutils import Vector

    root = prop['root']
    grip = prop['anchors']['vocal_grip']
    head = actor['parts']['Head']
    palm = actor['parts']['L_Hand' if side == 'left' else 'R_Hand']
    direction = Vector((0., 0., 1.)).lerp(
        head.matrix_world.to_quaternion() @ Vector((0., -.5, 1.)), weight)
    root.rotation_euler = direction.to_track_quat('Z', 'Y').to_euler()
    bpy.context.view_layer.update()
    root.location += palm.matrix_world.translation - grip.matrix_world.translation
    _pv_key(root, frame)
    bpy.context.view_layer.update()
    points = _scene_bounds([root], scene, 'full')
    return [(min(p[i] for p in points) + max(p[i] for p in points)) / 2
            - palm.matrix_world.translation[i] for i in range(3)]


def scene_arm_can_reach(matrix,shoulder,goal):
    from mathutils import Vector
    reach=(matrix.inverted() @ Vector(goal)-Vector(shoulder)).length
    return reach<=.58+1.e-6


def _scene_key_arm(parts,side,shoulder,hand,wrist,frame,action):
    from mathutils import Vector
    sign=-1 if side=='L' else 1
    pole=(sign,.13,-.52) if action in ('cross_arms','rest_chin','cover_face') else (sign,.2,-.2)
    elbow,hand=(Vector(p) for p in _pv_two_bone(shoulder,hand,.30,.28,pole))
    for name,a,b,radius in (('UpperArm',shoulder,elbow,.055),('LowerArm',elbow,hand,.045)):
        obj=parts[side+'_'+name]
        delta=b-a
        obj.location=(a+b)/2
        obj.scale=(radius,radius,max(.001,delta.length/2))
        obj.rotation_euler=delta.to_track_quat('Z','Y').to_euler()
        _pv_key(obj,frame)
    for name,point in (('Shoulder',shoulder),('Elbow',elbow),('Hand',hand)):
        part=parts[side+'_'+name]
        part.location=point
        if name=='Hand':
            part.rotation_euler=wrist
        _pv_key(part,frame)
    return elbow,hand


def _scene_free_reach_goal(target,bounds,origin,radius):
    """Approach the near side of the evaluated object bounds."""
    from mathutils import Vector
    ray=target-origin
    if not bounds or ray.length<=1e-6:
        return target
    intervals=[]
    for dim in range(3):
        if abs(ray[dim])>1e-8:
            begin=(min(p[dim] for p in bounds)-origin[dim])/ray[dim]
            end=(max(p[dim] for p in bounds)-origin[dim])/ray[dim]
            intervals.append(min(begin,end))
    entry=max(0.,min(1.,max(intervals,default=1.)))
    if entry<=0.:
        return target
    return Vector(origin)+ray*max(0.,entry-radius/ray.length)


def _scene_key_index(index, frame, hand, elbow, target, *, touch=False):
    """Expose the proxy index only while the free hand points."""
    index.hide_render=target is None
    index.keyframe_insert(data_path='hide_render',frame=frame)
    if target is None:
        return None
    aim=target-hand
    forearm=hand-elbow
    if aim.length<1e-7 or forearm.length<1e-7:
        index.hide_render=True
        index.keyframe_insert(data_path='hide_render',frame=frame)
        return None
    direction=aim.normalized()
    axis=forearm.normalized()
    angle=axis.angle(direction)
    limit=_scene_math.radians(100 if touch else 55)
    if angle>limit:
        # Avoid flipping an index back through the wrist.
        direction=axis.lerp(direction,.45).normalized() if angle>_scene_math.radians(179) else axis.slerp(direction,limit/angle)
    if touch:
        length=max(.075,min(.145,aim.length))
        index.location=hand+direction*((.055+length)/2)
        index.scale.z=length-.055
    else:
        index.location=hand+direction*.085
        index.scale.z=.12
    index.rotation_euler=direction.to_track_quat('Z','Y').to_euler()
    _pv_key(index,frame)
    return _scene_math.degrees(direction.angle(aim))


def _scene_apply_human(rig, sample, frame, target=None, *, preserve_root=False):
    from mathutils import Vector
    arm_action=sample.get('gesture_action') or sample['action']
    lowering=arm_action=='lower_arms' and sample.get('gesture_start') is not None
    pose=human_pose({**sample,'gesture_from':None} if lowering else sample)
    reach_goal = None
    hand_side = sample.get('gesture_hand') or 'right'
    resolution = sample.get('targetResolution')
    if resolution == 'supported_placement_goal':
        reach_goal = sample.get('heldHands', {}).get(hand_side)
    elif resolution == 'supported_pickup_goal':
        reach_goal = target
    lowering_now = 0.
    if reach_goal is not None:
        joint = pose['joints'][hand_side[0].upper() + '_Shoulder']
        local_goal = rig['root'].matrix_world.inverted() @ Vector(reach_goal)
        reach_progress = 1. if resolution == 'supported_placement_goal' else min(1., sample['gesture_phase'] * 3)
        low_contact = sample.get('releasePosition') or (resolution == 'supported_pickup_goal' and local_goal.z < .35)
        limit = .73 if sample.get('releasePosition') else .66 if low_contact else .36
        lowering_now = supported_reach_lowering(joint, local_goal, limit=limit) * reach_progress
    if lowering_now or 'supportedLowering' in rig:
        previous_frame, previous_lowering = rig.get('supportedLowering', (frame-1, 0.))
        if previous_frame < frame:
            # Release the temporary knee bend smoothly when the hand clears the surface.
            lowering_now = max(lowering_now, previous_lowering - (frame - previous_frame) * .8 / 24)
        rig['supportedLowering'] = (frame, lowering_now)
        if lowering_now:
            lowered = {**sample, 'locomotionLowering': sample.get('locomotionLowering', 0.) + lowering_now}
            pose = human_pose({**lowered, 'gesture_from': None} if lowering else lowered)
    if rig.get('bodyExpressions'):
        bend, lift, head_pitch = _scene_expression_values(sample)
        _scene_expression_body(sample, pose, bend, lift)
        if 'headYaw' not in sample:
            elapsed=sample.get('expressionSeconds',0)
            unease=sample.get('expressionWeights',{}).get('embarrassed',0)
            sample={**sample,'headPitch':head_pitch,'headYaw':8*unease*_scene_math.sin(6*elapsed)}
    root, parts = rig['root'], rig['parts']
    if lowering:
        interval=sample['gesture_start']
        history=rig.setdefault('loweringOrigins',{})
        if interval not in history:
            history[interval]={side:(parts[side+'_Hand'].location.copy(),tuple(parts[side+'_Hand'].rotation_euler))
                               for side in ('L','R')} if frame>1 else {}
        lower_from=history[interval]
    if not preserve_root:
        _scene_human_root(rig, sample, pose)
        _pv_key(root, frame)
    parts['Torso'].location.z = 1.25 - pose['crouch']
    parts['Pelvis'].location.x = pose['pelvisShift']
    parts['Pelvis'].location.y = pose['pelvisBack']
    parts['Pelvis'].location.z = .93 - pose['crouch']
    lean=Vector((0,0,0))
    if reach := sample.get('mechanismReach'):
        hand, goal = reach
        local = root.matrix_world.inverted() @ Vector(goal)
        shoulder = pose['joints'][('L' if hand=='left' else 'R')+'_Shoulder']
        lean = Vector(upper_body_reach_offset(shoulder,list(local)))
        for side in ('L','R'):
            pose['joints'][side+'_Shoulder']=[a+b for a,b in zip(pose['joints'][side+'_Shoulder'],lean)]
    if sample.get('targetResolution') in ('shared_prop_handover_goal','supported_pickup_goal','free_pickup_goal','supported_placement_goal'):
        hand_name=sample.get('gesture_hand') or 'right'
        goal=(sample.get('heldHands',{}).get(hand_name)
              if sample.get('targetResolution') in ('shared_prop_handover_goal','supported_placement_goal') else target)
        if goal is not None:
            local=root.matrix_world.inverted() @ Vector(goal)
            lean=Vector(upper_body_reach_offset(pose['joints'][('L' if hand_name=='left' else 'R')+'_Shoulder'],list(local)))
            if sample.get('targetResolution') in ('supported_pickup_goal','free_pickup_goal'):
                lean *= min(1., sample.get('gesture_phase', sample['phase']) * 4)
            for side in ('L','R'):
                pose['joints'][side+'_Shoulder']=[a+b for a,b in zip(pose['joints'][side+'_Shoulder'],lean)]
    parts['Torso'].location.x,parts['Torso'].location.y=lean.x,lean.y
    parts['Torso'].location.z+=lean.z
    bend=pose.get('bow',0.)
    hip_z=.93-pose['crouch']
    torso=parts['Torso']
    height=torso.location.z-hip_z
    forward=torso.location.y
    torso.location.y=pose['pelvisBack']+forward*_scene_math.cos(bend)+height*_scene_math.sin(bend)
    torso.location.z=hip_z+height*_scene_math.cos(bend)-forward*_scene_math.sin(bend)
    torso.rotation_euler.x=-bend
    neck_bend=bend*.5 if bend<0 else bend
    neck_height=1.76-pose['crouch']+lean.z-hip_z
    center=(lean.x,pose['pelvisBack']+lean.y*_scene_math.cos(neck_bend)+neck_height*_scene_math.sin(neck_bend),
            hip_z+neck_height*_scene_math.cos(neck_bend)-lean.y*_scene_math.sin(neck_bend))
    _scene_apply_head(parts,sample,pose['crouch'],frame,center=center,bend=-neck_bend)
    _pv_key(parts['Torso'], frame)
    _pv_key(parts['Pelvis'], frame)
    pointing = None
    if target is not None and arm_action == 'point':
        import bpy
        bpy.context.view_layer.update()
        local = root.matrix_world.inverted() @ Vector(target)
        pointing = pointing_goal(list(local), {side:pose['joints'][side+'_Shoulder'] for side in ('L','R')},hand=sample.get('gesture_hand'))
    for side, sign in (('L', -1), ('R', 1)):
        j = pose['joints']
        hand_mesh=parts[side+'_Hand']
        if 'graspRestScale' not in hand_mesh:hand_mesh['graspRestScale']=list(hand_mesh.scale)
        factor=.6 if ('left' if side=='L' else 'right') in sample.get('compactGrips',[]) else 1.
        hand_mesh.scale=[v*factor for v in hand_mesh['graspRestScale']]
        hip, foot = Vector(j[side + '_Hip']), Vector(j[side + '_Foot'])
        if side == sample.get('pedalSide','')[0:1].upper() and sample.get('pedalGoal') is not None:
            target_foot=root.matrix_world.inverted() @ Vector(sample['pedalGoal'])
            foot=foot.lerp(target_foot,_scene_math.sin(_scene_math.pi*sample['phase']))
        shoulder, hand = Vector(j[side + '_Shoulder']), Vector(j[side + '_Hand'])
        wrist=j[side+'_Wrist']
        hand_name='left' if side=='L' else 'right'
        held=sample.get('heldHands',{}).get(hand_name)
        interaction_goal=sample.get('interactionHands',{}).get(hand_name)
        parallel=sample.get('parallelHold') or {}
        desired_hand=None
        anchor_name=None
        local_target=None
        vocal_grip = sample.get('vocalGrips', {}).get(hand_name)
        if held is not None:
            hand=root.matrix_world.inverted() @ Vector(held)
            wrist=(0.,0.,0.)
            if vocal_grip is not None:
                head = parts['Head']
                rest = Vector((sign * .29, .22, 1.23 - pose['crouch']))
                raised = head.location + head.rotation_euler.to_quaternion() @ Vector(
                    (sign * .08, .23, -.23))
                hand = rest.lerp(raised, vocal_grip)
                wrist = (0., sign * .45, 0.)
        elif interaction_goal is not None:
            hand=root.matrix_world.inverted() @ Vector(interaction_goal)
        elif parallel.get('hand')==hand_name and parallel.get('goal') is not None:
            goal=root.matrix_world.inverted() @ Vector(parallel['goal'])
            hand=hand.lerp(goal,min(1.,3*parallel['phase']))
        elif side in sample.get('pairHands',{}):
            hand=root.matrix_world.inverted() @ Vector(sample['pairHands'][side])
        elif ('face' in rig and side=='R' and sample.get('expressionWeights',{}).get('thoughtful')
              and arm_action in ('idle','sit') and not sample.get('gesture_action')):
            hand=hand.lerp(_scene_head_palm(parts['Head'],'rest_chin',side),sample['expressionWeights']['thoughtful'])
        elif lowering and side in lower_from:
            origin,rotation=lower_from[side]
            u=sample.get('gesture_phase',sample['phase']) if scene_arm_uses_side(arm_action,side,sample) else 0.
            weight=u*u*(3-2*u)
            hand=origin.lerp(hand,weight)
            wrist=_scene_mix(rotation,wrist,weight)
        elif arm_action in _HEAD_HAND_OFFSETS and scene_arm_uses_side(arm_action,side,sample):
            desired_hand=_scene_head_palm(parts['Head'],arm_action,side)
            weight=scene_arm_weight(arm_action,sample,sample.get('gesture_seconds',sample['seconds']),
                                    sample.get('gesture_phase',sample['phase']))
            rest=Vector((sign*.32,0,.94-pose['crouch']))
            hand=rest.lerp(desired_hand,weight)
            anchor_name='head'
        elif pointing and side==pointing['side']:
            rest=Vector((sign*.32,0,.94-pose['crouch']))
            blend=min(1.,sample.get('gesture_phase',sample['phase'])*3)
            hand=rest.lerp(Vector(pointing['hand']),blend)
            local_target=local
        elif target is not None and arm_action in ('gesture','wave') and scene_arm_uses_side(arm_action,side,sample):
            local=root.matrix_world.inverted() @ Vector(target)-shoulder
            yaw=_scene_math.atan2(-local.x,local.y)
            yaw=max(-.95,min(.95,yaw))
            offset=hand-shoulder
            hand=shoulder+Vector(_scene_rotate_xy(offset,_scene_math.degrees(yaw)))
        elif side==('L' if sample.get('gesture_hand')=='left' else 'R') and target is not None and arm_action in ('reach','hold','slap'):
            goal=Vector(target)
            if arm_action=='reach' and sample.get('reachBounds'):
                goal=_scene_free_reach_goal(goal,sample['reachBounds'],root.matrix_world @ shoulder,.06*root.scale.x)
            local_target=root.matrix_world.inverted() @ goal
            blend=min(1.,sample.get('gesture_phase',sample['phase'])*3)
            if arm_action=='reach':
                desired_hand=local_target
                anchor_name=sample.get('targetResolution','reach_target')
                rest=Vector((sign*.32,0,.94-pose['crouch']))
                hand=rest.lerp(local_target,blend*blend*(3-2*blend))
            else:
                hand=hand.lerp(local_target,blend)
        knee, foot = (Vector(p) for p in _pv_two_bone(hip, foot, pose['legLength'], pose['legLength'], (0, 1, 0)))
        if pose['kneeBlend']:
            knee = knee.lerp(Vector(j[side + '_Knee']), pose['kneeBlend'])
        elbow,hand=_scene_key_arm(parts,side,shoulder,hand,wrist,frame,arm_action)
        index=parts.get(side+'_Index')
        fingertip=sample.get('interactionTips',{}).get(hand_name)
        contact_goal=root.matrix_world.inverted() @ Vector(fingertip) if fingertip is not None and (held is None or sample.get('operatingGripHand')==hand_name) else None
        aim=local_target if pointing and side==pointing['side'] else contact_goal
        finger_error=_scene_key_index(index,frame,hand,elbow,aim,touch=contact_goal is not None) if index else None
        if pointing and side==pointing['side']:
            desired,actual=local-shoulder,hand-shoulder
            cosine=max(-1.,min(1.,desired.dot(actual)/max(1e-9,desired.length*actual.length)))
            rig.setdefault('pointingDiagnostics',[]).append({
                'frame':frame,'side':side,'targetWorld':list(target),'handWorld':list(root.matrix_world @ hand),
                'directionErrorDegrees':_scene_math.degrees(_scene_math.acos(cosine)),
                'fingerDirectionErrorDegrees':finger_error,'handOccupied':held is not None,
                'contactRequired':False,'targetDistance':pointing['targetDistance'],
                'bodyAvoidanceApplied':pointing['avoidanceApplied'],
                'targetResolution':sample.get('targetResolution','camera_position' if action_target(sample)=='camera' else 'unspecified'),
                'crossesBodyMidline':shoulder.x*hand.x<0})
        if anchor_name:
            rig.setdefault('armEvidence',{}).setdefault(frame,{})[side]={
                'action':arm_action,'anchor':anchor_name,'distance':round(
                    ((root.matrix_world @ hand)-(root.matrix_world @ desired_hand)).length,4)}
        elif held is not None and arm_action in ARM_ACTIONS + ('point','reach','clap'):
            rig.setdefault('armEvidence',{}).setdefault(frame,{})[side]={
                'action':arm_action,'anchor':None,'status':'hand_occupied'}
        for label, a, b, radius in (
            (side + '_UpperLeg', hip, knee, .072), (side + '_LowerLeg', knee, foot, .058),
        ):
            obj = parts[label]
            delta = b - a
            obj.location = (a + b) / 2
            obj.scale = (radius, radius, max(.001, delta.length / 2))
            obj.rotation_euler = delta.to_track_quat('Z', 'Y').to_euler()
            _pv_key(obj, frame)
        for label, point in (('Hip', hip), ('Knee', knee), ('Foot', foot)):
            if side + '_' + label in parts:
                obj = parts[side + '_' + label]
                obj.location = point
                if label == 'Foot':
                    local_yaw=sample.get('locomotionFootYaw',{}).get(side,0.)
                    obj.rotation_euler=(0,0,_scene_math.radians(local_yaw))
                    if sample.get('rampSlope'):
                        ramp_yaw,gradient=sample['rampSlope']
                        normal=_scene_rotate_xy([0,-gradient,1],ramp_yaw-sample['yaw'])
                        tilt=Vector((0,0,1)).rotation_difference(Vector(normal))
                        from mathutils import Quaternion
                        obj.rotation_euler=(tilt @ Quaternion((0,0,1),_scene_math.radians(local_yaw))).to_euler()
                _pv_key(obj, frame)

    if arm_action in ('clap','clasp_hands','cross_arms'):
        evidence=rig.setdefault('armEvidence',{}).setdefault(frame,{})
        if arm_action=='cross_arms':
            for side,other in (('L','R'),('R','L')):
                palm=parts[side+'_Hand'].location
                elbow=parts[other+'_Elbow'].location
                gaps=[]
                for start,end,radius in ((parts[other+'_Shoulder'].location,elbow,.055),
                                         (elbow,parts[other+'_Hand'].location,.045)):
                    direction=end-start
                    u=max(0.,min(1.,(palm-start).dot(direction)/max(1e-8,direction.length_squared)))
                    gaps.append((palm-start-direction*u).length-radius-.063)
                if side not in evidence:
                    evidence[side]={'action':arm_action,'anchor':'opposite_arm',
                                    'distance':round(max(0.,min(gaps))*root.scale.x,4)}
        else:
            left,right=parts['L_Hand'],parts['R_Hand']
            gap=(left.location-right.location).length-left.scale.x-right.scale.x
            evidence['both']={'action':arm_action,'anchor':'palms','gap':round(gap*root.scale.x,4)}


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


def _scene_fit_points(actual_points, transition_points):
    """Fit the visible subject as well as the interpolated transition target."""
    return actual_points if actual_points is transition_points else list(actual_points) + list(transition_points)


def _scene_bounds(roots, scene, framing='full', precise=False):
    import bpy
    from mathutils import Vector
    depsgraph = bpy.context.evaluated_depsgraph_get()
    points = []
    for root in roots:
        if root.get('previs_geometry_role') == 'region':
            continue
        meshes = [o for o in [root, *root.children_recursive] if o.type == 'MESH' and not o.hide_render]
        # Context props need their whole display surface, not a human upper-body crop.
        object_framing = 'full' if root.get('previs_kind') == 'prop' else framing
        selected = _scene_framing_meshes(meshes, object_framing)
        if precise and object_framing=='medium':
            core=[o for o in selected if o.name.rsplit('_',1)[-1] in ('Head','Nose','Torso')]
            selected=core or selected
        head_based = object_framing == 'close' and selected is not meshes
        current = [o.evaluated_get(depsgraph).matrix_world @ Vector(c) for o in selected for c in o.bound_box]
        if not current:
            raise ValueError('visible subject geometry is missing')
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
        if precise:
            points.extend(p for p in current if p.z>=lo.z)
            continue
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


def _scene_head_visible(scene,rig):
    import bpy
    from bpy_extras.object_utils import world_to_camera_view
    head=rig['parts'].get('Head') or rig['parts'].get('head')
    if head is None:return None
    origin=scene.camera.matrix_world.translation
    projection=world_to_camera_view(scene,scene.camera,head.matrix_world.translation)
    if projection.z<=0 or not (0<=projection.x<=1 and 0<=projection.y<=1):
        return False
    direction=head.matrix_world.translation-origin
    hit,_,_,_,obj,_=scene.ray_cast(bpy.context.evaluated_depsgraph_get(),origin,direction.normalized(),distance=max(0,direction.length-.01))
    return not hit or obj in (head,rig['parts'].get('Nose'),rig['parts'].get('nose'))


def _scene_resolve_gaze(scene,rigs,plan):
    """Key head-only gaze from finalized camera, hand-held props and character geometry."""
    import bpy
    from mathutils import Vector
    people={s['id'] for s in plan['subjects'] if s['kind']=='human'}
    reference_points={s['id'] for s in plan['subjects'] if s.get('geometryRole') == 'region'}
    targets={}
    for track in plan['tracks']:
        ident,target=track['subject'],track.get('target')
        if ident in people and scene_is_gaze(track) and track.get('bodyPart')!='body' and target:
            targets.setdefault(ident,set()).add(target)
    for actor in plan['subjects']:
        initial=actor.get('initialState') or {}
        if actor['id'] in people and initial.get('facingPart')=='head' and initial.get('facingTarget'):
            targets.setdefault(actor['id'],set()).add(initial['facingTarget'])
    for shot in plan['scenes']:
        camera = shot['camera']
        if camera.get('directionPolicy', {}).get('stageFront'):
            for ident in camera['focus']:
                if ident in people:
                    targets.setdefault(ident, set()).add('camera')
    if not targets:
        return {}
    anchors={}
    target_ids=set().union(*targets.values()) | targets.keys()
    frames=range(scene.frame_start,scene.frame_end+1)
    for frame in frames:
        scene.frame_set(frame)
        bpy.context.view_layer.update()
        points={}
        for ident in target_ids:
            if ident=='camera':
                points[ident]=scene.camera.matrix_world.translation.copy()
                continue
            rig=rigs.get(ident)
            if ident in reference_points:
                if rig:
                    points[ident] = rig['root'].matrix_world.translation.copy()
                else:
                    time = (frame - scene.frame_start) / 24
                    points[ident] = Vector(linked_root_sample(plan, ident, time)['position'])
                continue
            if not rig:
                continue
            head=rig['parts'].get('Head') or rig['parts'].get('head')
            if head:
                points[ident]=head.matrix_world.translation.copy()
                continue
            corners=_scene_bounds([rig['root']],scene,'full')
            if corners:
                points[ident]=Vector([(min(v[i] for v in corners)+max(v[i] for v in corners))/2 for i in range(3)])
        anchors[frame]=points
    def observe(actor,target,time):
        frame=max(scene.frame_start,min(scene.frame_end,scene.frame_start+round(time*24)))
        positions=anchors[frame]
        if actor in positions and target in positions:
            return positions[actor],positions[target]

    report={}
    for frame in frames:
        scene.frame_set(frame)
        bpy.context.view_layer.update()
        time=(frame-scene.frame_start)/24
        for ident in targets:
            state=sample_track(plan,ident,time,gaze_observer=observe)
            if 'headYaw' not in state:
                continue
            rig=rigs[ident]
            parts=rig['parts']
            bend=parts['Torso'].rotation_euler.x
            gesture=state.get('gesture_action')
            before=({side:_scene_head_palm(parts['Head'],gesture,side) for side in ('L','R')}
                    if gesture in _HEAD_HAND_OFFSETS else {})
            neck=_scene_apply_head(parts,state,0.,frame,center=parts['Head'].location.copy(),
                                  bend=bend*.5 if bend>0 else bend,root=rig['root'])
            for side,anchor in before.items():
                evidence=rig.get('armEvidence',{}).get(frame,{}).get(side,{})
                if not scene_arm_uses_side(gesture,side,state) or evidence.get('status')=='hand_occupied':
                    continue
                tip=_scene_head_palm(parts['Head'],gesture,side)
                weight=scene_arm_weight(gesture,state,state['gesture_seconds'],state['gesture_phase'])
                palm=parts[side+'_Hand']
                _,hand=_scene_key_arm(parts,side,parts[side+'_Shoulder'].location,
                                     palm.location+(tip-anchor)*weight,palm.rotation_euler,frame,gesture)
                evidence['distance']=round(((rig['root'].matrix_world @ hand)-
                                            (rig['root'].matrix_world @ tip)).length,4)
                rig['headContactRekeyed']=True
            row={'motion':state.get('headMotion'),'target':state.get('gazeTarget'),
                 'yaw':round(neck[0],3),'pitch':round(neck[1],3),'roll':round(neck[2],3)}
            if state.get('headUnverified'):
                row['status']='unverified'
            elif state.get('gazeActive') and state.get('gazeTarget'):
                bpy.context.view_layer.update()
                head=parts['Head']
                front=head.matrix_world.to_quaternion() @ Vector((0,1,0))
                origin,target=observe(ident,state['gazeTarget'],state['gazeObservedAt'])
                toward=target-origin
                if toward.length>1e-8:
                    error=_scene_math.degrees(front.angle(toward))
                    row.update(errorDegrees=round(error,3),status='matched' if error<=5 else 'neck_limit_or_target_mismatch')
            rig.setdefault('gazeSamples',{})[frame]=row
            if 'status' in row:
                summary=report.setdefault(ident,{'matched':0,'unverified':0,'neck_limit_or_target_mismatch':0,'maximumErrorDegrees':0.})
                summary[row['status']]+=1
                summary['maximumErrorDegrees']=max(summary['maximumErrorDegrees'],row.get('errorDegrees',0.))
    for ident in targets:
        parts=rigs[ident]['parts']
        _pv_linear([parts['Head'],parts['Nose']])
        if rigs[ident].get('headContactRekeyed'):
            _pv_linear([parts[side+'_'+key] for side in ('L','R')
                        for key in ('UpperArm','LowerArm','Shoulder','Elbow','Hand')])
    return report


def _scene_camera_facing_angle(scene,rig,body=False):
    from mathutils import Vector
    part=(rig['parts'].get('Torso') or rig['parts'].get('body')) if body else (rig['parts'].get('Head') or rig['parts'].get('head'))
    if part is None:return None
    front=part.matrix_world.to_quaternion() @ Vector((0,1,0))
    toward=scene.camera.matrix_world.translation-part.matrix_world.translation
    if body:front.z=toward.z=0
    if min(front.length,toward.length)<1e-8:return None
    return _scene_math.degrees(front.angle(toward))


def _scene_face_angle(scene,rig):
    return _scene_camera_facing_angle(scene,rig)


def _scene_representative_yaw(values, body):
    if not values:return body
    distance=lambda a,b:abs((a-b+180)%360-180)
    middle=min(values,key=lambda a:sum(distance(a,b) for b in values))
    return middle if sum(distance(middle,v)<=20 for v in values)>len(values)/2 else body


def _scene_view_angles(setup, actors):
    """Resolve once per shot from body heading; transient gaze never drives the camera."""
    policy=setup.get('directionPolicy') or {'reference':'world'}
    if policy.get('stageFront'):return [0.]
    if setup.get('_continuousAzimuth') is not None:return [setup['_continuousAzimuth']]
    if setup.get('_interactionFraming') and policy['reference']!='world' and not policy.get('allowOcclusion') and policy.get('frontAnchor')!='body':
        return [(setup['azimuth']+a)%360 for a in (0,30,-30,60,-60,90,-90,120,-120,150,-150,180)]
    if policy['reference']=='world' or not actors:return [setup['azimuth']]
    heading=actors[0]['yaw']
    if policy.get('view') == 'side' and setup['movement'] == 'track':
        heading = actors[0].get('travelBodyYaw', heading)
    if (policy['reference'] == 'subject' and policy.get('frontAnchor') != 'body'
            and (policy.get('view') == 'front' or policy.get('view') == 'side' and setup['framing'] == 'close')):
        heading=actors[0].get('representativeYaw',heading)
    front=(-heading)%360
    view=policy.get('view','front')
    offset=policy.get('offset',180 if view=='back' else 90 if view=='side' else 0)
    seed=(front+offset)%360
    if policy['reference'] == 'subject':
        return [seed, (front - offset) % 360] if view == 'side' and 'offset' not in policy else [seed]
    # Group front is a stage view. Opposing performers have no shared body
    # heading; choosing the first actor silently changes the shot to a side view.
    if policy['reference']=='group' and 'offset' not in policy:seed=setup['azimuth']%360
    offsets=(30,-30,60,-60) if view=='front' else (30,-30,60,-60,90,-90,120,-120,150,-150,180)
    return list(dict.fromkeys([seed]+[(seed+a)%360 for a in offsets]))


def _scene_choose_camera_setup(camera,scene,rigs,setup,envelope,frames,interval=None):
    """Reuse fit calculation and measured rays to select an unobstructed shot direction."""
    import bpy
    from bpy_extras.object_utils import world_to_camera_view
    from mathutils import Vector
    old_frame=scene.frame_current
    group_view = (setup.get('directionPolicy') or {}).get('reference') == 'group'
    moving = setup['movement'] != 'locked'
    if not frames:
        measured_frames = [old_frame]
    elif group_view:
        measured_frames = list(frames)
    elif setup.get('_sizedPropClose') or (setup.get('directionPolicy') or {}).get('propDetail'):
        step = max(1, (frames[-1] - frames[0]) // 16)
        measured_frames = sorted(set((*frames, *range(frames[0], frames[-1], step))))
    elif moving:
        measured_frames = sorted(set([frames[0], *frames, frames[-1]]))
    else:
        measured_frames = sorted(set([frames[0], frames[len(frames)//2], frames[-1]]))
    headings={k:[] for k in setup['focus']}
    body_during_travel = {k: [] for k in setup['focus']}
    prior_positions = {}
    for frame in measured_frames:
        scene.frame_set(frame);bpy.context.view_layer.update()
        for k in setup['focus']:
            head=rigs[k]['parts'].get('Head') or rigs[k]['parts'].get('head')
            if head:
                headings[k].append(_scene_math.degrees(head.matrix_world.to_euler().z))
                if setup['movement'] == 'track' and (setup.get('directionPolicy') or {}).get('view') == 'side':
                    root = rigs[k]['root'].matrix_world
                    position = list(root.translation)[:2]
                    if k in prior_positions and _scene_math.dist(position, prior_positions[k]) >= .025:
                        body_during_travel[k].append(_scene_math.degrees(root.to_euler().z))
                    prior_positions[k] = position
    scene.frame_set(old_frame);bpy.context.view_layer.update()
    actors=[]
    for key in setup['focus']:
        if headings[key]:
            yaw = _scene_math.degrees(rigs[key]['root'].matrix_world.to_euler().z)
            actors.append({'yaw':yaw,'representativeYaw':_scene_representative_yaw(headings[key],yaw),
                           'travelBodyYaw':_scene_representative_yaw(body_during_travel[key],yaw)})
    angles=_scene_view_angles(setup,actors)
    front_subject=(setup.get('directionPolicy') or {}).get('reference')=='subject' and (setup.get('directionPolicy') or {}).get('view')=='front'
    body_front=(setup.get('directionPolicy') or {}).get('frontAnchor')=='body'
    if front_subject:
        if body_front:offsets=(15,-15)
        else:offsets=(15,-15,30,-30,45,-45,60,-60) if setup['framing']=='medium' else (15,-15,30,-30,45,-45)
        angles=list(dict.fromkeys(angles+[(angles[0]+a)%360 for a in offsets]))
    best=None;attempts=[]
    policy = setup.get('directionPolicy') or {}
    adjustable = setup['movement'] in ('locked', 'track', 'handheld') or setup['movement']=='pan' and len(actors)>1
    fixed_full = (setup['movement'] == 'locked' and setup['framing'] == 'full'
                  and policy.get('lockPosition'))
    allow_adjustment = (adjustable and not setup.get('interior')
                        and setup.get('_continuousAzimuth') is None
                        and policy.get('reference', 'world') == 'world'
                        and policy.get('view', 'any') in ('any', 'side', 'front', 'back')
                        and not any(policy.get(flag) for flag in ('allowOcclusion','lockAzimuth',
                                                                  'stageFront','authoredViewPath'))
                        and (not policy.get('lockPosition') or fixed_full))
    candidates = [(angle, setup['elevation']) for angle in angles]
    detail = bool(setup.get('_sizedPropClose'))
    for angle, elevation in candidates:
        candidate={**setup,'azimuth':angle,'end_azimuth':angle+(setup['end_azimuth']-setup['azimuth']),
                   'elevation': elevation}
        position,target=_scene_camera_pose(camera,scene,envelope,candidate,0)
        camera.location=position;camera.rotation_euler=(target-position).to_track_quat('-Z','Y').to_euler()
        score=0.;missing=[];face_errors=[];body_errors=[]
        for frame in measured_frames:
            scene.frame_set(frame)
            if interval:
                bpy.context.view_layer.update()
                current=_scene_bounds([rigs[k]['root'] for k in setup['focus']],scene,setup['framing'])
                phase=max(0,min(1,((frame-1)/24-interval[0])/(interval[1]-interval[0])))
                position,target=_scene_camera_pose(camera,scene,current,candidate,phase)
            camera.location=position;camera.rotation_euler=(target-position).to_track_quat('-Z','Y').to_euler()
            bpy.context.view_layer.update()
            if front_subject and len(setup['focus'])==1 and setup['framing'] in ('close','medium'):
                for key,other in rigs.items():
                    if key in setup['focus'] or 'Head' not in other['parts']:continue
                    views=[world_to_camera_view(scene,camera,p) for p in _scene_bounds([other['root']],scene,'full')]
                    views=[p for p in views if p.z>camera.data.clip_start]
                    if views:
                        width=max(0,min(1,max(p.x for p in views))-max(0,min(p.x for p in views)))
                        height=max(0,min(1,max(p.y for p in views))-max(0,min(p.y for p in views)))
                        score+=width*height*50
            for ident in setup['focus']:
                rig=rigs[ident];head=rig['parts'].get('Head') or rig['parts'].get('head')
                graph = bpy.context.evaluated_depsgraph_get()
                origin = camera.matrix_world.translation
                torso = rig['parts'].get('Torso') or rig['parts'].get('body')
                targets = [('head', head), ('torso', torso)] if torso and setup['framing'] != 'close' else [('head', head)]
                if fixed_full and head is not None:
                    targets.extend((name, rig['parts'][name]) for name in ('L_Foot', 'R_Foot')
                                   if name in rig['parts'])
                if head is None:
                    points = _scene_bounds([rig['root']],scene,'full')
                    targets = [('center', sum(points, Vector((0,0,0))) / len(points))] if points else []
                    if targets:
                        if detail:
                            issues = _scene_projection_issues(
                                [tuple(world_to_camera_view(scene,camera,point)) for point in points], 'close')
                            if issues:
                                score += 25 if issues == ['too_small'] else 100
                                missing.append({'frame': frame, 'subject': ident, 'part': 'projection',
                                                'issues': issues})
                        center = targets[0][1]
                        # Score separated parts of a prop as well as the center so
                        # an angle with a clear silhouette beats one with a tiny gap.
                        front = sorted(points, key=lambda point: (point-origin).length_squared)
                        spread = sorted(front[:max(3,len(front)//2)], key=lambda point: (point-center).length_squared)
                        for point in spread[-3:]:
                            targets.append(('prop_extent', center.lerp(point, .78)))
                for name, part in targets:
                    point = part if name in ('center','prop_extent') else part.matrix_world.translation
                    projection = world_to_camera_view(scene, camera, point)
                    outside = (projection.z <= camera.data.clip_start
                               or not (0 <= projection.x <= 1 and 0 <= projection.y <= 1))
                    blocker = _previs_visibility_blocker(scene, graph, camera, rig['root'], origin, point)
                    if outside or (blocker and not policy.get('allowOcclusion')):
                        score += 15 if name == 'prop_extent' else 30 if name == 'torso' else 100
                        missing.append({'frame':frame,'subject':ident,'part':name,'occluder':blocker})
                if body_front:
                    body_angle=_scene_camera_facing_angle(scene,rig,body=True)
                    if body_angle is not None:
                        score+=body_angle*.01+max(0,body_angle-30)*10
                        body_errors.append(round(body_angle,3))
                    continue
                face=_scene_face_angle(scene,rig)
                # Group interaction may require profiles, but avoid backs when a clear side exists.
                if face is not None:
                    score+=max(0,face-95)*.1
                    if front_subject:score+=face*.01+max(0,face-70)*10
                    face_errors.append(round(face,3))
        if detail:
            score += abs(elevation - setup['elevation']) * .01 + abs((angle - setup['azimuth'] + 180) % 360 - 180) * .01
        attempts.append({'azimuth':round(angle,3),'elevation':round(elevation,3),'score':round(score,4),'blocked':missing,'faceAngles':face_errors,
                         **({'bodyAngles':body_errors} if body_front else {})})
        if best is None or score<best[0]-1e-6:best=(score,candidate)
        if len(attempts) == 1 and missing and allow_adjustment:
            offsets = ((15, -15, 30, -30, 45, -45, 65, -65, 90, -90, 120, -120, 180)
                       if policy.get('view', 'any') == 'any' else (10, -10, 20, -20))
            if fixed_full:
                offsets = tuple(offset for offset in offsets if abs(offset) <= 30)
            if detail:
                elevations = [min(65., elevation + step) for step in (16., 32., 48.)] if -2 <= elevation <= 12 else []
                offsets = (15, -15, 30, -30, 50, -50)
                candidates.extend((angle + offset, elevation) for offset in offsets)
                candidates.extend((angle + offset, height) for height in elevations for offset in (0, 25, -25, 50, -50))
            else:
                candidates.extend((angle + offset, elevation) for offset in offsets)
        if not missing and (score <= 1e-6 or detail and score < 2.):
            break
    scene.frame_set(old_frame);bpy.context.view_layer.update()
    selected=best[1]
    return selected,{'reference':(setup.get('directionPolicy') or {}).get('reference','world'),
        'requestedAzimuth':setup['azimuth'],'resolvedAzimuth':selected['azimuth'],
        'sampleFrames':measured_frames,'representativeHeadings':actors,'attempts':attempts,'objectTransformsChanged':False}


def _scene_measured_support(scene, rig, subject):
    import bpy
    from mathutils import Vector
    depsgraph=bpy.context.evaluated_depsgraph_get()
    points=[]
    for index in scene_support_part_indices(subject):
        mesh=rig['parts'].get('part_'+str(index))
        if mesh is None or mesh.hide_render:continue
        evaluated=mesh.evaluated_get(depsgraph)
        points.extend(evaluated.matrix_world @ Vector(c) for c in evaluated.bound_box)
    if not points:return None
    low=[min(p[i] for p in points) for i in range(3)]
    high=[max(p[i] for p in points) for i in range(3)]
    rotation=rig['root'].matrix_world.to_euler()
    return {'height':float(high[2]),'footprint':surface_xy_hull(points),
            'bounds':{'min':low,'max':high},
            'planar':scene_support_is_planar(subject),
            'horizontal':abs(rotation.x)<1e-4 and abs(rotation.y)<1e-4,
            'evidence':'evaluated_support_meshes'}


def _scene_focus_support_height(scene, rigs, plan, focus):
    bases, surfaces = [], []
    for subject in plan['subjects']:
        if subject['kind'] == 'prop':
            root = rigs[subject['id']]['root']
            surface=_scene_measured_support(scene,rigs[subject['id']],subject)
            if surface and surface['horizontal'] and surface['planar']:
                surfaces.append((surface['bounds']['min'],surface['bounds']['max']))
    if not surfaces:
        return -.02
    for subject in plan['subjects']:
        if subject['id'] in focus and subject['kind'] != 'prop':
            rig=rigs[subject['id']]
            state=sample_track(plan,subject['id'],(scene.frame_current-1)/24)
            anchor=rig['parts'].get('Pelvis') if state.get('posture')=='sit' or state['action']=='sit' else None
            bases.append(list((anchor or rig['root']).matrix_world.translation))
    return _scene_support_floor(bases, surfaces)


def _scene_pan_focus(scene, rigs, setup, beat, policy, time, points):
    from mathutils import Vector
    pan_target = policy.get('panTarget') if setup['movement'] == 'pan' else None
    pan_destination = None
    if pan_target in rigs:
        destination = _scene_bounds([rigs[pan_target]['root']], scene, setup['framing'])
        pan_destination = Vector(tuple((min(p[i] for p in destination) +
                                        max(p[i] for p in destination))/2 for i in range(3)))
        duration = beat['end'] - beat['start']
        phase = min(1., max(0., (time-beat['start']) / (duration * (.72 if policy.get('panSettleEarly') else .9))))
        points = [Vector(p) for p in blend_camera_bounds(points, destination, phase*phase*(3-2*phase))]
    return points, pan_destination


def _scene_pan_look_at(points):
    from mathutils import Vector
    # A pan rotates about a fixed camera origin to follow the focus geometry.
    low = Vector(tuple(min(p[i] for p in points) for i in range(3)))
    high = Vector(tuple(max(p[i] for p in points) for i in range(3)))
    target = (low + high) / 2
    return target


def _scene_camera_azimuth(setup, phase):
    angle = setup['azimuth']
    if setup['movement'] == 'orbit' or (setup.get('directionPolicy') or {}).get('authoredViewPath'):
        angle += (setup['end_azimuth'] - angle) * phase
    return angle


def _scene_camera_pull(distance, phase):
    return distance * (1. + .3 * phase)


def _scene_camera_pose(camera, scene, points, setup, phase):
    from mathutils import Vector
    low = Vector(tuple(min(p[i] for p in points) for i in range(3)))
    high = Vector(tuple(max(p[i] for p in points) for i in range(3)))
    target = (low + high) / 2
    angle = _scene_camera_azimuth(setup, phase)
    az, el = _scene_math.radians(angle), _scene_math.radians(setup['elevation'])
    # +Y is the subject's visible front. Zero azimuth looks from +Y toward the subject.
    outward = Vector((_scene_math.sin(az) * _scene_math.cos(el),
                      _scene_math.cos(az) * _scene_math.cos(el), _scene_math.sin(el)))
    rotation = (-outward).to_track_quat('-Z', 'Y')
    inverse = rotation.inverted()
    corners = camera.data.view_frame(scene=scene)
    tan_x = max(abs(p.x / p.z) for p in corners)
    tan_y = max(abs(p.y / p.z) for p in corners)
    margin = .70 if setup['framing'] == 'wide' or len(setup['focus']) > 2 else .86
    detail = (setup.get('directionPolicy') or {}).get('propDetail')
    sized_prop = setup.get('_sizedPropClose')
    if detail or sized_prop:
        margin = .92
    distance = max(.025, camera.data.clip_start * 2) if sized_prop else .20 if detail else .5
    for p in points:
        local = inverse @ (p - target)
        distance = max(distance, local.z + abs(local.x) / (tan_x * margin),
                       local.z + abs(local.y) / (tan_y * margin))
    if setup['movement'] == 'push':
        distance *= 1.3 - .3 * phase
    elif setup['movement'] == 'pull':
        distance = _scene_camera_pull(distance, phase)
    return target + outward * distance, target


def _scene_tilt_pose(position, target, setup, phase):
    from mathutils import Vector

    if setup['movement'] != 'tilt':
        return position,target
    angle = _scene_math.radians((setup.get('end_elevation',setup['elevation'])-setup['elevation'])*phase)
    ray = target-position
    planar = _scene_math.hypot(ray.x,ray.y)
    if planar <= 1e-7:
        return position,target
    pitch = _scene_math.atan2(ray.z,planar)+angle
    horizontal = ray.length*_scene_math.cos(pitch)/planar
    return position,position+Vector((ray.x*horizontal,ray.y*horizontal,ray.length*_scene_math.sin(pitch)))


def _scene_camera_apertures(prior, destination, stage):
    from mathutils import Vector

    def rooms_at(point):
        return {name for name, rect in stage['rooms'].items()
                if rect[0] - 1e-5 <= point.x <= rect[2] + 1e-5
                and rect[1] - 1e-5 <= point.y <= rect[3] + 1e-5}

    origin, goal = rooms_at(prior), rooms_at(destination)
    waypoints = []
    if origin and goal and not origin & goal:
        pending = [(room, []) for room in sorted(origin)]
        seen = set(origin)
        while pending:
            room, connections = pending.pop(0)
            if room in goal:
                for opening in connections:
                    a, b = map(Vector, opening['aperture'])
                    center = ((a + b) * .5).to_3d()
                    low, high = opening['vertical']
                    if high - low <= .18:
                        return None
                    center.z = min(high - .18, max(low + .18, min(destination.z, low + (high - low) * .72)))
                    waypoints.append(center)
                break
            for opening in stage.get('connections', ()):
                other = opening['to'] if opening['from'] == room else opening['from'] if opening['to'] == room else None
                if other is not None and other not in seen:
                    seen.add(other)
                    pending.append((other, [*connections, opening]))
        else:
            return None
    return waypoints


def _scene_connected_camera_step(prior, destination, stage, distance):
    # Spend the frame distance along the room graph and physical apertures.
    if prior is None:
        return destination
    waypoints = _scene_camera_apertures(prior, destination, stage)
    if waypoints is None:
        return prior.copy()
    point = prior.copy()
    for goal in [*waypoints, destination]:
        delta = goal - point
        length = delta.length
        if length > distance:
            return point + delta * (distance / length)
        distance -= length
        point = goal
    return point


def _inside_single_room_camera(position, target, rooms, *, margin=.20):
    # Keep the authored view ray and enter the visible room before exposing a
    # best-effort fit. A clamped coordinate could flip a side/rear shot.
    if len(rooms) != 1:
        return None
    left, bottom, right, top = next(iter(rooms.values()))
    usable = ((left + margin, right - margin), (bottom + margin, top - margin))
    if not all(low < target[axis] < high for axis, (low, high) in enumerate(usable)):
        return None
    fractions = [1.]
    for axis, (low, high) in enumerate(usable):
        delta = position[axis] - target[axis]
        if delta:
            bound = high if delta > 0 else low
            fractions.append((bound - target[axis]) / delta)
    fraction = min(fractions)
    if fraction >= 1. or fraction <= 0.:
        return None
    fixed = [end + (start - end) * fraction for start, end in zip(position, target)]
    return fixed if sum((fixed[i] - target[i]) ** 2 for i in range(2)) >= .35 ** 2 else None


def _scene_connected_camera_pose(scene, camera, position, target, points, stage, prior, *, keep_angle,
                                  focus_roots=(), destination_rooms=(), preferred=None, previous_ray=None, rear_track=None,
                                  heads_only=False, outside_points=(), path_probes=(), static_occluders=(),
                                  minimum_lens=None, preferred_only=False):
    """Fit inside the set, with a limited angle search only for inferred views."""
    from bpy_extras.object_utils import world_to_camera_view
    from mathutils import Quaternion, Vector
    import bpy

    graph = bpy.context.evaluated_depsgraph_get()

    def wall_between(start, finish, margin, *, through_props=False):
        ray = finish - start
        if ray.length <= margin:
            return False
        direction = ray.normalized()
        origin = start
        for _ in range(20):
            remaining = (finish - origin).dot(direction) - margin
            if remaining <= .001:
                break
            hit, point, _, _, obj, _ = scene.ray_cast(graph, origin, direction, distance=remaining)
            if not hit:
                break
            if obj.name.startswith('ENV_wall_') or through_props and obj.name in static_occluders:
                return True
            if not through_props:
                return False
            origin = point + direction * .002
        return False

    def inside_set(candidate):
        x, y, z = candidate
        if z < .15:
            return False
        if any(rect[0] + .08 < x < rect[2] - .08 and rect[1] + .08 < y < rect[3] - .08
               for rect in stage['rooms'].values()):
            return True
        for opening in stage.get('connections', ()):
            a, b = opening['aperture']
            width_axis = 0 if a[0] != b[0] else 1
            seam_axis = 1 - width_axis
            low, high = sorted((a[width_axis], b[width_axis]))
            if (abs(candidate[seam_axis] - a[seam_axis]) <= .085
                    and low + .08 < candidate[width_axis] < high - .08
                    and opening['vertical'][0] + .08 < z < opening['vertical'][1] - .08):
                return True
        return False

    has_connections = bool(stage.get('connections'))
    intended_lens = camera.data.lens
    offset = position - target
    angles = (0,) if keep_angle else (0, 18, -18, 36, -36, 60, -60, 90, -90, 120, -120, 180)
    probes = []
    for root in focus_roots:
        if root.get('previs_geometry_role') == 'region':
            continue
        visible_parts = ('Head',) if heads_only else ('Head', 'Torso')
        parts = [obj for obj in root.children_recursive if obj.name.rsplit('_', 1)[-1] in visible_parts]
        if parts:
            probes.extend((root, part.matrix_world.translation.copy()) for part in parts)
        else:
            bounds = _scene_bounds([root], scene, 'full')
            if bounds:
                probes.append((root, sum(bounds, Vector((0., 0., 0.))) / len(bounds)))
    tested = set()

    def evaluate(candidate, recenter=False, passage=False):
        if has_connections and prior is not None:
            candidate = _scene_connected_camera_step(prior, candidate, stage, .12)
        if rear_track is not None:
            actor, forward = rear_track
            offset_xy = Vector((candidate.x-actor.x, candidate.y-actor.y, 0.))
            if offset_xy.length < .35 or offset_xy.normalized().dot(forward) > -.57:
                return None
        if destination_rooms and not any(rect[0] < candidate.x < rect[2] and rect[1] < candidate.y < rect[3]
                                         for rect in destination_rooms):
            return None
        aim = target
        if recenter and points:
            directions = [(point - candidate).normalized() for point in points if (point - candidate).length > .01]
            if directions:
                middle = Vector([(min(ray[axis] for ray in directions) + max(ray[axis] for ray in directions)) / 2
                                 for axis in range(3)])
                if middle.length > .01:
                    aim = candidate + middle.normalized() * (target - candidate).length
        if has_connections and previous_ray is not None:
            ray = aim - candidate
            if ray.length <= .01:
                return None
            forward = ray.normalized()
            turn = previous_ray.angle(forward)
            limit = _scene_math.radians(4.)
            if turn > limit:
                rotation = previous_ray.rotation_difference(forward)
                forward = Quaternion().slerp(rotation, limit / turn) @ previous_ray
                aim = candidate + forward * ray.length
        key = tuple(round(value, 4) for value in (*candidate, *aim))
        if key in tested:
            return None
        tested.add(key)
        if not inside_set(candidate):
            return None
        if ((not recenter and wall_between(candidate, aim, .05))
                or prior is not None and wall_between(prior, candidate, 0)):
            return None
        if any(wall_between(candidate, point, .05, through_props=True) for point in path_probes):
            return None
        if any(_previs_visibility_blocker(scene, graph, camera, root, candidate, point) for root, point in probes):
            return None
        camera.location = candidate
        camera.rotation_euler = (aim - candidate).to_track_quat('-Z', 'Y').to_euler()
        camera.data.lens = intended_lens
        bpy.context.view_layer.update()
        projections = [world_to_camera_view(scene, camera, point) for point in points]
        if any(projection.z <= camera.data.clip_start for projection in projections):
            return None
        excursion = max((max(abs(point.x - .5), abs(point.y - .5)) for point in projections), default=.48)
        if excursion > .48:
            lens = intended_lens * .479 / excursion
            if lens < max(minimum_lens or 0., 6. if passage else 12.):
                return None
            camera.data.lens = lens
            bpy.context.view_layer.update()
            projections = [world_to_camera_view(scene, camera, point) for point in points]
        if all(.02 <= point.x <= .98 and .02 <= point.y <= .98 for point in projections):
            if outside_points:
                departure = [world_to_camera_view(scene, camera, point) for point in outside_points]
                if (not all(point.z > camera.data.clip_start for point in departure)
                        or not (max(point.x for point in departure) < -.005 or
                                min(point.x for point in departure) > 1.005)):
                    return None
            return candidate, camera.data.lens, aim
        return None

    if preferred is not None:
        crossing = bool(stage.get('connections')) and (preferred - position).length < .001 and prior is not None
        approaches = [preferred]
        if crossing:
            # Near the opening, a direct diagonal can run into the performer
            # before the camera has room to turn. Try lateral moves first if
            # the straight advance cannot keep both subjects in frame.
            for axis in sorted(range(3), key=lambda axis: -abs(preferred[axis] - prior[axis])):
                point = prior.copy()
                point[axis] = preferred[axis]
                approaches.append(point)
            approaches.append(prior)
        for candidate in approaches:
            for recenter in (False, True):
                fitted = evaluate(candidate, recenter, crossing)
                if fitted:
                    return fitted
    if preferred_only:
        return None
    factors = (1., .84, .72, .60, .50, .41, .33, .26, .20)
    if destination_rooms:
        factors = (1., 1.25, 1.5, 1.8, 2.2, 2.7, *factors[1:])
    for angle in angles:
        ray = Vector(_scene_rotate_xy(offset, angle))
        for factor in factors:
            fitted = evaluate(target + ray * factor)
            if fitted:
                return fitted
    if destination_rooms:
        candidates = [Vector((lo_x + x * (hi_x - lo_x), lo_y + y * (hi_y - lo_y), height))
                      for lo_x, lo_y, hi_x, hi_y in destination_rooms
                      for x in (.15, .32, .5, .68, .85) for y in (.15, .32, .5, .68, .85)
                      for height in (1.2, 1.55, 1.85)]
        for candidate in sorted(candidates, key=lambda point: (point - position).length_squared):
            fitted = evaluate(candidate, recenter=True)
            if fitted:
                return fitted
    if not keep_angle:
        # A continuous move that passes through a narrow opening may need to
        # finish its approach along the actual aperture before it can reframe.
        backups = [prior] if prior is not None else []
        for opening in stage.get('connections', ()):
            a, b = map(Vector, opening['aperture'])
            middle = (.5 * (a+b)).to_3d()
            middle.z = min(opening['vertical'][1]-.18, max(1.45, opening['vertical'][0]+.18))
            axis = 0 if a.x == b.x else 1
            for distance in (.12, -.12, .37, -.37, .75, -.75):
                candidate = middle.copy()
                candidate[axis] += distance
                backups.append(candidate)
        reference = prior if prior is not None else position
        for candidate in sorted(backups, key=lambda pose: ((pose-reference).length_squared, (pose-position).length_squared)):
            fitted = evaluate(candidate)
            if fitted:
                return fitted
    if not has_connections and not keep_angle:
        heights = (1.25, 1.65, 2.2) if heads_only else (1.25, 1.65)
        for lo_x, lo_y, hi_x, hi_y in stage['rooms'].values():
            local = [Vector((lo_x + u*(hi_x-lo_x), lo_y + v*(hi_y-lo_y), z))
                     for u in (.13, .34, .5, .66, .87) for v in (.13, .34, .5, .66, .87)
                     for z in heights]
            for candidate in sorted(local, key=lambda point: (point-position).length_squared):
                if (candidate-target).angle(offset) > _scene_math.radians(70. if heads_only else 40.):
                    continue
                if fitted := evaluate(candidate):
                    return fitted
    return None


def _scene_passage_follow_pose(track, root):
    # Follow the sampled performer along the same clear doorway centerline.
    from mathutils import Vector

    passage = track['passage']
    delta = Vector(passage['endPosition']) - Vector(passage['startPosition'])
    delta.z = 0.
    if delta.length <= .05:
        return None
    actor = root.matrix_world.translation
    position = actor - delta.normalized() * .82
    position.z = max(.3, actor.z + 1.45)
    return position, (actor, delta.normalized())


def _scene_fit_prop_macro(scene, camera, root, position):
    """Re-fit the prop after room-constrained camera placement changes lens or aim."""
    import bpy
    from bpy_extras.object_utils import world_to_camera_view
    from mathutils import Vector

    points = _scene_bounds([root], scene, 'full')
    target = Vector(tuple((min(point[i] for point in points) + max(point[i] for point in points)) / 2
                          for i in range(3)))
    if (target - position).length <= .02:
        return None
    original_rotation = camera.rotation_euler.copy()
    camera.rotation_euler = (target - position).to_track_quat('-Z', 'Y').to_euler()
    bpy.context.view_layer.update()
    views = [world_to_camera_view(scene, camera, point) for point in points]
    if any(view.z <= camera.data.clip_start for view in views):
        camera.rotation_euler = original_rotation
        bpy.context.view_layer.update()
        return None
    extent = max(max(abs(view.x - .5), abs(view.y - .5)) for view in views)
    if extent > .005:
        camera.data.lens = min(200., camera.data.lens * .42 / extent)
        bpy.context.view_layer.update()
    return target


def _scene_rear_gait_pose(scene, camera, rig, position, target, points, floor, previous_offset,
                          pull_phase=None, forecast_delta=None, prior=None, stage=None):
    """Clear foreground obstructions without orbiting away from the rear shot."""
    import bpy
    from bpy_extras.object_utils import world_to_camera_view
    from mathutils import Vector

    root = rig['root']
    parts = [(name, rig['parts'][name].matrix_world.translation.copy())
             for name in ('Head', 'Torso', 'L_Foot', 'R_Foot') if name in rig['parts']]
    if len(parts) != 4:
        return position, None, None
    root_height = root.matrix_world.translation.z
    graph = bpy.context.evaluated_depsgraph_get()
    ray = position - target
    run = ray.xy.length
    if run < .32:
        return position, None, None
    lens = camera.data.lens

    def outside_distance(candidate):
        return max(0., *(max(floor[i] + .08 - candidate[i], candidate[i] - floor[i+2] + .08)
                         for i in (0, 1))) if floor else 0.

    def evaluate(offset, *, transition=False):
        distance, height = offset
        candidate = target + Vector((ray.x * distance, ray.y * distance, ray.z + height))
        # If the original camera is outside the stage, a bounded move toward
        # the stage can start outside it. A proposed destination still fits inside.
        if offset != (1., 0.) and outside_distance(candidate) > (
                outside_distance(position) + 1e-6 if transition else 0.):
            return None
        if (distance * run < .45 or candidate.z < root_height + .20
                or abs(candidate.z - target.z) > .90 * distance * run):
            return None
        camera.location = candidate
        camera.rotation_euler = (target - candidate).to_track_quat('-Z', 'Y').to_euler()
        camera.data.lens = max(10., lens * (candidate - target).length / ray.length)
        bpy.context.view_layer.update()
        projections = [world_to_camera_view(scene, camera, point) for point in points]
        if not projections or any(p.z <= camera.data.clip_start for p in projections):
            return None
        fit = max(max(abs(p.x - .5), abs(p.y - .5)) for p in projections)
        if fit > .48 and offset != (1., 0.):
            camera.data.lens = max(10., camera.data.lens * .478 / fit)
            bpy.context.view_layer.update()
            if any(not (.01 <= view.x <= .99 and .01 <= view.y <= .99)
                   for view in (world_to_camera_view(scene, camera, point) for point in points)):
                return None
        blockers = {name: blocker for name, point in parts
                    if (blocker := _previs_visibility_blocker(scene, graph, camera, root, candidate, point))}
        return candidate, camera.data.lens, visibility_score(blockers), blockers

    def visibility_score(blockers):
        return 8 * (2 - sum(name in blockers for name in ('Head', 'Torso'))) + 2 - sum(
            name in blockers for name in ('L_Foot', 'R_Foot'))

    def anticipated(fit):
        if forecast_delta is None or forecast_delta.length < .10:
            return fit[2]
        future = {name for name, point in parts if _previs_visibility_blocker(
            scene, graph, camera, root, fit[0] + forecast_delta, point + forecast_delta)}
        return visibility_score(future)

    original = (1., 0.)
    base = evaluate(original)
    offset, best = original, base
    def score(fit):
        # Resolve torso/head visibility now, then anticipate blocking before
        # trying to improve the current view of the feet.
        return (fit[2] // 8, anticipated(fit), fit[2]) if fit else (-1, -1, -1)

    best_score = score(best)
    if best_score != (2, 18, 18):
        options = [previous_offset] if previous_offset is not None else []
        for distance in (.88, .76, .64, .52, .42, .33, .26):
            options.extend((distance, height) for height in (0., .20, .40, -.20, .65))
        if base is None or min(base[2], best_score[1]) < 16:
            options.extend((distance, height) for distance in (.88, .72, .53, .35, .23, .16)
                           for height in (.95, 1.30, 1.65, -.45, -.70))
        for option in options:
            fitted = evaluate(option)
            candidate_score = score(fitted)
            if candidate_score > best_score:
                offset, best, best_score = option, fitted, candidate_score
                if best_score == (2, 18, 18):
                    break
    previous = previous_offset or original
    if offset != previous and best:
        delta = ((offset[0]-previous[0])*run, offset[1]-previous[1])
        distance = _scene_math.hypot(*delta)
        if distance > .14:
            intermediate = tuple(a+(b-a)*.14/distance for a,b in zip(previous, offset))
            fitted = evaluate(intermediate, transition=True)
            # Never jump to clear a foot. A remaining foreground obstruction
            # is measured honestly while the bounded camera move continues.
            if fitted:
                offset, best = intermediate, fitted
            elif (held := evaluate(previous, transition=True)) is not None:
                offset, best = previous, held
    position = best[0] if best else position
    lens = best[1] if best else lens
    blockers = best[3] if best else {}
    pull_measurement = None
    if pull_phase is not None and best and not ({'Head', 'Torso'} & blockers.keys()):
        clear_ray = position - target
        base_distance = clear_ray.length
        scale = 1 + .45 * pull_phase
        distance_scale = 1.
        # Retreat through consecutive clear poses on the same ray. If scenery
        # limits the dolly, use focal length for the remaining widening.
        for step in range(1, 9):
            ratio = 1 + (scale - 1) * step / 8
            trial = target + clear_ray * ratio
            if floor and all(floor[i]+.08 <= position[i] <= floor[i+2]-.08 for i in (0, 1)) and not all(
                    floor[i]+.08 <= trial[i] <= floor[i+2]-.08 for i in (0, 1)):
                break
            trial_blockers = {name: blocker for name, point in parts
                              if (blocker := _previs_visibility_blocker(scene, graph, camera, root, trial, point))}
            if trial_blockers.keys() - blockers.keys():
                break
            distance_scale = ratio
            blockers = trial_blockers
        position = target + clear_ray * distance_scale
        lens = max(8., lens * distance_scale / scale)
        pull_measurement = {'phase': pull_phase, 'baseDistance': base_distance,
                            'distance': (position - target).length, 'lens': lens}
    if prior is not None and (position - prior).length > .24:
        unconstrained = position
        if stage and stage.get('connections'):
            position = _scene_connected_camera_step(prior, position, stage, .24)
        else:
            position = prior.lerp(position, .24 / (position - prior).length)
        old_distance = (unconstrained - target).length
        if old_distance > .01:
            lens = max(8., lens * (position - target).length / old_distance)
        blockers = {name: blocker for name, point in parts
                    if (blocker := _previs_visibility_blocker(scene, graph, camera, root, position, point))}
        if pull_measurement:
            pull_measurement.update(distance=(position - target).length, lens=lens)
    camera.location = position
    camera.rotation_euler = (target - camera.location).to_track_quat('-Z', 'Y').to_euler()
    camera.data.lens = lens
    bpy.context.view_layer.update()
    diagnostic = {'visibleFeet': sum(name not in blockers for name in ('L_Foot','R_Foot')) if best else 0,
                  'foregroundBlockers': blockers, 'originalForegroundBlockers': base[3] if base else {},
                  'offset': list(offset) if best else list(original)}
    if pull_measurement:
        diagnostic['rearPullback'] = pull_measurement
    return camera.location.copy(), offset if offset != original and best else None, diagnostic


def _scene_build_camera(scene, rigs, plan):
    import bpy
    from mathutils import Vector
    from bpy_extras.object_utils import world_to_camera_view
    camera = bpy.data.objects.new('CAM_main', bpy.data.cameras.new('CAM_main'))
    scene.collection.objects.link(camera)
    scene.camera = camera
    camera.data.lens = 50
    camera.data.clip_start, camera.data.clip_end = .01, 500
    setups = plan['scenes']
    previous_rotation = None
    previous_position = previous_target = None
    position_velocity = target_velocity = [0., 0., 0.]
    motion_warnings = []
    floor_adjusted_shots = set()
    locked = {}
    locked_envelopes = {}
    settled_locked_poses = {}
    connected_locks = {}
    connected_envelope_attempted = set()
    connected_destinations = {}
    connected_destination_attempts = {}
    tilt_origins = {}
    axial_origins = {}
    context = plan.get('spatialContext') or {}
    geometry = context.get('setGeometry') or {}
    stage = context.get('connectedStage') or {}
    if not stage and geometry.get('walls'):
        rooms = {area['id']: area['bounds'] for area in geometry.get('areas', ()) if area['kind'] == 'interior'}
        if rooms:
            stage = {'rooms': rooms, 'connections': []}
    has_aperture_route = bool(stage.get('connections'))
    last_connected_position = None
    last_connected_lens = 50.
    locked_support_heights = {}
    resolved_setups = {}
    transition_origins = {}
    direction_diagnostics = []
    camera_samples = []
    projection_warnings = []
    prop_ids = {subject['id'] for subject in plan['subjects'] if subject['kind'] == 'prop'}
    opening_contact_bounds = {}
    opening_contact_lens = {}

    def hand_bounds(focus, time):
        if not set(focus) <= prop_ids:
            return []
        points = []
        for track in plan['tracks']:
            if (track.get('target') not in focus or not track['start'] <= time < track['end']
                    or track['action'] not in ('reach', 'hold', 'point')):
                continue
            hand = rigs[track['subject']]['parts'].get('L_Hand' if track.get('hand') == 'left' else 'R_Hand')
            if hand:
                center = hand.matrix_world.translation
                points.extend(center + Vector((x, y, z)) for x in (-.09, .09) for y in (-.09, .09) for z in (-.09, .09))
        return points

    def contact_close_bounds(focus, time):
        contacts = [track for track in plan['tracks'] if track['subject'] in focus
                    and track.get('target') in prop_ids.intersection(focus)
                    and track['start'] <= time < track['end']
                    and track['action'] in ('reach', 'hold')]
        if len(contacts) != 1:
            return []
        track = contacts[0]
        actor, target = rigs[track['subject']], rigs[track['target']]
        hand = actor['parts'].get('L_Hand' if track.get('hand') == 'left' else 'R_Hand')
        if hand is None:
            return []
        prop = _scene_bounds([target['root']], scene)
        if not prop:
            return []
        hand_center = hand.matrix_world.translation
        surface = Vector(tuple(max(min(p[i] for p in prop), min(hand_center[i], max(p[i] for p in prop)))
                               for i in range(3)))
        points = _scene_bounds([actor['root']], scene, 'close')
        points.extend(center + Vector((x, y, z)) for center in (hand_center, surface)
                      for x in (-.12, .12) for y in (-.12, .12) for z in (-.12, .12))
        return points

    scenic = {row['sourceCard']:row for row in geometry.get('camera', ())}
    scenic_areas = {row['id']: row for row in geometry.get('areas', ())}
    scenic_origins = {}
    gait_offset = None
    gait_windows = {}
    for track in plan['tracks']:
        if track['action'] in ('walk', 'run'):
            gait_windows.setdefault(track['subject'], []).append((track['start'], track['end']))
    shot_passages = {i: [t for t in plan['tracks'] if t.get('passage') and t['subject'] in shot['camera']['focus']
                         and t['start'] < shot['end'] and t['end'] > shot['start']]
                     for i, shot in enumerate(setups)} if has_aperture_route else {}
    passage_follow = {i: routes[-1] for i, routes in shot_passages.items() if routes
                      and setups[i]['camera']['movement'] == 'track'
                      and (setups[i]['camera'].get('directionPolicy') or {}).get('view', 'any') in ('any', 'back')}
    dynamic_props = {row['prop'] for row in plan.get('initialOwnership', ())}
    dynamic_props.update(row['subject'] for row in plan['tracks'])
    dynamic_props.update(row.get('target') for row in plan['tracks']
                         if row['action'] == 'hold' or row['action'] in PROP_INTERACTION_ACTIONS)
    static_occluders = {obj.name for row in plan['subjects'] if row['kind'] == 'prop'
                        and row.get('geometryRole') != 'region' and row['id'] not in dynamic_props
                        for obj in rigs[row['id']]['root'].children_recursive if obj.type == 'MESH'}
    for frame in range(scene.frame_start, scene.frame_end + 1):
        scene.frame_set(frame)
        time = (frame - 1) / 24
        index = execution_shot_index(plan, time)
        beat = setups[index]
        scenic_shot = scenic.get(beat.get('sourceCard', index))
        if ((beat['camera'].get('directionPolicy') or {}).get('propDetail')
                or beat['camera']['movement'] in ('zoom_in', 'zoom_out')):
            scenic_shot = None
        if scenic_shot:
            position, destination = Vector(scenic_shot['origin']), Vector(scenic_shot['target'])
            progress = (time-beat['start']) / max(beat['end']-beat['start'], 1/24)
            holding = scenic_shot['actorHold']
            actors = []
            if scenic_shot['mode']=='pan_to_space':
                continuous = index > 0 and beat['camera'].get('transition') != 'cut'
                focus = list(dict.fromkeys(beat['camera']['focus'] +
                             (setups[index-1]['camera']['focus'] if continuous else [])))
                actors = [key for key in focus if 'Head' in rigs[key]['parts']]
                if actors:
                    # Replayed older scenes keep the camera contract and receive
                    # the same actor-to-scenery handoff as newly compiled scenes.
                    holding = max(holding, .56)
                else:
                    holding = 0.
                if index not in scenic_origins:
                    rect = (scenic_areas.get(scenic_shot['area']) or {}).get('bounds')
                    if (continuous and actors and previous_position is not None and rect
                            and all(rect[0] < p.x < rect[2] and rect[1] < p.y < rect[3]
                                    for p in (previous_position, position))):
                        scenic_origins[index] = (previous_position.copy(), camera.data.lens, previous_target.copy())
                    else:
                        aim = previous_target.copy() if continuous and previous_target is not None else None
                        scenic_origins[index] = (position.copy(), 28., aim)
                position, initial_lens, prior_aim = scenic_origins[index]
            weight = min(1., max(0., (progress-holding)/max(.90-holding,.08)))
            weight = weight*weight*(3.-2.*weight)
            if scenic_shot['mode']=='pan_to_space' and actors:
                points = _scene_bounds([rigs[key]['root'] for key in actors], scene, 'medium')
                start_target = sum(points, Vector((0., 0., 0.))) / len(points)
                if (position - start_target).length > .2:
                    destination = start_target.lerp(destination, weight)
            elif scenic_shot['mode'] == 'pan_to_space' and prior_aim is not None:
                # Preserve pitch as well as yaw when the outgoing shot has
                # no actor to supply a look target.
                start_ray, end_ray = prior_aim - position, destination - position
                if min(start_ray.length, end_ray.length) > .2:
                    rotation = start_ray.rotation_difference(end_ray)
                    from mathutils import Quaternion
                    ray = Quaternion().slerp(rotation, weight) @ start_ray.normalized()
                    destination = position + ray * end_ray.length
            camera.location = position
            camera.rotation_euler = (destination-position).to_track_quat('-Z','Y').to_euler()
            camera.data.lens = initial_lens + (40-initial_lens)*weight if scenic_shot['mode']=='pan_to_space' else 32
            if scenic_shot['mode'] == 'environment_only' and scenic_areas.get(scenic_shot['area'], {}).get('kind') == 'interior':
                if index not in scenic_origins:
                    ids = [row['id'] for row in geometry.get('environmentRefs', ())
                           if row['area'] == scenic_shot['area']]
                    marks = [Vector(row['position']) for row in geometry.get('environment', ())
                             if row['area'] == scenic_shot['area']]
                    marks.extend(rigs[key]['root'].matrix_world.translation for key in ids)
                    bpy.context.view_layer.update()
                    views = [world_to_camera_view(scene, camera, point) for point in marks]
                    excursion = max((max(abs(p.x-.5), abs(p.y-.5)) for p in views if p.z > .01),default=.44)
                    scenic_origins[index] = min(32., max(12., 32. * .44 / max(excursion, .44)))
                camera.data.lens = scenic_origins[index]
            camera.data.keyframe_insert(data_path='lens',frame=frame)
            _pv_key(camera, frame)
            previous_rotation = camera.rotation_euler.copy()
            previous_position, previous_target = position.copy(), destination.copy()
            last_connected_position = position.copy() if stage else None
            last_connected_lens = camera.data.lens
            position_velocity = target_velocity = [0.,0.,0.]
            camera_samples.append({'frame':frame,'shot':index,'focus':[],'environmentArea':scenic_shot['area'],
                                   'scenerySettled':scenic_shot['mode']=='environment_only' or weight>=.99,
                                   'sourceCard':scenic_shot['sourceCard'], 'sceneryTarget':scenic_shot.get('targetId'),
                                   'heldActors':actors if progress < holding else [],
                                   'movement': 'pan' if scenic_shot['mode']=='pan_to_space' else 'locked',
                                   'transitioning':False,'framing':'wide',
                                   'position':list(position),'target':list(destination),'supportTop':0.})
            continue
        setup = beat['camera']
        # A continuous group view belongs to the stage, not to a performer's
        # changing body heading. Preserve its established side across reframing.
        policy=setup.get('directionPolicy') or {}
        preceding = setups[index-1]['camera'] if index else {}
        previous_policy = preceding.get('directionPolicy', {})
        prop_close = (setup['framing'] == 'close' and len(setup['focus']) == 1
                      and setup['focus'][0] in prop_ids and not setup.get('interior')
                      and not policy.get('handDetail') and not policy.get('propDetail'))
        if prop_close:
            setup = {**setup, '_sizedPropClose': True}
        if (index and setup.get('transition','continuous')!='cut' and setup['movement']=='locked'
                and setup['focus']==[previous_policy.get('panTarget')]
                and setup['framing']==preceding.get('framing') and policy.get('requireFacing') is False
                and policy.get('reference')=='subject' and 'offset' not in policy and not setup.get('interior')):
            # A hold on the destination begins from the achieved pan pose.
            # Recomputing a default frontal angle here would undo the pan.
            setup = {**setup, 'directionPolicy': {**policy, 'lockPosition': True}}
        if (index and direction_diagnostics and setup.get('transition','continuous')!='cut'
                and setup['movement'] not in ('orbit','pan') and policy.get('reference')=='group'
                and previous_policy.get('reference')=='group'
                and policy.get('view')==previous_policy.get('view')
                and policy.get('offset')==previous_policy.get('offset')):
            setup={**setup,'_continuousAzimuth':direction_diagnostics[-1]['resolvedAzimuth']}
        camera.data.lens=12 if setup.get('interior') else 50
        setup_key=str(camera_lock_intervals(plan,index)[0]) if setup['movement'] in ('locked','pan') else str(index)
        if setup_key in resolved_setups:
            setup=resolved_setups[setup_key]
        exit_subject = policy.get('exitSubject')
        exit_start = policy.get('exitStart', beat['end'])
        opening_roots = [rigs[key]['root'] for key in setup['focus']]
        roots = ([rigs[key]['root'] for key in setup['focus'] if key != exit_subject]
                 if exit_subject and time > exit_start else opening_roots)
        focus_core=(len(setup['focus'])==1 and setup['framing']=='medium' and 'Head' in rigs[setup['focus'][0]]['parts']
            and any(t['subject'] in setup['focus'] and t.get('target') in rigs and t['target'] not in setup['focus']
                    and t['action'] in ('point','reach','hold') and t['start']<beat['end'] and t['end']>beat['start'] for t in plan['tracks']))
        points = _scene_bounds(roots, scene, setup['framing'],precise=bool(setup.get('interior')) or focus_core)
        if policy.get('handDetail'):
            points = contact_close_bounds(setup['focus'], time) or points
        # A prop interaction shot includes the participating hands as framing
        # context without adding their owners to the authored camera focus.
        if set(setup['focus']) <= prop_ids and not policy.get('propDetail') and not prop_close:
            setup={**setup,'_interactionFraming':any(t.get('target') in setup['focus']
                and t['action'] in ('reach','hold','point') and t['start']<beat['end'] and t['end']>beat['start'] for t in plan['tracks'])}
            points.extend(hand_bounds(setup['focus'], time))
        points, pan_destination = _scene_pan_focus(scene, rigs, setup, beat, policy, time, points)
        actual_points = points
        # The region of interest itself must change continuously. Switching from
        # head-only to full-body bounds in one frame defeats every pose smoother
        # because the mandatory framing refit immediately moves the camera back.
        elapsed = time - beat['start']
        is_cut, blend = camera_transition(index, elapsed, beat['end'] - beat['start'], setup.get('transition', 'continuous'))
        strict_lock = setup['movement'] == 'locked' and setup.get('directionPolicy', {}).get('lockPosition')
        if strict_lock:
            blend = 1.
        is_cut = index > 0 and setup.get('transition') == 'cut' and camera_samples[-1]['shot'] != index
        if is_cut:
            previous_position = previous_target = previous_rotation = None
            position_velocity = target_velocity = [0., 0., 0.]
        if index not in transition_origins and previous_position is not None:
            transition_origins[index]=(previous_position.copy(),previous_target.copy())
        entering_focus=bool(index and blend<1 and set(setup['focus'])-set(setups[index-1]['camera']['focus']))
        previous_setup = setups[index - 1]['camera'] if index else setup
        reframe = (index > 0 and setup.get('transition', 'continuous') != 'cut'
                   and not (setup.get('interior') or previous_setup.get('interior'))
                   and ((setup.get('directionPolicy') or {}).get('reframeAtStart')
                        or setup['framing'] != previous_setup['framing']
                        or set(setup['focus']) != set(previous_setup['focus'])))
        # Solve the destination against its own subjects. During an entrance
        # only the visibility envelope follows the transition between groups.
        transition_points = actual_points
        if index and blend < 1 and (not reframe or entering_focus):
            previous_roots = [rigs[key]['root'] for key in previous_setup['focus']]
            previous_points = _scene_bounds(previous_roots, scene, previous_setup['framing'])
            transition_points = [Vector(p) for p in blend_camera_bounds(previous_points, actual_points, blend)]
            if not reframe:
                points = transition_points
        u = max(0, min(1, (time - beat['start']) / (beat['end'] - beat['start'])))
        if setup['movement'] in ('locked', 'pan'):
            interval_indices=camera_lock_intervals(plan,index)
            lock_key = str(interval_indices[0])
            if lock_key not in locked:
                # Fit the entire interval's moving envelope once; a fixed shot stays fixed.
                # Identical locked setups across scenario cards are one continuous shot.
                envelope = []
                contact_envelope = []
                opening_envelope = []
                first_contact = None
                support_heights = []
                frames = list(camera_lock_frames(plan, interval_indices, scene.frame_start, scene.frame_end))
                for f in frames:
                    scene.frame_set(f)
                    active_roots = ([rig for rig in opening_roots if rig != rigs[exit_subject]['root']]
                                    if exit_subject and (f-1)/24 > exit_start else opening_roots)
                    bounds = _scene_bounds(active_roots, scene, setup['framing'],precise=focus_core)
                    envelope.extend(bounds)
                    if policy.get('handDetail'):
                        contact = contact_close_bounds(setup['focus'], (f-1)/24)
                        if contact:
                            if first_contact is None:
                                first_contact = (f-1)/24
                            contact_envelope.extend(contact)
                        elif first_contact is None:
                            opening_envelope.extend(bounds)
                    if not policy.get('propDetail') and not prop_close:
                        envelope.extend(hand_bounds(setup['focus'], (f-1)/24))
                    if setup['movement']=='locked' and not setup.get('interior'):
                        support_heights.append(_scene_focus_support_height(scene, rigs, plan, setup['focus']))
                scene.frame_set(frame)
                bpy.context.view_layer.update()
                if opening_envelope and first_contact is not None:
                    opening_contact_bounds[lock_key] = (first_contact, opening_envelope)
                envelope = contact_envelope or envelope
                setup,diagnostic=_scene_choose_camera_setup(camera,scene,rigs,setup,envelope,frames)
                resolved_setups[setup_key]=setup
                direction_diagnostics.append({'shot':index,**diagnostic})
                locked[lock_key] = _scene_camera_pose(camera, scene, envelope, setup, 0)
                if support_heights:
                    locked_envelopes[lock_key] = list({tuple(point): point for point in envelope}.values())
                    locked_support_heights[lock_key] = max(support_heights)
            position, target = (value.copy() for value in locked[lock_key])
            if (strict_lock and interval_indices[0] in transition_origins
                    and setups[interval_indices[0]]['camera'].get('transition') != 'cut'):
                position, target = (value.copy() for value in transition_origins[interval_indices[0]])
                settled_locked_poses[lock_key] = (position.copy(), target.copy())
            if setup['movement'] == 'pan':
                target = _scene_pan_look_at(points)
                if (not stage and len(setup['focus']) > 1 and not policy.get('panTarget')
                        and all('Head' in rigs[key]['parts'] for key in setup['focus'])):
                    # Budget a small horizontal sweep inside the group envelope.
                    span = setup['end_azimuth'] - setup['azimuth']
                    sweep = max(-5., min(5., span or 5.))
                    offset = _scene_math.radians(sweep * (u*u*(3-2*u)-.5))
                    dx, dy = target.x-position.x, target.y-position.y
                    c, s = _scene_math.cos(offset), _scene_math.sin(offset)
                    target.x = position.x + c*dx - s*dy
                    target.y = position.y + s*dx + c*dy
        else:
            if setup_key not in resolved_setups:
                review_frames=[frame]
                interval=None
                last = min(scene.frame_end, round(beat['end'] * 24))
                review_frames = sorted({round(frame + i * (last - frame) / 12) for i in range(13)})
                interval = (beat['start'], beat['end'])
                if (stage and not has_aperture_route and index and previous_position is not None
                        and setup['movement'] == 'track' and setup.get('transition') != 'cut'
                        and policy.get('reference') == 'subject' and policy.get('view') == 'side'
                        and 'offset' not in policy and len(roots) == 1
                        and setup['framing'] == preceding.get('framing')
                        and setup['focus'] == preceding.get('focus')):
                    # A reversal changes which body side faces the camera; it need
                    # not send the camera across the performer or through a wall.
                    heading = _scene_math.degrees(roots[0].matrix_world.to_euler().z)
                    relative = previous_position - roots[0].matrix_world.translation
                    prior_azimuth = _scene_math.degrees(_scene_math.atan2(relative.x, relative.y))
                    sides = _scene_view_angles(setup, [{'yaw': heading}])
                    nearest = min(sides, key=lambda angle: abs((angle - prior_azimuth + 180) % 360 - 180))
                    preferred = {**setup, 'azimuth': nearest, 'end_azimuth': nearest}
                    desired, aim = _scene_camera_pose(camera, scene, points, preferred, 0)
                    if _scene_connected_camera_pose(scene, camera, desired, aim, points, stage, None,
                                                    keep_angle=True, focus_roots=roots):
                        setup = {**setup, '_continuousAzimuth': nearest}
                    camera.data.lens = 50
                setup,diagnostic=_scene_choose_camera_setup(camera,scene,rigs,setup,points,review_frames,
                    interval=interval)
                resolved_setups[setup_key]=setup
                direction_diagnostics.append({'shot':index,**diagnostic})
            if (policy.get('followHeading') or setup['movement'] == 'track'
                    and policy.get('reference') == 'subject' and policy.get('view') == 'back'):
                subject = setup['focus'][0]
                heading = _scene_math.degrees(rigs[subject]['root'].matrix_world.to_euler().z)
                if policy.get('followHeading'):
                    heading = scene_travel_heading(plan, subject, time, heading)
                setup = {**setup, 'azimuth': (policy.get('offset', 180.) - heading) % 360}
            position, target = _scene_camera_pose(camera, scene, points, setup, u)
        # Scenario cards are not cuts. Limit motion throughout the entire path,
        # including changes of framing, not just the first .3 seconds of a card.
        settling_locked=(setup['movement']=='locked' and index in transition_origins
                         and setup.get('transition','continuous')!='cut')
        view_adjustment = None
        if reframe and blend < 1 and index in transition_origins:
            view_adjustment = 'continuous_reframe'
            origin, look = transition_origins[index]
            pose_blend = blend
            if not entering_focus and setup['framing'] == 'close':
                _, pose_blend = camera_transition(index, elapsed * 2, beat['end'] - beat['start'], 'continuous')
            # Interpolate distance and direction about the moving look target.
            # A straight chord can pass through the subject on a reverse angle.
            start_ray, end_ray = origin - look, position - target
            target = look.lerp(target, pose_blend)
            rotation = start_ray.rotation_difference(end_ray)
            from mathutils import Quaternion
            ray = Quaternion().slerp(rotation, pose_blend) @ start_ray.normalized()
            distance = start_ray.length + (end_ray.length - start_ray.length) * pose_blend
            position = target + ray * distance
        elif settling_locked:
            view_adjustment = 'continuous_locked_transition'
            origin,look=transition_origins[index]
            position=origin.lerp(position,blend);target=look.lerp(target,blend)
            position_velocity = target_velocity = [0.,0.,0.]
        elif previous_position is not None and setup['movement'] != 'locked' and not policy.get('followHeading'):
            view_adjustment = 'camera_velocity_and_acceleration_limit'
            speed_limit = max(2., (position - target).length * 2.)
            position, position_velocity = camera_step(previous_position, position, position_velocity,
                                                       1 / 24, speed_limit, speed_limit * 4)
            target, target_velocity = camera_step(previous_target, target, target_velocity,
                                                   1 / 24, 3., 12.)
            position, target = Vector(position), Vector(target)
        if setup.get('directionPolicy', {}).get('stageFront') and blend >= 1:
            position.x = target.x
        camera.data.lens=12 if setup.get('interior') else 50
        smoothed_position = position.copy()
        # Fit the actual new subject as well as the interpolated region. Fitting
        # only the latter can hide clipping during an otherwise smooth transition.
        full_space = bool(plan.get('spatialContext',{}).get('setGeometry',{}).get('areas'))
        fit_points = (transition_points if entering_focus and not full_space
                      else _scene_fit_points(actual_points,transition_points if entering_focus else points))
        settled_lock = setup['movement']=='locked' and blend>=1 and lock_key in locked_envelopes
        if settled_lock:
            support_floor = locked_support_heights[lock_key]
            if lock_key in settled_locked_poses:
                position, target = (value.copy() for value in settled_locked_poses[lock_key])
                fit_points = ()
            else:
                # Use the whole shot's envelope once; a seated subject can change
                # the per-frame support height and otherwise move a locked camera.
                fit_points = locked_envelopes[lock_key]
        else:
            support_floor = _scene_focus_support_height(scene, rigs, plan, setup['focus'])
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
        if settled_lock and lock_key not in settled_locked_poses:
            settled_locked_poses[lock_key] = (position.copy(), target.copy())
        interior=setup.get('interior')
        if interior:
            camera.data.lens=12
            anchor=rigs[interior['parent']].get('anchors',{}).get(interior['anchor'])
            if anchor is not None:
                position=anchor.matrix_world.translation.copy()
                head=rigs[setup['focus'][0]]['parts'].get('Head')
                target=head.matrix_world.translation.copy() if head else target
                pelvis=rigs[setup['focus'][0]]['parts'].get('Pelvis')
                if head and pelvis:target=target.lerp(pelvis.matrix_world.translation,.25)
                camera.location=position;camera.rotation_euler=(target-position).to_track_quat('-Z','Y').to_euler()
                bpy.context.view_layer.update()
        visible_points = transition_points if entering_focus and not full_space else actual_points
        if stage and not interior:
            if is_cut:
                last_connected_position = None
            previous_ray = ((previous_target - previous_position).normalized()
                            if has_aperture_route and last_connected_position is not None else None)
            fixed = setup['movement'] in ('locked', 'pan') and blend >= 1
            fitted = connected_locks.get(lock_key) if fixed else None
            axial_move = (setup['movement'] in ('push', 'pull') and not has_aperture_route
                          and last_connected_position is not None and previous_target is not None
                          and not reframe
                          and previous_setup['framing'] == setup['framing']
                          and set(previous_setup['focus']) == set(setup['focus'])
                          and not any(policy.get(flag) for flag in ('lockAzimuth', 'authoredViewPath', 'stageFront'))
                          and abs(setup['end_azimuth'] - setup['azimuth']) < .01)
            if axial_move:
                # Start the dolly on the last visible ray, including a preceding
                # fixed shot whose in-room fit changed its original angle.
                ray = last_connected_position - previous_target
                if ray.length > .01:
                    start_position, start_target = transition_origins[index]
                    start_distance = (start_position - start_target).length
                    phase = u * u * (3. - 2. * u)
                    desired_distance = (start_distance * (1. - .23 * phase) if setup['movement'] == 'push'
                                        else _scene_camera_pull(start_distance, phase))
                    advance = desired_distance - ray.length
                    if setup['movement'] == 'push':
                        advance = min(0., advance)
                    else:
                        advance = max(0., advance)
                    advance = max(-.12, min(.12, advance))
                    lens_limit = last_connected_lens * .97
                    # Prefer an optically stable, smaller move over selecting a
                    # new side of the room on every frame.
                    for fraction in (1., .5, .25, 0.):
                        candidate = target + ray.normalized() * (ray.length + advance * fraction)
                        camera.data.lens = last_connected_lens
                        fitted = _scene_connected_camera_pose(
                            scene, camera, candidate, target, visible_points, stage, last_connected_position,
                            keep_angle=True, focus_roots=roots, preferred=candidate,
                            minimum_lens=lens_limit, preferred_only=True)
                        if fitted:
                            break
                    if not fitted:
                        camera.data.lens = 50
                        motion_warnings.append({'frame': frame, 'shot': index,
                                                'reason': 'axial_camera_fit_unavailable'})
            fixed_coverage = fixed and setup['movement'] == 'locked' and not has_aperture_route
            if (strict_lock or fixed_coverage) and fitted is None and lock_key not in connected_envelope_attempted:
                connected_envelope_attempted.add(lock_key)
                # Resolve the full fixed envelope once, without following a later passage.
                rooms = [rect for rect in stage['rooms'].values()
                         if rect[0] < target.x < rect[2] and rect[1] < target.y < rect[3]]
                path_probes = []
                for route in shot_passages.get(index, ()):
                    for phase in (0., .25, .5, .75, 1.):
                        moment = route['start'] + (route['end'] - route['start']) * phase
                        if not setups[index]['start'] <= moment <= setups[index]['end']:
                            continue
                        actor = next(row for row in plan['subjects'] if row['id'] == route['subject'])
                        root = sample_track(plan, route['subject'], moment)['position']
                        path_probes.extend(Vector((root[0], root[1], root[2] + actor['size'][2] * height))
                                           for height in (1.28, 1.63))
                for actor in plan['subjects']:
                    if actor['kind'] != 'human' or actor['id'] not in setup['focus']:
                        continue
                    tracks = [row for row in plan['tracks'] if row['subject'] == actor['id']
                              and row['action'] in ('walk','run','move','hold')
                              and row['start'] < setups[index]['end'] and row['end'] > setups[index]['start']]
                    for row in tracks:
                        left = max(row['start'], setups[index]['start'])
                        right = min(row['end'], setups[index]['end']) - 1e-6
                        for moment in (left, (left+right)/2, right):
                            root = sample_track(plan, actor['id'], moment)['position']
                            path_probes.append(Vector((root[0], root[1], root[2] + 1.37*actor['size'][2])))
                fitted = _scene_connected_camera_pose(
                    scene, camera, position, target, locked_envelopes.get(lock_key, visible_points),
                    stage, None, keep_angle=any(policy.get(flag) for flag in
                                                ('lockAzimuth', 'authoredViewPath', 'stageFront')),
                    focus_roots=roots, destination_rooms=() if shot_passages.get(index) else rooms,
                    path_probes=path_probes, static_occluders=static_occluders)
                if fitted is None:
                    motion_warnings.append({'frame': frame, 'shot': index, 'reason': 'connected_locked_envelope_unverified'})
                    if strict_lock:
                        fitted = (position.copy(), 50., target.copy())
                if fitted:
                    connected_locks[lock_key] = fitted
            rear = None
            if not fitted:
                policy = setup.get('directionPolicy') or {}
                connected_fit_points = locked_envelopes.get(lock_key, visible_points) if fixed else visible_points
                keep_angle = any(policy.get(flag) for flag in ('lockAzimuth', 'authoredViewPath', 'stageFront'))
                if has_aperture_route and setup['movement'] == 'locked' and last_connected_position is not None and not keep_angle:
                    destination = connected_destinations.get(lock_key)
                    if destination is None and frame - connected_destination_attempts.get(lock_key, -24) >= 6:
                        connected_destination_attempts[lock_key] = frame
                        final_position, final_target = locked[lock_key]
                        final_rooms = [rect for rect in stage['rooms'].values()
                                       if rect[0] < final_target.x < rect[2] and rect[1] < final_target.y < rect[3]
                                       and (index - 1 in passage_follow or not (
                                           rect[0] < last_connected_position.x < rect[2]
                                           and rect[1] < last_connected_position.y < rect[3]))]
                        if final_rooms:
                            camera.data.lens = 50
                            destination = _scene_connected_camera_pose(
                                scene, camera, final_position, final_target, actual_points,
                                stage, None, keep_angle=False, focus_roots=roots, destination_rooms=final_rooms)
                            camera.data.lens = 50
                            if destination:
                                connected_destinations[lock_key] = destination
                    if destination is not None:
                        fitted = _scene_connected_camera_pose(
                            scene, camera, destination[0], destination[2], actual_points, stage,
                            last_connected_position, keep_angle=True, focus_roots=roots, preferred=destination[0],
                            previous_ray=previous_ray)
                route = passage_follow.get(index)
                preparing = passage_follow.get(index+1) if index+1 < len(setups) else None
                if (has_aperture_route and not route and preparing and preparing['subject'] in setup['focus']
                        and setup['movement'] == 'locked' and beat['end'] - beat['start'] <= 1.5
                        and setup.get('directionPolicy', {}).get('view', 'any') == 'any'
                        and setups[index+1]['camera'].get('transition') != 'cut'):
                    route = preparing
                follow = _scene_passage_follow_pose(route, rigs[route['subject']]['root']) if route else None
                if follow is not None and (route is preparing or route['start'] <= time < route['end']):
                    follow, rear = follow
                    if route is preparing:
                        follow -= rear[1] * .78
                    if fitted is None:
                        fitted = _scene_connected_camera_pose(
                            scene, camera, follow, target, connected_fit_points, stage, last_connected_position,
                            keep_angle=True, focus_roots=roots, preferred=follow, previous_ray=previous_ray,
                            rear_track=rear)
                if fitted is None and fixed and exit_subject:
                    scene.frame_set(max(frame, min(scene.frame_end, round(beat['end'] * 24))))
                    bpy.context.view_layer.update()
                    exit_bounds = _scene_bounds([rigs[exit_subject]['root']], scene, 'full')
                    scene.frame_set(frame)
                    bpy.context.view_layer.update()
                    fitted = _scene_connected_camera_pose(
                        scene, camera, position, target, connected_fit_points, stage, None,
                        keep_angle=keep_angle, focus_roots=roots, outside_points=exit_bounds)
                if fitted is None:
                    fitted = _scene_connected_camera_pose(
                        scene, camera, position, target, connected_fit_points, stage, last_connected_position,
                        keep_angle=keep_angle, focus_roots=roots,
                        preferred=last_connected_position if fixed and lock_key not in connected_destinations else None,
                        previous_ray=previous_ray, rear_track=rear)
                if (fitted is None and not has_aperture_route and setup['movement'] == 'track'
                        and policy.get('reference') == 'subject' and policy.get('view') == 'side'
                        and policy.get('lockAzimuth')):
                    # Refit the current profile if the smoothed pose carried a wall
                    # or the previous shot's target into this shot.
                    camera.data.lens = 50
                    desired, aim = _scene_camera_pose(camera, scene, visible_points, setup, u)
                    fitted = _scene_connected_camera_pose(
                        scene, camera, desired, aim, visible_points, stage, None,
                        keep_angle=True, focus_roots=roots)
                if fitted is None and connected_fit_points is not visible_points:
                    camera.data.lens = 50
                    fitted = _scene_connected_camera_pose(
                        scene, camera, position, target, visible_points, stage, last_connected_position,
                        keep_angle=keep_angle, focus_roots=roots, previous_ray=previous_ray, rear_track=rear)
                    if fitted:
                        motion_warnings.append({'frame': frame, 'shot': index,
                                                'reason': 'connected_locked_envelope_unverified'})
                if fitted and fixed and not has_aperture_route:
                    connected_locks[lock_key] = fitted
                if (has_aperture_route and fitted and fixed and (last_connected_position is None
                                         or (fitted[0] - last_connected_position).length < .001)
                        and (lock_key not in connected_destinations
                             or (fitted[0] - connected_destinations[lock_key][0]).length < .001)):
                    confirmed = _scene_connected_camera_pose(
                        scene, camera, fitted[0], fitted[2], connected_fit_points, stage, fitted[0],
                        keep_angle=True, focus_roots=roots, preferred=fitted[0])
                    if confirmed and (confirmed[0] - fitted[0]).length < .001:
                        fitted = connected_locks[lock_key] = confirmed
            if has_aperture_route and fitted is None and last_connected_position is not None:
                camera.data.lens = last_connected_lens
                fitted = _scene_connected_camera_pose(
                    scene, camera, last_connected_position, previous_target, visible_points, stage,
                    last_connected_position, keep_angle=True, focus_roots=roots, preferred=last_connected_position,
                    previous_ray=previous_ray, rear_track=rear)
            if (fitted is None and not has_aperture_route and len(roots)>1 and keep_angle
                    and not exit_subject and setup['framing'] in ('wide', 'full', 'medium')):
                # Preserve the authored side/rear angle. If a foreground object
                # masks a torso, first fit all subjects inside the real room
                # using head-level sightlines; full visibility is still audited.
                camera.data.lens = 32
                desired, aim = _scene_camera_pose(camera, scene, visible_points, setup, u)
                fitted = _scene_connected_camera_pose(
                    scene, camera, desired, aim, visible_points, stage, last_connected_position,
                    keep_angle=True, focus_roots=roots, heads_only=True, rear_track=rear)
                if fitted:
                    motion_warnings.append({'frame':frame,'shot':index,'reason':'group_camera_in_room_fallback'})
            if fitted is None and not has_aperture_route and len(roots)>1 and not keep_angle:
                # A fixture can mask a torso during group travel. Retain a real
                # in-room camera and all projected bodies before relaxing the
                # angle further, and keep head visibility as a hard constraint.
                camera.data.lens = 32
                desired, aim = _scene_camera_pose(camera, scene, visible_points, setup, u)
                fitted = _scene_connected_camera_pose(
                    scene, camera, desired, aim, visible_points, stage, None, keep_angle=False,
                    focus_roots=roots, heads_only=True, preferred=last_connected_position)
                if fitted:
                    motion_warnings.append({'frame':frame,'shot':index,'reason':'group_camera_in_room_fallback'})
            if fitted:
                position, camera.data.lens, target = fitted
                if setup['movement']=='pan' and len(setup['focus'])>1 and not policy.get('panTarget'):
                    # Keep the selected in-room position and pan only as far as
                    # the full group remains within the lens envelope.
                    span = setup['end_azimuth'] - setup['azimuth']
                    offset = _scene_math.radians(max(-5.,min(5.,span or 5.))*(u*u*(3-2*u)-.5))
                    trial = position + Vector(_scene_rotate_xy(target-position, _scene_math.degrees(offset)))
                    camera.location = position
                    camera.rotation_euler = (trial-position).to_track_quat('-Z','Y').to_euler()
                    # Set a fixed wider lens for the whole pan. Otherwise an
                    # exact-fit room camera has no room to rotate a few degrees.
                    camera.data.lens = max(12., fitted[1]*.87)
                    bpy.context.view_layer.update()
                    if all(p.z>0 and .025<=p.x<=.975 and .025<=p.y<=.975
                           for p in (world_to_camera_view(scene,camera,point) for point in visible_points)):
                        target = trial
            else:
                # Do not jump outside the set when framing has no feasible
                # continuation. Preserve the real visibility failure for audit.
                if has_aperture_route and last_connected_position is not None:
                    position = last_connected_position.copy()
                    target = previous_target.copy()
                    camera.data.lens = last_connected_lens
                else:
                    camera.data.lens = 50
                    if (not has_aperture_route and not scenic_shot and not exit_subject
                            and not policy.get('allowOcclusion') and not policy.get('lockPosition')):
                        in_room = _inside_single_room_camera(position, target, stage['rooms'])
                        if in_room is not None:
                            position = Vector(in_room)
                            camera.data.lens = 18
                motion_warnings.append({'frame': frame, 'shot': index, 'reason': 'connected_camera_path_blocked'})
            last_connected_position = position.copy()
            last_connected_lens = camera.data.lens
            camera.location = position
            camera.rotation_euler = (target - position).to_track_quat('-Z', 'Y').to_euler()
            bpy.context.view_layer.update()
        if setup['movement'] == 'tilt' and blend>=1:
            original = tilt_origins.setdefault(index,(position.copy(),target.copy()))
            position, target = _scene_tilt_pose(*original,setup,u)
            camera.location = position
            camera.rotation_euler = (target-position).to_track_quat('-Z','Y').to_euler()
            bpy.context.view_layer.update()
        if (not stage and not interior and not scenic_shot and not strict_lock
                and policy.get('reference', 'world') == 'world' and policy.get('view', 'any') == 'any'
                and not any(policy.get(flag) for flag in ('allowOcclusion', 'lockPosition', 'lockAzimuth',
                                                          'stageFront', 'authoredViewPath'))):
            graph = bpy.context.evaluated_depsgraph_get()
            probes = [(rigs[key]['root'], part.matrix_world.translation) for key in setup['focus']
                      for name in ('Head', 'Torso') if (part := rigs[key]['parts'].get(name)) is not None]
            if any(_previs_visibility_blocker(scene, graph, camera, root, position, point)
                   for root, point in probes):
                extent = max(4., (position - target).length * 1.5)
                open_set = {'rooms': {'camera': [target.x - extent, target.y - extent,
                                                target.x + extent, target.y + extent]}}
                saved_lens = camera.data.lens
                fitted = _scene_connected_camera_pose(scene, camera, position, target, visible_points, open_set,
                    None, keep_angle=False, focus_roots=roots,
                    preferred=previous_position if setup['movement'] == 'locked' else None)
                if fitted:
                    position, camera.data.lens, target = fitted
                    motion_warnings.append({'frame': frame, 'shot': index, 'reason': 'obstacle_visibility_refit'})
                else:
                    camera.data.lens = saved_lens
                camera.location = position
                camera.rotation_euler = (target - position).to_track_quat('-Z', 'Y').to_euler()
                bpy.context.view_layer.update()
        if policy.get('propDetail') and len(roots) == 1 and not interior:
            macro_target = _scene_fit_prop_macro(scene, camera, roots[0], position)
            if macro_target is not None:
                target = macro_target
        gait_visibility = None
        if is_cut or (camera_samples and camera_samples[-1]['shot'] != index):
            gait_offset = None
        if (policy.get('followHeading') and setup['framing'] in ('full', 'wide')
                and len(setup['focus']) == 1 and not interior):
            subject = setup['focus'][0]
            travel = [(start, end) for start, end in gait_windows.get(subject, ())
                      if start < beat['end'] and end > beat['start']]
            if (travel or gait_offset is not None) and not policy.get('allowOcclusion'):
                pull_phase = None
                if travel and policy.get('rearPullback'):
                    pull_start = max(beat['start'], travel[-1][0])
                    pull_end = beat['end'] - 1 / 24
                    if pull_end > pull_start and time >= pull_start:
                        phase = min(1., (time - pull_start) / (pull_end - pull_start))
                        pull_phase = phase * phase * (3 - 2 * phase)
                forecast_delta = None
                if travel:
                    future = min(beat['end'] - 1 / 24, time + 1.15)
                    if future > time:
                        forecast_delta = Vector(sample_track(plan, subject, future)['position']) - Vector(
                            sample_track(plan, subject, time)['position'])
                position, gait_offset, gait_visibility = _scene_rear_gait_pose(
                    scene, camera, rigs[subject], position, target, visible_points,
                    geometry.get('floorBounds'), gait_offset, pull_phase, forecast_delta,
                    prior=previous_position if camera_samples and camera_samples[-1]['shot'] == index else None,
                    stage=stage)
                if stage:
                    last_connected_position = position.copy()
                    last_connected_lens = camera.data.lens
        optical_transition = False
        if not strict_lock and policy.get('handDetail') and setup['movement'] == 'locked' and lock_key in opening_contact_bounds:
            contact_start, opening_points = opening_contact_bounds[lock_key]
            ease = max(0., min(1., (time-contact_start)/.45))
            if ease < 1.:
                if lock_key not in opening_contact_lens:
                    opening_views = [world_to_camera_view(scene,camera,point) for point in opening_points]
                    if opening_views and all(point.z > camera.data.clip_start for point in opening_views):
                        extent = max(max(abs(point.x-.5), abs(point.y-.5)) for point in opening_views)
                        opening_contact_lens[lock_key] = camera.data.lens*min(1., .46/max(extent,.001))
                if lock_key in opening_contact_lens:
                    optical_transition = opening_contact_lens[lock_key] < camera.data.lens - .01
                    blend_lens = ease*ease*(3.-2.*ease)
                    camera.data.lens = min(camera.data.lens, opening_contact_lens[lock_key])*(1.-blend_lens) + camera.data.lens*blend_lens
                    bpy.context.view_layer.update()
        actual_views = [world_to_camera_view(scene, camera, point) for point in visible_points]
        if (policy.get('followHeading') and blend < 1 and setup['framing'] in ('full', 'wide')
                and actual_views and all(point.z > camera.data.clip_start for point in actual_views)):
            # Refitting the room and smoothing the transition can crop a full-body shot.
            # Widen the lens without moving the camera off its selected path.
            extent = max(max(abs(point.x - .5), abs(point.y - .5)) for point in actual_views)
            if extent > .46:
                camera.data.lens *= .46 / extent
                bpy.context.view_layer.update()
                actual_views = [world_to_camera_view(scene, camera, point) for point in visible_points]
        movement = setup['movement']
        if movement in ('zoom_in', 'zoom_out', 'push', 'pull'):
            if index not in axial_origins:
                start_lens = float(camera.data.lens)
                if movement in ('zoom_in', 'zoom_out'):
                    envelope = []
                    end_frame = min(scene.frame_end, _scene_math.ceil(beat['end'] * 24 - 1e-8))
                    for f in range(frame, end_frame + 1):
                        scene.frame_set(f)
                        envelope.extend(_scene_bounds(opening_roots, scene, setup['framing'], precise=focus_core))
                    scene.frame_set(frame)
                    camera.location = position
                    camera.rotation_euler = (target - position).to_track_quat('-Z', 'Y').to_euler()
                    camera.data.lens = start_lens
                    bpy.context.view_layer.update()
                    projections = [world_to_camera_view(scene, camera, point) for point in envelope]
                    extent = max((max(abs(point.x - .5), abs(point.y - .5))
                                  for point in projections if point.z > camera.data.clip_start), default=0.)
                    if extent > 0:
                        max_lens = start_lens * .475 / extent
                        start_lens = min(start_lens, max_lens / (1.28 if movement == 'zoom_in' else 1.))
                axial_origins[index] = (position.copy(), target.copy(), start_lens)
            start_position, start_target, start_lens = axial_origins[index]
            phase = _prop_ease((time - beat['start']) / max(beat['end'] - beat['start'] - 1/24, 1/24))
            target = start_target.copy()
            camera.data.lens = start_lens
            if movement in ('zoom_in', 'zoom_out'):
                position = start_position.copy()
                camera.data.lens *= 1. + (.28 if movement == 'zoom_in' else -.22) * phase
            else:
                ray = start_position - start_target
                destination = start_position + ray * (-.23 if movement == 'push' else .30) * phase
                prior = (previous_position if camera_samples and camera_samples[-1]['shot'] == index
                         else start_position)
                position = prior.copy()
                for fraction in (1., .5, .25):
                    camera.data.lens = start_lens
                    candidate = prior.lerp(destination, fraction)
                    if stage and not interior:
                        fitted = _scene_connected_camera_pose(scene, camera, candidate, target, visible_points,
                            stage, prior, keep_angle=True, focus_roots=roots,
                            static_occluders=static_occluders, minimum_lens=start_lens,
                            preferred=candidate, preferred_only=True)
                        if not fitted:
                            continue
                        candidate = fitted[0]
                    camera.location = candidate
                    camera.rotation_euler = (target - candidate).to_track_quat('-Z', 'Y').to_euler()
                    bpy.context.view_layer.update()
                    projected = [world_to_camera_view(scene, camera, point) for point in visible_points]
                    if all(q.z > camera.data.clip_start and .02 <= q.x <= .98 and .02 <= q.y <= .98
                           for q in projected):
                        position = candidate
                        break
                camera.data.lens = start_lens
            camera.location = position
            camera.rotation_euler = (target - position).to_track_quat('-Z', 'Y').to_euler()
            last_connected_position = position.copy()
            last_connected_lens = camera.data.lens
            bpy.context.view_layer.update()
            actual_views = [world_to_camera_view(scene, camera, point) for point in visible_points]
        sampled_target = target
        if setup['movement'] == 'handheld' and not interior and blend >= 1:
            base_rotation = camera.rotation_euler.copy()
            local_wobble = Vector((.006 * _scene_math.sin(elapsed * 8.1),
                                   .004 * _scene_math.sin(elapsed * 11.7), 0))
            offset = (base_rotation.to_quaternion() @ local_wobble) * (target - position).length
            trial_target = target + offset
            camera.rotation_euler = (trial_target - position).to_track_quat('-Z', 'Y').to_euler('XYZ', base_rotation)
            bpy.context.view_layer.update()
            trial_views = [world_to_camera_view(scene, camera, point) for point in visible_points]
            if any(base.z > 0 and .02 <= base.x <= .98 and .02 <= base.y <= .98
                   and (trial.z <= 0 or not .02 <= trial.x <= .98 or not .02 <= trial.y <= .98)
                   for base, trial in zip(actual_views, trial_views)):
                camera.rotation_euler = base_rotation
                bpy.context.view_layer.update()
            else:
                actual_views, sampled_target = trial_views, trial_target
        projection_issues = _scene_projection_issues([(p.x, p.y, p.z) for p in actual_views], setup['framing'])
        if projection_issues:
            visible_focus = [key for key in setup['focus'] if not (key == exit_subject and time > exit_start)]
            projection_warnings.append({'frame': frame, 'issues': projection_issues, 'focus': visible_focus,
                'framing': setup['framing'], 'phase': 'transition' if blend < 1 or optical_transition else 'target',
                'measurements': _scene_projection_measurements([(p.x, p.y, p.z) for p in actual_views], setup['framing']),
                'cameraPosition': [round(v, 5) for v in position],
                'cameraTarget': [round(v, 5) for v in target]})
        refit_distance = (position - smoothed_position).length
        if refit_distance > .05:
            motion_warnings.append({'frame': frame, 'reason': 'framing_refit',
                                    'distance': round(refit_distance, 4)})
        if previous_position is not None:
            position_velocity = list((position - previous_position) * 24)
        camera.data.keyframe_insert(data_path='lens',frame=frame)
        _pv_key(camera, frame)
        previous_rotation = camera.rotation_euler.copy()
        previous_position, previous_target = position.copy(), target.copy()
        camera_samples.append({'frame': frame, 'shot': index, 'movement': setup['movement'],
                               'transitioning': blend < 1 or optical_transition, 'focus': setup['focus'], 'framing': setup['framing'],
                               'position': list(position), 'target': list(sampled_target), 'supportTop': support_floor,
                               'lensMm': float(camera.data.lens)})
        if gait_visibility is not None:
            camera_samples[-1].update(gait_visibility)
        if (setup.get('directionPolicy') or {}).get('authoredViewPath'):
            ray = position - sampled_target
            measured = _scene_math.degrees(_scene_math.atan2(ray.x, ray.y))
            requested = _scene_camera_azimuth(setup, u)
            error = (measured - requested + 180) % 360 - 180
            camera_samples[-1]['viewExecution'] = {
                'requestedAzimuth': round(requested, 3), 'measuredAzimuth': round(measured, 3),
                'errorDegrees': round(error, 3),
                'reason': (view_adjustment or 'framing_geometry') if abs(error) > .001 else None,
            }
        if pan_destination is not None:
            end_ray = pan_destination - position
            actual_ray = target - position
            if end_ray.length > 1e-6 and actual_ray.length > 1e-6:
                camera_samples[-1]['panTargetError'] = _scene_math.degrees(actual_ray.angle(end_ray))
        if strict_lock:
            camera_samples[-1]['lockGroup'] = int(lock_key)
        if setup.get('interior'):
            parent=rigs[setup['interior']['parent']]['root'];inverse=parent.matrix_world.inverted()
            camera_samples[-1].update(reference=setup['interior']['parent'],relativePosition=list(inverse @ position),relativeTarget=list(inverse @ target))
    primary_ids = set(scene_visibility_roles(plan)['primary'])
    intervals = []
    for shot_index, s in enumerate(plan['scenes']):
        visual = scenic.get(s.get('sourceCard', shot_index))
        focus_ids = set(s['camera']['focus'])
        subjects = [rigs[key]['root'].name for key in sorted((primary_ids & focus_ids) or focus_ids)]
        start, end = round(s['start'] * 24) + 1, round(s['end'] * 24)
        if visual:
            held = [row for row in camera_samples if row['shot'] == shot_index and row.get('heldActors')]
            if held:
                actors = [rigs[key]['root'].name for key in held[0]['heldActors']]
                intervals.append({'start':held[0]['frame'],'end':held[-1]['frame'],'subjects':actors,'shot':shot_index,
                                  'framing':'medium','allowOcclusion':False})
            continue
        shot_policy = s['camera'].get('directionPolicy', {})
        pan_target = shot_policy.get('panTarget')
        scope = {'shot': shot_index, 'framing': s['camera']['framing'],
                 'allowOcclusion': shot_policy.get('allowOcclusion', False)}
        if pan_target in rigs and end - start >= 4:
            midpoint = (start+end)//2
            intervals.extend(({'start': start, 'end': midpoint, 'subjects': subjects, **scope},
                              {'start': midpoint+1, 'end': end, 'subjects': [rigs[pan_target]['root'].name], **scope}))
        else:
            intervals.append({'start': start, 'end': end, 'subjects': subjects, **scope})
    # Furniture/wall props must remain occluders, not be exempted as actor geometry.
    camera['previs_framing_subjects'] = json.dumps(sorted({key for s in intervals for key in s['subjects']}))
    camera['previs_focus_intervals'] = json.dumps(intervals)
    camera['previs_declarative_framing_checked'] = True
    camera['previs_motion_warnings'] = json.dumps(motion_warnings)
    camera['previs_projection_warnings'] = json.dumps(projection_warnings)
    camera['previs_direction_diagnostics'] = json.dumps(direction_diagnostics)
    _pv_linear([camera])
    return camera_samples


def _scene_refit_measured_camera(scene, rigs, plan, samples, visibility, gaze):
    """Keep a post-gaze replan only if evaluated frames improve."""
    import bpy

    def findings(report, path):
        blocked = {(row['shot'], row['subject'], row['kind'], frame)
                   for row in report.get('criticalIssues', ())
                   for frame in range(row['startFrame'], row['endFrame'] + 1)}
        front = {}
        for item in path:
            camera = plan['scenes'][item['shot']]['camera']
            policy = camera.get('directionPolicy', {})
            if (policy.get('reference') != 'subject' or policy.get('view') != 'front'
                    or item.get('transitioning') or len(item['focus']) != 1
                    or policy.get('frontAnchor') == 'body'):
                continue
            scene.frame_set(item['frame'])
            angle = _scene_face_angle(scene, rigs[item['focus'][0]])
            if angle is not None:
                front[item['shot']] = max(front.get(item['shot'], 0.), angle)
        return blocked, front

    prior_frame = scene.frame_current
    prior_camera = scene.camera
    blocked, front = findings(visibility, samples)
    if not blocked and not any(angle > 70 for angle in front.values()):
        scene.frame_set(prior_frame)
        return samples, visibility, gaze, {'status': 'not_needed'}

    candidate = _scene_build_camera(scene, rigs, plan)
    new_camera = scene.camera
    candidate_gaze = _scene_resolve_gaze(scene, rigs, plan)
    candidate_visibility = previs_validate_visibility({})
    new_blocked, new_front = findings(candidate_visibility, candidate)
    before_error = sum(max(0., angle - 70) for angle in front.values())
    after_error = sum(max(0., angle - 70) for angle in new_front.values())
    accepted = (candidate_visibility.get('checked') and new_blocked <= blocked
                and new_front.keys() == front.keys()
                and not any(angle > max(70., front[shot]) + .01 for shot, angle in new_front.items())
                and (new_blocked < blocked or after_error < before_error - .01))
    report = {'status': 'accepted' if accepted else 'rejected', 'blockedBefore': len(blocked),
              'blockedCandidate': len(new_blocked), 'frontBefore': {str(k): v for k, v in front.items()},
              'frontCandidate': {str(k): v for k, v in new_front.items()}}
    if accepted:
        bpy.data.objects.remove(prior_camera, do_unlink=True)
        new_camera.name = 'CAM_main'
        scene.frame_set(prior_frame)
        return candidate, candidate_visibility, candidate_gaze, report

    scene.camera = prior_camera
    bpy.data.objects.remove(new_camera, do_unlink=True)
    gaze = _scene_resolve_gaze(scene, rigs, plan)
    visibility = previs_validate_visibility({})
    scene.frame_set(prior_frame)
    return samples, visibility, gaze, report


def _scene_fit_offscreen_props(scene, rigs, plan, camera_samples):
    """Keep source-described passive props in a locked shot without touching its camera."""
    import bpy
    from bpy_extras.object_utils import world_to_camera_view
    from mathutils import Vector

    geometry = (plan.get('spatialContext') or {}).get('setGeometry') or {}
    references = [r for r in geometry.get('environmentRefs', ()) if r.get('fitInShot')]
    if not references or not camera_samples or any(
            row['movement'] != 'locked' or row.get('framing') != 'full' or 'lockGroup' not in row
            for row in camera_samples) or len({r['lockGroup'] for r in camera_samples}) != 1:
        return []
    camera = scene.camera
    old_frame = scene.frame_current
    sample_rows = [camera_samples[i] for i in sorted({0, len(camera_samples)//2, len(camera_samples)-1})]
    bounds_by_area = {area['id']: area['bounds'] for area in geometry.get('areas', ())}
    roles = scene_visibility_roles(plan)
    protected = {ident for ident, reasons in roles['protectionReasons'].items()
                 if set(reasons) - {'source_required_visibility'}}
    reports = []

    def rect(points):
        return min(p.x for p in points), min(p.y for p in points), max(p.x for p in points), max(p.y for p in points)

    def overlap(a, b, margin=0):
        return all(a[i] < b[i+2] + margin and b[i] < a[i+2] + margin for i in (0, 1))

    def has_mesh(root):
        return any(obj.type == 'MESH' and not obj.hide_render for obj in [root, *root.children_recursive])

    def projected(points):
        uv = [world_to_camera_view(scene, camera, point) for point in points]
        return rect(uv) if uv and all(p.z > camera.data.clip_start for p in uv) else None

    for reference in references:
        ident = reference['id']
        bounds = bounds_by_area.get(reference['area'])
        if ident in protected or not bounds or ident not in rigs or rigs[ident]['root'].parent is not None:
            continue
        root = rigs[ident]['root']
        if not has_mesh(root):
            continue
        evaluations = []
        for shot in sample_rows:
            scene.frame_set(shot['frame'])
            bpy.context.view_layer.update()
            points = _scene_bounds([root], scene)
            actors = [rect([world_to_camera_view(scene, camera, p) for p in _scene_bounds([rigs[k]['root']], scene)])
                      for k in shot['focus']]
            obstacles = [rect(_scene_bounds([rig['root']], scene)) for k, rig in rigs.items()
                         if k != ident and not rig['root'].hide_render and has_mesh(rig['root'])
                         and rig['root'].get('previs_geometry_role') != 'region']
            evaluations.append((shot['frame'], points, projected(points), actors, obstacles))
        if any(box is None or overlap(box, (0., 0., 1., 1.)) for _, _, box, _, _ in evaluations):
            continue
        offsets = sorted(((x*.25, y*.25) for x in range(-16, 17) for y in range(-12, 13) if x or y),
                         key=lambda xy: xy[0]**2 + xy[1]**2)
        for x, y in offsets:
            offset = Vector((x, y, 0))
            for frame, points, old_box, actors, obstacles in evaluations:
                placement = rect([p + offset for p in points])
                if (any(placement[i] < bounds[i]+.08 or placement[i+2] > bounds[i+2]-.08 for i in (0, 1))
                        or any(overlap(placement, obstacle, .05) for obstacle in obstacles)):
                    break
                scene.frame_set(frame)
                bpy.context.view_layer.update()
                box = projected([p + offset for p in points])
                if (box is None or not all(.025 <= value <= .975 for value in box)
                        or (reference.get('fitSideLocked') and (box[0]+box[2]-1)*(old_box[0]+old_box[2]-1) < 0)
                        or any(overlap(box, actor, .015) for actor in actors)):
                    break
                center = sum(points, Vector((0, 0, 0))) / len(points) + offset
                if _previs_visibility_blocker(scene, bpy.context.evaluated_depsgraph_get(), camera, root,
                                              camera.matrix_world.translation, center):
                    break
            else:
                root.delta_location += offset
                scene.frame_set(old_frame)
                bpy.context.view_layer.update()
                reports.append({'subject': ident, 'status': 'repositioned', 'offset': list(offset),
                                'sampleFrames': [row[0] for row in evaluations]})
                break
        else:
            reports.append({'subject': ident, 'status': 'unresolved', 'reason': 'no_clear_in_frame_placement'})
    scene.frame_set(old_frame)
    bpy.context.view_layer.update()
    return reports


def _scene_secondary_visibility(scene, rigs, plan, before):
    import bpy
    names={}
    for ident,rig in rigs.items():
        for obj in [rig['root'], *rig['root'].children_recursive]:
            names[obj.name]=ident
    fps=scene.render.fps / getattr(scene.render,'fps_base',1)
    intentional = {names.get(name) for row in before.get('subjects', ())
                   for name in row.get('intentionalOccluders', ())}
    candidates = [row for row in secondary_occlusion_candidates(plan,before,fps,names)
                  if row['id'] not in intentional]
    report={'roles':scene_visibility_roles(plan),'candidates':candidates,'hidden':[],
            'phase':'after_geometry_and_placement_correction','rechecked':False,
            'policy':{'minimumBodyOcclusionSeconds':.5,'frequentFrameRatio':.3,
                      'sustainedSeconds':1,'sustainedMinimumRatio':.1}}
    protected=set(report['roles']['protected'])
    report['protectedOccluders']=sorted({names[name] for row in before.get('subjects',[])
        for name in row.get('bodyOccluderFrames',{}) if names.get(name) in protected})
    if not candidates or not before.get('criticalIssues'):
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
        before_critical = {(row['subject'], row['shot'], row['kind'], frame)
                           for row in before['criticalIssues'] for frame in range(row['startFrame'], row['endFrame'] + 1)}
        after_critical = {(row['subject'], row['shot'], row['kind'], frame)
                          for row in after['criticalIssues'] for frame in range(row['startFrame'], row['endFrame'] + 1)}
        if after.get('checked') and after_critical < before_critical and blocked(after)<blocked(before):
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


def _scene_capture_composition(scene, rigs, plan, pair_reports, grip_history):
    """Measure final keyed geometry; projected presence is not occlusion visibility."""
    import bpy
    from bpy_extras.object_utils import world_to_camera_view
    samples = []
    old_frame = scene.frame_current
    try:
        for index, shot in enumerate(plan['scenes']):
            for frame in [f for f in execution_sample_frames(plan, scene.frame_start, scene.frame_end)
                          if execution_shot_index(plan, (f-1)/24) == index]:
                scene.frame_set(frame)
                bpy.context.view_layer.update()
                camera = scene.camera
                objects = []
                for ident, rig in rigs.items():
                    if all(obj.hide_render for obj in rig['parts'].values()):
                        objects.append({'id':ident,'center':None,'bbox':None,'inFront':None,
                                        'intersectsFrame':False,'rendered':False,
                                        'worldPosition':[round(float(v),4) for v in rig['root'].matrix_world.translation],
                                        'worldYaw':round(_scene_math.degrees(rig['root'].matrix_world.to_euler().z),3),
                                        'state':{k:v for k,v in sample_track(plan,ident,(frame-1)/24).items()
                                                 if k in ('action','phase','posture','target','gesture_action','gesture_target','vocal_action')},
                                        'stateEvidence':'python_execution_sampler',
                                        'ownership':rig.get('attachmentSamples',{}).get(frame,[])})
                        continue
                    points = _scene_bounds([rig['root']], scene, 'full')
                    projected = [world_to_camera_view(scene, camera, point) for point in points]
                    front = bool(projected) and all(p.z > camera.data.clip_start for p in projected)
                    box = ([min(p.x for p in projected), 1 - max(p.y for p in projected),
                            max(p.x for p in projected), 1 - min(p.y for p in projected)] if front else None)
                    state = sample_track(plan, ident, (frame - 1) / 24)
                    objects.append({'id':ident, 'center':[round((box[0]+box[2])/2,4),round((box[1]+box[3])/2,4)] if box else None,
                        'bbox':[round(float(v),4) for v in box] if box else None,
                        'inFront':front, 'intersectsFrame':bool(box and box[2]>0 and box[0]<1 and box[3]>0 and box[1]<1), 'rendered':True,
                        'worldPosition':[round(float(v),4) for v in rig['root'].matrix_world.translation],
                        'worldYaw':round(_scene_math.degrees(rig['root'].matrix_world.to_euler().z),3),
                        'meshBounds':_scene_mesh_bounds(scene,rig),
                        'worldBounds':({'min':[round(float(min(p[i] for p in points)),4) for i in range(3)],
                                       'max':[round(float(max(p[i] for p in points)),4) for i in range(3)]} if points else None),
                        'state':{k:state[k] for k in ('action','phase','posture','target','gesture_action','gesture_target','vocal_action','headYaw','headPitch','headRoll','headMotion','headApproximate','headUnverified','gazeTarget','tracking','expression_action','expressionWeights') if k in state},
                        'headWorldYaw':(round(_scene_math.degrees((rig['parts'].get('Head') or rig['parts'].get('head')).matrix_world.to_euler().z),3)
                                        if 'Head' in rig['parts'] or 'head' in rig['parts'] else None),
                        'headVisible':_scene_head_visible(scene,rig),
                        'faceAngle':_scene_face_angle(scene,rig),
                        'bodyAngle':_scene_camera_facing_angle(scene,rig,body=True),
                        'stateEvidence':'python_execution_sampler',
                        'ownership':rig.get('attachmentSamples', {}).get(frame, []),
                        'joints':{name:[round(float(v),4) for v in rig['parts'][name].matrix_world.translation]
                                  for name in ('L_Hand','R_Hand','L_Foot','R_Foot','Head','Pelvis','Torso') if name in rig['parts']}})
                    policy = shot['camera'].get('directionPolicy') or {}
                    if policy.get('followHeading') and ident in shot['camera']['focus']:
                        from mathutils import Vector
                        heading = scene_travel_heading(plan, ident, (frame - 1) / 24, objects[-1]['worldYaw'])
                        front = Vector(_scene_rotate_xy((0, 1, 0), heading))
                        toward = camera.matrix_world.translation - rig['root'].matrix_world.translation
                        toward.z = 0
                        if toward.length > 1e-8:
                            objects[-1]['travelAngle'] = _scene_math.degrees(front.angle(toward))
                    arm_evidence=rig.get('armEvidence',{}).get(frame)
                    if arm_evidence:
                        objects[-1]['armGestureEvidence']=arm_evidence
                    measured_gaze=rig.get('gazeSamples',{}).get(frame)
                    if measured_gaze:
                        objects[-1]['gazeMeasurement']=measured_gaze
                        executed=objects[-1]['state']
                        executed.update(headYaw=measured_gaze['yaw'],headPitch=measured_gaze['pitch'],
                                        headRoll=measured_gaze['roll'])
                        if measured_gaze.get('status')=='unverified':
                            executed['headUnverified']=True
                        else:
                            executed.pop('headUnverified',None)
                    declared=next(s for s in plan['subjects'] if s['id']==ident)
                    if declared['kind']=='prop':
                        objects[-1]['supportSurface']=_scene_measured_support(scene,rig,declared)
                        if scene_prop_key(declared) in ('book','document') and 'part_1' in rig['parts']:
                            cover = rig['parts']['part_1'].rotation_euler
                            objects[-1]['openingAngle'] = round(_scene_math.degrees(cover.to_quaternion().angle), 3)
                        if scene_prop_key(declared) in ('door', 'fridge') and 'part_0' in rig['parts']:
                            leaf = rig['parts']['part_0'].rotation_euler
                            objects[-1]['openingAngle'] = round(_scene_math.degrees(abs(leaf.z)), 3)
                        wearer=rig.get('wornSamples',{}).get(frame)
                        if wearer:
                            objects[-1]['bodyAttachment']=wearer
                        places=[target for start,target in rig.get('placementEvents',[]) if start<=frame]
                        if places and places[-1] and not objects[-1].get('ownership'):
                            objects[-1]['placedOn']=places[-1]
                    elif declared['kind']=='human':
                        from mathutils import Vector
                        posture = state['action'] if state['action'] in (*_HELD_POSTURES, 'sit_up') else state.get('posture')
                        contact = {'sit':'Pelvis','sit_up':'Pelvis','kneel':'L_Knee',
                                   'lie_down':'Torso','lie_prone':'Nose'}.get(posture)
                        floor_transition = ({state['action'], state.get('posture')} == {'sit', 'kneel'}
                                            and state['phase'] < 1
                                            and next((scene_environment_type(obj) == 'floor'
                                                      for obj in plan['subjects'] if obj['id'] == state.get('target')), False))
                        if floor_transition and objects[-1]['meshBounds']:
                            # Contact transfers between knees, feet and pelvis on the same plane.
                            bottom = objects[-1]['meshBounds']['min'][2]
                            position = rig['root'].matrix_world.translation
                            objects[-1]['postureContact'] = [round(position.x,4),round(position.y,4),round(bottom,4)]
                        elif contact:
                            part = rig['parts'][contact]
                            position = part.matrix_world.translation
                            bottom = min((part.matrix_world @ Vector(corner)).z for corner in part.bound_box)
                            objects[-1]['postureContact'] = [round(position.x,4),round(position.y,4),round(bottom,4)]
                by_id = {obj['id']:obj for obj in objects}
                collisions=[]
                for requirement in plan.get('executionLinks',{}).get('requirements',[]):
                    if requirement['kind']!='collision_free' or not requirement['start']<=(frame-1)/24<requirement['end']:continue
                    a=by_id.get(requirement['subject'],{}).get('meshBounds');b=by_id.get(requirement['target'],{}).get('meshBounds')
                    overlap=bool(a and b and all(min(a['max'][i],b['max'][i])-max(a['min'][i],b['min'][i])>.005 for i in range(3)))
                    intersects=_scene_surface_intersects(scene,rigs[requirement['subject']],rigs[requirement['target']]) if overlap else False
                    collisions.append({'subject':requirement['subject'],'target':requirement['target'],'classification':'surface_intersection' if intersects else 'aabb_overlap_only' if overlap else 'separated','containmentChecked':False})

                support_pairs={(r['subject'],r['target']) for r in plan.get('spatialContext',{}).get('relations',[])
                               if r['kind']=='supported_by' and (r.get('scope')!='initial' or frame<=2)}
                support_pairs.update((o['id'],o['placedOn']) for o in objects if o.get('placedOn'))
                for child,parent in sorted(support_pairs):
                    actor,target=by_id.get(child),by_id.get(parent)
                    if not actor or not target or actor.get('ownership') or actor.get('bodyAttachment'):
                        continue
                    if any(a['subject']==child and a['start']<=(frame-1)/24<a['end']
                           for a in plan.get('executionLinks',{}).get('attachments',[])):
                        continue
                    if actor.get('placedOn') and actor['placedOn']!=parent:
                        continue
                    a,b=actor.get('meshBounds'),target.get('meshBounds')
                    if a and b and all(min(a['max'][i],b['max'][i])-max(a['min'][i],b['min'][i])>.008 for i in range(3)):
                        if _scene_surface_intersects(scene,rigs[child],rigs[parent]):
                            state = actor.get('state') or {}
                            if ('sit' in (state.get('action'), state.get('posture'))
                                    and actor.get('postureContact') and target.get('supportSurface')
                                    and _scene_surface_intersects(scene,rigs[child],rigs[parent],.01) is False):
                                collisions.append({'subject':child,'target':parent,'classification':'shallow_seat_contact',
                                                   'scope':'support_contact','verticalClearance':.01})
                                continue
                            collisions.append({'subject':child,'target':parent,'classification':'surface_intersection',
                                               'scope':'support_contact','containmentChecked':False})

                for contact in plan.get('executionLinks',{}).get('contacts',[]):
                    if not contact['start'] <= (frame-1)/24 < contact['end']:continue
                    actor=by_id.get(contact['subject']);part=rigs[contact['subject']]['parts'].get('L_Hand' if contact['hand']=='left' else 'R_Hand')
                    anchor=rigs[contact['target']].get('anchors',{}).get(contact['anchor'])
                    if actor is not None and part and anchor:
                        actor.setdefault('anchorContacts',[]).append({'target':contact['target'],'anchor':contact['anchor'],'hand':contact['hand'],'distance':float((part.matrix_world.translation-anchor.matrix_world.translation).length)})
                for ident,rig in rigs.items():
                    if ident in by_id:
                        by_id[ident]['anchors']={name:list(a.matrix_world.translation) for name,a in rig.get('anchors',{}).items()}
                        if 'face' in rig:
                            face=rig['face']
                            by_id[ident]['facialMeasurement']={
                                'eyeHeight':round(float(face['LEye'].scale.z),5),
                                'browAngle':round(float(face['LBrow'].rotation_euler.y),5)}
                        by_id[ident]['partRotations']={name:list(part.rotation_euler) for name,part in rig['parts'].items() if name=='tail' or name.startswith('part_')}
                        parent=next((a['parent'] for a in plan.get('executionLinks',{}).get('attachments',[])
                                     if a['subject']==ident and a['start']<=(frame-1)/24<a['end']),None)
                        if parent:
                            by_id[ident]['parentId']=parent

                for ident, obj in by_id.items():
                    state = obj.get('state', {})
                    action = state.get('gesture_action') or state.get('action')
                    target_id = state.get('gesture_target') if state.get('gesture_action') is not None else state.get('target')
                    gesture=sample_track(plan,ident,(frame-1)/24)
                    side=gesture.get('gesture_hand') or 'right'
                    if parallel:=gesture.get('parallelHold'):
                        bounds=by_id[parallel['target']].get('worldBounds')
                        palm=obj.get('joints',{}).get('L_Hand' if parallel['hand']=='left' else 'R_Hand')
                        anchor=next((c for c in obj.get('anchorContacts',()) if c['target']==parallel['target']
                                     and c['hand']==parallel['hand']),None)
                        if anchor:
                            obj.setdefault('contacts',[]).append({**anchor,'evidence':'measured_anchor'})
                        elif bounds and palm:
                            center=[(a+b)/2 for a,b in zip(bounds['min'],bounds['max'])]
                            obj.setdefault('contacts',[]).append({'target':parallel['target'],'hand':parallel['hand'],
                                'distance':round(_scene_math.dist(palm,center),5),'evidence':'measured_geometry'})
                    hand_key='L_Hand' if side=='left' else 'R_Hand'
                    if action not in ('hold','handshake') or target_id not in rigs or hand_key not in rigs[ident]['parts'] or (action=='handshake' and any(
                        row['subject']==ident and row['target']==target_id and row['action']==action for row in pair_reports
                    )):
                        continue
                    hand = rigs[ident]['parts'][hand_key].matrix_world.translation
                    anchor=next((c for c in obj.get('anchorContacts',()) if c['target']==target_id and c['hand']==side),None)
                    if anchor:
                        obj.setdefault('contacts',[]).append({**anchor,'evidence':'measured_anchor'})
                        continue
                    grip_anchor = rigs[target_id].get('anchors', {}).get('vocal_grip')
                    if action == 'hold' and grip_anchor is not None:
                        point = grip_anchor.matrix_world.translation
                    elif action=='handshake' and 'R_Hand' in rigs[target_id]['parts']:
                        point = rigs[target_id]['parts']['R_Hand'].matrix_world.translation
                    else:
                        bounds = _scene_bounds([rigs[target_id]['root']],scene,'full')
                        if not bounds:
                            continue
                        from mathutils import Vector
                        point = Vector(tuple((min(p[i] for p in bounds)+max(p[i] for p in bounds))/2 for i in range(3)))
                    obj.setdefault('contacts',[]).append({'target':target_id,'hand':side,
                        'distance':round(float((hand-point).length),5),'evidence':'measured_geometry'})
                samples.append({'frame':frame, 'time':round((frame-1)/24,6), 'shot':index,'collisions':collisions,'groundHeight':max(float(p.z) for p in _scene_bounds([scene.objects['ENV_floor']],scene,'full')),
                    'camera':{'position':[round(float(v),4) for v in camera.matrix_world.translation],
                              'rotation':[round(float(v),4) for v in camera.matrix_world.to_euler()],
                              'lens':float(camera.data.lens),
                              'directionPolicy':shot['camera'].get('directionPolicy')}, 'subjects':objects})
    finally:
        scene.frame_set(old_frame)
    return {'version':1, 'source':'evaluated_blender_geometry',
            'coordinates':'viewer_screen_xy_top_left; offscreen values are not clamped',
            'visibility':'projection_only; occlusion_unknown', 'samples':samples,
            'contactValidation':measured_contact_validation(plan,samples,pair_reports,grip_history)}


def _scene_key_scope_visibility(scene,rigs,plan,scopes):
    """Apply visibility after structural geometry and camera use have settled."""
    ranges,known=scopes
    pursuit = {ident: (group['start'], group['end']) for group in plan.get('pursuitGroups', ())
               for ident in group['members']}
    absent = [(shot['start'], shot['end'], shot['camera']['directionPolicy']['absentSubject'])
              for shot in plan['scenes'] if (shot['camera'].get('directionPolicy') or {}).get('absentSubject')]
    absent_ids = {actor for _, _, actor in absent}
    if len(ranges)<2 and not pursuit and not absent:
        return {}
    parents={row['parent'] for row in plan.get('executionLinks',{}).get('attachments',())}
    protected=parents | {row.get(key) for row in plan['tracks']
                        for key in ('target','interactionTarget','releaseTarget')}
    protected.update(row['prop'] for row in plan.get('initialOwnership',()))
    protected.update(row.get('target') for row in plan.get('spatialContext',{}).get('relations',()))
    protected.update(row.get('target') for row in plan.get('executionLinks',{}).get('contacts',()))
    mesh_owners={}
    for subject in plan['subjects']:
        ident=subject['id']
        if ident not in pursuit and ident not in absent_ids and (ident not in known or all(ident in row[2] for row in ranges)):
            continue
        if subject['kind']=='prop' and (ident in protected or 'signalSwitchAt' in subject):
            continue
        root=rigs[ident]['root']
        mesh_owners.update({mesh:ident for mesh in (root,*root.children_recursive) if mesh.type=='MESH'})
    if not mesh_owners:
        return {}
    previous=scene.frame_current
    observed=[]
    excluded_by_frame={}
    scoped_ids=set(mesh_owners.values())
    try:
        for frame in range(scene.frame_start,scene.frame_end+1):
            time=(frame-scene.frame_start)/scene.render.fps
            visible=next((ids for start,end,ids in ranges if start<=time<end),known)
            visible = (visible - pursuit.keys()) | {ident for ident, (start, end) in pursuit.items() if start <= time < end}
            visible = visible - {actor for start, end, actor in absent if start <= time < end}
            excluded_by_frame[frame]=scoped_ids-visible
            scene.frame_set(frame)
            observed.append((frame,[(mesh,mesh.hide_render or ident not in visible)
                                     for mesh,ident in mesh_owners.items()]))
        for frame,states in observed:
            for mesh,hidden in states:
                mesh.hide_render=hidden
                mesh.keyframe_insert(data_path='hide_render',frame=frame)
    finally:
        scene.frame_set(previous)
    return excluded_by_frame


def _scene_measure_object_contacts(scene,rigs,plan,scopes):
    """Check authored impulse and reception at the actual trajectory boundaries."""
    from mathutils import Vector
    impulses=('kick','kick_left','throw_arm','swing_equipment')
    reports=[]
    previous=scene.frame_current
    try:
        for route in plan['tracks']:
            mode=(route.get('motion') or {}).get('mode')
            if mode not in OBJECT_FLIGHT_MODES:
                continue
            ball=route['subject']
            events=[(row,route['start'],'release') for row in plan['tracks']
                    if row['action'] in impulses and ball in (row.get('target'),row.get('interactionTarget'))
                    and row['subject'] != route.get('target')
                    and row['start']<=route['start']<row['end']]
            events.extend((row,route['end'],'receive') for row in plan['tracks'] if (
                row['action']=='hold' and row.get('target')==ball and abs(row['start']-route['end'])<=1/24
                or row['action'] in impulses and row['subject']==route.get('target')
                and ball in (row.get('target'),row.get('interactionTarget'))
                and (row['start'] <= route['end'] < row['end']
                     or route['end'] == row['end'] == plan['scenes'][-1]['end'])))
            for row,when,phase in events:
                actor=row['subject']
                if not interaction_track_enabled(scopes,row,min(when,row['end']-1.e-8)):
                    continue
                frame=min(scene.frame_end,max(scene.frame_start,round(when*scene.render.fps)+scene.frame_start))
                scene.frame_set(frame)
                points=_scene_bounds([rigs[ball]['root']],scene,'full')
                if not points:
                    continue
                low=[min(point[i] for point in points) for i in range(3)]
                high=[max(point[i] for point in points) for i in range(3)]
                action=row['action']
                if action=='swing_equipment':
                    tool=rigs.get(row.get('target')) if row.get('interactionTarget')==ball else None
                    if not tool:
                        reports.append({'subject':actor,'target':ball,'type':phase,'action':action,'frame':frame,
                                        'status':'unverified','reason':'swing_tool_not_bound'})
                        continue
                    assembly=_scene_bounds([tool['root']],scene,'full')
                    if not assembly:
                        continue
                    gap=[max(0.,min(point[i] for point in assembly)-high[i],
                             low[i]-max(point[i] for point in assembly)) for i in range(3)]
                    distance=Vector(gap).length
                else:
                    side='L' if action=='kick_left' or row.get('hand')=='left' else 'R'
                    part=rigs[actor]['parts'].get(side+('_Foot' if action.startswith('kick') else '_Hand'))
                    if not part:
                        continue
                    point=part.matrix_world.translation
                    distance=Vector([max(0.,low[i]-point[i],point[i]-high[i]) for i in range(3)]).length
                reports.append({'subject':actor,'target':ball,'type':phase,'action':action,'frame':frame,
                                'distance':round(distance,5),'status':'matched' if distance<=.08 else 'mismatch'})
    finally:
        scene.frame_set(previous)
    return reports


def _scene_drop_landing(scene, rigs, track, origin):
    import re

    rig = rigs[track['subject']]
    target = rigs.get(track.get('target'))
    quote = (track.get('motion') or {}).get('evidence') or ''
    target_points = ()
    if target and target['root'].get('previs_kind') == 'human':
        if re.search(r'(?:얼굴|이마|머리)\s*(?:위|쪽|에|로)|\b(?:face|forehead|head)\b', quote, re.I):
            head = target['parts'].get('Head')
            if head:
                from mathutils import Vector
                target_points = [head.matrix_world @ Vector(corner) for corner in head.bound_box]
    elif target:
        target_points = _scene_bounds([target['root']], scene, 'full')
    if not target_points:
        return track['position']
    points = _scene_bounds([rig['root']], scene, 'full')
    root_z = rig['root'].matrix_world.translation.z
    bottom_offset = root_z - min((point.z for point in points), default=root_z)
    return [(min(p[i] for p in target_points) + max(p[i] for p in target_points)) / 2 for i in (0, 1)] + [
        max(p[2] for p in target_points) + bottom_offset]


def _scene_build_rigs(scene, plan, body_expressions):
    import bpy
    rigs = {}
    component_targets={t.get('target') for t in plan['tracks'] if t['action'] in (
        'open_door','close_door','open_drawer','close_drawer','turn_page','read_book','close_book','press_button',
        'open_slide','close_slide','steer','shift_gear')}
    for s in plan['subjects']:
        if s['kind'] == 'human':
            rig = previs_humanoid(s['id'], (0, 0, 0), (*s['color'], 1))
            if body_expressions and any(t['subject']==s['id'] and t['action'] in EXPRESSION_ACTIONS for t in plan['tracks']):
                rig['bodyExpressions'] = True
            point_sides={side for t in plan['tracks'] if t['subject']==s['id'] and t['action']=='point'
                         for side in ({'left': ('L',), 'right': ('R',)}.get(t.get('hand'), ('L', 'R')))}
            if any(t['subject']==s['id'] and t['action'] in ('press_button','use_phone','zoom_phone','type_keyboard','use_mouse')
                   for t in plan['tracks']):
                point_sides.update(('L','R'))
            for side in sorted(point_sides):
                key=side+'_Index'
                index=_scene_primitive(s['id']+'_'+key,'sphere',(0,0,0),(.035,.035,.12),s['color'],rig['root'])
                index.hide_render=True
                rig['parts'][key]=index
        elif s['kind'] in ('quadruped', 'bird'):
            rig = _scene_animal(s)
        elif s.get('geometryRole') == 'region':
            root = bpy.data.objects.new(s['id'], None)
            scene.collection.objects.link(root)
            root['previs_geometry_role'] = 'region'
            root['previs_region_size'] = s['size']
            rig = {'root': root, 'parts': {}, 'anchors': {}}
        else:
            root = bpy.data.objects.new(s['id'], None)
            scene.collection.objects.link(root)
            root['previs_prop_type'] = scene_prop_key(s) or scene_environment_type(s) or 'generic'
            geometry = scene_prop_frame(s)
            definitions = scene_local_prop_parts(s, geometry)
            parts = {}
            for index, (shape, position, size, shade) in enumerate(definitions):
                color = tuple(max(0, min(1, channel * shade)) for channel in s['color'])
                if scene_prop_key(s) in ('traffic_signal','pedestrian_signal') and index in (2,3):
                    color=(.97,.055,.035) if index==2 else (.08,.92,.24)
                parts['part_' + str(index)] = _scene_primitive(
                    s['id'] + '_part_' + str(index), shape, position, size, color, root)
            rig = {'root': root, 'parts': parts}
            if s.get('sizeMode')=='dimensions':
                rig['catalogFrame']=geometry[1:]
        if s['kind']=='prop' and s.get('geometryRole') != 'region':
            rig['anchors']={}
            for name,offset in scene_anchor_definitions(s).items():
                anchor=bpy.data.objects.new(s['id']+'_anchor_'+name,None)
                scene.collection.objects.link(anchor);anchor.parent=rig['root'];anchor.location=offset
                rig['anchors'][name]=anchor
        rig['root']['previs_entity_id'] = s['id']
        rig['root']['previs_kind'] = s['kind']
        rig['root']['previs_label'] = s['label']
        rig['root'].scale = s['size']
        previous = ((plan.get('movieOpening') or {}).get('subjects') or {}).get(s['id'], {})
        if s['kind']=='prop' and (s['id'] in component_targets or previous.get('componentGeometry')
                or s.get('doorInitialOpen') and scene_prop_key(s) in ('door','fridge')
                or s.get('bookInitialOpen') and scene_prop_key(s) == 'book'):
            # Rotating nonuniformly scaled children would shear a hinged component.
            rig['componentDimensions']=s['size'][:]
            for part in [*rig['parts'].values(),*rig['anchors'].values()]:
                part.location=[a*b for a,b in zip(part.location,s['size'])]
                part.scale=[a*b for a,b in zip(part.scale,s['size'])]
            rig['root'].scale=(1,1,1)
        rig['root'].location = s['position']
        rigs[s['id']] = rig
    return rigs, component_targets


def _scene_animate_displays(scene, rigs, plan):
    if plan.get('displayChanges'):
        # A flat color change marks the preview event without fabricating screen contents.
        screen_parts = {'display': 'part_1', 'phone': 'part_1', 'laptop': 'part_2',
                        'tv': 'part_0', 'monitor': 'part_0', 'blackboard': 'part_0'}
        states = {}
        for change in plan['displayChanges']:
            rig = rigs[change['subject']]
            surface = rig['parts'].get(screen_parts.get(rig['root'].get('previs_prop_type')))
            if surface is None:
                continue
            material = surface.data.materials[0]
            ident = change['subject']
            frame = min(scene.frame_end, _scene_math.ceil(change['time'] * scene.render.fps - 1e-9) + 1)
            if ident not in states:
                states[ident] = (tuple(material.diffuse_color), False)
                material.keyframe_insert(data_path='diffuse_color', frame=1)
            initial, active = states[ident]
            if frame > 1:
                material.keyframe_insert(data_path='diffuse_color', frame=frame - 1)
            material.diffuse_color = initial if active else (.24, .65, .86, 1.)
            material.keyframe_insert(data_path='diffuse_color', frame=frame)
            states[ident] = (initial, not active)


def _scene_animate_fixtures(scene, rigs, plan, component_targets):
    fixture_timing = []
    passages = {track['passage']['boundary'] for track in plan['tracks'] if track.get('passage')}
    for fixture in plan['subjects']:
        rig=rigs[fixture['id']]
        role=scene_prop_key(fixture)
        prior = ((plan.get('movieOpening') or {}).get('subjects') or {}).get(fixture['id'], {})
        inherited = prior.get('componentValue')
        if inherited is not None and role in ('door', 'fridge', 'drawer', 'book', 'sliding_door', 'subway_door'):
            _operation_geometry(rig, role, inherited, apply=True)
            rig['componentValue'] = inherited
            for name in rig['componentStart']:
                _pv_key(rig['parts'][name], 1)
        if inherited is None and role in ('door','fridge') and fixture.get('doorInitialOpen'):
            # A door declared open on a linked walkable route starts with its
            # leaf parallel to travel. The existing aperture and leaf checks
            # still evaluate the actual geometry at every frame.
            angle = 58 if role == 'fridge' else 90 if fixture['id'] in passages else 72
            initial = _scene_math.radians(angle)
            _operation_geometry(rig,role,initial,apply=True)
            rig['componentValue']=initial
            for part in rig['componentStart']:
                _pv_key(rig['parts'][part],1)
            fixture_timing.append({'id':fixture['id'],'kind':role,'initialAngle':initial})
        if inherited is None and role == 'book' and fixture.get('bookInitialOpen'):
            initial = _scene_math.radians(125.)
            _operation_geometry(rig, role, initial, apply=True)
            rig['componentValue'] = initial
            for part in rig['componentStart']:
                _pv_key(rig['parts'][part], 1)
            fixture_timing.append({'id': fixture['id'], 'kind': role, 'initialAngle': initial})
        if role in ('traffic_signal','pedestrian_signal') and 'signalSwitchAt' in fixture:
            first='green' if role=='traffic_signal' else 'red'
            change_frame=1+int(_scene_math.ceil(fixture['signalSwitchAt']*24-1e-8))
            before=(first!='red',first!='green')  # Per-lens hide_render.
            for index, hidden in zip((2,3),before):
                part=rig['parts']['part_'+str(index)]
                part.hide_render=hidden
                part.keyframe_insert(data_path='hide_render',frame=1)
                part.hide_render=not hidden
                part.keyframe_insert(data_path='hide_render',frame=change_frame)
            fixture_timing.append({'id':fixture['id'],'kind':role,'initial':first,
                                   'switchFrame':change_frame,'switchTime':(change_frame-1)/24})
        if role in ('subway_door','sliding_door') and 'doorOpenAt' in fixture and fixture['id'] not in component_targets:
            start=fixture['doorOpenAt']
            end=start+max(1/24,fixture.get('doorOpenDuration',.7))
            frames=range(1,scene.frame_end+1)
            for index, sign in ((0,-1),(1,1)):
                part=rig['parts']['part_'+str(index)]
                rest=part.location.x
                for frame in frames:
                    time=(frame-1)/24
                    phase=_prop_ease((time-start)/(end-start))
                    if fixture.get('doorInitialOpen') and time<start:
                        close=fixture.get('doorCloseAt',0.)
                        period=max(1/24,fixture.get('doorCloseDuration',.7))
                        phase=1-_prop_ease((time-close)/period)
                    part.location.x=rest+sign*.50*phase
                    part.keyframe_insert(data_path='location',frame=frame)
            fixture_timing.append({'id':fixture['id'],'kind':role,'openingStartsAt':start,'openAt':end})
    return fixture_timing


def _scene_apply_camera_facing(scene, rigs, plan, samples, scene_resets, vocal_grip_props):
    import bpy
    facing_diagnostics = []
    facing_tracks = [t for t in plan['tracks'] if t.get('faceCamera') and t.get('action') == 'turn' and t.get('bodyPart')!='head']
    if facing_tracks:
        from mathutils import Vector
        from bpy_extras.object_utils import world_to_camera_view
        updated_projection = []
        held_corrections, release_corrections = {}, {}
        root_motion_by_prop = {s['id']: [t for t in plan['tracks'] if t['subject'] == s['id']
                                       and t['action'] in ('move', 'fly', 'fall', 'turn')]
                               for s in plan['subjects'] if s['kind'] == 'prop'}
        for frame in range(scene.frame_start, scene.frame_end + 1):
            scene.frame_set(frame)
            bpy.context.view_layer.update()
            time = (frame - 1) / 24
            held_actors = {actor for rig in rigs.values() for actor in rig.get('attachmentSamples',{}).get(frame,[])}
            hands_before = {(actor,side):list(rigs[actor]['parts'][part].matrix_world.translation)
                for actor in held_actors for side,part in [('left','L_Hand'),('right','R_Hand')]}
            yaw_before = {actor:rigs[actor]['root'].rotation_euler.z for actor in held_actors}
            centers_before={}
            roots_before = {}
            facing_head_yaws={}
            for ident,rig in rigs.items():
                if rig.get('attachmentSamples',{}).get(frame):
                    roots_before[ident] = rig['root'].location.copy()
                    bounds=_scene_bounds([rig['root']],scene,'full')
                    centers_before[ident]=[(min(p[i] for p in bounds)+max(p[i] for p in bounds))/2 for i in range(3)]
            for track in facing_tracks:
                if not track['start'] <= time < track['end']:
                    continue
                root = rigs[track['subject']]['root']
                before = _scene_math.degrees(root.rotation_euler.z)
                turn_duration = (track['end'] - track['start']) * track.get('faceCameraTurnFraction', 1.)
                u = min(1., (time - track['start']) / max(1 / 24, turn_duration - 1 / 24))
                weight = u * u * (3 - 2 * u)
                after = face_camera_yaw(root.matrix_world.translation, scene.camera.matrix_world.translation, before, weight)
                root.rotation_euler.z = _scene_math.radians(after)
                root.keyframe_insert(data_path='rotation_euler', frame=frame)
                state=sample_track(plan,track['subject'],time)
                head_yaw=camera_facing_head_yaw(plan,track['subject'],time,state.get('headYaw',0),weight,
                    align_to_camera='faceCameraTurnFraction' in track)
                facing_head_yaws[track['subject']]=head_yaw
                state['headYaw']=head_yaw
                parts=rigs[track['subject']]['parts']
                bend=parts['Torso'].rotation_euler.x
                _scene_apply_head(parts,state,0.,frame,center=parts['Head'].location.copy(),
                                  bend=bend*.5 if bend>0 else bend)
                desired = face_camera_yaw(root.matrix_world.translation, scene.camera.matrix_world.translation, after)
                facing_diagnostics.append({'frame': frame, 'subject': track['subject'], 'beforeYaw': before,
                    'afterYaw': after, 'remainingAngle': abs((desired - after + 180) % 360 - 180), 'weight': weight})
            bpy.context.view_layer.update()
            # Preserve grip ownership when camera-facing correction rotates a holder.
            hands_after={(actor,side):list(rigs[actor]['parts'][part].matrix_world.translation)
                for actor in held_actors for side,part in [('left','L_Hand'),('right','R_Hand')]}
            yaw_deltas={a:_scene_math.degrees(rigs[a]['root'].rotation_euler.z-yaw_before[a]) for a in held_actors}
            for ident,rig in rigs.items():
                holders = rig.get('attachmentSamples',{}).get(frame,[])
                if holders:
                    sides=rig.get('attachmentHands',{}).get(frame,{a:'right' for a in holders})
                    goal,angle=held_prop_pose(centers_before[ident],sides,hands_before,hands_after,yaw_deltas)
                    rig['root'].rotation_euler.z += _scene_math.radians(angle)
                    bpy.context.view_layer.update()
                    bounds=_scene_bounds([rig['root']],scene,'full')
                    center=Vector(tuple((min(p[i] for p in bounds)+max(p[i] for p in bounds))/2 for i in range(3)))
                    rig['root'].location += Vector(goal)-center
                    _pv_key(rig['root'],frame)
            bpy.context.view_layer.update()
            held_goals={}
            for rig in rigs.values():
                holders = rig.get('attachmentSamples',{}).get(frame,[])
                if holders:
                    from mathutils import Vector
                    bounds = _scene_bounds([rig['root']],scene,'full')
                    goal = Vector(tuple((min(p[i] for p in bounds)+max(p[i] for p in bounds))/2 for i in range(3)))
                    for actor in holders:
                        side=rig.get('attachmentHands',{}).get(frame,{}).get(actor,'right')
                        offset=Vector(rig.get('attachmentContactOffsets',{}).get(frame,[0,0,0]))
                        held_goals.setdefault(actor,{})[side]=list(goal-offset)
            for actor,goals in held_goals.items():
                state=sample_track(plan,actor,time)
                if actor in facing_head_yaws:state['headYaw']=facing_head_yaws[actor]
                state.update(yaw=_scene_math.degrees(rigs[actor]['root'].rotation_euler.z),heldHands=goals)
                for prop in vocal_grip_props:
                    binding = rigs[prop].get('vocalGripSamples', {}).get(frame)
                    if binding and binding[0] == actor:
                        state.setdefault('vocalGrips', {})[binding[1]] = binding[2]
                        state.setdefault('compactGrips', []).append(binding[1])
                apply_locomotion_pose(plan, actor, time, state)
                _scene_apply_human(rigs[actor], state, frame, preserve_root=True)
            bpy.context.view_layer.update()
            for prop in vocal_grip_props:
                binding = rigs[prop].get('vocalGripSamples', {}).get(frame)
                if binding:
                    owner, side, weight = binding
                    _scene_pin_vocal_prop(scene, rigs[prop], rigs[owner], side, weight, frame)
            if frame in scene_resets:
                held_corrections.clear()
                release_corrections.clear()
            for ident, tracks in root_motion_by_prop.items():
                root = rigs[ident]['root']
                if ident in roots_before:
                    held_corrections[ident] = list(root.location - roots_before[ident])
                    release_corrections.pop(ident, None)
                    continue
                offset = held_corrections.pop(ident, None)
                if offset and any(abs(value) > 1e-6 for value in offset):
                    placed = any(number == frame for number, _ in rigs[ident].get('placementEvents', ()))
                    if not placed:
                        release_corrections[ident] = (offset, time)
                if ident not in release_corrections:
                    continue
                offset, released_at = release_corrections[ident]
                track = next((row for row in tracks if row['start'] <= time < row['end']), None)
                progress = 0.
                if track:
                    start = max(track['start'], released_at)
                    if not track.get('motion') or track['motion'].get('mode') != 'drop':
                        interval = max(1 / 24, track['end'] - start - 1 / 24)
                    else:
                        interval = min(.25, max(1 / 24, track['end'] - start - 1 / 24))
                    progress = min(1., (time - start) / interval)
                if progress >= 1.:
                    release_corrections.pop(ident)
                    continue
                root.location = rebase_motion_position(list(root.location), (0., 0., 0.), offset, progress)
                _pv_key(root, frame)
            bpy.context.view_layer.update()
            # Facing changes evaluated geometry: do not reuse pre-correction
            # projection evidence as if it measured the final actor orientation.
            shot = samples[frame - scene.frame_start]
            points = _scene_bounds([rigs[key]['root'] for key in shot['focus']], scene, shot['framing'])
            index=shot['shot'];beat=plan['scenes'][index];setup=beat['camera']
            _,blend=camera_transition(index,time-beat['start'],beat['end']-beat['start'],setup.get('transition','continuous'))
            # Match the execution camera's gradual introduction of newly added
            # focus objects; do not validate a future full-wide ROI at its first
            # transition frame while the camera is still in the medium shot.
            if index and blend<1 and set(shot['focus'])-set(plan['scenes'][index-1]['camera']['focus']):
                previous=plan['scenes'][index-1]['camera']
                previous_points=_scene_bounds([rigs[key]['root'] for key in previous['focus']],scene,previous['framing'])
                points=[Vector(p) for p in blend_camera_bounds(previous_points,points,blend)]
            views = [world_to_camera_view(scene, scene.camera, p) for p in points]
            values = [(p.x, p.y, p.z) for p in views]
            issues = _scene_projection_issues(values, shot['framing'])
            if issues:
                updated_projection.append({'frame': frame, 'issues': issues, 'focus': shot['focus'],
                    'framing': shot['framing'], 'phase': 'transition' if blend < 1 else 'target',
                    'measurements': _scene_projection_measurements(values, shot['framing']),
                    'cameraPosition': shot['position'], 'cameraTarget': shot['target'], 'stage': 'after_facing'})
        scene.camera['previs_projection_warnings'] = json.dumps(updated_projection)
        for ident in {t['subject'] for t in facing_tracks}:
            _pv_linear([rigs[ident]['root']])
    return facing_diagnostics


def _scene_apply_camera_gestures(scene, rigs, plan, posture_subjects):
    import bpy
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
                    _scene_locomotion(plan,posture_subjects,ident,(frame - 1)/24,sample)
                    _scene_posture_support(plan, posture_subjects, ident, (frame - 1) / 24, sample)
                    rig=rigs[ident]
                    evidence=rig.get('armEvidence',{}).get(frame,{})
                    sample['heldHands']={name:list(rig['parts'][side+'_Hand'].matrix_world.translation)
                                         for side,name in (('L','left'),('R','right'))
                                         if evidence.get(side,{}).get('status')=='hand_occupied'}
                    _scene_apply_human(rig, sample, frame, scene.camera.matrix_world.translation.copy(), preserve_root=True)
        for ident in camera_targets:
            _pv_linear([rigs[ident]['root'], *rigs[ident]['parts'].values()])


def _scene_oral_contact(scene, animal, prop, phase, frame, acquired=None):
    import bpy
    from mathutils import Vector

    nose = animal['parts'].get('nose')
    if nose is None:
        return None
    if acquired is None:
        points = _scene_bounds([prop['root']], scene, 'full')
        if not points:
            return None
        center = Vector([(min(p[i] for p in points) + max(p[i] for p in points)) / 2 for i in range(3)])
        inv = animal['root'].matrix_world.inverted()
        start = inv @ nose.matrix_world.translation
        delta = (inv @ center) - start
        if (Vector((delta.x, delta.y)).length > .42 or abs(delta.z) > max(.25, start.z * 1.06)):
            return None
        shift = delta * _prop_ease(phase)
    else:
        frame_at_contact, lowered = acquired
        shift = Vector(lowered) * (1.-_prop_ease((frame-frame_at_contact)/(.48*24)))
    for name, part in animal['parts'].items():
        if name in ('head','nose','comb','mane','trunk') or name.endswith(('_ear','_antler')):
            part.location += shift
            _pv_key(part,frame)
        elif name == 'neck':
            part.location += shift*.5
            _pv_key(part,frame)
    bpy.context.view_layer.update()
    if acquired is None:
        gap = (nose.matrix_world.translation-center).length
        return (gap, list(shift)) if gap <= .055 else None
    points = _scene_bounds([prop['root']], scene, 'full')
    center = Vector([(min(p[i] for p in points)+max(p[i] for p in points))/2 for i in range(3)])
    prop['root'].location += nose.matrix_world.translation-center
    _pv_key(prop['root'],frame)
    return (0., list(shift))


def _scene_key_ball_roll(rig, subject, sample, tracks, frame, t):
    from mathutils import Vector
    parts = rig['parts']
    from mathutils import Quaternion
    point=Vector(sample['position'])
    previous=rig.get('ballPosition',point)
    step=point-previous
    rig['ballPosition']=point
    planar=Vector((step.x,step.y,0.))
    if any(row['start']<=t<row['end'] for row in tracks) and planar.length>1e-6 and abs(step.z)<.008:
        radius=max(.01,.5*subject['size'][2])
        axis=Vector((0,0,1)).cross(planar.normalized())
        orientation=Quaternion(axis,planar.length/radius) @ rig.get('ballOrientation',Quaternion())
        rig['ballOrientation']=orientation
        center=Vector((0,0,.5))
        for item in parts.values():
            if 'sportsRest' not in item:
                item['sportsRest']=list(item.location)
            item.location=center+orientation @ (Vector(item['sportsRest'])-center)
            item.rotation_euler=orientation.to_euler()
            _pv_key(item,frame)


def _scene_key_butterfly_wings(parts, frame, t):
    for index,sign in ((1,-1),(2,1)):
        wing=parts.get('part_'+str(index))
        if wing:
            wing.rotation_euler.y=sign*.72*_scene_math.sin(t*30)
            _pv_key(wing,frame)


def _scene_key_car_wheels(rig, parts, subject, sample, frame):
    delta=[a-b for a,b in zip(sample['position'],rig.get('previousWheelPosition',sample['position']))]
    forward=_scene_rotate_xy([0,1,0],sample['yaw']);sign=1 if sum(a*b for a,b in zip(delta,forward))>=0 else -1
    rig['wheelTravel']=rig.get('wheelTravel',0)+sign*_scene_math.sqrt(sum(v*v for v in delta))
    rig['previousWheelPosition']=sample['position'][:]
    distance=rig['wheelTravel'];radius=max(.001,.14*subject['size'][2])
    for i in range(2,6):
        wheel=parts.get('part_'+str(i))
        if wheel:wheel.rotation_euler.x=distance/radius;_pv_key(wheel,frame)


def _scene_gate_passages(tracks, rigs, subjects, samples, previous, blocked, history, time):
    for track in tracks:
        ident = track['subject']
        pending = blocked.get(ident)
        sample = samples[ident]
        start, end = track['start'], track['end']
        if not start <= time < end and (not pending or pending['start'] != start):
            continue
        motion = sample.get('rootMotion')
        if pending and motion and motion[0] >= end:
            blocked.pop(ident)
            continue
        boundary = track['passage']['boundary']
        rig = rigs[boundary]
        kind = rig['root'].get('previs_prop_type')
        if kind not in ('door','sliding_door','subway_door'):
            continue
        if not pending:
            from mathutils import Vector
            declarations = subjects[boundary]
            # Door dimensions are the authored opening; projection of the leaf
            # into its width conservatively reduces available passage.
            width, depth = declarations['size'][:2]
            value = rig.get('componentValue',0.)
            if kind != 'door' and 'componentDimensions' not in rig and 'doorOpenAt' in declarations:
                start_at = declarations['doorOpenAt']
                phase = _prop_ease((time-start_at)/max(1/24,declarations.get('doorOpenDuration',.7)))
                if declarations.get('doorInitialOpen') and time < start_at:
                    phase = 1-_prop_ease((time-declarations.get('doorCloseAt',0.))/max(1/24,declarations.get('doorCloseDuration',.7)))
                value = width * .5 * phase
            clearance = .5 * subjects[ident]['size'][0]
            gap = (width - width*abs(_scene_math.cos(value)) - depth*abs(_scene_math.sin(value))
                   if kind=='door' else min(width,2*abs(value)))
            local = rig['root'].matrix_world.inverted() @ Vector(sample['position'])
            local_y = local.y * (1 if 'componentDimensions' in rig else depth)
            entering = local_y * track['passage']['orientation'] >= -(clearance + depth)/2
            touches_leaf = kind == 'door' and _hinge_leaf_intersects(
                rig, kind, value, sample['position'], .5 * clearance)
            if (entering and gap < clearance) or touches_leaf:
                pose, yaw = previous.get(ident, (subjects[ident]['position'], subjects[ident]['yaw']))
                pending = blocked[ident] = {'subject':ident,'target':boundary,'start':start,'end':end,
                    'time':time,'position':list(pose),'yaw':yaw,'gap':max(0,gap),
                    'reason':'passage_leaf_collision' if touches_leaf and gap >= clearance else 'passage_aperture_blocked'}
                history.append(pending)
        if pending:
            sample.update(position=pending['position'],yaw=pending['yaw'],action='idle',rootMotion=None)


def _scene_follow_held_supports(links, rigs, samples, grips, frame, time):
    """Use the keyed parent pose for a prop resting on a carried support."""
    from mathutils import Vector

    for link in links:
        item, parent = link['subject'], link['parent']
        if not link['start'] <= time < link['end'] or item in grips:
            continue
        support = rigs[parent]['root']
        root = rigs[item]['root']
        # The offset is in parent metres. Scale is already baked into it.
        offset = support.rotation_euler.to_quaternion() @ Vector(link['offset'])
        root.location = support.location + offset
        root.rotation_euler.z = support.rotation_euler.z + _scene_math.radians(link['yawOffset'])
        samples[item].update(position=list(root.location), yaw=_scene_math.degrees(root.rotation_euler.z))
        _pv_key(root,frame)


def build_declarative_scene(plan, duration, aspect, *, body_expressions=False):
    import bpy
    from mathutils import Vector
    import time as _phase_clock
    _phase_start=_phase_clock.perf_counter()
    scene = bpy.context.scene
    bpy.ops.object.select_all(action='SELECT')
    bpy.ops.object.delete(use_global=False)
    previs_reset_quality_issues()
    scene.frame_start, scene.frame_end, scene.render.fps = 1, int(duration * 24), 24
    scene.render.fps_base = 1
    aw, ah = (int(v) for v in aspect.split(':'))
    scene.render.resolution_x = 640 if aw >= ah else round(640 * aw / ah)
    scene.render.resolution_y = 640 if ah > aw else round(640 * ah / aw)
    if aspect in ('7:5', '5:7'):
        scale = (640 // (2 * max(aw, ah))) * 2
        scene.render.resolution_x = aw * scale
        scene.render.resolution_y = ah * scale
    scene.render.resolution_percentage = 100
    scene.world = bpy.data.worlds.new('SceneWorld')
    scene.world.color = plan['background']
    set_geometry = plan.get('spatialContext', {}).get('setGeometry', {})
    left, bottom, right, top = set_geometry.get('floorBounds', (-60, -60, 60, 60))
    grade = set_geometry.get('floorGrade') or {}
    floor_start = max(bottom, grade.get('startY', bottom))
    _scene_primitive('ENV_floor', 'box', ((left + right) / 2, (floor_start + top) / 2, -.1),
                     (right - left, top - floor_start, .2), (.28, .3, .33))
    for index, wall in enumerate(set_geometry.get('walls', ())):
        _scene_primitive(f'ENV_wall_{index}', 'box', wall['center'], wall['size'], (.63, .64, .59))
    for area in set_geometry.get('areas', ()):
        if area['kind'] == 'exterior':
            x,y,a,b = area['bounds']
            name = 'ENV_ground_' + area['id']
            if grade and y < floor_start:
                ys = [y, floor_start, b] if y < floor_start < b else [y, b]
                mesh = bpy.data.meshes.new(name)
                vertices = [(xx, yy, .007 + min(0., (yy-floor_start)*grade['slope']))
                            for yy in ys for xx in (x, a)]
                mesh.from_pydata(vertices, [], [(i, i+1, i+3, i+2) for i in range(0, len(vertices)-2, 2)])
                ground = _scene_primitive(name, 'box', (0,0,0), (1,1,1), (.27,.44,.20))
                mesh.materials.append(ground.data.materials[0])
                ground.data = mesh
            else:
                _scene_primitive(name, 'box', ((x+a)/2,(y+b)/2,.007),
                                 (a-x,b-y,.012), (.27,.44,.20))
    environment_meshes = {}
    for row in set_geometry.get('environment', ()):
        mesh = _scene_primitive('ENV_item_'+row['id'],row['shape'],row['position'],row['size'],row['color'])
        environment_meshes[row['id']] = mesh
        if row['detail']=='canopy':
            x,y,z=row['position']
            environment_meshes[row['id']] = _scene_primitive(
                mesh.name+'_crown','sphere',(x,y,z+row['size'][2]*.58),(1.45,1.35,1.3),(.23,.49,.19))
    prop_interactions = any(t['action'] in PROP_INTERACTION_ACTIONS for t in plan['tracks'])
    rigs, component_targets = _scene_build_rigs(scene, plan, body_expressions)
    _scene_animate_displays(scene, rigs, plan)
    bpy.context.view_layer.update()
    def world_positions():
        bpy.context.view_layer.update()
        return {key: [float(v) for v in rig['root'].matrix_world.translation] for key, rig in rigs.items()}
    created_positions = world_positions()
    rest_dimensions={}
    for subject in plan['subjects']:
        if (subject['kind']=='prop' and subject.get('sizeMode')=='dimensions'
                and subject.get('geometryRole') != 'region'):
            bounds=_scene_mesh_bounds(scene, rigs[subject['id']])
            if bounds:
                rest_dimensions[subject['id']]=[b-a for a,b in zip(bounds['min'],bounds['max'])]
    fixture_timing = _scene_animate_fixtures(scene, rigs, plan, component_targets)
    grips, released_props, grip_history = {}, {}, []
    oral_requirements = [row for row in plan.get('executionLinks', {}).get('requirements', ())
                         if row['kind'] == 'oral_pickup']
    oral_grips = {}
    previous_roots, motion_starts, root_continuity = {}, {}, []
    scene_resets = {_scene_math.ceil(shot['start'] * 24 - 1e-9) + 1 for shot in plan['scenes']
                    if (shot.get('continuity') or {}).get('mode') in ('time_jump', 'location_change')}
    rebound_tracks = [track for track in plan['tracks'] if (track.get('motion') or {}).get('mode') == 'dribble']
    interaction_report, worn, placement_goals = {}, {}, {}
    placement_contact_times={}
    stream=None
    if any(t['action']=='pour' for t in plan['tracks']):
        stream=_scene_primitive('ENV_pour_stream','cylinder',(0,0,0),(.013,.013,1),(.35,.64,.86))
        stream.hide_render=True
    grip_targets = {t['target'] for t in plan['tracks'] if t['action']=='hold'
                    and any(s['id']==t.get('target') and s['kind']=='prop' for s in plan['subjects'])}
    grip_targets.update(link['prop'] for link in plan.get('initialOwnership',[]))
    control_starts = {}
    presentations = {link['prop']: link for link in plan.get('controlHolds', ())
                     if link.get('purpose') == 'portable_presentation'}
    for link in plan.get('controlHolds', ()):
        frame = min(scene.frame_end, _scene_math.ceil(link['time'] * scene.render.fps - 1e-9) + 1)
        control_starts.setdefault(frame, []).append(link)
        grip_targets.add(link['prop'])
    vocal_grip_props = {prop for prop in grip_targets if 'vocal_grip' in rigs[prop].get('anchors', {})}
    vocal_grip_intervals = {}
    if vocal_grip_props:
        for track in sorted(plan['tracks'], key=lambda row: row['start']):
            if track.get('channel') == 'vocal' and track['action'] in ('speak', 'sing', 'rap'):
                intervals = vocal_grip_intervals.setdefault(track['subject'], [])
                if intervals and track['start'] <= intervals[-1][1] + 1e-6:
                    intervals[-1][1] = max(intervals[-1][1], track['end'])
                else:
                    intervals.append([track['start'], track['end']])
    backpack_targets={t.get('target') for t in plan['tracks'] if t['action']=='remove_bag'}
    subject_by_id = {subject['id']: subject for subject in plan['subjects']}
    supported_pickups = {
        row.get('subject') for row in (plan.get('spatialContext') or {}).get('relations', [])
        if row.get('kind') == 'supported_by' and row.get('subject') in grip_targets
        and scene_prop_key(subject_by_id.get(row.get('target'), {})) in ('table','counter','fridge','cutting_board','plate','nightstand','sink','weight_rack','sofa','bench','subway_seat')
    }
    posture_subjects = {s['id']: s for s in plan['subjects'] if s['id'] in rigs}
    supported_pairs = {(t.get('target'), t.get('pickupSupport')) for t in plan['tracks'] if t.get('pickupSupport')}
    carried_support_links = [row for row in plan.get('executionLinks', {}).get('attachments', ())
                             if (row['subject'], row['parent']) in supported_pairs
                             and row['parent'] in grip_targets and not row.get('anchor')]
    posture_issues = set()
    pair_tracks=[t for t in plan['tracks'] if t['action'] in PAIR_ACTIONS+('handshake',)
                 and t.get('target') and subject_by_id[t['subject']]['kind']=='human']
    pair_frames={}
    scopes=interaction_scopes(plan)
    roll_tracks={}
    for track in plan['tracks']:
        if (track.get('motion') or {}).get('mode')=='roll':
            roll_tracks.setdefault(track['subject'],[]).append(track)
    fixture_tracks={}
    for track in plan['tracks']:
        if track.get('fixturePose') and subject_by_id[track['subject']]['kind']=='prop':
            fixture_tracks.setdefault(track['subject'],[]).append(track)
    pedal_tracks=[track for track in plan['tracks'] if track['action']=='press_pedal']
    passage_tracks=[track for track in plan['tracks'] if track.get('passage')]
    blocked_passages, passage_history = {}, []
    for frame in range(1, scene.frame_end + 1):
        t = (frame - 1) / 24
        if frame in scene_resets:
            previous_roots.clear()
            motion_starts.clear()
            released_props.clear()
        samples = {s['id']: sample_track(plan, s['id'], t) for s in plan['subjects']}
        if len(scopes[0])>1:
            for ident,sample in samples.items():
                target=action_target(sample)
                if not target:
                    continue
                active_gesture=next((row for row in plan['tracks'] if row['subject']==ident and row.get('target')==target
                    and row['action']==sample.get('gesture_action') and row['start']==sample.get('gesture_start')),None)
                if active_gesture and not interaction_track_enabled(scopes,active_gesture,t):
                    sample.update(gesture_action='idle',gesture_target=None,ownership=None,handPosition=None)
                    sample.pop('parallelHold',None)
        if passage_tracks:
            _scene_gate_passages(passage_tracks,rigs,posture_subjects,samples,previous_roots,blocked_passages,passage_history,t)
        for ident, sample in samples.items():
            _scene_locomotion(plan,posture_subjects,ident,t,sample)
            target=posture_subjects.get(sample.get('target'))
            if (sample['action'] in ('walk','run') and target and
                    scene_prop_key(target)=='treadmill'):
                sample['treadmill']=True
            if posture_subjects[ident]['kind'] == 'human':
                _scene_posture_support(plan, posture_subjects, ident, t, sample)
                if sample.get('leanIssue'):
                    posture_issues.add((ident, sample.get('target') or sample.get('postureTarget') or '', sample['leanIssue']))
        rebounds = {track['subject']:track for track in rebound_tracks if track['start'] <= t < track['end']}
        falling = {track['subject']: track for track in plan['tracks']
                   if (track.get('motion') or {}).get('mode') == 'drop' and track['start'] <= t < track['end']}
        for ident in grips.keys() | falling.keys():
            if ident not in rebounds and ident not in released_props and any(
                    x['subject']==ident and x['action'] in ('move','walk','run','fly','jump','fall','turn')
                    and x['start'] <= t < x['end'] for x in plan['tracks']):
                root = rigs[ident]['root']
                origin, yaw = previous_roots.get(ident, (list(root.location), _scene_math.degrees(root.rotation_euler.z)))
                released_props[ident] = {'position': origin, 'yaw': yaw, 'time': t}
        for link in carried_support_links:
            item = link['subject']
            if t-1/24 < link['end'] <= t and item in previous_roots and item not in grips:
                position, yaw = previous_roots[item]
                released_props[item] = {'position':position, 'yaw':yaw, 'time':t}
        # A released prop keeps its last actual pose until a new explicit root action.
        for ident, released in list(released_props.items()):
            if samples[ident].get('parentId') and ident not in grips and ident not in falling and ident not in rebounds:
                released_props.pop(ident)
                continue
            motions = [x for x in plan['tracks'] if x['subject']==ident and x['action'] in ('move','walk','run','fly','jump','fall','turn')
                       and x['start'] <= t < x['end']]
            if released.get('motionEnd', float('inf')) <= t:
                # A following movement inherits the last keyed endpoint, including contact corrections.
                if ident in previous_roots:
                    released['position'], released['yaw'] = previous_roots[ident]
                released.update(time=t)
                for key in ('motionEnd', 'dropStart', 'dropLanding'):
                    released.pop(key, None)
            if motions:
                track = motions[0]
                begin = max(track['start'], released['time'])
                available = max(1 / 24, track['end'] - begin - 1 / 24)
                u = min(1., max(0., (t - begin) / available))
                if (track.get('motion') or {}).get('mode') == 'drop':
                    if released.get('dropStart') != track['start']:
                        released['dropStart'] = track['start']
                        released['dropLanding'] = _scene_drop_landing(scene, rigs, track, released['position'])
                    samples[ident]['position'] = gravity_drop_position(
                        released['position'], released['dropLanding'], t - begin, available)
                else:
                    start_pose = released['position']
                    destination = _scene_action_destination(start_pose, track)
                    samples[ident]['position'] = _scene_segment_position(
                        plan, subject_by_id[ident], track, start_pose, destination, u)
                delta = track['yaw']-released['yaw']
                if abs(track['yaw']) <= 180:
                    delta = (delta+180)%360-180
                samples[ident]['yaw'] = released['yaw'] + delta*u
                released['motionEnd'] = track['end']
            else:
                samples[ident].update(position=released['position'][:], yaw=released['yaw'])
        for ident, sample in samples.items():
            interval = sample.get('rootMotion')
            if (not interval or ident in grips or ident in worn
                    or ident in released_props or sample.get('parentId')):
                motion_starts.pop(ident, None)
                continue
            rig = rigs[ident]
            lift = (_scene_human_root_height(rig, sample, human_pose(sample))
                    if rig['root'].get('previs_kind') == 'human' else 0.)
            planned = list(sample['position'])
            planned[2] += lift
            if ident not in motion_starts or motion_starts[ident][0] != interval:
                evaluated_start = previous_roots[ident][0] if ident in previous_roots else planned
                motion_starts[ident] = (interval, t, planned, evaluated_start)
                root_continuity.append({'subject': ident, 'start': interval[0], 'end': interval[1],
                                        'firstFrameTime': t, 'plannedStart': planned,
                                        'executedStart': evaluated_start})
            _, first_frame_time, planned_start, executed_start = motion_starts[ident]
            progress = min(1., (t - first_frame_time) / max(1 / 24, interval[1] - first_frame_time - 1 / 24))
            corrected = rebase_motion_position(planned, planned_start, executed_start, progress)
            corrected[2] -= lift
            sample['position'] = corrected
        # Resolve every root before contact targets; actor order cannot affect interaction.
        for s in plan['subjects']:
            rig, sample = rigs[s['id']], samples[s['id']]
            rig['root'].location = sample['position']
            rig['root'].rotation_euler = (0, 0, _scene_math.radians(sample['yaw']))
            if s['kind']=='human':
                _scene_human_root(rig, sample, human_pose(sample))
        bpy.context.view_layer.update()
        if worn:
            from mathutils import Vector
            for ident,binding in worn.items():
                wearer=rigs[binding['actor']]['root']
                u=_prop_ease((t-binding['time'])/.32)
                offset=_scene_mix(binding.get('initialOffset',binding['offset']),binding['offset'],u)
                anchor=wearer.matrix_world @ Vector(offset)
                rigs[ident]['root'].location=anchor
                rigs[ident]['root'].rotation_euler.z=wearer.rotation_euler.z
                samples[ident].update(position=list(anchor),yaw=_scene_math.degrees(wearer.rotation_euler.z))
            bpy.context.view_layer.update()
        live = {key:{**samples[key], 'position':list(rig['root'].matrix_world.translation)} for key,rig in rigs.items()}
        for prop, delivery in presentations.items():
            if t >= delivery['time']:
                continue
            from mathutils import Vector
            actor_root = rigs[delivery['owner']]['root']
            side = -.13 if delivery.get('hand') == 'left' else .13
            origin = actor_root.matrix_world @ Vector((side, 0., .91))
            rigs[prop]['root'].location = origin
            samples[prop]['position'] = list(origin)
        if presentations:
            bpy.context.view_layer.update()
        grip_starts = list(plan.get('initialOwnership', ())) if frame == 1 else []
        for link in control_starts.get(frame, ()):
            owner, prop = link['owner'], link['prop']
            if prop in grips or any(row['prop'] == prop for row in grip_starts):
                continue
            occupied = {entry['hand'] for item in grips.values()
                        if (entry := item['holders'].get(owner))}
            occupied.update(row['hand'] for row in grip_starts if row['owner'] == owner)
            hand = link['hand'] or next((side for side in ('right', 'left') if side not in occupied), None)
            if hand and hand not in occupied:
                grip_starts.append({**link, 'hand': hand})
        if grip_starts:
            from mathutils import Vector
            initial_owners={}
            for link in grip_starts:
                initial_owners.setdefault(link['prop'],[]).append(link)
            for link in grip_starts:
                owner,prop,hand=link['owner'],link['prop'],link['hand']
                actor=rigs[owner]['root'];root=rigs[prop]['root']
                two_handed = {row['hand'] for row in initial_owners[prop] if row['owner'] == owner} == {'left', 'right'}
                side = 0 if two_handed else -.32 if hand == 'left' else .32
                goal=actor.matrix_world @ Vector((side,.34 if two_handed else .18,1.22-human_pose(samples[owner])['crouch']))
                if link.get('purpose') == 'portable_presentation':
                    goal = actor.matrix_world @ Vector((side * .65, .07, .91))
                points=_scene_bounds([root],scene,'full')
                center=Vector(tuple((min(p[i] for p in points)+max(p[i] for p in points))/2 for i in range(3)))
                handle = rigs[prop]['anchors'].get('vocal_grip')
                if handle is None and prop in backpack_targets:
                    handle = rigs[prop]['anchors'].get('carry_handle')
                grip_point=handle.matrix_world.translation if handle else center
                shared=len({row['owner'] for row in initial_owners[prop]})>1
                holder_offset=None
                if shared:
                    toward=actor.matrix_world.translation-center
                    toward.z=0.
                    if toward.length>1e-6:
                        axis=toward.normalized()
                        reach=min(.48*(max(v[i] for v in points)-min(v[i] for v in points))/abs(axis[i])
                                  for i in (0,1) if abs(axis[i])>1e-6)
                        holder_offset=list(-axis*reach)
                elif owner not in grips.get(prop, {}).get('holders', {}):
                    root.location+=goal-grip_point
                    samples[prop]['position']=list(root.location)
                offset=[a-b for a,b in zip(root.location,actor.location)]
                holder={'offset':_scene_rotate_xy(offset,-samples[owner]['yaw']),
                    'yawOffset':samples[prop]['yaw']-samples[owner]['yaw'],
                    'crouch':human_pose(samples[owner])['crouch'],'hand':'right' if two_handed else hand}
                if holder_offset is not None:
                    holder['sharedContactOffset']=holder_offset
                grips.setdefault(prop,{'initial':True,'holders':{}})['holders'][owner]=holder
                if handle:
                    grips[prop]['contactOffset']=list(center-grip_point)
                grip_history.append({'frame':frame,'time':t,'prop':prop,'before':[],'after':[owner],
                                     'hand':hand,'evidence':('previs_portable_presentation_proxy'
                                                            if link.get('purpose') == 'portable_presentation'
                                                            else 'previs_control_hold_proxy' if 'time' in link
                                                            else 'source_initial_ownership')})
            bpy.context.view_layer.update()
        for ident, target_pose in held_prop_targets(plan, live, grips,t).items():
            # Explicit prop motion has priority; never cancel an authored throw/path.
            if any(x['subject']==ident and x['action'] in ('move','walk','run','fly','jump','fall','turn')
                   and x['start'] <= t < x['end'] for x in plan['tracks']):
                continue
            samples[ident].update(target_pose)
            rigs[ident]['root'].location = target_pose['position']
            rigs[ident]['root'].rotation_euler.z = _scene_math.radians(target_pose['yaw'])
        if carried_support_links:
            _scene_follow_held_supports(carried_support_links, rigs, samples, grips, frame, t)
        if grips or carried_support_links:
            bpy.context.view_layer.update()
        requests = _scene_interaction_requests(plan, rigs, samples, grips, worn, scene, t) if prop_interactions else {}
        contact_hands={(row['subject'],row['hand']) for row in plan.get('executionLinks',{}).get('contacts',[])
                       if row['start']<=t<row['end']}
        used_hands={(actor,link.get('hand','right')):prop for prop,grip in grips.items()
                    for actor,link in grip['holders'].items()}
        reserved_hands = contact_hands | {(actor, hand) for actor, request in requests.items()
                                          for hand in request.get('hands', {})}
        for actor, sample in samples.items():
            prop = action_target(sample)
            if (sample.get('gesture_action') == 'hold' and sample.get('ownership') not in ('transfer', 'release')
                    and prop in grip_targets and prop in rigs
                    and actor not in grips.get(prop, {}).get('holders', {})):
                eligible = available_prop_hands(actor, prop, sample.get('gesture_hand_specified'),
                                                used_hands, reserved_hands)
                if eligible:
                    points = _scene_bounds([rigs[prop]['root']],scene,'full')
                    preferred = sample.get('gesture_hand')
                    hand = preferred if preferred in eligible else eligible[0]
                    if points and preferred not in eligible and len(eligible) > 1:
                        from mathutils import Vector
                        center = Vector([(min(point[i] for point in points)+max(point[i] for point in points))/2
                                         for i in range(3)])
                        joints = human_pose(sample)['joints']
                        transform = rigs[actor]['root'].matrix_world
                        hand = min(eligible,key=lambda side: ((transform @ Vector(joints[side[0].upper()+'_Shoulder']))
                                                              - center).length_squared)
                    sample['gesture_hand'] = hand
                    reserved_hands.add((actor, hand))
                else:
                    sample['pickupHandUnavailable'] = True
        handovers={}
        transfers={}
        for track in plan['tracks']:
            prop=track.get('target');receiver=track['subject']
            holders=grips.get(prop,{}).get('holders',{})
            if (track.get('ownership')!='transfer' or track['action']!='hold' or len(holders)!=1
                    or receiver in holders or receiver not in samples):continue
            donor=next(iter(holders));incoming=samples[receiver]
            if (not interaction_track_enabled(scopes,track,t)
                    or not interaction_track_enabled(scopes,{**track,'target':donor},t)):
                continue
            if (not track['start']<=t<track['end'] and not (
                    action_target(incoming)==prop and incoming.get('gesture_action')=='reach'
                    and incoming.get('sourceBeat')==track.get('sourceBeat'))):continue
            from mathutils import Vector
            donor_hand = holders[donor]['hand']
            occupied_now = reserved_hands | handovers.keys()
            if not available_prop_hands(donor, prop, donor_hand, used_hands, occupied_now):
                continue
            matrices = [rigs[actor]['root'].matrix_world for actor in (donor, receiver)]
            for receiver_hand in available_prop_hands(receiver, prop, track.get('hand'), used_hands, occupied_now):
                participants = ((donor, donor_hand), (receiver, receiver_hand))
                shoulders = [human_pose(samples[actor])['joints'][hand[0].upper() + '_Shoulder']
                             for actor, hand in participants]
                a, b = [matrix @ Vector(shoulder) for matrix, shoulder in zip(matrices, shoulders)]
                goal = (a + b) / 2
                if all(scene_arm_can_reach(matrix, shoulder, goal) for matrix, shoulder in zip(matrices, shoulders)):
                    break
            else:
                continue
            if incoming.get('ownership') == 'transfer' and action_target(incoming) == prop:
                incoming['gesture_hand'] = receiver_hand
            transfers[(prop,receiver)]=participants
            preceding=[v['start'] for v in plan['tracks'] if v['subject']==receiver and v['action']=='reach'
                and v.get('target')==prop and v.get('sourceBeat')==track.get('sourceBeat') and abs(v['end']-track['start'])<1e-6]
            begin=min(preceding+[track['start']])
            phase=max(0,min(1,2*(t-begin)/max(1/24,track['end']-begin)));weight=phase*phase*(3-2*phase)
            for actor,hand in ((donor,donor_hand),(receiver,receiver_hand)):
                origin=rigs[actor]['root'].matrix_world @ Vector(human_pose(samples[actor])['joints'][('L' if hand=='left' else 'R')+'_Hand'])
                if actor==donor:
                    points=_scene_bounds([rigs[prop]['root']],scene,'full')
                    origin=Vector([(min(p[i] for p in points)+max(p[i] for p in points))/2-grips[prop].get('contactOffset',[0,0,0])[i] for i in range(3)])
                handovers[(actor,hand)]=list(origin.lerp(Vector(goal),weight))
        pair_goals={}
        if pair_tracks:
            sides={'left':'L','right':'R'}
            busy={(actor,sides[link.get('hand','right')]) for prop in grips.values()
                  for actor,link in prop['holders'].items()}
            busy.update((actor,sides[hand]) for actor,hand in handovers)
            busy.update((row['subject'],sides[row['hand']])
                        for row in plan.get('executionLinks',{}).get('contacts',[])
                        if row['start']<=t<row['end'])
            pair_goals,pair_requests=_scene_pair_goals(pair_tracks,rigs,samples,busy,t,scopes)
            if pair_requests:
                pair_frames[frame]=pair_requests
        for s in plan['subjects']:
            rig, sample = rigs[s['id']], samples[s['id']]
            target = None
            target_id = action_target(sample)
            if sample.get('handPosition') is not None:
                from mathutils import Vector
                target=Vector(sample['handPosition'])
                sample['targetResolution']='authored_hand_coordinate'
            elif target_id and target_id != 'camera':
                target_root = rigs[target_id]['root']
                from mathutils import Vector
                target = target_root.matrix_world @ Vector((0, 0, .8))
                if (sample.get('gesture_action') or sample['action']) in ('point', 'reach', 'hold', 'slap'):
                    bounds = _scene_bounds([target_root], scene, 'full')
                    target = Vector(tuple((min(p[i] for p in bounds) + max(p[i] for p in bounds)) / 2 for i in range(3)))
                    sample['targetResolution'] = 'object_center'
                    if ((target_id in supported_pickups or target_id in released_props or sample.get('pickupSupport'))
                            and target_id not in grips
                            and (sample.get('pickupSupport') or sample['action'] == 'bend' or
                                 (sample.get('posture') == 'sit' or sample['action'] == 'sit')
                                 and (sample.get('gesture_action') or sample['action']) in ('reach', 'hold'))):
                        sample['targetResolution'] = 'supported_pickup_goal'
                    elif (sample.get('gesture_action') == 'hold' and target_id in grip_targets
                          and target_id not in grips and sample.get('ownership') not in ('transfer','release')
                          and t < sample['gesture_start'] + sample['gesture_duration'] - 1e-8):
                        sample['targetResolution'] = 'free_pickup_goal'
                    elif ((sample.get('gesture_action') or sample['action'])=='reach'
                            and target_id not in grip_targets and max((max(p[i] for p in bounds)-min(p[i] for p in bounds)) for i in range(3))>.30):
                        sample['reachBounds']=bounds
                        sample['targetResolution']='object_near_surface'
            if s['kind'] == 'human':
                if parallel:=sample.get('parallelHold'):
                    bounds=_scene_bounds([rigs[parallel['target']]['root']],scene,'full')
                    if bounds:
                        parallel['goal']=[(min(p[i] for p in bounds)+max(p[i] for p in bounds))/2 for i in range(3)]
                if sample['action']=='press_pedal' and sample.get('target') in rigs:
                    anchor=rigs[sample['target']].get('anchors',{}).get(sample['pedalSide']+'_pedal')
                    if anchor:
                        from mathutils import Vector
                        sample['pedalGoal']=list(anchor.matrix_world.translation+Vector((0,0,.075*s['size'][2])))
                sample['heldHands']={}
                sample['compactGrips']=[]
                for contact in plan.get('executionLinks',{}).get('contacts',[]):
                    if contact['subject']==s['id'] and contact['start']<=t<contact['end']:
                        anchor=rigs[contact['target']].get('anchors',{}).get(contact['anchor'])
                        if anchor:
                            sample['heldHands'][contact['hand']]=list(anchor.matrix_world.translation)
                            sample.setdefault('contactTargets',{})[contact['hand']]=contact['target']
                for prop,link in grips.items():
                    if s['id'] in link['holders']:
                        if max(next(v['size'] for v in plan['subjects'] if v['id']==prop))<.3:
                            sample['compactGrips'].append(link['holders'][s['id']].get('hand','right'))
                        sample.get('contactTargets',{}).pop(link['holders'][s['id']].get('hand','right'),None)
                        points=_scene_bounds([rigs[prop]['root']],scene,'full')
                        holder=link['holders'][s['id']]
                        offset=holder.get('sharedContactOffset',link.get('contactOffset',[0,0,0]))
                        side = holder.get('hand', 'right')
                        sample['heldHands'][side] = [
                            (min(p[i] for p in points) + max(p[i] for p in points)) / 2 - offset[i]
                            for i in range(3)]
                        presentation = presentations.get(prop)
                        if (presentation and presentation['owner'] == s['id']
                                and presentation['time'] <= t < presentation['end']):
                            root = rigs[s['id']]['root']
                            sign = -1 if side == 'left' else 1
                            pocket = root.matrix_world @ Vector((sign * .21, .07, .91))
                            mid = root.matrix_world @ Vector((sign * .26, .26, 1.15))
                            extended = root.matrix_world @ Vector((sign * .23, .61, 1.22))
                            if viewer := presentation.get('viewer'):
                                vector = rigs[viewer]['root'].matrix_world.translation - root.matrix_world.translation
                                vector.z = 0.
                                if vector.length > .05:
                                    front = vector.normalized()
                                    height = (extended - root.matrix_world.translation).z
                                    extended = root.matrix_world.translation + .60 * root.scale.z * front
                                    extended.z += height
                            progress = (t - presentation['time']) / min(.9, (presentation['end'] - presentation['time']) * .55)
                            goal = (pocket.lerp(mid, _prop_ease(progress * 2)) if progress < .5 else
                                    mid.lerp(extended, _prop_ease(progress * 2 - 1)))
                            sample['heldHands'][side] = list(goal)
                        if (len(link['holders']) == 1 and target_id == prop and sample.get('pickupSupport')
                                and sample.get('gesture_action') == 'hold' and 'pickupAt' in holder):
                            palm = Vector(sample['heldHands'][side])
                            actor_root = rigs[s['id']]['root']
                            side_sign = -1 if side == 'left' else 1
                            carried = actor_root.matrix_world @ Vector(
                                (side_sign * .22, .28, 1.18-human_pose(sample)['crouch']))
                            phase = _prop_ease((t-holder['pickupAt'])/.55)
                            sample['heldHands'][side] = list(palm.lerp(carried, phase))
                        if (len(link['holders']) == 1 and target_id == prop
                                and sample.get('gesture_action') == 'cradle'):
                            # The palm and prop still follow the confirmed grip.
                            palm = Vector(sample['heldHands'][side])
                            root = rigs[s['id']]['root']
                            side_sign = -1 if side == 'left' else 1
                            chest = root.matrix_world @ Vector((side_sign * .12, .22, 1.22-human_pose(sample)['crouch']))
                            phase = sample.get('gesture_phase', 0.)
                            sample['heldHands'][side] = list(palm.lerp(chest, min(1., phase * 3)))
                        if (prop in vocal_grip_props and len(link['holders']) == 1
                                and (s['id'], side) not in handovers
                                and not (target_id == prop and sample.get('ownership') in ('release', 'transfer'))
                                and not (sample.get('handPosition') is not None and sample.get('gesture_hand') == side)):
                            sample.setdefault('vocalGrips', {})[side] = _scene_vocal_grip_weight(
                                vocal_grip_intervals.get(s['id'], ()), t, duration)
                for (actor,hand),goal in handovers.items():
                    if actor==s['id']:
                        if hand not in sample['compactGrips']:sample['compactGrips'].append(hand)
                        sample['heldHands'][hand]=goal
                        sample['targetResolution']='shared_prop_handover_goal'
                if sample.get('ownership')=='release' and (sample.get('releaseTarget') in rigs or sample.get('releasePosition')):
                    prop_link=grips.get(target_id,{})
                    own=prop_link.get('holders',{}).get(s['id'],{})
                    hand = (sample.get('gesture_hand') if sample.get('gesture_hand_specified') else own.get('hand')) or 'right'
                    origin=sample['heldHands'].get(hand)
                    if origin and own.get('hand')==hand:
                        if point := sample.get('releasePosition'):
                            prop_bounds = _scene_bounds([rigs[target_id]['root']],scene,'full')
                            extent = max(p.z for p in prop_bounds) - min(p.z for p in prop_bounds)
                            goal = [point[0], point[1], point[2] + extent/2]
                            offset = prop_link.get('contactOffset', [0,0,0])
                            phase = sample.get('gesture_phase',1.)
                            sample['heldHands'][hand] = _scene_mix(origin,[a-b for a,b in zip(goal,offset)],_prop_ease(phase))
                            sample['gesture_hand'] = hand
                            sample['targetResolution'] = 'supported_placement_goal'
                            placement_goals[(target_id,s['id'])] = goal, hand, phase
                        elif (surface := _scene_measured_support(scene,rigs[sample['releaseTarget']],
                                                               subject_by_id[sample['releaseTarget']])) and (
                                surface.get('horizontal') and surface.get('planar')):
                            support=rigs[sample['releaseTarget']]
                            prop_bounds=_scene_bounds([rigs[target_id]['root']],scene,'full')
                            radius=[(max(p[i] for p in prop_bounds)-min(p[i] for p in prop_bounds))/2 for i in range(3)]
                            support_inverse = support['root'].matrix_world.inverted()
                            offset = prop_link.get('contactOffset', [0, 0, 0])
                            side = hand[0].upper()
                            shoulder = human_pose(sample)['joints'][side + '_Shoulder']
                            # Mount the landing point under the active shoulder, inside the
                            # surface inset by the prop's evaluated footprint in support space.
                            local = support_inverse @ (rig['root'].matrix_world @ Vector(shoulder) + Vector(offset))
                            footprint = [support_inverse @ point for point in prop_bounds]
                            low,high=scene_support_bounds(subject_by_id[sample['releaseTarget']])
                            for i in (0,1):
                                half_extent = (max(p[i] for p in footprint) - min(p[i] for p in footprint)) / 2
                                padding = min((high[i] - low[i]) / 2, half_extent)
                                local[i] = max(low[i] + padding, min(high[i] - padding, local[i]))
                            goal=list(support['root'].matrix_world @ local)
                            goal[2]=surface['height']+radius[2]
                            wrist=[a-b for a,b in zip(goal,offset)]
                            weight=_prop_ease(sample.get('gesture_phase',1))
                            sample['heldHands'][hand]=_scene_mix(origin,wrist,weight)
                            parallel = sample.get('parallelHold')
                            if parallel and parallel['target'] == target_id:
                                parallel['goal'] = sample['heldHands'][hand]
                            sample['targetResolution']='supported_placement_goal'
                            placement_goals[(target_id,s['id'])]=(goal,hand,sample.get('gesture_phase',1))
                if s['id'] in pair_goals:
                    sample['pairHands']=pair_goals[s['id']]
                if prop_interactions:
                    _scene_apply_interaction_request(requests.get(s['id']),sample,rig,scene)
                if ((sample.get('gesture_action') or sample['action']) == 'point'
                        and not sample.get('gesture_hand_specified') and len(sample['heldHands']) == 1):
                    held = next(iter(sample['heldHands']))
                    free = 'left' if held == 'right' else 'right'
                    if free not in sample.get('pairHands', {}):
                        sample['gesture_hand'] = free
                _scene_apply_human(rig, sample, frame, target)
            else:
                root, parts = rig['root'], rig['parts']
                if sample['action'] in ('jump', 'fly'):
                    root.location.z += .4 * _scene_math.sin(_scene_math.pi * sample['phase'])
                if sample['action'] in ('fall', 'lie_down'):
                    root.rotation_euler.x = sample['phase'] * _scene_math.pi / 2
                if s['kind'] in ('quadruped','bird'):
                    _scene_pose_animal(rig, s['kind'], sample, frame)
                if s['id'] in fixture_tracks:
                    deformation=[0.,0.,1.]
                    for track in fixture_tracks[s['id']]:
                        if t<track['start']:
                            break
                        intent=track['fixturePose']
                        phase=_prop_ease((t-track['start'])/(track['end']-track['start']))
                        destination=[intent.get('pitch',deformation[0]),intent.get('roll',deformation[1]),
                                     intent.get('widthScale',deformation[2])]
                        deformation=_scene_mix(deformation,destination,phase)
                        if phase<1.:
                            break
                    root.rotation_euler.x=_scene_math.radians(deformation[0])
                    root.rotation_euler.y=_scene_math.radians(deformation[1])
                    base_width=rig.setdefault('fixtureWidth',root.scale.x)
                    root.scale.x=base_width*deformation[2]
                    root.keyframe_insert(data_path='scale',frame=frame)
                prop_key=scene_prop_key(s) if s['kind']=='prop' else None
                if s['id'] in roll_tracks:
                    _scene_key_ball_roll(rig, s, sample, roll_tracks[s['id']], frame, t)
                if prop_key=='butterfly':
                    _scene_key_butterfly_wings(parts, frame, t)
                if prop_key=='car':
                    _scene_key_car_wheels(rig, parts, s, sample, frame)
                if 'tail' in parts:
                    active=any(v['kind']=='tail_wag' and v['subject']==s['id'] and v['start']<=t<v['end'] for v in plan.get('executionLinks',{}).get('requirements',[]))
                    parts['tail'].rotation_euler.z=.3*_scene_math.sin(t*8) if active else 0;_pv_key(parts['tail'],frame)
                if s['kind'] in ('quadruped','bird') and sample['action'] not in ('jump','fly','fall'):
                    bpy.context.view_layer.update()
                    _scene_ground_animal(rig, sample['position'][2])
                _pv_key(root, frame)
        if grip_targets:
            bpy.context.view_layer.update()
            hands = {key:list(rig['parts']['R_Hand'].matrix_world.translation) for key,rig in rigs.items() if 'R_Hand' in rig['parts']}
            hands.update({(key,side):list(rig['parts'][part].matrix_world.translation) for key,rig in rigs.items()
                          for side,part in [('left','L_Hand'),('right','R_Hand')] if part in rig['parts']})
            # Evaluate acquisition against the current donor hand, not the
            # previous root-relative attachment pose before this frame's gesture.
            for prop,link in grips.items():
                root=rigs[prop]['root']
                presentation=presentations.get(prop)
                if (presentation and presentation['time'] <= t < presentation['end']
                        and len(link['holders']) == 1 and presentation['owner'] in link['holders']
                        and max(next(s['size'] for s in plan['subjects'] if s['id']==prop)) <= .35):
                    owner=presentation['owner']
                    phase=_prop_ease((t-presentation['time'])/.8)
                    yaw=samples[owner]['yaw']+link['holders'][owner]['yawOffset']
                    root.rotation_euler.z=_scene_math.radians(yaw+35.*phase)
                    bpy.context.view_layer.update()
                points=_scene_bounds([root],scene,'full')
                center=Vector(tuple((min(p[i] for p in points)+max(p[i] for p in points))/2 for i in range(3)))
                goals=[]
                for owner,grip in link['holders'].items():
                    side=grip.get('hand','right');part=rigs[owner]['parts']['L_Hand' if side=='left' else 'R_Hand']
                    if 'contactOffset' not in link:
                        extent=max(max(p[i] for p in points)-min(p[i] for p in points) for i in range(3))
                        top=max((part.matrix_world @ Vector(c)).z for c in part.bound_box)-part.matrix_world.translation.z
                        link['contactOffset']=[0,0,min(.075,top+.005)] if extent<.3 else [0,0,0]
                    goals.append(part.matrix_world.translation+Vector(link['contactOffset']))
                if goals:
                    root.location+=sum(goals,Vector((0,0,0)))/len(goals)-center;_pv_key(root,frame)
            bpy.context.view_layer.update()
            contacts = {}
            for s in plan['subjects']:
                if s['kind']=='prop' and s['id'] in grip_targets:
                    points = _scene_bounds([rigs[s['id']]['root']],scene,'full')
                    if points:
                        contacts[s['id']] = [float((min(p[i] for p in points)+max(p[i] for p in points))/2) for i in range(3)]
            live = {key:{**samples[key], 'position':list(rig['root'].matrix_world.translation)} for key,rig in rigs.items()}
            placement_ready = set()
            for key,(goal,hand,phase) in placement_goals.items():
                prop,owner=key
                if (phase>=.85 and prop in contacts
                        and _scene_math.dist(goal,contacts[prop])<=.045):
                    placement_contact_times[key] = t
                if (key in placement_contact_times and t - placement_contact_times[key] <= 1 / 24 + 1e-8
                        and prop in contacts and _scene_math.dist(goal, contacts[prop]) <= .045):
                    placement_ready.add(key)
            transfer_ready=set()
            for key,participants in transfers.items():
                prop,_=key
                palms=[hands.get(pair) for pair in participants]
                center=contacts.get(prop)
                if center is not None:
                    offset=grips[prop].get('contactOffset',[0,0,0])
                    point=[a-b for a,b in zip(center,offset)]
                    if all(palm is not None and _scene_math.dist(palm,point)<=.08 for palm in palms):
                        transfer_ready.add(key)
            # The rendered interval is half open. Commit a verified placement due at
            # the closing boundary on the final displayed frame.
            final_time = duration if frame == scene.frame_end else None
            next_grips = update_prop_grips(plan,live,grips,hands,contacts,t,placement_ready=placement_ready,
                                          transfer_ready=transfer_ready,final_time=final_time)
            for ident in set(grips) | set(next_grips):
                before, after = sorted(grips.get(ident,{}).get('holders',{})), sorted(next_grips.get(ident,{}).get('holders',{}))
                if not before and after:
                    placed = rigs[ident].get('placementEvents')
                    if placed and placed[-1][1]:
                        placed.append((frame, None))
                    for actor in after:
                        next_grips[ident]['holders'][actor]['pickupAt']=t
                if before != after:
                    event={'frame':frame,'time':t,'prop':ident,'before':before,'after':after,'evidence':'measured_hand_contact'}
                    if after and ident in contacts:
                        holders={**grips.get(ident,{}).get('holders',{}),**next_grips[ident]['holders']}
                        offset = grips.get(ident, {}).get('contactOffset', [0,0,0]) if before else [0,0,0]
                        measured_point = [a-b for a,b in zip(contacts[ident], offset)]
                        event['contactDistances']={actor:_scene_math.dist(palm,measured_point)
                            for actor,grip in holders.items()
                            if (palm:=hands.get((actor,grip['hand']))) is not None}
                    grip_history.append(event)
                if before and not after:
                    root=rigs[ident]['root']
                    owner=before[0];side=grips[ident]['holders'][owner].get('hand','right')
                    release=next((x for x in plan['tracks']
                        if x.get('target')==ident and x['subject']==owner and x.get('hand') in (None,side)
                        and (x.get('releaseTarget') or x.get('releasePosition'))
                        and x.get('ownership')=='release'
                        and (abs(x['end']-t) <= 1/24 + 1e-8
                             or final_time is not None and t <= x['end'] <= final_time)),None)
                    if release and (ident,owner) in placement_ready and ident in contacts:
                        event['placementReleaseTime'] = release['end']
                        goal=placement_goals[(ident,owner)][0]
                        root.location+=Vector(goal)-Vector(contacts[ident])
                        _pv_key(root,frame)
                        placement_contact_times.pop((ident,owner), None)
                        placement_goals.pop((ident,owner), None)
                        report=interaction_report.setdefault((owner,release['start'],'place',ident),
                            {'subject':owner,'target':ident,'action':'place','start':release['start']})
                        surface = release.get('releaseTarget') or 'floor'
                        report.update(status='matched',surface=surface,position=list(root.location))
                        rigs[ident].setdefault('placementEvents',[]).append((frame,surface))
                    released_props.setdefault(ident, {'position':list(root.location), 'yaw':live[ident]['yaw'], 'time':t})
                if after:
                    released_props.pop(ident,None)
                    worn.pop(ident,None)
            grips = next_grips
            for prop,link in grips.items():
                root=rigs[prop]['root'];points=_scene_bounds([root],scene,'full')
                center=Vector(tuple((min(p[i] for p in points)+max(p[i] for p in points))/2 for i in range(3)))
                goals=[rigs[owner]['parts']['L_Hand' if grip.get('hand')=='left' else 'R_Hand'].matrix_world.translation+Vector(grip.get('sharedContactOffset',link.get('contactOffset',[0,0,0]))) for owner,grip in link['holders'].items()]
                if goals:
                    root.location+=sum(goals,Vector((0,0,0)))/len(goals)-center
                    if (rebound := rebounds.get(prop)) and len(goals) == 1 and rebound['target'] in link['holders']:
                        # Complete every cycle at the hand, including the end of the interval.
                        span = rebound['end'] - rebound['start']
                        cycles = max(1, round(span / .62))
                        phase = ((t-rebound['start']) * cycles / span) % 1
                        distance = max(0., root.location.z - samples[rebound['target']]['position'][2])
                        root.location.z -= distance * (1 - (2 * phase - 1) ** 2)
                    _pv_key(root,frame)
                    if prop in vocal_grip_props and len(link['holders']) == 1:
                        owner, grip = next(iter(link['holders'].items()))
                        side = grip['hand']
                        weight = samples[owner].get('vocalGrips', {}).get(side)
                        if weight is not None:
                            link['contactOffset'] = _scene_pin_vocal_prop(
                                scene, rigs[prop], rigs[owner], side, weight, frame)
                            rigs[prop].setdefault('vocalGripSamples', {})[frame] = (owner, side, weight)
                    for owner,grip in link['holders'].items():
                        grip['offset']=_scene_rotate_xy(list(root.location-Vector(samples[owner]['position'])),-samples[owner]['yaw'])
                        grip['crouch']=human_pose(samples[owner])['crouch']
            bpy.context.view_layer.update()
        if carried_support_links:
            _scene_follow_held_supports(carried_support_links, rigs, samples, grips, frame, t)
        if prop_interactions:
            _scene_commit_interactions(requests,rigs,grips,worn,released_props,interaction_report,scene,frame,t,stream)
        for track in pedal_tracks:
            if not track['start']<=t<track['end']:
                continue
            ident,target=track['subject'],track['target']
            sample=samples[ident]
            record=interaction_report.setdefault((ident,track['start'],'press_pedal',target),
                {'subject':ident,'action':'press_pedal','target':target,'start':track['start'],
                 'samples':0,'matchedSamples':0,'maximumError':0.})
            if not sample.get('pedalGoal'):
                record['reason']='pedal_anchor_missing'
            elif .40<=sample['phase']<=.60 and sample['action']=='press_pedal':
                from mathutils import Vector
                foot=rigs[ident]['parts'][sample['pedalSide'][0].upper()+'_Foot']
                error=(foot.matrix_world.translation-Vector(sample['pedalGoal'])).length
                record['samples']+=1
                record['matchedSamples']+=error<=.06
                record['maximumError']=max(record['maximumError'],round(error,4))
                if error>.06:
                    record['reason']='foot_could_not_reach'
        for cue in oral_requirements:
            actor, item = cue['subject'], cue['target']
            if not cue['start'] <= t < cue['end'] or item in grips:
                continue
            acquired = oral_grips.get(item)
            # A reach request only becomes custody after measured muzzle contact.
            if cue['start'] + .85 < t and acquired is None:
                continue
            bpy.context.view_layer.update()
            contact = _scene_oral_contact(scene, rigs[actor], rigs[item], (t-cue['start'])/.6, frame, acquired)
            if contact is not None:
                gap, lowering = contact
                if acquired is None:
                    oral_grips[item] = (frame, lowering)
                    grip_history.append({'frame':frame,'time':t,'prop':item,'before':[],'after':[actor],
                                         'evidence':'measured_muzzle_contact','contactDistances':{actor:gap}})
                rigs[item].setdefault('attachmentSamples',{})[frame] = [actor]
            else:
                rigs[item].setdefault('attachmentSamples',{})[frame] = []
        for ident,binding in worn.items():
            rigs[ident].setdefault('wornSamples',{})[frame]=binding['actor']
        if grip_targets:
            for s in plan['subjects']:
                if s['kind']=='prop' and s['id'] in grip_targets and s['id'] not in oral_grips:
                    rigs[s['id']].setdefault('attachmentSamples',{})[frame] = sorted(grips.get(s['id'],{}).get('holders',{}))
                    rigs[s['id']].setdefault('attachmentHands',{})[frame] = {
                        actor:grip.get('hand','right') for actor,grip in grips.get(s['id'],{}).get('holders',{}).items()}
                    rigs[s['id']].setdefault('attachmentContactOffsets',{})[frame]=list(grips.get(s['id'],{}).get('contactOffset',[0,0,0]))
        bpy.context.view_layer.update()
        previous_roots = {ident: (list(rig['root'].matrix_world.translation),
                                  _scene_math.degrees(rig['root'].rotation_euler.z))
                          for ident, rig in rigs.items()}
    for rig in rigs.values():
        _pv_linear([rig['root'], *rig['parts'].values()])
    scene.frame_set(1)
    motion_start = world_positions()
    scene.frame_set(scene.frame_end)
    motion_end = world_positions()
    _built_at=_phase_clock.perf_counter()
    samples = _scene_build_camera(scene, rigs, plan)
    _camera_at=_phase_clock.perf_counter()
    facing_diagnostics = _scene_apply_camera_facing(
        scene, rigs, plan, samples, scene_resets, vocal_grip_props)
    _scene_apply_camera_gestures(scene, rigs, plan, posture_subjects)
    _actions_at=_phase_clock.perf_counter()
    gaze_diagnostics = _scene_resolve_gaze(scene,rigs,plan)
    excluded_by_frame=_scene_key_scope_visibility(scene,rigs,plan,scopes)
    visibility = previs_validate_visibility({})
    samples, visibility, gaze_diagnostics, camera_refit = _scene_refit_measured_camera(
        scene, rigs, plan, samples, visibility, gaze_diagnostics)
    prop_framing = _scene_fit_offscreen_props(scene, rigs, plan, samples)
    if any(row['status'] == 'repositioned' for row in prop_framing):
        visibility = previs_validate_visibility({})
    visibility, visibility_fallback = _scene_secondary_visibility(scene, rigs, plan, visibility)
    movie_boundary = None
    if plan.get('movieBoundary'):
        if plan.get('movieOpening'):
            apply_movie_opening(scene, rigs, plan, samples, plan['movieOpening'])
            visibility = previs_validate_visibility({})
        movie_boundary = {
            'opening': movie_boundary_frame(scene, rigs, plan, 1),
            'closing': movie_boundary_frame(scene, rigs, plan, scene.frame_end),
        }
        if opening := plan.get('movieOpening'):
            movie_boundary['sourceJobId'] = opening['sourceJobId']
            movie_boundary['inheritedSubjects'] = sorted(opening['subjects'])
            movie_boundary['inheritedCamera'] = bool(opening.get('camera'))
    pair_reports=_scene_measure_pairs(scene,rigs,pair_frames) if pair_frames else []
    object_contacts=_scene_measure_object_contacts(scene,rigs,plan,scopes)
    screen_composition = _scene_capture_composition(scene, rigs, plan, pair_reports, grip_history)
    environment_validation=validate_environment_execution(plan,screen_composition['samples'], rest_dimensions=rest_dimensions,
                                                          excluded_by_frame=excluded_by_frame,
                                                          contact_checks=screen_composition['contactValidation']['checks'])
    continuity_validation=validate_execution_continuity(plan,screen_composition['samples'],
                                                        grip_history=grip_history)
    _measured_at=_phase_clock.perf_counter()
    scene.frame_set(1)
    final_positions = world_positions()
    object_positions = {key: {'rootName': rig['root'].name, 'created': created_positions[key],
                              'afterMotionApplied': motion_start[key], 'motionEnd': motion_end[key],
                              'final': final_positions[key], 'sampleFrame': 1, 'motionEndFrame': scene.frame_end}
                        for key, rig in rigs.items()}
    # Exposed to the existing spatial manifest writer and downstream asset matching.
    globals()['subjects'] = [r['root'] for r in rigs.values() if r['root'].get('previs_geometry_role') != 'region']
    scene['declarative_scene_version'] = 1
    projection = json.loads(scene.camera.get('previs_projection_warnings', '[]'))
    for sample in samples:
        if sample.get('movement') not in ('zoom_in', 'zoom_out', 'push', 'pull'):
            continue
        scene.frame_set(sample['frame'])
        evaluated_camera = scene.camera.evaluated_get(bpy.context.evaluated_depsgraph_get())
        sample.update(position=list(evaluated_camera.matrix_world.translation),
                      lensMm=float(evaluated_camera.data.lens), opticsEvidence='evaluated_blender_camera')
    scene.frame_set(1)
    quality = camera_quality(samples, projection)
    scenic_pans = {}
    for sample in samples:
        if sample.get('environmentArea') and sample.get('movement') == 'pan':
            scenic_pans.setdefault(sample['shot'], []).append(sample)
    for shot, frames in scenic_pans.items():
        first, last = frames[0], frames[-1]
        start_ray = Vector(first['target']) - Vector(first['position'])
        end_ray = Vector(last['target']) - Vector(last['position'])
        degrees = _scene_math.degrees(start_ray.angle(end_ray)) if start_ray.length and end_ray.length else 0.
        if degrees < 2.0:
            quality['issues'].append({'kind':'pan_motion_unobserved','shot':shot,'degrees':round(degrees, 3)})
            quality['status'] = 'mismatch'
    for track in plan['tracks']:
        operation=interaction_report.get((track['subject'],track['start'],track['action'],track.get('target')), {})
        if 'expectedComponentValue' in operation:
            fixture=rigs[track['target']]
            mechanism=operation.get('mechanismType')
            part_name={'door':'part_0','fridge':'part_0','drawer':'part_2','book':'part_1',
                       'document':'part_1','book_page':'part_3'}.get(mechanism,'part_1')
            original=fixture.get('componentStart',{}).get(part_name)
            if original is not None:
                part=fixture['parts'][part_name]
                frame=min(scene.frame_end,_scene_math.ceil(track['end']*24-1e-8))
                scene.frame_set(frame)
                observed=(part.rotation_euler.z if mechanism in ('door','fridge') else
                          -part.rotation_euler.y if mechanism in ('book','book_page','document') else
                          part.location.y-original.y if mechanism=='drawer' else part.location.x-original.x)
                operation['terminalMeasurement']={'frame':frame,'observed':round(observed,5),
                    'expected':round(operation['expectedComponentValue'],5)}
        if track.get('releaseTarget') or track.get('ownership') == 'release' and track.get('releasePosition'):
            key=(track['subject'],track['start'],'place',track['target'])
            interaction_report.setdefault(key,{'subject':track['subject'],'target':track['target'],
                'action':'place','start':track['start'],'surface':track.get('releaseTarget') or 'floor',
                'status':'unverified','reason':'release_contact_unconfirmed'})
    scenery_checks = []
    environment_refs = set_geometry.get('environmentRefs', ())
    if environment_refs:
        environment_meshes.update({row['id']:rigs[row['id']]['root'] for row in environment_refs})
    if environment_meshes:
        from bpy_extras.object_utils import world_to_camera_view
        for item in samples:
            if not item.get('scenerySettled') or item['frame'] % 12:
                continue
            scene.frame_set(item['frame'])
            depsgraph = bpy.context.evaluated_depsgraph_get()
            visible = []
            for row in (*set_geometry.get('environment',()),*environment_refs):
                if row['area'] != item['environmentArea']:
                    continue
                mesh = environment_meshes[row['id']]
                point = mesh.matrix_world.translation
                if mesh.hide_render:
                    continue
                if mesh.children:
                    if not any(child.type == 'MESH' and not child.hide_render for child in mesh.children_recursive):
                        continue
                    points = _scene_bounds([mesh],scene,'full')
                    point = sum(points,Vector((0,0,0)))/len(points)
                projected = world_to_camera_view(scene, scene.camera, point)
                ray = point-scene.camera.location
                hit, _, _, _, obstruction, _ = scene.ray_cast(
                    depsgraph, scene.camera.location, ray.normalized(), distance=ray.length)
                if (projected.z > 0 and 0 <= projected.x <= 1 and 0 <= projected.y <= 1
                        and (not hit or obstruction==mesh or obstruction in mesh.children_recursive)):
                    visible.append(row['id'])
            scenery_checks.append({'frame':item['frame'],'area':item['environmentArea'],'visible':visible,
                                   'sourceCard':item['sourceCard'],'targetId':item.get('sceneryTarget')})
    scene.frame_set(1)
    for record in interaction_report.values():
        if 'status' not in record:
            record['status']=('mismatch' if record.get('reason') else
                              'matched' if record.get('matchedSamples') else 'unverified')
    return {'subjectCount': len(rigs), 'declarativeValidation': {
        'passed': bool(visibility.get('passed', True)) and quality['status'] == 'matched' and screen_composition['contactValidation']['passed'] and environment_validation['passed'] and continuity_validation['passed'],
        'continuity':continuity_validation,
        'environment':environment_validation,
        'contacts':screen_composition['contactValidation'],
        'visibility': visibility, 'camera': {'passed': quality['status'] == 'matched', 'issues': quality['issues']},
        'framingChecked': True, 'frames': len(samples)},
        'serverCorrection': {'mouthPreviewEnabled': False, 'postureWarnings': [
            {'subject':actor,'target':target or None,'reason':reason}
            for actor,target,reason in sorted(posture_issues)], 'objectPositions': object_positions, 'cameraQuality': quality, 'cameraMotionWarnings': json.loads(scene.camera['previs_motion_warnings']),
                             'phaseTiming':{'scene_construction':_built_at-_phase_start,'camera_calculation':_camera_at-_built_at,
                                'post_camera_actions':_actions_at-_camera_at,'execution_measurement':_measured_at-_actions_at},
                             'screenComposition': screen_composition,
                             **({'movieBoundary': movie_boundary} if movie_boundary else {}),
                             'secondaryVisibility': {**visibility_fallback, 'propFraming': prop_framing},
                             'facingDiagnostics': facing_diagnostics, 'gazeDiagnostics':gaze_diagnostics,
                             'cameraRefit': camera_refit,
                             'pointingDiagnostics': {key:rig.get('pointingDiagnostics', []) for key,rig in rigs.items() if rig.get('pointingDiagnostics')},
                             'cameraSamples': samples,
                             'environmentObjects': {key:mesh.name for key,mesh in environment_meshes.items()},
                             'environmentShots': scenery_checks,
                             'cameraDirection':json.loads(scene.camera.get('previs_direction_diagnostics','[]')),
                             'propGripDiagnostics': grip_history,
                             'rootContinuity': root_continuity,
                             'propInteractions':list(interaction_report.values()),'blockedPassages':passage_history,'fixtureTiming':fixture_timing,
                             'characterInteractions':pair_reports,'objectContacts':object_contacts,
                             'projectionWarnings': json.loads(scene.camera.get('previs_projection_warnings', '[]'))},
        'sceneIntervals': [{'start': s['start'], 'end': s['end']} for s in plan['scenes']]}


def _scene_surface_intersects(scene,first,second,vertical_clearance=0.):
    """Actual mesh surface intersections; containment is deliberately not inferred."""
    import bpy
    from mathutils.bvhtree import BVHTree
    def tree(rig, lift=0.):
        vertices=[];polygons=[];graph=bpy.context.evaluated_depsgraph_get()
        for obj in rig['parts'].values():
            if obj.type!='MESH' or obj.hide_render:continue
            evaluated=obj.evaluated_get(graph);mesh=evaluated.to_mesh();offset=len(vertices)
            points=[evaluated.matrix_world @ v.co for v in mesh.vertices]
            if lift:
                for point in points: point.z += lift
            vertices.extend(points)
            polygons.extend(tuple(offset+i for i in p.vertices) for p in mesh.polygons)
            evaluated.to_mesh_clear()
        return BVHTree.FromPolygons(vertices,polygons) if polygons else None
    a,b=tree(first,vertical_clearance),tree(second)
    return bool(a.overlap(b)) if a and b else None


def _scene_mesh_bounds(scene,rig):
    import bpy
    points=[];graph=bpy.context.evaluated_depsgraph_get()
    for obj in rig['parts'].values():
        if obj.type!='MESH' or obj.hide_render:continue
        evaluated=obj.evaluated_get(graph);mesh=evaluated.to_mesh()
        points.extend(evaluated.matrix_world @ v.co for v in mesh.vertices)
        evaluated.to_mesh_clear()
    if not points:return None
    return {'min':[float(min(p[i] for p in points)) for i in range(3)],
            'max':[float(max(p[i] for p in points)) for i in range(3)],'evidence':'evaluated_mesh_vertices'}
