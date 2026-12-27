"""Resolve detail-only visual findings against measured Blender execution."""
import math
import re

from ..scenario.sections import mask_dialogue
from ..scene.scene_execution_links import _mentions_entity
from ..scene.scene_intent import _camera_source_lines, _source_camera_framing, source_scene_sections

_FACE_DETAIL = re.compile(r'표정|미소|눈(?:을|을\s*감)|얼굴.{0,12}감정|\b(?:facial expression|microexpression|facial performance|expression|smile)\b', re.I)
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


def _framing_verified(shot, runtime):
    camera = shot['camera']
    focus = camera['focus']
    count = 1 if camera['framing'] == 'close' else 2 if camera['framing'] == 'medium' else 0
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
            if not (row.get('rendered') and row.get('headVisible') and box and
                    min(1, box[2])-max(0, box[0]) >= (.3 if count == 1 else .09)):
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


def classify_visual_details(job, issues):
    design = job.get('sceneDesign') or {}
    source = job.get('request') or job.get('scenePrompt') or ''
    cards = source_scene_sections(source)
    runtime = (job.get('serverSceneCorrection') or {}).get('runtime') or {}
    remaining, delegated = [], []
    for issue, shot in _windows(issues, design.get('scenes', ())):
        text = issue.get('message') or ''
        card = shot.get('sourceCard') if shot else None
        if (type(card) is not int or not 0 <= card < len(cards)
                or not _framing_verified(shot, runtime)):
            remaining.append(issue)
            continue
        section = cards[card]['text']
        directives = _camera_source_lines(section)
        if not any(_source_camera_framing(line, inferred_two_shot=True) == shot['camera']['framing']
                   for line in directives):
            remaining.append(issue)
            continue
        common = {'stage': 'final', 'purpose': 'structure', 'completionTarget': 'final_video_model',
                  'sourceCards': [card], 'time': [shot['start'], shot['end']], 'validationStatus': 'unverified'}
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
