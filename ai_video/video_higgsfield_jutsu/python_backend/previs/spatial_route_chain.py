"""Resolve an authored internal route independently of an exterior entry door."""

from copy import deepcopy
import re

from ..resources.scene_props import scene_prop_key
from ..scene.scene_intent import source_scene_sections
from .space_prototype.actions import check_paths
from .space_prototype.connected_space import connected_space
from .spatial_phases import source_has_dimensions


_WALK = frozenset({'walk', 'run', 'move'})
_ENTRY = re.compile(r'현관문|정문|외부\s*출입문|\b(?:front|exterior|entry)\s+door\b', re.I)
_CONNECT = re.compile(r'이어지|연결|통하|거쳐|사이|\b(?:connect\w*|link\w*|between|via|through)\b', re.I)
_TRAVEL = re.compile(r'들어|다가|이동|따라|향해|걸어|도착|\b(?:enter\w*|walk\w*|follow\w*|approach\w*|move\w*)\b', re.I)


_PASSAGE = re.compile(r'통로|복도|연결로|\b(?:hallway|corridor|passage)\b', re.I)
_AREA_ALIASES = (
    {'entrance', 'entryway', 'foyer', '현관'},
    {'living room', 'lounge', '거실'},
    {'hallway', 'corridor', 'passage', '통로', '복도', '연결로'},
    {'waiting room', '대기실'},
    {'meeting room', '회의실'},
)


def _names(area):
    label = area['label'].casefold().strip()
    names = {name.strip() for name in re.split(r'[()（）/]', label) if name.strip()} | {label}
    for aliases in _AREA_ALIASES:
        if names & aliases:
            return names | aliases
    return names


def _mentions(text, area):
    return any(re.search(r'(?<![\w-])' + re.escape(name) + r'(?![a-z0-9_-])', text.casefold())
               for name in _names(area))


def _internal_chain(semantic, source):
    areas = {row['id']: row for row in semantic.get('areas', ()) if row['kind'] == 'interior'}
    if not 2 <= len(areas) <= 7:
        return None
    # One literal description must establish the ordered route. A door-opening
    # sentence alone establishes no interior adjacency.
    candidates = {}
    quotes = dict.fromkeys([*(row.get('sourceQuote', '') for row in areas.values()), *source.splitlines()])
    occupied = {row['id'] for row in semantic.get('areas', ())}
    passage_id = 'source_internal_passage'
    for quote in quotes:
        if (not quote or quote not in source or not _CONNECT.search(quote)
                or re.match(r'\s*\**(?:카메라|씬\s*연출|camera)\s*[:：]', quote, re.I)):
            continue
        hits = [key for key, area in areas.items() if _mentions(quote, area)]
        if len(hits) != len(areas):
            continue
        if len(hits) > 2:
            # A phrase such as "A to B via C" mentions the intermediate last.
            via = _PASSAGE.search(quote)
            middle = [key for key in hits if via and _mentions(via[0], areas[key])]
            if len(hits) != 3 or len(middle) != 1:
                continue
        else:
            middle = []
        ends = [key for key in hits if key not in middle]
        ends.sort(key=lambda key: min(quote.casefold().index(name) for name in _names(areas[key])
                                     if name in quote.casefold()))
        via = _PASSAGE.search(quote)
        if len(areas) == 2 and via and passage_id not in occupied:
            middle = [passage_id]
        chain = (ends[0], *middle, ends[1])
        candidates.setdefault(chain, quote)
    # A shorter mention of the same endpoints does not contradict a named passage.
    for chain in tuple(candidates):
        if len(chain) == 3 and chain[1] == passage_id:
            candidates.pop((chain[0], chain[-1]), None)
    if len(candidates) != 1:
        return None
    chain, quote = next(iter(candidates.items()))
    # Do not erase an authored internal door.
    if any(row['kind'] == 'door' and row.get('sourceQuote') in source and not _ENTRY.search(row['sourceQuote'])
           for row in semantic.get('openings', ())):
        return None
    if passage_id in chain and passage_id not in areas:
        areas[passage_id] = {'id': passage_id, 'label': _PASSAGE.search(quote)[0], 'kind': 'interior',
                             'sourceQuote': quote, 'imageId': ''}
    return areas, chain, quote


def _door_target(action):
    return action.get('target') or action.get('interactionTarget')


