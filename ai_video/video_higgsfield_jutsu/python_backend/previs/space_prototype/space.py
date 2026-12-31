"""Measured-in-proxy-space layout and deterministic pedestrian routing."""

import math
import re


def identifier(value):
    return isinstance(value, str) and re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,47}", value)


def vector(value, length):
    return (isinstance(value, list) and len(value) == length
            and all(type(item) in (int, float) and math.isfinite(item) for item in value))


def bounds(value):
    return vector(value, 4) and value[0] < value[2] and value[1] < value[3]


def inside(point, rect, margin=0):
    x, y = point[:2]
    return rect[0] + margin <= x <= rect[2] - margin and rect[1] + margin <= y <= rect[3] - margin


def footprint(fixture, margin=0):
    x, y = fixture["center"]
    width, depth, _ = fixture["size"]
    angle = math.radians(fixture.get("yaw", 0) % 180)
    c, s = abs(math.cos(angle)), abs(math.sin(angle))
    width, depth = width * c + depth * s, width * s + depth * c
    return [x - width / 2 - margin, y - depth / 2 - margin,
            x + width / 2 + margin, y + depth / 2 + margin]


def wall_sections(space):
    """Return physical wall boxes, leaving declared openings clear."""
    for wall in space.get("walls", ()):
        rect = wall["rect"]
        axis = int(rect[3] - rect[1] > rect[2] - rect[0])
        across = 1 - axis
        sections = [(rect[axis], rect[axis + 2], 0, wall.get("height", space["height"]))]
        for opening in space.get("openings", ()):
            start, end = opening["from"], opening["to"]
            if (not math.isclose(start[across], end[across], abs_tol=1e-6)
                    or not rect[across] <= start[across] <= rect[across + 2]):
                continue
            left, right = sorted((start[axis], end[axis]))
            bottom, top = opening["vertical"]
            remaining = []
            for x0, x1, z0, z1 in sections:
                lo, hi = max(left, x0), min(right, x1)
                low, high = max(bottom, z0), min(top, z1)
                if lo >= hi or low >= high:
                    remaining.append((x0, x1, z0, z1))
                    continue
                remaining.extend(row for row in (
                    (x0, lo, z0, z1), (hi, x1, z0, z1),
                    (lo, hi, z0, low), (lo, hi, high, z1),
                ) if row[0] < row[1] and row[2] < row[3])
            sections = remaining
        for start, end, low, high in sections:
            footprint = rect[:]
            footprint[axis], footprint[axis + 2] = start, end
            yield footprint, low, high


def physical_set_geometry(space):
    walls = []
    for rect, low, high in wall_sections(space):
        x0, y0, x1, y1 = rect
        walls.append({
            "center": [(x0 + x1) / 2, (y0 + y1) / 2, (low + high) / 2],
            "size": [x1 - x0, y1 - y0, high - low],
        })
    return {"floorBounds": space["bounds"], "walls": walls}


def blockers(space, clearance, exempt=()):
    return [footprint(fixture, clearance) for fixture in space["fixtures"]
            if fixture["id"] not in exempt and fixture.get("blocksMovement", True)] + [
        [x - clearance, y - clearance, right + clearance, top + clearance]
        for (x, y, right, top), low, _ in wall_sections(space) if low < 2
    ]


def _rectangle_interval(start, end, rect):
    """Return the span of a segment inside a closed rectangle."""
    lower, upper = 0, 1
    for axis in range(2):
        delta = end[axis] - start[axis]
        if delta == 0:
            if not rect[axis] <= start[axis] <= rect[axis + 2]:
                return None
            continue
        enter, exit_ = sorted(((rect[axis] - start[axis]) / delta,
                               (rect[axis + 2] - start[axis]) / delta))
        lower, upper = max(lower, enter), min(upper, exit_)
        if lower > upper:
            return None
    return lower, upper


def crosses(start, end, rect):
    return _rectangle_interval(start, end, rect) is not None


def stays_in_rooms(start, end, rooms):
    intervals = sorted(span for rect in rooms if (span := _rectangle_interval(start, end, rect)) is not None)
    last = 0
    for left, right in intervals:
        if left > last + 1e-6:
            return False
        last = max(last, right)
    return last >= 1 - 1e-6


