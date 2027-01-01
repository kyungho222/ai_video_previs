"""Resolve a source-backed move into an exterior dead end."""

import math
import re

from ..scene.scene_execution_audit import source_locomotion_events
from ..scene.scene_intent import _camera_source_lines, source_floor_seat_evidence, source_scene_sections
from ..resources.scene_motion import face_camera_yaw
from ..resources.scene_props import scene_prop_key


def place_exterior_dead_end(proposal, areas, bounds, primary, plan, fixtures, source):
    if areas[primary]['kind'] != 'exterior':
        return None
    def terminal_quote(text):
        return (re.search(r'막다른|dead[ -]end|cul-de-sac', text, re.I)
                and re.search(r'들어서|들어가|진입|\benter|\binto', text, re.I))

    cards = source_scene_sections(source)
    destinations = [row for row in areas.values() if row['id'] != primary and row['kind'] == 'exterior'
                    and row['sourceQuote'] and row['sourceQuote'] in source and terminal_quote(row['sourceQuote'])]
    subjects = {row['id']: row for row in plan['subjects']}
    inferred_wall = None
    if not destinations and len(areas) == 1 and len(cards) > 1:
        # A model may combine an exterior and its terminal segment into one area.
        # Derive the segment only when the source supplies both travel and back support.
        from .spatial_integration import source_backrests

        terminal = [clause.strip() for clause in re.split(r'[.!?。\n]', cards[0]['text']) if terminal_quote(clause)]
        wall_ids = {wall['id'] for quote in source_floor_seat_evidence(cards[1]['text'], subjects.values()).values()
                    for wall in source_backrests(subjects.values(), quote)}
        if len(terminal) == len(wall_ids) == 1:
            inferred_wall = next(iter(wall_ids))
            destinations = [{'id': f'{primary}_terminal', 'sourceQuote': terminal[0], 'kind': 'exterior',
                             'label': terminal[0]}]
    if len(destinations) != 1 or destinations[0]['id'] in bounds:
        return None
    destination = destinations[0]
    terminal_walls = {row['objectId'] for row in proposal['environment'] if row['area'] == destination['id']
                      and row['objectId'] in subjects and scene_prop_key(subjects[row['objectId']]) == 'wall'}
    if inferred_wall:
        terminal_walls.add(inferred_wall)
    events = [row for row in source_locomotion_events(source, plan['subjects'])
              if row['sourceCard'] < len(cards) and destination['sourceQuote'] in cards[row['sourceCard']]['text']]
    if len(events) != 1 or len(terminal_walls) != 1:
        return None
    event = events[0]
    actor = subjects[event['subject']]
    card = event['sourceCard']
    if card != 0:  # A later entrance requires an already resolved connection from the prior set.
        return None
    shots = [row for index, row in enumerate(plan['scenes']) if row.get('sourceCard', index) == card]
    if not shots:
        return None
    start, end = shots[0]['start'], shots[-1]['end']
    authored = cards[card].get('range')
    if end - start < 1.5 or (authored and any(abs(a - b) > 1 / 24 for a, b in zip(authored, (start, end)))):
        return None
    wall = subjects[next(iter(terminal_walls))]
    if wall.get('geometryLocked'):
        return None

    def move_fixture(row, x, y):
        row['position'] = [x, y, row['position'][2]]
        for fixture in fixtures:
            if fixture['id'] == row['id']:
                fixture['center'] = [x, y]

    street = bounds[primary]
    x = (street[0] + street[2]) / 2
    entry = street[3]
    speed = 2.6 if event['action'] == 'run' else 1.3
    distance = min(8., (end - start) * speed)
    origin = [x, entry - distance * .42, 0.]
    finish = [x, origin[1] + distance, 0.]
    terminal = finish[1] + .50
    bounds[destination['id']] = [x - 2.3, entry, x + 2.3, terminal + .25]
    move_fixture(wall, x, terminal)
    wall['yaw'] = 0.
    for fixture in fixtures:
        ident = fixture['id']
        if ident == wall['id'] or fixture['size'][2] < .35 or subjects[ident].get('geometryLocked'):
            continue
        fx, fy = fixture['center']
        half_x, half_y = (size / 2 for size in fixture['size'][:2])
        if abs(fx - x) < half_x + 1.1 and origin[1] - half_y <= fy <= terminal + half_y:
            side = -1 if fx < x else 1
            move_fixture(subjects[ident], x + side * (half_x + 1.35), min(fy, entry - half_y - .20))
    for fixture in fixtures:
        fx, fy = fixture['center']
        width, depth = fixture['size'][:2]
        street[0] = min(street[0], fx - width / 2 - .2)
        street[2] = max(street[2], fx + width / 2 + .2)
        street[1] = min(street[1], fy - depth / 2 - .2)

    route_yaw = face_camera_yaw(origin, finish, actor["yaw"])
    actor.update(position=origin, yaw=route_yaw)
    movements = ('walk', 'run', 'move', 'idle')
    kept = []
    actor_departure = min((row['start'] for row in plan['tracks'] if row['subject'] == actor['id']
                           and row['start'] >= end and row['action'] in ('walk', 'run', 'move')), default=math.inf)
    for track in plan['tracks']:
        if track['subject'] == actor['id']:
            if start <= track['start'] < end and track['action'] in movements:
                continue
            if end <= track['start'] < actor_departure:
                track['position'] = finish[:]
                seat_card = track.get('sourceCard')
                if (track['action'] == 'sit' and track.get('target') in (None, wall['id'])
                        and type(seat_card) is int and 0 <= seat_card < len(cards)
                        and actor['id'] in source_floor_seat_evidence(cards[seat_card]['text'], subjects.values())):
                    track['target'] = None
                    track['yaw'] = face_camera_yaw(wall['position'], finish, track['yaw'])
        kept.append(track)
    kept.append(dict(subject=actor['id'], action=event['action'], channel='movement', start=start, end=end,
                     position=finish, motionPath=[[x, entry, 0.]], yaw=route_yaw, target=None,
                     sourceCard=card, sourceBeat=shots[0].get('sourceBeat', card)))
    for shot in shots:
        shot['camera'].update(focus=[actor['id']], movement='track')

    approaches = [row for row in kept if row.get('target') == actor['id'] and row['subject'] != actor['id']
                  and row['action'] in ('walk', 'move') and row['start'] >= end
                  and subjects[row['subject']]['kind'] == 'human']
    result = {'area': destination['id'], 'subject': actor['id'], 'interval': [start, end],
              'entry': [x, entry, 0.], 'destination': finish, 'wall': wall['id'],
              **({'sourceInferred': True, 'sourceQuote': destination['sourceQuote']} if inferred_wall else {})}
    if len(approaches) == 1:
        approach = approaches[0]
        follower = subjects[approach['subject']]
        stop_distance = max(.85, min(1.4, float((approach.get('motion') or {}).get('distance') or 1.)))
        stop = [x, finish[1] - stop_distance, 0.]
        approach_start = min(entry, stop[1] - .55)
        follower_origin = [x, approach_start, 0.]
        approach_yaw = face_camera_yaw(follower_origin, stop, follower['yaw'])
        follower.update(position=follower_origin, yaw=approach_yaw)
        shot_end = next((row['end'] for row in plan['scenes'] if row['start'] <= approach['start'] < row['end']),
                        approach['end'])
        departure = min((row['start'] for row in kept if row is not approach and row['subject'] == follower['id']
                         and row['start'] >= approach['end'] and row['action'] in ('walk', 'run', 'move')),
                        default=math.inf)
        stop_time = min(shot_end, departure,
                        max(approach['end'], approach['start'] + (stop[1] - approach_start) / 1.55))
        approach.update(end=stop_time, position=stop, yaw=approach_yaw)
        approach.pop('motion', None)
        approach.pop('motionPath', None)
        for track in kept:
            if (track['subject'] == follower['id'] and track['action'] == 'idle'
                    and approach['start'] < track['start'] < stop_time):
                track['start'] = stop_time
            if track['subject'] == follower['id'] and stop_time <= track['start'] < departure:
                track['position'] = stop[:]
        kept = [track for track in kept if track['end'] - track['start'] >= 1 / 24 - 1e-9]
        for shot in plan['scenes']:
            shot_card = shot.get('sourceCard')
            if type(shot_card) is int and 0 <= shot_card < len(cards) and _camera_source_lines(cards[shot_card]['text']):
                continue
            if shot['start'] <= stop_time < shot['end'] or abs(shot['start'] - shot_end) < 1e-6:
                shot['camera'].update(focus=[actor['id'], follower['id']], framing='medium')
        result['approach'] = {'subject': follower['id'], 'interval': [approach['start'], stop_time],
                              'destination': stop, 'distance': math.dist(stop[:2], finish[:2])}
    plan['tracks'] = sorted(kept, key=lambda row: row['start'])
    return result