def _collective_arrival(text, area, actor_count):
    counts = {'두': 2, '세': 3, '네': 4, '다섯': 5, '여섯': 6, '일곱': 7, '여덟': 8,
              'two': 2, 'three': 3, 'four': 4, 'five': 5, 'six': 6, 'seven': 7, 'eight': 8}
    for clause in re.split(r'[.!?\n]+', text):
        if not _mentions(clause, area) or not _TRAVEL.search(clause):
            continue
        if re.search(r'(?:모두가|전원이|일행\s*모두|\ball\s+(?:of them|characters)\b)', clause, re.I):
            return True
        match = re.search(r'(?<!\w)(두|세|네|다섯|여섯|일곱|여덟|[2-8])\s*(?:사람|명)|'
                          r'\b(?:all\s+)(two|three|four|five|six|seven|eight|[2-8])\b', clause, re.I)
        if match:
            count = next(value.casefold() for value in match.groups() if value is not None)
            if counts.get(count, int(count) if count.isdigit() else 0) == actor_count:
                return True
    return False


def _entry_opening(semantic, entry_area, source, targets):
    fixtures = [row for row in semantic.get('environment', ())
                if row.get('area') == entry_area and row['kind'] == 'architecture'
                and _ENTRY.search(row['label']) and row.get('sourceQuote') and row['sourceQuote'] in source
                and targets.intersection((row['id'], row.get('objectId') or row['id']))]
    if fixtures:
        return fixtures[0] if len(fixtures) == 1 else None
    proposals = {row['objectId']: row for row in semantic.get('openings', ())
                 if row.get('kind') == 'door' and entry_area in (row['from'], row['to'])
                 and row.get('objectId') in targets and row.get('sourceQuote')
                 and _ENTRY.search(row['sourceQuote']) and row['sourceQuote'] in source}
    if not proposals:
        # An open internal connection sometimes carries the operated door ID.
        # Its own evidence stays on the passage; the door needs a separate,
        # literal first-scene clause that names it and describes opening it.
        ids = {row['objectId'] for row in semantic.get('openings', ())
               if row.get('kind') == 'open' and entry_area in (row['from'], row['to'])
               and row.get('objectId') in targets}
        quotes = [part.strip() for part in re.split(r'(?<=[.!?])\s+|\n+', source)
                  if _ENTRY.search(part) and _TRAVEL.search(part)
                  and re.search(r'열(?:고|어|면서|면|자)|\bopen(?:s|ed|ing)?\b', part, re.I)]
        if len(ids) == len(quotes) == 1:
            proposals[next(iter(ids))] = {'sourceQuote': quotes[0]}
    if len(proposals) == 1:
        ident, opening = next(iter(proposals.items()))
        return {'id': ident, 'area': entry_area, 'label': _ENTRY.search(opening['sourceQuote'])[0],
                'kind': 'architecture', 'placement': 'edge', 'objectId': ident,
                'sourceQuote': opening['sourceQuote'], 'imageId': ''}
    return None


def bind_environment_ids(direction, semantic, source):
    """Canonicalize references to environment proposals already linked to a physical subject."""
    if not isinstance(semantic, dict):
        return []
    props = {row['id'] for row in direction.get('subjects', ()) if row.get('kind') == 'prop'}
    claimed = {row['id'] for row in direction.get('subjects', ())}
    claimed.update(row['id'] for row in semantic.get('areas', ()))
    aliases = {}
    for row in semantic.get('environment', ()):
        ident, target = row['id'], row.get('objectId')
        evidence = row.get('sourceQuote')
        if ident not in claimed and target in props and evidence and evidence in source:
            aliases.setdefault(ident, set()).add(target)
    bound = {ident: next(iter(targets)) for ident, targets in aliases.items() if len(targets) == 1}
    if not bound:
        return []
    scalar = {'subject', 'target', 'owner', 'prop', 'parent', 'releaseTarget', 'facingTarget', 'interactionTarget'}
    changes = []

    def rewrite(node, path):
        if isinstance(node, dict):
            for key, value in node.items():
                item_path = f'{path}.{key}' if path else key
                if key in scalar and isinstance(value, str) and value in bound:
                    node[key] = bound[value]
                    changes.append({'path': item_path, 'proposalId': value, 'objectId': bound[value]})
                elif key == 'focus' and isinstance(value, list) and all(isinstance(ident, str) for ident in value):
                    node[key] = list(dict.fromkeys(bound.get(ident, ident) for ident in value))
                    changes.extend({'path': item_path, 'proposalId': ident, 'objectId': bound[ident]}
                                   for ident in value if ident in bound)
                else:
                    rewrite(value, item_path)
        elif isinstance(node, list):
            for index, row in enumerate(node):
                rewrite(row, f'{path}[{index}]')

    rewrite(direction, '')
    return changes


