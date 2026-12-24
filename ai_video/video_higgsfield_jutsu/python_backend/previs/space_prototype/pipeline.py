"""Standalone staged previs. The service and production job store do not import this module."""

import argparse
from collections import Counter
import hashlib
import json
import math
from pathlib import Path
import subprocess
import time
from uuid import uuid4

from ...scene.scene_contract import CAMERA_ELEVATION, FRAMINGS, MOVEMENTS, validate_scene
from ...scene.shot_policy import inherit_view, resolve_relative_view, source_shot_constraints
from ..policy import PLAN_INSTRUCTIONS
from ...resources.scene_motion import sample_track
from .actions import ACTOR_RADIUS, MODULES, check_paths, compile_actions, motion_timing
from .direction import apply_repair, authored_direction, direction_schema, implementation, repair_request
from .space import blockers, identifier, inside, physical_set_geometry, validate_space

DIRECTORY = Path(__file__).resolve().parent
ROOT = DIRECTORY.parents[4]
PROXIES = ("shape", "upper_body", "human", "rigged")


def compact(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False, separators=(",", ":"))


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def write(path, value):
    temporary = path.with_name(f"{path.name}.{uuid4().hex}.tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
                         encoding="utf-8")
    temporary.replace(path)


def digest(value):
    return hashlib.sha256(compact(value).encode()).hexdigest()


class Checkpoints:
    def __init__(self, folder, force=None):
        self.folder = folder
        folder.mkdir(parents=True, exist_ok=True)
        sources = [*(path for path in DIRECTORY.glob("*.py") if not path.name.startswith("test_")),
                   *DIRECTORY.parents[1].joinpath("resources").glob("*.py"),
                   DIRECTORY.parent / "compiler.py",
                   DIRECTORY.parents[1] / "scene" / "scene_contract.py"]
        self.version = digest({path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in sources})
        self.force = force
        self.rebuild = False
        self.report = {}

    def stage(self, name, inputs, execute, *, artifacts=()):
        self.rebuild |= name == self.force
        path = self.folder / (name + ".json")
        fingerprint = digest([self.version, inputs])
        started = time.perf_counter()
        try:
            cached = read(path) if path.is_file() and not self.rebuild else {}
            if (cached.get("fingerprint") == fingerprint and cached.get("status") == "complete"
                    and all(file.is_file() and file.stat().st_size for file in artifacts)):
                self.report[name] = {"cached": True, "elapsedSeconds": time.perf_counter() - started}
                return cached["data"]
            data = execute()
            write(path, {"fingerprint": fingerprint, "status": "complete", "data": data})
        except Exception as error:
            write(path, {"fingerprint": fingerprint, "status": "failed", "error": str(error)})
            raise
        self.report[name] = {"cached": False, "elapsedSeconds": time.perf_counter() - started}
        return data


def layout_subjects(space, scene):
    subjects, proxies = [], {}
    for fixture in space["fixtures"]:
        subjects.append({"id": fixture["id"], "kind": "prop", "label": fixture["label"],
                         "shape": "box", "size": fixture["size"],
                         "position": [*fixture["center"], fixture.get("baseHeight", 0)],
                         "yaw": fixture.get("yaw", 0), "geometryLocked": True, "sizeMode": "dimensions",
                         "color": fixture.get("color", [.56, .42, .31]),
                         **({"propType": fixture["propType"]} if "propType" in fixture else {})})
    for row in scene["cast"]:
        ident, kind, proxy = row["id"], row.get("kind", "human"), row.get("proxy", "rigged")
        if not identifier(ident) or kind not in ("human", "prop") or proxy not in PROXIES:
            raise ValueError(f"Invalid actor or proxy: {ident}.")
        position = [*space["zones"][row["mark"]], row.get("height", 0)]
        if kind == "human" and (position[2] != 0 or not inside(position, space["bounds"], ACTOR_RADIUS)
                                or any(inside(position, rect) for rect in blockers(space, ACTOR_RADIUS))):
            raise ValueError(f"{ident} must start on clear ground.")
        subjects.append({"id": ident, "kind": kind, "label": row["label"], "shape": "box",
                         "size": row.get("size", [1, 1, 1] if kind == "human" else [.14, .14, .2]),
                         "position": position, "yaw": row.get("yaw", 0),
                         "color": row.get("color", [.22, .44, .69]),
                         **({"sizeMode": "dimensions"} if kind == "prop" else {})})
        if kind == "human":
            proxies[ident] = proxy
    return {"subjects": subjects, "proxies": proxies}


