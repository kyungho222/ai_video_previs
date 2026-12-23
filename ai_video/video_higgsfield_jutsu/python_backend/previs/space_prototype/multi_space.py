"""Independent space execution, capture schedules and picture assembly."""

from collections import defaultdict
from pathlib import Path
import subprocess

from ...resources.scene_motion import sample_track
from .direction import implementation
from .edit import FPS, camera_lanes, cue_projection, edit_plan, frames, shot_timeline


def prepare_spaces(case, plan, folder):
    from .pipeline import Checkpoints, build, camera_plan, timing

    duration = plan["frames"] / FPS
    scene = case["scenario"]
    residents = defaultdict(list)
    for space_id, space in plan["spaces"].items():
        for actor in space["cast"]:
            for start, end in actor.get("residences", [actor.get("residence", [0, duration])]):
                left, right = frames(start), frames(end)
                if not 0 <= left < right <= plan["frames"]:
                    raise ValueError(f"{actor['id']}: invalid residence in {space_id}.")
                residents[actor["id"]].append((left, right, space_id))
    for actor, visits in residents.items():
        visits.sort()
        if any(right > next_left for (_, right, _), (next_left, _, _) in zip(visits, visits[1:])):
            raise ValueError(f"{actor}: overlapping residence in multiple spaces.")
    for shot in plan["shots"].values():
        for actor in set(shot.get("visible", shot["focus"])) & residents.keys():
            if not any(space == shot["space"] and left <= shot["firstFrame"] < shot["endFrame"] <= right
                       for left, right, space in residents[actor]):
                raise ValueError(f"{shot['id']}: {actor} is outside the selected space during capture.")
    voice_ids = set()
    cues = scene.get("voiceCues", [])
    speakers = {actor for actors in plan["actorsBySpace"].values() for actor in actors}
    for cue in cues:
        timing(cue, duration)
        if (cue["id"] in voice_ids or cue["subject"] not in speakers
                or not isinstance(cue.get("text"), str) or not cue["text"].strip()
                or not any(left <= frames(cue["start"]) < right for left, right, _ in residents[cue["subject"]])):
            raise ValueError("Invalid global cue ID, text or speaker residence.")
        voice_ids.add(cue["id"])
    lanes = camera_lanes(plan)
    sources, reviews = {}, {}
    for space_id, space in plan["spaces"].items():
        local_lanes = [lane for lane in lanes if lane["space"] == space_id]
        cast = space["cast"]
        visits = {actor["id"]: [[left, right] for left, right, place in residents[actor["id"]] if place == space_id]
                  for actor in cast}
        for row in space["selections"]["actions"]:
            if not any(left <= frames(row["start"]) < frames(row["end"]) <= right
                       for left, right in visits.get(row["subject"], [])):
                raise ValueError(f"{row['id']}: action outside actor residence.")
        targets = cast or space["layout"]["fixtures"]
        if not local_lanes and not targets:
            raise ValueError(f"{space_id}: space has no capture target.")
        shots = (shot_timeline(local_lanes[0], plan) if local_lanes else
                 [{"focus": [targets[0]["id"]], "start": 0, "end": duration, "framing": "wide", "movement": "locked"}])
        action_shots = [{**plan["shots"][key], "start": edit["firstFrame"] / FPS, "end": edit["endFrame"] / FPS,
                         "framing": plan["cameras"][plan["shots"][key]["camera"]]["framing"]}
                        for edit in plan["edit"] for key in edit["shots"] if plan["shots"][key]["space"] == space_id]
        local_scene = {**scene, "duration": duration, "cast": cast, "shots": shots, "clips": [0, duration],
                       "actionShots": action_shots, "voiceCues": [], "requirements": space.get("requirements", [])}
        local_case = {"scenario": local_scene, "space": space["layout"], "selections": space["selections"]}
        execution, layout, compiled, review = build(local_case, Checkpoints(folder / "spaces" / space_id))
        reviews[space_id] = {"direction": review, "authored": compiled["direction"]}
        sources[space_id] = {"execution": execution, "space": space["layout"], "proxies": layout["proxies"],
                             "visits": visits, "decisions": compiled["decisions"]}
        for lane in local_lanes:
            lane["execution"] = {**execution, "scenes": camera_plan({**local_scene, "shots": shot_timeline(lane, plan)})}
    return {"sources": sources, "reviews": reviews, "lanes": lanes, "voice": cue_projection(cues, plan),
            "residence": residents}


