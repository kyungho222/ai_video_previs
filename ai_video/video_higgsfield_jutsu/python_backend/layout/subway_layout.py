"""Block a subway exit in a fixed cabin frame, with travel visible through the windows."""
from copy import deepcopy
import math
import re

from ..resources.scene_props import CATALOG, scene_prop_key
from ..scene.scene_contract import SCENE_SCHEMA, action_channel
from ..scene.scene_relations import source_has_coordinates
from ..scene.scene_state import support_top
from ..scene.scene_source_patterns import explicit_action_windows
from ..resources.scene_motion import _scene_rotate_xy

CABIN = re.compile(r"지하철|전철\s*(?:객차|내부|안)|\b(?:subway|metro)\b|\btrain\s+(?:cabin|carriage)\b", re.I)
INTERIOR = re.compile(r"객차|객실|차내|열차\s*안|지하철\s*(?:안|내부|탑승)|실내\s*통로|\b(?:interior|inside|carriage|cabin|on board|aboard)\b", re.I)
SIT = re.compile(r"앉|\b(?:sit|sits|sitting|seated)\b", re.I)
STOP = re.compile(r"정차|멈추|멈춰|멈춘|\b(?:stops?|stopping|halts?|comes? to a stop)\b", re.I)
RISE = re.compile(r"일어[나난날납서선설섭]|일어\s*서|\b(?:stands? up|rises?|gets? up)\b", re.I)
GRIP = re.compile(
    r"(?:손잡이|스트랩|고리)[^.!?\n]{0,20}(?:잡|쥐)|"
    r"\b(?:grabs?|holds?|grasps?|grips?|hangs? onto)\b[^.!?\n]{0,48}\b(?:strap|handle|handhold)\b", re.I,
)
OPEN = re.compile(r"문[^.!?\n]{0,15}열|\bdoors?\b[^.!?\n]{0,20}\bopen\w*\b", re.I)
EXIT = re.compile(r"하차|밖(?:으로|에)\s*(?:나|걸)|나간|나가|\b(?:exits?|steps? out|walks? out|gets? off)\b", re.I)
TRAVEL = re.compile(
    r"달리|운행|주행|이동\s*중|열차.{0,12}(?:정차|멈추)|"
    r"\b(?:moving|running)\s+(?:subway|train)|\btrain\b[^.!?\n]{0,28}\b(?:moves?|stops?)\b", re.I,
)
TIMED = re.compile(r"\d(?:\.\d+)?\s*초\s*(?:부터|까지|에|쯤)|\d\s*[~–-]\s*\d|\bat\s+\d+\s*(?:s|seconds?)\b", re.I)
CAMERA = re.compile(r"카메라|촬영|앵글|\b(?:camera|shot|angle)\b", re.I)
WINDOW = re.compile(r"창문|차창|\bwindows?\b", re.I)
MAP = re.compile(r"노선도|\b(?:route|line|metro|subway)\s+map\b", re.I)
DISPLAY = re.compile(r"전광판|안내\s*화면|\b(?:display|screen)\b", re.I)
BAG = re.compile(r"가방|\b(?:bag|handbag|backpack)\b", re.I)

# The rear bay is at -Y. The cutaway side, platform, and passenger exit are at +Y.
# The floor's continuous top also represents the level threshold and landing.
FIXTURES = {
    "subway_floor": ([0, .45, 0], [7.6, 3.95, .08], [.36, .39, .43]),
    "subway_shell": ([0, 0, 0], [7.6, 3.05, 2.40], [.64, .69, .72]),
    "subway_seat": ([-1.38, -1.13, 0], [2.42, .65, .91], [.21, .45, .53]),
    "subway_strap": ([-1.17, -.54, 0], [.23, .10, .55], [.83, .76, .53]),
    "subway_pole": ([2.66, .12, 0], [.09, .09, 2.28], [.66, .70, .73]),
    "subway_door": ([1.46, 1.525, 0], [1.58, .16, 2.08], [.48, .59, .65]),
    "subway_route_map": ([.03, -1.43, 1.82], [1.73, .10, .24], [.77, .80, .81]),
    "window": ([-1.42, -1.51, .91], [1.72, .12, .86], [.42, .55, .66]),
    "display": ([2.02, -1.42, 1.83], [1.17, .12, .29], [.26, .49, .63]),
    "bag": ([-2.34, -.64, 0], [.35, .26, .44], [.37, .26, .24]),
}
SOURCE_FIXTURES = {"subway_route_map": MAP, "window": WINDOW, "display": DISPLAY, "bag": BAG}
LOCAL_ALIASES = {
    "subway_floor": {"바닥", "floor", "객차 바닥"},
    "subway_shell": {"객실", "객차", "cabin", "carriage"},
    "subway_seat": {"좌석", "시트", "seat", "bench", "벤치"},
    "subway_strap": {"손잡이", "스트랩", "strap", "handle", "handhold"},
    "subway_pole": {"기둥", "pole", "vertical pole"},
    "subway_door": {"문", "출입문", "자동문", "미닫이문", "door", "sliding door"},
    "window": {"차창"},
}
FLOOR_LEVEL = {"subway_shell", "subway_seat", "subway_pole", "subway_door", "bag"}
SUBJECT_LIMIT = SCENE_SCHEMA["properties"]["subjects"]["maxItems"]
TRACK_LIMIT = SCENE_SCHEMA["properties"]["tracks"]["maxItems"]


