"""Repair only source-required travel that the final execution cannot complete."""
from copy import deepcopy
import math
import re

from ..resources.scene_motion import face_camera_yaw, sample_track
from ..scene.scene_contract import SceneValidationError, validate_scene
from ..scene.scene_execution_audit import (
    prior_travel_origin, required_locomotion_checks, source_locomotion_events, source_pass_by_requests, travel_stops_in_card,
)
from .space_prototype.space import bounds, route


def _space(plan, actor, start, end):
    geometry = (plan.get('spatialContext') or {}).get('setGeometry') or {}
    floor = geometry.get('floorBounds')
    if not bounds(floor):
        return None
    fixtures = []
    for row in [*geometry.get('walls', ()), *geometry.get('environment', ()), *plan['subjects']]:
        if row.get('id') == actor or row.get('geometryRole') == 'region' or row.get('kind') == 'region' or row.get('blocksMovement') is False:
            continue
        center = row.get('center') or row.get('position')
        size = row.get('size')
        if not center or not size or min(size[:2]) <= 0 or size[2] < .12:
            continue
        if row.get('kind') == 'human':
            times = {start, end}
            for track in plan.get('tracks', ()):
                if track['subject'] == row['id'] and track['action'] in ('walk', 'run', 'move', 'jump'):
                    times.update(t for t in (track['start'], track['end'], (track['start']+track['end'])/2)
                                 if start < t < end)
            points = [sample_track(plan, row['id'], t)['position'] for t in sorted(times)]
            for first, last in zip(points, points[1:]):
                fixtures.append({'id': row['id'], 'center': [(first[i]+last[i])/2 for i in (0, 1)],
                                 'size': [.34*size[i]+abs(last[i]-first[i]) for i in (0, 1)] + [size[2]]})
            if len(points) == 1:
                fixtures.append({'id': row['id'], 'center': points[0][:2],
                                 'size': [.34*size[0], .34*size[1], size[2]]})
            continue
        elif 'center' in row and center[2] - size[2] / 2 >= 1.8:
            continue
        fixtures.append({'id': row.get('id'), 'center': center[:2], 'size': size,
                         'yaw': row.get('yaw', 0)})
    return {'bounds': floor, 'fixtures': fixtures,
            'roomBounds': {area['id']: area['bounds'] for area in geometry.get('areas', ())
                           if bounds(area.get('bounds'))}}


def _movement_window(plan, event, old, stop_placeholders=()):
    card, actor = event['sourceCard'], event['subject']
    shots = [s for s in plan['scenes'] if s.get('sourceCard', 0) == card]
    if not shots:
        return None
    low, high = shots[0]['start'], shots[-1]['end']
    blockers = sorted((t for t in plan['tracks'] if t is not old and t not in stop_placeholders and t['subject'] == actor
                       and t.get('channel') in (None, 'movement', 'posture') and t['action'] != 'idle'
                       and t['start'] < high and t['end'] > low), key=lambda t: t['start'])
    if old is not None:
        start = max(old['start'], low)
        for other in blockers:
            if other['start'] <= start < other['end']:
                start = other['end']
        end = min(high, min((t['start'] for t in blockers if t['start'] >= start), default=high))
        return start, end
    # A missing move can follow completed posture changes, without replacing any authored action.
    start = max([low, *(t['end'] for t in blockers)])
    return start, high


def _stop_placeholders(plan, actor, card, source):
    from ..scenario.sections import mask_dialogue
    from ..scene.scene_intent import source_scene_sections

    cards = source_scene_sections(source)
    section = mask_dialogue(cards[card]['text'] if 0 <= card < len(cards) else source)
    if re.search(r'(?:옆|좌|우|왼|오른)쪽으로\s*(?:한\s*발|내딛|디디|딛|비키)|'
                 r'\b(?:sidesteps?|steps? (?:to the side|sideways))\b', section, re.I):
        return []
    # A foot plant after travel often compiles to a targetless lateral step at
    # its inherited root. It should not translate back to the departure point.
    return [row for row in plan['tracks'] if row['subject'] == actor and row.get('sourceCard', 0) == card
            and row['action'] == 'step_side' and not row.get('target') and not row.get('motion')
            and not row.get('motionPath')
            and math.dist(sample_track(plan, actor, row['start'])['position'][:2], row['position'][:2]) < .02]