def selection_request(space, scene):
    from .connected_space import connected_space

    space = connected_space(space)
    actors = [row["id"] for row in scene["cast"] if row.get("kind", "human") == "human"]
    targets = [row["id"] for row in space["fixtures"]] + list(space["zones"]) + [
        row["id"] for row in scene["cast"]] + ["camera"]
    return {
        "instructions": ("Describe all story actions and performance at authored times. Use stable IDs and link source requirements. "
                         "Keep each action's full name and intent. If it explicitly includes a supported spatial, "
                         "pose or contact component, supply that component in blockingAction. "
                         "Use null for missing components. The server chooses preview levels. "
                         "Use marks and fixtures from the frozen space. "
                         "The server resolves paths, joints, contacts and camera geometry."),
        "input": {"story": scene["story"], "duration": scene["duration"],
                  "location": space["summary"], "marks": list(space["zones"]),
                  **({"walkableAreas": list(space["walkableAreas"])} if space.get("walkableAreas") else {}),
                  **({"rooms": list(space["roomBounds"]), "connections": [
                      {key: row[key] for key in ("id", "from", "to")} for row in space["roomConnections"]]}
                     if space.get("roomBounds") else {}),
                  "fixtures": [{key: fixture[key] for key in ("id", "label", "support") if key in fixture}
                               for fixture in space["fixtures"]],
                  "cast": [{key: actor[key] for key in ("id", "label", "mark")} for actor in scene["cast"]],
                  "voiceCues": scene.get("voiceCues", []), "requirements": scene.get("requirements", []),
                  "previewModules": MODULES, "spaceRevision": digest(space)},
        "schema": direction_schema(actors, targets, [row["id"] for row in scene.get("requirements", [])],
                                   areas=space.get("walkableAreas", ()), marks=space["zones"],
                                   approach_fixtures=[row["id"] for row in space["fixtures"] if row.get("approach")]),
        "separateRequests": {
            "spaceNeeds": {"story": scene["story"], "requirements": scene.get("requirements", []),
                           "backgroundReference": space.get("image"),
                           "instruction": "Identify surfaces, entrances, walkable areas and staging needs from the story."},
            "camera": {"spaceRevision": digest(space), "actors": actors,
                       "instruction": "Frame the confirmed action timeline. Return shot windows, framing, movement and cut choices."},
        },
    }


def timing(row, duration):
    start, end = row["start"], row["end"]
    if any(type(value) not in (int, float) or not math.isfinite(value) for value in (start, end)):
        raise ValueError("Timing must use finite seconds.")
    if not 0 <= start < end <= duration:
        raise ValueError(f"Timing outside clip: {start}–{end}.")


