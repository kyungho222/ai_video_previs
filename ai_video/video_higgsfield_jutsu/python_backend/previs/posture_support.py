"""Check and repair only the affected authored posture and support references."""
from copy import deepcopy
import json
import math
import re

import httpx

from ..resources.scene_props import scene_environment_type, scene_prop_key
from ..scene.scene_contract import TEXT, VECTOR, array, obj
from ..scene.contract_validation import contract_issues
from ..scene.scene_intent import implicit_chair_evidence, source_scene_sections
from ..scene.scene_response_adapter import extract_scene_object
from ..scene.scene_state import support_graph_issues

SUPPORT_REPAIR_STAGE = '프리비즈 자세 지지 보정'
POSTURES = {'sitting': 'sit', 'floor_sitting': 'sit', 'lying_down': 'lie_down', 'prone': 'lie_prone',
            'kneeling': 'kneel', 'crouching': 'crouch', 'standing': 'stand_up'}
POSTURE_ACTIONS = frozenset((*POSTURES.values(), 'sit_up', 'lean'))
SINGLE_SEATS = frozenset(('chair', 'swivel_chair', 'driver_seat'))
SEATS = SINGLE_SEATS | {'bench', 'sofa', 'subway_seat', 'bed', 'exercise_bench', 'car'}
WORK_SURFACES = frozenset(('table', 'desk', 'counter', 'nightstand'))
def _valid_target(subjects, ident, target, action, floor_sitting):
    item = subjects.get(target) or {}
    if ident == target or item.get('kind') != 'prop':
        return False
    label = item.get('label') or ''
    key, environment = scene_prop_key(label), scene_environment_type(label)
    if floor_sitting:
        return environment in ('floor', 'road', 'terrain', 'stage')
    if action in ('sit', 'sit_up'):
        return key in SEATS or environment in ('floor', 'terrain', 'stage')
    if action == 'stand_up' and key in SEATS:
        return True
    if action == 'lean':
        return key in SEATS | WORK_SURFACES or environment == 'wall' or item.get('shape') == 'box'
    return (item.get('shape') == 'box' and key not in SINGLE_SEATS
            and (action in ('lie_down', 'lie_prone') or key not in WORK_SURFACES | {'sofa', 'subway_seat'}))


def _scene_source(source, cards, beat):
    card = beat.get('card')
    return cards[card]['text'] if type(card) is int and 0 <= card < len(cards) else source