def state_at(source, subject, time):
    fields = sample_track(source["execution"], subject, time)
    held = next((row["heldProps"] for row in reversed(source["decisions"])
                 if row["selection"]["subject"] == subject and row["selection"]["end"] <= time), {})
    return {"position": fields["position"], "yaw": fields["yaw"], "posture": fields.get("posture") or "standing",
            "support": fields.get("postureTarget"), "heldProps": held}


def boundary_state(prepared, frame, *, outgoing=False):
    result = {}
    for subject, visits in prepared["residence"].items():
        visit = next((entry for entry in visits if
                      (entry[0] < frame <= entry[1] if outgoing else entry[0] <= frame < entry[1])), None)
        if visit is None:
            previous = [entry for entry in visits if entry[1] <= frame]
            visit = previous[-1] if previous else None
        if visit is not None:
            _, end, space = visit
            result[subject] = {"space": space, **state_at(prepared["sources"][space], subject, min(frame, end) / FPS)}
    return result


def validate_transfers(prepared):
    for actor, visits in prepared["residence"].items():
        for (_, end, old), (begin, _, new) in zip(visits, visits[1:]):
            if old == new:
                continue
            previous = state_at(prepared["sources"][old], actor, end / FPS)
            following = state_at(prepared["sources"][new], actor, begin / FPS)
            if any(previous[field] != following[field] for field in ("posture", "support", "heldProps")):
                raise ValueError(f"{actor}: transfer would lose posture, support or held props.")


