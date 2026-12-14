"""Shared Blender shot measurement and bounded lens correction."""

# Trusted postlude for scripts produced by the direct Gemma generator.
BIND_GENERATED_TARGETS = """
def _previs_bind_generated_targets():
    scene = bpy.context.scene
    rigs = [obj for obj in scene.objects if obj.type == 'ARMATURE']
    if len(rigs) != 1:
        return
    rig = rigs[0]
    by_bone = {}
    for mesh in scene.objects:
        if (mesh.type == 'MESH' and not mesh.hide_render and mesh.parent == rig
                and mesh.parent_type == 'BONE' and mesh.parent_bone and mesh.data.polygons):
            by_bone.setdefault(mesh.parent_bone, []).append(mesh.name)
    entity_ids = {obj.get('previs_entity_id') for obj in scene.objects
                  if isinstance(obj.get('previs_entity_id'), str)}

    def actual_name(name):
        matches = by_bone.get(name, ())
        if len(matches) == 1 and name not in entity_ids and scene.objects.get(name) is None:
            return matches[0]
        return name

    for shot in scene.objects:
        focus = shot.get('previs_focus_objects')
        if shot.type == 'CAMERA' and isinstance(focus, str):
            resolved = '\\n'.join(actual_name(name.strip()) for name in focus.splitlines())
            if resolved != focus:
                shot['previs_focus_objects'] = resolved

    for marker in scene.timeline_markers:
        if not marker.camera and marker.name.startswith('CHECK:MOTION|'):
            prefix, name, action = (marker.name.split('|', 2) + ['', ''])[:3]
            if name and action:
                resolved = actual_name(name)
                if resolved != name:
                    marker.name = '|'.join((prefix, resolved, action))

_previs_bind_generated_targets()
"""


# Trusted fallback for direct scripts that declare focus without calling previs_aim.
RECOVER_CAMERA_AIM = """
from bpy_extras.object_utils import world_to_camera_view

def previs_recover_camera_aim():
    scene = bpy.context.scene
    original = scene.frame_current
    try:
        scene.frame_set(scene.frame_start)
        cuts = {scene.frame_start: scene.camera}
        cuts.update({m.frame: m.camera for m in scene.timeline_markers if m.camera
                     and scene.frame_start <= m.frame <= scene.frame_end})
        starts = sorted(cuts)
        for i, start in enumerate(starts):
            end = starts[i+1]-1 if i+1 < len(starts) else scene.frame_end
            cam = cuts[start]
            if cam is None:
                raise ValueError(f"No active camera at frame {start}")
            declaration = cam.get('previs_focus_objects')
            names = []
            for line in declaration.splitlines() if isinstance(declaration, str) else ():
                names.extend([line.strip()] if scene.objects.get(line.strip()) else
                             [n.strip() for n in line.split(',') if n.strip()])
            targets = [scene.objects.get(n) for n in names]
            if not targets or any(obj is None or obj.type != 'MESH' or obj.hide_render for obj in targets):
                raise ValueError(f"Camera {cam.name} frames {start}-{end}: declare exact visible mesh names; got {names}")
            def framed(frame):
                scene.frame_set(frame)
                for obj in targets:
                    uv = world_to_camera_view(scene, cam, obj.matrix_world.translation)
                    if not (cam.data.clip_start <= uv.z <= cam.data.clip_end and 0 <= uv.x <= 1 and 0 <= uv.y <= 1):
                        return False
                return True
            frames = range(start, end+1)
            if all(framed(f) for f in frames):
                continue
            for f in frames:
                previs_aim(cam, targets, f)
            for f in frames:
                if not framed(f):
                    raise ValueError(f"Camera {cam.name} frame {f}: focus {names} still outside view; correct distance, lens or path")
    finally:
        scene.frame_set(original)

previs_recover_camera_aim()
"""