def posture_support_issues(direction, source, *, measurements=None, frames=(), shots=(), grounding=()):
    subjects = {row['id']: row for row in direction.get('subjects', ())
                if isinstance(row, dict) and isinstance(row.get('id'), str)}
    beats = direction.get('beats') or []
    if not beats or any(not isinstance(beat, dict) for beat in beats):
        return []
    cards = source_scene_sections(source)
    links = [row for row in direction.get('relations', ())
             if isinstance(row, dict) and row.get('kind') == 'supported_by']
    for row in links:
        if not isinstance(row.get('subject'), str) or not isinstance(row.get('target'), str):
            return []
    graph = support_graph_issues(links)
    entries = {}
    initial = {}
    current_support = {}
    opening_source = _scene_source(source, cards, beats[0])
    standing_authored = re.search(r'서\s*있|기립|\b(?:stand(?:s|ing)?|stood|upright)\b', opening_source, re.I)
    for ident, item in subjects.items():
        state = item.get('initialState') or {}
        if item.get('kind') != 'human' or not isinstance(state, dict):
            continue
        posture = state.get('posture')
        targets = {row['target'] for row in links if row['subject'] == ident}
        if posture == 'sitting' and not targets:
            targets = {row['target'] for row in direction.get('relations', ()) if isinstance(row, dict)
                       and row.get('subject') == ident and row.get('kind') == 'seated_along'
                       and row.get('scope') in ('initial', 'entire')
                       and row.get('referenceFrame') in ('world', 'object', 'screen')
                       and isinstance(row.get('evidence'), str) and row['evidence'].strip()
                       and row['evidence'] in opening_source
                       and _valid_target(subjects, ident, row.get('target'), 'sit', False)}
        position = item.get('position')
        raised = isinstance(position, list) and len(position) == 3 and isinstance(position[2], (int, float)) and position[2] > .06
        if posture in POSTURES and (posture != 'standing' or targets or standing_authored and raised):
            initial[ident] = posture
            entries[(0, ident, -1)] = (POSTURES[posture], targets, posture == 'floor_sitting')
            if len(targets) == 1:
                current_support[ident] = next(iter(targets))
    prior_posture = {ident: POSTURES.get((row.get('initialState') or {}).get('posture'))
                     for ident, row in subjects.items() if isinstance(row.get('initialState') or {}, dict)}
    for index, beat in enumerate(beats):
        for slot, action in enumerate(beat.get('actions') or ()):
            if not isinstance(action, dict):
                continue
            ident, name = action.get('subject'), action.get('action')
            if not isinstance(ident, str) or not isinstance(name, str) or subjects.get(ident, {}).get('kind') != 'human':
                continue
            preceding = prior_posture.get(ident)
            if name in POSTURE_ACTIONS or name in ('bow', 'bend'):
                prior_posture[ident] = name
            if name in POSTURE_ACTIONS:
                target = action.get('target')
                if name == 'lean' and not target and not re.search(
                    r'기대(?:어|고|며|선|앉|다|있는)|\\blean\\w*\\s+against\\b',
                    _scene_source(source, cards, beat), re.I
                ):
                    continue
                same_initial = (index == 0 and POSTURES.get(initial.get(ident)) == name)
                if same_initial:
                    entry = entries[(0, ident, -1)]
                    if isinstance(target, str):
                        entry[1].add(target)
                    continue
                inherited = current_support.get(ident)
                if name == 'stand_up' and not target and not inherited and preceding in ('bow', 'bend', 'stand_up'):
                    position = subjects[ident].get('position') or ()
                    # An upright recovery on the ground has no furniture support reference.
                    if len(position) == 3 and isinstance(position[2], (int, float)) and abs(position[2]) <= .06:
                        continue
                leaving_seat = name == 'stand_up' and scene_prop_key(subjects.get(inherited, {})) in SEATS
                target = target if isinstance(target, str) else None if name == 'lean' else inherited
                entries[(index, ident, slot)] = (name, {target} if target else set(), False)
                if leaving_seat or name == 'stand_up' and scene_prop_key(subjects.get(target, {})) in SEATS:
                    current_support.pop(ident, None)
                elif target:
                    current_support[ident] = target
            elif name in ('walk', 'run', 'move', 'fly', 'fall', 'jump'):
                # Entire-scene platforms persist. A seat or opening-only relation can be left.
                inherited = current_support.get(ident)
                if not any(row['subject'] == ident and row['target'] == inherited and row.get('scope') == 'entire'
                           for row in links):
                    current_support.pop(ident, None)

    issues = []
    for (index, ident, slot), (action, targets, floor_sitting) in entries.items():
        beat = beats[index]
        scope = _scene_source(source, cards, beat)
        anchors = [row['target'] for row in direction.get('relations', ())
                   if isinstance(row, dict) and row.get('subject') == ident and row.get('kind') == 'seated_around'
                   and isinstance(row.get('target'), str) and row['target'] in subjects]
        if not anchors and slot == -1 and action == 'sit' and implicit_chair_evidence(scope):
            tables = [key for key, item in subjects.items() if scene_prop_key(item.get('label')) in WORK_SURFACES
                      and str(item.get('label') or '').strip() and item['label'].casefold() in scope.casefold()]
            if len(tables) == 1:
                anchors = tables
        target = next(iter(targets)) if len(targets) == 1 else None
        camera = beat.get('camera') or {}
        if not isinstance(camera, dict):
            continue
        anchor = anchors[0] if len(anchors) == 1 and index == 0 else None
        focus = camera.get('focus') or []
        # Only an opening view intended to establish a person at a work surface needs that surface on screen.
        anchor = anchor if slot == -1 and camera.get('framing') in ('medium', 'wide', 'full') \
            and (not focus or ident in focus) and not re.search(
                r'얼굴|상반신|단독|테이블[^.!?]{0,12}(?:제외|보이지)|\b(?:face|head|chest|waist)[ -]?(?:only|up)\b',
                str(camera.get('directionEvidence') or ''), re.I) else None
        grounded = any(row.get('reason') == 'unsupported_seated_root'
                       and row['subject'] == ident and row['sourceCard'] == beat.get('card') for row in grounding)
        if slot != -1 and action == 'sit' and (grounded or not targets):
            from ..scene.scene_intent import source_floor_seat_evidence
            if grounded or ident in source_floor_seat_evidence(scope, subjects.values()):
                if measurements is not None:
                    intervals = [shot for shot in shots if shot.get('sourceBeat') == index]
                    values = [row for frame in frames
                              if any(shot['start'] + .65 <= frame.get('time', -1) < shot['end'] for shot in intervals)
                              for row in frame.get('subjects', ()) if row.get('id') == ident
                              and row.get('postureContact') and row.get('worldPosition')
                              and (not grounded or (row.get('state') or {}).get('posture') == 'sit'
                                   and abs(row['worldPosition'][2]) <= .2)]
                    if not values or not any(
                            abs(row['postureContact'][2] - row['worldPosition'][2]) <= .12 for row in values):
                        issues.append({'beat': index, 'sourceCard': beat.get('card', 0), 'slot': slot,
                                       'subject': ident, 'action': action, 'target': None, 'floorSitting': True,
                                       'kind': 'posture_floor_contact_unverified' if not values else 'posture_support_contact_mismatch',
                                       'status': 'unverified' if not values else 'mismatch', 'source': scope})
                continue
        issue = {'beat': index, 'sourceCard': beat.get('card', 0), 'slot': slot, 'subject': ident,
                 'action': action, 'target': target, 'targets': sorted(targets),
                 'anchor': anchor, 'floorSitting': floor_sitting}
        entire_targets = {link['target'] for link in links if link['subject'] == ident and link.get('scope') == 'entire'}
        if slot == -1 and graph.get(ident):
            reason = graph[ident]
        elif slot != -1 and action != 'lean' and target and entire_targets - {target}:
            reason = 'posture_support_scope_conflict'
        elif len(targets) != 1:
            reason = 'posture_support_missing' if not targets else 'posture_support_conflict'
        elif not _valid_target(subjects, ident, target, action, floor_sitting):
            reason = 'posture_support_incompatible'
        elif action in ('sit', 'sit_up') and scene_prop_key(subjects[target].get('label')) in SINGLE_SEATS and any(
            other != ident and other_beat == index and other_action in ('sit', 'sit_up') and target in other_targets
            for (other_beat, other, _), (other_action, other_targets, _) in entries.items()):
            reason = 'posture_support_seat_occupied'
        elif anchor and anchor not in focus and not shots:
            reason = 'posture_support_opening_framing'
        else:
            reason = None
        measured = [row for row in measurements or () if row.get('subject') == ident and row.get('target') == target
                    and row.get('kind') == 'support_contact'
                    and (slot == -1 and row.get('time', 1) <= 1/24 or slot != -1 and any(
                        shot.get('sourceBeat') == index and shot['start'] <= row.get('time', -1) < shot['end']
                        for shot in shots))]
        status = 'mismatch'
        missing_contact = [row for row in measured if row.get('status') == 'missing']
        if reason is None and missing_contact:
            reason = 'posture_support_contact_mismatch'
            issue['measurements'] = missing_contact[:3]
        if reason is None and anchor and frames:
            first = min(frames, key=lambda frame: frame.get('time', float('inf')))
            opening = {row['id']: row for row in first.get('subjects', ())}
            if not all(opening.get(key, {}).get('intersectsFrame') is True for key in (ident, anchor)):
                reason = 'posture_support_opening_framing'
        if (not reason and measurements is not None and action != 'lean'
                and not any(row.get('status') == 'observed' for row in measured)):
            reason, status = 'posture_support_contact_unverified', 'unverified'
        if reason:
            issues.append({**issue, 'kind': reason, 'status': status, 'source': scope})
    return issues


