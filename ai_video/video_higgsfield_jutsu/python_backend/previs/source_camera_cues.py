"""Bind explicit framing and departures to their final shot and motion."""
from copy import deepcopy
import math
import re

from ..scenario.sections import mask_dialogue
from ..scene.scene_execution_links import _mentions_entity
from ..scene.scene_intent import _camera_source_lines, _source_camera_focus, _source_camera_movement, source_scene_sections
from ..scene.scene_passage import _NO_EXIT, _SCREEN_EXIT
from .locomotion_repair import _space
from .space_prototype.space import route


_MACRO = re.compile(r"매크로|극근접|접사|\bmacro\b", re.I)
_REAR_FOLLOW = re.compile(r"뒤(?:쪽|편)?(?:를|에서|로)?\s*(?:따라|좇)|후방\s*(?:추적|트래킹)|"
                          r"\b(?:rear tracking|follow\w* from behind)\b", re.I)
_FULL = re.compile(r"풀\s*(?:샷|숏)|전신|\bfull[ -]shot\b", re.I)


def _extend_departure(plan, track):
    origin = track['position']
    waypoints = track.get('motionPath') or ()
    if waypoints:
        previous = waypoints[-1]
    else:
        from ..resources.scene_motion import sample_track
        previous = sample_track(plan, track['subject'], track['start'])['position']
    length = math.dist(previous[:2], origin[:2])
    if length < .12:
        return
    space = _space(plan, track['subject'], track['start'], track['end'])
    if not space:
        return
    points = [previous, origin]
    if waypoints:
        from ..resources.scene_motion import sample_track
        points = [sample_track(plan, track['subject'], track['start'])['position'], *waypoints, origin]
    budget = (track['end'] - track['start']) * (6. if track['action'] == 'run' else 2.5)
    budget -= sum(math.dist(a[:2], b[:2]) for a, b in zip(points, points[1:]))
    for extra in (1.2, .9, .6, .3):
        if extra > budget:
            continue
        end = [origin[i] + (origin[i] - previous[i]) * extra / length for i in range(2)] + [origin[2]]
        try:
            if len(route(space, origin, end, .22)) == 2:
                track['position'] = end
                return
        except ValueError:
            continue


