"""Resolve detail-only visual findings against measured Blender execution."""
import math
import re

from ..scenario.sections import mask_dialogue
from ..scene.scene_execution_links import _mentions_entity
from ..scene.scene_intent import (
    _camera_source_lines, _source_camera_framing, non_owning_hand_action, source_quote_match, source_scene_sections,
)

_FACE_DETAIL = re.compile(r'표정|미소|눈(?:을|을\s*감)|얼굴.{0,12}감정|\b(?:facial expression|microexpression|facial performance|expression|smile)\b', re.I)
_MACRO_DETAIL = re.compile(r'매크로|극근접|접사|질감|재질|\b(?:macro|texture|material detail)\b', re.I)
_GAIT_FAILURE = re.compile(r'걷|걸음|보행|달리|이동|멈춤|\b(?:walk\w*|run\w*|stride|locomotion|stationary)\b', re.I)
_OTHER_ACTION = re.compile(r'(.+?)(?:동작과|행동과)\s*(.+)', re.I)
_HEAD_BACK = re.compile(r'고개.{0,18}(?:뒤로|젖히)|\btilt\w* (?:the )?head back\b', re.I)
_PRESENTATION = re.compile(r'꺼내|내밀|내민|보여|\b(?:retriev\w+|present\w+|show\w+|hold\w* out|pull\w* out)\b', re.I)
_PROP_DETAIL = re.compile(r'손가락|접촉|세부|가시성|명확|보이|묘사|\b(?:fingers?|contact|detail|visibility|clearly|discern\w*)\b', re.I)
_OTHER_CAMERA_FAILURE = re.compile(
    r'와이드|롱\s*샷|다른\s*(?:인물|사람)|구도\s*누락|프레임\s*밖|가려|카메라\s*각도|'
    r'\b(?:wide shot|wrong (?:subject|angle)|out of frame|occlu\w*|missing cut)\b', re.I)
_PROP_FAILURE = re.compile(r'다른\s*(?:소품|물건)|(?:잘못된|틀린)\s*(?:소품|물건|순서|방향|화자)|'
                           r'\b(?:wrong (?:prop|object|order|direction|actor)|different (?:prop|object))\b', re.I)


def _windows(issues, shots):
    for issue in issues:
        times = issue.get('times') or ()
        if len(times) < 2 or any(type(t) not in (int, float) or not math.isfinite(t) for t in times):
            yield issue, None
            continue
        low, high = min(times), max(times)
        match = next((s for s in shots if s['start'] <= low < high <= s['end']), None)
        yield issue, match


def _split_scene_findings(issues, shots):
    """Keep separate, explicitly identified shots independently reviewable."""
    for issue in issues:
        text = issue.get('message') or ''
        markers = list(re.finditer(r'(?:씬|장면|scene)\s*(\d+)', text, re.I))
        if issue.get('path') not in ('renderedVideo.camera', 'renderedVideo.motion') or not markers or markers[0].start() > 3:
            yield issue
            continue
        segments = []
        for index, marker in enumerate(markers):
            card = int(marker[1]) - 1
            matching = [shot for shot in shots if shot.get('sourceCard') == card]
            if len(matching) != 1:
                break
            shot = matching[0]
            times = issue.get('times') or ()
            if len(markers) == 1 and times and any(
                    not isinstance(t, (int, float)) or t < shot['start'] - 1e-6 or t > shot['end'] + 1e-6
                    for t in times):
                break
            if issue.get('path') == 'renderedVideo.motion' and len(markers) > 1 and times and (
                    any(type(t) not in (int, float) or not math.isfinite(t) for t in times)
                    or max(times) <= shot['start'] or min(times) >= shot['end']):
                break
            end = markers[index + 1].start() if index + 1 < len(markers) else len(text)
            segments.append({**issue, 'message':text[marker.start():end].strip(),
                             'times':[shot['start'], shot['end']]})
        yield from segments if len(segments) == len(markers) else [issue]


_JUMP = re.compile(r'점프|도약|뛰어\s*오르|\b(?:jump\w*|leap\w*|takeoff)\b', re.I)
_JUMP_LANDING = re.compile(r'착지|내려[오온]|\b(?:land\w*|touchdown)\b', re.I)
_JUMP_MISSING = re.compile(r'보이지|않|없|누락|불분명|\b(?:missing|absent|not visible|does not|unclear|no)\b', re.I)