_TRAVEL = {'walk', 'run', 'move'}
_FOLLOW = re.compile(r'뒤(?:를\s*따라|따르|따른|따라)|따라(?:간|가)|\b(?:follow\w*|walk behind)\b', re.I)
_DESCENT = re.compile(r'내려(?:가|간|오|온|서)|하산|\b(?:descend\w*|downhill|walks? down)\b', re.I)


def bind_exterior_travel(direction, semantic, source, authored_events):
    """Keep verified outdoor destinations separate from physical object IDs."""
    from ..scene.scene_execution_links import _mentions_entity
    from ..scene.scene_intent import source_quote_match

    if not isinstance(semantic, dict):
        return []
    areas = {row['id']: row for row in semantic.get('areas', ()) if row['kind'] == 'exterior'}
    subjects = {row['id']: row for row in direction.get('subjects', ())}
    people = {key for key, row in subjects.items() if row['kind'] == 'human'}
    cards = source_scene_sections(source)
    bindings = []
    for beat in direction.get('beats', ()):
        card = beat.get('card')
        if type(card) is not int or not 0 <= card < len(cards):
            continue
        for move in beat.get('actions', ()):
            actor, area = move.get('subject'), move.get('target')
            if actor not in people or area not in areas or area in subjects or move.get('action') not in _TRAVEL:
                continue
            events = [event for event in authored_events if event.get('sourceCard') == card
                      and isinstance(event.get('eventId'), str)
                      and source_quote_match(event.get('sourceQuote'), cards[card]['text'])]
            arrival = next((event for event in events if event.get('actor') == actor
                            and event.get('target') == area and _mentions_entity(event['sourceQuote'], areas[area])), None)
            if arrival is None:
                continue
            followers = {event['actor']: event['eventId'] for event in events
                         if event.get('actor') in people - {actor} and event.get('target') == actor
                         and _FOLLOW.search(event['sourceQuote'])
                         and any(row.get('action') in _TRAVEL for row in event.get('actions', ()))}
            move['target'] = None
            if (move.get('motion') or {}).get('reference') == 'target':
                move['motion'] = None
            binding = {'sourceCard': card, 'area': area, 'subject': actor,
                       'sourceQuote': arrival['sourceQuote'], 'eventId': arrival['eventId'],
                       'followers': followers}
            if binding not in bindings:
                bindings.append(binding)
    return bindings