def _destinations(plan, event, old, origin, yaw, start, end, *, passing=False):
    if event.get('returnToOrigin'):
        departure = prior_travel_origin(plan, event['subject'], start)
        if departure is not None and math.dist(origin[:2], departure[:2]) >= .12:
            yield departure
        return
    target = event.get('target') or (old or {}).get('target')
    motion = (old or {}).get('motion') or {}
    if target:
        obj = next((row for row in plan['subjects'] if row['id'] == target), None)
        if not obj:
            return
        goal = sample_track(plan, target, end)['position']
        gap = math.dist(origin[:2], goal[:2])
        if event.get('sideReference'):
            # A stationary landmark is a lateral constraint, not a destination
            # inside its mesh. Keep the actor's heading and clear both bodies.
            angle = math.radians(yaw)
            forward = [-math.sin(angle), math.cos(angle)]
            side = [forward[1], -forward[0]]
            offset = sum((origin[i] - goal[i]) * side[i] for i in range(2))
            axis = math.radians(obj.get('yaw', 0))
            across = abs(side[0] * math.cos(axis) + side[1] * math.sin(axis))
            along = abs(-side[0] * math.sin(axis) + side[1] * math.cos(axis))
            clearance = .5 * (across * obj['size'][0] + along * obj['size'][1]) + .36
            progress = sum((goal[i] - origin[i]) * forward[i] for i in range(2))
            distance = min(4., (3.2 if event['action'] == 'run' else 1.4) * (end - start))
            if progress < -1. or progress > distance + .8:
                return
            side_sign = 1 if offset >= 0 else -1
            for advance in (min(distance, max(.65, progress + .65)), distance * .75, distance * .5):
                if advance >= .12:
                    yield [origin[i] + forward[i] * advance + side[i] *
                           (side_sign * max(min(abs(offset), clearance + .7), clearance) - offset)
                           for i in range(2)] + [origin[2]]
            return
        if passing:
            if gap > .1:
                axis = [(goal[i] - origin[i]) / gap for i in range(2)]
                side = [-axis[1], axis[0]]
                for forward in (1.3, .8, .45):
                    for offset in (.6, -.6, .9, -.9):
                        yield [goal[i] + forward * axis[i] + offset * side[i] for i in range(2)] + [origin[2]]
            return
        if motion.get('mode') not in (None, 'approach', 'slow'):
            return
        separation = max(obj['size'][:2]) / 2 + .32
        if motion.get('distance') is not None:
            separation = max(separation, motion['distance'])
        for stop in (separation, separation + .12, separation + .24):
            if gap > stop + .12:
                yield [goal[i] + (origin[i] - goal[i]) * stop / gap for i in range(2)] + [origin[2]]
        return
    if old and math.dist(origin[:2], old['position'][:2]) >= .12:
        yield old['position']
        return
    heading = math.radians(yaw)
    preferred = 3.2 if event['action'] == 'run' else 1.4
    for cap in (4., 2., 1., .5):
        distance = min(cap, preferred * (end - start))
        if distance >= .12:
            yield [origin[0] - math.sin(heading) * distance, origin[1] + math.cos(heading) * distance, origin[2]]


def _departure_headings(plan, event, old, start, yaw):
    yield yaw
    if event.get('target') or (old or {}).get('target') or re.search(
            r'왼쪽|오른쪽|좌측|우측|뒤로|앞으로|[동서남북]쪽|쪽으로|방향|'
            r'\b(?:left|right|forward|backward|north|south|east|west|towards?)\b',
            event['sourceQuote'], re.I):
        return
    previous = next((track for track in reversed(plan['tracks'])
                     if track['subject'] == event['subject'] and track['action'] != 'idle'
                     and track.get('channel') in ('movement', 'posture') and track['end'] <= start + 1e-6), None)
    if previous and previous['action'] == 'stand_up' and previous.get('motionPath'):
        last_point = previous['motionPath'][-1]
        endpoint = previous['position']
        if math.dist(last_point[:2], endpoint[:2]) >= .04:
            # The standing animation has already established a free direction
            # away from the support. Current facing can still be toward a prop.
            yield face_camera_yaw(last_point, endpoint, yaw)


