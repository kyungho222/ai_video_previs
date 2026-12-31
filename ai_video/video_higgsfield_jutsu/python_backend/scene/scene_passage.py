"""Keep source-backed travel through an identified boundary distinct from obstacle avoidance."""
import re
import math

from ..resources.scene_motion import _scene_rotate_xy, face_camera_yaw, sample_track

_IN = re.compile(r"들어(?:오|와|온|가|갔|간)|진입|\b(?:enter\w*|(?:walk|run|step)\w*\s+into)\b", re.I)
_OUT = re.compile(r"나(?:오|와|온|가|갔|간)|퇴장|\b(?:exit\w*|(?:walk|run|step)\w*\s+out)\b", re.I)
_THROUGH = re.compile(r"통과|가로지|건너|넘어서|지나(?:서|가|간|갔|\s|$)|\b(?:cross\w*|through)\b", re.I)
_OPEN = re.compile(r"열(?:고|어|면서|고서)|개방|\bopen\w*\b", re.I)
_NEGATED = re.compile(r"않|못\s*하|금지|\b(?:not|never|without)\b", re.I)


def passage_path(boundary, points):
    """Return the signed crossing of the aperture, or zero for an invalid path."""
    center, yaw, size = boundary['position'], boundary['yaw'], boundary['size']
    thin = 0 if size[0] < size[1] else 1
    wide = 1 - thin
    if size[thin] > size[wide] * .5 or size[2] <= .35:
        return 0
    local = [_scene_rotate_xy([point[i] - center[i] for i in range(3)], -yaw) for point in points]
    start, end = local[0][thin], local[-1][thin]
    if start * end >= 0 or min(abs(start), abs(end)) < size[thin] * .5:
        return 0
    sign = 1 if end > start else -1
    hits = []
    for a, b in zip(local, local[1:]):
        if (a[thin] < 0 <= b[thin]) or (b[thin] < 0 <= a[thin]):
            fraction = -a[thin] / (b[thin] - a[thin])
            along = a[wide] + (b[wide] - a[wide]) * fraction
            hits.append(abs(along) <= size[wide] * .5)
    return sign if hits == [True] else 0


def _finish_across(boundary, start, end, actor_width):
    """Complete an otherwise source-linked route whose endpoint stops on the threshold."""
    center, yaw, size = boundary['position'], boundary['yaw'], boundary['size']
    thin = 0 if size[0] < size[1] else 1
    wide = 1 - thin
    if size[thin] > size[wide] * .5 or size[2] <= .35:
        return None
    origin = _scene_rotate_xy([start[i] - center[i] for i in range(3)], -yaw)
    local = _scene_rotate_xy([end[i] - center[i] for i in range(3)], -yaw)
    if abs(origin[thin]) <= size[thin] * .5 or abs(local[wide]) > size[wide] * .5:
        return None
    clearance = size[thin] * .5 + .55 * actor_width
    if abs(local[thin]) > clearance:
        return None
    local[thin] = -clearance if origin[thin] > 0 else clearance
    world = _scene_rotate_xy(local, yaw)
    return [world[i] + center[i] for i in range(3)]


def _anchored_entry(boundary, track, tracks, objects, source):
    """Use a named destination beyond the opening to disambiguate the opening side."""
    from .scene_relations import source_has_coordinates

    motion = track.get('motion') or {}
    if (track['start'] != 0 or motion.get('reference') == 'absolute'
            and source_has_coordinates(motion.get('evidence'), track.get('position', ()), source)):
        return None
    priority = {'walk': 0, 'run': 0, 'move': 0, 'sit': 1, 'reach': 2, 'hold': 2}
    subsequent = sorted((row for row in tracks if row['subject'] == track['subject']
                         and row['action'] in priority
                         and row['start'] >= track['end']
                         and row.get('target') in objects and row['target'] != boundary['id']),
                        key=lambda row: (row['start'], priority[row['action']]))
    if not subsequent or (len(subsequent) > 1 and subsequent[0]['start'] == subsequent[1]['start']
                          and priority[subsequent[0]['action']] == priority[subsequent[1]['action']]
                          and subsequent[0]['target'] != subsequent[1]['target']):
        return None
    anchor = objects[subsequent[0]['target']]['position']
    center, yaw, size = boundary['position'], boundary['yaw'], boundary['size']
    thin = 0 if size[0] < size[1] else 1
    wide = 1 - thin
    if size[thin] > size[wide] * .5 or size[2] <= .35:
        return None
    local = _scene_rotate_xy([anchor[i] - center[i] for i in range(3)], -yaw)
    if abs(local[thin]) <= size[thin] or abs(local[thin]) > size[wide] * 4:
        return None
    actor = objects[track['subject']]
    clearance = size[thin] * .5 + .65 * actor['size'][0]
    facing = 1 if local[thin] > 0 else -1
    normal = [0., 0., 0.]
    normal[thin] = float(facing)
    normal = _scene_rotate_xy(normal, yaw)
    height = actor['position'][2]
    outside = [center[0] - normal[0] * clearance, center[1] - normal[1] * clearance, height]
    inside = [center[0] + normal[0] * clearance, center[1] + normal[1] * clearance, height]
    return outside, inside


