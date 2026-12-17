"""Source-backed timing for wearing, carrying and removing one backpack."""
from copy import deepcopy
import re

from ..resources.scene_motion import _scene_rotate_xy
from ..resources.scene_props import scene_prop_key
from ..scene.scene_contract import SCENE_SCHEMA, action_channel
from ..scene.scene_relations import source_has_coordinates
from ..scene.scene_source_patterns import explicit_action_windows


_BACKPACK = re.compile(r"배낭|백팩|\bbackpack\b", re.I)
_HELD = re.compile(r"들고|쥐고|잡고|\bhold(?:s|ing)?\b|\bcarry(?:ing|ies)?\b", re.I)
_WEAR = re.compile(r"등에\s*(?:메|멘|맬)|\b(?:put(?:s)? on|wears?)\b", re.I)
_REMOVE = re.compile(r"벗(?:고|어|는|는다)|\b(?:remove[s]?|take[s]? off)\b", re.I)
_WALK = re.compile(r"걷|걸어|\bwalk(?:s|ing)?\b", re.I)
_STOP = re.compile(r"멈추|멈춰|멈춘|정지|\bstop(?:s|ping)?\b", re.I)
_NOT = re.compile(r"(?:않(?:고|는다|는)|말고|하지\s*말)|\b(?:not|never|without)\b", re.I)
_HAND = re.compile(r"(?P<left>왼손|\bleft hand\b)|(?P<right>오른손|\bright hand\b)", re.I)
_STEPS = re.compile(r"(한|두|세|네|[1-4])\s*걸음|\b(one|two|three|four|[1-4])\s+steps?\b", re.I)
_NUMBERS = {"한":1, "두":2, "세":3, "네":4, "one":1, "two":2, "three":3, "four":4}


def _hands(text):
    return {match.lastgroup for match in _HAND.finditer(text)}


def prepare_timed_backpack(design, source):
    duration = max(shot["end"] for shot in design["scenes"])
    introduction, windows = explicit_action_windows(source, duration)
    if len(windows) != 3 or not _BACKPACK.search(introduction) or not _HELD.search(introduction):
        return design, None
    wear, walk, remove = windows
    hands = _hands(introduction)
    removal_hands = _hands(remove[2])
    steps = _STEPS.search(walk[2])
    if (len(hands) != 1 or len(removal_hands) > 1 or not steps
            or not all(pattern.search(text) for pattern, text in (
                (_WEAR, wear[2]), (_WALK, walk[2]), (_REMOVE, remove[2]),
                (_STOP, remove[2]), (_HELD, remove[2])))
            or any(_NOT.search(text) for text in (introduction, wear[2], walk[2], remove[2]))):
        return design, None
    humans = [row for row in design["subjects"] if row["kind"] == "human"]
    packs = [row for row in design["subjects"] if row["kind"] == "prop"
             and scene_prop_key(row["label"]) == "bag" and _BACKPACK.search(row["label"])]
    if len(humans) != 1 or len(packs) != 1:
        return design, None
    actor, pack = humans[0], packs[0]
    owner, prop = actor["id"], pack["id"]
    hand, = hands
    removal_hand = next(iter(removal_hands), hand)
    if source_has_coordinates(source, actor["position"], source):
        return design, None
    existing = design.get("initialOwnership", [])
    if any((row["prop"] == prop and (row["owner"] != owner or row["hand"] != hand))
           or (row["prop"] != prop and row["owner"] == owner and row["hand"] in (hand, removal_hand))
           for row in existing if isinstance(row.get("evidence"), str) and row["evidence"] in source):
        return design, None
    managed = {"idle", "walk", "move", "reach", "hold", "wear_bag", "remove_bag"}
    relevant = [t for t in design["tracks"] if t["subject"] == owner and
                t.get("channel", action_channel(t["action"], t.get("bodyPart"))) in ("movement", "posture", "gesture")]
    if any(t["action"] not in managed or t.get("target") not in (None, prop) for t in relevant):
        return design, None
    if any(t["subject"] == prop and t["action"] != "idle" for t in design["tracks"]):
        return design, None

    result = deepcopy(design)
    recovery_pack = next(row for row in result["subjects"] if row["id"] == prop)
    if not pack.get("sizeMode") and pack["size"] == [1,1,1] and not re.search(
            r"\d+(?:\.\d+)?\s*(?:cm|mm|m\b|센티미터|미터|배)|크기|치수|size|dimensions", source, re.I):
        # The fallback scene uses a unit box until a prop-specific size is known.
        recovery_pack.update(size=[.32,.28,.48], sizeMode="dimensions")
    tracks = [t for t in result["tracks"] if t not in relevant]
    if len(tracks) + 3 > SCENE_SCHEMA["properties"]["tracks"]["maxItems"]:
        return design, None
    number = steps.group(1) or steps.group(2).lower()
    count = _NUMBERS[number] if number in _NUMBERS else int(number)
    origin, yaw = actor["position"], actor["yaw"]
    distance = .29 * count * min(actor["size"])
    delta = _scene_rotate_xy([0, distance, 0], yaw)
    destination = [a+b for a,b in zip(origin, delta)]
    for action, window, position, channel, target, side in (
        ("wear_bag", wear, origin, "gesture", prop, hand),
        ("walk", walk, destination, "movement", None, None),
        ("remove_bag", remove, destination, "gesture", prop, removal_hand),
    ):
        track = {"subject":owner, "action":action, "start":window[0], "end":window[1],
                 "position":position[:], "yaw":yaw, "channel":channel, "target":target}
        if side:
            track["hand"] = side
        tracks.append(track)
    result["tracks"] = sorted(tracks, key=lambda t:t["start"])
    result["initialOwnership"] = [row for row in result.get("initialOwnership", []) if row["prop"] != prop]
    result["initialOwnership"].append({"prop":prop, "owner":owner, "hand":hand, "evidence":introduction})
    return result, {"reason":"source_timed_backpack", "subject":owner, "prop":prop,
                    "sourceQuotes":[window[2] for window in windows], "aiCalls":0}