def _pass_by_clock(job, plan, event, start, latest, source):
    """Preserve explicit cue times and reserve the tail after an untimed preview cue."""
    actor, card = event['subject'], event['sourceCard']
    tracks = [t for t in plan['tracks'] if t.get('sourceCard') == card and t['subject'] == actor
              and t['action'] == 'speak']
    if not tracks:
        return start, None
    cues = [c for c in (job.get('sceneAdapter') or {}).get('dialogue', {}).get('cues', ())
            if c.get('sourceScene') == card and actor in c.get('speaker_ids', ())]
    speech_end = max(track['end'] for track in tracks)
    if speech_end < latest - .5 or len(tracks) != 1 or len(cues) != 1:
        return max(start, speech_end), None
    cue, track = cues[0], tracks[0]
    from ..audio.audio_policy import vocal_overlap_contract

    registry = (job.get('objectRegistry') or {}).get('objects') or plan['subjects']
    cast = [{'character_id': row['id'], 'source_object_ids': [row['id']],
             'label': row.get('label'), 'aliases': row.get('aliases', ())}
            for row in registry if row.get('kind') == 'human']
    original = vocal_overlap_contract(cast, source, {}, job['duration'], previs_script=True)
    matching = [row for row in original['cues'] if row.get('sourceScene') == card
                and actor in row.get('speaker_ids', ()) and row.get('text') == cue.get('text')]
    if len(matching) != 1 or 'start' in matching[0] or 'end' in matching[0]:
        return max(start, speech_end), None
    seconds = max(.6, sum(ch.isalnum() for ch in cue['text']) / 5 + .15)
    end = min(speech_end, track['start'] + math.ceil(seconds * 24) / 24)
    return max(start, end), (track, {**track, 'end': end})


def _rebase_reserved_travel(job, plan, checks):
    placeholders = {row['eventId']: row['after'] for row in job.get('normalizationChanges', ())
                    if row.get('reason') == 'source_locomotion_reserved_for_spatial_solver'}
    changes = []
    for checked in checks:
        index = checked.get('trackIndex')
        if index is None or checked['eventId'] not in placeholders:
            continue
        track = plan['tracks'][index]
        if (track.get('target') or track.get('passage') or (track.get('motion') or {}).get('evidence')
                or track['position'] != placeholders[checked['eventId']]):
            continue
        # A prior posture can move the root after schema normalization.
        # Discard a detour derived from the inherited placeholder destination.
        prior = {**plan, 'tracks': plan['tracks'][:index] + plan['tracks'][index + 1:]}
        origin = sample_track(prior, track['subject'], track['start'])
        rebased = {**track, 'position': origin['position'], 'yaw': origin['yaw']}
        rebased.pop('motionPath', None)
        rebased.pop('motion', None)
        if rebased != track:
            if not changes:
                plan = deepcopy(plan)
            plan['tracks'][index] = rebased
            changes.append({'eventId': checked['eventId'], 'subject': track['subject'],
                            'reason': 'rebase_reserved_travel_to_preceding_root',
                            'before': track, 'after': rebased})
    return plan, changes


def _align_return_headings(plan, checks, duration):
    candidate = deepcopy(plan)
    changes = []
    for event in checks:
        if not event.get('returnToOrigin') or event['trajectoryStatus'] != 'planned':
            continue
        track = candidate['tracks'][event['trackIndex']]
        actor = track['subject']
        origin = event['startPosition']
        first_point = next(iter(track.get('motionPath') or (track['position'],)))
        heading = face_camera_yaw(origin, first_point, track['yaw'])
        turn = next((row for row in reversed(candidate['tracks']) if row['subject'] == actor
                     and row.get('sourceCard', 0) == event['sourceCard'] and row['action'] == 'turn'
                     and 0 <= track['start'] - row['end'] + 1e-6 <= .75
                     and not row.get('target')), None)
        if turn is None:
            if track['yaw'] != heading:
                track['yaw'] = heading
                changes.append({'eventId': event['eventId'], 'subject': actor,
                                'reason': 'face_the_return_path', 'after': {'yaw': heading}})
            continue
        if turn['yaw'] != heading or track['yaw'] != heading:
            turn['yaw'] = track['yaw'] = heading
            changes.append({'eventId': event['eventId'], 'subject': actor,
                            'reason': 'face_the_return_path', 'after': {'yaw': heading}})
    if not changes:
        return plan, []
    try:
        return validate_scene(candidate, duration), changes
    except SceneValidationError:
        return plan, []