COMPOSITION_RUNTIME = """import bpy
import json
from bpy_extras.object_utils import world_to_camera_view
from mathutils import Vector

scene = bpy.context.scene
camera = scene.camera
issues = {}

def record_issue(kind, subject, shot, frame, **details):
    issues.setdefault((kind, subject, shot.name, details.get('action')), {
        'kind': kind, 'object': subject, 'camera': shot.name, 'frame': frame, **details,
    })

def intersects_frame(target, shot):
    meshes = [obj for obj in (target, *target.children_recursive)
              if obj.type == 'MESH' and not obj.hide_render]
    for mesh in meshes:
        points = [world_to_camera_view(scene, shot, mesh.matrix_world @ Vector(corner))
                  for corner in mesh.bound_box]
        # The projections of corners behind the near plane cannot establish visibility.
        visible_depth = [p for p in points if shot.data.clip_start <= p.z <= shot.data.clip_end]
        if len(visible_depth) != len(points):
            if any(0 <= p.x <= 1 and 0 <= p.y <= 1 for p in visible_depth):
                return True
            continue
        if (min(p.x for p in points) <= 1 and max(p.x for p in points) >= 0
                and min(p.y for p in points) <= 1 and max(p.y for p in points) >= 0):
            return True
    return False

def outer_entity(obj, entity_id):
    parent = obj.parent
    while parent is not None:
        if parent.get('previs_entity_id') == entity_id:
            return False
        parent = parent.parent
    return True

entities = {}
for obj in scene.objects:
    ident = obj.get('previs_entity_id')
    keys = set()
    if isinstance(ident, str) and ident and outer_entity(obj, ident):
        keys.add(ident)
    constructor_id = obj.get('previs_constructor_id')
    if obj.get('previs_shared_geometry') and isinstance(constructor_id, str) and constructor_id:
        keys.add(constructor_id)
    for key in keys:
        entities.setdefault(key, {})[obj.name] = obj

def named_focus(name):
    matches = dict(entities.get(name, {}))
    by_name = scene.objects.get(name)
    if by_name is not None:
        matches[by_name.name] = by_name
    return list(matches.values())

def belongs_to(root, obj):
    parent = obj.parent
    while parent is not None and parent != root:
        if parent.get('previs_shared_geometry'):
            return False
        parent = parent.parent
    return parent == root

def focus_parts(root, part):
    stems = (root.name.removesuffix('_Root'), root.get('previs_entity_id'), root.get('previs_constructor_id'))
    names = {stem + '_' + part for stem in stems if isinstance(stem, str)}
    return [obj for obj in root.children_recursive if not obj.get('previs_shared_geometry')
            and (obj.get('previs_part_name') == part or obj.name in names) and belongs_to(root, obj)]

def resolve_focus(targets, shot, frame):
    known = {name: named_focus(name) for name in targets}
    scoped = {objects[0].name: objects[0] for objects in known.values()
              if len(objects) == 1 and objects[0].get('previs_entity_id')}
    resolved = {}
    for name, matches in known.items():
        if len(matches) == 1:
            resolved[matches[0].name] = matches[0]
            continue
        if len(matches) > 1:
            record_issue('focus_object_ambiguous', name, shot, frame)
            continue
        owner, sep, part = name.rpartition('/')
        roots = named_focus(owner) if sep else list(scoped.values())
        if sep and len(roots) > 1:
            record_issue('focus_object_ambiguous', name, shot, frame)
            continue
        part_matches = [focus_parts(root, part) for root in roots]
        if any(len(items) > 1 for items in part_matches):
            record_issue('focus_object_ambiguous', name, shot, frame)
            continue
        parts = [obj for items in part_matches for obj in items]
        if not parts:
            record_issue('focus_object_missing', name, shot, frame)
            continue
        for obj in parts:
            resolved[obj.name] = obj
    return list(resolved.values())

cuts = {scene.frame_start: camera}
cuts.update({marker.frame: marker.camera for marker in scene.timeline_markers
             if marker.camera and scene.frame_start <= marker.frame <= scene.frame_end})
starts = sorted(cuts)

def shot_frames(index):
    start = starts[index]
    end = starts[index + 1] - 1 if index + 1 < len(starts) else scene.frame_end
    return sorted({start, (start + end) // 2, end})

def shot_targets(shot, start):
    focus = shot.get('previs_focus_objects')
    if not isinstance(focus, str):
        record_issue('shot_focus_missing', shot.name, shot, start)
        return []
    names = []
    for line in focus.splitlines():
        name = line.strip()
        if not name:
            continue
        # Exact Blender names may contain a comma. Preserve them before reading a list.
        if ',' not in name or named_focus(name):
            names.append(name)
        else:
            owner, sep, part = name.rpartition('/')
            if sep and any(focus_parts(root, part) for root in named_focus(owner)):
                names.append(name)
            else:
                names.extend(item.strip() for item in name.split(',') if item.strip())
    return resolve_focus(names, shot, start)
"""


