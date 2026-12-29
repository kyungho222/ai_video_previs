"""Restore source-backed blocking and camera targets before cloud compilation."""
from copy import deepcopy
import math
import re

from ..resources.scene_motion import face_camera_yaw, sample_track
from ..scenario.sections import mask_dialogue
from ..scene.scene_execution_links import _mentions_entity
from ..scene.scene_intent import (_source_camera_focus, _source_camera_framing,
                                  source_scene_sections)
from .space_prototype.space import crosses, footprint

_APPROACH = re.compile(r'다가(?:오|온|가|간|갔)|접근|\b(?:approach\w*|walk\w* (?:up |closer )?to)\b', re.I)
_NEGATED = re.compile(r'(?:다가|접근)[^.!?]{0,12}(?:않|금지)|\b(?:not|never)\s+approach', re.I)
_CONTINUOUS = re.compile(r'원테이크|컷 없이|하나의 연속 촬영|\b(?:one take|without cuts|single continuous shot)\b', re.I)
_LEAVE_INTACT = {'walk', 'run', 'move', 'jump', 'fly', 'stand_up', 'sit', 'lie_down'}


def stage_presentation_partners(plan, source, holds):
    cards = source_scene_sections(source)
    subjects = {row['id']: row for row in plan['subjects']}
    obstacles = [footprint({'center': row['position'][:2], 'size': row['size'], 'yaw': row['yaw']}, .24)
                 for row in subjects.values() if row['kind'] == 'prop' and min(row['size'][2], max(row['size'][:2])) >= .5
                ]
    changes = []
    for hold in holds:
        if hold.get('purpose') != 'portable_presentation' or not hold.get('viewer'):
            continue
        actor, other, card = hold['owner'], hold['viewer'], hold['sourceCard']
        if not 0 < card < len(cards):
            continue
        clauses = re.split(r'[.!?。\n]', mask_dialogue(cards[card-1]['text']))
        evidence = next((text for text in clauses if _APPROACH.search(text) and not _NEGATED.search(text)
                         and _mentions_entity(text, subjects[actor])), None)
        if not evidence:
            continue
        prior = [shot for shot in plan['scenes'] if shot.get('sourceCard') == card-1]
        if not prior or abs(prior[-1]['end'] - hold['opening']) > .05:
            continue
        start, end = prior[0]['start'], hold['opening']
        # A fixed solo close-up should see the arrival, not fit a long walking envelope.
        reaction = next((shot for shot in prior if shot['start'] > start + .5
                         and shot['camera']['framing'] == 'close'
                         and shot['camera']['focus'] == [actor]), None)
        arrival = reaction['start'] if reaction else end
        tracks = [t for t in plan['tracks'] if t['subject'] == actor and t['action'] in _LEAVE_INTACT]
        if any(t['start'] < hold['end'] and t['end'] > start for t in tracks):
            continue
        viewer = sample_track(plan, other, end)
        current = sample_track(plan, actor, start)
        if math.dist(viewer['position'], current['position']) < 2:
            continue
        fixed_start = any(t['start'] < start for t in plan['tracks'] if t['subject'] == actor and t['action'] != 'idle')
        yaw = math.radians(viewer['yaw'])
        xyz = viewer['position']
        for offset in (0, 22, -22, 42, -42):
            angle = yaw + math.radians(offset)
            dx, dy = -math.sin(angle), math.cos(angle)
            destination = [xyz[0]+1.25*dx, xyz[1]+1.25*dy, xyz[2]]
            origin = (current['position'] if fixed_start else
                      [xyz[0]+2.65*dx, xyz[1]+2.65*dy, xyz[2]])
            if math.dist(origin, destination) > (arrival-start)*1.45 or any(
                    crosses(origin, destination, rect) for rect in obstacles):
                continue
            if not fixed_start:
                subjects[actor].update(position=origin, yaw=face_camera_yaw(origin, destination, current['yaw']))
            plan['tracks'].append({'subject': actor, 'action': 'walk', 'channel': 'movement',
                                   'target': other, 'position': destination,
                                   'yaw': face_camera_yaw(origin, xyz, current['yaw']), 'start': start, 'end': arrival,
                                   'sourceCard': card-1, 'sourceBeat': prior[0].get('sourceBeat', card-1)})
            changes.append({'subject': actor, 'target': other, 'sourceCard': card-1, 'sourceQuote': evidence.strip(),
                            'destination': destination, 'reason': 'restore_source_approach_before_presentation'})
            break
    if changes:
        plan['tracks'].sort(key=lambda row: row['start'])
    return changes


