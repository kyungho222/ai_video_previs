"""Compile connected, rectangular rooms into the existing spatial stage contract."""

from collections import defaultdict, deque
from itertools import combinations

from .space import identifier, validate_space, vector

_SIDES = {'west': (0, -1), 'east': (0, 1), 'south': (1, -1), 'north': (1, 1)}
_WALL = .12


def _translate_box(rect, offset):
    return [round(value + offset[i % 2], 6) for i, value in enumerate(rect)]


def _edge(rect, side):
    axis, sign = _SIDES[side]
    return rect[axis + (2 if sign > 0 else 0)]


def _room_offsets(rooms, links):
    adjacency = {key: [] for key in rooms}
    for link in links:
        adjacency[link['from']].append((link, 1))
        adjacency[link['to']].append((link, -1))
    root = next(iter(rooms))
    origins = {root: [0, 0]}
    pending = deque([root])
    while pending:
        room = pending.popleft()
        for link, direction in adjacency[room]:
            a, b = link['from'], link['to']
            axis, sign = _SIDES[link['side']]
            across = 1 - axis
            ra, rb = rooms[a]['bounds'], rooms[b]['bounds']
            reverse = next(side for side, pair in _SIDES.items() if pair == (axis, -sign))
            delta = [0, 0]
            delta[axis] = _edge(ra, link['side']) - _edge(rb, reverse)
            delta[across] = (ra[across] + ra[across + 2] - rb[across] - rb[across + 2]) / 2 + link.get('offset', 0)
            other = b if direction == 1 else a
            proposed = [round(x + direction * move, 6) for x, move in zip(origins[room], delta)]
            if other in origins:
                if origins[other] != proposed:
                    raise ValueError(f"Inconsistent room connection: {link['id']}.")
            else:
                origins[other] = proposed
                pending.append(other)
    if len(origins) != len(rooms):
        raise ValueError('All connected rooms must be reachable from the first room.')
    return origins


def _seams(rooms, legs):
    for a, b in combinations(rooms, 2):
        ra, rb = rooms[a], rooms[b]
        intersections = [min(ra[axis + 2], rb[axis + 2]) - max(ra[axis], rb[axis]) for axis in (0, 1)]
        if min(intersections) > 0:
            raise ValueError(f'Room interiors overlap: {a}, {b}.')
    for link in legs:
        ra, rb = rooms[link['from']], rooms[link['to']]
        axis, _ = _SIDES[link['side']]
        cross = 1 - axis
        low, high = max(ra[cross], rb[cross]), min(ra[cross + 2], rb[cross + 2])
        width = link['width']
        if high - low < width + 2 * _WALL:
            raise ValueError(f"Opening is wider than its shared wall: {link['id']}.")
        plane = _edge(ra, link['side'])
        mid = (low + high) / 2
        start, finish = [0, 0], [0, 0]
        start[axis] = finish[axis] = plane
        start[cross], finish[cross] = mid - width / 2, mid + width / 2
        yield {**link, 'from': start, 'to': finish, 'spaces': [link['from'], link['to']],
               'kind': 'door', 'evidence': link.get('evidence', 'inferred')}


def _partition_walls(segments):
    for (axis, plane, height), intervals in sorted(segments.items()):
        joined = []
        for left, right in sorted(intervals):
            if joined and left <= joined[-1][1]:
                joined[-1][1] = max(right, joined[-1][1])
            else:
                joined.append([left, right])
        for left, right in joined:
            rect = [left, plane - _WALL / 2, right, plane + _WALL / 2]
            if axis == 0:
                rect = [rect[1], rect[0], rect[3], rect[2]]
            yield {'rect': rect, 'height': height, 'evidence': 'inferred'}