def bind_source_seated_support(direction, issues, *, candidates=()):
    from ..scene.scene_execution_links import _mentions_entity

    rows, decisions = [], []
    subjects = direction.get('subjects',())
    used = {row['id'] for row in subjects}
    reserved = [ident for ident in candidates if ident not in used]
    for index,issue in enumerate(issues):
        missing = issue['kind'] == 'posture_support_missing'
        incompatible_initial = issue['kind'] == 'posture_support_incompatible' and issue['slot'] == -1
        if (not (missing or incompatible_initial) or issue['action'] not in ('sit','sit_up')
                or issue['floorSitting']):
            continue
        clauses = [match.strip() for match in re.split(r'[.!?\n]+',issue['source'])
                   if re.search(r'앉|착석|\b(?:sit\w*|sat|seated)\b',match,re.I)]
        seats = [(obj['id'],quote) for obj in subjects if obj.get('kind')=='prop'
                 and scene_prop_key(obj) in SEATS
                 for quote in clauses if _mentions_entity(quote,obj)]
        if incompatible_initial and sum(obj.get('kind') == 'human' for obj in subjects) > 1:
            from ..scene.scene_execution_links import _is_clause_subject

            actor = next(row for row in subjects if row['id'] == issue['subject'])
            seats = [(target, quote) for target, quote in seats if _is_clause_subject(quote, actor)]
        ids = {ident for ident, _ in seats}
        if len(ids) == 1:
            target, quote = seats[0]
            patch = {'issue': index, 'target': target, 'sourceQuote': quote}
        elif missing and not ids and issue['slot'] == -1 and reserved and (
                quote := next((clause for clause in clauses if implicit_chair_evidence(clause)), None)):
            actor = next((row for row in subjects if row['id'] == issue['subject']), None)
            if not actor or not isinstance(actor.get('position'), list):
                continue
            target = reserved.pop(0)
            patch = {'issue': index, 'target': target, 'sourceQuote': quote,
                     'newSupport': {'label': '의자', 'position': actor['position'][:]}}
        else:
            continue
        rows.append(patch)
        decisions.append({'beat':issue['beat'],'subject':issue['subject'],'target':target,'sourceQuote':quote})
    return (apply_posture_support_patch(direction,issues,rows,candidates) if rows else direction),decisions