def prepare_internal_route_references(direction, semantic, source, registry):
    """Compile source-backed area references without adding rooms to the prop registry."""
    from .space_prototype.space import identifier
    from .spatial_phases import hydrate_direction
    from ..scene.scene_contract import SceneValidationError

    if not isinstance(semantic, dict) or source_has_dimensions(source):
        return None
    route = _internal_chain(semantic, source)
    if not route:
        return None
    areas, chain, quote = route
    cards = source_scene_sections(source)
    if not cards:
        return None
    subjects = {row['id']: row for row in direction.get('subjects', ())}
    objects = {row['id']: row for row in registry['objects']}
    beats = direction.get('beats', ())
    door_actions = [action for beat in beats if beat.get('card') == 0
                    for action in beat.get('actions', ()) if action.get('action') == 'open_door'
                    and subjects.get(action.get('subject'), {}).get('kind') == 'human']
    targets = {_door_target(action) for action in door_actions}
    opening = _entry_opening(semantic, chain[0], cards[0]['text'], targets)
    if opening:
        ident = opening.get('objectId') or opening['id']
        existing = subjects.get(ident) or objects.get(ident)
        if not identifier(ident) or ident in areas or existing and scene_prop_key(existing) != 'door':
            raise SceneValidationError([{'path': 'spatialDesign.openings', 'objectId': ident,
                                         'message': 'physical opening ID conflicts with a registered object'}])
        if ident not in subjects:
            label = opening['label']
            if scene_prop_key(label) != 'door':
                label += ' (Door)'
            door = {'id': ident, 'label': label, 'kind': 'prop'}
            direction['subjects'].append(hydrate_direction({'subjects': [door]})['subjects'][0])
        if ident not in objects:
            registry['objects'].append({'id': ident, 'label': opening['label'], 'kind': 'prop',
                                        'source': 'spatial_opening', 'required': True, 'assetIds': [],
                                        'role': 'door'})
        for action in door_actions:
            if _door_target(action) in (ident, opening['id']):
                action['target'] = ident
                if action.get('interactionTarget') in (ident, opening['id']):
                    action['interactionTarget'] = None
    elif not any(scene_prop_key(subjects.get(ident)) == 'door' for ident in targets):
        return None

    references = []
    confirmed_rooms = {}
    # The generic scene compiler only accepts physical targets. Preserve the typed
    # destination for spatial execution and compile the unchanged action separately.
    for beat in beats:
        card = beat.get('card')
        if type(card) is not int or not 0 <= card < len(cards):
            continue
        states = (beat.get('continuity') or {}).get('endStates', ())
        for action in beat.get('actions', ()):
            actor = action.get('subject')
            area = action.get('target')
            verb = action.get('action')
            if card == 0 and verb == 'open_door' and actor in subjects and opening:
                confirmed_rooms[actor] = chain[0]
            gaze = action.get('bodyPart') == 'head' and verb in ('turn', 'listen')
            if area not in areas or area in subjects or not (verb in _WALK | {'gesture', 'point'} or gaze):
                continue
            text = cards[card]['text']
            if not _mentions(text, areas[area]):
                continue
            state_rooms = {state.get('target') for state in states if state.get('subject') == action.get('subject')
                           and state.get('target') in areas}
            destination = area
            if verb in _WALK:
                if card == 0 and opening:
                    destination = chain[0]
                elif card == 0 and len(state_rooms) == 1:
                    destination = next(iter(state_rooms))
                confirmed_rooms[actor] = destination
            references.append({'kind': 'movement' if verb in _WALK else ('gaze' if gaze else 'gesture'),
                               'action': verb, 'subject': action.get('subject'), 'sourceCard': card,
                               'area': destination, 'proposedArea': area})
            action['target'] = None
            if (action.get('motion') or {}).get('reference') == 'target':
                action['motion'] = {**action['motion'], 'reference': 'absolute', 'mode': None, 'distance': None}
        for state in states:
            area = state.get('target')
            if area in areas and area not in subjects:
                actor = state['subject']
                destination = area if _mentions(cards[card]['text'], areas[area]) else confirmed_rooms.get(actor, area)
                references.append({'kind': 'state', 'subject': actor, 'sourceCard': card,
                                   'area': destination, 'proposedArea': area})
                state['target'] = None
                state['position'] = None
    return {'areas': list(areas), 'route': list(chain), 'sourceQuote': quote,
            'opening': opening and (opening.get('objectId') or opening['id']), 'references': references}


