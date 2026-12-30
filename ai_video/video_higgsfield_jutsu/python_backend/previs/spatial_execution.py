"""Opt-in spatial execution through the existing preview job lifecycle."""

from copy import deepcopy
import math
import re

from ..scene.contract_validation import contract_issues
from ..scene.scene_execution_audit import source_required_events
from ..scene.scene_execution_links import _mentions_entity
from ..scene.scene_response_adapter import extract_scene_object
from .space_prototype.actions import ACTIONS, blocking_action, check_paths
from .space_prototype.connected_space import connected_space
from .space_prototype.direction import authored_direction, implementation
from .space_prototype.live_design import selection_body
from .space_prototype.pipeline import build, camera_plan, digest, layout_subjects, selection_request, timing
from .space_prototype.space import physical_set_geometry, validate_space

SPATIAL_PATH = "spatial_v1"


class Stages:
    def stage(self, name, inputs, execute):
        return execute()


def connected_stage_schema():
    from ..scene.scene_contract import NUMBER, TEXT, array, obj
    return obj({
        'rooms': array(obj({'id': TEXT, 'label': TEXT, 'bounds': {**array(NUMBER), 'minItems': 4, 'maxItems': 4}, 'height': NUMBER})),
        'connections': array(obj({'id': TEXT, 'from': TEXT, 'to': TEXT, 'side': {
            'type': 'string', 'enum': ['west', 'east', 'south', 'north']},
            'width': NUMBER, 'offset': NUMBER, 'vertical': {**array(NUMBER), 'minItems': 2, 'maxItems': 2}, 'sourceQuote': TEXT})),
    })


def _designed_connected_stage(stage, source, design, duration, *, area_kinds=None):
    issues = contract_issues(stage, connected_stage_schema())
    if issues:
        first = issues[0]
        raise ValueError(f"연결 공간 스키마 불일치 · {first['path']} · {first['message']}")
    links = stage['connections']
    if not all(isinstance(row['sourceQuote'], str) and row['sourceQuote'].strip()
               and row['sourceQuote'] in source for row in links):
        raise ValueError('연결 공간의 통행 근거를 원문에서 확인하지 못했습니다.')
    rooms = [{**row, 'summary': row['label'], 'kind': (area_kinds or {}).get(row['id'], 'interior'),
              'zones': {}, 'fixtures': [],
              'walkableAreas': {}} for row in stage['rooms']]
    descriptor = {'version': 1, 'id': 'designed_space', 'summary': design['description'],
                  'rooms': rooms, 'connections': links}
    space = connected_space(descriptor)
    validate_space(space)
    if check_paths(space, design, duration)['issues']:
        anchored = _align_single_connection(descriptor, design, source)
        if anchored is not None:
            space = connected_space(anchored)
            validate_space(space)
        if check_paths(space, design, duration)['issues']:
            raise ValueError('연결 공간 내 인물 경로가 장면 설계와 맞지 않습니다.')
    return space


def _align_single_connection(descriptor, design, source):
    if len(descriptor['rooms']) != 2 or len(descriptor['connections']) != 1:
        return None
    if re.search(r'동쪽|서쪽|남쪽|북쪽|\b(?:north|south|east|west)(?:ern)?\b', source, re.I):
        return None
    passages = [track['passage'] for track in design['tracks'] if track.get('passage')]
    if len(passages) != 1:
        return None
    passage = passages[0]
    boundary = next((row for row in design['subjects'] if row['id'] == passage['boundary']), None)
    if not boundary or abs(boundary['yaw'] / 90 - round(boundary['yaw'] / 90)) > 1e-6:
        return None
    axis = 1 if round(boundary['yaw'] / 90) % 2 == 0 else 0
    direction = passage['endPosition'][axis] - passage['startPosition'][axis]
    if abs(direction) < 1e-6:
        return None
    anchored = deepcopy(descriptor)
    link = anchored['connections'][0]
    link.update(side=(('west', 'east'), ('south', 'north'))[axis][direction > 0], offset=0,
                width=boundary['size'][0], vertical=[boundary['position'][2],
                boundary['position'][2] + boundary['size'][2]])
    anchored['rooms'].sort(key=lambda room: room['id'] != link['from'])
    room = anchored['rooms'][0]
    low_x, low_y, high_x, high_y = room['bounds']
    extents = [high_x - low_x, high_y - low_y]
    x, y = boundary['position'][:2]
    floor = [x - extents[0] / 2, y - extents[1] / 2, x + extents[0] / 2, y + extents[1] / 2]
    seam = boundary['position'][axis]
    floor[axis], floor[axis + 2] = ((seam - extents[axis], seam) if direction > 0
                                    else (seam, seam + extents[axis]))
    room['bounds'] = floor
    return anchored


def _fit_unresolved_opening(plan, topology, source, direction):
    from ..resources.scene_motion import sample_track
    from ..resources.scene_props import scene_prop_key
    from ..scene.scene_passage import passage_path, prepare_passage_tracks

    if contract_issues(topology, connected_stage_schema()) or len(topology['connections']) != 1:
        return None
    if any(row.get('passage') for row in plan['tracks']):
        return None
    link = topology['connections'][0]
    quote = link['sourceQuote']
    doors = [row for row in plan['subjects'] if scene_prop_key(row) == 'door'
             and row.get('sizeMode') == 'dimensions' and _mentions_entity(quote, row)
             and not row.get('geometryLocked')]
    if len(doors) != 1 or not quote.strip() or quote not in source:
        return None
    if re.search(r'(?:너비|높이|두께|width|height|thickness)\s*[:=]?\s*[0-9]', source, re.I):
        return None
    door = doors[0]
    original = deepcopy(door)
    low, high = link['vertical']
    if not 0 <= low < high or link['width'] <= 0 or abs(door['position'][2] - low) > .12:
        return None
    door['size'] = [link['width'], min(door['size'][:2]), high - low]
    door['yaw'] = 90 if link['side'] in ('east', 'west') else 0
    beats = direction.get('beats', ())
    for track in plan['tracks']:
        index = track.get('sourceBeat')
        if track['action'] not in ('walk', 'run', 'move') or type(index) is not int or not 0 <= index < len(beats):
            continue
        candidates = [row for row in beats[index]['actions'] if row['subject'] == track['subject']
                      and row['action'] == track['action'] and row.get('target') == door['id']
                      and (evidence := (row.get('motion') or {}).get('evidence'))
                      and evidence in source]
        if len(candidates) != 1:
            continue
        authored = candidates[0]
        origin = sample_track(plan, track['subject'], track['start'])['position']
        if authored.get('position') and passage_path(door, [origin, authored['position']]):
            track['position'] = authored['position'][:]
            track['motion'] = deepcopy(authored['motion'])
            track.pop('motionPath', None)
    changes, _ = prepare_passage_tracks(plan, source, mentions=_mentions_entity)
    if not any(row['boundary'] == door['id'] for row in changes):
        return None
    return {'subject': door['id'], 'beforeSize': original['size'], 'afterSize': door['size'],
            'beforeYaw': original['yaw'], 'afterYaw': door['yaw'], 'reason': 'mounted_passage_opening'}


