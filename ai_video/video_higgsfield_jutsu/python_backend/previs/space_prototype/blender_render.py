"""Local Blender worker for a checkpointed execution contract."""

import json
import math
from pathlib import Path
import subprocess
import sys
import time
from uuid import uuid4

import bpy
from mathutils import Vector

sys.path.insert(0, str(Path(__file__).resolve().parents[5]))
from ai_video.video_higgsfield_jutsu.python_backend.integrations.cloud_python import prepare_cloud_python
from ai_video.video_higgsfield_jutsu.python_backend.previs.compiler import compile_scene
from ai_video.video_higgsfield_jutsu.python_backend.previs.space_prototype.actions import check_paths


def decorate(space, proxies, runtime, *, shared_set=False):
    if not space:
        return
    primitive = runtime["_scene_primitive"]
    left, bottom, right, top = space["bounds"]
    if not shared_set:
        from ai_video.video_higgsfield_jutsu.python_backend.previs.space_prototype.space import wall_sections
        floor = bpy.data.objects["ENV_floor"]
        floor.location = ((left + right) / 2, (bottom + top) / 2, -.1)
        floor.dimensions = (right - left, top - bottom, .2)
        for index, ((x0, y0, x1, y1), low, high) in enumerate(wall_sections(space)):
            primitive(f"Set_wall_{index}", "box", ((x0 + x1) / 2, (y0 + y1) / 2, (low + high) / 2),
                      (x1 - x0, y1 - y0, high - low), (.63, .64, .59))
    for opening in space.get("openings", []):
        start, end = opening["from"], opening["to"]
        low, high = opening["vertical"]
        center = [(a + b) / 2 for a, b in zip(start, end)]
        angle = math.atan2(end[1] - start[1], end[0] - start[0])
        name = "Set_" + opening["id"]
        color = (.29, .33, .36)
        for index, point in enumerate((start, end) if opening["kind"] == "door" else (start, center, end)):
            item = primitive(f"{name}_upright_{index}", "box", (*point, (low + high) / 2),
                             (.065, .065, high - low), color)
            item["source_evidence"] = opening["evidence"]
        for index, height in enumerate((high,) if opening["kind"] == "door" else (low, high)):
            item = primitive(f"{name}_crossbar_{index}", "box", (*center, height),
                             (math.dist(start, end), .065, .065), color)
            item.rotation_euler.z = angle
            item["source_evidence"] = opening["evidence"]
    if space["kind"] == "interior":
        item = primitive("Set_ceiling", "box", ((left + right) / 2, (bottom + top) / 2, space["height"] + .04),
                         (right - left, top - bottom, .08), (.66, .68, .65))
        item.hide_render = True  # Cutaway in the preview. Retained in the editable set.
        lamp = bpy.data.lights.new("Set_key", "AREA")
        lamp.energy, lamp.size = 550, 4
        light = bpy.data.objects.new("Set_key", lamp)
        bpy.context.collection.objects.link(light)
        light.location = ((left + right) / 2, (bottom + top) / 2, space["height"] - .2)
    for root in list(bpy.context.scene.objects):
        subject = root.get("previs_entity_id")
        if (proxy := proxies.get(subject)) not in ("shape", "upper_body", "human"):
            continue
        if proxy in ("human", "upper_body"):
            hidden = ("_Knee", "_Elbow", "_Shoulder", "_Index")
            if proxy == "upper_body":
                hidden += ("_UpperLeg", "_LowerLeg", "_Foot")
            for child in root.children:
                if child.name.startswith(subject + "_") and child.name.endswith(hidden):
                    child.hide_render = True
            continue
        # Use the evaluated torso so the diagram marker follows posture and root.
        torso = next((child for child in root.children if child.name == subject + "_Torso"), None)
        if torso is None:
            raise RuntimeError(f"No torso proxy source for {subject}.")
        color = torso.data.materials[0].diffuse_color[:3]
        for child in root.children:
            if child.type == "MESH":
                child.hide_render = True
        primitive(subject + "_Marker", "box", (0, 0, 0), (1.65, 1.8, 1.1), color, torso)


