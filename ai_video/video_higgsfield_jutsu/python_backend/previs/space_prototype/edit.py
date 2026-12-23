"""Validate the shared shooting and editing clock without rewriting action tracks."""

import math

from ...scene.scene_contract import FRAMINGS, MOVEMENTS
from .space import identifier

FPS = 24
SHOT_PURPOSES = ("establish", "subject", "dialogue", "reaction", "detail", "track", "pov", "action")


def frames(seconds):
    if type(seconds) not in (int, float) or not math.isfinite(seconds):
        raise ValueError("The edit clock requires finite seconds.")
    return round(seconds * FPS)


def indexed(rows, kind):
    catalog = {}
    for row in rows:
        key = row.get("id")
        if not identifier(key) or key in catalog:
            raise ValueError(f"Invalid or duplicate {kind} ID: {key!r}.")
        catalog[key] = row
    return catalog


def edit_plan(case):
    """Separate space inventory, authored camera setups, shot windows and picture edits."""
    duration = case["scenario"]["duration"]
    limit = frames(duration)
    if limit < 1 or duration > 120:
        raise ValueError("The prototype accepts up to 120 seconds on the shared edit clock.")
    spaces = indexed(case["spaces"], "space")
    if not spaces:
        raise ValueError("Declare at least one space.")
    cameras = indexed(case["cameras"], "camera")
    cast = {space_id: indexed((row for row in space["cast"] if row.get("kind", "human") == "human"), "actor")
            for space_id, space in spaces.items()}
    for camera in cameras.values():
        if camera.get("space") not in spaces:
            raise ValueError(f"{camera['id']}: unknown camera space.")
        if camera.get("framing") not in FRAMINGS or camera.get("movement") not in MOVEMENTS:
            raise ValueError(f"{camera['id']}: unsupported framing or movement.")
    environment = []
    for key, event in indexed(case.get("environment", []), "environment change").items():
        at = frames(event["time"])
        if event.get("space") not in spaces or not 0 <= at < limit or not event.get("intent"):
            raise ValueError(f"{key}: environment change lacks a valid space, time or intent.")
        environment.append({**event, "frame": at})
    shots = {}
    for key, shot in indexed(case["shots"], "shot").items():
        camera = cameras.get(shot.get("camera"))
        space_id = shot.get("space")
        if camera is None or camera["space"] != space_id:
            raise ValueError(f"{key}: camera and shot must reference the same space.")
        left, right = frames(shot["start"]), frames(shot["end"])
        if not 0 <= left < right <= limit:
            raise ValueError(f"{key}: shot is empty or outside the picture clock.")
        targets = {row["id"] for row in spaces[space_id]["cast"]} | {
            row["id"] for row in spaces[space_id]["layout"]["fixtures"]}
        for field in ("focus", "visible"):
            values = shot.get(field, [])
            if len(values) != len(set(values)) or set(values) - targets:
                raise ValueError(f"{key}: unknown or duplicated {field} in shot space.")
        if not shot.get("focus") or shot.get("purpose") not in SHOT_PURPOSES:
            raise ValueError(f"{key}: a focus and supported shot purpose are required.")
        if shot.get("visible") is not None and set(shot["focus"]) - set(shot["visible"]):
            raise ValueError(f"{key}: the shot focus must be visible.")
        shots[key] = {**shot, "firstFrame": left, "endFrame": right}

    edits = []
    cursor = 0
    for key, row in indexed(case["edit"], "edit").items():
        left, right = frames(row["start"]), frames(row["end"])
        views = row["shots"]
        if left != cursor or not left < right <= limit:
            raise ValueError(f"{key}: picture edit must cover each frame exactly once.")
        if not 1 <= len(views) <= 2 or len(set(views)) != len(views):
            raise ValueError(f"{key}: use one shot or two distinct split-screen shots.")
        if any(shot not in shots or shots[shot]["firstFrame"] > left or shots[shot]["endFrame"] < right
               for shot in views):
            raise ValueError(f"{key}: a source shot does not cover the edit window.")
        transition = row.get("transition", "cut")
        if transition not in ("cut", "continuous", "dissolve"):
            raise ValueError(f"{key}: unknown edit transition.")
        if transition == "continuous" and (
                not edits or len(views) != 1 or len(edits[-1]["shots"]) != 1
                or shots[views[0]]["camera"] != shots[edits[-1]["shots"][0]]["camera"]):
            raise ValueError(f"{key}: a continuous edit requires the same camera.")
        blend = frames(row.get("overlap", 0))
        if transition == "dissolve":
            if (not edits or not 0 < blend < right - left or len(views) != 1 or len(edits[-1]["shots"]) != 1
                    or shots[edits[-1]["shots"][0]]["endFrame"] < left + blend):
                raise ValueError(f"{key}: dissolve requires the outgoing shot to cover its overlap.")
        elif blend:
            raise ValueError(f"{key}: overlap is only allowed for a dissolve.")
        edits.append({**row, "firstFrame": left, "endFrame": right,
                      "transition": transition, "overlapFrames": blend})
        cursor = right
    if cursor != limit:
        raise ValueError("The picture edit does not cover the full timeline.")
    return {"frames": limit, "fps": FPS, "spaces": spaces, "shots": shots, "cameras": cameras, "environment": environment,
            "actorsBySpace": {key: list(rows) for key, rows in cast.items()}, "edit": edits}


