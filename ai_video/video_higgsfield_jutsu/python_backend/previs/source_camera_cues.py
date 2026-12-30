"""Bind explicit framing and departures to their final shot and motion."""
from copy import deepcopy
import math
import re

from ..resources.scene_motion import PROP_INTERACTION_ACTIONS, sample_track
from ..scenario.sections import mask_dialogue
from ..scene.scene_execution_links import _mentions_entity
from ..scene.scene_intent import (
    _camera_source_lines, _source_camera_focus, _source_camera_framing, _source_camera_movement, source_scene_sections,
)
from ..scene.scene_passage import _NO_EXIT, _SCREEN_EXIT
from .locomotion_repair import _space
from .space_prototype.space import route


_MACRO = re.compile(r"매크로|극근접|접사|\bmacro\b", re.I)
_REAR_FOLLOW = re.compile(r"정후방|뒤(?:쪽|편)?(?:를|에서|로)?\s*(?:따라|좇)|후방\s*(?:추적|트래킹)|"
                          r"(?:이동|진행)\s*방향(?:의)?\s*뒤(?:쪽|편)?에서[^.!?。\n;,]{0,24}(?:따라|좇|추적|트래킹)|"
                          r"\b(?:rear tracking|follow\w* from behind)\b", re.I)
_FULL = re.compile(r"풀\s*(?:샷|숏)|전신|\bfull[ -]shot\b", re.I)


_SIDE_VIEW = re.compile(r'옆모습|측면|옆에서|\b(?:side view|profile|from the side|side tracking)\b', re.I)
_CAMERA_LINE = re.compile(
    r'카메라|클로즈업|매크로\s*(?:샷|숏)|(?:측면|옆모습|옆에서)[^.!?]{0,24}(?:샷|숏|구도|추적)|'
    r'\b(?:camera|close[ -]?up|macro shot|side view|profile shot|side tracking)\b', re.I)


def source_camera_clauses(text, direction=''):
    return list(dict.fromkeys([*_camera_source_lines(text), *(
        clause.strip() for clause in re.split(r'[.!?。\n]', mask_dialogue(text + '\n' + direction))
        if _CAMERA_LINE.search(clause)
    )]))


def source_tracks_performer(text, humans):
    # An authored performer camera owns the shot over a proposed background view.
    for clause in source_camera_clauses(text):
        if _source_camera_movement(clause) != 'track' or _NO_EXIT.search(clause):
            continue
        if (_source_camera_focus(clause, text, humans) or _SIDE_VIEW.search(clause) or _REAR_FOLLOW.search(clause)
                or re.search(r'인물|주인공|\b(?:actor|performer|character)\b', clause, re.I)):
            return True
    return False


def _timed_camera_phases(plan, shots, lines, humans, props, card, text):
    """Compile explicitly timed inserts and cuts without retiming performance."""
    from ..scene.scene_intent import _source_camera_framing

    phases = {}
    for line in lines:
        for clause in re.split(r'(?<=[.!?。])\s+', line):
            match = re.match(r'^\s*(\d+(?:\.\d+)?)(?:\s*[~–-]\s*(\d+(?:\.\d+)?))?\s*초', clause)
            if not match:
                continue
            start = float(match[1])
            if not shots[0]['start'] - .001 <= start < shots[-1]['end'] - .001:
                continue
            macro, rear = _MACRO.search(clause), _REAR_FOLLOW.search(clause)
            side = re.search(r'옆모습|측면|\bprofile\b', clause, re.I)
            if macro:
                focus = _source_camera_focus(clause, text, props)
                if not focus:
                    prop_ids = {row['id'] for row in props}
                    finish = float(match[2]) if match[2] else shots[-1]['end']
                    focus = list(dict.fromkeys(t['target'] for t in plan['tracks']
                        if t.get('target') in prop_ids and t['action'] in PROP_INTERACTION_ACTIONS + ('hold', 'reach', 'grab', 'open_book')
                        and t['start'] < finish and t['end'] > start))
            elif side or rear:
                focus = _source_camera_focus(clause, text, humans)
                if not focus and len(humans) == 1:
                    focus = [humans[0]['id']]
            else:
                continue
            if len(focus) != 1:
                continue
            phases[start] = (macro, rear, side, focus, clause)
    if not phases or (len(phases) == 1 and min(phases) > shots[0]['start'] + .001):
        return None
    starts = sorted(phases)
    adjusted = [shot for shot in shots if shot['end'] <= starts[0] + .001]
    if starts[0] > shots[0]['start'] + .001 and (not adjusted or adjusted[-1]['end'] < starts[0] - .001):
        original = next(shot for shot in shots if shot['start'] <= starts[0] < shot['end'])
        adjusted.append({**original, 'end': starts[0]})
    for start, end in zip(starts, [*starts[1:], shots[-1]['end']]):
        if end - start < 1 / 24:
            return None
        macro, rear, side, focus, clause = phases[start]
        original = next(shot for shot in shots if shot['start'] <= start + .001 < shot['end'])
        camera = deepcopy(original['camera'])
        camera.update(focus=focus, transition='cut')
        if macro:
            camera.update(framing='close', movement='locked', elevation=max(32., camera['elevation']))
            camera['directionPolicy'] = {'reference':'world', 'view':'any', 'allowOcclusion':False, 'propDetail':True}
        else:
            camera['framing'] = 'full' if rear else _source_camera_framing(clause) or 'medium'
            camera['movement'] = 'track' if rear else 'locked'
            camera['directionPolicy'] = {'reference':'subject', 'view':'back' if rear else 'side',
                                         'lockAzimuth':True, 'allowOcclusion':False}
            if rear:
                camera['directionPolicy'].update(followHeading=True, rearPullback=bool(
                    re.search(r'멀어|거리가|pull.?back|dolly.?out', ' '.join(lines), re.I)))
        adjusted.append({**original, 'start':start, 'end':end, 'camera':camera, 'sourceCard':card})
    return adjusted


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