def _time(duration, fraction):
    return round(duration * fraction, 6)


def _track(subject, action, start, end, position, yaw=0, target=None, **fields):
    return {"subject": subject, "action": action, "channel": action_channel(action),
            "start": start, "end": end, "position": position[:], "yaw": yaw, "target": target, **fields}


def _add_prop(subjects, role, label, position, size, color):
    ids = {prop["id"] for prop in subjects}
    ident = role
    index = 2
    while ident in ids:
        ident = f"{role}_{index}"
        index += 1
    prop = {"id": ident, "label": label, "kind": "prop", "shape": "box",
            "position": position[:], "size": size[:], "color": color[:], "yaw": 0,
            "geometryLocked": True}
    subjects.append(prop)
    return prop


def _support(links, subject, target, scope, source):
    if any(link["subject"] == subject and link["target"] == target
           and link["kind"] == "supported_by" for link in links):
        return
    links.append({"subject": subject, "target": target, "kind": "supported_by",
                  "scope": scope, "referenceFrame": "world", "evidence": source})


def _layout_fixtures(result, links, request, generated, report):
    subjects, tracks = result["subjects"], result["tracks"]
    roles = {}
    for prop in subjects:
        if prop["kind"] == "prop":
            label = prop["label"].casefold().strip()
            role = next((key for key, aliases in LOCAL_ALIASES.items() if label in aliases),
                        scene_prop_key(label))
            if role in CATALOG and scene_prop_key(label) != role:
                prop["label"] = CATALOG[role][0][0]
            roles.setdefault(role, []).append(prop)
    protected = {link["subject"] for link in links}
    protected.update(link["prop"] for link in result.get("initialOwnership", []))
    for track in tracks:
        if track["action"] != "idle":
            protected.add(track["subject"])
            if track.get("target") not in generated:
                protected.add(track.get("target"))

    floor = 0.
    for role, (position, size, color) in FIXTURES.items():
        evidence = SOURCE_FIXTURES.get(role)
        props = roles.get(role, [])
        if not props and evidence is not None and not evidence.search(request):
            continue
        position = position[:]
        if role in FLOOR_LEVEL:
            position[2] = floor
        elif role == "subway_strap":
            position[2] = floor + 1.74
        if not props and role in CATALOG and len(subjects) < SUBJECT_LIMIT:
            props = [_add_prop(subjects, role, CATALOG[role][0][0], position, size, color)]
            roles[role] = props
            report["changes"].append({"id": props[0]["id"], "reason": "subway_fixture_completed"})
        else:
            for index, prop in enumerate(props):
                if (prop["id"] in protected or prop.get("geometryLocked")
                        or len(props) > 1 and role not in ("window", "subway_pole", "subway_strap", "subway_seat")):
                    continue
                xyz = position[:]
                if index and role in ("window", "subway_pole", "subway_strap", "subway_seat"):
                    xyz[0] = min(2.82, xyz[0] + index * 2.18) if role != "subway_pole" else -2.68
                prop.update(position=xyz, yaw=0, size=size[:], shape="box", geometryLocked=True)
                if prop["id"] in generated:
                    prop["color"] = color[:]
                report["changes"].append({"id": prop["id"], "reason": "subway_fixture_placed"})
        if role == "subway_floor" and len(props) == 1:
            floor = support_top(props[0])

    return roles