RENDER_STATE_FACTS = """
result = {
    'frames': [scene.frame_start, scene.frame_end, scene.frame_step],
    'fps': scene.render.fps / scene.render.fps_base,
    'camera': camera.name if camera else None,
    'objects': len(scene.objects),
    'meshCount': sum(obj.type == 'MESH' for obj in scene.objects),
    'engine': scene.render.engine,
    'resolution': [scene.render.resolution_x, scene.render.resolution_y],
    'resolutionPercent': scene.render.resolution_percentage,
    'sharedProxyCount': sum(bool(obj.get('previs_shared_geometry')) for obj in scene.objects),
}
"""


INSPECT_RENDER_STATE = "import bpy\nscene = bpy.context.scene\ncamera = scene.camera\n" + RENDER_STATE_FACTS
INSPECT = COMPOSITION_RUNTIME + RENDER_STATE_FACTS + """

def character_root(obj):
    while obj is not None:
        if obj.get('previs_character'):
            return obj
        obj = obj.parent
    return None

def has_bound_mesh(rig, meshes):
    for mesh in meshes:
        child = mesh
        while child.parent is not None:
            if child.parent == rig and child.parent_type in ('BONE', 'BONE_RELATIVE'):
                return True
            child = child.parent
        for modifier in mesh.modifiers:
            if (modifier.type == 'ARMATURE' and modifier.object == rig and modifier.show_render
                    and ((modifier.use_vertex_groups and mesh.vertex_groups)
                         or modifier.use_bone_envelopes)):
                return True
    return False

def foreground_blocker(target, shot, depsgraph):
    if target.type != 'MESH' or target.hide_render or shot.data.type not in ('PERSP', 'ORTHO'):
        return None
    mesh = target.evaluated_get(depsgraph)
    corners = [mesh.matrix_world @ Vector(corner) for corner in mesh.bound_box]
    center = sum(corners, Vector((0, 0, 0))) / len(corners)
    points = [center, *(center.lerp(corner, .55) for corner in corners)]
    owner = character_root(target)
    blocker = None
    origin = shot.matrix_world.translation
    forward = shot.matrix_world.to_quaternion() @ Vector((0, 0, -1))
    for point in points:
        ray_start = origin
        if shot.data.type == 'ORTHO':
            ray_start = point - forward * (point - origin).dot(forward)
        ray = point - ray_start
        if ray.length <= shot.data.clip_start:
            return None
        direction = ray.normalized()
        hit, _, _, _, hit_obj, _ = scene.ray_cast(
            depsgraph, ray_start + direction * shot.data.clip_start, direction,
            distance=ray.length - shot.data.clip_start,
        )
        if not hit or hit_obj == target or hit_obj.hide_render or (owner and character_root(hit_obj) == owner):
            return None
        if blocker is not None and hit_obj != blocker:
            return None
        blocker = hit_obj
    return blocker

def local_mesh_bounds(mesh):
    depsgraph = bpy.context.evaluated_depsgraph_get()
    geometry = mesh.evaluated_get(depsgraph)
    root = character_root(mesh)
    matrix = geometry.matrix_world
    if root is not None and root != mesh:
        matrix = root.evaluated_get(depsgraph).matrix_world.inverted_safe() @ matrix
    return [matrix @ Vector(corner) for corner in geometry.bound_box]

def inspect_motion_markers():
    groups = {}
    for marker in scene.timeline_markers:
        if (marker.camera or not scene.frame_start <= marker.frame <= scene.frame_end
                or not marker.name.startswith('CHECK:MOTION|')):
            continue
        parts = marker.name.split('|', 2)
        if len(parts) == 3:
            groups.setdefault((parts[1], parts[2]), set()).add(marker.frame)
    for (name, action), samples in list(groups.items())[:24]:
        frame = min(samples)
        scene.frame_set(frame)
        shot = scene.camera
        if shot is None:
            continue
        mesh = scene.objects.get(name)
        if mesh is None or mesh.type != 'MESH' or mesh.hide_render:
            record_issue('motion_mesh_missing', name, shot, frame, action=action)
            continue
        if len(samples) < 2:
            record_issue('motion_samples_missing', name, shot, frame, action=action)
            continue
        initial = local_mesh_bounds(mesh)
        for later in sorted(samples - {frame}):
            scene.frame_set(later)
            if any((before - after).length > .005
                   for before, after in zip(initial, local_mesh_bounds(mesh))):
                break
        else:
            record_issue('motion_mesh_static', name, shot, frame, action=action)

heads = []
for root in scene.objects:
    if not root.get('previs_shared_geometry'):
        continue
    head_parts, nose_parts = focus_parts(root, 'Head'), focus_parts(root, 'Nose')
    if len(head_parts) == 1 and len(nose_parts) == 1 and head_parts[0].type == 'MESH':
        head = head_parts[0]
        heads.append((head, nose_parts[0], 1.5 * max(Vector(corner).length for corner in head.bound_box)))
original_frame = scene.frame_current
unusable_shots = []
for index, start in enumerate(starts):
    shot = cuts[start]
    if shot is None:
        continue
    targets = shot_targets(shot, start)
    frames = shot_frames(index)
    visible_targets = set()
    for frame in frames:
        scene.frame_set(frame)
        depsgraph = bpy.context.evaluated_depsgraph_get()
        for target in targets:
            if not intersects_frame(target, shot):
                record_issue('focus_out_of_frame', target.name, shot, frame)
            else:
                blocker = foreground_blocker(target, shot, depsgraph)
                if blocker is not None:
                    record_issue('focus_occluded', target.name, shot, frame, occluder=blocker.name)
                else:
                    visible_targets.add(target.name)
        for head, nose, face_radius in heads:
            if nose and (head.matrix_world.inverted_safe() @ nose.matrix_world.translation).length > face_radius:
                record_issue('face_cue_detached', head.name, shot, frame)
    focus = shot.get('previs_focus_objects')
    if isinstance(focus, str) and focus.strip():
        missing = [target.name for target in targets if target.name not in visible_targets]
        missing.extend(issue['object'] for issue in issues.values()
                       if issue['camera'] == shot.name and issue['frame'] == start
                       and issue['kind'] in {'focus_object_missing', 'focus_object_ambiguous'})
        if missing:
            unusable_shots.append({'camera': shot.name, 'frame': start, 'sampleFrames': frames,
                                   'targets': missing})
if camera is not None:
    for root in scene.objects:
        if not root.get('previs_character'):
            continue
        meshes = [obj for obj in (root, *root.children_recursive) if obj.type == 'MESH' and not obj.hide_render]
        for rig in (obj for obj in root.children_recursive if obj.type == 'ARMATURE'):
            if not has_bound_mesh(rig, meshes):
                record_issue('character_rig_unbound', root.name, camera, scene.frame_start, rig=rig.name)
    inspect_motion_markers()
scene.frame_set(original_frame)
scene.camera = camera
result['compositionIssues'] = list(issues.values())[:12]
result['unusableShots'] = unusable_shots
result['shotFrames'] = [shot_frames(index) for index in range(len(starts))]
result['actionFrames'] = sorted({m.frame for m in scene.timeline_markers
                                 if not m.camera and m.name.startswith('CHECK:')
                                 and scene.frame_start <= m.frame <= scene.frame_end})
result['compositionAdjustments'] = json.loads(scene.get('_previs_composition_adjustments', '[]'))
result['armReachClamps'] = json.loads(scene.get('_previs_arm_reach_clamps', '[]'))
"""