def apply_internal_route_references(plan, space, binding, source, *, skipped=None):
    """Validate preserved destinations and bind directional actions to final room coordinates."""
    from math import atan2, degrees
    from ..resources.scene_motion import sample_track
    from ..scene.scene_contract import SceneValidationError

    bounds = space.get('roomBounds', {})
    cards = source_scene_sections(source)
    issues = []
    matched = []
    for ref in binding['references']:
        actor, card, area = ref['subject'], ref['sourceCard'], ref['area']
        kind = ref['kind']
        rect = bounds.get(area)
        interval = cards[card]['range'] if 0 <= card < len(cards) else None
        tracks = [row for row in plan['tracks'] if row['subject'] == actor and row.get('sourceCard') == card
                  and (row['action'] in _WALK if kind == 'movement' else row['action'] == ref.get('action'))]
        if rect and interval and (tracks or kind == 'state'):
            if kind in ('movement', 'state'):
                instant = max(row['end'] for row in tracks) if kind == 'movement' else interval[1] - 1e-5
                x, y, _ = sample_track(plan, actor, instant)['position']
                if not (rect[0] < x < rect[2] and rect[1] < y < rect[3]):
                    issues.append({'path': 'spatialRouteReferences', 'objectId': actor,
                                   'message': f'{kind} does not reach {area} on source card {card + 1}'})
                    continue
            else:
                target = [(rect[0] + rect[2]) / 2, (rect[1] + rect[3]) / 2, 1.3]
                for track in tracks:
                    x, y, _ = sample_track(plan, actor, track['start'])['position']
                    if kind == 'gaze':
                        track['yaw'] = degrees(atan2(x - target[0], target[1] - y))
                    elif track['action'] == 'point':
                        track['handPosition'] = target
            matched.append(ref)
        else:
            issues.append({'path': 'spatialRouteReferences', 'objectId': actor,
                           'message': f'{kind} has no executable track or room {area} on source card {card + 1}'})
    if issues:
        if skipped is None:
            raise SceneValidationError(issues)
        skipped.extend({'kind': 'spatial_action_reference_skipped', **issue} for issue in issues)
    return matched


