"""Repair only conflicting execution intervals within their source scene."""
from copy import deepcopy
import math

from .scene_contract import SceneValidationError, validate_scene, independent_gesture_pair

_TIMING_ERROR = "actor tracks must be ordered, nonoverlapping and last at least one frame"


def validate_execution_timing(plan, duration, scene_count=None):
    try:
        return validate_scene(plan, duration, scene_count), []
    except SceneValidationError as error:
        if not any(row.get("message") == _TIMING_ERROR for row in error.issues):
            raise
    result = deepcopy(plan)
    tracks = result.get("tracks", [])
    groups = {}
    for index, track in enumerate(tracks):
        start, end = track.get("start"), track.get("end")
        if not all(type(t) in (int, float) and math.isfinite(t) for t in (start, end)):
            continue
        groups.setdefault((track.get("subject"), track.get("channel", "legacy")), []).append((index, track))
    changes, removed = [], set()
    for (actor, channel), rows in groups.items():
        rows.sort(key=lambda row: (row[1]["start"], row[0]))
        components = []
        for row in rows:
            if components and row[1]["start"] < max(t["end"] for _, t in components[-1]) - 1e-6:
                if (channel == "gesture" and len(components[-1]) == 1
                        and independent_gesture_pair(components[-1][0][1], row[1])):
                    components.append([row])
                else:
                    components[-1].append(row)
            else:
                components.append([row])
        for component in components:
            if len(component) == 1 and component[0][1]["end"] - component[0][1]["start"] >= 1 / 24 - 1e-9:
                continue
            # Dialogue timing is governed by its separate source contract.
            if channel == "vocal" or any(t["action"] in ("speak", "sing") for _, t in component):
                continue
            cards = {t.get("sourceCard") for _, t in component}
            shots = [s for s in result.get("scenes", []) if s.get("sourceCard") in cards]
            low = max(0, min(t["start"] for _, t in component))
            high = min(duration, max(t["end"] for _, t in component))
            if shots:
                low, high = max(low, min(s["start"] for s in shots)), min(high, max(s["end"] for s in shots))
            available = high - low
            # Only a component with too few frames is simplified. Keep its original order.
            keep = component[:max(0, int(math.floor(available * 24 + 1e-8)))]
            for index, track in component[len(keep):]:
                removed.add(index)
                changes.append({"subject": actor, "reason": "conflicting_track_skipped",
                                "before": deepcopy(track), "after": None})
            if not keep:
                continue
            weights = [max(1 / 24, t["end"] - t["start"]) for _, t in keep]
            spare = max(0, available - len(keep) / 24)
            cursor = low
            for position, ((_, track), weight) in enumerate(zip(keep, weights)):
                before = deepcopy(track)
                track["start"] = cursor
                track["end"] = high if position == len(keep) - 1 else cursor + 1 / 24 + spare * weight / sum(weights)
                cursor = track["end"]
                if track != before:
                    changes.append({"subject": actor, "reason": "conflicting_track_retimed",
                                    "before": before, "after": deepcopy(track)})
    result["tracks"] = sorted((track for index, track in enumerate(tracks) if index not in removed),
                              key=lambda track: track["start"])
    return validate_scene(result, duration, scene_count), changes
