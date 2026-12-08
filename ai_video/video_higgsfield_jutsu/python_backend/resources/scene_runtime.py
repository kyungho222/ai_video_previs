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


def _scene_apply_head(parts, sample, crouch, frame):
    angle=_scene_math.radians(sample.get('headYaw',0))
    for name in ('Head','Nose'):
        parts[name].location.z=1.76-crouch
        parts[name].rotation_euler.z=angle
        if name=='Nose':
            parts[name].location.x=-.13*_scene_math.sin(angle)
            parts[name].location.y=.13*_scene_math.cos(angle)
        _pv_key(parts[name],frame)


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
    _scene_apply_head(parts,sample,pose['crouch'],frame)
    lean=Vector((0,0,0))
    if sample.get('targetResolution') in ('shared_prop_handover_goal','shared_handshake_goal'):
        hand_name=sample.get('gesture_hand') or 'right'
        goal=(target if sample.get('targetResolution')=='shared_handshake_goal'
              else sample.get('heldHands',{}).get(hand_name))
        if goal is not None:
            local=root.matrix_world.inverted() @ Vector(goal)
            lean=Vector(upper_body_reach_offset(pose['joints'][('L' if hand_name=='left' else 'R')+'_Shoulder'],list(local)))
            if sample.get('targetResolution')=='shared_handshake_goal':
                u=sample.get('gesture_phase',sample['phase'])
                lean*=max(0.,min(1.,u*5,(1-u)*5))
            for side in ('L','R'):
                pose['joints'][side+'_Shoulder']=[a+b for a,b in zip(pose['joints'][side+'_Shoulder'],lean)]
    parts['Torso'].location.x,parts['Torso'].location.y=lean.x,lean.y
    parts['Torso'].location.z+=lean.z
    parts['Head'].location.x,parts['Head'].location.y=lean.x,lean.y
    parts['Head'].location.z+=lean.z
    parts['Nose'].location.x+=lean.x;parts['Nose'].location.y+=lean.y;parts['Nose'].location.z+=lean.z
    # A bow bends the upper body around the pelvis and returns within its
    # gesture interval. Feet/root and the inherited seated state do not change.
    bend=pose.get('bow',0.)
    for name in ('Torso','Head','Nose'):
        part=parts[name];height=part.location.z-(.93-pose['crouch']);forward=part.location.y
        part.location.y=forward*_scene_math.cos(bend)+height*_scene_math.sin(bend)
        part.location.z=.93-pose['crouch']+height*_scene_math.cos(bend)-forward*_scene_math.sin(bend)
        part.rotation_euler.x=-bend
    _pv_key(parts['Head'],frame);_pv_key(parts['Nose'],frame)
    _pv_key(parts['Torso'], frame)
    _pv_key(parts['Pelvis'], frame)
    pointing = None
    if target is not None and (sample.get('gesture_action') or sample['action']) == 'point':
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
        shoulder, hand = Vector(j[side + '_Shoulder']), Vector(j[side + '_Hand'])
        held=sample.get('heldHands',{}).get('left' if side=='L' else 'right')
        if pointing and side == pointing['side']:
            hand = Vector((sign * .32, 0, .94 - pose['crouch']))
            blend = min(1, sample.get('gesture_phase', sample['phase']) * 3)
            hand = hand.lerp(Vector(pointing['hand']), blend)
        elif held is not None:
            hand=root.matrix_world.inverted() @ Vector(held)
        elif pointing:
            hand = Vector((sign * .32, 0, .94 - pose['crouch']))
        elif side == ('L' if sample.get('gesture_hand')=='left' else 'R') and target is not None and (sample.get('gesture_action') or sample['action']) in ('reach', 'hold', 'slap', 'handshake'):
            # World target is converted into this actor's coordinates, including actor scale.
            local = root.matrix_world.inverted() @ Vector(target)
            blend = min(1, sample.get('gesture_phase', sample['phase']) * 3)
            if (sample.get('gesture_action') or sample['action'])=='handshake':
                u=sample.get('gesture_phase',sample['phase']);blend=max(0.,min(1.,u*5,(1-u)*5))
            hand = hand.lerp(local, blend)
        knee, foot = (Vector(p) for p in _pv_two_bone(hip, foot, pose['legLength'], pose['legLength'], (0, 1, 0)))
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


def _scene_face_angle(scene,rig):
    from mathutils import Vector
    head=rig['parts'].get('Head') or rig['parts'].get('head')
    if head is None:return None
    front=head.matrix_world.to_quaternion() @ Vector((0,1,0))
    toward=scene.camera.matrix_world.translation-head.matrix_world.translation
    if toward.length<1e-8:return None
    return _scene_math.degrees(front.angle(toward))


def _scene_representative_yaw(values, body):
    if not values:return body
    distance=lambda a,b:abs((a-b+180)%360-180)
    middle=min(values,key=lambda a:sum(distance(a,b) for b in values))
    return middle if sum(distance(middle,v)<=20 for v in values)>len(values)/2 else body