def preserve_fixture_passage_actions(direction, semantic, source):
    """Keep fixed mechanisms separate from custody and anchor source-backed crossings."""
    from ..resources.scene_interaction import _OPERATION_KINDS
    from ..resources.scene_props import scene_prop_key
    from ..scene.scene_intent import source_scene_sections
    from ..scene.scene_passage import _passage_clauses

    subjects = {row['id']: row for row in direction.get('subjects', ())}
    spatial = semantic or {}
    areas = {row['id']: row['kind'] for row in spatial.get('areas', ())}
    openings = [row for row in spatial.get('openings', ()) if row.get('kind') in ('door', 'open')
                and row.get('objectId') in subjects and row.get('from') in areas and row.get('to') in areas
                and row['from'] != row['to']]
    cards = source_scene_sections(source)
    changes = []
    for index, beat in enumerate(direction.get('beats', ())):
        card = beat.get('card')
        if type(card) is not int or not 0 <= card < len(cards):
            continue
        passages = list(_passage_clauses(cards[card]['text']))
        for slot, action in enumerate(beat.get('actions', ())):
            path = f'beats[{index}].actions[{slot}]'
            verb = action.get('action')
            target = action.get('target')
            fixture = subjects.get(target)
            if (verb in ('open_door', 'close_door', 'open_slide', 'close_slide', 'open_drawer', 'close_drawer')
                    and fixture and fixture.get('kind') == 'prop'
                    and scene_prop_key(fixture) in _OPERATION_KINDS[verb]):
                removed = {key: action.pop(key) for key in
                           ('ownership', 'releaseTarget', 'releasePosition', 'placementReference', 'sourceItem')
                           if action.get(key) is not None}
                if removed:
                    changes.append({'path': path, 'reason': 'fixture_operation_custody_fields_removed',
                                    'fields': removed})
            motion = action.get('motion') or {}
            if (verb not in ('walk', 'run', 'move') or action.get('position') is not None
                    or motion and motion.get('mode') != 'pass_by'
                    or subjects.get(action.get('subject'), {}).get('kind') != 'human'):
                continue
            matches = {(link['objectId'], quote) for link in openings for quote, facing in passages
                       if quote in source and target in (None, link['objectId'])
                       and (not motion or motion.get('evidence') and (
                           motion['evidence'] in quote or quote in motion['evidence']))
                       and action.get('interactionTarget') in (None, link['objectId'])
                       and _mentions_entity(quote, subjects[link['objectId']])
                       and (facing == 'across' or areas[link['from']] == areas[link['to']]
                            or (areas[link['to']] == 'interior') == (facing == 'inward'))}
            if len(matches) == 1:
                boundary, quote = matches.pop()
                action.update(target=boundary, motion={'reference': 'target', 'mode': 'approach',
                                                      'distance': None, 'evidence': quote})
                changes.append({'path': path, 'reason': 'source_passage_boundary_reserved',
                                'target': boundary, 'sourceQuote': quote})
    return changes


def bind_spatial_passage_references(direction, semantic, source):
    """Separate a source-backed room destination from a physical prop reference."""
    from ..resources.scene_props import scene_prop_key
    from ..scene.scene_intent import source_scene_sections

    if not isinstance(direction, dict) or not isinstance(semantic, dict):
        return []
    subjects = {row['id']: row for row in direction.get('subjects', ()) if 'id' in row}
    rooms = {row['id']: row for row in semantic.get('areas', ()) if row.get('kind') == 'interior'}
    cards = source_scene_sections(source)
    bindings = []
    for beat in direction.get('beats', ()):
        card = beat.get('card')
        if type(card) is not int or not 0 <= card < len(cards):
            continue
        evidence = cards[card]['text']
        bound = {}
        for action in beat.get('actions', ()):
            area = action.get('target')
            actor = action.get('subject')
            if (area not in rooms or area in subjects or subjects.get(actor, {}).get('kind') != 'human'
                    or action.get('action') not in ('walk', 'run', 'move')):
                continue
            links = [row for row in semantic.get('openings', ())
                     if row.get('kind') == 'door' and row.get('to') == area
                     and row.get('from') in rooms and row['from'] != area
                     and row.get('sourceQuote') and row['sourceQuote'] in evidence
                     and scene_prop_key(subjects.get(row.get('objectId'))) == 'door'
                     and action.get('interactionTarget') in (None, row['objectId'])]
            if len(links) != 1:
                continue
            room = rooms[area]
            if (not _mentions_entity(evidence, room)
                    and not (room.get('sourceQuote') and room['sourceQuote'] in evidence)):
                continue
            link = links[0]
            action['target'] = None
            if action.get('interactionTarget') == link['objectId']:
                action['interactionTarget'] = None
            motion = action.get('motion') or {}
            if motion.get('reference') == 'target':
                action['motion'] = {**motion, 'reference': 'absolute', 'mode': None, 'distance': None}
            bound[actor] = area
            bindings.append({'sourceCard': card, 'subject': actor, 'area': area,
                             'opening': link['objectId'], 'sourceQuote': link['sourceQuote']})
        for state in (beat.get('continuity') or {}).get('endStates', ()):
            area = bound.get(state.get('subject'))
            if area is not None and state.get('target') == area:
                state['target'] = None
    return bindings


def bind_initial_room_positions(direction, semantic, source):
    """Keep an initial actor-in-room relation in the space contract."""
    from ..scene.scene_intent import source_scene_sections

    cards = source_scene_sections(source)
    opening_views = {row['sourceCard'] for row in (semantic or {}).get('shots', ())
                     if row.get('mode') == 'environment_only'}
    opening = next((row['text'] for card, row in enumerate(cards) if card not in opening_views), source)
    rooms = {row['id']: row for row in (semantic or {}).get('areas', ()) if row.get('kind') == 'interior'}
    humans = {row['id']: row for row in direction.get('subjects', ()) if row.get('kind') == 'human'}
    ids = {row['id'] for row in direction.get('subjects', ())}
    placements, retained = [], []
    for row in direction.get('relations', ()):
        subject, destination = row.get('subject'), row.get('target')
        evidence = row.get('evidence')
        if (subject in humans and destination in rooms and destination not in ids
                and row.get('kind') in ('prop', 'inside', 'within_area', 'unsupported') and row.get('scope') == 'initial'
                and evidence and evidence in opening and _mentions_entity(evidence, rooms[destination])
                and re.search(r'(?:가운데|중앙|한복판|center|centre|middle)', evidence, re.I)):
            placements.append({'subject': subject, 'area': destination, 'sourceQuote': evidence})
        else:
            retained.append(row)
    if placements:
        direction['relations'] = retained
    return placements


def bind_spatial_camera_focus(direction, semantic, source):
    """Pass spatial camera targets through the geometry path, preserving ordinary actor focus."""
    if not isinstance(semantic, dict):
        return
    scene_ids = {row['id'] for row in direction.get('subjects', ())}
    known = {row['id'] for key in ('areas', 'environment') for row in semantic.get(key, ())}
    authored = {row['sourceCard'] for row in semantic.get('shots', ())}
    people = [row['id'] for row in direction.get('subjects', ()) if row.get('kind') == 'human']
    for beat in direction.get('beats', ()):
        camera = beat.get('camera') or {}
        focus = camera.get('focus') or ()
        spatial = [ident for ident in focus if ident in known and ident not in scene_ids]
        quote = camera.get('directionEvidence')
        if (not spatial or not quote or quote not in source
                or not (beat.get('card') in authored or camera.get('movement') == 'pan')):
            continue
        remaining = [ident for ident in focus if ident not in spatial]
        if remaining or len(people) == 1:
            camera['focus'] = remaining or people[:]


def verify_spatial_passage_references(job, plan):
    bindings = job.get('spatialPassageBindings') or ()
    stage = (plan.get('spatialContext') or {}).get('connectedStage') or {}
    for binding in bindings:
        bounds = stage.get('rooms', {}).get(binding['area'])
        tracks = [row for row in plan['tracks'] if row['subject'] == binding['subject']
                  and row.get('sourceCard') == binding['sourceCard']
                  and (row.get('passage') or {}).get('boundary') == binding['opening']]
        if bounds is None or len(tracks) != 1:
            raise ValueError(f"공간 이동 연결 미확정 · {binding['area']} · {binding['opening']}")
        x, y, _ = tracks[0]['passage']['endPosition']
        if not (bounds[0] < x < bounds[2] and bounds[1] < y < bounds[3]):
            raise ValueError(f"공간 이동 도착 위치 불일치 · {binding['area']}")
    if bindings:
        job.setdefault('spatialImplementation', {})['passageBindings'] = list(bindings)