# A relative clause that describes a place does not itself direct a crossing.
_PASSAGE_MODIFIER = re.compile(r'^(?:는|던|을|올|오는|가는)(?=\s|$)')
_PASSAGE_SUBJECT = re.compile(r'(?<![\w-])([가-힣]+?)(?:은|는|이|가|께서)(?=\s)')
_PASSAGE_SETTING = re.compile(r'^(?:\s*(?:햇살|햇빛|빛|바람|물|연기|소리|빗물)(?:[이가은는]\s+)|'
                              r'\s*(?:the\s+)?(?:sunlight|light|wind|water|smoke|sound)\s+)', re.I)


def passage_actor_candidates(quote, actors, direction):
    """Resolve the grammatical actor of a crossing, including a bare action line."""
    from .scene_execution_links import _mentions_entity
    from .scene_relations import object_reference_candidates

    pattern = {'inward': _IN, 'outward': _OUT, 'across': _THROUGH}[direction]
    for clause in re.split(r'[,;]', quote):
        for verb in pattern.finditer(clause):
            if _PASSAGE_MODIFIER.match(clause[verb.end():]) or _PASSAGE_SETTING.match(clause):
                continue
            prefix = clause[:verb.start()].strip()
            subjects = list(_PASSAGE_SUBJECT.finditer(prefix))
            if subjects:
                label = subjects[-1][1]
                matched = object_reference_candidates(actors, label, kind='human')
                if matched:
                    return [actor for actor in actors if actor['id'] in matched]
                if label in ('주인공', '인물', '배역', '사람', '그', '그녀') and len(actors) == 1:
                    return actors[:]
                continue
            named = [actor for actor in actors if _mentions_entity(prefix, actor)]
            if named:
                return named
            if len(actors) == 1 and (not prefix or re.fullmatch(
                r'(?:\S+(?:에서|으로|로|을\s*통해)\s*|\s*(?:이어서|그다음|천천히|곧바로)\s*)+', prefix
            )):
                return actors[:]
    return []


def _passage_clauses(text):
    from ..scenario.sections import mask_dialogue
    clauses = {}
    for clause in re.split(r"(?<=[.!?。])\s+|\n", mask_dialogue(text)):
        clause = re.sub(r'^\s*(?:#+[^\n]*|(?:Camera|씬 연출|카메라).*?)$', '', clause, flags=re.I).strip()
        clause = re.sub(r'^(?:(?:이전|이)\s*클립(?:의|에서\s*검수한)?\s*)?(?:시작|종료)\s*상태\s*[:：]\s*',
                        '', clause)
        inward, outward = _IN.search(clause), _OUT.search(clause)
        if _NEGATED.search(clause) or inward and outward or not (inward or outward or _THROUGH.search(clause)):
            continue
        clauses[clause] = 'inward' if inward else 'outward' if outward else 'across'
    for clause, direction in clauses.items():
        if not any(other != clause and other in clause and direction == other_direction
                   for other, other_direction in clauses.items()):
            yield clause, direction