def _subway_exterior(result, window, until, report):
    subjects, tracks = result["subjects"], result["tracks"]
    if len(subjects) + 3 > SUBJECT_LIMIT or len(tracks) + 3 > TRACK_LIMIT:
        return
    # The cabin remains physical ground. Successive wall sections in its rear
    # windows establish relative motion, then decelerate to rest at the stop.
    rear = window["position"][1] - .62
    for index, x in enumerate((-3.2, .3, 3.8)):
        color = ([.27, .32, .38], [.36, .41, .46], [.23, .29, .34])[index]
        panel = _add_prop(subjects, "subway_tunnel_panel", "Tunnel wall",
                          [x, rear, .78], [3.12, .25, 1.32], color)
        tracks.append(_track(panel["id"], "move", 0, until, [x - 4.2, rear, .78]))
    report["changes"].append({"id": window["id"], "reason": "subway_window_travel", "stop": until})


_SCREEN_DOOR = re.compile(r"스크린\s*도어|승강장\s*안전문|\bplatform screen doors?\b", re.I)
_APERTURE_OPEN = re.compile(r"열(?:린다|리|어)|\bopen(?:s|ing)?\b", re.I)
_CROSS = re.compile(r"통과|지나간|\b(?:passes?|walks?)\s+through\b", re.I)
_NEGATED_DOOR = re.compile(r"열지\s*않|열리지\s*않|열지\s*말|닫힌\s*채|\b(?:not|never|closed)\b", re.I)


def _prepare_timed_platform_crossing(design, request, report):
    duration = max(shot["end"] for shot in design["scenes"])
    introduction, windows = explicit_action_windows(request, duration)
    if len(windows) != 3 or not CABIN.search(introduction) or not _SCREEN_DOOR.search(introduction):
        return None
    opening, crossing, stopping = windows
    if (not _APERTURE_OPEN.search(opening[2]) or not _CROSS.search(crossing[2])
            or not STOP.search(stopping[2]) or _NEGATED_DOOR.search(opening[2])
            or not re.search(r"반대편|건너편|other side", stopping[2], re.I)):
        return None
    actors = [row for row in design["subjects"] if row["kind"] == "human"]
    doors = [row for row in design["subjects"] if row["kind"] == "prop"
             and scene_prop_key(row["label"]) in ("sliding_door", "subway_door")
             and _SCREEN_DOOR.search(row["label"])]
    if len(actors) != 1 or len(doors) != 1:
        report["issues"].append({"kind": "platform_crossing_reference_unresolved"})
        return None
    actor, door = actors[0], doors[0]
    if any(source_has_coordinates(request, row["position"], request) for row in (actor, door)):
        return None
    if any((t["subject"] == actor["id"] and t["action"] not in ("idle", "walk", "move"))
           or (t["subject"] == door["id"] and t["action"] not in ("idle", "move"))
           for t in design["tracks"]):
        return None

    result = deepcopy(design)
    actor, door = (next(row for row in result["subjects"] if row["id"] == ident)
                   for ident in (actor["id"], door["id"]))
    center = [*door["position"][:2], actor["position"][2]]
    relative = _scene_rotate_xy([a-b for a,b in zip(actor["position"], center)], -door["yaw"])
    side = -1 if relative[1] < 0 else 1
    clearance = max(.72 * actor["size"][1], door["size"][1] / 2 + .45)
    offset = _scene_rotate_xy([0, side * clearance, 0], door["yaw"])
    origin = [a+b for a,b in zip(center, offset)]
    destination = [a-b for a,b in zip(center, offset)]
    yaw = math.degrees(math.atan2(offset[0], -offset[1]))
    actor.update(position=origin, yaw=yaw)
    door.update(doorOpenAt=opening[0], doorOpenDuration=opening[1]-opening[0])
    for key in ("doorInitialOpen", "doorCloseAt", "doorCloseDuration"):
        door.pop(key, None)
    actors_and_door = {actor["id"], door["id"]}
    result["tracks"] = [t for t in result["tracks"] if t["subject"] not in actors_and_door]
    result["tracks"].extend([
        _track(actor["id"], "walk", crossing[0], crossing[1], destination, yaw,
               motionPath=[center]),
        _track(actor["id"], "idle", stopping[0], stopping[1], destination, yaw),
    ])
    result["tracks"].sort(key=lambda t:t["start"])
    report["changes"].append({"id":actor["id"], "door":door["id"],
                              "reason":"source_timed_platform_crossing",
                              "sourceQuotes":[window[2] for window in windows]})
    return result