def camera_plan(scene, adjustments=None):
    shots = []
    previous = {"end_azimuth": 0, "elevation": 10, "framing": "medium"}
    constraints = source_shot_constraints(scene)
    headings = {row["id"]: row.get("yaw", 0) for row in scene.get("cast", ())}
    for index, shot in enumerate(scene["shots"]):
        card = shot.get("sourceCard", index if len(constraints) == len(scene["shots"]) else None)
        declared = constraints.get(card, {})
        requested_transition = "cut" if shot.get("cut") else "continuous"
        def resolve(field, value):
            if field not in declared:
                return value
            requested, quote = declared[field]
            if field == "focus":
                requested = list(requested)
            if requested != value and adjustments is not None:
                adjustments.append({"shot": index, "field": field, "designed": value,
                                    "resolved": requested, "reason": "explicit_source", "sourceQuote": quote})
            return requested

        framing = resolve("framing", shot.get("framing", previous["framing"]))
        movement = resolve("movement", shot.get("movement", "locked"))
        transition = resolve("transition", requested_transition)
        if framing not in FRAMINGS or movement not in MOVEMENTS:
            raise ValueError("Camera framing or movement is unsupported.")
        focus = resolve("focus", shot.get("focus", previous.get("focus")))
        if not isinstance(focus, list) or not focus or not all(isinstance(ident, str) for ident in focus):
            raise ValueError("A shot requires at least one registered focus.")
        azimuth, end_azimuth, elevation = inherit_view(shot.get("view"), shot.get("endView"),
                                                        shot.get("elevation"), previous)
        if not all(type(angle) in (int, float) and math.isfinite(angle)
                   and low <= angle <= high for angle, low, high in (
                       (azimuth, -720, 720), (end_azimuth, -720, 720),
                       (elevation, CAMERA_ELEVATION["minimum"], CAMERA_ELEVATION["maximum"]))):
            raise ValueError("Invalid camera angle.")
        if "relativeView" in declared and focus[0] in headings:
            view, quote = declared["relativeView"]
            planned = (azimuth, end_azimuth)
            azimuth, end_azimuth = resolve_relative_view(planned, view, headings[focus[0]])
            if (azimuth, end_azimuth) != planned and adjustments is not None:
                adjustments.append({"shot": index, "field": "view", "designed": list(planned),
                                    "resolved": [azimuth, end_azimuth], "reason": "explicit_source", "sourceQuote": quote})
        sweep = azimuth != end_azimuth
        if sweep and movement in ("locked", "pan"):
            raise ValueError("A locked or stationary pan shot cannot change its camera position around the subject.")
        allow_occlusion = shot.get("allowOcclusion", False)
        if type(allow_occlusion) is not bool:
            raise ValueError("allowOcclusion must be a boolean shot constraint.")
        policy = {"reference": "world", "view": "any", "allowOcclusion": allow_occlusion,
                  "lockAzimuth": "view" in shot or "relativeView" in declared}
        if sweep:
            policy["authoredViewPath"] = True
        camera = {"focus": list(focus), "framing": framing, "movement": movement,
                  "azimuth": azimuth, "end_azimuth": end_azimuth, "elevation": elevation,
                  "transition": transition, "directionPolicy": policy}
        shots.append({"title": shot.get("title", f"Shot {index + 1}"),
                      "description": shot.get("intent") or f"{framing} {movement} shot",
                      "start": shot["start"], "end": shot["end"], "camera": camera,
                      **({"sourceCard": card} if card is not None else {})})
        previous = camera
    return shots


def delivery(space, scene, plan, decisions, performance, *, direction=None, statuses=()):
    lines = [f"Location: {space['summary']}",
             "Keep the same architecture and fixed furnishings across shots. Extend only unseen areas."]
    rows = direction["actions"] if direction else [item["selection"] for item in decisions]
    verified = {row["actionId"] for row in statuses if row["status"] == "implemented"}
    # Numeric observations only establish blocking. Preserve any authored directing detail.
    complete = {row["id"] for row in rows if row.get("id") in verified and row.get("intentCoveredByPrevis") is True}
    def render_lines(skip):
        return [*lines, *(f"{row['start']:g}–{row['end']:g}s {row['subject']}: {row['intent']}"
                          for row in rows if row.get("id") not in skip), *performance]
    with_previs = render_lines(complete)
    lines = render_lines(set())
    if wardrobe := scene.get("wardrobe"):
        wardrobe_lines = [f"{actor} wardrobe: {description}" for actor, description in wardrobe.items()]
        lines.extend(wardrobe_lines)
        with_previs.extend(wardrobe_lines)
    cues = scene.get("voiceCues", [])
    for cue in cues:
        voice = " · ".join(str(cue[key]) for key in ("language", "voice", "delivery") if cue.get(key))
        line = f"{cue['start']:g}–{cue['end']:g}s {cue['subject']}: “{cue['text']}” {voice}".rstrip()
        lines.append(line)
        with_previs.append(line)
    rule = ("Speak only the written lines in their assigned windows. Preserve overlapping cues together and keep speech silent outside them."
            if cues else "Keep speech silent.")
    lines.append(rule)
    with_previs.append(rule)
    prompt = "\n".join(lines)
    camera = "\n".join(f"{shot['start']:g}–{shot['end']:g}s {camera['transition']}, {camera['framing']} "
                       f"{camera['movement']} on {', '.join(camera['focus'])}, "
                       f"view {camera['azimuth']:g}° to {camera['end_azimuth']:g}°, elevation {camera['elevation']:g}°."
                       for shot in plan["scenes"] for camera in (shot["camera"],))
    boundaries = scene.get("clips", [0, scene["duration"]])
    actors = [row["id"] for row in plan["subjects"] if row["kind"] == "human"]
    revision = digest(space)
    def state(time):
        states = {actor: {**sample_track(plan, actor, time), "heldProps": {}} for actor in actors}
        for item in decisions:
            row = item["selection"]
            if row["end"] <= time:
                states[row["subject"]]["heldProps"] = item["heldProps"]
        return states
    clips = [{"start": start, "end": end, "spaceRevision": revision,
              "opening": state(start), "closing": state(end),
              "voiceCueIds": [cue["id"] for cue in cues if start <= cue["start"] < end]}
             for start, end in zip(boundaries, boundaries[1:])]
    return {"withPrevis": "\n".join(with_previs) + "\nUse the MP4 for blocking and camera. Use cast assets for identity, wardrobe assets for clothing and background assets for place.",
            "withoutPrevis": prompt + "\n" + camera + "\nUse cast, wardrobe and place assets for their assigned roles.",
            "voiceCues": cues, "assetRoles": scene.get("assetRoles", {}), "clips": clips,
            "actions": rows, "implementation": list(statuses)}