def route(space, start, end, clearance, exempt=(), *, allow_clearance_exit=False):
    obstacles = blockers(space, clearance, exempt)
    rooms = tuple(space.get("roomBounds", {}).values())
    start_buffers = {}
    if allow_clearance_exit:
        # A valid standing root can be within a nearby fixture's buffer.
        # Permit leaving that buffer on the first edge without crossing its
        # physical footprint. Every subsequent edge uses the full clearance.
        start_buffers = {index: raw for index, (expanded, raw) in
                         enumerate(zip(obstacles, blockers(space, 0, exempt)))
                         if inside(start, expanded) and not inside(start, raw)}

    def allowed(a, b):
        if rooms and not stays_in_rooms(a, b, rooms):
            return False
        for index, rect in enumerate(obstacles):
            if not crosses(a, b, rect):
                continue
            if a is start and index in start_buffers and (
                    b is start or not inside(b, rect) and not crosses(a, b, start_buffers[index])):
                continue
            return False
        return True

    if (not inside(start, space["bounds"], clearance) or not allowed(start, start)
            or not inside(end, space["bounds"], clearance) or not allowed(end, end)):
        raise ValueError("Route endpoint is outside the walkable area.")
    if allowed(start, end):
        return [start, end]
    # Leave clearance for sampling and interpolation between frames at corners.
    epsilon = .08
    points = [start, end]
    # The route search is planar. Detour nodes on a level elevated support
    # must stay at that level. Ramps/stairs continue to own height changes.
    support_height = start[2] if len(start) == len(end) == 3 and abs(start[2] - end[2]) <= 1e-6 else 0
    for left, bottom, right, top in obstacles:
        for x in (left - epsilon, right + epsilon):
            for y in (bottom - epsilon, top + epsilon):
                point = [x, y, support_height]
                if inside(point, space["bounds"], clearance) and allowed(point, point):
                    points.append(point)
    distances, paths = {0: 0}, {0: [start]}
    pending = set(range(len(points)))
    while pending & distances.keys():
        current = min(pending & distances.keys(), key=lambda n: (distances[n], n))
        if current == 1:
            return paths[current]
        pending.remove(current)
        for target in sorted(pending):
            distance = distances[current] + math.dist(points[current], points[target])
            if distance < distances.get(target, math.inf) and allowed(points[current], points[target]):
                distances[target] = distance
                paths[target] = [*paths[current], points[target]]
    raise ValueError("No route with the required clearance.")