def measured_environment_inventory(scene, plan, space):
    """Match stage fixture IDs to Blender roots and check their shot-boundary transforms."""
    roots = {obj["previs_entity_id"]: obj for obj in scene.objects if obj.get("previs_entity_id")}
    planned = {obj["id"]: obj for obj in plan["subjects"] if obj["kind"] == "prop"}
    frames = sorted({scene.frame_start, scene.frame_end} | {
        min(scene.frame_end, round(shot["start"] * scene.render.fps) + scene.frame_start)
        for shot in plan["scenes"]})
    inventory = []
    for fixture in (space or {}).get("fixtures", ()):
        ident = fixture["id"]
        root = roots.get(ident)
        row = {"id": ident, "label": fixture["label"], "evidence": fixture["evidence"],
               "planned": ident in planned, "rendered": root is not None}
        if root is None:
            row["reason"] = "missing_from_blender" if row["planned"] else "missing_from_execution_plan"
        else:
            samples = []
            for frame in frames:
                scene.frame_set(frame)
                samples.append((list(root.matrix_world.translation), root.matrix_world.to_quaternion()))
            expected = [*fixture["center"], fixture.get("baseHeight", 0)]
            row.update(root=root.name, meshCount=sum(child.type == "MESH" for child in root.children_recursive),
                       position=expected, stable=all(math.dist(position, expected) <= .01
                                                     and abs(rotation.rotation_difference(samples[0][1]).angle) <= .01
                                                     for position, rotation in samples))
        inventory.append(row)
    openings = []
    for opening in (space or {}).get("openings", ()):
        prefix = f"Set_{opening['id']}_"
        meshes = sorted(obj.name for obj in scene.objects if obj.type == "MESH" and obj.name.startswith(prefix))
        openings.append({"id": opening["id"], "kind": opening["kind"], "evidence": opening["evidence"],
                         "rendered": bool(meshes), "meshes": meshes})
    return {"sampleFrames": frames, "fixtures": inventory, "openings": openings,
            "blenderPropIds": sorted(ident for ident, obj in roots.items() if obj.get("previs_kind") == "prop")}