def delivery(case, plan, prepared, verified=None):
    from .pipeline import digest

    locations = [{"id": key, "revision": digest(space["layout"]), "summary": space["layout"]["summary"],
                  "asset": space["layout"].get("image")} for key, space in plan["spaces"].items()]
    sounds = case["scenario"].get("audio", [])
    for row in sounds:
        if (row.get("role") not in ("music", "effects", "ambience", "voice")
                or not 0 <= row["start"] < row["end"] <= plan["frames"] / FPS):
            raise ValueError("Invalid audio layer or global audio interval.")
    picture = []
    for edit in plan["edit"]:
        selected = [plan["shots"][shot] for shot in edit["shots"]]
        picture.append({"id": edit["id"], "start": edit["firstFrame"] / FPS, "end": edit["endFrame"] / FPS,
                        "transition": edit["transition"], "overlap": edit["overlapFrames"] / FPS,
                        "shots": [{**{key: shot[key] for key in ("id", "space", "camera", "focus", "purpose")},
                                   "framing": plan["cameras"][shot["camera"]]["framing"],
                                   "movement": plan["cameras"][shot["camera"]]["movement"],
                                   "intent": shot.get("intent")} for shot in selected],
                        "opening": boundary_state(prepared, edit["firstFrame"]),
                        "closing": boundary_state(prepared, edit["endFrame"], outgoing=True)})
    context = [f"{space['id']}: {space['summary']}" for space in locations]
    blocking = []
    for row in picture:
        edit_kind = "split screen" if len(row["shots"]) > 1 else row["transition"]
        cues = [f"{shot['space']}: {', '.join(shot['focus'])} ({shot['purpose']})" for shot in row["shots"]]
        overlap = f" ({row['overlap']:g}s overlap)" if row["overlap"] else ""
        blocking.append(f"{row['start']:g}–{row['end']:g}s {edit_kind}{overlap}: " + " | ".join(cues))
    cameras = [f"{row['start']:g}–{row['end']:g}s {shot['id']} ({shot['space']}): "
               f"{shot['framing']}, camera {shot['movement']}" for row in picture for shot in row["shots"]]
    actions, motion, performance = [], [], []
    for space, review in prepared["reviews"].items():
        direction = review["authored"]
        status = implementation(direction, prepared["sources"][space],
                                {"verifiedActionIds": (verified or {}).get(space, ())})
        for row, result in zip(direction["actions"], status):
            motion.append({**row, **result, "space": space})
            guidance = f"{space} {row['start']:g}–{row['end']:g}s {row['subject']}: {row['intent']}"
            actions.append(guidance)
        performance.extend(direction["performance"])
    guided_motion = [line for line, row in zip(actions, motion)
                     if row["status"] != "implemented" or row["requirementIds"]]
    detail = [shot["intent"] for row in picture for shot in row["shots"] if shot["intent"]]
    voice = []
    for cue in prepared["voice"]:
        sound = " · ".join(str(cue[k]) for k in ("language", "voice", "delivery", "overlapGroup") if cue.get(k))
        offscreen = [f"{row['start']:g}–{row['end']:g}s" for row in cue["picturePresence"] if row["presence"] == "offscreen"]
        suffix = f" Offscreen at {', '.join(offscreen)}." if offscreen else ""
        voice.append(f"{cue['start']:g}–{cue['end']:g}s {cue['subject']}: “{cue['text']}” {sound}{suffix}".rstrip())
    sound_directions = [f"{row['start']:g}–{row['end']:g}s {row['role']}: {row['intent']}"
                        for row in sounds if row.get("intent")]
    environment = [f"{row['frame']/FPS:g}s {row['space']} environment state changes: {row['intent']}"
                   for row in plan["environment"]]
    policy = ("Keep each voice in its own cue. Honor overlapping lines and keep speech silent outside their windows."
              if voice else "Keep speech silent.")
    return {"locations": locations, "picture": picture, "actions": motion, "voiceCues": prepared["voice"], "audio": sounds,
            "environment": plan["environment"], "deferredShots": [shot["id"] for shot in plan["shots"].values()
                                                                  if shot["purpose"] == "pov"],
            "withPrevis": "\n".join([*context, *blocking, *environment, "Follow MP4 blocking, camera and edits.",
                                     *guided_motion, *performance, *detail, *voice, *sound_directions, policy]),
            "withoutPrevis": "\n".join([*context, *blocking, *environment, *cameras, *actions, *performance, *detail, *voice,
                                        *sound_directions, policy])}