def _semantic_door_stage(semantic, source, plan, duration):
    """Infer one physical shared seam only when the authored route crosses its known door."""
    from ..resources.scene_motion import sample_track
    from ..resources.scene_props import scene_prop_key
    from ..scene.scene_passage import passage_path, prepare_passage_tracks
    from ..scene.scene_relations import source_has_coordinates

    areas = {row['id']: row for row in semantic.get('areas', ()) if row['kind'] in ('interior', 'exterior')}
    openings = [row for row in semantic.get('openings', ()) if row['kind'] == 'door'
                and row['from'] != row['to'] and {row['from'],row['to']} == set(areas)]
    if len(areas) != 2 or len(openings) != 1:
        return None
    link = openings[0]
    if not any(row['kind'] == 'interior' for row in areas.values()):
        return None
    mixed = areas[link['from']]['kind'] != areas[link['to']]['kind']
    candidate = deepcopy(plan)
    props = {row['id']: row for row in candidate['subjects']}
    door = props.get(link['objectId'])
    if not door or scene_prop_key(door) != 'door' or door.get('sizeMode') != 'dimensions':
        return None
    if abs(door['position'][2]) > .10:
        return None
    from .spatial_phases import source_has_dimensions
    if mixed and not door.get('geometryLocked') and not source_has_dimensions(source):
        width, depth, height = door['size']
        # A generic proxy block has no usable opening geometry. Keep supplied
        # dimensions when they already describe a traversable aperture.
        if min(width, depth) > max(width, depth) * .5 or height < 1.6:
            door['size'] = [max(.90, width, depth), min(.16, depth), max(2.05, height)]
    routes = []
    inferred_routes = []
    from ..scene.scene_intent import source_scene_sections
    from ..scene.scene_passage import _passage_clauses

    sections = source_scene_sections(source)
    if not link['sourceQuote'] or link['sourceQuote'] not in source:
        direction = ('inward' if areas[link['to']]['kind'] == 'interior' else 'outward') if mixed else 'across'
        quotes = {quote for section in sections for quote, kind in _passage_clauses(section['text'])
                  if kind == direction and quote in source and _mentions_entity(quote, door)}
        if len(quotes) != 1:
            return None
        link = {**link, 'sourceQuote': quotes.pop()}
    environment = [{**row, 'objectId': row.get('objectId') or (row['id'] if row['id'] in props else '')}
                   for row in semantic.get('environment', ())]
    clauses = {}
    for index, section in enumerate(sections):
        options = [quote for quote, _ in _passage_clauses(section['text']) if _mentions_entity(quote, door)]
        # The link can quote an approach earlier in the same scene. The
        # actual crossing of the same boundary supplies the motion evidence.
        linked = [quote for quote in options if link['sourceQuote'] in quote]
        clauses[index] = linked or options
    for track in candidate['tracks']:
        motion = track.get('motion') or {}
        evidence = motion.get('evidence')
        linked = clauses.get(track.get('sourceCard'), ())
        # A doorward approach and the later signed crossing use the same
        # boundary but have distinct evidence and timing.
        if (motion.get('mode') == 'approach' and evidence
                and not any(evidence in quote or quote in evidence for quote in linked)):
            continue
        if len(linked) == 1 and (not evidence or mixed and not any(
                evidence in quote or quote in evidence for quote in linked)):
            evidence = linked[0]
        inferred_idle = (track['action'] == 'idle' and len(clauses.get(track.get('sourceCard'), ())) == 1
                         and not source_has_dimensions(source) and not track.get('target'))
        if (track['action'] not in ('walk','run','move') and not inferred_idle
                or props[track['subject']]['kind'] != 'human'
                or not evidence or evidence not in source
                or not (link['sourceQuote'] in evidence or evidence in link['sourceQuote']
                        or _mentions_entity(evidence, door))):
            continue
        start = sample_track(candidate, track['subject'], track['start'])['position']
        end = track['position']
        axis = int(abs(end[1]-start[1]) > abs(end[0]-start[0]))
        seam = door['position'][axis]
        if max(abs(start[2]),abs(end[2])) > .15:
            continue
        if (start[axis]-seam)*(end[axis]-seam) < 0:
            routes.append((start, end, axis))
        elif (not door.get('geometryLocked') and not source_has_dimensions(source)
              and (track.get('target') in (None, door['id']) or mixed and any(
                  row['area'] == link['to'] and row['objectId'] == track.get('target')
                  for row in environment))
              and (all(abs(start[n]-end[n]) < .35 for n in (0, 1))
                   or mixed and len(linked) == 1 and not source_has_coordinates(
                       source, end, evidence))):
            inferred_routes.append((track, start, evidence))
    if mixed and len(inferred_routes) > 1:
        signed = [row for row in inferred_routes if (motion := row[0].get('motion') or {}).get('evidence')
                  and any(motion['evidence'] in quote or quote in motion['evidence']
                          for quote in clauses.get(row[0].get('sourceCard'), ()))]
        if len(signed) == 1:
            inferred_routes = signed
        movements = [row for row in inferred_routes if row[0]['action'] != 'idle']
        if movements:
            inferred_routes = movements
        elif len({(row['subject'], row.get('sourceCard')) for row, _, _ in inferred_routes}) == 1:
            ordered = sorted(inferred_routes, key=lambda item: item[0]['start'])
            head, start, evidence = ordered[0]
            has_opening = any(row['subject'] == head['subject'] and row.get('target') == door['id']
                              and row.get('sourceCard') == head.get('sourceCard') and row['action'] == 'open_door'
                              and row['start'] <= head['start'] + 1/24
                              for row in candidate['tracks'])
            if has_opening and all(not row.get('eventIds') and not row.get('target') for row, _, _ in ordered):
                for next_row, _, _ in ordered[1:]:
                    if abs(next_row['start'] - head['end']) > 1/24:
                        break
                    head['end'] = next_row['end']
                    candidate['tracks'].remove(next_row)
                inferred_routes = [(head, start, evidence)]
    if not routes and len(inferred_routes) == 1:
        track, start, evidence = inferred_routes[0]
        matching_shots = [shot for shot in candidate['scenes']
                          if shot.get('sourceCard') == track.get('sourceCard')]
        if matching_shots and track['action'] == 'idle':
            left, right = matching_shots[0]['start'], matching_shots[-1]['end']
            if track['start'] < left < track['end'] <= right:
                # An inferred idle may cover the intro camera-only lead-in.
                # Keep the recovered movement inside its source card.
                track['start'] = left
        destinations = {row['objectId'] for row in environment if row['area'] == link['to']}
        following = [row for row in candidate['tracks'] if row['subject'] == track['subject']
                     and row['start'] >= track['end'] and row.get('target') in destinations and row['target'] in props]
        first_time = min((row['start'] for row in following), default=None)
        anchors = {row['target'] for row in following if row['start'] == first_time}
        focal = props[next(iter(anchors))]['position'] if len(anchors) == 1 else door['position']
        # Use the proxy aperture's normal when it agrees with the next interior
        # destination. A distant lateral seat must not rotate the entry axis.
        axis = int(abs(focal[1]-start[1]) >= abs(focal[0]-start[0]))
        normal_axis = int(abs(math.cos(math.radians(door['yaw']))) >= .7071)
        opening_delta = door['position'][normal_axis] - start[normal_axis]
        if abs(opening_delta) >= .45 and opening_delta * (focal[normal_axis]-start[normal_axis]) > 0:
            axis = normal_axis
        forward = 1 if focal[axis] >= start[axis] else -1
        distance = abs(focal[axis]-start[axis])
        reach = max(.65, distance*.50 if len(anchors) == 1 else distance)
        if mixed:
            reach = min(reach, max(.55, (track['end'] - track['start']) * .60))
        door['position'][axis] = start[axis] + forward * reach
        door['position'][1-axis] = start[1-axis]
        door['yaw'] = 0 if axis else 90
        end = start[:]
        end[axis] = door['position'][axis] + forward * (max(.50, distance-reach-.25) if len(anchors) == 1 else 1.25)
        track['position'] = end
        track['target'] = door['id']
        track.pop('motionPath', None)
        from ..scene.scene_passage import _source_initial_open
        if _source_initial_open(evidence, door) and not any(
                row.get('target') == door['id'] and row['action'] in ('open_door','close_door')
                and row['start'] < track['start'] for row in candidate['tracks']):
            door['doorInitialOpen'] = True
        for row in candidate['tracks']:
            if (row['subject'] == track['subject'] and row['action'] == 'idle'
                    and abs(row['start'] - track['end']) <= 1e-6
                    and all(abs(row['position'][i]-start[i]) < .15 for i in range(3))):
                row['position'] = end[:]
        if track['action'] == 'idle':
            track['action'] = 'walk'
            track['channel'] = 'movement'
        track['motion'] = {'distance': None, **(track.get('motion') or {}), 'reference': 'absolute', 'evidence': evidence}
        routes.append((start, end, axis))
    if len(routes) != 1:
        return None
    start, end, axis = routes[0]
    if not passage_path(door, [start,end]) and not door.get('geometryLocked') and not source_has_coordinates(source,door['position'],source):
        door['yaw'] = 90 if axis == 0 else 0
    if not passage_path(door, [start,end]):
        return None
    changes, _ = prepare_passage_tracks(candidate, source, mentions=_mentions_entity)
    if not any(row['boundary'] == door['id'] for row in changes):
        return None
    if len(inferred_routes) == 1:
        recovered_track, _, route_evidence = inferred_routes[0]
        if recovered_track.get('passage', {}).get('boundary') == door['id']:
            recovered_track['passage']['sourceQuote'] = route_evidence
            from ..scene.scene_passage import stage_opening_before_crossing
            stage_opening_before_crossing(candidate, recovered_track, door)
    forward = end[axis] > start[axis]
    cross = 1-axis
    mid = door['position'][cross]
    width, _, height = door['size']
    centerline = [start,end,door['position']]
    members = {area:[] for area in areas}
    for row in environment:
        obj = props.get(row.get('objectId'))
        if obj and row['area'] in members:
            members[row['area']].append(obj['position'])
    wings = max([width/2+.65, *(abs(point[cross]-mid)+.85 for point in
                                 [*centerline, *members[link['from']], *members[link['to']]])])
    if mixed:
        windows = [props[row['objectId']] for row in semantic.get('openings', ())
                   if row['kind'] == 'window' and {row['from'], row['to']} == set(areas)
                   and row['objectId'] in props]
        if windows:
            wings = max(wings, width / 2 + max(max(1., obj['size'][0]) for obj in windows) + .40)
    seam = door['position'][axis]
    room_rows = []
    for ident, point in ((link['from'],start),(link['to'],end)):
        on_positive = (ident == link['to']) == forward
        reach = max([2.4, *(abs(pos[axis]-seam)+.95 for pos in [point,*members[ident]])])
        bounds = [0.,0.,0.,0.]
        bounds[axis],bounds[axis+2] = (seam,seam+reach) if on_positive else (seam-reach,seam)
        bounds[cross],bounds[cross+2] = mid-wings,mid+wings
        room_rows.append({'id': ident,'label': areas[ident]['label'],'bounds': bounds,'height': max(2.8,height+.18)})
    stage = {'rooms':room_rows,'connections':[{
        'id': 'shared_' + door['id'], 'from': link['from'], 'to': link['to'],
        'side': (('west','east'),('south','north'))[axis][forward],
        'width': width, 'offset':0., 'vertical':[0.,height], 'sourceQuote':link['sourceQuote']}]}
    try:
        result = _designed_connected_stage(stage, source, candidate, duration,
                                           area_kinds={key: row['kind'] for key, row in areas.items()})
    except (ValueError,TypeError,KeyError):
        return None
    return candidate,result,stage