async def repair_posture_support(request, job, direction, source, issues, emit, *, stage='design'):
    """One bounded request. Only listed posture IDs and their permitted opening focus can change."""
    attempts = job.setdefault('postureSupportRepairs', {})
    if stage in attempts or not issues:
        return None
    if stage == 'measured' and (previous := attempts.get('design')) and previous.get('status') == 'rejected':
        keys = ('beat', 'subject', 'slot', 'kind', 'target')
        rejected = {tuple(row.get(key) for key in keys) for row in previous.get('issues', ())}
        issues = [row for row in issues if tuple(row.get(key) for key in keys) not in rejected]
        if not issues:
            attempts[stage] = {'status': 'skipped', 'reason': 'same_rejected_design_findings'}
            emit('log', '[previs-support] 동일한 설계 보정 거부 대상 · AI 재호출 생략')
            return None
    report = attempts[stage] = {'status': 'requested', 'issues': deepcopy(issues)}
    model = job.get('initialDesignModel') or job.get('initialDesignRequestedModel') or job['chatModel']
    report['model'] = model
    inventory = {row['id']: row for row in direction['subjects']}
    candidates = [ident for ident in (job.get('objectRegistry') or {}).get('candidateIds', ()) if ident not in inventory]
    schema = obj({'repairs': array(obj({
        'issue': {'type': 'integer'}, 'target': {'type': ['string', 'null']},
        'newSupport': {'anyOf': [{'type': 'null'}, obj({'label': TEXT, 'position': VECTOR})]},
        'sourceQuote': TEXT, 'includeAnchor': {'type': 'boolean'},
        'cameraElevation': {'type': ['number', 'null'], 'minimum': -45, 'maximum': 89},
    }))})
    relevant = {ident for item in issues for ident in (*item.get('targets', ()), item['subject'], item.get('anchor')) if ident}
    payload = {
        'issues': [{'issue': index, **item, 'camera': {
                        key: direction['beats'][item['beat']]['camera'][key]
                        for key in ('focus','framing','movement','elevation','directionEvidence')
                        if key in direction['beats'][item['beat']]['camera']}}
                   for index, item in enumerate(issues)],
        'objects': [{key: item[key] for key in ('id', 'kind', 'label', 'position', 'size')
                     if key in item} for ident, item in inventory.items() if ident in relevant],
        'unusedCandidateIds': candidates,
    }
    body = {
        'model': model,
        'instructions': (
            'Repair only the listed posture support links. Use a registered physical support, or one unused '
            'candidate for a source-required chair or ground plane. Never use a work table as a seat. '
            'For an existing support, write its ID in target and set newSupport=null. '
            'Only when creating a support put a candidate ID in target and an object with label and position '
            'in newSupport. Never write an ID string in newSupport. '
            'A new support needs a verbatim sourceQuote in that card. A chair implied by sitting at a table '
            'supports only the listed person. Keep authored timing, gesture, dialogue and all unrelated shots. '
            'For an opening composition issue, include the supplied anchor in that camera focus. '
            'If the anchor is already a focus and a measured issue persists, adjust cameraElevation '
            'only when the user did not specify a camera angle; retain the shot scale and movement. '
            'For a measured contact mismatch choose a physically valid support. Return no row if uncertain.'),
        'input': [{'role': 'user', 'content': json.dumps(payload, ensure_ascii=False)}],
        'text': {'format': {'type': 'json_schema', 'name': 'previs_posture_support_repair',
                            'strict': True, 'schema': schema}},
    }
    emit('log', f'[previs-support] 구간 보정 요청 · {stage} · {len(issues)}건 · 모델 {model}')
    try:
        response = await request('responses', body, stage_label=SUPPORT_REPAIR_STAGE)
        report['response'] = {key:response[key] for key in ('id','model','status','output_text','output') if key in response}
        proposal = extract_scene_object(response)
        if problems := contract_issues(proposal, schema):
            first = problems[0]
            raise ValueError(f"posture repair schema mismatch: {first['path']} · {first['message']}")
        report['edits'] = proposal.get('repairs')
        amended = apply_posture_support_patch(direction, issues, proposal.get('repairs') or (), candidates)
        if amended == direction:
            raise ValueError('no valid posture support changes')
        before = {(row['beat'], row['subject'], row['slot'], row['kind']) for row in issues}
        remaining = posture_support_issues(amended, source)
        if any((row['beat'], row['subject'], row['slot'], row['kind']) not in before for row in remaining):
            raise ValueError('posture support repair introduced a new conflict')
        if stage == 'design' and len(remaining) >= len(issues):
            raise ValueError('posture support repair did not resolve a reported issue')
    except (ValueError, TypeError, KeyError, AttributeError, RuntimeError, OSError, httpx.HTTPError) as error:
        report.update(status='rejected', error=str(error))
        emit('log', f'[previs-support] 구간 보정 미채택 · {error}')
        return None
    report.update(status='proposed', remaining=remaining)
    return amended