def choose_passage(track, tracks, objects, text, start, end, *, mentions):

    actor = track['subject']
    linked = {step.get('target') for step in tracks if step['subject'] == actor
              and step is not track and step['start'] < track['end'] and step['end'] >= track['start'] - 1 / 24
              and step.get('channel') == 'gesture'}
    linked.add(track.get('target'))
    for clause, direction in _passage_clauses(text):
        options = []
        directly_named = {o['id'] for o in objects.values()
                          if o['kind'] == 'prop' and o.get('geometryRole') != 'region'
                          and mentions(clause, o) and o['size'][2] > .35
                          and min(o['size'][:2]) <= max(o['size'][:2]) * .5}
        for obj in objects.values():
            if obj['kind'] != 'prop' or obj.get('geometryRole') == 'region':
                continue
            if obj['id'] not in (directly_named or linked):
                continue
            origin, destination = start, end
            orientation = passage_path(obj, [origin, destination])
            if not orientation:
                corrected = _finish_across(obj, start, end, objects[actor]['size'][0])
                if corrected:
                    destination = corrected
                    orientation = passage_path(obj, [start, destination])
            if not orientation and direction == 'inward':
                anchored = _anchored_entry(obj, track, tracks, objects, text)
                if anchored:
                    origin, destination = anchored
                    orientation = passage_path(obj, [origin, destination])
            if orientation:
                options.append((obj, orientation, origin, destination))
        if len(options) != 1:
            continue
        boundary, orientation, origin, destination = options[0]
        return {
            'boundary': boundary['id'], 'sourceQuote': clause.strip(),
            'direction': direction,
            'orientation': orientation, 'startPosition': origin[:], 'endPosition': destination[:],
        }
    return None


def prepare_passage_tracks(plan, request, *, mentions):
    """Resolve explicit crossings before classifying short/blocked locomotion."""
    from .scene_intent import source_scene_sections

    sections = source_scene_sections(request) or [{'text': request}]
    objects = {row['id']: row for row in plan['subjects']}
    tracks = plan['tracks']
    changes, issues = [], []
    for track in tracks:
        track.pop('passage', None)
    for card, section in enumerate(sections):
        shots = [s for i,s in enumerate(plan['scenes']) if s.get('sourceCard', i) == card]
        if not shots:
            continue
        left, right = shots[0]['start'], shots[-1]['end']
        scoped = [t for t in tracks if t['start'] < right and t['end'] > left]
        for quote, direction in _passage_clauses(section['text']):
            humans = [obj['id'] for obj in objects.values() if obj['kind'] == 'human']
            actors = [a for a in humans if mentions(quote, objects[a])]
            if not actors:
                actors = sorted({row['subject'] for row in scoped if row['subject'] in humans}) or humans
            if len(actors) != 1:
                continue
            actor = actors[0]
            routes = [t for t in scoped if t['subject'] == actor and not t.get('passage')
                      and t['action'] in ('walk','run','move','idle') and left <= t['start'] < t['end'] <= right]
            known = [t for t in routes if (t.get('motion') or {}).get('evidence') == quote]
            # Prefer source-linked motion, then preserve the existing timeline order.
            routes = known or sorted(routes, key=lambda t: t['start'])
            inserted = False
            if not routes and not any(t['subject'] == actor and t.get('channel') in ('movement','posture')
                                     for t in scoped):
                pose = sample_track(plan, actor, left)
                routes = [{'subject': actor, 'target': None, 'action': 'walk', 'channel': 'movement',
                           'position': pose['position'][:], 'yaw': pose['yaw'], 'start': left, 'end': right,
                           'sourceCard': card, 'sourceBeat': shots[0].get('sourceBeat', card)}]
                inserted = True
            for track in routes:
                pose = sample_track(plan, actor, track['start'])
                passage = choose_passage(track, tracks, objects, quote, pose['position'], track['position'],
                                         mentions=mentions)
                if not passage:
                    continue
                if inserted:
                    tracks.append(track)
                    scoped.append(track)
                if track['start'] == 0:
                    objects[actor]['position'] = passage['startPosition'][:]
                before = track['position'][:]
                track.update(position=passage['endPosition'][:], action='walk' if track['action'] == 'idle' else track['action'],
                             yaw=face_camera_yaw(passage['startPosition'], passage['endPosition'], pose['yaw']),
                             passage=passage)
                if track.get('motionPath') and passage_path(objects[passage['boundary']],
                        [passage['startPosition'], *track['motionPath'], passage['endPosition']]) != passage['orientation']:
                    track.pop('motionPath')
                boundary = objects[passage['boundary']]
                opened = restore_opening(passage, track, tracks, boundary)
                if left == 0 and not opened and _source_initial_open(passage['sourceQuote'], boundary):
                    boundary['doorInitialOpen'] = True
                changes.append({'subject': actor, 'reason': 'source_boundary_crossing_preserved',
                                'previousDestination': before, 'inserted': inserted, 'openingRestored': opened, **passage})
                break
            else:
                if any(obj['kind'] == 'prop' and mentions(quote, obj) for obj in objects.values()):
                    issues.append({'kind': 'source_boundary_unresolved', 'subject': actor,
                                   'start': left, 'end': right, 'sourceQuote': quote, 'direction': direction})
    if any(row['inserted'] for row in changes):
        tracks.sort(key=lambda t: (t['start'], t['end']))
    return changes, issues


