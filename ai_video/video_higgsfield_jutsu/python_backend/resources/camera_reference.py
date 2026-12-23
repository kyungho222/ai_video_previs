"""Render camera and layout with position markers and static surroundings."""


def _camera_reference_animated(obj):
    """Baked transform keys with constant values describe static geometry."""
    if any(not constraint.mute for constraint in obj.constraints):
        return True
    animation = obj.animation_data
    if animation is None:
        return False
    if animation.drivers or any(not track.mute for track in animation.nla_tracks):
        return True
    for curve in _jutsu_action_curves(animation.action):
        if curve.mute:
            continue
        if curve.modifiers or curve.sampled_points:
            return True
        keys = curve.keyframe_points
        if not keys:
            continue
        value = keys[0].co[1]
        for index, key in enumerate(keys):
            if abs(key.co[1] - value) > 1e-5:
                return True
            if index + 1 < len(keys) and key.interpolation == "BEZIER":
                if (abs(key.handle_right[1] - value) > 1e-5
                        or abs(keys[index + 1].handle_left[1] - value) > 1e-5):
                    return True
    return False


def _camera_staging_empty_views(scene, candidates):
    """Find renderable scenery in sampled camera views after removing actor geometry."""
    import bpy
    from bpy_extras.object_utils import world_to_camera_view
    from mathutils import Vector

    step = max(1, round(scene.render.fps / scene.render.fps_base / 2))
    frames = set(range(scene.frame_start, scene.frame_end + 1, step))
    frames.add(scene.frame_end)
    frames.update(marker.frame for marker in scene.timeline_markers
                  if scene.frame_start <= marker.frame <= scene.frame_end)
    frames.update(frame - 1 for frame in list(frames) if frame > scene.frame_start and
                  any(marker.frame == frame and marker.camera for marker in scene.timeline_markers))
    for frame in sorted(frames):
        scene.frame_set(frame)
        graph = bpy.context.evaluated_depsgraph_get()
        camera = scene.camera.evaluated_get(graph)
        for obj in candidates:
            evaluated = obj.evaluated_get(graph)
            if evaluated.hide_render:
                continue
            corners = [evaluated.matrix_world @ Vector(corner) for corner in evaluated.bound_box]
            extent = [max(point[i] for point in corners) - min(point[i] for point in corners)
                      for i in range(3)]
            if max(extent) <= 0:
                continue
            projected = [world_to_camera_view(scene, camera, point) for point in corners]
            if (max(point.z for point in projected) <= camera.data.clip_start or
                    min(point.z for point in projected) >= camera.data.clip_end):
                continue
            near = [point for point in projected if point.z > camera.data.clip_start]
            if not near:
                continue
            x0, x1 = min(point.x for point in near), max(point.x for point in near)
            y0, y1 = min(point.y for point in near), max(point.y for point in near)
            width = min(1, x1) - max(0, x0)
            height = min(1, y1) - max(0, y0)
            # A uniform floor filling the frame offers no apparent position cue.
            if extent[2] < 0.05 * max(extent) and width >= 0.98 and height >= 0.98:
                continue
            if width >= 0.01 and height >= 0.01:
                break
        else:
            yield camera


