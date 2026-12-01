"""Source-backed authoring defaults and bounded execution coverage, without AI calls."""
from copy import deepcopy
import math
import re


def source_quote_match(quote, request):
    """Accept line-ending/escaped-newline variants, never changed words."""
    if not isinstance(quote, str) or not quote.strip() or not isinstance(request, str):
        return None
    if quote in request:
        return 'exact'
    normalized = quote.replace('\\r\\n', '\n').replace('\\n', '\n').replace('\r\n', '\n').replace('\r', '\n')
    source = request.replace('\r\n', '\n').replace('\r', '\n')
    return 'newline_normalized' if normalized in source else None


def request_sources(request, history):
    return '\n'.join([str(request or '')] + [i['content'] for i in history
        if isinstance(i, dict) and i.get('role') == 'user' and isinstance(i.get('content'), str)])


def _rows(value):
    return value if isinstance(value, list) else []


def _camera_orbit_quote(request):
    # Require camera context in the same sentence; circular actor motion is not
    # evidence for a camera orbit. Preserve the model's path, not guessed angles.
    for sentence in re.split(r'[.!?\n]', str(request or '')):
        if (re.search(r'카메라|camera', sentence, re.I)
                and re.search(r'원형|공전|주위를?\s*(?:돌|회전)|orbit|circular', sentence, re.I)
                and not re.search(r'금지|하지\s*(?:않|말)|no\s+orbit|do\s+not', sentence, re.I)):
            return sentence.strip()
    return None


def _faces_camera(text):
    if re.search(r'(?:do\s+not|don.t|never)\s+(?:face|look)|(?:바라보|응시)지\s*(?:않|말)', str(text or ''), re.I):
        return False
    return bool(re.search(r'(?:카메라|렌즈)(?:를|을)?\s*(?:정면으로\s*)?(?:바라|응시|향해\s*(?:몸을\s*)?(?:돌|서))|'
                          r'fac(?:e|es|ing)\s+(?:the\s+)?camera|look\w*\s+(?:at|toward)\s+(?:the\s+)?camera',
                          str(text or ''), re.I))


def fixed_front_wide(request):
    for sentence in re.split(r'[.!?\n]',str(request or '')):
        if (re.search(r'시작|opening|start|begin',sentence,re.I) and
                not re.search(r'유지|전체|내내|throughout|entire|remain|maintain',sentence,re.I)):continue
        if (re.search(r'카메라|camera|shot',sentence,re.I) and re.search(r'고정|fixed|locked|static',sentence,re.I)
                and re.search(r'정면|front',sentence,re.I) and re.search(r'전신|와이드|wide|full',sentence,re.I)
                and not re.search(r'고정하지|not\s+fixed',sentence,re.I)):return True
    return False


def _faces_partner(text):
    text = str(text or '')
    if re.search(r'마주\s*보지\s*(?:않|말)|(?:do\s+not|never)\s+face\s+each\s+other', text, re.I):
        return False
    return bool(re.search(r'마주\s*(?:보|본|봐)|서로.{0,20}(?:바라|응시)|'
                          r'fac(?:e|es|ing)\s+(?:each\s+other|one\s+another)|'
                          r'look\w*\s+at\s+each\s+other', text, re.I))


