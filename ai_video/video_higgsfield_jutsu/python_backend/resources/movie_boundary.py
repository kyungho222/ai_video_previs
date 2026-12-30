"""Evaluate and transfer the last Blender frame between movie clips."""

def _movie_transform(obj):
    return [list(obj.location), list(obj.rotation_euler), list(obj.scale)]


def movie_boundary_frame(scene, rigs, plan, frame):
    import bpy

    scene.frame_set(frame)
    bpy.context.view_layer.update()
    subjects = {}
    for subject in plan['subjects']:
        ident = subject['id']
        rig = rigs[ident]
        state = sample_track(plan, ident, (frame - 1) / 24)
        root = rig['root']
        posture = None
        if subject['kind'] == 'human':
            posture = {'sit': 'floor_sitting' if state.get('floorSeat') else 'sitting',
                       'crouch': 'crouching', 'kneel': 'kneeling', 'lie_down': 'lying_down',
                       'lie_prone': 'prone'}.get(state.get('posture'), 'standing')
        subjects[ident] = {
            'label': subject['label'], 'kind': subject['kind'],
            'definition': subject,
            'componentGeometry': 'componentDimensions' in rig,
            'componentValue': rig.get('componentValue') if frame == scene.frame_end else None,
            'root': _movie_transform(root),
            'parts': {name: _movie_transform(part) for name, part in rig['parts'].items()},
            'posture': posture,
            'support': state.get('postureTarget') if posture == 'sitting' else None,
            'holders': rig.get('attachmentHands', {}).get(frame, {}),
        }
    camera = scene.camera
    return {'frame': frame, 'subjects': subjects,
            'camera': {'transform': _movie_transform(camera), 'lens': camera.data.lens}}


def apply_movie_opening(scene, rigs, plan, samples, opening):
    import bpy
    from mathutils import Euler, Vector

    if not opening:
        return
    first_shot_end = max(1, round(plan['scenes'][0]['end'] * 24))
    overlap = min(6, first_shot_end, scene.frame_end)
    active_props = {item for track in plan['tracks'] for item in
                    (track['subject'], track.get('target'), track.get('interactionTarget'))}
    # Read all destination transforms before writing any replacement keyframes.
    keys = []
    for frame in range(1, overlap + 1):
        scene.frame_set(frame)
        bpy.context.view_layer.update()
        weight = (frame - 1) / overlap
        for ident, previous in opening['subjects'].items():
            rig = rigs[ident]
            for part, transform in [(rig['root'], previous['root']), *(
                    (rig['parts'][name], pose) for name, pose in previous['parts'].items() if name in rig['parts'])]:
                factor = 0.0 if previous['kind'] == 'prop' and ident not in active_props and part != rig['root'] else weight
                keys.append((frame, part, transform, _movie_transform(part), factor, None))
        if camera := opening.get('camera'):
            keys.append((frame, scene.camera, camera['transform'], _movie_transform(scene.camera), weight,
                         (camera['lens'], scene.camera.data.lens)))
    for frame, obj, old, new, weight, lens in keys:
        obj.location = Vector(old[0]).lerp(Vector(new[0]), weight)
        obj.rotation_euler = Euler(old[1]).to_quaternion().slerp(Euler(new[1]).to_quaternion(), weight).to_euler(
            'XYZ', obj.rotation_euler)
        obj.scale = Vector(old[2]).lerp(Vector(new[2]), weight)
        _pv_key(obj, frame)
        if lens is not None:
            obj.data.lens = lens[0] + (lens[1] - lens[0]) * weight
            obj.data.keyframe_insert(data_path='lens', frame=frame)
    for sample in samples[:overlap] if opening.get('camera') else ():
        scene.frame_set(sample['frame'])
        camera = scene.camera
        position = camera.matrix_world.translation
        distance = max(.01, (Vector(sample['target']) - Vector(sample['position'])).length)
        target = position + camera.matrix_world.to_quaternion() @ Vector((0, 0, -distance))
        sample.update(position=list(position), target=list(target), lensMm=camera.data.lens,
                      transitioning=True, movieOpening=True)