def _jump_visually_verified(design, shot, runtime, *, quality=False):
    projection = runtime.get('screenComposition') or {}
    if projection.get('source') != 'evaluated_blender_geometry' or len(shot['camera']['focus']) != 1:
        return False
    actor, = shot['camera']['focus']
    jumps = [track for track in design['tracks'] if track['subject'] == actor and track['action'] == 'jump'
             and shot['start'] <= track['start'] < track['end'] <= shot['end']]
    if len(jumps) != 1:
        return False
    jump = jumps[0]
    if quality and jump['end'] - jump['start'] > 1.4:
        return False
    minimum_rise = .35 if quality else .12
    feet_samples = []
    for frame in projection.get('samples', ()):
        time = frame['time']
        if not jump['start'] - 1e-6 <= time <= jump['end'] + 1/24 + 1e-6:
            continue
        obj = next((row for row in frame['subjects'] if row['id'] == actor), {})
        joints = obj.get('joints') or {}
        box = obj.get('bbox')
        if (not obj.get('rendered') or not obj.get('headVisible') or not box
                or not (0 <= box[1] < box[3] <= 1)
                or not {'L_Foot', 'R_Foot'} <= joints.keys()):
            continue
        feet_samples.append((time, [joints[side][2] for side in ('L_Foot', 'R_Foot')]))
    if (len(feet_samples) < 3 or feet_samples[0][0] > jump['start'] + .085
            or feet_samples[-1][0] < jump['end'] - .085):
        return False
    before, after = feet_samples[0][1], feet_samples[-1][1]
    return (abs(before[0] - before[1]) <= .08 and abs(after[0] - after[1]) <= .08
            and all(abs(a - b) <= .08 for a, b in zip(before, after))
            and any(all(peak - max(a, b) >= minimum_rise for peak, a, b in zip(airborne, before, after))
                    for _, airborne in feet_samples[1:-1]))


def _framing_verified(shot, runtime):
    camera = shot['camera']
    focus = camera['focus']
    full = (camera['framing'] == 'full' and camera['movement'] == 'locked'
            and (camera.get('directionPolicy') or {}).get('lockPosition'))
    count = 1 if full or camera['framing'] == 'close' else 2 if camera['framing'] == 'medium' else 0
    if not count or len(focus) != count:
        return False
    report = runtime.get('cameraQuality') or {}
    projection = runtime.get('screenComposition') or {}
    if projection.get('source') != 'evaluated_blender_geometry':
        return False
    measured = {row['frame']: row for row in runtime.get('cameraSamples', ())}
    shot_indices = {frame.get('shot') for frame in projection.get('samples', ())
                    if shot['start'] <= frame['time'] < shot['end']}
    if report.get('status') != 'matched':
        findings = report.get('issues') or ()
        if not findings or any(not row.get('frames') or any(
                frame not in measured or measured[frame].get('shot') in shot_indices
                for frame in row['frames']) for row in findings):
            return False
    times = []
    for frame in projection.get('samples', ()):
        time = frame['time']
        if not shot['start'] <= time < shot['end']:
            continue
        framing = measured.get(frame['frame'], {})
        if framing.get('transitioning'):
            continue
        if framing.get('framing') != camera['framing'] or set(framing.get('focus', ())) != set(focus):
            return False
        subjects = {o['id']: o for o in frame['subjects']}
        for ident in focus:
            row = subjects.get(ident, {})
            box = row.get('bbox')
            if not (row.get('rendered') and row.get('headVisible') and box):
                return False
            if full and (not row.get('inFront') or not all(.005 <= n <= .995 for n in box)):
                return False
            if not full and min(1, box[2])-max(0, box[0]) < (.3 if count == 1 else .09):
                return False
        times.append(time)
    return len(times) >= 2 and max(times)-min(times) >= (shot['end']-shot['start'])*.4


def _prop_detail(shot, message, job, runtime):
    verified = {row['eventId']: row for row in (job.get('eventStateDesign') or {}).get('execution', ())
                if row.get('measurement') == 'verified' and row.get('unownedSamples')
                and row.get('ownedSamples') and row.get('extendedSamples')}
    props = [s for s in job['sceneDesign']['subjects'] if s['kind'] == 'prop']
    ids = {prop['id'] for prop in props if _mentions_entity(message, prop)}
    candidates = [row for row in job.get('previsControlHolds', ())
                  if row.get('purpose') == 'portable_presentation' and row.get('eventId') in verified
                  and row.get('sourceCard') == shot.get('sourceCard') and ids == {row['prop']}
                  and row['opening'] <= shot['start'] < shot['end'] <= row['end']
                  and {row['owner'], row.get('viewer')} == set(shot['camera']['focus'])]
    if len(candidates) != 1:
        return None
    hold = candidates[0]
    times = set(verified[hold['eventId']]['extendedSamples'])
    for frame in runtime['screenComposition']['samples']:
        if frame['time'] in times and shot['start'] <= frame['time'] < shot['end'] and any(
                row['id'] == hold['prop'] and row.get('rendered') and row.get('intersectsFrame')
                and hold['owner'] in row.get('ownership', ()) for row in frame['subjects']):
            return hold
    return None


