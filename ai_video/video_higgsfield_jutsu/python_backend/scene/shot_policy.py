"""Shared source constraints and camera-view resolution."""

import math
import re


def source_shot_constraints(scene):
    from .scene_direction import camera_execution_policy
    from .scene_intent import (
        _camera_source_lines, _source_camera_focus, _source_camera_framing, _source_camera_movement,
        _source_transition, source_scene_sections,
    )

    constraints = {}
    subjects = [{"kind": "human", **row} for row in scene.get("cast", ())]
    subjects.extend({"kind": "prop", **row} for row in scene.get("fixtures", ()))
    for index, section in enumerate(source_scene_sections(scene.get("story", ""))):
        text = section["text"]
        lines = _camera_source_lines(text)
        block = re.search(r"(?:씬|장면)\s*연출\s*[:：]([\s\S]*)", text)
        if block:
            lines.extend(clause.strip() for clause in re.split(r"(?<=[.!?])\s+|\n", block[1]) if re.search(
                r"카메라(?:가|는|\s*:)|camera|촬영|클로즈업|(?:^|\s)\S+\s*샷\b|\bshot\b", clause, re.I))
        lines = list(dict.fromkeys(lines))
        fields = {}
        for field, extract in (
            ("framing", _source_camera_framing), ("movement", _source_camera_movement),
            ("transition", _source_transition),
            ("focus", lambda line: (
                tuple(_source_camera_focus(line, text, subjects)) or None
                if re.search(r"초점|focus|카메라(?:는|가).*?(?:촬영|클로즈업)", line, re.I) else None)),
            ("relativeView", lambda line: (
                policy["view"] if (policy := camera_execution_policy({"directionEvidence": line}, ()))["view"] != "any"
                and policy.get("requireFacing") is not False else None)),
        ):
            values = {value: line for line in lines if (value := extract(line)) is not None}
            if len(values) == 1:
                fields[field] = next(iter(values.items()))
        focus, quote = fields.get("focus", ((), ""))
        if len(focus) > 1 and re.search(
                r"번갈아|교차\s*(?:편집|촬영)|\b(?:alternat\w+|intercut)\b", quote, re.I):
            fields["alternatingFocus"] = fields.pop("focus")
        constraints[index] = fields
    return constraints


def resolve_relative_view(angles, view, subject_yaw):
    offsets = {"front": (0,), "side": (90, -90), "back": (180,)}.get(view)
    if not offsets:
        return tuple(angles)
    front = -subject_yaw if type(subject_yaw) in (int, float) and math.isfinite(subject_yaw) else 0
    resolved = []
    for angle in angles:
        error = min(((front + offset - angle + 180) % 360 - 180 for offset in offsets), key=abs)
        # A relative view names a sector. Preserve compatible explicit angles.
        resolved.append(angle if abs(error) < 45 else angle + error)
    return tuple(resolved)


def inherit_view(azimuth, end_azimuth, elevation, previous):
    if azimuth is None:
        azimuth = previous.get("end_azimuth", 0)
    if end_azimuth is None:
        end_azimuth = azimuth
    if elevation is None:
        elevation = previous.get("elevation", 10)
    return azimuth, end_azimuth, elevation