def _frame_crossing_from_approach_side(plan, source):
    """Keep an inferred camera on the operator's side of the closed aperture."""
    from ..scene.scene_intent import source_scene_sections
    from ..scene.shot_policy import source_shot_constraints

    sections = source_scene_sections(source)
    directions = source_shot_constraints({'story': source, 'cast': plan['subjects']})
    crossings = [track for track in plan['tracks'] if track.get('passage')]
    approach_shots = set()
    for shot in plan['scenes']:
        camera = shot['camera']
        card = shot.get('sourceCard')
        if camera.get('movement') != 'locked' or type(card) is not int or not 0 <= card < len(sections):
            continue
        policy = camera.get('directionPolicy') or {}
        constraints = directions.get(card, {})
        if (policy.get('view') not in (None, 'any') or 'relativeView' in constraints or 'focus' in constraints
                or constraints.get('transition', (None,))[0] == 'continuous'
                or re.search(r'카메라[^.\n]{0,55}(?:방향|각도|바라보|카메라\s*위치)|\bcamera (?:from|facing|angle)\b',
                             sections[card]['text'], re.I)):
            continue
        focus = camera.get('focus') or ()
        matches = [track for track in crossings if track.get('sourceCard') == card
                   and track['subject'] in focus and track['passage']['boundary'] in focus]
        if len(matches) != 1:
            continue
        crossing = matches[0]
        passage = crossing['passage']
        if shot['start'] >= crossing['start'] - 1/24:
            if card in approach_shots:
                camera['transition'] = 'cut'
                approach_shots.remove(card)
            continue
        start, end = passage['startPosition'], passage['endPosition']
        dx, dy = start[0] - end[0], start[1] - end[1]
        angle = math.radians(camera.get('azimuth') or 0.)
        if dx * math.sin(angle) + dy * math.cos(angle) < 0:
            azimuth = (math.degrees(math.atan2(dx, dy)) + 35 + 180) % 360 - 180
            camera.update(azimuth=azimuth, end_azimuth=azimuth)
        if shot['end'] <= crossing['start'] + 1/24:
            camera['focus'] = [crossing['subject']]
            approach_shots.add(card)
        if camera.get('framing') == 'wide' and 'framing' not in constraints:
            camera['framing'] = 'full'