ADJUST_FRAMING = COMPOSITION_RUNTIME + """
def covers_shot(shot, targets, frames):
    for frame in frames:
        scene.frame_set(frame)
        if any(not intersects_frame(target, shot) for target in targets):
            return False
    return True

def focus_landmarks(target):
    body = [obj for label in ('Head', 'Torso') for obj in focus_parts(target, label)
            if obj.type == 'MESH' and not obj.hide_render]
    if body:
        return [obj.matrix_world.translation.copy() for obj in body]
    corners = [mesh.matrix_world @ Vector(corner)
               for mesh in (target, *target.children_recursive)
               if mesh.type == 'MESH' and not mesh.hide_render
               for corner in mesh.bound_box]
    if not corners:
        return []
    return [Vector(tuple((min(v[i] for v in corners) + max(v[i] for v in corners)) / 2
                         for i in range(3)))]

def static_reframe(shot, targets, frames, lens):
    if shot.parent is not None or shot.constraints or shot.animation_data:
        return False
    world_points = []
    for frame in frames:
        scene.frame_set(frame)
        for target in targets:
            landmarks = focus_landmarks(target)
            if not landmarks:
                return False
            world_points.extend(landmarks)
    inverse = shot.matrix_world.inverted_safe()
    points = [inverse @ point for point in world_points]
    if any(-p.z <= shot.data.clip_start or -p.z >= shot.data.clip_end for p in points):
        return False
    depth = min(-p.z for p in points)
    center = Vector(tuple((min(p[i] for p in points) + max(p[i] for p in points)) / 2
                          for i in range(2)) + (0,))
    if center.length > .55 * depth:
        return False
    position = shot.location.copy()
    basis = shot.matrix_world.to_quaternion()
    retreats = (0, .15, .30, .45, .60)
    factors = (1, .95, .90, .85, .80)
    if len(targets) > 1:
        retreats += (.75, .90, 1.10, 1.25)
        factors += (.75, .70, .65, .60, .55, .50)
    for retreat in retreats:
        shot.location = position + basis @ (center + Vector((0, 0, retreat * depth)))
        bpy.context.view_layer.update()
        for factor in factors:
            candidate = lens * factor
            if factor < 1 and candidate < 24:
                break
            shot.data.lens = candidate
            projections = [world_to_camera_view(scene, shot, point) for point in world_points]
            if (all(.08 <= p.x <= .92 and .08 <= p.y <= .92
                    and shot.data.clip_start <= p.z <= shot.data.clip_end for p in projections)
                    and covers_shot(shot, targets, frames)):
                return True
    shot.location = position
    shot.data.lens = lens
    bpy.context.view_layer.update()
    return False

original_frame = scene.frame_current
adjustments = []
for index, start in enumerate(starts):
    shot = cuts[start]
    if (shot is None or shot.data.type != 'PERSP' or shot.data.animation_data
            or shot.data.users != 1 or sum(other == shot for other in cuts.values()) != 1):
        continue
    before = len(issues)
    targets = shot_targets(shot, start)
    if not targets or len(issues) != before:
        continue
    frames = shot_frames(index)
    if covers_shot(shot, targets, frames):
        continue
    lens = shot.data.lens
    accepted = False
    for factor in (.95, .90, .85, .80):
        candidate = lens * factor
        if candidate < 24:
            break
        shot.data.lens = candidate
        if covers_shot(shot, targets, frames):
            accepted = True
            adjustments.append({'camera': shot.name, 'startFrame': start,
                                'lensBefore': lens, 'lensAfter': shot.data.lens})
            break
    if not accepted:
        shot.data.lens = lens
        if static_reframe(shot, targets, frames, lens):
            adjustments.append({'camera': shot.name, 'startFrame': start, 'method': 'static_reframe',
                                'lensBefore': lens, 'lensAfter': shot.data.lens})
scene.frame_set(original_frame)
scene.camera = camera
scene['_previs_composition_adjustments'] = json.dumps(adjustments)
"""