def _measured_touch_detail(job, shot, runtime, section, common):
    projection = runtime.get('screenComposition') or {}
    if projection.get('source') != 'evaluated_blender_geometry':
        return None
    checks = ((job.get('runtimeValidation') or {}).get('requiredMeasurements') or {}).get('checks', ())
    for row in checks:
        quote = row.get('sourceQuote')
        if (row.get('predicate') != 'touch' or row.get('status') != 'matched'
                or not row.get('measuredSamples') or not source_quote_match(quote, section)
                or non_owning_hand_action(quote) != 'touch'
                or row['start'] >= shot['end'] or row['end'] <= shot['start']):
            continue
        actor, target = row['subject'], row['target']
        if not any(track['subject'] == actor and track.get('target') == target and track['action'] == 'reach'
                   and track['start'] < shot['end'] and track['end'] > shot['start']
                   for track in (job['sceneDesign'].get('tracks') or ())):
            continue
        for frame in projection.get('samples', ()):
            if not max(shot['start'], row['start']) <= frame['time'] < min(shot['end'], row['end']):
                continue
            objects = {obj['id']: obj for obj in frame['subjects']}
            if all(objects.get(key, {}).get('rendered') and objects[key].get('intersectsFrame')
                   for key in (actor, target)) and not objects[target].get('ownership'):
                return {**common,'kind':'action','reason':'measured_non_owning_touch_detail',
                        'subjects':[actor],'target':target,'detail':quote,
                        'implementation':'Preserve actor, target, placement, framing and timing. '
                                         'Animate the requested finger and hand detail without picking up the prop.'}
    return None


def _measured_prop_macro(shot, runtime, prop):
    projection = runtime.get('screenComposition') or {}
    if projection.get('source') != 'evaluated_blender_geometry':
        return False
    cameras = {row['frame']: row for row in runtime.get('cameraSamples', ())}
    samples, matched = 0, []
    for row in projection.get('samples', ()):
        if not shot['start'] <= row['time'] < shot['end']:
            continue
        camera = cameras.get(row['frame'], {})
        if camera.get('transitioning'):
            continue
        samples += 1
        target = next((item for item in row['subjects'] if item['id'] == prop), {})
        box = target.get('bbox')
        if (camera.get('focus') == [prop] and camera.get('framing') == 'close'
                and target.get('rendered') and target.get('inFront') and target.get('intersectsFrame') and box
                and min(1, box[2]) - max(0, box[0]) >= .40
                and min(1, box[3]) - max(0, box[1]) >= .50):
            matched.append(row['time'])
    return (len(matched) >= 2 and len(matched) >= .75 * samples
            and matched[-1] - matched[0] >= (shot['end'] - shot['start']) * .4)


def _measured_rear_walk(shot, runtime, job, actor):
    policy = shot['camera'].get('directionPolicy') or {}
    if not (policy.get('followHeading') and policy.get('view') == 'back'
            and shot['camera'].get('movement') == 'track'):
        return False
    intervals = [row['interval'] for row in (job.get('requiredLocomotion') or {}).get('runtime', ())
                 if row.get('trajectoryStatus') == 'verified' and row.get('subject') == actor
                 and row.get('sourceCard') == shot.get('sourceCard') and row.get('interval')]
    angles = [obj['bodyAngle'] for frame in (runtime.get('screenComposition') or {}).get('samples', ())
              if shot['start'] <= frame['time'] < shot['end']
              and any(start <= frame['time'] <= end for start, end in intervals)
              for obj in frame['subjects'] if obj['id'] == actor and obj.get('rendered')
              and obj.get('intersectsFrame') and isinstance(obj.get('bodyAngle'), (float, int))]
    return len(angles) >= 2 and min(angles) >= 145


def _measured_macro_cut(shot, runtime, section):
    camera = shot['camera']
    if (camera.get('transition') != 'cut' or not (camera.get('directionPolicy') or {}).get('propDetail')
            or len(camera['focus']) != 1
            or re.search(r'컷 없이|끊김 없이|연속 촬영|부드럽게 전환|서서히 전환|'
                         r'\b(?:continuous shot|without a cut|smooth transition|gradual transition)\b', section, re.I)):
        return False
    prop, = camera['focus']
    cues = [*_camera_source_lines(section), *(line for line in re.split(r'[.!?。\n]', mask_dialogue(section))
            if re.search(r'카메라|\bcamera\b|매크로\s*(?:샷|숏)|\bmacro shot\b', line, re.I))]
    if not any(_MACRO_DETAIL.search(line) for line in cues):
        return False
    frames = {row['frame']: row for row in runtime.get('cameraSamples', ())}
    first = round(shot['start'] * 24) + 1
    before, after = frames.get(first - 1), frames.get(first)
    return bool(before and after and before['shot'] != after['shot']
                and prop not in before.get('focus', ()) and after.get('focus') == [prop]
                and after.get('transitioning') is False and _measured_prop_macro(shot, runtime, prop))