def validate_space(space):
    if not identifier(space.get("id")) or not bounds(space.get("bounds")):
        raise ValueError("A space requires an ID and ordered floor bounds.")
    if not isinstance(space.get("summary"), str) or not space["summary"].strip():
        raise ValueError("A space requires a layout summary for delivery.")
    if not vector([space.get("height")], 1) or space["height"] <= 0:
        raise ValueError("Space height must be positive.")
    if space.get("kind") not in ("interior", "exterior"):
        raise ValueError("Space kind must be interior or exterior.")
    fixtures = space["fixtures"]
    zones = space["zones"]
    ids = [row["id"] for row in fixtures]
    if len(ids) != len(set(ids)) or set(ids) & zones.keys() or not all(map(identifier, [*ids, *zones])):
        raise ValueError("Fixture and zone IDs must be unique identifiers.")
    if not all(inside(point, space["bounds"]) for point in zones.values() if vector(point, 2)):
        raise ValueError("A stage mark is outside the space.")
    if not all(vector(point, 2) for point in zones.values()):
        raise ValueError("A stage mark must have two coordinates.")
    for ident, area in space.get("walkableAreas", {}).items():
        if (not identifier(ident) or not bounds(area) or not inside(area[:2], space["bounds"])
                or not inside(area[2:], space["bounds"])):
            raise ValueError(f"Invalid walkable area: {ident}.")
    for fixture in fixtures:
        if (fixture.get("evidence") not in ("observed", "inferred") or not fixture.get("label")
                or not vector(fixture.get("center"), 2) or not vector(fixture.get("size"), 3)
                or min(fixture["size"]) <= 0 or fixture.get("yaw", 0) not in (0, 90, 180, 270)):
            raise ValueError(f"Invalid fixture {fixture['id']}.")
        base = fixture.get("baseHeight", 0)
        if ("baseHeight" in fixture and (not vector([base], 1) or base < 0
                                         or base + fixture["size"][2] > space["height"] + 1e-6)):
            raise ValueError(f"Invalid fixture height: {fixture['id']}.")
        rect = footprint(fixture)
        if not inside(rect[:2], space["bounds"]) or not inside(rect[2:], space["bounds"]):
            raise ValueError(f"Fixture outside the layout: {fixture['id']}.")
        if (approach := fixture.get("approach")) is not None:
            if not vector(approach, 2) or not inside(approach, space["bounds"]):
                raise ValueError(f"Invalid approach mark for {fixture['id']}.")
    for wall in space.get("walls", []):
        if not bounds(wall.get("rect")) or wall.get("evidence") not in ("observed", "inferred"):
            raise ValueError("A wall needs an ordered footprint and evidence.")
        height = wall.get("height", space["height"])
        if not vector([height], 1) or not 0 < height <= space["height"]:
            raise ValueError("A wall needs a valid height.")
        if not inside(wall["rect"][:2], space["bounds"]) or not inside(wall["rect"][2:], space["bounds"]):
            raise ValueError("A wall is outside the space.")
    for opening in space.get("openings", []):
        if (not identifier(opening.get("id")) or opening.get("kind") not in ("door", "window")
                or opening.get("evidence") not in ("observed", "inferred")
                or not vector(opening.get("from"), 2) or not vector(opening.get("to"), 2)
                or not inside(opening["from"], space["bounds"]) or not inside(opening["to"], space["bounds"])
                or math.dist(opening["from"], opening["to"]) < .2
                or not vector(opening.get("vertical"), 2)
                or not 0 <= opening["vertical"][0] < opening["vertical"][1] <= space["height"]):
            raise ValueError("Invalid door or window opening.")
    return {"location": space["id"], "fixtures": ids, "metricScale": "estimated",
            "inferred": [f["id"] for f in fixtures if f["evidence"] == "inferred"]
            + [row["id"] for key in ("walls", "openings")
               for row in space.get(key, []) if row["evidence"] == "inferred"]}


def resolve_travel(space, origin, goal, clearance, seconds, speed_limit):
    """Resolve a registered goal and keep every segment on the requested plane."""
    relation, target = goal["relation"], goal["targetId"]
    if relation == "near":
        fixture = next((row for row in space["fixtures"] if row["id"] == target), {})
        destination = fixture.get("approach")
    else:
        destination = space["zones"].get(target) if relation in ("at", "along") else None
    if destination is None:
        raise ValueError("goal_unresolved: no registered destination for the requested relation.")
    area = goal.get("viaAreaId")
    if relation == "along" and area is None:
        raise ValueError("goal_unresolved: along requires a registered walkable area.")
    waypoint = None
    if area is not None:
        rectangle = space.get("walkableAreas", {}).get(area)
        if rectangle is None:
            raise ValueError("goal_unresolved: unknown walkable area.")
        if space.get("roomBounds") and relation == "at":
            waypoint = rectangle
        else:
            space = {**space, "bounds": rectangle}
    try:
        endpoint = [*destination, 0]
        path = route(space, origin, endpoint, clearance)
        if waypoint and not any((span := _rectangle_interval(a, b, waypoint)) is not None and span[1] - span[0] > 1e-6
                                for a, b in zip(path, path[1:])):
            mark = [(waypoint[0]+waypoint[2])/2, (waypoint[1]+waypoint[3])/2, 0]
            path = route(space, origin, mark, clearance) + route(space, mark, endpoint, clearance)[1:]
    except ValueError as error:
        raise ValueError(f"path_unreachable: {error}") from error
    distance = sum(math.dist(a, b) for a, b in zip(path, path[1:]))
    if distance <= .04:
        raise ValueError("path_unreachable: the goal would leave the actor at the origin.")
    if distance > seconds * speed_limit + 1e-6:
        raise ValueError("insufficient_time: the valid path exceeds the movement window.")
    return path