def _repair_connected_fixture_bounds(plan, space, fixtures, semantic, source, *, inferred_open_chain=False):
    from ..resources.scene_motion import sample_track
    from ..resources.scene_props import scene_prop_key
    from .full_space import _place_static_objects
    from .space_prototype.space import footprint, inside
    from .spatial_phases import source_has_dimensions

    if source_has_dimensions(source):
        return []
    subjects = {row['id']: row for row in plan['subjects']}
    rooms = space['roomBounds']
    travel = []
    moving = set()
    for track in plan['tracks']:
        if track['action'] in ('walk', 'run', 'move') and subjects[track['subject']]['kind'] == 'human':
            start = sample_track(plan, track['subject'], track['start'])['position']
            points = [start, *track.get('motionPath', ()), track['position']]
            travel.extend(zip(points, points[1:]))
        if track['action'] in ('move', 'walk', 'run'):
            moving.add(track['subject'])
        if track['action'] in ('pick', 'pickup', 'hold', 'carry', 'transfer', 'release', 'put', 'place'):
            moving.add(track.get('target'))
    changes = []
    for fixture in fixtures:
        obj = subjects[fixture['id']]
        kind = scene_prop_key(obj)
        if (obj.get('geometryLocked') or obj['id'] in moving or kind in ('door', 'sliding_door')
                or kind == 'window' and not inferred_open_chain):
            continue
        assignments = {row['area'] for row in semantic.get('environment', ())
                       if row.get('objectId') == obj['id'] and row.get('area') in rooms
                       and row.get('sourceQuote') and row['sourceQuote'] in source}
        if len(assignments) != 1:
            continue
        area = next(iter(assignments))
        bounds = rooms[area]
        rect = footprint(fixture)
        if not inferred_open_chain and inside(rect[:2], bounds) and inside(rect[2:], bounds):
            continue
        occupied = [footprint(row) for row in fixtures if row is not fixture]
        occupied.extend((x-.35, y-.35, x+.35, y+.35) for row in subjects.values()
                        if row['kind'] == 'human' for x, y, _ in (row['position'],))
        center = fixture['center']
        desired = center
        if inferred_open_chain and kind == 'window':
            desired = [(bounds[0]+bounds[2])/2, bounds[3]-fixture['size'][1]/2-.12]
        position = _place_static_objects(desired, fixture['size'], bounds, occupied, travel)
        if position is None:
            continue
        x, y, z = obj['position']
        obj['position'] = [x + position[0] - center[0], y + position[1] - center[1], z]
        fixture['center'] = list(position)
        changes.append({'id': obj['id'], 'area': area, 'from': center, 'to': list(position)})
    return changes


