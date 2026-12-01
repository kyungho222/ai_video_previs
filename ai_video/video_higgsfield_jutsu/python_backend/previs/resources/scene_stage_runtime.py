"""Durable functional scene stages. Loaded into a fresh namespace per request."""


def _stage_encode(value):
    import bpy
    import math
    if value is None or type(value) in (bool, int, str):
        return value
    if type(value) is float:
        if not math.isfinite(value):
            raise ValueError('Non-finite scene stage state')
        return value
    if isinstance(value, bpy.types.Object):
        return {'$type':'object', 'name':value.name}
    if isinstance(value, dict):
        return {'$type':'dict', 'items':[[_stage_encode(k),_stage_encode(v)] for k,v in value.items()],
                'rig':value.__class__.__name__ == 'PrevisRig'}
    if isinstance(value, (list, tuple, set)):
        return {'$type':type(value).__name__, 'items':[_stage_encode(v) for v in value]}
    if value.__class__.__module__ == 'mathutils':
        name = value.__class__.__name__
        if name in ('Vector','Euler','Quaternion','Matrix','Color'):
            data = [list(v) for v in value] if name == 'Matrix' else list(value)
            return {'$type':name, 'items':data, 'order':getattr(value,'order',None)}
    raise TypeError('Unsupported scene stage state type: ' + value.__class__.__name__)


def _stage_decode(value, namespace):
    import bpy
    if not isinstance(value, dict) or '$type' not in value:
        return value
    kind = value['$type']
    if kind == 'object':
        obj = bpy.data.objects.get(value['name'])
        if obj is None:
            raise ValueError('Scene stage object missing: ' + value['name'])
        return obj
    if kind == 'dict':
        data = {_stage_decode(k,namespace):_stage_decode(v,namespace) for k,v in value['items']}
        return namespace['PrevisRig'](data) if value.get('rig') and 'PrevisRig' in namespace else data
    if kind in ('list','tuple','set'):
        data = [_stage_decode(v,namespace) for v in value['items']]
        return tuple(data) if kind == 'tuple' else set(data) if kind == 'set' else data
    if kind in ('Vector','Euler','Quaternion','Matrix','Color'):
        import mathutils
        factory = getattr(mathutils, kind)
        return factory(value['items'], value['order']) if kind == 'Euler' else factory(value['items'])
    raise ValueError('Unknown scene stage state tag')


def _stage_snapshot(scene):
    """Pose/keyframe backup for failed motion/camera/validation stages only."""
    import bpy
    rows = []
    for obj in list(scene.objects):
        action = obj.animation_data.action if obj.animation_data else None
        rows.append({'object':obj, 'matrix':obj.matrix_basis.copy(), 'hidden':obj.hide_render,
                     'action':action.copy() if action else None})
    return {'objects':rows, 'names':{r['object'].name for r in rows}, 'camera':scene.camera,
            'frame':scene.frame_current,
            'markers':[(m.name,m.frame,m.camera) for m in scene.timeline_markers]}


def _stage_restore(scene, snapshot):
    import bpy
    for obj in list(scene.objects):
        if obj.name not in snapshot['names']:
            bpy.data.objects.remove(obj, do_unlink=True)
    for row in snapshot['objects']:
        obj = row['object']
        if bpy.data.objects.get(obj.name) is not obj:
            raise ValueError('Cannot safely restore deleted scene object')
        if row['action']:
            obj.animation_data_create()
            obj.animation_data.action = row['action']
        elif obj.animation_data:
            obj.animation_data_clear()
        obj.matrix_basis = row['matrix']
        obj.hide_render = row['hidden']
    scene.camera = snapshot['camera']
    for marker in list(scene.timeline_markers):
        scene.timeline_markers.remove(marker)
    for name, frame, camera in snapshot['markers']:
        marker = scene.timeline_markers.new(name, frame=frame)
        marker.camera = camera
    scene.frame_set(snapshot['frame'])
    bpy.context.view_layer.update()


def _stage_discard_snapshot(snapshot):
    import bpy
    for row in snapshot['objects']:
        action = row['action']
        if action and action.users == 0:
            bpy.data.actions.remove(action)


def run_previs_stage(manifest, phase, index):
    import bpy
    import hashlib
    import json
    prefix = manifest['prefix']
    name = prefix + '_S' + str(index)
    committed = bpy.data.texts.get(name)
    if committed:
        cached = json.loads(committed.as_string())
        if cached.get('fingerprint') != manifest['fingerprint'] or cached.get('completed') != index:
            raise ValueError('Invalid committed scene stage receipt')
        return cached['result']
    block = bpy.data.texts.get(prefix + '_S' + str(index - 1)) if index else None
    state = json.loads(block.as_string()) if block else {'completed':-1, 'fingerprint':manifest['fingerprint']}
    if state['fingerprint'] != manifest['fingerprint']:
        raise ValueError('Scene stage fingerprint mismatch')
    if index < state['completed']:
        return {'executionStage':{'phase':phase, 'index':index, 'status':'already_completed'}}
    if index == state['completed']:
        return state['result']
    if index != state['completed'] + 1:
        raise ValueError('Scene stage dependency is incomplete')

    def read(ref):
        text = bpy.data.texts.get(ref['name'])
        if text is None:
            raise ValueError('Missing installed dependency: ' + ref['name'])
        source = text.as_string()
        if hashlib.sha256(source.encode('utf-8')).hexdigest() != ref['sha256']:
            raise ValueError('Installed dependency checksum mismatch: ' + ref['name'])
        return source

    namespace = {'__builtins__':__builtins__}
    # Execute complete definitions together so assignment aliases retain module order.
    library = '\n'.join(read(ref) for ref in manifest['libraries'])
    exec(compile(library, '<installed-scene-library>', 'exec'), namespace, namespace)
    data = json.loads(''.join(read(ref) for ref in manifest['data']))
    namespace.update(plan=data['plan'], duration=data['duration'], aspect=data['aspect'])
    namespace.update({key:_stage_decode(value,namespace) for key,value in state.get('context',{}).items()})
    scene = bpy.context.scene
    snapshot = _stage_snapshot(scene) if phase != 'objects' else None
    try:
        exec(compile(read(manifest['phases'][phase]), '<scene-stage-'+phase+'>', 'exec'), namespace, namespace)
        result = namespace['pack_scene_result'](namespace['_phase_result']) if phase == 'validation' else {
            'executionStage':{'phase':phase,'index':index,'status':'completed',
                              'objectCount':len(namespace.get('rigs',{}))}}
        context = {key:_stage_encode(namespace[key]) for key in manifest['stateKeys'] if key in namespace}
        saved = json.dumps({'completed':index, 'fingerprint':manifest['fingerprint'],
                            'context':context, 'result':result}, ensure_ascii=False, allow_nan=False)
        target = bpy.data.texts.new(name)
        target.use_fake_user = True
        target.write(saved)
    except Exception as error:
        partial = bpy.data.texts.get(name)
        if partial:
            bpy.data.texts.remove(partial)
        safe = False
        try:
            if snapshot:
                _stage_restore(scene, snapshot)
            elif phase == 'objects':
                # A dedicated project's initial build is deterministic and starts
                # by deleting the incomplete scene; do not replay later phases.
                bpy.ops.object.select_all(action='SELECT')
                bpy.ops.object.delete(use_global=False)
            safe = True
        except Exception:
            safe = False
        return {'executionStage':{'phase':phase,'index':index,'status':'failed','retrySafe':safe,
                                 'errorType':type(error).__name__,'message':str(error)[:1500]}}
    finally:
        if snapshot:
            _stage_discard_snapshot(snapshot)
    return result