def _preserve_return_turn_anchor(plan, events):
    returns = {(row['sourceCard'], row['subject']) for row in events if row.get('returnToOrigin')}
    if not returns:
        return plan, []
    result = deepcopy(plan)
    corrections = []
    for turn in result['tracks']:
        actor = turn['subject']
        if (turn['action'] != 'turn' or turn.get('bodyPart') == 'head' or turn.get('passage')
                or (turn.get('sourceCard'), actor) not in returns
                or turn.get('motion') or turn.get('motionPath')):
            continue
        without_turn = {**result, 'tracks': [row for row in result['tracks'] if row is not turn]}
        anchor = sample_track(without_turn, actor, turn['start'])['position']
        departure = prior_travel_origin(without_turn, actor, turn['start'])
        # The turn inherited the return endpoint. It must rotate at the
        # current root before the walking track covers the return distance.
        if (departure is None or math.dist(turn['position'][:2], departure[:2]) > .12
                or math.dist(anchor[:2], departure[:2]) < .12):
            continue
        before = turn['position']
        turn['position'] = anchor[:]
        for idle in result['tracks']:
            if (idle['subject'] == actor and idle['action'] == 'idle' and idle['position'] == before
                    and idle.get('sourceCard') == turn.get('sourceCard') and abs(idle['start'] - turn['end']) < 1e-6):
                idle['position'] = anchor[:]
        corrections.append({'sourceCard': turn['sourceCard'], 'subject': actor,
                            'reason': 'return_turn_retains_previous_position',
                            'before': before, 'after': anchor})
    return (result, corrections) if corrections else (plan, [])