def camera_lanes(plan):
    """Partition overlapping sources into separate cameras in the same set."""
    lanes = []
    used = {ident for edit in plan["edit"] for ident in edit["shots"]}
    cut_entries = {ident for edit in plan["edit"] if edit["transition"] in ("cut", "dissolve")
                   for ident in edit["shots"] if plan["shots"][ident]["firstFrame"] == edit["firstFrame"]}
    recordings = sorted((shot for key, shot in plan["shots"].items() if key in used),
                        key=lambda shot: (shot["firstFrame"], shot["id"]))
    for shot in recordings:
        space = shot["space"]
        available = [lane for lane in lanes if lane["space"] == space
                     and lane["shots"][-1]["endFrame"] <= shot["firstFrame"]]
        matching = next((lane for lane in available if lane["shots"][-1]["camera"] == shot["camera"]
                         and lane["shots"][-1]["endFrame"] == shot["firstFrame"]), None)
        lane = matching or next(iter(available), None)
        if lane is None:
            lane = {"id": f"lane_{len(lanes) + 1}", "space": space, "shots": []}
            lanes.append(lane)
        previous = lane["shots"][-1] if lane["shots"] else None
        cut = (previous is None or previous["camera"] != shot["camera"]
               or previous["endFrame"] != shot["firstFrame"] or shot["id"] in cut_entries)
        lane["shots"].append({**shot, "cut": cut})
    return lanes


def shot_timeline(lane, plan):
    """Fill unused capture intervals without creating editorial cuts or actions."""
    compiled = []
    cursor = 0
    for shot in lane["shots"]:
        camera = plan["cameras"][shot["camera"]]
        frame, end = shot["firstFrame"], shot["endFrame"]
        entry = {"title": shot["id"], "focus": shot["focus"], "start": frame / FPS, "end": end / FPS,
                 "framing": camera["framing"], "movement": camera["movement"],
                 "view": camera.get("view", 0), "endView": camera.get("endView", camera.get("view", 0)),
                 "elevation": camera.get("elevation", 10), "intent": shot.get("intent"), "cut": shot["cut"]}
        if cursor < frame:
            fill = compiled[-1] if compiled else entry
            compiled.append({**fill, "title": f"capture_gap_{cursor}", "start": cursor / FPS,
                             "end": frame / FPS, "movement": "locked", "cut": False})
        compiled.append(entry)
        cursor = end
    if cursor < plan["frames"]:
        compiled.append({**compiled[-1], "title": f"capture_gap_{cursor}", "start": cursor / FPS,
                         "end": plan["frames"] / FPS, "movement": "locked", "cut": False})
    return compiled


def cue_projection(cues, plan):
    """Camera choice affects screen presence. It never owns the cue interval."""
    projected = []
    for cue in cues:
        intervals = []
        for index, edit in enumerate(plan["edit"]):
            left = max(cue["start"], edit["firstFrame"] / FPS)
            right = min(cue["end"], edit["endFrame"] / FPS)
            if left >= right:
                continue
            views = [plan["shots"][ident] for ident in edit["shots"]]
            if edit["overlapFrames"] and left < (edit["firstFrame"] + edit["overlapFrames"]) / FPS:
                previous = plan["edit"][index - 1]
                blend_end = (edit["firstFrame"] + edit["overlapFrames"]) / FPS
                segments = [(left, min(right, blend_end), views + [plan["shots"][ident] for ident in previous["shots"]])]
                if right > blend_end:
                    segments.append((blend_end, right, views))
            else:
                segments = [(left, right, views)]
            for a, b, active in segments:
                speaker = cue["subject"]
                onscreen = any(speaker in shot.get("visible", shot["focus"]) for shot in active)
                unknown = any("visible" not in shot and speaker in plan["actorsBySpace"][shot["space"]]
                              for shot in active)
                intervals.append({"start": a, "end": b, "edit": edit["id"],
                                  "presence": "onscreen" if onscreen else "unverified" if unknown else "offscreen"})
        projected.append({**cue, "picturePresence": intervals})
    return projected
