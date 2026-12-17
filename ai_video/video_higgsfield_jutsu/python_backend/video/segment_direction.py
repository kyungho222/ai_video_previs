"""Select the direction and entry state that belong to a reference clip."""

import json
import re
from ..scenario.contract import COMMON_HEADINGS, GUIDE_HEADING, SCENE_TIME_SUFFIX
from .camera_mp4 import REFERENCE_CLIP_FPS
from .policy import (WAN_CAMERA_ACTION_MP4_USE, WAN_CAMERA_ONLY_MP4_USE, WAN_CONTEXTUAL_MP4_USE,
                     WAN_MP4_STAGING_USE)


WINDOWED_SECTIONS = {
    "opening", "key_actions", "camera", "scene_flow", "state_continuity",
    "appearance_timeline", "delegated_details", "unresolved_conflicts", "visual_completion", "previs_corrections",
}


def expand_timed_records(value):
    if isinstance(value, list):
        return [expand_timed_records(row) for row in value]
    if not isinstance(value, dict):
        return value
    if "columns" in value and ("rows" in value or "timedRows" in value):
        columns = value["columns"]
        if "timedRows" in value:
            return [expand_timed_records({"time": when, **{
                key: item for key, item in zip(columns, row) if item is not None
            }}) for when, rows in value["timedRows"] for row in rows]
        return [expand_timed_records({
            key: item for key, item in zip(columns, row, strict=True)
            if item is not None or not value.get("nullMeansOmitted")
        }) for row in value["rows"]]
    if "defaults" in value and "records" in value:
        defaults = expand_timed_records(value["defaults"])
        return [defaults | row for row in expand_timed_records(value["records"])]
    if set(value) == {"groups"}:
        return [row for group in value["groups"] for row in expand_timed_records(group)]
    return {key: expand_timed_records(item) for key, item in value.items()}


def clip_direction(value, start, end, cards):
    if isinstance(value, list):
        return [item for row in value
                if (item := clip_direction(row, start, end, cards)) is not None or row is None]
    if not isinstance(value, dict):
        return value
    if cards and value.get("sourceCards") and not cards.intersection(value["sourceCards"]):
        return None
    window = value.get("time")
    elapsed = False
    if isinstance(window, list) and len(window) == 2 and all(type(t) in (float, int) for t in window):
        left, right = max(window[0], start), min(window[1], end)
        if left >= right:
            return None
        elapsed = window[0] < start
        window = [round(left-start, 6), round(right-start, 6)]
    elif type(window) in (float, int):
        if not start <= window < end:
            return None
        window = round(window-start, 6)
    row = {
        key: item for key, child in value.items()
        if (item := clip_direction(child, start, end, cards)) is not None or child is None
    }
    if "time" in value:
        row["time"] = window
    if elapsed and "transition" in row:
        row["transition"] = "continuous"
    if type(row.get("settlesAfter")) in (float, int):
        settling = row.pop("settlesAfter")
        if start < settling < end:
            row["settlesAfter"] = round(settling-start, 6)
    if elapsed and value.get("views"):
        prior = [view for view in value["views"] if type(view.get("time")) in (float, int) and view["time"] < start]
        if prior and not any(view.get("time") == 0 for view in row["views"]):
            row["views"].insert(0, {**prior[-1], "time": 0})
    return row