def include_full_shot_interaction_partners(plan, source):
    """Make all source-directed participants part of the full-body fit."""
    changes = []
    people = [row for row in plan['subjects'] if row['kind'] in ('human', 'quadruped', 'bird')]
    subjects = {row['id']: row for row in people}
    sections = source_scene_sections(source)
    for shot in plan['scenes']:
        card = shot.get('sourceCard')
        camera = shot['camera']
        policy = camera.get('directionPolicy', {})
        if (card is None or card < 0 or card >= len(sections) or camera['framing'] != 'full'
                or len(camera['focus']) != 1 or camera['focus'][0] not in subjects
                or any(policy.get(key) for key in ('lockPosition','lockAzimuth','authoredViewPath','exitSubject','absentSubject'))):
            continue
        text = sections[card]['text']
        lines = [line for line in source_camera_clauses(text) if _SIDE_VIEW.search(line) and _FULL.search(line)]
        if not lines:
            continue
        explicit = {obj['id'] for line in lines for obj in people if _mentions_entity(line,obj)}
        if len(explicit) == 1:
            continue
        lead = camera['focus'][0]
        partners = [track['subject'] for track in plan['tracks']
                    if track.get('target') == lead and track['subject'] in subjects
                    and track['subject'] != lead and track.get('sourceCard') == card
                    and track['start'] < shot['end'] and shot['start'] < track['end']
                    and track['action'] in ('walk','run','move')
                    and (track.get('motion') or {}).get('mode') in ('approach','follow')]
        focus = list(dict.fromkeys([lead, *partners]))
        if len(focus) < 2 or explicit and set(focus) != explicit:
            continue
        before = deepcopy(camera)
        camera['focus'] = focus
        camera['directionPolicy'] = {**policy, 'reference': 'subject', 'view': 'side'}
        changes.append({'sourceCard':card,'reason':'full_side_interaction_framing',
                        'before':before,'after':deepcopy(camera)})
    return changes


def preserve_profile_tracking_gait(plan, source):
    """Fit the whole performer for a source-directed profile follow with no authored crop."""
    changes = []
    sections = source_scene_sections(source)
    performers = {row['id']:row for row in plan['subjects'] if row['kind'] in ('human','quadruped','bird')}
    for shot in plan['scenes']:
        card = shot.get('sourceCard')
        camera = shot['camera']
        policy = camera.get('directionPolicy', {})
        if (card is None or not 0 <= card < len(sections) or len(camera['focus']) != 1
                or camera['focus'][0] not in performers
                or camera.get('interior') or policy.get('view') not in (None,'any','side')
                or any(policy.get(key) for key in ('lockPosition','authoredViewPath','stageFront','propDetail'))
                or policy.get('lockAzimuth') and policy.get('reference') != 'subject'):
            continue
        lines = source_camera_clauses(sections[card]['text'])
        if any(_source_camera_framing(line) in ('medium','close') for line in lines):
            continue
        focus = camera['focus'][0]
        cues = [line for line in lines if _SIDE_VIEW.search(line) and _source_camera_movement(line)=='track'
                and not _NO_EXIT.search(line)]
        if not any(set(_source_camera_focus(line, sections[card]['text'], list(performers.values()))) in (set(),{focus})
                   for line in cues):
            continue
        if not any(track['subject'] == focus and track['action'] in ('walk','run','move')
                   and track['start'] < shot['end'] and shot['start'] < track['end'] for track in plan['tracks']):
            continue
        before = deepcopy(camera)
        camera.update(movement='track',
                      framing='wide' if camera['framing']=='wide' or any(_source_camera_framing(line)=='wide' for line in cues) else 'full',
                      directionPolicy={**policy,'reference':'subject','view':'side',
                                       'lockAzimuth':True,'allowOcclusion':False})
        if camera != before:
            changes.append({'sourceCard':card,'reason':'authored_profile_gait_envelope',
                            'before':before,'after':deepcopy(camera)})
    return changes