def _measured_centered_rear_track(shot, runtime, job):
    actor, = shot['camera']['focus']
    if not _measured_rear_walk(shot, runtime, job, actor):
        return False
    cameras = [row for row in runtime.get('cameraSamples', ())
               if shot['start'] <= (row['frame'] - 1) / 24 < shot['end']
               and not row.get('transitioning')]
    if (len(cameras) < 3 or any(not row.get('position') or row.get('movement') != 'track' for row in cameras)
            or math.dist(cameras[0]['position'], cameras[-1]['position']) < .30
            or any(math.dist(a['position'], b['position']) > .30
                   for a, b in zip(cameras, cameras[1:]))):
        return False
    if any({'Head','Torso'} & (row.get('foregroundBlockers') or {}).keys() for row in cameras):
        return False
    subjects = [obj for frame in runtime.get('screenComposition', {}).get('samples', ())
                if shot['start'] <= frame['time'] < shot['end']
                for obj in frame['subjects'] if obj['id'] == actor]
    return len(subjects) >= 3 and all(obj.get('rendered') and obj.get('intersectsFrame') and obj.get('bbox')
                                     and obj.get('center') and .30 <= obj['center'][0] <= .70
                                     and .25 <= obj['center'][1] <= .75
                                     and all(0. <= edge <= 1. for edge in obj['bbox']) for obj in subjects)


def _reported_front_locked_camera(message):
    """Recognize a categorical camera claim without absorbing other findings."""
    observed = re.split(r'요청(?:되었|됐|하였|했)으나|요청과 (?:달리|다르게)|\bbut\b',
                        message, maxsplit=1, flags=re.I)[-1].strip(" ,.:")
    observed = re.sub(r'^(?:씬|장면|scene)\s*\d+(?:\s*\([^)]*\))?(?:의|에서는?|은|는)?\s*', '',
                      observed, flags=re.I)
    front = r'(?:(?:인물|피사체|캐릭터)의?\s*)?(?:앞모습을?\s*)?정면(?:으로|에서)?'
    locked = r'고정(?:되어\s*있(?:음|습니다|다)|된\s*(?:샷|구도)(?:입니다|임)?|\s*촬영(?:됨|되었습니다)?|됨|입니다|임)?'
    return bool(re.fullmatch(
        rf'(?:(?:실제로(?:는)?|카메라(?:가|는))\s+)*{front}\s*'
        rf'(?:(?:비추|담|촬영하)며\s+|(?:비추|담|촬영하)고\s+|[·,]\s*|및\s+)?{locked}', observed)
        or re.fullmatch(
            r'(?:the camera (?:is |stays )?)?(?:locked|static|fixed)(?: in)? (?:a )?'
            r'(?:front[- ]facing|frontal) (?:view|shot)(?: of the subject)?', observed, flags=re.I))


def _measured_rear_orientation(shot, runtime):
    """Require actual visible geometry across the shot, including before travel."""
    projection = runtime.get('screenComposition') or {}
    if projection.get('source') != 'evaluated_blender_geometry':
        return False
    actor, = shot['camera']['focus']
    samples = [(row['time'], item) for row in projection.get('samples', ())
               if shot['start'] <= row['time'] < shot['end'] for item in row['subjects']
               if item['id'] == actor]
    if len(samples) < 3 or samples[-1][0] - samples[0][0] < (shot['end'] - shot['start']) * .7:
        return False
    return all(item.get('rendered') and item.get('intersectsFrame')
               and isinstance(item.get('bodyAngle'), (int, float))
               and 145 <= item['bodyAngle'] <= 180 for _, item in samples)