def resolve_open_room_chain(semantic, source, plan, direction, duration):
    if not isinstance(semantic, dict) or source_has_dimensions(source):
        return None
    route = _internal_chain(semantic, source)
    cards = source_scene_sections(source)
    if not route or not cards:
        return None
    areas, chain, quote = route
    actors = {row['id']: row for row in plan['subjects'] if row['kind'] == 'human'}
    if not 1 <= len(actors) <= 8 or any(row.get('geometryLocked') or abs(row['position'][2]) > .15
                                       for row in actors.values()):
        return None
    source_cards = {}
    for beat in direction.get('beats', ()):
        card = beat.get('card')
        if type(card) is not int or not 0 <= card < len(cards):
            continue
        section = cards[card]
        prose = re.split(r'(?im)^\s*\**(?:카메라|씬\s*연출|camera)\s*[:：]', section['text'], maxsplit=1)[0]
        if not section['range'] or not _TRAVEL.search(prose):
            continue
        for action in beat.get('actions', ()):
            target = action.get('target')
            if (action.get('action') in _WALK and action.get('subject') in actors
                    and target in areas and _mentions(prose, areas[target])):
                source_cards.setdefault(card, {})[action['subject']] = (target, action)
    if not source_cards:
        return None
    closing = max(source_cards)
    arrivals = {key: action for key, (area, action) in source_cards[closing].items() if area == chain[-1]}
    if not arrivals:
        return None
    if _collective_arrival(cards[closing]['text'], areas[chain[-1]], len(actors)):
        for ident in actors:
            arrivals.setdefault(ident, None)
    first = min(source_cards)
    entry_beats = [action for beat in direction.get('beats', ()) if beat.get('card') == first
                   for action in beat.get('actions', ()) if action.get('action') == 'open_door'
                   and action.get('subject') in actors]
    entry = next((row for row in semantic.get('environment', ())
                  if row['area'] == chain[0] and _ENTRY.search(row['label'])
                  and row.get('sourceQuote') and row['sourceQuote'] in cards[first]['text']), None)
    if entry is None:
        entry = _entry_opening(semantic, chain[0], cards[first]['text'],
                               {_door_target(action) for action in entry_beats})
    if not entry or not entry_beats or any(_door_target(row) not in (entry.get('objectId'), entry['id'])
                                          and scene_prop_key(next((s for s in plan['subjects']
                                              if s['id'] == _door_target(row)), None)) != 'door'
                                          for row in entry_beats):
        return None
    from ..scene.scene_execution_links import _mentions_entity

    entry_clauses = [sentence for sentence in re.split(r'(?<=[.!?])\s+|\n+', cards[first]['text'])
                     if entry['sourceQuote'] in sentence and _TRAVEL.search(sentence)]
    visitors = {action['subject'] for beat in direction.get('beats', ()) if beat.get('card') == first
                for action in beat.get('actions', ()) if action.get('action') in _WALK
                and action.get('target') in chain and action.get('subject') in actors
                and any(_mentions_entity(line, actors[action['subject']]) for line in entry_clauses)}
    visitors.update(action['subject'] for action in entry_beats)
    hosts = {actor for actor, (target, _) in source_cards[first].items() if target == chain[0]} - visitors
    if not visitors or not set(arrivals) <= visitors | hosts or first >= closing:
        return None

    candidate = deepcopy(plan)
    semantic = deepcopy(semantic)
    known_areas = {row['id'] for row in semantic['areas']}
    semantic['areas'].extend(row for key, row in areas.items() if key not in known_areas)
    if not any(row['id'] == entry['id'] for row in semantic['environment']):
        semantic['environment'].append(deepcopy(entry))
    enclosure_width = max(3.1, len(actors)*.76 + .4)
    width = enclosure_width - .35
    lengths = [2.45, *([1.65] * (len(chain)-2)), 5.4]
    approach = 'entry_approach'
    if approach in areas:
        return None
    labels = {key: row['label'] for key, row in areas.items()}
    labels[approach] = 'Approach'
    room_specs = [(approach, [-enclosure_width/2, -2, enclosure_width/2, 0])]
    room_specs.extend((key, [-half_width, 0, half_width, length])
                      for key, length in zip(chain, lengths)
                      for half_width in [enclosure_width/2 + (1.5 if key == chain[-1] else 0)])
    rooms = [{'id': key, 'label': labels[key], 'summary': labels[key], 'bounds': bounds, 'height': 2.9,
              'kind': 'interior', 'zones': {}, 'fixtures': [], 'walkableAreas': {}}
             for key, bounds in room_specs]
    entry_width = min(width, max(1.05, (len(visitors)-1)*.76 + .72))
    links = [{'id': f'route_opening_{i+1}', 'from': a, 'to': b, 'side': 'north',
              'width': entry_width if i == 0 else width,
              'vertical': [0, 2.65], 'sourceQuote': entry['sourceQuote'] if i == 0 else quote}
             for i, (a, b) in enumerate(zip([approach, *chain], chain))]
    space = connected_space({'version': 1, 'id': 'designed_space', 'summary': candidate['description'],
                             'rooms': rooms, 'connections': links})

    by_id = {row['id']: row for row in candidate['subjects']}
    target = _door_target(entry_beats[0])
    door = by_id.get(target) or by_id.get(entry.get('objectId'))
    if door and (scene_prop_key(door) != 'door' or door.get('geometryLocked')):
        return None
    if door is None:
        door = {'id': entry['id'], 'kind': 'prop', 'label': entry['label'], 'shape': 'box',
                'color': [.55, .41, .30], 'propType': 'door'}
        if door['id'] in by_id:
            return None
        candidate['subjects'].append(door)
    operator = entry_beats[0]['subject']
    if operator not in visitors:
        return None
    order = sorted(visitors, key=lambda ident: (ident == operator, actors[ident]['position'][0], ident))
    lanes = {ident: (index-(len(order)-1)/2)*.76 for index, ident in enumerate(order)}
    for index, ident in enumerate(sorted(hosts)):
        lanes[ident] = (len(order)/2 + .5 + index//2)*.76 * (-1 if index % 2 == 0 else 1)
    door.update(position=[0, 0, 0], yaw=0, size=[entry_width, .12, 2.1], sizeMode='dimensions')
    for row in semantic['environment']:
        if row['id'] == entry['id']:
            row['objectId'] = door['id']
    # The exterior leaf is independent from both clear internal apertures.
    exterior_ids = {ident for ident in (entry['id'], entry.get('objectId'), door['id']) if ident}
    semantic['openings'] = [row for row in semantic['openings']
                            if row.get('objectId') not in exterior_ids or row.get('kind') == 'window']
    left, right = cards[first]['range']
    tail_start, tail_end = cards[closing]['range']
    if min(right-left, tail_end-tail_start) < 1 or tail_end > duration + 1e-6:
        return None
    interior_end = sum(lengths[:-1])
    waiting = {}
    moves = []
    affected = visitors | hosts

    def motion(actor, card, start, end, stop, evidence):
        moves.append({'subject': actor, 'action': 'walk', 'channel': 'movement', 'target': None,
                      'start': start, 'end': end, 'position': stop, 'yaw': 0 if card == closing or actor in visitors else 180,
                      'sourceCard': card, 'motion': {'reference': 'absolute', 'distance': None,
                                                     'mode': 'linear', 'evidence': evidence}})
    for actor in affected:
        x = lanes[actor]
        initial = [x, (-.34 if actor == operator else -.60) if actor in visitors else interior_end+.55, 0]
        waiting[actor] = [x, .95 if actor in visitors else 1.66, 0]
        by_id[actor]['position'] = initial
        by_id[actor]['yaw'] = 0 if actor in visitors else 180
        if actor == operator:
            # Follow the inward handle arc before crossing fully into the room.
            motion(actor, first, left+.28, left+.82, [max(0, x-.28), .57, 0], entry['sourceQuote'])
        motion(actor, first, left + (.82 if actor in visitors else 0), right, waiting[actor][:],
               entry['sourceQuote'] if actor in visitors else quote)
        if actor in arrivals:
            motion(actor, closing, tail_start + (.22 if actor in visitors else 0), tail_end,
                   [x, interior_end + (1.10 if actor in hosts else .56), 0], quote)

    tracks = []
    for track in candidate['tracks']:
        actor = track['subject']
        if actor in affected and (track.get('sourceCard') in (first, closing)
                                  and track.get('channel') == 'movement'
                                  or track.get('sourceCard') == first and track['action'] == 'open_door'):
            continue
        if actor in waiting and right <= track['start'] < tail_start:
            track['position'] = waiting[actor][:]
        tracks.append(track)
    tracks.append({'subject': operator, 'action': 'open_door', 'channel': 'gesture', 'target': door['id'],
                   'start': left, 'end': left+.82, 'position': by_id[operator]['position'][:], 'yaw': 0, 'hand': 'right',
                   'sourceCard': first})
    candidate['tracks'] = sorted([*tracks, *moves], key=lambda row: row['start'])
    from ..scene.scene_passage import passage_path
    from ..resources.scene_motion import sample_track

    for actor in sorted(visitors):
        steps = [step for step in moves if step['subject'] == actor and step['sourceCard'] == first]
        for step in steps:
            origin = sample_track(candidate, actor, step['start'])['position']
            if orientation := passage_path(door, [origin, step['position']]):
                step['passage'] = {'boundary': door['id'], 'sourceQuote': entry['sourceQuote'],
                                   'direction': 'inward', 'orientation': orientation,
                                   'startPosition': origin[:], 'endPosition': step['position'][:]}
                break
        else:
            return None
    audit = check_paths(space, candidate, duration)
    if audit['issues']:
        return None
    topology = {'rooms': [{key: row[key] for key in ('id','label','bounds','height')} for row in rooms],
                'connections': links, 'internalRoute': list(chain), 'exteriorDoor': door['id'],
                'arrivals': sorted(arrivals), 'sourceQuote': quote, 'pathChecks': audit}
    return candidate, space, topology, semantic