def apply_posture_support_patch(direction, issues, rows, candidates):
    amended = deepcopy(direction)
    objects = {row['id']: row for row in amended['subjects']}
    seen = set()
    for row in rows:
        index = row.get('issue')
        if type(index) is not int or not 0 <= index < len(issues) or index in seen:
            raise ValueError('posture repair targeted an unrequested slot')
        seen.add(index)
        issue = issues[index]
        beat = amended['beats'][issue['beat']]
        ident, action, slot = (issue[key] for key in ('subject', 'action', 'slot'))
        target, quote = row.get('target'), row.get('sourceQuote')
        if row.get('includeAnchor') and issue['anchor']:
            camera = beat['camera']
            camera['focus'] = list(dict.fromkeys([*(camera.get('focus') or [ident]), issue['anchor']]))
            elevation = row.get('cameraElevation')
            if (issue['kind'] == 'posture_support_opening_framing'
                    and type(elevation) in (int, float) and -45 <= elevation <= 89
                    and not re.search(r'앵글|각도|\bangle\b', str(camera.get('directionEvidence') or ''), re.I)):
                camera['elevation'] = elevation
        if target is None:
            continue
        if not isinstance(quote, str) or not quote.strip() or quote not in issue['source']:
            raise ValueError('posture support lacks source evidence in the selected card')
        if (item := row.get('newSupport')) is not None:
            if not isinstance(item, dict):
                raise ValueError('newSupport must be an object or null; put a registered ID in target')
            label, position = item.get('label'), item.get('position')
            key, environment = scene_prop_key(label), scene_environment_type(label)
            if (target not in candidates or target in objects
                    or not isinstance(label, str) or not label.strip()
                    or not isinstance(position, list) or len(position) != 3
                    or any(type(value) not in (int, float) or not math.isfinite(value) or abs(value) > 50
                           for value in position)
                    or not (key == 'chair' and (implicit_chair_evidence(quote) or label.casefold() in quote.casefold())
                            or environment == 'floor' and slot == -1)):
                raise ValueError('posture repair proposed an unsupported new object')
            from ..layout.prop_layout import default_prop_spec
            size, color = default_prop_spec(key or 'floor')
            if environment == 'floor':
                size = [12, 12, .08]
                position = [*position[:2], -.08]
            obj_row = {'id': target, 'label': label, 'kind': 'prop', 'shape': 'box',
                       'size': size, 'color': color, 'position': position, 'yaw': 0}
            amended['subjects'].append(obj_row)
            objects[target] = obj_row
            if label.casefold() in quote.casefold():
                amended.setdefault('requirements', []).append({
                    'id': f'support-{target}', 'kind': 'setting', 'sourceQuote': quote,
                    'beats': [issue['beat']], 'subjects': [target],
                })
        if not _valid_target(objects, ident, target, action, issue['floorSitting']):
            raise ValueError('posture repair target is incompatible')
        if slot == -1:
            links = amended.setdefault('relations', [])
            previous = [link for link in links if link.get('subject') == ident and link.get('kind') == 'supported_by']
            if len(previous) != 1 or previous[0].get('target') != target:
                links[:] = [link for link in links if link not in previous]
                links.append({'subject': ident, 'target': target, 'kind': 'supported_by', 'scope': 'initial',
                              'referenceFrame': 'world', 'evidence': quote})
            for track in beat['actions']:
                if track.get('subject') == ident and track.get('action') == action:
                    track['target'] = target
        else:
            beat['actions'][slot]['target'] = target
            if issue['kind'] == 'posture_support_scope_conflict':
                for link in amended.get('relations', ()):
                    if (link.get('kind') == 'supported_by' and link.get('subject') == ident
                            and link.get('scope') == 'entire' and link.get('target') != target):
                        link['scope'] = 'initial'
    return amended