def automatic_space_plan(job, design):
    """Use the selected design as the common contract for a spatial stage."""
    from ..resources.scene_props import scene_local_prop_parts, scene_part_bounds

    plan = deepcopy(design)
    context = plan.setdefault('spatialContext', {})
    if context.get('setGeometry'):
        return plan
    topology = job.get('autoSpatialStage')
    from .full_space import normalize_spatial_design
    semantic = normalize_spatial_design(job.get('spatialDesignForExecution') or job.get('spatialRawDesign'), job)
    job['spatialDesignForExecution'] = semantic
    if isinstance(topology, dict) and isinstance(semantic, dict):
        exterior = {row['id'] for row in semantic.get('areas', ())
                    if isinstance(row, dict) and row.get('kind') == 'exterior'}
        visual_links = {(row['from'], row['to']) for row in semantic.get('openings', ())
                        if isinstance(row, dict) and row.get('kind') == 'window'}
        rooms = [row for row in topology.get('rooms', ()) if row.get('id') not in exterior]
        links = [row for row in topology.get('connections', ())
                 if row.get('from') not in exterior and row.get('to') not in exterior
                 and (row.get('from'), row.get('to')) not in visual_links]
        topology = {'rooms': rooms if links else [], 'connections': links}
    source = job.get('scenePrompt') or job.get('request', '')
    from ..layout.meeting_layout import prepare_meeting_layout
    plan, relations, seating = prepare_meeting_layout(plan, list(context.get('relations', ())), source,
                                                       authored_seating_only=True)
    context = plan['spatialContext']
    context['relations'] = [{key: value for key, value in row.items() if key != 'evidence'} for row in relations]
    from .spatial_anchors import resolve_spatial_anchors
    semantic, anchors = resolve_spatial_anchors(job, plan, semantic, source)
    if anchors:
        job['spatialDesignForExecution'] = semantic
        job['sourceSpatialAnchors'] = anchors
    if isinstance(topology, dict) and topology.get('connections'):
        from .spatial_preflight import reconcile_room_references
        topology = reconcile_room_references(topology, semantic)
    topology_review = 'not_proposed'
    topology_reason = None
    fixture_normalization = None
    connected = None
    if topology is not None and topology != {'rooms': [], 'connections': []}:
        candidate = deepcopy(plan)
        try:
            fixture_normalization = _fit_unresolved_opening(candidate, topology, source, job.get('sceneDirection') or {})
            if not fixture_normalization:
                candidate = plan
            connected = _designed_connected_stage(topology, source, candidate, job['duration'])
        except (ValueError, TypeError, KeyError, AttributeError) as error:
            topology_review, topology_reason = 'unconfirmed', str(error)
            fixture_normalization = None
        else:
            topology_review = 'validated'
            plan = candidate
            context = plan.setdefault('spatialContext', {})
    if connected is None:
        from .spatial_route_chain import resolve_open_room_chain
        chain = resolve_open_room_chain(semantic, source, plan,
                                        job.get('rawSceneDirection') or job.get('sceneDirection') or {},
                                        job['duration'])
        if chain:
            plan, connected, job['spatialTopologyInferred'], semantic = chain
            job['spatialDesignForExecution'] = semantic
            context = plan.setdefault('spatialContext', {})
            topology_review, topology_reason = 'validated', None
    if connected is None:
        inferred = _semantic_door_stage(semantic, source, plan, job['duration'])
        if inferred:
            plan, connected, job['spatialTopologyInferred'] = inferred
            context = plan['spatialContext']
            topology_review, topology_reason = 'validated', None
    if connected is not None:
        _frame_crossing_from_approach_side(plan, source)
    from .spatial_integration import (
        bind_window_interaction_arrivals, ground_unsupported_seating, ground_unsupported_walks, preserve_non_owning_contact,
        resolve_camera_cuts, resolve_mutual_gaze, resolve_seat_facing,
        resolve_spatial_tracks, resolve_tracking_direction, restore_tracking_path,
    )
    grounded = ground_unsupported_walks(plan,source)
    support_headings = resolve_seat_facing(plan,source)
    from .spatial_anchors import place_objects_by_window
    window_placements = place_objects_by_window(plan, source) if connected is None else []
    bind_window_interaction_arrivals(plan, window_placements, source)
    restore_tracking_path(plan, source)
    spatial_movements = resolve_spatial_tracks(plan, source, window_placements=window_placements)
    preserve_non_owning_contact(plan, source)
    grounded.extend(ground_unsupported_seating(plan, source))
    from .ensemble_blocking import preserve_group_camera, resolve_group_actions, resolve_shared_seating
    group_changes, group_issues = resolve_group_actions(plan, source, job.get('sceneDirection') or {})
    shared_seats = resolve_shared_seating(plan)
    overflow = {(row['sourceCard'],row['support']) for row in shared_seats if row['placement']=='adjacent_floor'}
    group_issues.extend({'kind':'shared_support_capacity','sourceCard':card,'target':support,
                         'completionTarget':'final_video_model'} for card,support in sorted(overflow))
    preserve_group_camera(plan, source, group_changes, shared_seats)
    mutual_gaze = resolve_mutual_gaze(plan,source)
    points = [row['position'] for row in plan['subjects']]
    points.extend(point for row in plan['tracks'] for point in [row['position'], *row.get('motionPath', ())])
    fixtures = []
    for row in plan['subjects']:
        if row['kind'] != 'prop':
            continue
        low, high = scene_part_bounds(scene_local_prop_parts(row))
        width, depth, height = [(b - a) * scale for a, b, scale in zip(low, high, row['size'])]
        angle = math.radians(row['yaw'])
        c, s = math.cos(angle), math.sin(angle)
        x, y, z = row['position']
        lx, ly = [(a + b) * scale / 2 for a, b, scale in zip(low[:2], high[:2], row['size'])]
        center = [x + c * lx - s * ly, y + s * lx + c * ly]
        extent = [abs(c) * width + abs(s) * depth, abs(s) * width + abs(c) * depth]
        points.extend([[center[0] + dx * extent[0] / 2, center[1] + dy * extent[1] / 2, z + height]
                       for dx, dy in ((-1, -1), (1, 1))])
        fixtures.append({'id': row['id'], 'label': row['label'], 'center': center,
                         'size': [*extent, height], 'evidence': 'inferred'})
    bounds = [min(point[axis] for point in points) - 1 for axis in (0, 1)]
    bounds.extend(max(point[axis] for point in points) + 1 for axis in (0, 1))
    space = {'id': 'designed_space', 'summary': plan['description'], 'kind': 'exterior',
             'bounds': bounds, 'height': max(3., max(point[2] for point in points) + 1),
             'fixtures': fixtures, 'zones': {}, 'walkableAreas': {'stage': bounds}}
    fixture_placements = []
    if connected is not None:
        # Props held at the start or moved by a contact track remain in the
        # scene. Their evaluated positions belong to the action, not the
        # static room footprint validation.
        from ..resources.scene_motion import PROP_INTERACTION_ACTIONS
        movable = {row['prop'] for row in plan.get('initialOwnership', ())}
        movable.update(row.get('target') for row in plan['tracks'] if row['action'] in
                       PROP_INTERACTION_ACTIONS + ('hold', 'pick', 'pickup', 'carry', 'transfer', 'release', 'put', 'place'))
        from .space_prototype.space import footprint, inside
        layout_fixtures = []
        for fixture in fixtures:
            rect = footprint(fixture)
            if (fixture['id'] in movable and not
                    (inside(rect[:2], connected['bounds']) and inside(rect[2:], connected['bounds']))):
                continue
            layout_fixtures.append(fixture)
        fixture_placements = _repair_connected_fixture_bounds(
            plan, connected, layout_fixtures, semantic, source,
            inferred_open_chain=bool((job.get('spatialTopologyInferred') or {}).get('internalRoute')))
        connected['fixtures'] = layout_fixtures
        validate_space(connected)
        space = connected
        context['connectedStage'] = {'rooms': space['roomBounds'], 'connections': [
            {key: row[key] for key in ('id', 'from', 'to', 'aperture', 'vertical')}
            for row in space['roomConnections']]}
    layout = validate_space(space)
    context['setGeometry'] = physical_set_geometry(space)
    structure = job.setdefault('executionStructure', {})
    structure.update(spaceRevision=digest(space), layoutSource='scene_design',
                     fixtureCount=len(fixtures), physicalWalls=len(context['setGeometry']['walls']),
                     topology=topology_review, topologyEvidence=(
                         'source_internal_route_and_exterior_entry' if (job.get('spatialTopologyInferred') or {}).get('internalRoute')
                         else 'source_link_and_registered_door' if job.get('spatialTopologyInferred') else 'model_topology'
                         if topology_review == 'validated' else None))
    if topology_review == 'not_proposed' and isinstance(semantic, dict) and semantic.get('openings'):
        structure['topology'] = 'unconfirmed'
        topology_reason = '공간 연결 제안을 실행 가능한 개구부와 인물 경로로 확정하지 못했습니다.'
    if topology_reason:
        structure['topologyReason'] = topology_reason
    else:
        structure.pop('topologyReason', None)
    job['spatialImplementation'] = {'layout': layout, 'connectedRooms': bool(context.get('connectedStage')),
                                    'movementResolution':spatial_movements, 'supportHeadings':support_headings,
                                    'groundingCorrections':grounded,'mutualGazeCorrections':mutual_gaze,
                                    'ensembleActions':group_changes,'sharedSeating':shared_seats}
    if seating['changes']:
        job['spatialImplementation']['seatingLayout'] = seating
    if window_placements:
        job['spatialImplementation']['windowPlacements'] = window_placements
    if fixture_placements:
        job['spatialImplementation']['fixturePlacements'] = fixture_placements
    if fixture_normalization:
        job['spatialImplementation']['fixtureNormalization'] = [fixture_normalization]
    from .full_space import compile_spatial_design
    def prepare_camera():
        job['spatialImplementation'].update(cameraMovement=resolve_tracking_direction(plan, source),
                                            cameraTransitions=resolve_camera_cuts(plan, source))

    partial = job.get('previsPartialExecution')
    base_plan = deepcopy(plan) if partial else plan
    try:
        plan = compile_spatial_design(job, plan, space, topology_review, prepare_camera=prepare_camera)
        if group_issues:
            report = job['spatialImplementation']
            report.setdefault('issues', []).extend(group_issues)
            report['status'] = 'incomplete'
    except ValueError as error:
        if not partial:
            job['spatialImplementation'].update(status='incomplete', reason=str(error),
                                                proposal=deepcopy(semantic))
            structure.update(spatialStatus='incomplete', physicalWalls=0)
            raise RuntimeError(f'전체 공간 프리비즈 미완료 · {error}') from error
        # The base stage already contains the available actors, props and
        # movement tracks. An unconfirmed connection cannot supply walls,
        # an opening, or a room-relative camera path.
        plan = base_plan
        context = plan['spatialContext']
        prepare_camera()
        skip = {'kind': 'spatial_design_unconfirmed', 'status': 'skipped', 'message': str(error)}
        report = job['spatialImplementation']
        report.update(status='incomplete', reason=str(error), topologySkip=skip, areas=[], environment=[],
                      openings=[], sceneryShots=[], physicalWalls=len(context['setGeometry']['walls']),
                      connectedRooms=False, proposal=deepcopy(semantic))
        report['issues'].append(skip)
        structure.update(topology='skipped', topologyReason=str(error), topologyEvidence=None)
    report = job['spatialImplementation']
    if skip := report.get('topologySkip'):
        structure.update(topology='skipped', topologyReason=skip['message'], topologyEvidence=None)
    if binding := job.get('spatialRouteReferences'):
        from .spatial_route_chain import apply_internal_route_references
        route_issues = []
        report['resolvedRouteReferences'] = apply_internal_route_references(
            plan, space, binding, source, skipped=route_issues if partial else None)
        if route_issues:
            report['issues'].extend(route_issues)
            report['status'] = 'incomplete'
    structure.update(spatialStatus=job['spatialImplementation']['status'],
                     physicalWalls=job['spatialImplementation']['physicalWalls'],
                     environmentCount=len(job['spatialImplementation']['environment']))
    return plan


def retry_spatial_passage_after_travel(job, plan, source):
    """A recovered locomotion track can provide the missing route evidence."""
    if (job.get('executionStructure') or {}).get('topology') == 'validated':
        return None
    semantic = job.get('spatialDesignForExecution') or job.get('spatialRawDesign') or {}
    kinds = {row['id']: row['kind'] for row in semantic.get('areas', ())}
    if not any(link['kind'] == 'door' and {kinds.get(link['from']), kinds.get(link['to'])} == {'interior','exterior'}
               for link in semantic.get('openings', ())):
        return None
    if not _semantic_door_stage(semantic, source, plan, job['duration']):
        return None
    from ..scene.scene_contract import SceneValidationError, validate_scene

    candidate = deepcopy(plan)
    context = candidate['spatialContext']
    context.pop('setGeometry', None)
    context.pop('connectedStage', None)
    trial = {**job, 'objectRegistry':deepcopy(job.get('objectRegistry') or {}),
             'executionStructure':deepcopy(job.get('executionStructure') or {})}
    try:
        candidate = automatic_space_plan(trial, candidate)
        if trial['executionStructure'].get('topology') != 'validated':
            return None
        candidate = validate_scene(candidate, job['duration'])
    except (SceneValidationError, ValueError):
        return None
    for key in ('spatialImplementation', 'spatialNormalizedDesign', 'spatialTopologyInferred',
                'executionStructure', 'objectRegistry', 'spatialDesignForExecution'):
        if key in trial:
            job[key] = trial[key]
    return candidate