def _bind_partner_facing(result, request, changes):
    humans = {s['id'] for s in _rows(result.get('subjects'))
              if isinstance(s,dict) and s.get('kind') == 'human' and isinstance(s.get('id'),str)}
    active = {}
    # An initial source relationship must survive paraphrased beat descriptions.
    opening=re.sub(r'^\s*추가 요청사항\s*:\s*','',str(request or ''))
    opening=re.split(r'(?<!\d)[.!?。]|\n',opening.strip(),maxsplit=1)[0]
    first=next((b for b in _rows(result.get('beats')) if isinstance(b,dict)),{})
    first_actions=[a for a in _rows(first.get('actions')) if isinstance(a,dict)]
    first_pair={a['subject'] for a in first_actions if a.get('subject') in humans and a.get('role') in ('performer','speaker')}
    first_pair.update(a['target'] for a in first_actions if a.get('target') in humans)
    if len(first_pair)==2 and _faces_partner(opening):
        a,b=sorted(first_pair);active={a:b,b:a}
    for index, beat in enumerate(_rows(result.get('beats'))):
        if not isinstance(beat,dict):
            continue
        actions = [a for a in _rows(beat.get('actions')) if isinstance(a,dict)]
        explicit={}
        for action in actions:
            actor=action.get('subject');target=action.get('faceTarget')
            if target not in humans or target==actor:target=None
            if action.get('action')=='turn' and action.get('target') in humans:target=action['target']
            if target:explicit[actor]=target
            else:action.pop('faceTarget',None)
        intent = beat.get('intent','')
        mutual = _faces_partner(request) and _faces_partner(intent)
        if mutual:
            pair = set()
            for requirement in _rows(result.get('requirements')):
                if (isinstance(requirement,dict) and index in _rows(requirement.get('beats'))
                        and source_quote_match(requirement.get('sourceQuote'),request)
                        and _faces_partner(requirement.get('sourceQuote'))):
                    pair.update(s for s in _rows(requirement.get('subjects')) if isinstance(s,str) and s in humans)
            if len(pair) != 2:
                pair = {a['subject'] for a in actions if a.get('subject') in humans and a.get('role') in ('performer','speaker')}
                pair.update(a['target'] for a in actions if isinstance(a.get('target'),str) and a['target'] in humans)
            if len(pair)!=2:
                pair={a['subject'] for a in actions if a.get('subject') in humans}
            if len(pair) == 2:
                a,b = sorted(pair)
                active.update({a:b,b:a})
            else:
                changes.append({'beat':index,'reason':'ambiguous_partner_facing','subjects':sorted(pair)})
        for action in actions:
            actor = action.get('subject')
            if not mutual and (action.get('action') == 'turn' or _faces_camera(intent)
                               or re.search(r'등을\s*돌|돌아서|turn\s+away|back.to.back',str(intent),re.I)):
                active.pop(actor,None)
            if actor in explicit:active[actor]=explicit[actor]
            if action.get('faceCamera'):active.pop(actor,None)
            if actor in active:
                action['faceTarget'] = active[actor]
                action.pop('faceCamera',None)
                changes.append({'beat':index,'subject':actor,'target':active[actor],
                                'reason':'partner_relative_facing','source':'user'})