def apply_source_camera_cues(plan, source, scenario=None):
    changes = []
    cards = (scenario or {}).get('scenes', ())
    humans = [obj for obj in plan['subjects'] if obj['kind'] == 'human']
    props = [obj for obj in plan['subjects'] if obj['kind'] == 'prop']
    sections = source_scene_sections(source)
    for card, section in enumerate(sections):
        shots = [shot for shot in plan['scenes'] if shot.get('sourceCard') == card]
        if not shots:
            continue
        text = section['text']
        direction = cards[card].get('direction', '') if card < len(cards) else ''
        lines = list(dict.fromkeys([*_camera_source_lines(text), *(
            clause.strip() for clause in re.split(r'[.!?。\n]', mask_dialogue(text + '\n' + direction))
            if re.search(r'카메라|매크로\s*(?:샷|숏)|\b(?:camera|macro shot)\b', clause, re.I)
        )]))
        for line in lines:
            if re.search(r'옆모습|측면|\b(?:side view|profile)\b', line, re.I) and not _NO_EXIT.search(line):
                for shot in shots:
                    camera = shot['camera']
                    policy = camera.get('directionPolicy') or {}
                    if (camera['framing'] not in ('close', 'medium') or camera['movement'] != 'locked'
                            or len(camera['focus']) != 1 or camera['focus'][0] not in {row['id'] for row in humans}
                            or policy.get('authoredViewPath') or policy.get('view') not in (None, 'any', 'side')):
                        continue
                    before = deepcopy(camera)
                    camera['directionPolicy'] = {**policy, 'reference': 'subject', 'view': 'side',
                                                 'lockAzimuth': True, 'allowOcclusion': False}
                    if before != camera:
                        changes.append({'sourceCard': card, 'reason': 'authored_subject_profile',
                                        'before': before, 'after': deepcopy(camera)})
            if _MACRO.search(line) and not _NO_EXIT.search(line):
                targets = _source_camera_focus(line, text, props)
                if len(targets) == 1:
                    eligible = [shot for shot in shots if shot['camera']['focus'] == targets]
                    if not eligible and len(shots) == 1:
                        eligible = shots
                    for shot in eligible:
                        camera = shot['camera']
                        before = deepcopy(camera)
                        camera.update(framing='close', focus=targets, transition='cut',
                                      elevation=max(32., camera['elevation']))
                        camera.setdefault('directionPolicy', {})['propDetail'] = True
                        policy = camera['directionPolicy']
                        if (camera['movement'] == 'pan' and not policy.get('panTarget')
                                and not policy.get('authoredViewPath')
                                and abs(camera['end_azimuth'] - camera['azimuth']) < 1e-3
                                and not any(_source_camera_movement(clause) == 'pan' for clause in lines)):
                            camera['movement'] = 'locked'
                        if before != camera:
                            changes.append({'sourceCard': card, 'reason': 'authored_prop_macro',
                                            'before': before, 'after': deepcopy(camera)})
            if _REAR_FOLLOW.search(line) and not _NO_EXIT.search(line):
                targets = _source_camera_focus(line, text, humans)
                if not targets and len(humans) == 1:
                    targets = [humans[0]['id']]
                if len(targets) != 1:
                    continue
                moving = [track for track in plan['tracks'] if track.get('sourceCard') == card
                          and track['subject'] in targets and track['action'] in ('walk', 'run', 'move')]
                for shot in shots:
                    camera = shot['camera']
                    if (camera.get('directionPolicy') or {}).get('propDetail'):
                        continue
                    # A shot of the same actor can open with the preceding
                    # action and then follow. Protect independent inserts.
                    minimum_overlap = (2 / 24 if camera['focus'] == targets
                                       else (shot['end'] - shot['start']) * .5)
                    if not any(min(t['end'], shot['end']) - max(t['start'], shot['start']) >=
                               minimum_overlap for t in moving):
                        continue
                    before = deepcopy(camera)
                    camera.update(focus=targets, movement='track')
                    if _FULL.search(line):
                        camera['framing'] = 'full'
                    camera['directionPolicy'] = {'reference': 'subject', 'view': 'back', 'allowOcclusion': False,
                                                 'lockAzimuth': True, 'followHeading': True}
                    camera_pull = re.search(
                        r'멀어지(?:는|며|면서)\s*(?:풀\s*(?:샷|숏)|와이드|화면|구도)|'
                        r'(?:카메라|렌즈)(?:가|는)\s*(?:인물에서\s*)?(?:멀어진다|멀어지며|멀어져|물러난다|물러나며)|'
                        r'따라가며\s*(?:멀어진다|물러난다)|'
                        r'\b(?:pull\w* back|pullback|doll\w* out|camera retreats?)\b', line, re.I)
                    if camera_pull:
                        camera['directionPolicy']['rearPullback'] = True
                    if before != camera:
                        changes.append({'sourceCard': card, 'reason': 'authored_rear_track',
                                        'before': before, 'after': deepcopy(camera)})
        for clause in re.split(r'[.!?。;\n]', text):
            if not _SCREEN_EXIT.search(clause) or _NO_EXIT.search(clause):
                continue
            actors = [obj['id'] for obj in humans if _mentions_entity(clause, obj)]
            if len(actors) != 1:
                continue
            actor = actors[0]
            shot = shots[-1]
            camera = shot['camera']
            if camera['movement'] != 'locked' or not set(camera['focus']) - {actor}:
                continue
            policy = camera.setdefault('directionPolicy', {})
            if policy.get('exitSubject'):
                continue
            options = [t for t in plan['tracks'] if t.get('sourceCard') == card and t['subject'] == actor
                       and t['action'] in ('walk', 'run', 'move') and shot['start'] <= t['start'] < shot['end']]
            if not options:
                continue
            track = max(options, key=lambda t: t['start'])
            if any(t['subject'] == actor and t.get('channel') in ('posture', 'movement')
                   and t['action'] != 'idle' and track['end'] <= t['start'] < shot['end']
                   for t in plan['tracks']):
                continue
            before = deepcopy(track)
            _extend_departure(plan, track)
            policy.update(exitSubject=actor, exitStart=track['start'])
            changes.append({'sourceCard': card, 'reason': 'authored_frame_exit', 'subject': actor,
                            'before': before, 'after': deepcopy(track)})
            following = next((s for s in plan['scenes'] if abs(s['start'] - shot['end']) < 1e-6), None)
            if following and re.search(r'즉시 전환|하드\s*컷|\bhard cut\b', text, re.I):
                following['camera']['transition'] = 'cut'
                next_card = following.get('sourceCard')
                if next_card != card and type(next_card) is int and 0 <= next_card < len(sections):
                    for next_shot in (s for s in plan['scenes'] if s.get('sourceCard') == next_card):
                        following_camera = next_shot['camera']
                        focus = [person for person in humans if person['id'] in following_camera['focus']]
                        solo = any(_mentions_entity(line, focus[0]) and
                                   re.search(r'홀로|혼자|단독|만 등장|\balone\b', line, re.I)
                                   for line in sections[next_card]['text'].splitlines()) if len(focus) == 1 else False
                        active = any(t['subject'] == actor and t['action'] != 'idle'
                                     and t['start'] < next_shot['end'] and t['end'] > next_shot['start'] + 1e-6
                                     for t in plan['tracks'])
                        if solo and not active and actor not in following_camera['focus']:
                            following_camera.setdefault('directionPolicy', {})['absentSubject'] = actor
    return changes