def inferred_head_tracking(job, measurement):
    """Distinguish inferred look targets from source-authored eyelines."""
    if measurement.get("kind") != "tracking_direction" or measurement.get("bodyPart") != "head":
        return False
    plan = job.get("sceneDesign") or {}
    target = next((row for row in plan.get("subjects", ()) if row["id"] == measurement.get("target")), None)
    index = measurement.get("track")
    if target is None or type(index) is not int or not 0 <= index < len(plan.get("tracks", ())):
        return False
    linked = {row["requirementId"] for row in job.get("requiredActionTrace", ())
              if any(track["index"] == index for track in row.get("executionTracks", ()))}
    events = [row for row in job.get("sourceRequiredEvents", ()) if row["eventId"] in linked]
    return bool(events) and {row["eventId"] for row in events} == linked and all(
        row.get("sourceQuote") and row.get("target") != target["id"]
        and not _mentions_entity(row["sourceQuote"], target) for row in events
    )


def validate_layout(layout, duration):
    if not isinstance(layout, dict) or set(layout) != {"space", "cast", "shots"}:
        raise ValueError("spatialLayout에는 space, cast, shots가 필요합니다.")
    space = connected_space(layout["space"])
    if not space.get("walkableAreas"):
        raise ValueError("최소 한 개의 보행 가능 영역을 지정하세요.")
    validate_space(space)
    scene = {"cast": layout["cast"], "shots": layout["shots"], "duration": duration}
    placed = layout_subjects(space, scene)
    ids = {row["id"] for row in placed["subjects"]}
    if not placed["proxies"] or len(ids) != len(placed["subjects"]):
        raise ValueError("공간 객체 ID는 고유해야 하며 인물이 한 명 이상 필요합니다.")
    end = 0
    for shot in camera_plan(scene):
        timing(shot, duration)
        if shot["start"] != end or set(shot["camera"]["focus"]) - ids:
            raise ValueError("촬영 시간축과 촬영 대상을 확인하세요.")
        end = shot["end"]
    if end != duration:
        raise ValueError("촬영 구간이 전체 시간축을 덮어야 합니다.")


def setup(job):
    layout = job["spatialLayout"]
    source = job.get("scenePrompt") or job["request"]
    space = connected_space(layout["space"])
    scene = {"story": source, "duration": job["duration"], "aspect": job["aspect"],
             "cast": layout["cast"], "fixtures": space["fixtures"], "shots": layout["shots"]}
    subjects = layout_subjects(space, scene)["subjects"]
    events = source_required_events(source, subjects)
    subject_ids = {s["id"] for s in subjects}
    actors = {s["id"] for s in subjects if s["kind"] == "human"}
    navigation_targets = set(space["zones"]) | {
        fixture["id"] for fixture in space["fixtures"] if fixture.get("approach") is not None}
    requirements = []
    for row in events:
        if not row.get("acceptableActions") or row.get("subject") not in actors:
            continue
        requirement = {"id": row["eventId"], "sourceQuote": row["sourceQuote"],
                       "subject": row["subject"], "sourceCard": row["sourceCard"],
                       "acceptableActions": list(dict.fromkeys([row["action"], *row["acceptableActions"]]))}
        target = row.get("target")
        # A mentioned carried prop is not a navigation target. Travel is checked
        # against a registered destination mark or fixture approach in the layout.
        allowed_targets = navigation_targets if row["eventId"].startswith("travel_") else subject_ids
        if target in allowed_targets:
            requirement["target"] = target
        elif row["eventId"].startswith("travel_") and target is not None:
            row["mentionedObject"] = row.pop("target")
        requirements.append(requirement)
    job["sourceRequiredEvents"] = events
    scene["requirements"] = requirements
    return {"space": space, "scenario": scene}


def action_issue(row, case):
    """Validate goal relation types and leave the authored value intact on failure."""
    space = case["space"]
    mark = row.get("goal")
    operation = blocking_action(row)
    if operation in ("walk", "run"):
        if mark is None:
            return "goal_unresolved"
        if not isinstance(mark, dict):
            return "goal_must_be_an_object"
        relation = mark.get("relation")
        target = mark.get("targetId")
        if row.get("target") not in (None, target):
            return "action_target_differs_from_goal"
        if relation in ("at", "along") and target not in space["zones"]:
            return "destination_must_be_registered_mark"
        if relation == "near" and not any(r["id"] == target and r.get("approach") is not None
                                           for r in space["fixtures"]):
            return "destination_must_have_approach"
        if relation not in ("at", "along", "near"):
            return "unsupported_goal_relation"
        area = mark.get("viaAreaId")
        if (relation == "along" or area is not None) and area not in space["walkableAreas"]:
            return "goal_requires_walkable_area"
    entry = ACTIONS.get(operation)
    if entry and entry.target in ("seat", "bed", "surface") and not any(
            fixture["id"] == row.get("target") and fixture.get("support") == entry.target
            for fixture in space["fixtures"]):
        return "target_support_type_mismatch"
    return None


def _arrival_stop_markers(rows):
    for action in rows:
        time = action.get("start")
        if (blocking_action(action) != "stop" or action.get("end") != time
                or type(time) not in (int, float) or action.get("requirementIds") or action.get("target")):
            continue
        related = [row for row in rows if row.get("subject") == action.get("subject")]
        incoming = [row["id"] for row in related if row.get("end") == time and blocking_action(row) in ("walk", "run")]
        outgoing = [row["id"] for row in related if row.get("start") == time
                    and type(row.get("end")) in (int, float) and row["end"] > time
                    and blocking_action(row) in ("stand", "idle")]
        if len(incoming) == len(outgoing) == 1:
            yield {"actionId": action["id"], "time": time, "representedBy": incoming + outgoing}