def scoped_context(text, cards, windows=None, *, keep_unassigned=False):
    headings = list(re.finditer(
        r"(?im)^[ \t]*(?:#{1,6}[ \t]*)?(?:씬|장면|연속 행동 구간|scene|shot)[ \t]*(\d+)[^\r\n]*", text))
    if not headings:
        return text
    guide_start = len(text)
    if windows is not None:
        guide = next((h for h in headings if GUIDE_HEADING.fullmatch(h[0].strip().lstrip('#').strip())), None)
        if guide:
            guide_start = guide.start()
            headings = [h for h in headings if h.start() < guide_start]
        if not headings:
            return text
        footer = re.compile(r"(?m)^#{1,6}[ \t]+(?:" + "|".join(map(re.escape, COMMON_HEADINGS)) + r")[ \t]*\r?$")
        shared = footer.search(text, headings[-1].end(), guide_start)
        if shared:
            guide_start = shared.start()
    sources = [text[:headings[0].start()].rstrip()]
    for index, heading in enumerate(headings):
        if int(heading[1])-1 not in cards:
            continue
        stop = headings[index+1].start() if index+1 < len(headings) else guide_start
        title = SCENE_TIME_SUFFIX.sub("", heading[0]).rstrip()
        window = (windows or {}).get(int(heading[1])-1)
        if window:
            title += f" ({window[0]:g}–{window[1]:g}s local)"
        block = title + text[heading.end():stop]
        if keep_unassigned:
            if window:
                block = re.sub(r"(?m)^[ \t]*(?:[-*][ \t]+)?(?:시간|time)[ \t]*[:：].*\n?", "", block)
        else:
            block = re.sub(r"(?m)^[ \t]*(?:[-*][ \t]+)?(?:시간|발성|대사|가사)[ \t]*[:：].*\n?", "", block)
            block = re.sub(r'(?m)^[ \t]*(?:[-*][ \t]+)?[^:：\n]{1,60}[:：][ \t]*[“"][^\n]+[”"][ \t]*$', '', block)
        sources.append(block.rstrip())
    if guide_start < len(text):
        sources.append(text[guide_start:].rstrip())
    return "\n\n".join(sources)


SCREEN_FOCUS_REFERENCE = "Use these shot targets as a framing reference wherever they agree with the latest request."
SCREEN_FOCUS_CONTINUITY = (
    "Changes in camera focus do not imply entrances, exits, cuts or fades. "
    "Use the latest request for those events and keep subjects in the same space across reframing."
)


def screen_presence_section(contract, duration, *, start=0, end=None):
    """Describe framing from the shot plan; projection samples describe the opening only."""
    end = duration if end is None else end
    scale = duration / contract["duration"]
    execution = contract["execution"]
    subjects = {row["id"]: row for row in execution["subjects"]}

    def ref(ident):
        subject = subjects[ident]
        label = " ".join(subject.get("label", "").split())
        return f"{ident} ({label})" if label and subject["kind"] != "human" else ident

    # Preserve shot targets through segmenting. The latest user direction
    # remains authoritative when it differs from the reference shot plan.
    windows = []
    for shot in execution.get("scenes", []):
        left = round(max(start, shot["start"] * scale), 6)
        right = round(min(end, shot["end"] * scale), 6)
        if left >= right:
            continue
        focus = tuple(dict.fromkeys(ident for ident in (shot.get("camera", {}).get("focus") or ())
                                    if ident in subjects))
        if not focus:
            continue
        if windows and windows[-1][1] == left and windows[-1][2] == focus:
            windows[-1] = (windows[-1][0], right, focus)
        else:
            windows.append((left, right, focus))
    opening_focus = set(windows[0][2]) if windows and windows[0][0] == start else set()
    opening = []
    first_sample = next((sample for sample in contract["samples"]
                         if round(sample["time"] * scale, 6) == start), None)
    if first_sample:
        for obj in first_sample["subjects"]:
            ident = obj["id"]
            if (ident not in subjects or (opening_focus and ident not in opening_focus)
                    or obj.get("rendered") is False or obj.get("projectionPresence") != "in_frame"):
                continue
            box = obj.get("bbox")
            opening.append(((box[0] + box[2]) / 2 if box else None, ident))

    lines = []
    if windows:
        lines.append(SCREEN_FOCUS_REFERENCE)
        lines.extend(f"{left-start:.6g}–{right-start:.6g}s camera focus: "
                     + ", ".join(map(ref, focus)) + "." for left, right, focus in windows)
    if opening:
        placed = sorted((x, ident) for x, ident in opening if x is not None)
        if len(placed) > 1:
            lines.append("First-frame framing reference, left to right: "
                         + ", ".join(ref(ident) for _, ident in placed) + ".")
        elif placed:
            x, ident = placed[0]
            side = "left" if x < .33 else "right" if x > .67 else "center"
            lines.append(f"First-frame framing reference: {ref(ident)} at screen {side}.")
        if unplaced := [ref(ident) for x, ident in opening if x is None]:
            lines.append("First-frame framing reference also includes: " + ", ".join(unplaced) + ".")
    if not lines:
        return ""
    lines.append(SCREEN_FOCUS_CONTINUITY)
    return "SCREEN PRESENCE\n" + "\n".join(lines)


