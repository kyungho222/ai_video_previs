"""Repair only source-required travel that the final execution cannot complete."""
from copy import deepcopy
import math
import re

from ..resources.scene_motion import face_camera_yaw, sample_track
from ..scene.scene_contract import SceneValidationError, validate_scene
from ..scene.scene_execution_audit import required_locomotion_checks, source_locomotion_events, source_pass_by_requests
from .space_prototype.space import bounds, route


def _space(plan, actor, start, end):
    geometry = (plan.get('spatialContext') or {}).get('setGeometry') or {}
    floor = geometry.get('floorBounds')
    if not bounds(floor):
        return None
    fixtures = []
    for row in [*geometry.get('walls', ()), *geometry.get('environment', ()), *plan['subjects']]:
        if row.get('id') == actor or row.get('kind') == 'region' or row.get('blocksMovement') is False:
            continue
        center = row.get('center') or row.get('position')
        size = row.get('size')
        if not center or not size or min(size[:2]) <= 0 or size[2] < .12:
            continue
        if row.get('kind') == 'human':
            first = sample_track(plan, row['id'], start)['position']
            last = sample_track(plan, row['id'], end)['position']
            center = [(a + b) / 2 for a, b in zip(first, last)]
            size = [.34 * size[i] + abs(last[i] - first[i]) for i in range(2)] + [size[2]]
        elif 'center' in row and center[2] - size[2] / 2 >= 1.8:
            continue
        fixtures.append({'id': row.get('id'), 'center': center[:2], 'size': size,
                         'yaw': row.get('yaw', 0)})
    return {'bounds': floor, 'fixtures': fixtures,
            'roomBounds': {area['id']: area['bounds'] for area in geometry.get('areas', ())
                           if bounds(area.get('bounds'))}}


def _movement_window(plan, event, old):
    card, actor = event['sourceCard'], event['subject']
    shots = [s for s in plan['scenes'] if s.get('sourceCard', 0) == card]
    if not shots:
        return None
    low, high = shots[0]['start'], shots[-1]['end']
    blockers = sorted((t for t in plan['tracks'] if t is not old and t['subject'] == actor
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


def _destinations(plan, event, old, origin, yaw, end, seconds, *, passing=False):
    target = event.get('target') or (old or {}).get('target')
    motion = (old or {}).get('motion') or {}
    if target:
        obj = next((row for row in plan['subjects'] if row['id'] == target), None)
        if not obj:
            return
        goal = sample_track(plan, target, end)['position']
        gap = math.dist(origin[:2], goal[:2])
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
    for distance in (min(4., preferred * seconds), min(2., preferred * seconds / 2)):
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
    checks = required_locomotion_checks(events, direction, plan, source=source)
    plan, changes = _rebase_reserved_travel(job, plan, checks)
    if changes:
        checks = required_locomotion_checks(events, direction, plan, source=source)
    rebased_events = {row['eventId'] for row in changes}
    for checked in checks:
        if checked.get('reason') not in ('stationary_root', 'motion_window_too_short', 'locomotion_track_missing',
                                          'planned_approach_not_reached', 'planned_pass_by_not_completed'):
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
        window = _movement_window(plan, current, old)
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
        space = _space(plan, actor, start, latest)
        if not space:
            continue
        state = sample_track(plan, actor, start)
        origin, yaw = state['position'], state['yaw']
        speed = 3.2 if action == 'run' else 1.4
        headings = (_departure_headings(plan, current, old, start, yaw)
                    if current['eventId'] in rebased_events else (yaw,))
        destinations = (point for heading in headings
                        for point in _destinations(plan, current, old, origin, heading, latest, latest - start,
                                                   passing=bool(pass_request)))
        for destination in destinations:
            try:
                path = route(space, origin, destination, .18 if pass_request else .24,
                             allow_clearance_exit=current['eventId'] in rebased_events)
            except ValueError:
                continue
            length = sum(math.dist(a, b) for a, b in zip(path, path[1:]))
            end = max(min(old['end'], latest) if old else start, start + length / speed)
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
            if pass_request:
                track['motion'] = {'reference': 'target', 'mode': 'pass_by', 'distance': None,
                                   'evidence': pass_request['sourceQuote']}
            elif track['target'] and not track.get('motion'):
                track['motion'] = {'reference': 'target', 'mode': 'approach', 'distance': None,
                                   'evidence': current['sourceQuote']}
            # Idle is implicit outside authored motion. Trim only the idle interval that masks this move.
            revised = []
            for i, existing in enumerate(candidate['tracks']):
                if i == index:
                    continue
                if speech_change and existing == speech_change[0]:
                    revised.append(speech_change[1])
                    continue
                if (existing['subject'] == actor and existing.get('channel') == 'movement'
                        and existing['action'] == 'idle' and existing['start'] < end and existing['end'] > start):
                    if start - existing['start'] >= 1 / 24 - 1e-9:
                        revised.append({**existing, 'end': start})
                    if existing['end'] - end >= 1 / 24 - 1e-9:
                        revised.append({**existing, 'start': end})
                else:
                    revised.append(existing)
            candidate['tracks'] = sorted([*revised, track], key=lambda t: t['start'])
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
    return plan, changes
