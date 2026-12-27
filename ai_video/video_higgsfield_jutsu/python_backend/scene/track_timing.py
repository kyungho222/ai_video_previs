"""Repair only conflicting execution intervals within their source scene."""
from copy import deepcopy
import math
import re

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
            if channel == 'posture':
                initial = next((t for _, t in component if t['action'] == 'sit'
                                and t.get('initialPosture') and t['start'] == 0 and t.get('target')), None)
                if initial:
                    redundant = [(i, t) for i, t in component if t is not initial and t['action'] == 'sit'
                                 and t.get('target') == initial['target']
                                 and t['start'] == initial['start'] and t['end'] <= initial['end']]
                    for index, track in redundant:
                        for field in ('sourceCard', 'sourceBeat'):
                            if field in track:
                                initial.setdefault(field, track[field])
                        removed.add(index)
                        changes.append({'subject': actor, 'reason': 'duplicate_initial_seat_merged',
                                        'before': deepcopy(track), 'after': deepcopy(initial)})
                    component = [(i, t) for i, t in component if i not in removed]
            if len(component) == 1 and component[0][1]["end"] - component[0][1]["start"] >= 1 / 24 - 1e-9:
                continue
            # Dialogue timing is governed by its separate source contract.
            if channel == "vocal" or any(t["action"] in ("speak", "sing") for _, t in component):
                continue
            low = max(0, min(t["start"] for _, t in component))
            high = min(duration, max(t["end"] for _, t in component))
            cursor = low
            for position, (index, track) in enumerate(component):
                card = track.get("sourceCard")
                shots = [shot for shot in result.get("scenes", ())
                         if card is not None and shot.get("sourceCard") == card]
                earliest = max(cursor, min((shot["start"] for shot in shots), default=low))
                latest = min(high, max((shot["end"] for shot in shots), default=high))
                remaining = len(component) - position - 1
                end = min(latest, max(earliest + 1 / 24,
                                      min(track["end"], high - remaining / 24)))
                before = deepcopy(track)
                if end - earliest < 1 / 24 - 1e-9:
                    removed.add(index)
                    changes.append({"subject": actor, "reason": "conflicting_track_skipped",
                                    "before": before, "after": None})
                    continue
                track.update(start=earliest, end=end)
                cursor = end
                if track != before:
                    changes.append({"subject": actor, "reason": "conflicting_track_retimed",
                                    "before": before, "after": deepcopy(track)})
    result["tracks"] = sorted((track for index, track in enumerate(tracks) if index not in removed),
                              key=lambda track: track["start"])
    return validate_scene(result, duration, scene_count), changes


def validate_partial_execution(plan, duration, scene_count=None):
    """Discard only locally invalid nonvocal tracks, with their validation evidence."""
    try:
        return validate_scene(plan, duration, scene_count), []
    except SceneValidationError as error:
        if all(row.get("message") == _TIMING_ERROR for row in error.issues):
            return validate_execution_timing(plan, duration, scene_count)
        result = deepcopy(plan)
        tracks = result.get("tracks", [])
        invalid = {}
        for issue in error.issues:
            if issue.get("message") == _TIMING_ERROR:
                continue
            match = re.match(r"^tracks\[(\d+)\](?:[.\[]|$)", issue.get("path", ""))
            if not match:
                raise
            index = int(match[1])
            if index >= len(tracks) or not isinstance(tracks[index], dict):
                raise
            track = tracks[index]
            if track.get("channel") == "vocal" or track.get("action") in ("speak", "sing"):
                raise
            invalid.setdefault(index, []).append(issue)
        if not invalid:
            raise
        changes = [{"subject": tracks[i].get("subject"), "reason": "invalid_track_skipped",
                    "before": tracks[i], "after": None, "issues": issues}
                   for i, issues in invalid.items()]
        result["tracks"] = [track for i, track in enumerate(tracks) if i not in invalid]
        validated, additional = validate_execution_timing(result, duration, scene_count)
        return validated, changes + additional