def render_camera_staging_reference(excluded_object_ids=(), hide_actor_markers=False, *, oriented_proxy=False,
                                    contact_objects=()):
    import bpy
    import hashlib
    import json
    import re
    from mathutils import Vector

    scene = bpy.context.scene
    if scene.camera is None:
        raise RuntimeError("Camera reference requires an existing scene camera")
    original_objects = list(scene.objects)
    excluded_ids = set(excluded_object_ids)
    excluded_objects = set()
    for obj in original_objects:
        if obj.get("previs_entity_id", obj.name) in excluded_ids:
            excluded_objects.update((obj, *obj.children_recursive))
    roots = [obj for obj in original_objects if obj not in excluded_objects
             and (obj.get("previs_character") or obj.get("previs_motion_version"))]
    old_frame = scene.frame_current
    old_active = bpy.context.view_layer.objects.active
    selected = [obj for obj in original_objects if obj.select_get()]
    created, meshes, materials = [], [], []
    hidden = {obj: obj.hide_render for obj in original_objects}
    settings = []

    def change(owner, name, value):
        settings.append((owner, name, getattr(owner, name)))
        setattr(owner, name, value)

    def geometry_bounds(objects, graph):
        points = [obj.evaluated_get(graph).matrix_world @ Vector(corner)
                  for obj in objects if obj.type == "MESH"
                  for corner in obj.evaluated_get(graph).bound_box]
        if not points:
            raise RuntimeError("Character reference has no mesh bounds")
        return (Vector(tuple(min(point[i] for point in points) for i in range(3))),
                Vector(tuple(max(point[i] for point in points) for i in range(3))))

    def marker(name, scale, material, *, flat=False):
        if flat:
            bpy.ops.mesh.primitive_circle_add(vertices=24, radius=1, fill_type="NGON")
        else:
            bpy.ops.mesh.primitive_uv_sphere_add(segments=12, ring_count=8, radius=1)
        obj = bpy.context.object
        created.append(obj)
        meshes.append(obj.data)
        obj.name = name
        obj.scale = scale
        obj.data.materials.append(material)
        return obj

    try:
        scene.frame_set(scene.frame_start)
        graph = bpy.context.evaluated_depsgraph_get()
        characters = []
        character_members = set()
        for root in roots:
            members = [root, *root.children_recursive]
            character_members.update(members)
            if not any(obj.type == "MESH" for obj in members):
                continue
            minimum, maximum = geometry_bounds(members, graph)
            height = max(0.2, maximum.z - minimum.z)
            tagged = bpy.data.objects.get(root.get("previs_body_anchor", ""))
            anchors = [obj for obj in members if obj.type == "MESH" and
                       re.search(r"pelvis|hips|shorts|torso|chest|body", obj.name, re.I)]
            anchor = tagged if tagged in members else next(
                (obj for obj in anchors if re.search(r"pelvis|hips|shorts", obj.name, re.I)),
                anchors[0] if anchors else None,
            )
            initial = root.evaluated_get(graph).matrix_world.translation.copy()
            center = (minimum + maximum) / 2
            material = bpy.data.materials.new("CameraStaging_Material")
            materials.append(material)
            source_material = anchor.active_material if anchor else None
            material.diffuse_color = (source_material.diffuse_color
                                      if source_material else (0.45, 0.55, 0.65, 1))
            if hide_actor_markers:
                material.diffuse_color = (0.16, 0.16, 0.16, 1)
                body = marker("CameraStaging_ContactShadow", (0.19 * height, 0.12 * height, 1), material,
                              flat=True)
                head = None
            else:
                body = marker("CameraStaging_Body", (0.14 * height, 0.11 * height, 0.44 * height), material)
                head = marker("CameraStaging_Head", (0.10 * height,) * 3, material)
            oriented = []
            if oriented_proxy:
                parts = {obj.name.rsplit("_", 1)[-1].lower(): obj for obj in members if obj.type == "MESH"}
                head_part = parts.get("head")
                torso_part = parts.get("torso") or anchor
                if torso_part is None or head_part is None:
                    raise RuntimeError("Oriented camera proxy requires evaluated torso and head anchors")
                direction_material = bpy.data.materials.new("CameraStaging_Direction")
                direction_material.diffuse_color = (.82, .67, .27, 1)
                materials.append(direction_material)
                oriented = [(body, torso_part, (0, 0, 0)), (head, head_part, (0, 0, 0))]
                for name, part, offset in (
                    ("Chest", torso_part, (0, .12 * height, 0)),
                    ("Face", head_part, (0, .10 * height, 0)),
                ):
                    oriented.append((marker("CameraStaging_" + name, (.035 * height,) * 3, direction_material),
                                     part, offset))
                for hand in ("L_Hand", "R_Hand"):
                    part = next((obj for obj in members if obj.name.endswith("_" + hand)), None)
                    if part is not None:
                        oriented.append((marker("CameraStaging_" + hand, (.035 * height,) * 3, material),
                                         part, (0, 0, 0)))
                body.scale.z = .21 * height
            characters.append({"root": root, "members": members, "initial": initial,
                               "center": center, "floor": minimum.z, "height": height,
                               "body": body, "head": head, "oriented": oriented})
        if oriented_proxy and not characters:
            raise RuntimeError("Oriented camera reference requires at least one rendered character")
        contact_ids = set(contact_objects)
        retained_props = {member for obj in original_objects if obj.get("previs_entity_id") in contact_ids
                          for member in (obj, *obj.children_recursive)}
        moving = {obj for obj in original_objects if obj not in character_members and obj not in retained_props
                  and obj is not scene.camera and _camera_reference_animated(obj)}
        excluded = character_members | excluded_objects
        for obj in original_objects:
            if obj in character_members:
                continue
            if obj.type not in {"MESH", "CURVE", "FONT", "META", "SURFACE"}:
                continue
            parent = obj
            while parent is not None and parent is not scene.camera:
                if parent in moving or parent in character_members:
                    excluded.add(obj)
                    break
                parent = parent.parent
        render_width, render_height = _jutsu_render_size(scene.render.resolution_x, scene.render.resolution_y)
        if hide_actor_markers:
            landmarks = [obj for obj in original_objects if obj not in excluded
                         and obj.type in {'MESH', 'CURVE', 'FONT', 'META', 'SURFACE'}]
            landmark_material = None
            for camera in _camera_staging_empty_views(scene, landmarks):
                if landmark_material is None:
                    landmark_material = bpy.data.materials.new("CameraStaging_Landmarks")
                    materials.append(landmark_material)
                    landmark_material.diffuse_color = (0.32, 0.36, 0.38, 1)
                # Ground cues stay in world space and read as contact shadows, not floating geometry.
                view = camera.data.view_frame(scene=scene)
                transform = camera.matrix_world.normalized().copy()
                clip_start, clip_end = camera.data.clip_start, camera.data.clip_end
                left, right = min(p.x for p in view), max(p.x for p in view)
                bottom, top = min(p.y for p in view), max(p.y for p in view)
                floor = min((item["floor"] for item in characters), default=transform.translation.z - 1.5)
                for u, v in ((0.22, 0.18), (0.75, 0.24), (0.54, 0.30)):
                    offset = Vector((left + u * (right - left), bottom + v * (top - bottom), view[0].z))
                    origin = transform @ Vector((offset.x, offset.y, 0)) if camera.data.type == "ORTHO" else transform.translation
                    local_direction = Vector((0, 0, -1)) if camera.data.type == "ORTHO" else offset / abs(offset.z)
                    direction = transform.to_3x3() @ local_direction
                    if abs(direction.z) < 1e-6:
                        continue
                    depth = (floor + 0.004 - origin.z) / direction.z
                    if not clip_start < depth < clip_end:
                        continue
                    factor = 1 if camera.data.type == "ORTHO" else depth / abs(offset.z)
                    # Size in the source raster before floor foreshortening.
                    radius = min(right - left, top - bottom) * factor * (1.5 / min(render_width, render_height))
                    anchor = marker("CameraStaging_Landmark", (radius * 1.5, radius, 1), landmark_material,
                                    flat=True)
                    anchor.location = origin + depth * direction
                    landmarks.append(anchor)
                bpy.context.view_layer.update()
        camera_hash = hashlib.sha256()
        for frame in range(scene.frame_start, scene.frame_end + 1):
            scene.frame_set(frame)
            graph = bpy.context.evaluated_depsgraph_get()
            camera_hash.update(json.dumps(
                [[round(float(value), 7) for value in row]
                 for row in scene.camera.evaluated_get(graph).matrix_world],
                separators=(",", ":"),
            ).encode())
            for item in characters:
                position = item["root"].evaluated_get(graph).matrix_world.translation
                delta = position - item["initial"]
                visible = any(obj.type == "MESH" and not obj.hide_render for obj in item["members"])
                if oriented_proxy:
                    for obj, part, offset in item["oriented"]:
                        matrix = part.evaluated_get(graph).matrix_world
                        rotation = matrix.to_quaternion()
                        obj.location = matrix.translation + rotation @ Vector(offset)
                        obj.rotation_mode = "QUATERNION"
                        obj.rotation_quaternion = rotation
                        obj.keyframe_insert(data_path="location", frame=frame)
                        obj.keyframe_insert(data_path="rotation_quaternion", frame=frame)
                        obj.hide_render = not visible
                        obj.keyframe_insert(data_path="hide_render", frame=frame)
                    continue
                markers = ((item["body"], 0.0),) if hide_actor_markers else (
                    (item["body"], 0.44), (item["head"], 0.90))
                for obj, fraction in markers:
                    z = item["floor"] + (0.008 if hide_actor_markers else fraction * item["height"])
                    obj.location = (item["center"].x + delta.x, item["center"].y + delta.y, z)
                    obj.keyframe_insert(data_path="location", frame=frame)
                    obj.hide_render = not visible
                    obj.keyframe_insert(data_path="hide_render", frame=frame)
        for obj in excluded:
            animation = obj.animation_data
            if animation:
                actions = [animation.action]
                actions.extend(strip.action for track in animation.nla_tracks for strip in track.strips
                               if strip.type == "CLIP")
                curves = [curve for action in actions for curve in _jutsu_action_curves(action)]
                curves.extend(animation.drivers)
                for curve in curves:
                    if curve.data_path == "hide_render" and not curve.mute:
                        change(curve, "mute", True)
            obj.hide_render = True
        for obj in created:
            for curve in _jutsu_action_curves(obj.animation_data.action if obj.animation_data else None):
                for key in curve.keyframe_points:
                    key.interpolation = "LINEAR"
        change(scene.render, "engine", "BLENDER_WORKBENCH")
        change(scene.render, "resolution_percentage", 100)
        change(scene.render, "resolution_x", render_width)
        change(scene.render, "resolution_y", render_height)
        change(scene.display.shading, "color_type", "MATERIAL")
        change(scene.display.shading, "show_shadows", False)
        change(scene.display.shading, "show_cavity", False)
        settings.append((scene.render.image_settings, "file_format", scene.render.image_settings.file_format))
        change(scene.render.image_settings, "media_type", "VIDEO")
        scene.render.image_settings.file_format = "FFMPEG"
        change(scene.render.ffmpeg, "format", "MPEG4")
        change(scene.render.ffmpeg, "codec", "H264")
        target = _jutsu_artifact_file(name="camera-staging.mp4", media_type="video/mp4")
        change(scene.render, "filepath", str(target.path))
        bpy.ops.render.render(animation=True)
        target.publish()
        return {"name": "camera-staging.mp4", "mediaType": "video/mp4",
                "referenceKind": "camera_staging", "characters": len(roots),
                "actorMarkers": ("oriented_proxy" if oriented_proxy else
                                 "floor_contact" if hide_actor_markers else "low_poly_head_and_torso"),
                "generatedLandmarks": sum(obj.name.startswith("CameraStaging_Landmark") for obj in created),
                "syntheticLandmarkShape": "floor_contact" if hide_actor_markers else None,
                "cameraMatrixSha256": camera_hash.hexdigest(),
                "trajectorySources": ["actor_root_xy"] * len(characters),
                "fps": scene.render.fps / scene.render.fps_base,
                "frames": scene.frame_end - scene.frame_start + 1}
    finally:
        for owner, name, value in reversed(settings):
            setattr(owner, name, value)
        for obj, value in hidden.items():
            obj.hide_render = value
        for obj in created:
            bpy.data.objects.remove(obj, do_unlink=True)
        for mesh in meshes:
            if mesh.users == 0:
                bpy.data.meshes.remove(mesh)
        for material in materials:
            if material.users == 0:
                bpy.data.materials.remove(material)
        scene.frame_set(old_frame)
        for obj in original_objects:
            obj.select_set(obj in selected)
        bpy.context.view_layer.objects.active = old_active