def preserve_named_camera_shots(plan, source, direction):
    from .source_camera_cues import source_camera_clauses

    cards = source_scene_sections(source)
    leads = [s for s in plan['subjects'] if s['kind'] == 'human']
    changes = []
    for card, section in enumerate(cards):
        shots = [s for s in plan['scenes'] if s.get('sourceCard') == card]
        lines = source_camera_clauses(section['text'])
        if not shots or not lines:
            continue
        clauses = list(dict.fromkeys(
            re.sub(r'^(?:씬|장면)\s*연출\s*[:：]\s*', '', clause.strip())
            for line in lines for clause in re.split(r'[.!?。]', line)
            if _source_camera_framing(clause, inferred_two_shot=True)
        ))
        if len(clauses) != 1:
            continue
        clause = clauses[0]
        framing = _source_camera_framing(clause, inferred_two_shot=True)
        count = 1 if framing == 'close' else 2 if framing == 'medium' and re.search(
            r'투\s*샷|2\s*인|두 사람|\btwo[ -]shot\b', clause, re.I) else None
        if count is None:
            continue
        camera = shots[0]['camera']
        targets = _source_camera_focus(clause, section['text'], leads)
        design = [b['camera'] for b in (direction or {}).get('beats', ())
                  if b.get('card') == card and isinstance(b.get('camera'), dict)]
        if len(targets) != count and len(design) == 1 and design[0].get('framing') == framing:
            authored = [actor for actor in (design[0].get('focus') or ()) if actor in {s['id'] for s in leads}]
            if len(authored) == count and (not targets or set(targets).issubset(authored)):
                targets = authored
        if len(shots) > 1:
            if count != 2 or re.search(
                    r'전환|교차|번갈아|이어서|이후|다음|클로즈업|팬|트래킹|추적|줌|컷|프레임 아웃|'
                    r'\b(?:cut|then|switch|alternate|pan|track|zoom|exit)\b', ' '.join(lines), re.I):
                continue
            # A single authored two-shot can span several action beats.
            # Reuse a stable registered pairing rather than adding reaction cuts.
            human_ids = {actor['id'] for actor in leads}
            eligible = [shot for shot in shots if shot['camera']['movement'] == 'locked'
                        and shot['camera']['framing'] == framing and len(shot['camera']['focus']) == count
                        and set(shot['camera']['focus']) <= human_ids]
            pairings = {frozenset(shot['camera']['focus']) for shot in eligible}
            if len(targets) != count and len(pairings) == 1:
                candidate = next(iter(pairings))
                if not set(targets) <= candidate:
                    continue
                targets = [actor['id'] for actor in leads if actor['id'] in candidate]
            matching = [shot for shot in eligible if set(shot['camera']['focus']) == set(targets)]
            if not matching:
                continue
            master = matching[0]['camera']
            before = [deepcopy(shot['camera']) for shot in shots]
            for offset, shot in enumerate(shots):
                shot['camera'] = deepcopy(master)
                shot['camera']['transition'] = 'continuous' if offset else before[0]['transition']
            if before != [shot['camera'] for shot in shots]:
                changes.append({'sourceCard': card, 'focus': list(master['focus']), 'framing': framing,
                                'sourceQuote': clause.strip(), 'reason': 'single_two_shot_across_action_beats'})
            continue
        if len(targets) != count:
            continue
        old = (list(camera['focus']), camera['framing'], camera['transition'])
        camera.update(focus=targets, framing=framing)
        if shots[0]['start'] > 0 and not _CONTINUOUS.search(source):
            previous = next((s['camera'] for s in plan['scenes'] if s['end'] == shots[0]['start']), None)
            if previous and (set(previous['focus']) != set(targets) or previous['framing'] != framing):
                camera['transition'] = 'cut'
        if old != (camera['focus'], camera['framing'], camera['transition']):
            changes.append({'sourceCard': card, 'before': old, 'focus': targets, 'framing': framing,
                            'transition': camera['transition'], 'sourceQuote': clause.strip()})
    return changes