def _macro_gaze_detail(job, issue, shot, runtime, section, common):
    if not (shot['camera'].get('directionPolicy') or {}).get('propDetail'):
        return None
    if issue is not None:
        if issue.get('path') != 'renderedVideo.motion':
            return None
        text = re.split(r'수행되(?:었으)?나|확인되(?:었으)?나|구현되(?:었으)?나|\bbut\b',
                        issue.get('message') or '', maxsplit=1)[-1]
        if (not re.search(r'시선|바라보|응시|고개.{0,12}돌리|\bgaze\b|head turn', text, re.I)
                or not re.search(r'잘\s*보이지|명확.{0,14}(?:않|없)|불분명|시각적으로.{0,16}어렵|'
                                 r'\b(?:hard to see|not clearly visible|not visually clear)\b', text, re.I)
                or _OTHER_CAMERA_FAILURE.search(text) or _PROP_FAILURE.search(text)
                or _OTHER_ACTION.search(text) or _GAIT_FAILURE.search(text)
                or re.search(r'아예|누락|반대|다른\s*(?:방향|대상)|돌리지\s*않|바라보지\s*않|'
                             r'\b(?:missing|wrong|never turns|opposite)\b', text, re.I)):
            return None
    prop = shot['camera']['focus']
    if len(prop) != 1 or not _measured_prop_macro(shot, runtime, prop[0]):
        return None
    checks = ((job.get('runtimeValidation') or {}).get('requiredMeasurements') or {}).get('checks', ())
    candidates = [row for row in checks if row.get('kind') == 'source_measurement'
                  and row.get('predicate') == 'gaze' and row.get('status') == 'matched'
                  and row.get('measuredSamples', 0) > 0 and row.get('subject') and row.get('target')
                  and row.get('sourceQuote') and row['sourceQuote'] in section
                  and isinstance(row.get('start'), (int, float)) and isinstance(row.get('end'), (int, float))
                  and shot['start'] <= row['start'] < row['end'] <= shot['end']]
    if len(candidates) != 1:
        return None
    gaze, = candidates
    if issue is None:
        visibility = [obj['headVisible'] for frame in runtime['screenComposition']['samples']
                      if gaze['start'] <= frame['time'] < gaze['end'] for obj in frame['subjects']
                      if obj.get('id') == gaze['subject'] and type(obj.get('headVisible')) is bool]
        if len(visibility) < 2 or any(visibility):
            return None
    return {**common, 'kind': 'action', 'reason': 'measured_macro_gaze_visibility',
            'time': [gaze['start'], gaze['end']], 'subjects': [gaze['subject']], 'target': gaze['target'],
            'detail': gaze['sourceQuote'],
            'implementation': 'Preserve the prop macro, focus and timing. Render the measured head turn toward the '
                              'specified target naturally where the performer is visible.'}


def _measured_detail(job, issue, shot, runtime, section, common):
    if gaze := _macro_gaze_detail(job, issue, shot, runtime, section, common):
        return gaze, None
    text = issue.get('message') or ''
    focus = shot['camera']['focus']
    if len(focus) != 1 or _OTHER_CAMERA_FAILURE.search(text) or _PROP_FAILURE.search(text):
        return None, issue
    subject, = focus
    if (issue.get('path') in ('renderedVideo.camera', 'renderedVideo.props')
            and _MACRO_DETAIL.search(text) and (shot['camera'].get('directionPolicy') or {}).get('propDetail')):
        prop = next((obj for obj in job['sceneDesign']['subjects']
                     if obj['id'] == subject and obj['kind'] == 'prop'), None)
        directives = [line.strip() for line in re.split(r'[.!?。\n]', mask_dialogue(section))
                      if prop and _MACRO_DETAIL.search(line) and _mentions_entity(line, prop)]
        if directives and _measured_prop_macro(shot, runtime, subject):
            return {**common, 'kind': 'camera', 'reason': 'measured_macro_surface_detail',
                    'target': subject, 'detail': ' '.join(directives),
                    'implementation': 'Preserve the measured macro framing and render the requested surface detail.'}, None
    # An acknowledged action before a contrast is evidence context, not
    # a reported gait failure. Keep any negative motion clause unresolved.
    finding = re.split(r'수행되(?:었으)?나|확인되(?:었으)?나|구현되(?:었으)?나|\bbut\b', text, maxsplit=1)[-1]
    if (issue.get('path') == 'renderedVideo.motion' and shot['camera']['framing'] == 'full'
            and _FACE_DETAIL.search(finding) and not _OTHER_ACTION.search(finding)
            and not re.search(r'목례|자세|숙이|몸통|고개|손|발걸음|시선|바라보|카메라|'
                              r'\b(?:bow|posture|torso|head|hand|gaze|camera)\b', finding, re.I)
            and not _GAIT_FAILURE.search(finding) and _framing_verified(shot, runtime)
            and any(obj['id'] == subject and obj['kind'] == 'human' for obj in job['sceneDesign']['subjects'])):
        clauses = [line.strip() for line in re.split(r'[.!?。\n]', mask_dialogue(section)) if _FACE_DETAIL.search(line)]
        if clauses:
            return {**common, 'kind': 'action', 'reason': 'measured_full_shot_expression_detail',
                    'subjects': [subject], 'detail': ' '.join(clauses),
                    'implementation': 'Render the requested facial expression while preserving the measured full shot, '
                                      'body motion and timing.'}, None
    if (issue.get('path') == 'renderedVideo.motion' and _FACE_DETAIL.search(finding)
            and not _GAIT_FAILURE.search(finding) and _measured_rear_walk(shot, runtime, job, subject)):
        clauses = [line.strip() for line in re.split(r'[.!?。\n]', mask_dialogue(section))
                   if _FACE_DETAIL.search(line)]
        if not clauses:
            return None, issue
        residual = None
        if mixed := _OTHER_ACTION.search(finding):
            if bool(_FACE_DETAIL.search(mixed[1])) == bool(_FACE_DETAIL.search(mixed[2])):
                return None, issue
            other = mixed[2] if _FACE_DETAIL.search(mixed[1]) else mixed[1].strip() + ' 동작을 확인하지 못했습니다.'
            residual = {**issue, 'message': other}
        return {**common, 'kind': 'action', 'reason': 'measured_rear_tracking_expression_detail',
                'subjects': [subject], 'detail': ' '.join(clauses),
                'implementation': 'Preserve the measured walk, rear tracking and timing. Render the requested expression when visible.'}, residual
    return None, issue


