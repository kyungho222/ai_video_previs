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