_INITIAL_OPEN_DOOR = re.compile(
    r'열려\s*있는\s*(?:문|출입구)|열린\s*(?:문|출입구)|'
    r'\b(?:already\s+)?open\s+(?:doorway|door)\b', re.I)


def _source_initial_open(quote, boundary):
    from ..resources.scene_props import scene_prop_key

    return scene_prop_key(boundary) == 'door' and bool(_INITIAL_OPEN_DOOR.search(quote))


def _opening_operation(boundary, quote):
    from ..resources.scene_interaction import _OPERATION_KINDS
    from ..resources.scene_props import scene_prop_key

    key = scene_prop_key(boundary)
    return next((action for action in ('open_door', 'open_slide')
                 if _OPEN.search(quote) and key in _OPERATION_KINDS[action]), None)


def repair_opening_reservations(plan, request, conflicts):
    """Use the authored fixture operation before a generic hold reserves that hand."""
    from .scene_execution_links import _mentions_entity
    from .scene_intent import source_scene_sections

    sections = source_scene_sections(request) or [{'text': request}]
    objects = {row['id']: row for row in plan['subjects']}
    tracks = plan['tracks']
    changes = []
    for conflict in conflicts:
        if conflict.get('kind') != 'occupied_hand':
            continue
        actor, hand, start = (conflict[key] for key in ('subject', 'hand', 'start'))
        candidates = []
        for target in (conflict['heldProp'], conflict['target']):
            if any(link.get('prop') == target for link in plan.get('initialOwnership', ())):
                continue
            fixture = objects[target]
            for row in tracks:
                if (row['subject'] != actor or row.get('target') != target or row['action'] != 'hold'
                        or row.get('ownership') not in (None, 'keep') or (row.get('hand') or 'right') != hand
                        or row['start'] > start):
                    continue
                shot_index = next((i for i, shot in enumerate(plan['scenes'])
                                   if shot['start'] <= row['start'] < shot['end']), None)
                if shot_index is None:
                    continue
                card = row.get('sourceCard', plan['scenes'][shot_index].get('sourceCard', shot_index))
                if not 0 <= card < len(sections):
                    continue
                for quote, _ in _passage_clauses(sections[card]['text']):
                    humans = [obj for obj in objects.values() if obj['kind'] == 'human']
                    actors = [obj['id'] for obj in humans if _mentions_entity(quote, obj)]
                    if not actors and len(humans) == 1:
                        actors = [humans[0]['id']]
                    if actors != [actor] or not _mentions_entity(quote, fixture):
                        continue
                    if operation := _opening_operation(fixture, quote):
                        candidates.append((row, operation, quote))
        if len(candidates) == 1:
            row, operation, quote = candidates[0]
            row['action'] = operation
            row.pop('ownership', None)
            changes.append({'reason': 'boundary_opening_is_not_possession', 'subject': actor, 'target': row['target'],
                            'sourceQuote': quote, 'start': row['start'], 'end': row['end'], 'action': operation})
    return changes


def restore_opening(passage, track, tracks, boundary):
    """Use the existing component operation for fixtures that support opening."""
    operation = _opening_operation(boundary, passage['sourceQuote'])
    if not operation:
        return False
    related = [row for row in tracks if row['subject'] == track['subject']
               and row.get('target') == passage['boundary'] and row['start'] < track['end']
               and row['end'] > track['start']]
    if any(row['action'] == operation for row in related):
        return False
    holds = [row for row in related if row['action'] == 'hold' and row.get('ownership') in (None, 'keep')]
    reaches = [row for row in related if row['action'] == 'reach']
    actions = holds or reaches
    if len(actions) != 1:
        return False
    actions[0]['action'] = operation
    actions[0].pop('ownership', None)
    return True