def repair_required_travel(job, source, plan):
    registry = (job.get('objectRegistry') or {}).get('objects') or plan['subjects']
    if job.get('previsExecution') == 'spatial_v1' and 'sourceRequiredEvents' in job:
        events = job['sourceRequiredEvents']
    else:
        events = source_locomotion_events(source, registry)
    events = [event for event in events if event['eventId'].startswith('travel_')]
    direction = job.get('sceneDirection') or {}
    passes = {(row['sourceCard'], row['subject'], row['target']): row
              for row in source_pass_by_requests(source, registry)}
    plan, changes = _preserve_return_turn_anchor(plan, events)
    checks = required_locomotion_checks(events, direction, plan, source=source)
    plan, rebased = _rebase_reserved_travel(job, plan, checks)
    changes.extend(rebased)
    if changes:
        checks = required_locomotion_checks(events, direction, plan, source=source)
    rebased_events = {row['eventId'] for row in rebased}
    for checked in sorted(checks, key=lambda row: row['sourceCard']):
        if checked.get('reason') not in ('stationary_root', 'motion_window_too_short', 'locomotion_track_missing',
                                          'planned_approach_not_reached', 'planned_pass_by_not_completed', 'planned_return_not_reached',
                                          'planned_landmark_out_of_range'):
            continue
        before_checks = required_locomotion_checks(events, direction, plan, source=source)
        current = next(row for row in before_checks if row['eventId'] == checked['eventId'])
        previously_valid = {row['eventId'] for row in before_checks if row['trajectoryStatus'] == 'planned'}
        if current['trajectoryStatus'] == 'planned':
            continue
        actor, action = current['subject'], current['action']
        index = current.get('trackIndex')
        old = plan['tracks'][index] if index is not None else None
        if old is None and any(t['subject'] == actor and t.get('sourceCard', 0) == current['sourceCard']
                               and t['action'] in ('walk', 'run', 'move') for t in plan['tracks']):
            continue
        pass_request = passes.get((current['sourceCard'], actor, current.get('target')))
        if old and (old.get('passage') or (not pass_request and (old.get('motion') or {}).get('mode') in
                    ('pass_by', 'follow', 'alongside', 'backward', 'sideways'))):
            continue
        stop = travel_stops_in_card(source, current['sourceCard'], actor, plan['subjects'])
        stop_placeholders = _stop_placeholders(plan, actor, current['sourceCard'], source) if stop else []
        window = _movement_window(plan, current, old, stop_placeholders)
        if not window or window[1] - window[0] < 2 / 24:
            continue
        start, latest = window
        speech_change = None
        if pass_request:
            quote = pass_request['sourceQuote']
            after_speech = any(text in quote for text in ('대사를 마치', '말을 마치', '말한 뒤', '외친 뒤'))
            if after_speech:
                start, speech_change = _pass_by_clock(job, plan, current, start, latest, source)
        if old and not pass_request:
            # Keep the original timing unless the measured route needs more time.
            latest = min(latest, max(old['end'], start + 1.5))
        if latest - start < 2 / 24:
            continue
        card_end = max(shot['end'] for shot in plan['scenes'] if shot.get('sourceCard', 0) == current['sourceCard'])
        if stop:
            latest = min(latest, card_end - .35)
        space = _space(plan, actor, start, latest) if latest - start >= 2 / 24 else None
        if not space:
            continue
        state = sample_track(plan, actor, start)
        origin, yaw = state['position'], state['yaw']
        speed = 3.2 if action == 'run' else 1.4
        headings = (_departure_headings(plan, current, old, start, yaw)
                    if current['eventId'] in rebased_events else (yaw,))
        destinations = (point for heading in headings
                        for point in _destinations(plan, current, old, origin, heading, start, latest,
                                                   passing=bool(pass_request)))
        for destination in destinations:
            try:
                path = route(space, origin, destination, .18 if pass_request else .24,
                             allow_clearance_exit=current['eventId'] in rebased_events)
            except ValueError:
                continue
            length = sum(math.dist(a, b) for a, b in zip(path, path[1:]))
            minimum_end = start + length / speed
            end = (max(start + .45, minimum_end) if stop or current.get('returnToOrigin')
                   else max(min(old['end'], latest) if old else start, minimum_end))
            if end > latest + 1e-6:
                continue
            end = min(end, latest)
            candidate = deepcopy(plan)
            track = {**(old or {}), 'subject': actor, 'action': action, 'channel': 'movement',
                     'target': current.get('target') or (old or {}).get('target'),
                     'sourceCard': current['sourceCard'], 'start': start, 'end': end,
                     'position': destination, 'yaw': face_camera_yaw(origin, destination, yaw)}
            if len(path) > 2:
                track['motionPath'] = path[1:-1]
            else:
                track.pop('motionPath', None)
            if current.get('returnToOrigin'):
                track['target'] = None
                track.pop('motion', None)
            elif pass_request:
                track['motion'] = {'reference': 'target', 'mode': 'pass_by', 'distance': None,
                                   'evidence': pass_request['sourceQuote']}
            elif current.get('sideReference'):
                track['motion'] = {'reference': 'absolute', 'mode': 'path_follow', 'distance': None,
                                   'evidence': current['sourceQuote']}
            elif track['target'] and not track.get('motion'):
                track['motion'] = {'reference': 'target', 'mode': 'approach', 'distance': None,
                                   'evidence': current['sourceQuote']}
            # Idle is implicit outside authored motion. Trim only the idle interval that masks this move.
            revised = []
            for i, existing in enumerate(candidate['tracks']):
                if i == index:
                    continue
                if existing in stop_placeholders:
                    existing = {**existing, 'action': 'idle', 'position': destination[:], 'yaw': track['yaw']}
                if speech_change and existing == speech_change[0]:
                    revised.append(speech_change[1])
                    continue
                if (existing['subject'] == actor and existing.get('channel') == 'movement'
                        and existing['action'] == 'idle' and existing['start'] < end and existing['end'] > start):
                    if start - existing['start'] >= 1 / 24 - 1e-9:
                        revised.append({**existing, 'end': start})
                    if existing['end'] - end >= 1 / 24 - 1e-9:
                        tail = {**existing, 'start': end}
                        if current.get('returnToOrigin') and math.dist(existing['position'][:2], origin[:2]) < .12:
                            tail.update(position=destination[:], yaw=track['yaw'])
                        revised.append(tail)
                elif (current.get('returnToOrigin') and existing['subject'] == actor
                      and existing['action'] == 'idle' and existing.get('sourceCard') == current['sourceCard']
                      and end <= existing['start'] and math.dist(existing['position'][:2], origin[:2]) < .12):
                    revised.append({**existing, 'position': destination[:], 'yaw': track['yaw']})
                else:
                    revised.append(existing)
            candidate['tracks'] = sorted([*revised, track], key=lambda t: t['start'])
            if stop and not any(other['subject'] == actor and other['action'] != 'idle'
                                and other.get('channel') in (None, 'movement', 'posture')
                                and end <= other['start'] < card_end for other in revised):
                links = candidate.setdefault('executionLinks', {'attachments': [], 'contacts': [], 'requirements': []})
                links['requirements'].append({'kind': 'stop', 'subject': actor, 'target': None,
                                               'start': end, 'end': card_end})
            for other in candidate['tracks']:
                if other['subject'] != actor:
                    continue
                if other['action'] != 'jump' or other['start'] < end or other.get('target') or other.get('motion'):
                    continue
                prior = sample_track(plan, actor, other['start'])['position']
                if math.dist(prior[:2], other['position'][:2]) < .02:
                    # Re-anchor a stationary jump to the preceding root, preserving any vertical offset.
                    updated = sample_track(candidate, actor, max(end, other['start'] - 1e-6))
                    other.update(position=[*updated['position'][:2], updated['position'][2] + other['position'][2] - prior[2]],
                                 yaw=updated['yaw'])
            try:
                candidate = validate_scene(candidate, job['duration'])
            except SceneValidationError:
                continue
            valid_after = {row['eventId'] for row in required_locomotion_checks(events, direction, candidate, source=source)
                           if row['trajectoryStatus'] == 'planned'}
            if not (previously_valid | {current['eventId']}) <= valid_after:
                continue
            changes.append({'eventId': current['eventId'], 'subject': actor,
                            'reason': 'required_travel_repaired', 'before': old, 'after': track})
            if speech_change:
                changes.append({'eventId': current['eventId'], 'subject': actor,
                                'reason': 'reserve_travel_after_untimed_preview_cue',
                                'before': speech_change[0], 'after': speech_change[1]})
                for cue in (job.get('sceneAdapter') or {}).get('dialogue', {}).get('cues', ()):
                    if (cue.get('sourceScene') == current['sourceCard'] and actor in cue.get('speaker_ids', ())
                            and cue.get('start') == speech_change[0]['start']
                            and cue.get('end') == speech_change[0]['end']):
                        cue.update(end=speech_change[1]['end'], implementation='approximate_previs_track')
            plan = candidate
            break
    final_checks = required_locomotion_checks(events, direction, plan, source=source)
    plan, turn_changes = _align_return_headings(plan, final_checks, job['duration'])
    return plan, [*changes, *turn_changes]