def assemble_picture(plan, prepared, paths, folder, audio):
    """Select capture frames on the global clock. Audio uses independent offsets."""
    outputs = {shot["id"]: paths[lane["id"]] for lane in prepared["lanes"] for shot in lane["shots"]}
    args = ["ffmpeg", "-nostdin", "-v", "error", "-y", "-filter_complex_threads", "1"]
    filters, inputs = [], []
    dimensions = subprocess.check_output(
        ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height",
         "-of", "csv=p=0:s=x", str(next(iter(paths.values())))], text=True).strip()
    width, height = map(int, dimensions.split("x"))

    def source(shot, start, end, label):
        index = len(inputs)
        inputs.append(str(outputs[shot]))
        filters.append(f"[{index}:v]trim=start_frame={start}:end_frame={end},setpts=PTS-STARTPTS,setsar=1[{label}]")
        return label

    for index, row in enumerate(plan["edit"]):
        left, right, shots = row["firstFrame"], row["endFrame"], row["shots"]
        label = f"e{index}"
        if len(shots) == 2:
            a = source(shots[0], left, right, f"a{index}")
            b = source(shots[1], left, right, f"b{index}")
            left_width = (width // 4) * 2
            for name, side, panel in ((a, "l", left_width), (b, "r", width - left_width)):
                filters.append(f"[{name}]scale={panel}:{height}:force_original_aspect_ratio=decrease:"
                               f"force_divisible_by=2,pad={panel}:{height}:(ow-iw)/2:(oh-ih)/2[{side}{index}]")
            filters.append(f"[l{index}][r{index}]hstack=inputs=2,setsar=1[{label}]")
        elif row["overlapFrames"]:
            middle = left + row["overlapFrames"]
            old = source(plan["edit"][index - 1]["shots"][0], left, middle, f"old{index}")
            new = source(shots[0], left, middle, f"new{index}")
            rest = source(shots[0], middle, right, f"rest{index}")
            denom = max(1, row["overlapFrames"] - 1)
            filters.append(f"[{old}][{new}]blend=all_expr='A*(1-min((N-1)/{denom},1))+"
                           f"B*min((N-1)/{denom},1)'[fade{index}]")
            filters.append(f"[fade{index}][{rest}]concat=n=2:v=1:a=0[{label}]")
        else:
            source(shots[0], left, right, label)
    filters.append("".join(f"[e{i}]" for i in range(len(plan["edit"])))
                   + f"concat=n={len(plan['edit'])}:v=1:a=0[picture]")
    tracks = []
    for row in audio:
        if not row.get("file"):
            continue
        path = Path(row["file"]).resolve()
        if not path.is_file():
            raise ValueError(f"Audio file does not exist: {path}.")
        index = len(inputs)
        inputs.append(str(path))
        label = f"audio{index}"
        filters.append(f"[{index}:a]atrim=duration={row['end']-row['start']},asetpts=PTS-STARTPTS,"
                       f"adelay={round(row['start']*1000)}:all=1[{label}]")
        tracks.append(label)
    duration = plan["frames"] / FPS
    if tracks:
        filters.append("".join(f"[{label}]" for label in tracks)
                       + f"amix=inputs={len(tracks)}:normalize=0,alimiter=limit=0.95:latency=1,"
                         f"apad,atrim=duration={duration}[sound]")
    for path in inputs:
        args.extend(["-i", path])
    args.extend(["-filter_complex", ";".join(filters), "-map", "[picture]"])
    if tracks:
        args.extend(["-map", "[sound]", "-c:a", "aac"])
    draft = folder / "edit.pending.mp4"
    subprocess.run([*args, "-r", str(FPS), "-t", str(duration), "-c:v", "libx264", "-pix_fmt", "yuv420p",
                    "-movflags", "+faststart", str(draft)], check=True)
    draft.replace(folder / "previs.mp4")
    return {"frames": plan["frames"], "audioLayers": len(tracks)}


def generation_windows(plan, *, mode, minimum, maximum, multiple_spaces, complex_edits, cues=()):
    """Group editorial windows within provider limits without cutting native speech."""
    if mode not in ("integrated", "split", "hybrid"):
        raise ValueError("Unknown generation strategy.")
    low, high = frames(minimum), frames(maximum)
    if not 0 < low <= high:
        raise ValueError("Invalid provider duration constraints.")
    edits = plan["edit"]
    cuts = [0, *(row["endFrame"] for row in edits)]
    native = [(frames(row["start"]), frames(row["end"])) for row in cues if not row.get("externalAudio")]
    def group(left, right):
        rows = edits[left:right]
        spaces = {plan["shots"][shot]["space"] for row in rows for shot in row["shots"]}
        composite = any(len(row["shots"]) > 1 or row["transition"] == "dissolve" for row in rows)
        if (composite and not complex_edits or len(spaces) > 1 and not multiple_spaces
                or not low <= cuts[right] - cuts[left] <= high
                or right < len(edits) and edits[right]["transition"] == "dissolve"
                or any(start < cuts[right] < end for start, end in native)):
            return None
        return {"start": cuts[left] / FPS, "end": cuts[right] / FPS,
                "spaces": sorted(spaces), "edits": [row["id"] for row in rows]}

    if mode == "integrated":
        row = group(0, len(edits))
        if row is None:
            raise ValueError("Integrated input cannot represent the requested edit within the model constraints.")
        return [row]
    paths = {len(edits): []}
    for left in range(len(edits) - 1, -1, -1):
        indices = range(left + 1, len(edits) + 1)
        if mode == "hybrid":
            indices = reversed(indices)
        for right in indices:
            if right in paths and (row := group(left, right)) is not None:
                paths[left] = [row, *paths[right]]
                break
    if 0 not in paths:
        raise ValueError("No grouping preserves the edit, voice cues and provider duration limits.")
    return paths[0]


def run(case, output, *, blender=None):
    from .pipeline import Checkpoints, DIRECTORY, ROOT, read, write

    checkpoints = Checkpoints(output)
    plan = checkpoints.stage("01_edit", case, lambda: edit_plan(case))
    prepared = prepare_spaces(case, plan, output)
    validate_transfers(prepared)
    write(output / "02_review.json", prepared["reviews"])
    if any(row["direction"]["designIssues"] or row["direction"]["motionIssues"]
           for row in prepared["reviews"].values()):
        raise ValueError("Multi-space blocking needs review. See 02_review.json.")
    paths, verified = {}, {}
    report = {"duration": plan["frames"] / FPS, "shots": len(plan["shots"]), "edits": len(plan["edit"]),
              "spaces": list(plan["spaces"]), "lanes": len(prepared["lanes"]), "captures": {}}
    if policy := case.get("generationPolicy"):
        report["generationWindows"] = generation_windows(plan, **policy, cues=prepared["voice"])
    if blender:
        for lane in prepared["lanes"]:
            source = prepared["sources"][lane["space"]]
            capture = output / "capture" / lane["id"]
            capture.mkdir(parents=True, exist_ok=True)
            job = {**source, "plan": lane["execution"], "duration": report["duration"],
                   "aspect": case["scenario"].get("aspect", "16:9"), "editCapture": True,
                   "validationSpace": source["space"],
                   "shotMarkers": [{"name": shot["id"], "frame": shot["firstFrame"] + 1} for shot in lane["shots"]]}
            def render():
                path = capture / "blender-input.json"
                write(path, job)
                subprocess.run([str(blender.resolve()), "-b", "--factory-startup", "--python-exit-code", "1",
                                "--python", str(DIRECTORY / "blender_render.py"), "--", str(path)], cwd=ROOT, check=True)
                return read(capture / "blender-metrics.json")
            paths[lane["id"]] = capture / "previs.mp4"
            report["captures"][lane["id"]] = checkpoints.stage(
                f"capture_{lane['id']}", job, render, artifacts=(paths[lane["id"]], capture / "previs.blend"))
            verified.setdefault(lane["space"], set()).update(report["captures"][lane["id"]]["verifiedActionIds"])
    verified = {space: sorted(ids) for space, ids in verified.items()}
    delivered = checkpoints.stage("03_delivery", [case, plan, prepared, verified],
                                  lambda: delivery(case, plan, prepared, verified))
    report["promptCharacters"] = {key: len(delivered[key]) for key in ("withPrevis", "withoutPrevis")}
    if blender:
        pending = [{"space": row["space"], "actionId": row["id"]} for row in delivered["actions"]
                   if row["criticalBlocking"] and not row["blockingVerified"]]
        report["requiredActionsPendingVerification"] = pending
        report["renderReview"] = ("review_required" if pending or any(
            not item["validation"]["passed"] or item["wallOcclusions"] or item["evaluatedPaths"]["issues"]
            for item in report["captures"].values()) else "passed")
        media = [*paths.values(), *(Path(row["file"]).resolve() for row in delivered["audio"] if row.get("file"))]
        for path in media:
            if not path.is_file():
                raise ValueError(f"Missing picture or audio source: {path}.")
        report["picture"] = checkpoints.stage(
            "04_picture", [plan["edit"], report["captures"], delivered["audio"],
                           [{"path": str(path), "mtime": path.stat().st_mtime_ns} for path in media]],
            lambda: assemble_picture(plan, prepared, paths, output, delivered["audio"]),
            artifacts=(output / "previs.mp4",))
    report["stages"] = checkpoints.report
    write(output / "report.json", report)
    print(output / "report.json")