def preserve_fixed_full_shots(plan, sections, cards):
    """Resolve one shared setup for source-locked, continuous full-body shots."""
    changes = []
    shared = None
    last_card = None
    for shot in plan['scenes']:
        card = shot.get('sourceCard')
        if type(card) is not int or not 0 <= card < len(sections):
            shared = last_card = None
            continue
        direction = cards[card].get('direction', '') if card < len(cards) else ''
        lines = source_camera_clauses(sections[card]['text'], direction)
        fixed = [line for line in lines if _source_camera_framing(line) == 'full'
                 and _source_camera_movement(line) == 'locked'
                 and not re.search(r'고정하지|고정\s*금지|\bnot\s+(?:static|locked)', line, re.I)]
        if (not fixed or set(filter(None, map(_source_camera_movement, lines))) != {'locked'}
                or any(_source_camera_framing(line) not in (None, 'full') for line in lines)):
            shared = last_card = None
            continue
        camera = shot['camera']
        continuation = any(re.search(r'동일|같은|처음|그대로|유지|\b(?:same|maintain|throughout)\b', line, re.I)
                           for line in fixed)
        explicit_cut = any(re.search(r'전환|컷으로|\bcut to\b', line, re.I) for line in lines)
        authored_view = any(_SIDE_VIEW.search(line) or _REAR_FOLLOW.search(line)
                            or re.search(r'로우\s*앵글|하이\s*앵글|정면에서|\b(?:low|high) angle\b', line, re.I)
                            for line in fixed)
        if (shared is None or card not in (last_card, last_card + 1)
                or (card != last_card and (explicit_cut or authored_view
                                           or camera.get('transition') == 'cut' and not continuation))):
            policy = {**camera.get('directionPolicy', {}), 'lockPosition': True}
            policy.pop('reframeAtStart', None)
            shared = {**camera, 'framing': 'full', 'movement': 'locked', 'directionPolicy': policy}
            transition = camera.get('transition', 'continuous')
        else:
            transition = 'continuous'
        last_card = card
        resolved = {**deepcopy(shared), 'transition': transition}
        if camera != resolved:
            shot['camera'] = resolved
            changes.append({'sourceCard': card, 'reason': 'source_continuous_fixed_full_shot'})
    return changes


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
        lines = source_camera_clauses(text, direction)
        timed_shots = _timed_camera_phases(plan, shots, lines, humans, props, card, text)
        if timed_shots is not None and timed_shots != shots:
            first = plan['scenes'].index(shots[0])
            plan['scenes'][first:first + len(shots)] = timed_shots
            changes.append({'sourceCard': card, 'reason': 'authored_timed_camera_phases'})
        if timed_shots is not None:
            continue
        for line in lines:
            if (re.search(r'클로즈업|근접\s*(?:샷|숏)|\bclose[ -]?up\b', line, re.I)
                    and re.search(r'손|\bhands?\b', line, re.I) and not _NO_EXIT.search(line)):
                props_by_id = {obj['id'] for obj in props}
                for shot in shots:
                    camera = shot['camera']
                    contacts = {(track['subject'], track['target']) for track in plan['tracks']
                                if track['action'] in ('reach', 'hold') and track.get('target') in props_by_id
                                and track['start'] < shot['end'] and track['end'] > shot['start']}
                    if len(contacts) != 1 or camera['movement'] != 'locked':
                        continue
                    actor, prop = next(iter(contacts))
                    policy = camera.setdefault('directionPolicy', {})
                    if policy.get('authoredViewPath') or camera['framing'] != 'close':
                        continue
                    before = deepcopy(camera)
                    camera['focus'] = list(dict.fromkeys([actor, prop, *camera['focus']]))
                    policy['propDetail'] = True
                    if set(camera['focus']) == {actor, prop}:
                        policy['handDetail'] = True
                    if shot is shots[0] and card > 0 and not re.search(
                            r'끊김 없이|컷 없이|원테이크|\b(?:unbroken|one.take)\b', text, re.I):
                        camera['transition'] = 'cut'
                    if camera != before:
                        changes.append({'sourceCard': card, 'reason': 'authored_hand_closeup',
                                        'before': before, 'after': deepcopy(camera)})
            if _SIDE_VIEW.search(line) and not _NO_EXIT.search(line):
                for shot in shots:
                    camera = shot['camera']
                    policy = camera.get('directionPolicy') or {}
                    actor_focus = _source_camera_focus(line, text, humans)
                    if not actor_focus and len(humans) == 1 and re.search(r'인물|주인공|performer', line, re.I):
                        actor_focus = [humans[0]['id']]
                    effective_focus = actor_focus or camera['focus']
                    if (camera['movement'] == 'track' and len(effective_focus) == 1
                            and effective_focus[0] in {row['id'] for row in humans}
                            and _source_camera_movement(line) == 'track'
                            and not any(policy.get(key) for key in ('authoredViewPath','lockAzimuth','lockPosition','stageFront'))
                            and abs(camera['end_azimuth'] - camera['azimuth']) < .001
                            and shot['end'] - shot['start'] >= 1.):
                        actor = effective_focus[0]
                        poses = [sample_track(plan, actor, shot['start'] + (shot['end'] - shot['start'])*i/8)['position']
                                 for i in range(8)]
                        before = deepcopy(camera)
                        if max(math.dist(poses[0], pose) for pose in poses) >= .12:
                            # Bind the moving profile to the performer. The renderer can
                            # fit either side, but cannot select a frontal angle.
                            camera.update(focus=effective_focus, directionPolicy={**policy, 'reference':'subject',
                                          'view':'side','lockAzimuth':True,'allowOcclusion':False})
                            if camera != before:
                                changes.append({'sourceCard':card,'reason':'authored_profile_track',
                                                'before':before,'after':deepcopy(camera)})
                        elif not any(track['subject'] == actor and track['action'] in ('walk','run','move','jump','fly','fall')
                                     and track['start'] < shot['end'] and track['end'] > shot['start']
                                     for track in plan['tracks']):
                            # Keep the authored side and add a small lateral arc for a stationary performer.
                            half_span = min(8., (shot['end'] - shot['start'])*2)
                            azimuth = camera['azimuth']
                            camera.update(focus=effective_focus, azimuth=azimuth-half_span, end_azimuth=azimuth+half_span,
                                          directionPolicy={**policy,'reference':'world','view':'side',
                                                           'authoredViewPath':True,'allowOcclusion':False})
                            changes.append({'sourceCard':card,'reason':'stationary_profile_track',
                                            'before':before,'after':deepcopy(camera)})
                    fixed = _source_camera_movement(line) == 'locked'
                    if ((camera['framing'] not in ('close', 'medium') and not fixed) or camera['movement'] != 'locked'
                            or len(effective_focus) != 1 or effective_focus[0] not in {row['id'] for row in humans}
                            or policy.get('authoredViewPath') or policy.get('view') not in (None, 'any', 'side')):
                        continue
                    before = deepcopy(camera)
                    camera['focus'] = effective_focus
                    camera['directionPolicy'] = {**policy, 'reference': 'subject', 'view': 'side',
                                                 'lockAzimuth': True, 'allowOcclusion': False}
                    if fixed:
                        camera['directionPolicy']['lockPosition'] = True
                        if shot is shots[0] and card > 0 and not re.search(
                                r'끊김 없이|컷 없이|원테이크|\b(?:unbroken|one.take|without (?:a )?cut)\b', text, re.I):
                            camera['transition'] = 'cut'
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
    # A continuous cut-free sequence can span several scenario cards.
    for previous, current in zip(plan['scenes'], plan['scenes'][1:]):
        prior, camera = previous['camera'], current['camera']
        policy = camera.setdefault('directionPolicy', {})
        prior_policy = prior.get('directionPolicy', {})
        if (prior_policy.get('lockPosition') and not policy.get('lockPosition')
                and camera.get('transition') == 'continuous' and camera.get('movement') == 'locked'
                and all(camera.get(k) == prior.get(k) for k in
                        ('movement', 'focus', 'framing', 'azimuth', 'end_azimuth', 'elevation'))
                and all(prior_policy.get(k) == policy.get(k) for k in ('reference', 'view', 'authoredViewPath'))):
            policy['lockPosition'] = True
            changes.append({'sourceCard': current.get('sourceCard'), 'reason': 'continuous_fixed_camera'})
    changes.extend(preserve_fixed_full_shots(plan, sections, cards))
    return changes