def fit_natural_jump_timing(plan, source, duration):
    """Keep a single in-place jump's airtime independent of the shot duration."""
    from ..scenario.sections import mask_dialogue
    from ..scene.scene_intent import source_scene_sections

    cards = source_scene_sections(source)
    candidate = deepcopy(plan)
    changes = []
    for track in candidate['tracks']:
        card = track.get('sourceCard', 0)
        if (track['action'] != 'jump' or track['end'] - track['start'] <= 1.4
                or track.get('motionPath') or track.get('target') or track.get('motion')
                or not 0 <= card < len(cards)):
            continue
        body = '\n'.join(line for line in mask_dialogue(cards[card]['text']).splitlines()
                         if not re.match(r'\s*(?:#+|(?:씬|장면)\s*\d+)', line))
        clauses = [text for text in re.split(r'(?<!\d)\.|\.(?!\d)|[!?。\n]', body)
                   if re.search(r'점프|도약|뛰어\s*오르|\b(?:jump\w*|leap\w*)\b', text, re.I)]
        if len(clauses) != 1 or re.search(
                r'슬로\s*모션|느리게|천천히|반복|연속\s*(?:점프|도약)|\d\s*초|'
                r'\b(?:slow(?:ly| motion)?|repeat\w*)\b', clauses[0], re.I):
            continue
        origin = sample_track(plan, track['subject'], track['start'])['position']
        if math.dist(origin, track['position']) >= .02:
            continue
        before = deepcopy(track)
        # The existing 45 cm jump has about 0.6 s of flight, or 1 s
        # including its anticipation and landing phases.
        middle = (track['start'] + track['end']) / 2
        track.update(start=middle - .5, end=middle + .5)
        changes.append({'reason': 'natural_in_place_jump_timing', 'before': before, 'after': deepcopy(track)})
    if not changes:
        return plan, []
    candidate['tracks'].sort(key=lambda row: row['start'])
    try:
        return validate_scene(candidate, duration), changes
    except SceneValidationError:
        return plan, []