def connected_space(value):
    """Resolve relative room placement once; leave ordinary single spaces unchanged."""
    if 'rooms' not in value:
        return value
    if value.get('version') != 1 or not identifier(value.get('id')):
        raise ValueError('Connected spaces require version 1 and a stable ID.')
    room_list, links = value.get('rooms'), value.get('connections')
    if not isinstance(room_list, list) or not 2 <= len(room_list) <= 8 or not isinstance(links, list) or len(links) > 16:
        raise ValueError('Expected 2–8 rooms and at most 16 links.')
    rooms = {room['id']: room for room in room_list}
    if len(rooms) != len(room_list):
        raise ValueError('Room IDs must be unique.')
    for room in rooms.values():
        validate_space(room)
    if not links or len({link.get('id') for link in links}) != len(links):
        raise ValueError('Shared opening IDs must be unique.')
    for link in links:
        a, b = link.get('from'), link.get('to')
        if (not identifier(link.get('id')) or a not in rooms or b not in rooms or a == b
                or link.get('side') not in _SIDES or not vector([link.get('width'), link.get('offset', 0)], 2)
                or link['width'] <= 0 or not vector(link.get('vertical'), 2)
                or not 0 <= link['vertical'][0] < link['vertical'][1] <= min(rooms[a]['height'], rooms[b]['height'])):
            raise ValueError('Shared openings require two different rooms, a wall side, width and vertical span.')
    offsets = _room_offsets(rooms, links)
    rectangles = {key: _translate_box(room['bounds'], offsets[key]) for key, room in rooms.items()}
    opening_rows = list(_seams(rectangles, links))
    floor = [min(r[0] for r in rectangles.values()), min(r[1] for r in rectangles.values()),
             max(r[2] for r in rectangles.values()), max(r[3] for r in rectangles.values())]
    floor = [floor[0] - _WALL, floor[1] - _WALL, floor[2] + _WALL, floor[3] + _WALL]
    fixtures, walls, marks, areas = [], [], {}, {}
    partitions = defaultdict(list)
    ids = {link['id'] for link in links} | set(rooms)

    def place(point, offset):
        return [round(x + origin, 6) for x, origin in zip(point, offset)]

    def claim(key):
        if key in ids:
            raise ValueError(f'Reused ID in connected space: {key}.')
        ids.add(key)

    for key, room in rooms.items():
        origin, rect = offsets[key], rectangles[key]
        for fixture in room['fixtures']:
            claim(fixture['id'])
            row = {**fixture, 'center': place(fixture['center'], origin)}
            if 'approach' in fixture:
                row['approach'] = place(fixture['approach'], origin)
            fixtures.append(row)
        for name, point in room['zones'].items():
            claim(name)
            marks[name] = place(point, origin)
        for name, area in room.get('walkableAreas', {}).items():
            claim(name)
            areas[name] = _translate_box(area, origin)
        for opening in room.get('openings', ()):
            claim(opening['id'])
            opening_rows.append({**opening, 'from': place(opening['from'], origin), 'to': place(opening['to'], origin)})
        for wall in room.get('walls', ()):
            claim(wall['id'])
            walls.append({**wall, 'rect': _translate_box(wall['rect'], origin),
                          'height': wall.get('height', room['height'])})
        if room.get('kind') == 'exterior':
            continue
        for side, (axis, _) in _SIDES.items():
            cross = 1 - axis
            partitions[axis, _edge(rect, side), room['height']].append((rect[cross], rect[cross + 2]))
    for index, wall in enumerate(_partition_walls(partitions)):
        ident = f'partition_{index + 1}'
        while ident in ids:
            ident += '_'
        claim(ident)
        walls.append({'id': ident, **wall})
    return {'id': value['id'], 'kind': value.get('kind', 'interior'), 'summary': value['summary'],
            'bounds': floor, 'height': max(room['height'] for room in rooms.values()),
            'zones': marks, 'walkableAreas': {**rectangles, **areas}, 'roomBounds': rectangles,
            'fixtures': fixtures, 'walls': walls, 'openings': opening_rows,
            'roomConnections': [{**link, 'aperture': [opening['from'], opening['to']]}
                                for link, opening in zip(links, opening_rows)]}