def preserve_authored_card_clock(plan, source):
    cards = source_scene_sections(source)
    ranges = [row.get('range') for row in cards]
    if (not ranges or any(not value for value in ranges)
            or abs(ranges[0][0]) > .001 or abs(ranges[-1][1] - plan['scenes'][-1]['end']) > .05
            or any(abs(a[1]-b[0]) > .001 for a,b in zip(ranges,ranges[1:]))):
        return []
    groups = [[shot for shot in plan['scenes'] if shot.get('sourceCard') == i] for i in range(len(ranges))]
    if any(not group for group in groups) or [shot for group in groups for shot in group] != plan['scenes']:
        return []
    original = [(group[0]['start'], group[-1]['end']) for group in groups]
    if all(max(abs(a-c), abs(b-d)) < .001 for (a,b),(c,d) in zip(original,ranges)):
        return []
    def time_at(value):
        for (a,b),(c,d) in zip(original,ranges):
            if a <= value <= b and b > a:
                return c+(value-a)*(d-c)/(b-a)
        return value
    for row in [*plan['scenes'], *plan['tracks']]:
        row['start'], row['end'] = time_at(row['start']), time_at(row['end'])
    return [{'sourceCard': i, 'before': list(before), 'after': list(after)}
            for i,(before,after) in enumerate(zip(original,ranges)) if tuple(before) != tuple(after)]


_HEAD_BACK = re.compile(r'(?:고개|머리)(?:를|을)?\s*[^.!?]{0,12}뒤로\s*(?:젖|제치)|'
                        r'\b(?:tilts?|throws?|tips?)\s+(?:their|his|her|the)\s+head\s+back\b', re.I)


def preserve_authored_head_pitch(plan, source):
    from ..resources.scene_motion import HEAD_ACTIONS

    changes = []
    humans = [s for s in plan['subjects'] if s['kind'] == 'human']
    for card, section in enumerate(source_scene_sections(source)):
        for clause in re.split(r'[.!?。\n]', mask_dialogue(section['text'])):
            if not _HEAD_BACK.search(clause) or re.search(r'않|금지|\b(?:not|never)\b', clause, re.I):
                continue
            actors = _source_camera_focus(clause, section['text'], humans)
            if len(actors) != 1:
                continue
            actor = actors[0]
            existing = [row for row in plan['tracks'] if row['subject'] == actor and row.get('sourceCard') == card
                        and row['action'] in HEAD_ACTIONS]
            if len(existing) == 1 and existing[0]['action'] == 'head_down':
                existing[0].update(action='head_up', target=None)
                changes.append({'subject': actor, 'sourceCard': card, 'before': 'head_down', 'after': 'head_up',
                                'sourceQuote': clause.strip()})
            elif not existing:
                shot = next((s for s in plan['scenes'] if s.get('sourceCard') == card), None)
                if not shot or shot['end'] - shot['start'] < .25:
                    continue
                state = sample_track(plan, actor, shot['start'])
                plan['tracks'].append({'subject': actor, 'action': 'head_up', 'channel': 'gaze', 'target': None,
                                       'start': shot['start'], 'end': shot['end'], 'yaw': state['yaw'],
                                       'position': state['position'], 'sourceCard': card})
                changes.append({'subject': actor, 'sourceCard': card, 'after': 'head_up', 'sourceQuote': clause.strip()})
    if changes:
        plan['tracks'].sort(key=lambda row: row['start'])
    return changes