def build(case, checkpoints):
    from .connected_space import connected_space

    scene = case["scenario"]
    duration = scene["duration"]
    if type(duration) not in (int, float) or not math.isfinite(duration) or not 0 < duration <= 120:
        raise ValueError("Invalid clip duration.")
    space = checkpoints.stage("02_space", case["space"], lambda: connected_space(case["space"]))
    checkpoints.stage("03_space_validation", space, lambda: validate_space(space))
    layout = checkpoints.stage("04_placement", [space, scene["cast"]], lambda: layout_subjects(space, scene))
    selections = case["selections"]
    requirements = scene.get("requirements", [])
    def select():
        known = set(layout["proxies"])
        for row in selections["actions"]:
            timing(row, duration)
            if not isinstance(row.get("intent"), str) or not row["intent"].strip():
                raise ValueError("An action selection requires its authored intent.")
            if row["subject"] not in known:
                raise ValueError(f"{row['id']}: unknown actor.")
        return authored_direction(selections, requirements, source=scene["story"])
    direction = checkpoints.stage("05_action_selection", [duration, scene["story"], selections, requirements,
                                                           space["id"], layout], select)
    camera_adjustments = []
    resolved_shots = camera_plan(scene, camera_adjustments)
    shot_context = scene.get("actionShots") or [
        {"start": shot["start"], "end": shot["end"], "focus": shot["camera"]["focus"],
         "framing": shot["camera"]["framing"]} for shot in resolved_shots
    ]
    def execute():
        data = compile_actions(space, layout["subjects"], direction["actions"], shots=shot_context)
        return {**data, "direction": direction, "timing": motion_timing(data["decisions"])}
    compiled = checkpoints.stage("06_motion", [space, layout, direction, shot_context], execute)
    base = {"description": scene["story"], "subjects": layout["subjects"], "tracks": compiled["tracks"],
            "background": space.get("background", [.18, .19, .21])}
    paths = checkpoints.stage("07_motion_validation", [space, base, duration], lambda: check_paths(space, base, duration))
    shots = checkpoints.stage("08_camera", resolved_shots, lambda: resolved_shots)
    context = {"setGeometry": physical_set_geometry(space)}
    if space.get("roomBounds"):
        context["connectedStage"] = {"rooms": space["roomBounds"], "connections": [
            {key: row[key] for key in ("id", "from", "to", "aperture", "vertical")}
            for row in space["roomConnections"]]}
    plan = {**base, "scenes": shots, "spatialContext": context}
    def review():
        validate_scene(plan, duration)
        cast = layout["proxies"]
        ids = set()
        boundaries = scene.get("clips", [0, duration])
        if (len(boundaries) < 2 or boundaries[0] != 0 or boundaries[-1] != duration
                or any(not a < b for a, b in zip(boundaries, boundaries[1:]))):
            raise ValueError("Clip boundaries must span the timeline in order.")
        crossing_cues = []
        for cue in scene.get("voiceCues", []):
            timing(cue, duration)
            if (cue.get("subject") not in cast or not isinstance(cue.get("text"), str)
                    or not cue["text"].strip() or not identifier(cue.get("id")) or cue["id"] in ids):
                raise ValueError("Invalid dialogue cue identity, actor or text.")
            ids.add(cue["id"])
            if any(cue["start"] < split < cue["end"] for split in boundaries[1:-1]):
                crossing_cues.append(cue["id"])
        statuses = implementation(direction, compiled)
        issues = [{"requirementId": key, "kind": "missing_requirement"} for key in direction["missingRequirementIds"]]
        issues.extend({"actionId": row["actionId"], "kind": "required_preview_unimplemented"}
                      for row in statuses if row["criticalBlocking"] and row["status"] == "unimplemented")
        issues.extend({**row, "kind": "action_window_too_short"}
                      for row in compiled["timing"] if row["criticalBlocking"] and row["status"] == "infeasible")
        issues.extend({"actionId": row["actionId"], "kind": "missing_translation"}
                      for row in compiled["timing"] if row["criticalBlocking"] and row["status"] == "no_translation")
        return {"motionIssues": paths["issues"], "unsupportedActions": compiled["delegated"], "designIssues": issues,
                "repairRequest": repair_request(direction, issues) if issues else None, "implementation": statuses,
                "actionTiming": compiled["timing"],
                "voiceCueCount": len(ids), "splitCrossingCues": crossing_cues}
    review_result = checkpoints.stage("09_direction_validation", [plan, duration, paths, compiled,
                                                                  scene.get("voiceCues", []), scene.get("clips")], review)
    return plan, layout, compiled, {**review_result, "cameraAdjustments": camera_adjustments}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("case", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--space", type=Path, help="Reuse a confirmed space JSON in another case.")
    parser.add_argument("--blender", type=Path)
    parser.add_argument("--compare", action="store_true")
    parser.add_argument("--gemma", action="store_true", help="Request direction for a fixed single-space case.")
    parser.add_argument("--repair-patch", type=Path, help="Apply a reviewed action-only patch from the prior direction review.")
    parser.add_argument("--from-stage", choices=("01_input", "02_space", "03_space_validation", "04_placement",
                        "05_action_selection", "06_motion", "07_motion_validation", "08_camera",
                        "09_direction_validation", "10_render", "11_delivery"))
    args = parser.parse_args()
    case = read(args.case)
    if "spaces" in case:
        if args.space or args.compare or args.repair_patch or args.from_stage or args.gemma:
            parser.error("The multi-space case owns its spaces, edit and stage checkpoints.")
        from .multi_space import run
        run(case, args.output.resolve(), blender=args.blender)
        return
    if args.space:
        case["space"] = read(args.space)
    output = args.output.resolve()
    from .connected_space import connected_space
    case["space"] = connected_space(case["space"])
    checkpoints = Checkpoints(output, args.from_stage)
    scene = case["scenario"]
    if args.repair_patch:
        approved = read(output / "05_action_selection.json")["data"]
        approved_space = read(output / "02_space.json")["data"]
        target = read(output / "09_direction_validation.json")["data"]["repairRequest"]
        current = authored_direction(case["selections"], scene.get("requirements", []), source=scene["story"])
        if not target or current != approved or case["space"] != approved_space:
            parser.error("The patch requires the original case and its matching prior direction review.")
        patch = read(args.repair_patch)
        case["selections"] = apply_repair(approved, target, patch["replacements"], patch["additions"],
                                         source=scene["story"])
        write(output / "patched-selections.json", case["selections"])
    if args.gemma:
        import asyncio
        from .live_design import design_selection

        if args.repair_patch or not case["space"].get("walkableAreas"):
            parser.error("--gemma requires a fixed spatial case with walkable areas and no repair patch.")
        validate_space(case["space"])
        packet = selection_request(case["space"], scene)
        packet["input"]["shots"] = scene["shots"]
        checkpoints.stage("01_input", [scene, case["space"], packet], lambda: packet)
        call = checkpoints.stage("01_gemma", packet, lambda: asyncio.run(design_selection(packet, ROOT)))
        case["selections"] = call["selection"]
    else:
        checkpoints.stage("01_input", [scene, case["space"]],
                          lambda: selection_request(case["space"], scene))
    plan, layout, compiled, review = build(case, checkpoints)
    if review["motionIssues"] or review["designIssues"]:
        raise SystemExit("Direction review requires attention. See 09_direction_validation.json.")
    duration, aspect = scene["duration"], scene.get("aspect", "16:9")

    def render(unified_plan, folder, space=None, proxies=None):
        folder.mkdir(parents=True, exist_ok=True)
        job = folder / "blender-input.json"
        write(job, {"plan": unified_plan, "duration": duration, "aspect": aspect,
                    "space": space, "validationSpace": case["space"], "proxies": proxies or {},
                    "providerCapture": bool(space and space.get("walkableAreas")),
                    "decisions": compiled["decisions"] if space else []})
        subprocess.run([str(args.blender.resolve()), "-b", "--factory-startup", "--python-exit-code", "1",
                        "--python", str(DIRECTORY / "blender_render.py"), "--", str(job)], cwd=ROOT, check=True)
        return read(folder / "blender-metrics.json")

    if args.compare and not args.blender:
        parser.error("--compare requires --blender.")
    report = {"direction": review}
    if args.blender:
        render_folder = output / "space"
        report["space"] = checkpoints.stage("10_render", [plan, duration, aspect, case["space"], layout["proxies"], compiled["decisions"]],
                                             lambda: render(plan, render_folder, case["space"], layout["proxies"]),
                                             artifacts=(render_folder / "previs.mp4", render_folder / "previs.blend"))
    status = implementation(compiled["direction"], compiled, report.get("space"))
    delivered = checkpoints.stage("11_delivery", [case["space"], scene, plan, compiled, status],
                                  lambda: delivery(case["space"], scene, plan, compiled["decisions"],
                                                   compiled["direction"]["performance"],
                                                   direction=compiled["direction"], statuses=status))
    report["promptCharacters"] = {key: len(delivered[key]) for key in ("withPrevis", "withoutPrevis")}
    report["selectionRequestCharacters"] = len(compact(read(output / "01_input.json")["data"]))
    if args.blender:
        evaluated = report["space"]
        report["requiredActionsPendingVerification"] = [row["actionId"] for row in status
                                                        if row["criticalBlocking"] and not row["blockingVerified"]]
        report["renderReview"] = ("review_required" if not evaluated["validation"]["passed"] or evaluated["wallOcclusions"]
                                  or evaluated["evaluatedPaths"]["issues"] or evaluated.get("connectedCameraBlockedFrames")
                                  or report["requiredActionsPendingVerification"]
                                  else "passed")
    if args.compare:
        baseline = read(args.case.with_name(case["baseline"]))
        baseline_folder = output / "baseline"
        report["baseline"] = checkpoints.stage("comparison_render", [baseline, duration, aspect, case["space"]],
                                               lambda: render(baseline, baseline_folder),
                                               artifacts=(baseline_folder / "previs.mp4", baseline_folder / "previs.blend"))
        report["baseline"]["designReferenceCharacters"] = len(PLAN_INSTRUCTIONS) + len(compact(baseline))
        report["baseline"]["pathsAgainstReferenceLayout"] = check_paths(case["space"], baseline, duration)
        report["space"]["pathsAgainstReferenceLayout"] = check_paths(case["space"], plan, duration)
        report["baseline"]["actions"] = dict(Counter(row["action"] for row in baseline["tracks"]))
    report["stages"] = checkpoints.report
    write(output / "report.json", report)
    print(output / "report.json")


if __name__ == "__main__":
    main()