def stage_opening_before_crossing(plan, crossing, boundary):
    """Give an inferred crossing a reachable approach and a separate opening interval."""
    from ..resources.scene_props import scene_prop_key

    passage = crossing['passage']
    operation = _opening_operation(boundary, passage['sourceQuote'])
    if not operation or boundary.get('doorInitialOpen'):
        return False
    cross_start, end = crossing['start'], crossing['end']
    gestures = [row for row in plan['tracks'] if row['subject'] == crossing['subject']
                and row.get('sourceCard') == crossing.get('sourceCard') and row.get('channel') == 'gesture'
                and row['start'] < end and row['end'] >= cross_start - 1/24]
    if (len(gestures) != 1 or gestures[0]['action'] != operation
            or gestures[0].get('target') != boundary['id']):
        return False
    opening = gestures[0]
    start = min(cross_start, opening['start'])
    approaches = [row for row in plan['tracks'] if row['subject'] == crossing['subject']
                  and row.get('sourceCard') == crossing.get('sourceCard') and row.get('target') == boundary['id']
                  and row['action'] in ('walk', 'run', 'move') and row['end'] <= opening['start'] + 1/24
                  and abs(row['end'] - opening['start']) <= 1/24
                  and (row.get('motion') or {}).get('mode') == 'approach']
    approach_track = approaches[0] if len(approaches) == 1 else None
    if approach_track is not None:
        start = approach_track['start']
    placeholders = [row for row in plan['tracks'] if row['subject'] == crossing['subject']
                    and row is not crossing and row is not approach_track and row.get('channel') == 'movement'
                    and row['start'] < cross_start and row['end'] > start]
    if end - start < 2.4 or any(row['action'] != 'idle' or row.get('target') or row.get('eventIds')
                                 for row in placeholders):
        return False
    origin = sample_track(plan,crossing['subject'],start)['position'] if start < cross_start else passage['startPosition']
    goal = passage['endPosition']
    width, depth = boundary['size'][:2]
    side = passage['orientation']
    # Approach the requested contact side without entering the leaf sweep.
    quote = passage['sourceQuote'].casefold()
    explicit_handle = any(name in quote for name in ('손잡이', '문고리', 'handle', 'knob', 'latch'))
    hinged = scene_prop_key(boundary) == 'door'
    lateral = (.20 if explicit_handle else -.17) * width if hinged else 0.
    clearance = max(.36, depth * .5 + .22) if explicit_handle else max(.28, depth * .5 + .16)
    offset = _scene_rotate_xy([lateral, -side * clearance, 0.], boundary['yaw'])
    approach = [value + offset[i] if i < 2 else origin[2] for i, value in enumerate(boundary['position'])]
    if passage_path(boundary, [approach, goal]) != side or math.dist(origin,approach) < .06:
        return False
    arrival = start + max(.40, math.dist(origin, approach) / 1.25)
    ready = max(cross_start,arrival + 1.05)
    if end - ready < max(.7, math.dist(approach, goal) / 1.45):
        return False
    contact_offset = _scene_rotate_xy([(-.34 * width if hinged and not explicit_handle else 0.), 0., 0.],
                                     boundary['yaw'])
    contact = [value + contact_offset[i] for i, value in enumerate(boundary['position'])]
    yaw = face_camera_yaw(approach, contact, crossing['yaw'])
    move = approach_track if approach_track is not None else {
        **{k: opening[k] for k in ('subject','sourceCard','sourceBeat') if k in opening},
        'action': 'walk', 'channel': 'movement', 'target': None,
    }
    move.update(start=start, end=arrival, position=approach, yaw=yaw)
    move.pop('motionPath', None)
    if approach_track is not None:
        move['motion'] = {'reference': 'absolute', 'distance': None,
                          'evidence': approach_track['motion']['evidence']}
    opening.update(start=arrival, end=ready, position=approach[:], yaw=yaw)
    crossing.update(start=ready, yaw=face_camera_yaw(approach, goal, yaw))
    if hinged and not explicit_handle and not crossing.get('motionPath'):
        # Pass through the open side of the aperture before returning to the
        # authored destination. The hinge's sweep occupies the other side.
        shoulder_clearance = .5 * next(row['size'][0] for row in plan['subjects']
                                       if row['id'] == crossing['subject'])
        lateral_pass = max(0., (width - shoulder_clearance) * .45)
        after = _scene_rotate_xy([goal[i] - boundary['position'][i] for i in range(3)], -boundary['yaw'])
        waypoints = []
        for signed_depth in (-clearance, min(abs(after[1]), width + .15)):
            offset = _scene_rotate_xy([lateral_pass, side * signed_depth, 0.], boundary['yaw'])
            waypoints.append([boundary['position'][0] + offset[0], boundary['position'][1] + offset[1],
                              goal[2] if signed_depth > 0 else approach[2]])
        if passage_path(boundary, [approach, *waypoints, goal]) == side:
            crossing['motionPath'] = waypoints
    final_orientation = passage_path(boundary, [approach, *crossing.get('motionPath', ()), goal])
    if final_orientation != side:
        crossing.pop('motionPath', None)
    passage['startPosition'] = approach[:]
    plan['tracks'] = [row for row in plan['tracks'] if row not in placeholders and row is not move] + [move]
    plan['tracks'].sort(key=lambda row: (row['start'], row['end']))
    return True


