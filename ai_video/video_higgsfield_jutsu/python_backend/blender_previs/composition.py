"""Shared Blender shot measurement and bounded lens correction."""

COMPOSITION_RUNTIME = """import bpy
import json
from bpy_extras.object_utils import world_to_camera_view
from mathutils import Vector

scene = bpy.context.scene
camera = scene.camera
issues = {}

def record_issue(kind, subject, shot, frame):
    issues.setdefault((kind, subject, shot.name), {
        'kind': kind, 'object': subject, 'camera': shot.name, 'frame': frame,
    })

def intersects_frame(target, shot):
    meshes = [obj for obj in (target, *target.children_recursive)
              if obj.type == 'MESH' and not obj.hide_render]
    for mesh in meshes:
        points = [world_to_camera_view(scene, shot, mesh.matrix_world @ Vector(corner))
                  for corner in mesh.bound_box]
        if (max(p.z for p in points) >= shot.data.clip_start and min(p.z for p in points) <= shot.data.clip_end
                and min(p.x for p in points) <= 1 and max(p.x for p in points) >= 0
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


INSPECT = COMPOSITION_RUNTIME + """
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
heads = []
for root in scene.objects:
    if not root.get('previs_shared_geometry'):
        continue
    head_parts, nose_parts = focus_parts(root, 'Head'), focus_parts(root, 'Nose')
    if len(head_parts) == 1 and len(nose_parts) == 1 and head_parts[0].type == 'MESH':
        head = head_parts[0]
        heads.append((head, nose_parts[0], 1.5 * max(Vector(corner).length for corner in head.bound_box)))
original_frame = scene.frame_current
for index, start in enumerate(starts):
    shot = cuts[start]
    if shot is None:
        continue
    targets = shot_targets(shot, start)
    for frame in shot_frames(index):
        scene.frame_set(frame)
        for target in targets:
            if not intersects_frame(target, shot):
                record_issue('focus_out_of_frame', target.name, shot, frame)
        for head, nose, face_radius in heads:
            if nose and (head.matrix_world.inverted_safe() @ nose.matrix_world.translation).length > face_radius:
                record_issue('face_cue_detached', head.name, shot, frame)
scene.frame_set(original_frame)
scene.camera = camera
result['compositionIssues'] = list(issues.values())[:12]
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