def prepare_subway_layout(design, relations, request, generated):
    report = {"changes": [], "issues": [], "aiCalls": 0}
    timed = _prepare_timed_platform_crossing(design, request, report)
    if timed is not None:
        return timed, relations, report
    sequence = all(pattern.search(request) for pattern in (SIT, STOP, RISE, GRIP, OPEN, EXIT))
    if not (CABIN.search(request) and (INTERIOR.search(request) or sequence)) or any(
        source_has_coordinates(request, row["position"], request) for row in design["subjects"]
    ):
        return design, relations, report

    result, links = deepcopy(design), deepcopy(relations)
    props = _layout_fixtures(result, links, request, generated, report)
    subjects, tracks = result["subjects"], result["tracks"]
    if not sequence:
        return result, links, report

    actors = [subject for subject in subjects if subject["kind"] == "human"]
    required = ("subway_floor", "subway_seat", "subway_strap", "subway_door")
    if len(actors) != 1 or any(not props.get(role) for role in required):
        report["issues"].append({"kind": "subway_exit_reference_unresolved"})
        return result, links, report

    actor = actors[0]
    ident = actor["id"]
    duration = result["scenes"][-1]["end"]
    floor, seat, strap, door = (props[role][0] for role in required)
    authored = [track for track in tracks if track["subject"] == ident and track["action"] != "idle"]
    if authored:
        door_track = next((track for track in authored if track["action"] == "open_door"
                           and track.get("target") == door["id"]), None)
        if door_track and not door.get("doorOpenDuration"):
            door.update(doorOpenAt=door_track["start"],
                        doorOpenDuration=round(door_track["end"] - door_track["start"], 6))
        return result, links, report

    state = actor.get("initialState") or {}
    other_supports = [link for link in links if link["subject"] == ident and
                      (link["kind"] != "supported_by" or link["target"] != seat["id"] or
                       link.get("scope") != "initial")]
    if (duration < 6 or len(tracks) + 6 > TRACK_LIMIT or len(props["subway_floor"]) != 1
            or len(props["subway_door"]) != 1 or TIMED.search(request) or other_supports
            or state.get("posture") not in (None, "sitting") or state.get("facingTarget")):
        report["issues"].append({"kind": "subway_exit_timeline_not_inferred"})
        return result, links, report

    level = support_top(floor)
    seat_start = [*seat["position"][:2], level]
    aisle_start = [seat_start[0], seat_start[1] + .58, level]
    grip = [*strap["position"][:2], strap["position"][2] + strap["size"][2] * .14]
    door_x, door_y = door["position"][:2]
    exit_position = [door_x, door_y + .71, level]
    waypoints = [[door_x - .43, aisle_start[1] + .6, level],
                 [door_x, door_y - .53, level]]
    door_start = _time(duration, .55)
    door_duration = min(.75, _time(duration, .10))
    door.update(doorOpenAt=door_start, doorOpenDuration=door_duration)
    grip_end = round(door_start + door_duration, 6)
    walk_start = round(grip_end + min(.23, duration * .04), 6)

    actor.update(position=seat_start, yaw=0, initialState={**state, "posture": "sitting", "facingTarget": None})
    _support(links, ident, seat["id"], "initial", request)
    _support(links, seat["id"], floor["id"], "entire", request)

    stop = _time(duration, .19)
    rise_end = _time(duration, .32)
    step_end = _time(duration, .42)
    tracks.extend([
        _track(ident, "sit", 0, stop, seat_start, target=seat["id"], initialPosture=True),
        _track(ident, "stand_up", stop, rise_end, seat_start),
        _track(ident, "walk", rise_end, step_end, aisle_start,
               motionPath=[[seat_start[0], seat_start[1] + .31, level]]),
        _track(ident, "reach", step_end, grip_end, aisle_start, target=strap["id"],
               hand="right", handPosition=grip),
        _track(ident, "lower_arms", grip_end, walk_start, aisle_start, hand="right"),
        _track(ident, "walk", walk_start, _time(duration, .99), exit_position,
               motionPath=waypoints),
    ])
    windows = props.get("window", [])
    if windows and TRAVEL.search(request):
        _subway_exterior(result, windows[0], stop, report)
    tracks.sort(key=lambda track: track["start"])

    if len(result["scenes"]) == 1 and not CAMERA.search(request):
        camera = result["scenes"][0]["camera"]
        focus = [ident, seat["id"], strap["id"], door["id"]]
        camera.update(framing="wide", movement="locked", focus=focus, azimuth=18,
                      end_azimuth=18, elevation=10,
                      directionPolicy={"reference": "world", "view": "any", "allowOcclusion": False})
    report["changes"].append({"id": ident, "reason": "subway_seat_stop_grip_exit", "stop": stop,
                              "door": door["id"], "doorOpenAt": door_start, "doorOpenEnd": grip_end})
    return result, links, report