def reserve_passage_operation_hand(plan, crossing, fixture, source):
    """Resolve a proposed hand against existing custody unless the scene specifies that hand."""
    from .scene_execution_links import _mentions_entity
    from .scene_intent import source_scene_sections
    from .scene_ownership import _AUTHORED_HAND
    from ..scenario.sections import mask_dialogue

    card = crossing.get('sourceCard')
    sections = source_scene_sections(source)
    if type(card) is not int or not 0 <= card < len(sections):
        return None
    sections_text = mask_dialogue(sections[card]['text'])
    if any(_AUTHORED_HAND.search(line) and _mentions_entity(line, fixture)
           for line in re.split(r'[.!?。\n]', sections_text)):
        return None
    actor = crossing['subject']
    operations = [row for row in plan['tracks'] if row['subject'] == actor
                  and row.get('sourceCard') == card and row.get('target') == fixture['id']
                  and row['action'] == _opening_operation(fixture, crossing['passage']['sourceQuote'])
                  and row['start'] < crossing['start']]
    if len(operations) != 1:
        return None
    opening = operations[0]
    # Trust persisted opening custody here. Blender remains authoritative about
    # which wrists are free on the actual actuation frames.
    hand = opening.get('hand')
    held = {row.get('hand') or 'right' for row in plan.get('initialOwnership', ()) if row['owner'] == actor}
    if hand not in held:
        return None
    opening.pop('hand')
    return {'reason': 'fixture_operation_free_hand', 'subject': actor, 'target': fixture['id'],
            'proposedHand': hand, 'sourceCard': card}


def passage_instruction(passage):
    direction = {
        'inward': 'start outside, pass inward through the boundary, and end inside',
        'outward': 'start inside, pass outward through the boundary, and end outside',
        'across': 'start on the original side, pass through the boundary, and end on the opposite side',
    }[passage['direction']]
    return f'Passage via {passage["boundary"]}: {direction}. Source: {passage["sourceQuote"]}'