def prepare_authored_direction(value, request):
    result, changes = deepcopy(value), []
    if not isinstance(result, dict):
        return result, changes
    from ai_video.video_higgsfield_jutsu.python_backend.contracts.requirement_ledger import (
        previs_requirement_source,
        requirement_scope,
    )
    request = previs_requirement_source(result, request)
    headings = {s['id']: s.get('yaw', 0) for s in _rows(result.get('subjects'))
                if isinstance(s, dict) and isinstance(s.get('id'), str)}
    for i, beat in enumerate(_rows(result.get('beats'))):
        if not isinstance(beat, dict):
            continue
        quote = beat.get('timingEvidence')
        seconds = beat.get('seconds')
        numbers = re.findall(r'(\d+(?:\.\d+)?)\s*(?:초|seconds?\b|secs?\b|s\b)', quote if isinstance(quote, str) else '', re.I)
        verified = bool(source_quote_match(quote, request)) and any(
            type(seconds) in (int, float) and math.isfinite(seconds) and math.isclose(float(n), seconds) for n in numbers)
        source_backed = bool(source_quote_match(quote, request))
        if beat.get('purpose') == 'wait' and not source_backed:
            beat['purpose'] = 'introduction'
            changes.append({'beat': i, 'reason': 'unverified_wait_removed', 'source': 'model'})
        if seconds is not None and not verified:
            beat['seconds'] = None
            changes.append({'beat': i, 'reason': 'unverified_timing_to_relative', 'before': seconds,
                            'source': 'model', 'after': None})
        camera = beat.get('camera')
        if isinstance(camera, dict):
            camera.setdefault('transition', 'continuous')
            actions = [a for a in _rows(beat.get('actions')) if isinstance(a, dict)]
            evidence = camera.get('directionEvidence')
            orbit_quote = _camera_orbit_quote(request) if camera.get('movement') == 'orbit' else None
            if orbit_quote and not source_quote_match(evidence, request):
                camera['directionEvidence'] = orbit_quote
                changes.append({'beat': i, 'reason': 'source_camera_movement', 'source': 'user', 'sourceQuote': orbit_quote})
            if not source_quote_match(camera.get('directionEvidence'), request):
                primary = next((a.get('subject') for a in actions if a.get('role') in ('speaker', 'performer') and isinstance(a.get('subject'), str)), None)
                yaw = headings.get(primary, 0)
                front = -yaw if type(yaw) in (int, float) and math.isfinite(yaw) else 0
                before = {k: camera.get(k) for k in ('azimuth', 'end_azimuth', 'movement')}
                camera.update(azimuth=front, end_azimuth=front)
                if camera.get('movement') == 'orbit':
                    camera['movement'] = 'locked'
                end_yaw = next((a.get('yaw') for a in actions if a.get('subject') == primary), yaw)
                if type(end_yaw) in (int, float) and type(yaw) in (int, float) and abs(end_yaw - yaw) > 1e-6:
                    changes.append({'beat': i, 'subject': primary, 'reason': 'front_start_only_for_turn', 'source': 'default'})
                if any(camera.get(k) != v for k, v in before.items()):
                    changes.append({'beat': i, 'reason': 'default_front_camera', 'source': 'default', 'before': before})
        turns = [a for a in _rows(beat.get('actions')) if isinstance(a, dict)
                 and a.get('action') == 'turn' and a.get('role') in ('performer', 'speaker')]
        for action in _rows(beat.get('actions')):
            if isinstance(action, dict) and isinstance(action.get('subject'), str):
                # A fixed world yaw cannot express facing a moving camera.
                # Only bind the named turn/performer, never every observer.
                authored_front=action.get('faceCamera') is True and (fixed_front_wide(request) or _faces_camera(request))
                if not authored_front:action.pop('faceCamera', None)
                if (_faces_camera(request) and _faces_camera(beat.get('intent'))
                        and action in turns and (len(turns) == 1 or action.get('target') == 'camera')):
                    action['faceCamera'] = True
                    changes.append({'beat': i, 'subject': action['subject'], 'reason': 'camera_relative_facing', 'source': 'user'})
                headings[action['subject']] = action.get('yaw', headings.get(action['subject'], 0))
    _bind_partner_facing(result, request, changes)
    if fixed_front_wide(request):
        for beat in _rows(result.get('beats')):
            camera=beat.get('camera')
            if isinstance(camera,dict):camera.update(azimuth=0,end_azimuth=0,movement='locked',framing='wide',scope='all',transition='continuous')
        changes.append({'reason':'source_global_fixed_front_wide','source':'user'})
    # Source-linked constraints take precedence over generated defaults. Conflicting
    # explicit constraints remain visible in the later report rather than disappearing.
    beats = _rows(result.get('beats'))
    for requirement in _rows(result.get('requirements')):
        if not isinstance(requirement, dict) or requirement.get('kind') != 'camera':
            continue
        if requirement_scope(requirement)[0] not in ('common', 'previs'):
            continue
        quote, value = requirement.get('sourceQuote'), requirement.get('value')
        if not source_quote_match(quote, request):
            continue
        key = 'transition' if value in ('cut', 'continuous') else 'framing' if value in ('wide', 'full', 'medium', 'close') else None
        if key is None:
            continue
        for index in _rows(requirement.get('beats')):
            if type(index) is not int or not 0 <= index < len(beats) or not isinstance(beats[index], dict):
                continue
            camera = beats[index].get('camera')
            if isinstance(camera, dict) and camera.get(key) != value:
                before = camera.get(key)
                camera[key] = value
                changes.append({'beat': index, 'reason': 'source_camera_constraint', 'source': 'user',
                                'sourceQuote': quote, 'field': key, 'before': before, 'after': value})
    return result, changes