def _cast_review_evidence(job, design, runtime, issue):
    if issue.get('path') != 'renderedVideo.cast':
        return issue
    compiled = {row['id'] for row in design.get('subjects', ()) if row['kind'] == 'human'}
    registry = (job.get('objectRegistry') or {}).get('objects', ())
    required = {row['id'] for row in registry if row['kind'] == 'human' and row['required']}
    if not required or not compiled:
        return issue
    shots = design.get('scenes', ())
    visible = {}
    for frame in runtime.get('screenComposition', {}).get('samples', ()):
        index = frame.get('shot')
        if type(index) is not int or not 0 <= index < len(shots):
            continue
        card = shots[index].get('sourceCard', index)
        heads = visible.setdefault(card, set())
        heads.update(row['id'] for row in frame.get('subjects', ())
                     if row['id'] in required and row.get('intersectsFrame') is True
                     and row.get('headVisible') is True and row.get('rendered') is True)
    return {**issue, 'castEvidence': {
        'registeredRequired': len(required), 'compiledRequired': len(compiled & required),
        'missingFromExecution': sorted(required - compiled),
        'visibleHeadIdsBySourceCard': {card: sorted(ids) for card, ids in sorted(visible.items())},
    }}


def classify_visual_details(job, issues):
    design = job.get('sceneDesign') or {}
    source = job.get('request') or job.get('scenePrompt') or ''
    cards = source_scene_sections(source)
    runtime = (job.get('serverSceneCorrection') or {}).get('runtime') or {}
    remaining, delegated = [], []
    touch_details = {}
    shots = design.get('scenes', ())
    for shot in shots:
        card = shot.get('sourceCard')
        if type(card) is not int or not 0 <= card < len(cards):
            continue
        policy = shot['camera'].get('directionPolicy') or {}
        section = cards[card]['text']
        common = {'stage': 'final', 'purpose': 'structure', 'completionTarget': 'final_video_model',
                  'sourceCards': [card], 'time': [shot['start'], shot['end']], 'validationStatus': 'unverified'}
        if touch := _measured_touch_detail(job, shot, runtime, section, common):
            touch_details[(shot['start'], shot['end'])] = touch
            if touch not in delegated:
                delegated.append(touch)
        # Retain source-directed finishing details even when a visual reviewer
        # omits them or combines them with a real mismatch in another shot.
        prompt = None
        if policy.get('propDetail'):
            prompt = {'path': 'renderedVideo.camera', 'message': 'Macro surface texture'}
        elif policy.get('followHeading') and _FACE_DETAIL.search(mask_dialogue(section)):
            prompt = {'path': 'renderedVideo.motion', 'message': 'Facial expression'}
        if prompt:
            detail, _ = _measured_detail(job, prompt, shot, runtime, section, common)
            if detail and detail not in delegated:
                delegated.append(detail)
            if policy.get('propDetail') and (gaze := _macro_gaze_detail(job, None, shot, runtime, section, common)):
                delegated.append(gaze)
    from ..scene.scene_execution_audit import measured_rear_pullbacks

    matched_pullbacks = {row['shot'] for row in measured_rear_pullbacks(design, runtime)
                         if row['status'] == 'matched'}
    for issue, shot in _windows(_split_scene_findings(issues, shots), shots):
        issue = _cast_review_evidence(job, design, runtime, issue)
        text = issue.get('message') or ''
        times = issue.get('times') or ()
        if shot is None and issue.get('path') in ('renderedVideo.camera', 'renderedVideo.motion') and len(times) == 1:
            shot = next((candidate for candidate in shots if candidate['start'] <= times[0] < candidate['end']), None)
        if shot is None and issue.get('path') == 'renderedVideo.motion' and len(times) == 2:
            candidates = [candidate for candidate in shots
                          if candidate['start'] - 1/24 <= times[0] < candidate['end'] - 1/24
                          and candidate['start'] + 1/24 < times[1] <= candidate['end'] + 1/24]
            if len(candidates) == 1:
                shot = candidates[0]
        if (issue.get('path') == 'renderedVideo.camera' and times
                and re.search(r'머리|발|다리|\b(?:head|feet|foot|legs?)\b', text, re.I)
                and re.search(r'잘려|잘렸|잘라|보이지 않|\b(?:cropp\w*|cut off|not visible)\b', text, re.I)
                and not re.search(r'이동|흔들|가려|카메라 전환|\b(?:moving|shake|occlud\w*)\b', text, re.I)
                and (runtime.get('cameraQuality') or {}).get('status') == 'matched'):
            first, last = min(times), max(times)
            scoped = [row for row in shots if row['start'] <= last and row['end'] > first]
            samples = [frame for frame in (runtime.get('screenComposition') or {}).get('samples', ())
                       if first - 1/24 - 1e-4 <= frame['time'] <= last + 1/24 + 1e-4]
            if (scoped and samples
                    and all(row['camera']['framing'] == 'full' and row['camera']['movement'] == 'locked'
                            and (row['camera'].get('directionPolicy') or {}).get('lockPosition') for row in scoped)
                    and all(any(abs(frame['time'] - time) <= 1/24 + 1e-4 for frame in samples) for time in times)
                    and all(set(row['camera']['focus']) <= {item['id'] for item in frame.get('subjects', ())
                        if item.get('rendered') and item.get('inFront')
                        and isinstance(item.get('bbox'), list) and len(item['bbox']) == 4
                        and all(.005 <= n <= .995 for n in item['bbox'])}
                        for row in scoped for frame in samples if row['start'] <= frame['time'] < row['end'])):
                continue
        card = shot.get('sourceCard') if shot else None
        if type(card) is not int or not 0 <= card < len(cards):
            remaining.append(issue)
            continue
        section = cards[card]['text']
        common = {'stage': 'final', 'purpose': 'structure', 'completionTarget': 'final_video_model',
                  'sourceCards': [card], 'time': [shot['start'], shot['end']], 'validationStatus': 'unverified'}
        if (issue.get('path') == 'renderedVideo.motion'
                and re.search(r'목례|\bbow\b', text, re.I)
                and re.search(r'나타나지|계속 서 있|\b(?:absent|no bow|never bows?)\b', text, re.I)
                and not re.search(r'과장|각도|너무|다른 동작|\b(?:too|angle|exaggerated)\b', text, re.I)):
            checks = ((job.get('intentQuality') or {}).get('measurementAudit') or {}).get('checks', ())
            scoped = [track for track in design.get('tracks', ()) if track['action'] == 'bow'
                      and track['subject'] in shot['camera']['focus'] and track['start'] < shot['end']
                      and track['end'] > shot['start']]
            if scoped and all(any(check.get('kind') == 'bow_pose_execution' and check.get('status') == 'matched'
                                  and check.get('subject') == track['subject']
                                  and check.get('sourceBeat') == track.get('sourceBeat')
                                  for check in checks) for track in scoped):
                continue
        jump_quality = (bool(re.search(r'높이|역동성|\b(?:height|dynamic)\w*\b', text, re.I))
                        and bool(re.search(r'부족|미흡|\b(?:insufficient|weak|lacks?)\b', text, re.I)))
        if (issue.get('path') == 'renderedVideo.motion' and _JUMP.search(section)
                and (_JUMP.search(text) or _JUMP_LANDING.search(text)) and (_JUMP_MISSING.search(text) or jump_quality)
                and not (_GAIT_FAILURE.search(text) or _OTHER_CAMERA_FAILURE.search(text)
                         or _PROP_FAILURE.search(text) or _FACE_DETAIL.search(text))
                and not re.search(r'회전|돌아|구르|손|카메라|타이밍|낮|짧|느리|\b(?:turn\w*|camera|timing|slow|low|short)\b', text, re.I)
                and not (jump_quality and re.search(r'\d+(?:\.\d+)?\s*(?:cm|센티미터|m|미터)\b', section, re.I))
                and _jump_visually_verified(design, shot, runtime, quality=jump_quality)):
            continue
        if ((shot['start'], shot['end']) in touch_details
                and issue.get('path') in ('renderedVideo.camera', 'renderedVideo.motion', 'renderedVideo.props')
                and re.search(r'손(?:가락|의|동작|짓)|\b(?:hand motion|hand movement|finger)\b', text, re.I)
                and re.search(r'강조|디테일|세부|선명|명확|\b(?:detail|emphasis|clearly)\b', text, re.I)
                and not (_OTHER_CAMERA_FAILURE.search(text) or _PROP_FAILURE.search(text)
                         or _GAIT_FAILURE.search(text) or _FACE_DETAIL.search(text))
                and not re.search(r'잘리|너무\s*넓|미디엄|카메라.{0,12}(?:고정|흔들)|'
                                  r'동작.{0,12}(?:누락|없)|\b(?:clipp\w*|medium shot|missing motion)\b', text, re.I)):
            continue
        if (issue.get('path') in ('renderedVideo.staging', 'renderedVideo.camera')
                and _MACRO_DETAIL.search(text) and re.search(r'전환|cut|transition', text, re.I)
                and re.search(r'매끄럽지|맥락.{0,8}부족|abrupt|context', text, re.I)
                and not re.search(r'누락|가려|잘못|다른|반대|missing|occlu|wrong', text, re.I)
                and _measured_macro_cut(shot, runtime, section)):
            continue
        if (issue.get('path') == 'renderedVideo.camera' and shots.index(shot) in matched_pullbacks
                and len(shot['camera']['focus']) == 1 and _reported_front_locked_camera(text)
                and _measured_rear_orientation(shot, runtime)
                and _measured_centered_rear_track(shot, runtime, job)):
            continue
        if (issue.get('path') == 'renderedVideo.camera' and shots.index(shot) in matched_pullbacks
                and len(shot['camera']['focus']) == 1
                and re.search(r'추적|따라|중심|구도.{0,8}불안정|tracking|center|unstable', text, re.I)
                and not re.search(r'정면|측면|가려|프레임.{0,6}밖|걷지|다른|잘못|wrong|occlu|off.?screen', text, re.I)
                and _measured_centered_rear_track(shot, runtime, job)):
            continue
        if (issue.get('path') == 'renderedVideo.camera' and shots.index(shot) in matched_pullbacks
                and re.search(r'멀어|후퇴|이동 거리|pull.?back|dolly.?out|retreat', text, re.I)
                and re.search(r'부족|짧|미흡|insufficient|too short', text, re.I)
                and not _OTHER_CAMERA_FAILURE.search(text)
                and not re.search(r'정면|측면|끊기|잘못|front view|wrong|jerky|cut away', text, re.I)):
            continue
        detail, residual = _measured_detail(job, issue, shot, runtime, section, common)
        if detail:
            if detail not in delegated:
                delegated.append(detail)
            if residual:
                remaining.append(residual)
            continue
        if not _framing_verified(shot, runtime):
            remaining.append(issue)
            continue
        directives = _camera_source_lines(section)
        if not any(_source_camera_framing(line, inferred_two_shot=True) == shot['camera']['framing']
                   for line in directives):
            remaining.append(issue)
            continue
        if (issue.get('path') == 'renderedVideo.props' and not _PROP_FAILURE.search(text)
                and _PRESENTATION.search(text) and _PROP_DETAIL.search(text)
                and (hold := _prop_detail(shot, text, job, runtime))):
            record = {**common, 'kind': 'action', 'reason': 'measured_presentation_detail',
                      'subjects': [hold['owner']], 'target': hold['prop'], 'detail': hold['sourceQuote'],
                      'implementation': 'Make the requested pickup and presentation visibly readable. Preserve the '
                                        'measured two-shot and timing, and render natural grip and prop detail.'}
        elif (issue.get('path') == 'renderedVideo.camera' and _FACE_DETAIL.search(text)
              and not _OTHER_CAMERA_FAILURE.search(text) and shot['camera']['framing'] == 'close'):
            clauses = [line.strip() for line in re.split(r'[.!?。\n]', mask_dialogue(section))
                       if _FACE_DETAIL.search(line)]
            if not clauses:
                remaining.append(issue)
                continue
            record = {**common, 'kind': 'action', 'reason': 'measured_closeup_expression_detail',
                      'subjects': shot['camera']['focus'], 'detail': '. '.join(clauses),
                      'implementation': 'Render the requested facial performance within the measured close-up. '
                                        'Preserve the named focus, framing and shot timing.'}
        elif (issue.get('path') == 'renderedVideo.motion' and _FACE_DETAIL.search(text)
              and shot['camera']['framing'] == 'close' and not _OTHER_CAMERA_FAILURE.search(text)
              and _HEAD_BACK.search(section)):
            actor, = shot['camera']['focus']
            pitches = [obj['state']['headPitch'] for frame in runtime['screenComposition']['samples']
                       if shot['start'] <= frame['time'] < shot['end'] for obj in frame['subjects']
                       if obj['id'] == actor and obj.get('rendered') and obj.get('intersectsFrame')
                       and obj.get('state', {}).get('headMotion') == 'head_up'
                       and isinstance(obj['state'].get('headPitch'), (int, float))]
            if len(pitches) < 2 or pitches[-1] - pitches[0] < 10:
                remaining.append(issue)
                continue
            clauses = [line.strip() for line in re.split(r'[.!?。\n]', mask_dialogue(section))
                       if _FACE_DETAIL.search(line) or _HEAD_BACK.search(line)]
            record = {**common, 'kind': 'action', 'reason': 'measured_closeup_expression_detail',
                      'subjects': [actor], 'detail': '. '.join(clauses),
                      'implementation': 'Preserve the measured backward head tilt and close-up. Render the '
                                        'requested expression and accompanying reactions as visible in frame.'}
        else:
            remaining.append(issue)
            continue
        if record not in delegated:
            delegated.append(record)
    return remaining, delegated