def measured_passages(design, runtime):
    """Prove the signed crossing using evaluated Blender samples, not the planned route."""
    from .scene_execution_audit import _interval_coverage

    objects = {obj['id']: obj for obj in design.get('subjects', ())}
    samples = (runtime.get('screenComposition') or {}).get('samples', ())
    results = []
    for track in design.get('tracks', ()):
        passage = track.get('passage')
        if not passage or passage['boundary'] not in objects or passage['orientation'] not in (-1, 1):
            continue
        start, end = track['start'], track['end']
        boundary = objects[passage['boundary']]
        poses = {}
        for frame in samples:
            time = frame['time']
            if not start - 1e-6 <= time < end:
                continue
            observed = {obj['id']: obj for obj in frame.get('subjects', ())}
            actor = observed.get(track['subject'], {}).get('worldPosition')
            fixture = observed.get(boundary['id'], {})
            origin, yaw = fixture.get('worldPosition'), fixture.get('worldYaw')
            if actor is not None and origin is not None and yaw is not None:
                poses[time] = (actor, origin, yaw)
        if not poses or not _interval_coverage(poses, start, end):
            continue
        times = sorted(poses)
        points = [_scene_rotate_xy([actor[i] - origin[i] for i in range(3)], -yaw)
                  for actor, origin, yaw in (poses[t] for t in times)]
        origin, yaw = poses[times[0]][1:]
        world_path = [poses[t][0] for t in times]
        orientation = passage['orientation']
        if (passage_path({**boundary, 'position': [0, 0, 0], 'yaw': 0}, points) != orientation
                or passage_path({**boundary, 'position': origin, 'yaw': yaw}, world_path) != orientation):
            continue
        results.append({**passage, 'subject': track['subject'], 'action': track['action'],
                        'start': start, 'end': end, 'sourceBeat': track.get('sourceBeat'),
                        'sourceCard': track.get('sourceCard'), 'measuredSamples': len(times),
                        'measuredStart': world_path[0], 'measuredEnd': world_path[-1]})
    return results


_SCREEN_EXIT = re.compile(
    r'(?:화면|프레임|앵글)\s*(?:(?:밖|외부).{0,18}(?:나가|나간|벗어|사라)|을? 벗어)|'
    r'\b(?:exits? (?:the )?(?:frame|shot)|(?:walks?|runs?|moves?) out of frame|leaves? the frame|'
    r'disappears? from view)\b', re.I)
_DISAPPEARANCE = re.compile(r'사라|\bdisappear\w*\b', re.I)
_NO_EXIT = re.compile(r'않|금지|\b(?:not|never)\b', re.I)


def classify_frame_departures(plan, runtime, source):
    """Record source-backed exits separately, without waiving existing framing checks."""
    from .scene_execution_links import _mentions_entity
    from .scene_intent import source_scene_sections

    shots = plan.get("scenes", ())
    sections = source_scene_sections(source) or [{"text": source}]
    camera = {row["frame"]: row for row in runtime.get("cameraSamples", ())}
    people = {row['id']: row for row in plan.get('subjects', ()) if row.get('kind') == 'human'}
    groups = {}
    for warning in runtime.get("projectionWarnings", ()):
        frame = warning["frame"]
        if "outside_frame" in warning.get("issues", ()) and frame in camera:
            groups.setdefault((camera[frame]["shot"], tuple(warning.get("focus", ()))), set()).add(frame)
    results = []
    composition = (runtime.get('screenComposition') or {}).get('samples', ())
    for index, shot in enumerate(shots):
        policy = shot['camera'].get('directionPolicy') or {}
        actor = policy.get('exitSubject')
        if not actor:
            continue
        observed = [(frame['frame'], obj) for frame in composition if frame.get('shot') == index
                    for obj in frame.get('subjects', ()) if obj.get('id') == actor]
        first = next(((frame, obj) for frame, obj in observed if obj.get('intersectsFrame')), None)
        tail = [(frame, obj) for frame, obj in observed if frame in camera and
                (frame - 1) / 24 >= policy['exitStart']]
        final_frame = max((f for f, sample in camera.items() if sample['shot'] == index), default=0)
        last = tail[-1] if tail else None
        outside = last and last[1].get('rendered') and last[1].get('inFront') and not last[1].get('intersectsFrame')
        fixed = bool(first and last) and all(math.dist(camera[f]['position'], camera[last[0]]['position']) <= .05
                                           for f, _ in tail if f in camera)
        verified = bool(first and last and last[0] == final_frame and outside and fixed
                        and first[0] < last[0])
        results.append({'shot': index, 'focus': [actor], 'firstFrame': first[0] if first else None,
                        'lastFrame': last[0] if last else None, 'samples': len(tail),
                        'status': 'intentional_exit_verified' if verified else 'possible_exit_unverified',
                        'evidence': 'evaluated_actor_bounds_before_cut'})
    if not groups:
        return results
    passages = measured_passages(plan, runtime)
    for (index, focus), frames in groups.items():
        if not 0 <= index < len(shots):
            continue
        shot = shots[index]
        card = shot.get("sourceCard", index)
        text = sections[card]["text"] if type(card) is int and 0 <= card < len(sections) else ""
        clauses = [clause for clause in re.split(r'[.!?。;\n]', text) if not _NO_EXIT.search(clause)]
        explicit = [clause for clause in clauses if _SCREEN_EXIT.search(clause)]
        bound_exit = len(focus) == 1 and focus[0] in people and any(
            len(people) == 1 or [key for key, row in people.items() if _mentions_entity(clause, row)] == list(focus)
            for clause in explicit)
        disappearance = any(_DISAPPEARANCE.search(clause) for clause in clauses)
        ordered = sorted(frames)
        first, last = ordered[0], ordered[-1]
        shot_end = max(frame for frame, row in camera.items() if row["shot"] == index)
        prior = camera.get(first - 1, {})
        origin = prior.get("position")
        fixed = bool(origin) and all(camera[frame].get("position") is not None
                                     and math.dist(camera[frame]["position"], origin) <= .05 for frame in ordered)
        verified = (bound_exit and fixed and shot["camera"]["movement"] == "locked"
                    and last == shot_end and len(ordered) == last - first + 1
                    and prior.get("shot") == index
                    and any(passage["subject"] == focus[0] and passage.get("sourceCard") == card
                            and passage["direction"] == "outward" and passage["end"] <= (first - 1)/24 + 1/24
                            for passage in passages))
        status = ("intentional_exit_verified" if verified else
                  "possible_exit_unverified" if explicit or disappearance else "unexpected_screen_departure")
        results.append({"shot": index, "focus": list(focus), "firstFrame": first, "lastFrame": last,
                        "samples": len(ordered), "status": status})
    return results