def place_exterior_travel(bindings, areas, bounds, primary, plan, fixtures):
    """Infer a clear route and stagger followers along the leader's heading."""
    from ..resources.scene_motion import sample_track
    from .space_prototype.space import footprint

    if areas[primary]['kind'] != 'exterior':
        return []
    occupied = [footprint(row) for row in fixtures if row['size'][2] > .10]
    results = []
    for binding in bindings:
        area, card, lead = (binding[key] for key in ('area', 'sourceCard', 'subject'))
        shots = [row for row in plan['scenes'] if row.get('sourceCard') == card]
        if not shots or area == primary or area not in areas:
            continue
        start, end = shots[0]['start'], shots[-1]['end']
        roles = [(lead, binding['eventId']), *binding['followers'].items()]
        origins = {actor: sample_track(plan, actor, start)['position'] for actor, _ in roles}
        origin = origins[lead]
        travel = min(5., (end - start) * 1.05)
        if travel < 1.6 + .8 * len(binding['followers']):
            continue
        goal_y = origin[1] - travel
        if area in bounds:
            rect = bounds[area]
            if not (rect[0] + .35 < origin[0] < rect[2] - .35 and rect[1] + .35 < goal_y < rect[3] - .35):
                continue
        seam = min(pos[1] for pos in origins.values()) - .55
        slope = .12 if _DESCENT.search(binding['sourceQuote']) else 0.
        if slope and (results or any(abs(pos[2]) > .05 for pos in origins.values())):
            continue

        def ground(y):
            return min(0., (y - seam) * slope)

        tracks = []
        for index, (actor, event) in enumerate(roles):
            x, y, z = origins[actor]
            destination = goal_y + index * .9
            if any(min(x, origin[0]) - .34 < rect[2] and rect[0] < max(x, origin[0]) + .34
                   and destination - .34 < rect[3] and rect[1] < y + .34 for rect in occupied):
                break
            points = [[x, seam, ground(seam)]]
            if index:
                align = min(seam - .2, destination + .45)
                points.append([origin[0], align, ground(align)])
            goal = [origin[0], destination, ground(destination)]
            tracks.append({'subject': actor, 'action': 'walk', 'channel': 'movement',
                           'target': lead if index else None, 'eventIds': [event],
                           'start': start + index * .65, 'end': end, 'position': goal,
                           'motionPath': points, 'yaw': face_camera_yaw([x, y, z], goal, 180.),
                           'sourceCard': card, 'sourceBeat': shots[0]['sourceBeat']})
        if len(tracks) != len(roles):
            continue
        plan['tracks'] = sorted([row for row in plan['tracks'] if not (
            row.get('sourceCard') == card and row['subject'] in origins and row['action'] in _TRAVEL
        )] + tracks, key=lambda row: row['start'])
        if area not in bounds:
            left, _, right, top = bounds[primary]
            if slope:
                bounds[primary] = [left, seam, right, top]
            bounds[area] = [left, goal_y - .65, right, seam]
        result = {**binding, 'destination': tracks[0]['position']}
        if slope:
            result['floorGrade'] = {'startY': seam, 'slope': slope}
        results.append(result)
    return results