def render(job_file):
    job = json.loads(job_file.read_text(encoding="utf-8"))
    folder = job_file.resolve().parent
    start = time.perf_counter()
    code = compile_scene(job["plan"], job["duration"], job["aspect"])
    entry = code.rindex("result=_jutsu_export_scene_diagnostics")
    code = code[:entry] + f"result=build_declarative_scene(_scene_plan,{job['duration']!r},{job['aspect']!r})\n"
    runtime = {}
    exec(prepare_cloud_python(code), runtime, runtime)
    result = runtime["result"]
    scene = bpy.context.scene
    decorate(job["space"], job["proxies"], runtime,
             shared_set="setGeometry" in job["plan"].get("spatialContext", {}))
    visits = job.get("visits", {})
    people = {root["previs_entity_id"]: root for root in scene.objects if root.get("previs_entity_id") in visits}
    for ident, root in people.items():
        intervals = visits[ident]
        for child in root.children_recursive:
            if child.type != "MESH" or child.hide_render:
                continue
            boundaries = {scene.frame_start} | {value + 1 for interval in intervals for value in interval}
            for frame in sorted(boundaries):
                if frame > scene.frame_end:
                    continue
                child.hide_render = not any(left < frame <= right for left, right in intervals)
                child.keyframe_insert(data_path="hide_render", frame=frame)
    scene.render.engine = "BLENDER_WORKBENCH"
    scene.display.shading.light = "STUDIO"
    scene.display.shading.color_type = "MATERIAL"
    scene.render.resolution_percentage = 100 if job.get("providerCapture") else 50
    scene.render.image_settings.file_format = "PNG"
    for marker in job.get("shotMarkers", ()):
        scene.timeline_markers.new(marker["name"], frame=marker["frame"])
    scene.frame_set(scene.frame_start)
    bpy.context.preferences.filepaths.save_version = 0
    bpy.ops.wm.save_as_mainfile(filepath=str(folder / "previs.blend"))
    measured = result.get("serverCorrection", {})
    actual_paths = None
    verified_actions = []
    if validation_space := job.get("validationSpace"):
        actors = {root["previs_entity_id"]: root for root in scene.objects if root.get("previs_kind") == "human"}
        positions, head_heights, headings = [], [], []
        heads = {actor: bpy.data.objects.get(actor + "_Head") for actor in actors}
        for frame in range(scene.frame_start, scene.frame_end + 1):
            scene.frame_set(frame)
            positions.append({actor: list(root.matrix_world.translation) for actor, root in actors.items()})
            head_heights.append({actor: head.matrix_world.translation.z for actor, head in heads.items() if head})
            headings.append({actor: math.degrees(root.matrix_world.to_euler().z) for actor, root in actors.items()})
        actual_paths = check_paths(validation_space, job["plan"], job["duration"], evaluated_positions=positions)
        contacts = result["declarativeValidation"].get("environment", {}).get("checks", [])
        failed_actors = {subject for _, *subjects in actual_paths["issues"] for subject in subjects}
        for decision in job.get("decisions", []):
            row = decision["selection"]
            actor, action = row["subject"], decision.get("preview", {}).get("operation", row["action"])
            if actor in failed_actors:
                continue
            first = min(len(positions) - 1, round(row["start"] * 24))
            last = min(len(positions) - 1, round(row["end"] * 24))
            if action in ("walk", "run"):
                origin, destination = positions[first][actor][:2], positions[last][actor][:2]
                matched = (math.dist(origin, destination) > .04
                           and math.dist(destination, decision["after"]["position"][:2]) < .15)
            elif action in ("sit", "lie_down"):
                matched = any(item["kind"] == "support_contact" and item.get("subject") == actor
                              and item.get("target") == row.get("target") and item["status"] == "observed"
                              and row["end"] - 1 / 24 <= item["time"] <= row["end"] + .25
                              for item in contacts)
            elif action == "stand_up":
                matched = (actor in heads and heads[actor] is not None
                           and head_heights[last][actor] - head_heights[first][actor] > .15
                           and math.dist(positions[last][actor][:2], decision["after"]["position"][:2]) < .15)
            elif action == "stop":
                matched = all(math.dist(position[actor][:2], positions[first][actor][:2]) < .08
                              for position in positions[first:last + 1])
            elif action == "turn_body":
                expected = decision["after"]["yaw"]
                matched = abs((headings[last][actor] - expected + 180) % 360 - 180) <= 12
            else:
                matched = False
            if matched:
                verified_actions.append(row["id"])
    wall_hits = set()
    for row in measured.get("screenComposition", {}).get("samples", []):
        scene.frame_set(row["frame"])
        for subject in row.get("subjects", []):
            head = bpy.data.objects.get(subject["id"] + "_Head")
            if head is None or not subject.get("headVisible"):
                continue
            origin = scene.camera.matrix_world.translation
            displacement = head.matrix_world.translation - origin
            if displacement.length <= .1:
                continue
            hits = scene.ray_cast(bpy.context.evaluated_depsgraph_get(), origin, displacement.normalized(),
                                  distance=displacement.length - .1)
            if hits[0] and hits[4].name.startswith("Set_"):
                wall_hits.add((row["shot"], subject["id"], hits[4].name))
    built = time.perf_counter()
    frames = folder / f"frames-{uuid4().hex[:10]}"
    frames.mkdir()
    try:
        step = 1 if job.get("editCapture") or job.get("providerCapture") else 2
        fps = scene.render.fps // step
        for index, frame in enumerate(range(scene.frame_start, scene.frame_end + 1, step)):
            scene.frame_set(frame)
            scene.render.filepath = str(frames / f"{index:04d}.png")
            bpy.ops.render.render(write_still=True)
        draft = folder / "previs-in-progress.mp4"
        subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-framerate", str(fps),
                        "-i", str(frames / "%04d.png"), "-c:v", "libx264", "-pix_fmt", "yuv420p",
                        "-vf", "pad=ceil(iw/2)*2:ceil(ih/2)*2", "-movflags", "+faststart", str(draft)], check=True)
        draft.replace(folder / "previs.mp4")
    finally:
        for image in frames.glob("*.png"):
            image.unlink()
        frames.rmdir()
    report = {"validation": result["declarativeValidation"], "wallOcclusions": sorted(wall_hits),
              "environmentInventory": measured_environment_inventory(scene, job["plan"], job["space"]),
              "subjects": result["subjectCount"], "buildSeconds": built - start,
              "renderSeconds": time.perf_counter() - built,
              "frameCount": len(range(scene.frame_start, scene.frame_end + 1, step)),
              "runtimeContacts": measured.get("interactionEvents", []),
              "objectPositions": measured.get("objectPositions", {}), "evaluatedPaths": actual_paths,
              "verifiedActionIds": verified_actions,
              "connectedCameraBlockedFrames": [row["frame"] for row in measured.get("cameraMotionWarnings", ())
                                               if row.get("reason") == "connected_camera_path_blocked"]}
    if job["plan"].get("spatialContext", {}).get("connectedStage"):
        from ai_video.video_higgsfield_jutsu.python_backend.scene.scene_passage import classify_frame_departures
        report["frameDepartures"] = classify_frame_departures(job["plan"], measured, job["plan"]["description"])
    (folder / "blender-metrics.json").write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")


if __name__ == "__main__":
    render(Path(sys.argv[sys.argv.index("--") + 1]))