def assess_intent(direction, design, runtime, request):
    """Coverage checks prove executable representation, never full text/video equivalence."""
    from ai_video.video_higgsfield_jutsu.python_backend.previs.planning.scene_direction import direction_candidate
    issues, requirements = [], []
    direction = direction if isinstance(direction, dict) else {}
    beats = _rows(direction.get('beats'))
    tracks, scenes = design.get('tracks', []), design.get('scenes', [])
    duration = max((s.get('end', 0) for s in scenes), default=0)
    expected = direction_candidate(direction, duration) if beats else {'tracks': [], 'scenes': []}
    measured_actions=(runtime.get('interactionDiagnostics') or {}).get('actionCoverage',{}).get('requirements',[])
    # Exact intervals disambiguate repeated gestures by the same actor.
    for track in expected['tracks']:
        if track.get('action') == 'idle':
            continue
        actor, motion = track.get('subject'), track.get('action')
        matching = [t for t in tracks if t.get('subject') == actor and t.get('action') == motion
                    and abs(t['start'] - track['start']) < 1e-6 and abs(t['end'] - track['end']) < 1e-6]
        aliases={'reach':('pickup','give','catch','place'), 'hold':('pickup','give','catch','lift'),
                 'walk':('approach','lift'), 'move':('approach','throw','place','lift')}
        for requirement in measured_actions:
            if requirement.get('status')!='matched':continue
            if requirement.get('kind') not in aliases.get(motion,(motion,)):continue
            if min(track['end'],requirement.get('end',0))<=max(track['start'],requirement.get('start',0)):continue
            participants=set(requirement.get('actors',[]));index=requirement.get('eventIndex')
            if isinstance(index,int) and 0<=index<len(design.get('interactionEvents',[])):
                participants.add(design['interactionEvents'][index].get('recipient'))
            linked=(actor in participants and track.get('target') in (None,requirement.get('object'))) or actor==requirement.get('object')
            if requirement.get('kind')=='handshake' and actor in participants and track.get('target') in participants:
                linked=True
            if linked:
                matching.append(track);break
        if not matching:
            issues.append({'kind': 'action_missing', 'subject': actor, 'action': motion,
                           'start': track['start'], 'end': track['end']})
            continue
        covered = sum(max(0, min(track['end'], s['end']) - max(track['start'], s['start']))
                      for s in scenes if actor in s.get('camera', {}).get('focus', []))
        if covered < track['end'] - track['start'] - 1 / 24:
            issues.append({'kind': 'action_off_camera', 'subject': actor,
                           'start': track['start'], 'end': track['end']})
    for i, shot in enumerate(expected['scenes']):
        actual = next((s for s in scenes if abs(s['start'] - shot['start']) < 1e-6
                       and abs(s['end'] - shot['end']) < 1e-6), None)
        for key in ('focus', 'framing', 'transition', 'movement', 'azimuth', 'end_azimuth', 'elevation'):
            default = 'continuous' if key == 'transition' else None
            actual_value=actual['camera'].get(key,default) if actual else None
            expected_value=shot['camera'].get(key,default)
            same=set(actual_value or [])==set(expected_value or []) if key=='focus' and actual is not None else actual_value==expected_value
            if actual is None or not same:
                issues.append({'kind': 'camera_instruction_changed', 'shot': i, 'field': key})
    actual_ids = {s['id'] for s in design.get('subjects', [])}
    for subject in _rows(direction.get('subjects')):
        if isinstance(subject, dict) and isinstance(subject.get('id'), str) and subject['id'] not in actual_ids:
            issues.append({'kind': 'subject_missing', 'subject': subject['id']})
    coverage_failed = bool(issues)
    for row in _rows(direction.get('requirements')):
        if not isinstance(row, dict):
            continue
        from ai_video.video_higgsfield_jutsu.python_backend.contracts.requirement_ledger import requirement_scope
        if requirement_scope(row)[0] == 'final':
            requirements.append({**row, 'status': 'not_applicable', 'representation': 'final_pipeline_only',
                                 'sourceQuoteMatch': source_quote_match(row.get('sourceQuote'), request)})
            continue
        quote, indices = row.get('sourceQuote'), row.get('beats', [])
        quote_match = source_quote_match(quote, request)
        valid = bool(quote_match)
        valid_links = isinstance(indices, list) and all(type(i) is int and 0 <= i < len(beats) for i in indices)
        subjects = row.get('subjects', [])
        subjects_valid = isinstance(subjects, list) and all(isinstance(v, str) for v in subjects)
        status = 'unknown'
        total_duration=re.search(r'(?:전체\s*영상\s*길이|total\s+(?:video\s+)?duration).*?(\d+(?:\.\d+)?)\s*(?:초|seconds?)',str(quote),re.I)
        if valid and total_duration and not indices and row.get('kind')=='action':
            requested=float(total_duration[1]);frames=(runtime.get('cameraQuality') or {}).get('frames')
            matched=abs(duration-requested)<1/24 and isinstance(frames,(int,float)) and abs(frames/24-requested)<1/24
            status='matched' if matched else 'unknown' if frames is None else 'mismatch'
            if status=='mismatch':issues.append({'kind':'duration_mismatch','id':row.get('id'),'requested':requested,'frames':frames})
            requirements.append({**row,'subjects':subjects,'status':status,'sourceQuoteMatch':quote_match,'representation':'global_duration'})
            continue
        if not subjects_valid:
            status = 'mismatch'
            subjects = []
            issues.append({'kind': 'invalid_requirement_subjects', 'id': row.get('id')})
        if row.get('kind') in ('camera', 'action') and not indices:
            status = 'mismatch'
            issues.append({'kind': 'requirement_not_represented', 'id': row.get('id')})
        if not valid or not valid_links:
            status = 'mismatch'
            issues.append({'kind': 'invalid_source_quote' if not valid else 'invalid_requirement_link', 'id': row.get('id')})
        if status != 'mismatch' and row.get('value') and valid_links and indices:
            value = row['value']
            windows = [s for s in expected['scenes'] if s.get('sourceBeat') in indices]
            selected = [s for s in scenes if any(abs(s['start'] - w['start']) < 1e-6 and abs(s['end'] - w['end']) < 1e-6 for w in windows)]
            key = 'framing' if value in ('close', 'medium', 'full', 'wide') else 'transition' if value in ('cut', 'continuous') else None
            if key:
                represented = bool(selected) and all(s['camera'].get(key, 'continuous' if key == 'transition' else None) == value for s in selected)
                represented = represented and all(any(subject in s['camera'].get('focus', []) for s in selected) for subject in subjects)
                if value == 'close' and len(subjects) == 1:
                    represented = represented and all(s['camera'].get('focus') == subjects for s in selected)
                if not represented:
                    status = 'mismatch'
                    issues.append({'kind': 'requirement_not_represented', 'id': row.get('id'), 'value': value, 'subjects': subjects})
                else:
                    # Only a measured camera can confirm camera requirements; other semantic claims stay unknown.
                    measured = runtime.get('cameraQuality') or {}
                    # A global quality flag alone is not per-requirement execution evidence.
                    status = 'unknown'
            elif row.get('kind') == 'action':
                represented = all(any(t['action'] == value and t['subject'] == subject for t in tracks
                                     if any(t['start'] < s['end'] and t['end'] > s['start'] for s in selected)) for subject in subjects)
                if not represented:
                    status = 'mismatch'
                    issues.append({'kind': 'requirement_not_represented', 'id': row.get('id'), 'value': value, 'subjects': subjects})
        requirements.append({**row, 'subjects': subjects, 'status': status, 'sourceQuoteMatch': quote_match,
                             'representation': 'linked' if valid_links and indices else 'unlinked'})
    measured = runtime.get('cameraQuality') or {}
    issues.extend(measured.get('issues', []))
    projection = runtime.get('projectionWarnings') or []
    if projection and not measured.get('issues'):
        issues.append({'kind': 'framing', 'frames': len(projection), 'details': projection})
    if not requirements:
        requirements.append({'id': 'request', 'status': 'unknown', 'reason': 'No source-linked requirements available'})
    return {'status': 'mismatch' if issues else 'unknown', 'issues': issues, 'requirements': requirements,
            'coverage': {'status': 'mismatch' if coverage_failed else ('matched' if expected['scenes'] else 'unknown')},
            'camera': measured or {'status': 'unknown'},
            'semanticStatus': 'unknown', 'reason': 'Geometry checks do not validate dialogue, appearance or setting semantics'}
