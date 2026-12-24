"""Map direction selections to existing motion tracks and check their preconditions."""

from dataclasses import dataclass
import math

from ...resources.scene_motion import human_pose, sample_track
from ...scene.scene_ownership import proxy_pickup_reachable
from .space import stays_in_rooms, blockers, crosses, inside, resolve_travel, route

ACTOR_RADIUS = .24


@dataclass(frozen=True)
class Action:
    track: str
    channel: str
    posture: tuple = ()
    after: str | None = None
    target: str = "none"


ACTIONS = {
    "stand": Action("idle", "posture", ("standing",)),
    "sit": Action("sit", "posture", ("standing",), "sitting", "seat"),
    "lie_down": Action("lie_down", "posture", ("standing",), "lying_down", "bed"),
    "stand_up": Action("stand_up", "posture", ("sitting", "lying_down"), "standing"),
    "walk": Action("walk", "movement", ("standing",), target="mark"),
    "run": Action("run", "movement", ("standing",), target="mark"),
    "stop": Action("idle", "movement"),
    "turn_body": Action("turn", "movement", target="look"),
    "turn_head": Action("turn", "gaze", target="look"),
    "look_at": Action("turn", "gaze", target="look"),
    "raise_hand": Action("raise_hand", "gesture"),
    "lower_hand": Action("lower_arms", "gesture"),
    "pick_up": Action("hold", "gesture", target="prop"),
    "hold": Action("hold", "gesture", target="prop"),
    "put_down": Action("hold", "gesture", target="surface"),
}

MODULES = {
    "posture": ("stand", "sit", "lie_down", "stand_up"),
    "movement": ("walk", "run"),
    "orientation": ("turn_body", "turn_head", "look_at"),
    "contact": ("pick_up", "hold", "put_down"),
    "state": ("stop",),
    "gesture": ("raise_hand", "lower_hand"),
}
ACTION_MODULE = {action: module for module, actions in MODULES.items() for action in actions}
STATE_ACTIONS = {"stand", "stop", "hold"}
CORE_MODULES = {"posture", "movement"}


def blocking_action(row):
    """Use the existing operation for known actions and an explicit facet for open-ended intent."""
    authored = row["action"]
    return authored if authored in ACTIONS else row.get("blockingAction")


def preview_profile(row, shots=()):
    operation = blocking_action(row)
    module = ACTION_MODULE.get(operation)
    critical = row.get("preview") == "required" and (
        module in CORE_MODULES and operation not in STATE_ACTIONS or operation in ("stop", "turn_body"))
    focused = any(
        shot.get("framing") in ("close", "full")
        and row["subject"] in shot.get("focus", ())
        and (row.get("target") is None or row["target"] in shot["focus"])
        and shot["start"] < row["end"] and row["start"] < shot["end"]
        for shot in shots
    )
    if module is None or row.get("preview") == "delegate":
        level = 0
    elif focused and module in ("contact", "gesture"):
        level = 3
    elif module in CORE_MODULES and operation not in STATE_ACTIONS:
        level = 2
    else:
        level = 1
    return {"operation": operation, "module": module, "level": level, "criticalBlocking": critical}


POSTURE_TIMES = {"sit": (.35, .75), "lie_down": (.65, 1.2), "stand_up": (.45, .9)}


def motion_timing(decisions):
    results = []
    for decision in decisions:
        row = decision["selection"]
        action, path = decision["preview"]["operation"], decision["path"]
        stationary = False
        if action in ("walk", "run"):
            distance = sum(math.dist(a, b) for a, b in zip(path, path[1:]))
            stationary = distance <= .04
            limit, preferred = (2.5, 1.4) if action == "walk" else (6.0, 3.2)
            minimum, recommended = max(1 / 24, distance / limit), max(1 / 24, distance / preferred)
        else:
            minimum, recommended = POSTURE_TIMES.get(action, (1 / 24, 1 / 24))
        seconds = row["end"] - row["start"]
        results.append({"actionId": row["id"], "availableSeconds": seconds, "minimumSeconds": minimum,
                        "recommendedSeconds": recommended, "preview": row["preview"],
                        "criticalBlocking": decision["preview"]["criticalBlocking"],
                        "status": ("no_translation" if stationary else "infeasible" if seconds + 1e-6 < minimum
                                   else "compressed" if seconds + 1e-6 < recommended else "within_budget")})
    return results


def yaw_toward(origin, point, fallback):
    dx, dy = point[0] - origin[0], point[1] - origin[1]
    return math.degrees(math.atan2(-dx, dy)) if dx or dy else fallback


