"""Select the direction and entry state that belong to a reference clip."""

import json
import re
from ..scenario.contract import COMMON_HEADINGS, GUIDE_HEADING, SCENE_TIME_SUFFIX
from .policy import WAN_CAMERA_ACTION_MP4_USE, WAN_CAMERA_ONLY_MP4_USE, WAN_MP4_STAGING_USE


WINDOWED_SECTIONS = {
    "opening", "key_actions", "camera", "scene_flow", "state_continuity",
    "appearance_timeline", "delegated_details", "unresolved_conflicts",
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


def scoped_context(text, cards, windows=None):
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
        block = re.sub(r"(?m)^[ \t]*(?:[-*][ \t]+)?(?:시간|발성|대사|가사)[ \t]*[:：].*\n?", "", block)
        block = re.sub(r'(?m)^[ \t]*(?:[-*][ \t]+)?[^:：\n]{1,60}[:：][ \t]*[“"][^\n]+[”"][ \t]*$', '', block)
        sources.append(block.rstrip())
    if guide_start < len(text):
        sources.append(text[guide_start:].rstrip())
    return "\n\n".join(sources)


def segment_visual_sections(delivery, execution, start, end, duration):
    card_windows = {}
    if execution:
        scale = duration / execution["duration"]
        for scene in execution["execution"]["scenes"]:
            card = scene.get("sourceCard")
            left, right = max(start, scene["start"] * scale), min(end, scene["end"] * scale)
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
            clipped[name] = text.split("\n", 1)[0] + "\n" + json.dumps(local, ensure_ascii=False, separators=(",", ":"))
        elif name == "user_context" and cards:
            windows = card_windows if delivery.get("requestedReferenceUse") in (
                WAN_CAMERA_ONLY_MP4_USE, WAN_CAMERA_ACTION_MP4_USE, WAN_MP4_STAGING_USE,
            ) else None
            clipped[name] = scoped_context(text, cards, windows)
    return clipped