def segment_visual_sections(delivery, execution, start, end, duration):
    card_windows = {}
    if execution:
        scale = duration / execution["duration"]
        for scene in execution["execution"]["scenes"]:
            card = scene.get("sourceCard")
            scene_start, scene_end = scene['start'] * scale, scene['end'] * scale
            # An authored boundary within half a frame is the same clip boundary.
            if abs(scene_end - start) <= .5 / REFERENCE_CLIP_FPS:
                scene_end = start
            if abs(scene_start - end) <= .5 / REFERENCE_CLIP_FPS:
                scene_start = end
            left, right = max(start, scene_start), min(end, scene_end)
            if type(card) is int and left < right:
                previous = card_windows.get(card, (left-start, right-start))
                card_windows[card] = (min(previous[0], left-start), max(previous[1], right-start))
    cards = set(card_windows)
    sections = {
        section["name"]: expand_timed_records(json.loads(section["text"].split("\n", 1)[1]))
        for section in delivery.get("sections", []) if section["name"] in WINDOWED_SECTIONS
    }
    if start and "opening" in sections:
        opening = sections["opening"]
        by_id = {actor["id"]: actor for actor in opening.get("objects", [])}
        for change in sections.get("state_continuity", {}).get("changes", []):
            when = change.get("time")
            actor = by_id.get(change.get("object"))
            if actor is not None and type(when) in (float, int) and when <= start:
                actor.update(change.get("state") or {})
        for actor in by_id.values():
            actor.pop("screen", None)
        opening.pop("relations", None)
        opening["reference"] = "Continue from this clip's opening frame."
    clipped = {}
    for section in delivery.get("sections", []):
        name, text = section["name"], section["text"]
        if name in sections:
            local = clip_direction(sections[name], start, end, cards)
            if name == "previs_corrections" and not local:
                clipped[name] = ""
                continue
            if name == "appearance_timeline" and delivery.get("requestedReferenceUse") == WAN_MP4_STAGING_USE:
                for original, clipped_event in zip(
                        (row for row in sections[name].get("wardrobeEvents", [])
                         if row["time"][0] < end and row["time"][1] > start),
                        local.get("wardrobeEvents", [])):
                    if original["time"][0] < start:
                        clipped_event["continueInProgress"] = True
                prior = {}
                for row in sections[name].get("wardrobeEvents", []):
                    if row["time"][1] <= start:
                        prior[(row["subject"], row["garment"])] = row["operation"]
                attributes = {}
                for row in sections[name].get("changes", []):
                    if row["time"] < start:
                        values = attributes.setdefault(row["subject"], {})
                        values.update((item["name"], item["value"]) for item in row["attributes"])
                if attributes or prior:
                    local["openingStyle"] = {
                        "attributes": attributes,
                        "garments": [{"subject": who, "garment": garment, "worn": action == "put_on"}
                                     for (who, garment), action in prior.items()],
                    }
            clipped[name] = text.split("\n", 1)[0] + "\n" + json.dumps(local, ensure_ascii=False, separators=(",", ":"))
        elif name == "shared_scene_direction" and execution:
            from ..previs.previs_reference import shared_scene_direction
            clipped[name] = 'SHARED SCENE DIRECTION\n' + shared_scene_direction(execution, duration, start, end, local=True)
        elif name == "screen_presence" and execution:
            clipped[name] = screen_presence_section(execution, duration, start=start, end=end)
        elif name == "in_scene_text":
            from ..audio.audio_policy import visual_text_instructions
            local_text = visual_text_instructions(
                row for row in delivery.get('inSceneText', ())
                if cards.intersection(row.get('sourceCards', ()))
            )
            clipped[name] = 'IN-SCENE TEXT\n' + local_text if local_text else ''
        elif name == "user_context" and cards:
            windows = card_windows if delivery.get("requestedReferenceUse") in (
                WAN_CAMERA_ONLY_MP4_USE, WAN_CAMERA_ACTION_MP4_USE, WAN_CONTEXTUAL_MP4_USE, WAN_MP4_STAGING_USE,
            ) else None
            clipped[name] = scoped_context(text, cards, windows,
                keep_unassigned=delivery.get("requestedReferenceUse") == WAN_MP4_STAGING_USE)
    return clipped