def action_inspection_code(base, phases):
    """Measure the existing analysis inside the same read-only scene inspection."""
    checks = [c for phase in phases for c in phase.get('actionChecks', [])]
    if not checks:
        return base
    return base + '\nchecks = ' + repr(checks) + '\n' + ACTION_INSPECTION


ACTION_INSPECTION = """
from mathutils import Vector
from bpy_extras.object_utils import world_to_camera_view

def sample_bounds(mesh):
    points = [mesh.matrix_world @ Vector(c) for c in mesh.bound_box]
    low = Vector(tuple(min(p[i] for p in points) for i in range(3)))
    high = Vector(tuple(max(p[i] for p in points) for i in range(3)))
    return low, high

def check_action(c):
    names = [c['a']] if c['kind'] == 'in_shot' else [c['a'], c['b']]
    objects = [scene.objects.get(name) for name in names]
    missing = [name for name, obj in zip(names, objects)
               if obj is None or obj.type != 'MESH' or obj.hide_render or not obj.data.polygons]
    if missing:
        return {'reason': 'missing_visible_mesh', 'objects': missing}
    start, end = c['first'], c['last']
    steps = min(8, end - start) if c['kind'] == 'stride' else min(2, end - start)
    frames = sorted({start + round((end-start)*i/max(1,steps)) for i in range(steps+1)})
    separations = []
    for f in frames:
        scene.frame_set(f)
        dg = bpy.context.evaluated_depsgraph_get()
        a = objects[0].evaluated_get(dg)
        lo, hi = sample_bounds(a)
        center = (lo + hi) / 2
        if c['kind'] == 'in_shot':
            if scene.camera is None:
                return {'reason': 'missing_camera', 'frame': f}
            cam = scene.camera
            corners = [a.matrix_world @ Vector(pt) for pt in a.bound_box]
            for pt in corners:
                uv = world_to_camera_view(scene, cam, pt)
                if not (cam.data.clip_start <= uv.z <= cam.data.clip_end and 0 <= uv.x <= 1 and 0 <= uv.y <= 1):
                    return {'reason': 'outside_camera', 'frame': f}
            # Report occlusion only when the same foreign mesh blocks all three sightlines.
            blockers = []
            forward = cam.matrix_world.to_quaternion() @ Vector((0,0,-1))
            for pt in (center, center.lerp(corners[0], .6), center.lerp(corners[6], .6)):
                origin = cam.matrix_world.translation
                if cam.data.type == 'ORTHO':
                    origin = pt - forward * (pt-origin).dot(forward)
                direction = (pt-origin).normalized()
                origin = origin + direction * cam.data.clip_start
                hit, _, _, _, obj, _ = scene.ray_cast(dg, origin, direction, distance=(pt-origin).length)
                if hit and obj.original != objects[0]:
                    blockers.append(obj.name)
            if len(blockers) == 3 and len(set(blockers)) == 1:
                return {'reason': 'mesh_occluded', 'frame': f, 'by': blockers[0]}
            continue
        b = objects[1].evaluated_get(dg)
        bl, bh = sample_bounds(b)
        dest = (bl + bh) / 2
        if c['kind'] == 'stride':
            separations.append(center-dest)
        elif c['kind'] == 'gaze':
            front = a.matrix_world.to_quaternion() @ Vector((0,-1,0))
            if front.dot((dest-center).normalized()) < 0.70:
                return {'reason': 'head_faces_away', 'frame': f}
        elif c['kind'] == 'support':
            tolerance = max(.03, min(.10, (hi-lo).length * .2))
            origin = Vector((center.x,center.y,lo.z+tolerance))
            inv = b.matrix_world.inverted_safe()
            hit, pt, normal, _ = b.ray_cast(inv @ origin, inv.to_3x3() @ Vector((0,0,-1)))
            if (not hit or abs((b.matrix_world @ pt).z-lo.z) > tolerance
                    or abs((inv.to_3x3().transposed() @ normal).normalized().z) < .55):
                return {'reason': 'no_support_surface', 'frame': f}
        elif c['kind'] == 'contact':
            gap = Vector(tuple(max(0, bl[i]-hi[i], lo[i]-bh[i]) for i in range(3))).length
            if gap > max(.025, min(.07, (hi-lo).length*.2)):
                return {'reason': 'parts_separated', 'frame': f, 'gap': round(gap,3)}
    if separations and max((x-y).length for x in separations for y in separations) < .04:
        return {'reason': 'feet_move_as_one', 'frame': start}
    return None

original_frame = scene.frame_current
result['actionIssues'] = []
try:
    for c in checks:
        issue = check_action(c)
        if issue:
            result['actionIssues'].append(dict(c, **issue))
finally:
    scene.frame_set(original_frame)
"""