def _scene_view_angles(setup, actors):
    """Resolve once per shot from body heading; transient gaze never drives the camera."""
    policy=setup.get('directionPolicy') or {'reference':'world'}
    if setup.get('_continuousAzimuth') is not None:return [setup['_continuousAzimuth']]
    if setup.get('_interactionFraming') and policy['reference']!='world' and not policy.get('allowOcclusion'):
        return [(setup['azimuth']+a)%360 for a in (0,30,-30,60,-60,90,-90,120,-120,150,-150,180)]
    if policy['reference']=='world' or not actors:return [setup['azimuth']]
    heading=actors[0].get('representativeYaw',actors[0]['yaw']) if policy['reference']=='subject' and policy.get('view')=='front' else actors[0]['yaw']
    front=(-heading)%360
    view=policy.get('view','front')
    offset=policy.get('offset',180 if view=='back' else 90 if view=='side' else 0)
    seed=(front+offset)%360
    if policy['reference']=='subject':return [seed]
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
    measured_frames=(list(frames) if (setup.get('directionPolicy') or {}).get('reference')=='group'
        else sorted(set([frames[0],frames[len(frames)//2],frames[-1]]))) if frames else [old_frame]
    headings={k:[] for k in setup['focus']}
    for frame in measured_frames:
        scene.frame_set(frame);bpy.context.view_layer.update()
        for k in setup['focus']:
            head=rigs[k]['parts'].get('Head')
            if head:headings[k].append(_scene_math.degrees(head.matrix_world.to_euler().z))
    scene.frame_set(old_frame);bpy.context.view_layer.update()
    actors=[{'yaw':_scene_math.degrees(rigs[k]['root'].matrix_world.to_euler().z)}
            for k in setup['focus'] if 'Head' in rigs[k]['parts']]
    for actor,key in zip(actors,[k for k in setup['focus'] if 'Head' in rigs[k]['parts']]):
        actor['representativeYaw']=_scene_representative_yaw(headings[key],actor['yaw'])
    angles=_scene_view_angles(setup,actors)
    front_subject=(setup.get('directionPolicy') or {}).get('reference')=='subject' and (setup.get('directionPolicy') or {}).get('view')=='front'
    if front_subject:
        offsets=(15,-15,30,-30,45,-45,60,-60) if setup['framing']=='medium' else (15,-15,30,-30,45,-45)
        angles=list(dict.fromkeys(angles+[(angles[0]+a)%360 for a in offsets]))
    best=None;attempts=[]
    for angle in angles:
        candidate={**setup,'azimuth':angle,'end_azimuth':angle+(setup['end_azimuth']-setup['azimuth'])}
        position,target=_scene_camera_pose(camera,scene,envelope,candidate,0)
        camera.location=position;camera.rotation_euler=(target-position).to_track_quat('-Z','Y').to_euler()
        score=0.;missing=[];face_errors=[]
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
                if head is None:
                    points=_scene_bounds([rig['root']],scene,'full')
                    if points:
                        center=sum(points,Vector((0,0,0)))/len(points);origin=camera.matrix_world.translation;delta=center-origin
                        hit,_,_,_,obj,_=scene.ray_cast(bpy.context.evaluated_depsgraph_get(),origin,delta.normalized(),distance=max(0,delta.length-.01))
                        if hit and obj not in [rig['root'],*rig['root'].children_recursive]:
                            score+=100;missing.append({'frame':frame,'subject':ident,'part':'center'})
                    continue
                if not _scene_head_visible(scene,rig):
                    score+=100;missing.append({'frame':frame,'subject':ident,'part':'head'})
                torso=rig['parts'].get('Torso') or rig['parts'].get('body')
                if torso and setup['framing']!='close':
                    origin=camera.matrix_world.translation;delta=torso.matrix_world.translation-origin
                    hit,_,_,_,obj,_=scene.ray_cast(bpy.context.evaluated_depsgraph_get(),origin,delta.normalized(),distance=delta.length-.01)
                    if hit and obj not in [rig['root'],*rig['root'].children_recursive]:
                        score+=30;missing.append({'frame':frame,'subject':ident,'part':'torso'})
                face=_scene_face_angle(scene,rig)
                # Group interaction may require profiles, but avoid backs when a clear side exists.
                if face is not None:
                    score+=max(0,face-95)*.1
                    if front_subject:score+=face*.01+max(0,face-70)*10
                    face_errors.append(round(face,3))
        attempts.append({'azimuth':round(angle,3),'score':round(score,4),'blocked':missing,'faceAngles':face_errors})
        if best is None or score<best[0]-1e-6:best=(score,candidate)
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
    resolved_setups = {}
    transition_origins = {}
    direction_diagnostics = []
    camera_samples = []
    projection_warnings = []
    prop_ids = {subject['id'] for subject in plan['subjects'] if subject['kind'] == 'prop'}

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

    for frame in range(scene.frame_start, scene.frame_end + 1):
        scene.frame_set(frame)
        time = (frame - 1) / 24
        index = execution_shot_index(plan, time)
        beat = setups[index]
        setup = beat['camera']
        # A continuous group view belongs to the stage, not to a performer's
        # changing body heading. Preserve its established side across reframing.
        policy=setup.get('directionPolicy') or {}
        previous_policy=setups[index-1]['camera'].get('directionPolicy',{}) if index else {}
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
        roots = [rigs[key]['root'] for key in setup['focus']]
        focus_core=(len(setup['focus'])==1 and setup['framing']=='medium' and 'Head' in rigs[setup['focus'][0]]['parts']
            and any(t['subject'] in setup['focus'] and t.get('target') in rigs and t['target'] not in setup['focus']
                    and t['action'] in ('point','reach','hold') and t['start']<beat['end'] and t['end']>beat['start'] for t in plan['tracks']))
        points = _scene_bounds(roots, scene, setup['framing'],precise=bool(setup.get('interior')) or focus_core)
        # A prop interaction shot includes the participating hands as framing
        # context without adding their owners to the authored camera focus.
        if set(setup['focus']) <= prop_ids:
            setup={**setup,'_interactionFraming':any(t.get('target') in setup['focus']
                and t['action'] in ('reach','hold','point') and t['start']<beat['end'] and t['end']>beat['start'] for t in plan['tracks'])}
            points.extend(hand_bounds(setup['focus'], time))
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
        if index not in transition_origins and previous_position is not None:
            transition_origins[index]=(previous_position.copy(),previous_target.copy())
        entering_focus=bool(index and blend<1 and set(setup['focus'])-set(setups[index-1]['camera']['focus']))
        if index and blend < 1:
            previous_setup = setups[index - 1]['camera']
            previous_roots = [rigs[key]['root'] for key in previous_setup['focus']]
            previous_points = _scene_bounds(previous_roots, scene, previous_setup['framing'])
            points = [Vector(p) for p in blend_camera_bounds(previous_points, points, blend)]
        u = max(0, min(1, (time - beat['start']) / (beat['end'] - beat['start'])))
        if setup['movement'] in ('locked', 'pan'):
            interval_indices=camera_lock_intervals(plan,index)
            lock_key = str(interval_indices[0])
            if lock_key not in locked:
                # Fit the entire interval's moving envelope once; a fixed shot stays fixed.
                # Identical locked setups across scenario cards are one continuous shot.
                envelope = []
                intervals = [setups[i] for i in interval_indices]
                frames = [f for s in intervals for f in range(
                    max(1, int(s['start'] * 24) + 1), min(scene.frame_end, int(s['end'] * 24)) + 1)]
                for f in frames:
                    scene.frame_set(f)
                    envelope.extend(_scene_bounds(roots, scene, setup['framing'],precise=focus_core))
                    envelope.extend(hand_bounds(setup['focus'], (f-1)/24))
                scene.frame_set(frame)
                bpy.context.view_layer.update()
                setup,diagnostic=_scene_choose_camera_setup(camera,scene,rigs,setup,envelope,frames)
                resolved_setups[setup_key]=setup
                direction_diagnostics.append({'shot':index,**diagnostic})
                locked[lock_key] = _scene_camera_pose(camera, scene, envelope, setup, 0)
            position, target = locked[lock_key]
            if setup['movement'] == 'pan':
                from mathutils import Vector
                # A pan rotates about a fixed camera origin to follow the focus geometry.
                low = Vector(tuple(min(p[i] for p in points) for i in range(3)))
                high = Vector(tuple(max(p[i] for p in points) for i in range(3)))
                target = (low + high) / 2
        else:
            if setup_key not in resolved_setups:
                review_frames=[frame]
                envelope=points
                if setup.get('_interactionFraming'):
                    review_frames=sorted(set([max(1,int(beat['start']*24)+1),
                        max(1,int((beat['start']+beat['end'])*12)+1),min(scene.frame_end,int(beat['end']*24))]))
                    envelope=list(points)
                    for f in review_frames:
                        scene.frame_set(f);bpy.context.view_layer.update()
                        envelope.extend(_scene_bounds(roots,scene,setup['framing']))
                    scene.frame_set(frame);bpy.context.view_layer.update()
                setup,diagnostic=_scene_choose_camera_setup(camera,scene,rigs,setup,envelope,review_frames,
                    interval=(beat['start'],beat['end']) if setup.get('_interactionFraming') else None)
                resolved_setups[setup_key]=setup
                direction_diagnostics.append({'shot':index,**diagnostic})
            position, target = _scene_camera_pose(camera, scene, points, setup, u)
        # Scenario cards are not cuts. Limit motion throughout the entire path,
        # including changes of framing, not just the first .3 seconds of a card.
        settling_locked=(setup['movement']=='locked' and index in transition_origins
                         and setup.get('transition','continuous')!='cut')
        if settling_locked:
            origin,look=transition_origins[index]
            position=origin.lerp(position,blend);target=look.lerp(target,blend)
            position_velocity = target_velocity = [0.,0.,0.]
        elif previous_position is not None:
            speed_limit = max(2., (position - target).length * 2.)
            position, position_velocity = camera_step(previous_position, position, position_velocity,
                                                       1 / 24, speed_limit, speed_limit * 4)
            target, target_velocity = camera_step(previous_target, target, target_velocity,
                                                   1 / 24, 3., 12.)
            position, target = Vector(position), Vector(target)
        camera.data.lens=12 if setup.get('interior') else 50
        smoothed_position = position.copy()
        # Fit the actual new subject as well as the interpolated region. Fitting
        # only the latter can hide clipping during an otherwise smooth transition.
        fit_points = points if entering_focus else _scene_fit_points(actual_points, points)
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
        actual_views = [world_to_camera_view(scene, camera, point) for point in (points if entering_focus else actual_points)]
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
        camera.data.keyframe_insert(data_path='lens',frame=frame)
        _pv_key(camera, frame)
        previous_rotation = camera.rotation_euler.copy()
        previous_position, previous_target = position.copy(), target.copy()
        camera_samples.append({'frame': frame, 'shot': index, 'movement': setup['movement'],
                               'transitioning': blend < 1, 'focus': setup['focus'], 'framing': setup['framing'],
                               'position': list(position), 'target': list(target), 'supportTop': support_floor})
        if setup.get('interior'):
            parent=rigs[setup['interior']['parent']]['root'];inverse=parent.matrix_world.inverted()
            camera_samples[-1].update(reference=setup['interior']['parent'],relativePosition=list(inverse @ position),relativeTarget=list(inverse @ target))
    primary_ids = set(scene_visibility_roles(plan)['primary'])
    intervals = []
    for s in plan['scenes']:
        focus_ids = set(s['camera']['focus'])
        subjects = [rigs[key]['root'].name for key in sorted((primary_ids & focus_ids) or focus_ids)]
        intervals.append({'start': round(s['start'] * 24) + 1, 'end': round(s['end'] * 24), 'subjects': subjects})
    # Furniture/wall props must remain occluders, not be exempted as actor geometry.
    camera['previs_framing_subjects'] = json.dumps(sorted({key for s in intervals for key in s['subjects']}))
    camera['previs_focus_intervals'] = json.dumps(intervals)
    camera['previs_declarative_framing_checked'] = True
    camera['previs_motion_warnings'] = json.dumps(motion_warnings)
    camera['previs_projection_warnings'] = json.dumps(projection_warnings)
    camera['previs_direction_diagnostics'] = json.dumps(direction_diagnostics)
    _pv_linear([camera])
    return camera_samples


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
    protected=set(report['roles']['protected'])
    report['protectedOccluders']=sorted({names[name] for row in before.get('subjects',[])
        for name in row.get('bodyOccluderFrames',{}) if names.get(name) in protected})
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


def _scene_capture_composition(scene, rigs, plan):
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
                        'state':{k:state[k] for k in ('action','phase','posture','target','gesture_action','gesture_target','vocal_action','headYaw','headApproximate','headUnverified','gazeTarget','tracking') if k in state},
                        'headWorldYaw':(round(_scene_math.degrees((rig['parts'].get('Head') or rig['parts'].get('head')).matrix_world.to_euler().z),3)
                                        if 'Head' in rig['parts'] or 'head' in rig['parts'] else None),
                        'headVisible':_scene_head_visible(scene,rig),
                        'faceAngle':_scene_face_angle(scene,rig),
                        'stateEvidence':'python_execution_sampler',
                        'ownership':rig.get('attachmentSamples', {}).get(frame, []),
                        'joints':{name:[round(float(v),4) for v in rig['parts'][name].matrix_world.translation]
                                  for name in ('L_Hand','R_Hand','L_Foot','R_Foot','Head','Pelvis') if name in rig['parts']}})
                    declared=next(s for s in plan['subjects'] if s['id']==ident)
                    if declared['kind']=='prop':
                        objects[-1]['supportSurface']=_scene_measured_support(scene,rig,declared)
                by_id = {obj['id']:obj for obj in objects}
                collisions=[]
                for requirement in plan.get('executionLinks',{}).get('requirements',[]):
                    if requirement['kind']!='collision_free' or not requirement['start']<=(frame-1)/24<requirement['end']:continue
                    a=by_id.get(requirement['subject'],{}).get('meshBounds');b=by_id.get(requirement['target'],{}).get('meshBounds')
                    overlap=bool(a and b and all(min(a['max'][i],b['max'][i])-max(a['min'][i],b['min'][i])>.005 for i in range(3)))
                    intersects=_scene_surface_intersects(scene,rigs[requirement['subject']],rigs[requirement['target']]) if overlap else False
                    collisions.append({'subject':requirement['subject'],'target':requirement['target'],'classification':'surface_intersection' if intersects else 'aabb_overlap_only' if overlap else 'separated','containmentChecked':False})

                for contact in plan.get('executionLinks',{}).get('contacts',[]):
                    if not contact['start'] <= (frame-1)/24 < contact['end']:continue
                    actor=by_id.get(contact['subject']);part=rigs[contact['subject']]['parts'].get('L_Hand' if contact['hand']=='left' else 'R_Hand')
                    anchor=rigs[contact['target']].get('anchors',{}).get(contact['anchor'])
                    if actor is not None and part and anchor:
                        actor.setdefault('anchorContacts',[]).append({'target':contact['target'],'anchor':contact['anchor'],'hand':contact['hand'],'distance':float((part.matrix_world.translation-anchor.matrix_world.translation).length)})
                for ident,rig in rigs.items():
                    if ident in by_id:
                        by_id[ident]['anchors']={name:list(a.matrix_world.translation) for name,a in rig.get('anchors',{}).items()}
                        by_id[ident]['partRotations']={name:list(part.rotation_euler) for name,part in rig['parts'].items() if name=='tail' or name.startswith('part_')}
                        if ident in {a['subject'] for a in plan.get('executionLinks',{}).get('attachments',[])}:
                            by_id[ident]['parentId']=next(a['parent'] for a in plan['executionLinks']['attachments'] if a['subject']==ident)

                for ident, obj in by_id.items():
                    state = obj.get('state', {})
                    action = state.get('gesture_action') or state.get('action')
                    target_id = state.get('gesture_target') if state.get('gesture_action') is not None else state.get('target')
                    side=sample_track(plan,ident,(frame-1)/24).get('gesture_hand') or 'right'
                    hand_key='L_Hand' if side=='left' else 'R_Hand'
                    if action not in ('hold','handshake') or target_id not in rigs or hand_key not in rigs[ident]['parts']:
                        continue
                    hand = rigs[ident]['parts'][hand_key].matrix_world.translation
                    if action=='handshake' and 'R_Hand' in rigs[target_id]['parts']:
                        point = rigs[target_id]['parts']['R_Hand'].matrix_world.translation
                    else:
                        bounds = _scene_bounds([rigs[target_id]['root']],scene,'full')
                        if not bounds:
                            continue
                        from mathutils import Vector
                        point = Vector(tuple((min(p[i] for p in bounds)+max(p[i] for p in bounds))/2 for i in range(3)))
                    obj['contacts'] = [{'target':target_id,'hand':side,'distance':round(float((hand-point).length),5),'evidence':'measured_geometry'}]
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
            'contactValidation':measured_contact_validation(plan,samples)}


def build_declarative_scene(plan, duration, aspect):
    import bpy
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
    scene.render.resolution_percentage = 100
    scene.world = bpy.data.worlds.new('SceneWorld')
    scene.world.color = plan['background']
    _scene_primitive('ENV_floor', 'box', (0, 0, -.1), (120, 120, .2), (.28, .3, .33))
    rigs = {}
    for s in plan['subjects']:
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
            rig = {'root': root, 'parts': parts}
        if s['kind']=='prop':
            base=scene_geometry_base(s)/s['size'][2]
            for part in rig['parts'].values():part.location.z-=base
            rig['anchors']={}
            for name,offset in scene_anchor_definitions(s).items():
                anchor=bpy.data.objects.new(s['id']+'_anchor_'+name,None)
                scene.collection.objects.link(anchor);anchor.parent=rig['root'];anchor.location=offset
                rig['anchors'][name]=anchor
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
    grips, released_props, grip_history = {}, {}, []
    grip_targets = {t['target'] for t in plan['tracks'] if t['action']=='hold'
                    and any(s['id']==t.get('target') and s['kind']=='prop' for s in plan['subjects'])}
    grip_targets.update(link['prop'] for link in plan.get('initialOwnership',[]))
    for frame in range(1, scene.frame_end + 1):
        t = (frame - 1) / 24
        samples = {s['id']: sample_track(plan, s['id'], t) for s in plan['subjects']}
        for ident in grips:
            if ident not in released_props and any(x['subject']==ident and x['action'] in ('move','walk','run','fly','jump','fall','turn')
                    and x['start'] <= t < x['end'] for x in plan['tracks']):
                root = rigs[ident]['root']
                released_props[ident] = {'position':list(root.location), 'yaw':_scene_math.degrees(root.rotation_euler.z), 'time':t}
        # A released prop keeps its last actual pose until a new explicit root action.
        for ident, released in list(released_props.items()):
            motions = [x for x in plan['tracks'] if x['subject']==ident and x['action'] in ('move','walk','run','fly','jump','fall','turn')
                       and x['start'] <= t < x['end']]
            if motions:
                track = motions[0]
                begin = max(track['start'], released['time'])
                u = min(1., max(0., (t-begin)/max(1e-9,track['end']-begin)))
                samples[ident]['position'] = _scene_mix(released['position'], track['position'], u*u*(3-2*u))
                delta = track['yaw']-released['yaw']
                if abs(track['yaw']) <= 180:
                    delta = (delta+180)%360-180
                samples[ident]['yaw'] = released['yaw'] + delta*u
                released['motionEnd'] = track['end']
            elif released.get('motionEnd') is not None and t >= released['motionEnd']:
                del released_props[ident]
            else:
                samples[ident].update(position=released['position'][:], yaw=released['yaw'])
        # Resolve every root before contact targets; actor order cannot affect interaction.
        for s in plan['subjects']:
            rig, sample = rigs[s['id']], samples[s['id']]
            rig['root'].location = sample['position']
            rig['root'].rotation_euler = (0, 0, _scene_math.radians(sample['yaw']))
            if s['kind']=='human':
                pose = human_pose(sample)
                rig['root'].location.z += pose['jump'] + .1*pose['fall']
                rig['root'].rotation_euler.x = pose['fall']*_scene_math.pi/2
        bpy.context.view_layer.update()
        live = {key:{**samples[key], 'position':list(rig['root'].matrix_world.translation)} for key,rig in rigs.items()}
        if frame==1:
            from mathutils import Vector
            for link in plan.get('initialOwnership',[]):
                owner,prop,hand=link['owner'],link['prop'],link['hand']
                actor=rigs[owner]['root'];root=rigs[prop]['root']
                goal=actor.matrix_world @ Vector((-.32 if hand=='left' else .32,.18,1.22-human_pose(samples[owner])['crouch']))
                points=_scene_bounds([root],scene,'full')
                center=Vector(tuple((min(p[i] for p in points)+max(p[i] for p in points))/2 for i in range(3)))
                root.location+=goal-center
                samples[prop]['position']=list(root.location)
                offset=[a-b for a,b in zip(root.location,actor.location)]
                grips[prop]={'initial':True,'holders':{owner:{'offset':_scene_rotate_xy(offset,-samples[owner]['yaw']),
                    'yawOffset':samples[prop]['yaw']-samples[owner]['yaw'],'crouch':human_pose(samples[owner])['crouch'],'hand':hand}}}
                grip_history.append({'frame':1,'time':0,'prop':prop,'before':[],'after':[owner],'hand':hand,'evidence':'source_initial_ownership'})
            bpy.context.view_layer.update()
        for ident, target_pose in held_prop_targets(plan, live, grips).items():
            # Explicit prop motion has priority; never cancel an authored throw/path.
            if any(x['subject']==ident and x['action'] in ('move','walk','run','fly','jump','fall','turn')
                   and x['start'] <= t < x['end'] for x in plan['tracks']):
                continue
            samples[ident].update(target_pose)
            rigs[ident]['root'].location = target_pose['position']
            rigs[ident]['root'].rotation_euler.z = _scene_math.radians(target_pose['yaw'])
        if grips:
            bpy.context.view_layer.update()
        handovers={}
        for track in plan['tracks']:
            prop=track.get('target');receiver=track['subject']
            holders=grips.get(prop,{}).get('holders',{})
            if (track.get('ownership')!='transfer' or track['action']!='hold' or len(holders)!=1
                    or receiver in holders or receiver not in samples):continue
            donor=next(iter(holders));incoming=samples[receiver]
            if (not track['start']<=t<track['end'] and not (
                    action_target(incoming)==prop and incoming.get('gesture_action')=='reach'
                    and incoming.get('sourceBeat')==track.get('sourceBeat'))):continue
            from mathutils import Vector
            donor_hand=holders[donor].get('hand','right');receiver_hand=track.get('hand') or 'right'
            a=rigs[donor]['root'].matrix_world @ Vector(human_pose(samples[donor])['joints'][('L' if donor_hand=='left' else 'R')+'_Shoulder'])
            b=rigs[receiver]['root'].matrix_world @ Vector(human_pose(incoming)['joints'][('L' if receiver_hand=='left' else 'R')+'_Shoulder'])
            goal=list((a+b)/2)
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
        for s in plan['subjects']:
            rig, sample = rigs[s['id']], samples[s['id']]
            target = None
            target_id = action_target(sample)
            if target_id and target_id != 'camera':
                target_root = rigs[target_id]['root']
                from mathutils import Vector
                target = target_root.matrix_world @ Vector((0, 0, .8))
                if (sample.get('gesture_action') or sample['action']) in ('point', 'reach', 'hold', 'slap'):
                    bounds = _scene_bounds([target_root], scene, 'full')
                    target = Vector(tuple((min(p[i] for p in bounds) + max(p[i] for p in bounds)) / 2 for i in range(3)))
                    sample['targetResolution'] = 'object_center'
                elif (sample.get('gesture_action') or sample['action']) == 'handshake' and target_id in samples:
                    # A symmetric goal computed from current roots, independent of actor iteration order.
                    from mathutils import Vector
                    partner = human_pose(samples[target_id]) if next(x for x in plan['subjects'] if x['id']==target_id)['kind']=='human' else None
                    if partner:
                        mine = human_pose(sample)['joints']['R_Shoulder']
                        theirs = partner['joints']['R_Shoulder']
                        target = (rig['root'].matrix_world @ Vector(mine) + target_root.matrix_world @ Vector(theirs)) / 2
                        sample['targetResolution'] = 'shared_handshake_goal'
            if s['kind'] == 'human':
                sample['heldHands']={}
                sample['compactGrips']=[]
                for contact in plan.get('executionLinks',{}).get('contacts',[]):
                    if contact['subject']==s['id'] and contact['start']<=t<contact['end']:
                        anchor=rigs[contact['target']].get('anchors',{}).get(contact['anchor'])
                        if anchor:sample['heldHands'][contact['hand']]=list(anchor.matrix_world.translation)
                for prop,link in grips.items():
                    if s['id'] in link['holders']:
                        if max(next(v['size'] for v in plan['subjects'] if v['id']==prop))<.3:
                            sample['compactGrips'].append(link['holders'][s['id']].get('hand','right'))
                        points=_scene_bounds([rigs[prop]['root']],scene,'full')
                        sample['heldHands'][link['holders'][s['id']].get('hand','right')]=[
                            (min(p[i] for p in points)+max(p[i] for p in points))/2-link.get('contactOffset',[0,0,0])[i] for i in range(3)]
                for (actor,hand),goal in handovers.items():
                    if actor==s['id']:
                        if hand not in sample['compactGrips']:sample['compactGrips'].append(hand)
                        sample['heldHands'][hand]=goal
                        sample['targetResolution']='shared_prop_handover_goal'
                if sample.get('ownership')=='release' and sample.get('releaseTarget') in rigs:
                    support=rigs[sample['releaseTarget']]
                    anchor=support.get('anchors',{}).get('seat')
                    bounds=_scene_bounds([support['root']],scene,'full')
                    goal=list(anchor.matrix_world.translation) if anchor else [
                        (min(p[i] for p in bounds)+max(p[i] for p in bounds))/2 for i in range(2)]+[max(p.z for p in bounds)]
                    prop_bounds=_scene_bounds([rigs[target_id]['root']],scene,'full')
                    goal[2]+=(max(p.z for p in prop_bounds)-min(p.z for p in prop_bounds))/2
                    hand=sample.get('gesture_hand') or 'right'
                    origin=sample['heldHands'].get(hand)
                    if origin:
                        phase=sample.get('gesture_phase',1);weight=phase*phase*(3-2*phase)
                        sample['heldHands'][hand]=[a+(b-a)*weight for a,b in zip(origin,goal)]
                _scene_apply_human(rig, sample, frame, target)
            else:
                root, parts = rig['root'], rig['parts']
                if sample['action'] in ('jump', 'fly'):
                    root.location.z += .4 * _scene_math.sin(_scene_math.pi * sample['phase'])
                if sample['action'] in ('fall', 'lie_down'):
                    root.rotation_euler.x = sample['phase'] * _scene_math.pi / 2
                gait = sample['action'] in ('walk', 'run', 'fly')
                if s['kind'] in ('quadruped','bird'):
                    angle=_scene_math.radians(sample.get('headYaw',0))
                    for name in ('head','nose','L_ear','R_ear'):
                        part=parts[name];initial=part.get('previs_rest')
                        if initial is None:part['previs_rest']=list(part.location);initial=part['previs_rest']
                        local=_scene_rotate_xy([initial[0],initial[1]-.48,0],sample.get('headYaw',0))
                        part.location.x=local[0];part.location.y=.48+local[1];part.rotation_euler.z=angle;_pv_key(part,frame)
                if s['kind']=='prop' and scene_prop_key(s.get('label'))=='car':
                    delta=[a-b for a,b in zip(sample['position'],rig.get('previousWheelPosition',sample['position']))]
                    forward=_scene_rotate_xy([0,1,0],sample['yaw']);sign=1 if sum(a*b for a,b in zip(delta,forward))>=0 else -1
                    rig['wheelTravel']=rig.get('wheelTravel',0)+sign*_scene_math.sqrt(sum(v*v for v in delta))
                    rig['previousWheelPosition']=sample['position'][:]
                    distance=rig['wheelTravel'];radius=max(.001,.14*s['size'][2])
                    for i in range(2,6):
                        wheel=parts.get('part_'+str(i))
                        if wheel:wheel.rotation_euler.x=distance/radius;_pv_key(wheel,frame)
                for name, part in parts.items():
                    if 'front' in name or 'back' in name or 'wing' in name:
                        phase = (0 if name.startswith('L') else _scene_math.pi) + (0 if 'front' in name else _scene_math.pi)
                        part.rotation_euler.x = .5 * _scene_math.sin(sample['seconds'] * 10 + phase) if gait else 0
                        _pv_key(part, frame)
                if 'tail' in parts:
                    active=any(v['kind']=='tail_wag' and v['subject']==s['id'] and v['start']<=t<v['end'] for v in plan.get('executionLinks',{}).get('requirements',[]))
                    parts['tail'].rotation_euler.z=.3*_scene_math.sin(t*8) if active else 0;_pv_key(parts['tail'],frame)
                if s['kind'] in ('quadruped','bird') and sample['action'] not in ('jump','fly','fall'):
                    bpy.context.view_layer.update()
                    bottom=min((part.matrix_world @ Vector(c)).z for part in parts.values() for c in part.bound_box)
                    root.location.z+=max(0.,sample['position'][2]-bottom)
                _pv_key(root, frame)
        if grip_targets:
            bpy.context.view_layer.update()
            hands = {key:list(rig['parts']['R_Hand'].matrix_world.translation) for key,rig in rigs.items() if 'R_Hand' in rig['parts']}
            hands.update({(key,side):list(rig['parts'][part].matrix_world.translation) for key,rig in rigs.items()
                          for side,part in [('left','L_Hand'),('right','R_Hand')] if part in rig['parts']})
            # Evaluate acquisition against the current donor hand, not the
            # previous root-relative attachment pose before this frame's gesture.
            for prop,link in grips.items():
                root=rigs[prop]['root'];points=_scene_bounds([root],scene,'full')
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
            next_grips = update_prop_grips(plan,live,grips,hands,contacts,t)
            for ident in set(grips) | set(next_grips):
                before, after = sorted(grips.get(ident,{}).get('holders',{})), sorted(next_grips.get(ident,{}).get('holders',{}))
                if before != after:
                    grip_history.append({'frame':frame,'time':t,'prop':ident,'before':before,'after':after,'evidence':'measured_hand_contact'})
                if before and not after:
                    root=rigs[ident]['root']
                    owner=before[0];side=grips[ident]['holders'][owner].get('hand','right')
                    release=next((x for x in plan['tracks'] if x.get('target')==ident and x.get('releaseTarget')
                        and x.get('ownership')=='release' and abs(x['end']-t)<=1/24),None)
                    if release and (owner,side) in hands and ident in contacts:
                        root.location+=Vector(hands[(owner,side)])-Vector(contacts[ident])
                        _pv_key(root,frame)
                    released_props.setdefault(ident, {'position':list(root.location), 'yaw':live[ident]['yaw'], 'time':t})
                if after:
                    released_props.pop(ident,None)
            grips = next_grips
            for prop,link in grips.items():
                root=rigs[prop]['root'];points=_scene_bounds([root],scene,'full')
                center=Vector(tuple((min(p[i] for p in points)+max(p[i] for p in points))/2 for i in range(3)))
                goals=[rigs[owner]['parts']['L_Hand' if grip.get('hand')=='left' else 'R_Hand'].matrix_world.translation+Vector(link.get('contactOffset',[0,0,0])) for owner,grip in link['holders'].items()]
                if goals:
                    root.location+=sum(goals,Vector((0,0,0)))/len(goals)-center;_pv_key(root,frame)
                    for owner,grip in link['holders'].items():
                        grip['offset']=_scene_rotate_xy(list(root.location-Vector(samples[owner]['position'])),-samples[owner]['yaw'])
            bpy.context.view_layer.update()
            for s in plan['subjects']:
                if s['kind']=='prop' and s['id'] in grip_targets:
                    rigs[s['id']].setdefault('attachmentSamples',{})[frame] = sorted(grips.get(s['id'],{}).get('holders',{}))
                    rigs[s['id']].setdefault('attachmentHands',{})[frame] = {
                        actor:grip.get('hand','right') for actor,grip in grips.get(s['id'],{}).get('holders',{}).items()}
                    rigs[s['id']].setdefault('attachmentContactOffsets',{})[frame]=list(grips.get(s['id'],{}).get('contactOffset',[0,0,0]))
    for rig in rigs.values():
        _pv_linear([rig['root'], *rig['parts'].values()])
    scene.frame_set(1)
    motion_start = world_positions()
    scene.frame_set(scene.frame_end)
    motion_end = world_positions()
    _built_at=_phase_clock.perf_counter()
    samples = _scene_build_camera(scene, rigs, plan)
    _camera_at=_phase_clock.perf_counter()
    facing_diagnostics = []
    facing_tracks = [t for t in plan['tracks'] if t.get('faceCamera') and t.get('action') == 'turn' and t.get('bodyPart')!='head']
    if facing_tracks:
        from mathutils import Vector
        from bpy_extras.object_utils import world_to_camera_view
        updated_projection = []
        for frame in range(scene.frame_start, scene.frame_end + 1):
            scene.frame_set(frame)
            bpy.context.view_layer.update()
            time = (frame - 1) / 24
            held_actors = {actor for rig in rigs.values() for actor in rig.get('attachmentSamples',{}).get(frame,[])}
            hands_before = {(actor,side):list(rigs[actor]['parts'][part].matrix_world.translation)
                for actor in held_actors for side,part in [('left','L_Hand'),('right','R_Hand')]}
            yaw_before = {actor:rigs[actor]['root'].rotation_euler.z for actor in held_actors}
            centers_before={}
            facing_head_yaws={}
            for ident,rig in rigs.items():
                if rig.get('attachmentSamples',{}).get(frame):
                    bounds=_scene_bounds([rig['root']],scene,'full')
                    centers_before[ident]=[(min(p[i] for p in bounds)+max(p[i] for p in bounds))/2 for i in range(3)]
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
                state=sample_track(plan,track['subject'],time)
                head_yaw=camera_facing_head_yaw(plan,track['subject'],time,state.get('headYaw',0),weight)
                facing_head_yaws[track['subject']]=head_yaw
                state['headYaw']=head_yaw
                _scene_apply_head(rigs[track['subject']]['parts'],state,human_pose(state)['crouch'],frame)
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
                _scene_apply_human(rigs[actor],state,frame,None)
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
                    _scene_apply_human(rigs[ident], sample, frame, scene.camera.matrix_world.translation.copy())
        for ident in camera_targets:
            _pv_linear([rigs[ident]['root'], *rigs[ident]['parts'].values()])
    _actions_at=_phase_clock.perf_counter()
    visibility = previs_validate_visibility({})
    visibility, visibility_fallback = _scene_secondary_visibility(scene, rigs, plan, visibility)
    screen_composition = _scene_capture_composition(scene, rigs, plan)
    environment_validation=validate_environment_execution(plan,screen_composition['samples'])
    continuity_validation=validate_execution_continuity(plan,screen_composition['samples'])
    _measured_at=_phase_clock.perf_counter()
    scene.frame_set(1)
    final_positions = world_positions()
    object_positions = {key: {'rootName': rig['root'].name, 'created': created_positions[key],
                              'afterMotionApplied': motion_start[key], 'motionEnd': motion_end[key],
                              'final': final_positions[key], 'sampleFrame': 1, 'motionEndFrame': scene.frame_end}
                        for key, rig in rigs.items()}
    # Exposed to the existing spatial manifest writer and downstream asset matching.
    globals()['subjects'] = [r['root'] for r in rigs.values()]
    scene['declarative_scene_version'] = 1
    projection = json.loads(scene.camera.get('previs_projection_warnings', '[]'))
    quality = camera_quality(samples, projection)
    return {'subjectCount': len(rigs), 'declarativeValidation': {
        'passed': bool(visibility.get('passed', True)) and quality['status'] == 'matched' and screen_composition['contactValidation']['passed'] and environment_validation['passed'] and continuity_validation['passed'],
        'continuity':continuity_validation,
        'environment':environment_validation,
        'contacts':screen_composition['contactValidation'],
        'visibility': visibility, 'camera': {'passed': quality['status'] == 'matched', 'issues': quality['issues']},
        'framingChecked': True, 'frames': len(samples)},
        'serverCorrection': {'objectPositions': object_positions, 'cameraQuality': quality, 'cameraMotionWarnings': json.loads(scene.camera['previs_motion_warnings']),
                             'phaseTiming':{'scene_construction':_built_at-_phase_start,'camera_calculation':_camera_at-_built_at,
                                'post_camera_actions':_actions_at-_camera_at,'execution_measurement':_measured_at-_actions_at},
                             'screenComposition': screen_composition,
                             'secondaryVisibility': visibility_fallback,
                             'facingDiagnostics': facing_diagnostics,
                             'pointingDiagnostics': {key:rig.get('pointingDiagnostics', []) for key,rig in rigs.items() if rig.get('pointingDiagnostics')},
                             'cameraSamples': samples,
                             'cameraDirection':json.loads(scene.camera.get('previs_direction_diagnostics','[]')),
                             'propGripDiagnostics': grip_history,
                             'projectionWarnings': json.loads(scene.camera.get('previs_projection_warnings', '[]'))},
        'sceneIntervals': [{'start': s['start'], 'end': s['end']} for s in plan['scenes']]}


def _scene_surface_intersects(scene,first,second):
    """Actual mesh surface intersections; containment is deliberately not inferred."""
    import bpy
    from mathutils.bvhtree import BVHTree
    def tree(rig):
        vertices=[];polygons=[];graph=bpy.context.evaluated_depsgraph_get()
        for obj in rig['parts'].values():
            if obj.type!='MESH' or obj.hide_render:continue
            evaluated=obj.evaluated_get(graph);mesh=evaluated.to_mesh();offset=len(vertices)
            vertices.extend(evaluated.matrix_world @ v.co for v in mesh.vertices)
            polygons.extend(tuple(offset+i for i in p.vertices) for p in mesh.polygons)
            evaluated.to_mesh_clear()
        return BVHTree.FromPolygons(vertices,polygons) if polygons else None
    a,b=tree(first),tree(second)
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