def compile_actions(space, subjects, selections, *, shots=()):
    by_id = {row["id"]: row for row in subjects}
    fixtures = {row["id"]: row for row in space["fixtures"]}
    states = {key: {"position": row["position"][:], "yaw": row["yaw"],
                    "posture": "standing", "support": None}
              for key, row in by_id.items() if row["kind"] == "human"}
    props = {key: row["position"][:] for key, row in by_id.items() if row["kind"] == "prop"}
    holdings, busy, tracks, decisions, delegation, profiles = {}, [], [], [], [], {}
    for action in sorted(selections, key=lambda row: row["start"]):
        profile = preview_profile(action, shots)
        verb, subject, target = profile["operation"], action["subject"], action.get("target")
        if subject not in states:
            raise ValueError(f"Unknown human subject: {subject}.")
        if "id" in action:
            profiles[action["id"]] = profile
        if profile["level"] == 0:
            delegation.append(action)
            continue
        entry = ACTIONS[verb]
        state = states[subject]
        start, end = action["start"], action["end"]
        if entry.posture and state["posture"] not in entry.posture:
            raise ValueError(f"{subject}: {verb} requires {entry.posture}.")
        for actor, other, left, right in busy:
            channels = {entry.channel, other.channel}
            contact_while_moving = (channels == {"movement", "gesture"}
                                    and bool({entry.target, other.target} & {"prop", "surface"}))
            if (actor == subject and start < right and left < end
                    and (other.channel == entry.channel or channels == {"movement", "posture"}
                         or contact_while_moving)):
                raise ValueError(f"{subject}: simultaneous {other.channel} and {entry.channel} conflict.")
        def current_state():
            return {**state, "heldProps": {hand: prop for (actor, hand), prop in holdings.items() if actor == subject}}

        before = current_state()
        origin, yaw = state["position"], state["yaw"]
        track = {"start": start, "end": end, "subject": subject, "target": None,
                 "position": origin, "yaw": yaw, "action": entry.track, "channel": entry.channel}
        path = []
        if entry.target == "mark":
            if action.get("goal") is not None:
                try:
                    path = resolve_travel(space, origin, action["goal"], ACTOR_RADIUS, end - start,
                                          6.0 if verb == "run" else 2.5)
                except ValueError as error:
                    raise ValueError(f"{action['id']}: {error}") from error
                goal = path[-1]
            else:
                if target not in space["zones"]:
                    raise ValueError(f"Unknown destination mark: {target}.")
                goal = [*space["zones"][target], 0]
                path = route(space, origin, goal, ACTOR_RADIUS, (state["support"],))
            yaw = yaw_toward(path[-2], goal, yaw)
            track.update(position=goal, yaw=yaw)
            if (action.get("goal") or {}).get("relation") == "near":
                track["target"] = action["goal"]["targetId"]
            if path[1:-1]:
                track["motionPath"] = path[1:-1]
            state.update(position=goal, yaw=yaw, support=None)
        elif entry.target in ("seat", "bed"):
            fixture = fixtures.get(target, {})
            if fixture.get("support") != entry.target or "approach" not in fixture:
                raise ValueError(f"{verb} requires a registered {entry.target} with an approach mark.")
            if math.dist(origin[:2], fixture["approach"]) > .35:
                raise ValueError(f"{subject} must reach the approach mark before {verb}.")
            goal = [*fixture["center"], 0]
            route(space, origin, goal, ACTOR_RADIUS, (target,))
            yaw = fixture.get("yaw", 0)
            track.update(position=goal, yaw=yaw, target=target)
            state.update(position=goal, yaw=yaw, support=target)
        elif verb == "stand_up":
            support = state["support"]
            goal = [*fixtures[support]["approach"], 0]
            path = route(space, origin, goal, ACTOR_RADIUS, (support,))
            if len(path) == 2:
                path.insert(1, [(a + b) / 2 for a, b in zip(origin, goal)])
            # The seat is the incoming support. The output track ends on the floor.
            track.update(position=goal, motionPath=path[1:-1])
            state.update(position=goal, support=None)
        elif entry.target == "look":
            if target == "camera":
                if verb == "turn_body":
                    raise ValueError("Body rotation needs a world target. Use look_at for camera gaze.")
                track.update(action="look_forward", target="camera", faceCamera=True, bodyPart="head")
            elif target in space["zones"]:
                target_position = space["zones"][target]
                heading = yaw_toward(origin, target_position, yaw)
                if verb != "turn_body":
                    raise ValueError("A gaze requires a visible object or camera rather than a floor mark.")
                state["yaw"] = heading
                track["yaw"] = heading
            elif target in by_id and target != subject:
                target_position = states[target]["position"] if target in states else props.get(target)
                track.update(target=target, tracking="continuous",
                             bodyPart="body" if verb == "turn_body" else "head")
                if verb == "turn_body":
                    state["yaw"] = yaw_toward(origin, target_position, yaw)
                    track["yaw"] = state["yaw"]
            else:
                raise ValueError(f"Unknown look target: {target}.")
        elif entry.target in ("prop", "surface"):
            hand = action.get("hand")
            if hand is None:
                matching = [side for (owner, side), item in holdings.items()
                            if owner == subject and (target == item if verb == "hold" else verb == "put_down")]
                hand = matching[0] if len(matching) == 1 else "right"
                if (verb == "pick_up" and (subject, hand) in holdings
                        and (subject, "left") not in holdings and target in props
                        and state["posture"] == "standing"):
                    pose = human_pose({"action": "idle", "phase": 0, "seconds": 0})
                    if proxy_pickup_reachable(origin, pose["joints"]["L_Shoulder"], yaw,
                                              props[target], by_id[target]):
                        hand = "left"
            if hand not in ("left", "right"):
                raise ValueError("A pickup or placement requires one valid hand.")
            if verb == "put_down" and action.get("hand") is None and len(matching) > 1:
                raise ValueError(f"{subject}: identify the hand or prop to place.")
            held = holdings.get((subject, hand))
            if verb == "pick_up":
                if (target not in props or target in fixtures or held or target in holdings.values()
                        or math.dist(origin[:2], props[target][:2]) > .75):
                    raise ValueError(f"{subject} cannot reach or pick up {target} with {hand}.")
                holdings[subject, hand] = target
            elif verb == "hold" and target != held:
                raise ValueError(f"{subject} is not holding {target} with {hand}.")
            elif verb == "put_down":
                surface = fixtures.get(target, {})
                if not held or surface.get("support") != "surface" or math.dist(origin[:2], surface["center"]) > .75:
                    raise ValueError(f"{subject} cannot place an object on {target} with {hand}.")
                track.update(ownership="release", releaseTarget=target)
                props[held] = [*surface["center"], surface["size"][2]]
                del holdings[subject, hand]
                target = held
            track.update(target=target, hand=hand)
        elif verb == "raise_hand":
            track["hand"] = action.get("hand") or "right"
        if entry.after:
            state["posture"] = entry.after
        busy.append((subject, entry, start, end))
        tracks.append(track)
        after = current_state()
        decisions.append({"selection": action, "preview": profile, "before": before, "after": after, "path": path,
                          **({"resolvedGoal": path[-1]} if path and action.get("goal") else {}),
                          "heldProps": after["heldProps"]})
    return {"tracks": tracks, "decisions": decisions, "delegated": delegation, "previewProfiles": profiles}