def passage_detail_handoffs(rows, passages, design, source):
    """Defer only the mechanism/hand detail belonging to a measured crossing."""
    from ..resources.scene_interaction import _OPERATION_KINDS
    from .scene_execution_links import _mentions_entity
    from .scene_intent import _camera_source_lines, _source_camera_framing, source_scene_sections

    sections = source_scene_sections(source) or [{'text': source}]
    objects = {obj['id']: obj for obj in design.get('subjects', ())}
    operations = {action for action in _OPERATION_KINDS if action.startswith('open_')}
    contexts = []
    for crossing in passages:
        if not _OPEN.search(crossing['sourceQuote']):
            continue
        boundary = objects[crossing['boundary']]
        card = crossing['sourceCard']
        if type(card) is not int or not 0 <= card < len(sections):
            continue
        if any(_source_camera_framing(line) == 'close' and
               (_mentions_entity(line, boundary) or re.search(r'손(?:잡이|가락|목|등|바닥|(?=[을이의 ]|$))|\b(?:hand|handle|finger)\b', line, re.I))
               for line in _camera_source_lines(sections[card]['text'])):
            continue
        contexts.append(crossing)

    def matching_passage(row):
        for crossing in contexts:
            left, right = row.get('start'), row.get('end')
            if left is None or right is None or max(left, crossing['start']) >= min(right, crossing['end']):
                continue
            if row.get('sourceBeat') is not None and row['sourceBeat'] != crossing['sourceBeat']:
                continue
            if row.get('sourceCard') is not None and row['sourceCard'] != crossing['sourceCard']:
                continue
            actor, boundary = crossing['subject'], crossing['boundary']
            kind, action = row.get('kind'), row.get('action')
            actor_detail = row.get('subject') == actor and row.get('target') == boundary and (
                kind in ('prop_interaction', 'prop_final_state') and action in operations
                or kind == 'source_measurement' and row.get('predicate') == 'open'
                or kind == 'action_missing' and action in operations | {'reach'}
            )
            fixture_detail = kind == 'action_missing' and row.get('subject') == boundary and action in operations
            if actor_detail or fixture_detail:
                return crossing
        return None

    result = []
    for row in rows:
        match = matching_passage(row)
        if match and row.get('status') not in ('matched', 'corrected'):
            result.append({**row, 'status': 'deferred', 'completionTarget': 'final_video_model',
                           'previousStatus': row.get('status', 'missing'),
                           'passageDetail': True, 'passageWindow': [match['start'], match['end']],
                           'subject': match['subject'], 'target': match['boundary'],
                           'sourceCard': match['sourceCard'], 'sourceQuote': match['sourceQuote']})
        else:
            result.append(row)
    return result