def review_candidate(job, case, selections, schema):
    scene = case["scenario"]
    job["spatialRawDesign"] = deepcopy(selections)
    requirements = scene["requirements"]
    envelope = {**schema, "properties": {**schema["properties"], "actions": {"type": "array"}}}
    shape = contract_issues(selections, envelope)
    rows = selections.get("actions", []) if not shape else []
    if shape or any(not isinstance(row, dict) or not isinstance(row.get("id"), str) for row in rows):
        job["spatialDesignIssues"] = [{"path": row["path"], "reason": row["message"]} for row in shape]
        raise ValueError("공간 설계 응답이 스키마를 충족하지 못했습니다.")
    if case["space"].get("roomBounds"):
        receipts = list(_arrival_stop_markers(rows))
        if receipts:
            job["spatialArrivalMarkers"] = receipts
            markers = {row["actionId"] for row in receipts}
            rows = [row for row in rows if row["id"] not in markers]
            selections["actions"] = rows
    from .dynamic_motion import classify_execution_capability
    job["spatialCapabilityReview"] = [
        {"requirementId": req["id"], "operations": req["acceptableActions"],
         "status": classify_execution_capability(req["acceptableActions"])}
        for req in requirements]
    by_id = {req["id"]: [] for req in requirements}
    for row in rows:
        links = row.get("requirementIds")
        for ident in links if isinstance(links, list) else ():
            if isinstance(ident, str) and ident in by_id:
                by_id[ident].append(row.get("id"))
    trace = job["requiredActionTrace"] = [
        {"requirementId": req["id"], "sourceCard": req.get("sourceCard"), "actionIds": by_id[req["id"]],
         "design": "present" if by_id[req["id"]] else "missing", "execution": "not_attempted"}
        for req in requirements]
    invalid = {}
    action_schema = schema["properties"]["actions"]["items"]
    for row in rows:
        try:
            reason = action_issue(row, case)
            issues = contract_issues(row, action_schema)
            if not reason and issues:
                reason = f"{issues[0]['path']}: {issues[0]['message']}"
            if not reason:
                authored_direction({"actions": [row], "performance": []}, requirements, source=scene["story"])
                timing(row, scene["duration"])
        except (KeyError, TypeError, ValueError) as error:
            reason = str(error)
        if reason:
            invalid[row["id"]] = reason
    if len({row["id"] for row in rows}) != len(rows):
        raise ValueError("공간 설계에서 행동 ID가 중복됐습니다.")
    job["spatialDesignIssues"] = [{"actionId": key, "reason": value} for key, value in invalid.items()]
    job["spatialNormalizedDesign"] = deepcopy(authored_direction(
        {"actions": [row for row in rows if row["id"] not in invalid], "performance": selections["performance"]},
        requirements, source=scene["story"]))
    for row in trace:
        if any(ident in invalid for ident in row["actionIds"]):
            row["execution"] = "rejected_design_relation"
        elif row["design"] == "present" and not job["spatialNormalizedDesign"]["coverage"][row["requirementId"]]:
            row["execution"] = "normalization_loss"
    if invalid or any(row["design"] == "missing" for row in trace):
        # Prefixes before an invalid action and independent actors are still inspectable.
        blocked = {}
        for row in rows:
            operation = blocking_action(row)
            entry = ACTIONS.get(operation)
            state_dependency = (entry is None or entry.channel in ("movement", "posture")
                                or entry.target in ("prop", "surface"))
            if row["id"] in invalid and state_dependency and type(row.get("start")) in (int, float):
                actor = row.get("subject")
                blocked[actor] = min(blocked.get(actor, row["start"]), row["start"])
        safe = [row for row in job["spatialNormalizedDesign"]["actions"]
                if row["end"] <= blocked.get(row["subject"], float("inf"))]
        unaffected = {action["id"] for action in safe}
        for row in trace:
            if row["execution"] == "not_attempted" and row["actionIds"] and not unaffected.intersection(row["actionIds"]):
                row["execution"] = "blocked_by_dependency"
        if safe:
            from .space_prototype.actions import compile_actions
            try:
                subjects = layout_subjects(case["space"], scene)["subjects"]
                partial = compile_actions(case["space"], subjects, safe, shots=scene["shots"])
            except (KeyError, TypeError, ValueError) as error:
                job["spatialExecutionError"] = str(error)
            else:
                job["spatialPartialExecution"] = partial
                retained = {decision["selection"]["id"] for decision in partial["decisions"]}
                for row in trace:
                    if row["execution"] == "not_attempted" and set(row["actionIds"]) & retained:
                        row["execution"] = "partial"
        raise ValueError("공간 설계에 누락되거나 실행할 수 없는 필수 행동이 있습니다. 단계별 기록을 확인하세요.")
    return trace


async def run_spatial(job, client, request, history, emit):
    from .execution import run_scene
    from .event_trace import record_design, record_execution
    from ..scene.scene_contract import legacy_plan

    job["sceneRenderGate"] = {"status": "blocked_spatial_validation"}
    case = setup(job)
    source = case["scenario"]["story"]
    record_design(job, source)
    packet = selection_request(case["space"], case["scenario"])
    packet["input"]["shots"] = case["scenario"]["shots"]
    space = case["space"]
    packet["input"]["spaceRelations"] = {
        "at": {"targetType": "floor_mark", "targets": list(space["zones"])},
        "along": {"targetType": "floor_mark", "requiresArea": list(space["walkableAreas"])},
        "near": {"targetType": "fixture_with_approach",
                 "targets": [row["id"] for row in space["fixtures"] if row.get("approach")]},
        "support": [{"id": row["id"], "type": row["support"]} for row in space["fixtures"] if row.get("support")],
    }
    job["executionStructure"] = {"path": SPATIAL_PATH, "version": 2, "spaceRevision": digest(case["space"]), "layoutSource": "supplied", "fallback": False}
    emit("log", f"[previs-mode] 실행 구조 {SPATIAL_PATH} · 공간 {job['executionStructure']['spaceRevision'][:12]}")
    from .policy import INITIAL_DESIGN_STAGE
    response = await request("responses", selection_body(packet, job["initialDesignRequestedModel"]),
                             stage_label=INITIAL_DESIGN_STAGE)
    job["rawSceneModelResponse"] = response
    job["initialDesignModel"] = (response.get("_model_route") or {}).get("model") or response.get("model")
    selections = extract_scene_object(response)
    trace = review_candidate(job, case, selections, packet["schema"])
    record_design(job, source)
    try:
        plan, _, motion, review = build({**case, "selections": selections}, Stages())
    except (TypeError, ValueError, KeyError) as error:
        for row in trace:
            if row["design"] == "present":
                row["execution"] = "execution_conversion_failed"
        job["spatialExecutionError"] = str(error)
        record_execution(job, source, {})
        raise
    outcomes = implementation(motion["direction"], motion)
    job["spatialImplementation"] = outcomes
    job["spatialShotDesign"] = {"authored": deepcopy(case["scenario"]["shots"]),
                                "resolved": deepcopy(plan["scenes"]), "changes": review["cameraAdjustments"]}
    for row in trace:
        linked = [entry for entry in outcomes if row["requirementId"] in entry["requirementIds"]]
        row["execution"] = ("partial" if any(entry["compiledLevel"] for entry in linked)
                            else "delegated" if linked and all(entry["status"] == "delegated" for entry in linked)
                            else "execution_conversion_failed")
    if review["designIssues"] or review["motionIssues"]:
        job["spatialExecutionError"] = {"design": review["designIssues"], "motion": review["motionIssues"]}
        if not job.get('previsPartialExecution'):
            raise ValueError("공통 공간 실행 계획이 필수 검증을 통과하지 못했습니다.")
        from .execution import record_previs_validation_skip
        record_previs_validation_skip(job, 'supplied_spatial_execution',
                                      [*review['designIssues'], *review['motionIssues']], emit)
    # Keep authored IDs in the audit and supply the derived card link to the existing motion gate.
    cards = {req["id"]: req.get("sourceCard") for req in case["scenario"]["requirements"]}
    for index, (track, decision) in enumerate(zip(plan["tracks"], motion["decisions"])):
        selection = decision["selection"]
        card = {cards[key] for key in selection["requirementIds"]} - {None}
        if len(card) == 1:
            track["sourceCard"] = next(iter(card))
        for row in trace:
            if row["requirementId"] in selection["requirementIds"]:
                row.setdefault("executionTracks", []).append({"index": index, "actionId": selection["id"],
                                                              "start": track["start"], "end": track["end"],
                                                              "subject": track["subject"], "action": track["action"],
                                                              "target": track.get("target")})
    job.update(sceneDesign=plan, plan=legacy_plan(plan), sceneAdapter={
        "status": "execution_ready", "unresolved": [], "executionIntegrity": {"passed": True, "issues": []}},
        sceneDirection=None, serverSceneCorrection={"runtime": {}, "changes": []},
        sceneState={}, relationQuality={"passed": True},
        runtimeCorrectionBudget={"used": 0, "limit": 0})
    emit("checkpoint", None)
    try:
        return await run_scene(client, job, plan, history, emit, prepared=True)
    finally:
        measured = {row["eventId"] for row in job.get("requiredLocomotion", {}).get("runtime", ())
                    if row["trajectoryStatus"] == "verified"}
        for row in trace:
            if row["requirementId"] in measured:
                row["execution"] = "implemented"