def check_paths(space, plan, duration, *, evaluated_positions=None):
    actors = [row["id"] for row in plan["subjects"] if row["kind"] == "human"]
    fixtures = {row["id"]: row for row in space["fixtures"]}
    issues = set()
    previous = {}
    for frame in range(round(duration * 24) + 1):
        time = frame / 24
        samples = {actor: sample_track(plan, actor, time) for actor in actors}
        if evaluated_positions is not None:
            evaluated = evaluated_positions[min(frame, len(evaluated_positions) - 1)]
            for actor, state in samples.items():
                state["position"] = evaluated[actor]
        for actor, state in samples.items():
            point = state["position"]
            prior = previous.get(actor, state)
            exempt = {row.get(key) for row in (state, prior) for key in ("target", "postureTarget")
                      if row.get("action") in ("sit", "lie_down", "stand_up") and row.get(key) in fixtures}
            room_bounds = space.get("roomBounds")
            if (not inside(point, space["bounds"], ACTOR_RADIUS)
                    or room_bounds and not stays_in_rooms(prior["position"], point, room_bounds.values())
                    or any(crosses(prior["position"], point, rect)
                           for rect in blockers(space, ACTOR_RADIUS, exempt))):
                issues.add(("fixture_or_boundary", actor))
        for index, left in enumerate(actors):
            for right in actors[index + 1:]:
                if math.dist(samples[left]["position"][:2], samples[right]["position"][:2]) < ACTOR_RADIUS * 2:
                    issues.add(("actor_overlap", left, right))
        previous = samples
    return {"samples": round(duration * 24) + 1, "issues": sorted(issues)}
