"""Diagnostic evidence for required events across previs and video delivery."""
from copy import deepcopy
from hashlib import sha256
import re
import unicodedata

from ..scene.scene_execution_audit import (initial_direction_evidence, required_event_coverage,
                                           source_pass_by_requests, source_required_events)
from ..scene.scene_intent import source_scene_sections
from ..scene.scene_passage import _passage_clauses, passage_instruction
from ..scene.scene_execution_links import _mentions_entity


def _normalized(text):
    if not isinstance(text, str):
        return ''
    return re.sub(r'\s+', '', unicodedata.normalize('NFC', text or '')).casefold()


def _same_quote(left, right):
    return bool(left and right and _normalized(left) == _normalized(right))


def _source_identity(event):
    return (event['sourceCard'], event['subject'], event['action'],
            _normalized(event['sourceQuote']).rstrip('.!?。'))


def design_source_events(job, source, direction):
    # Older archives carry source event records inside designCoverage.
    stored = job.get('sourceRequiredEvents') or (job.get('designCoverage') or {}).get('requiredEvents')
    registry = (job.get('objectRegistry') or {}).get('objects') or direction.get('subjects', ())
    if not isinstance(registry, (list, tuple)):
        registry = ()
    registry = [row for row in registry if isinstance(row, dict) and 'id' in row]
    events = list(stored) if stored is not None else source_required_events(source, registry)
    human = [row for row in registry if row.get('kind') == 'human']
    extra = [dict(row, action='pass_by', acceptableActions=['walk', 'run', 'move'])
             for row in source_pass_by_requests(source, human)]
    sections = source_scene_sections(source) or [{'text': source}]
    from ..scene.scene_passage import passage_actor_candidates
    for card, section in enumerate(sections):
        for quote, direction in _passage_clauses(section['text']):
            actors = passage_actor_candidates(quote, human, direction)
            if len(actors) == 1 and _normalized(quote) in _normalized(section['text']):
                extra.append({'sourceCard': card, 'sourceQuote': quote, 'subject': actors[0]['id'],
                              'action': {'inward': 'enter', 'outward': 'exit', 'across': 'cross'}[direction],
                              'acceptableActions': ['walk', 'run', 'move'], 'passageDirection': direction})
    for card in initial_direction_evidence(source, sections, registry).get('sceneCues', ()):
        extra.extend({'sourceCard': card['card'], 'sourceQuote': cue['sourceQuote'],
                      'subject': cue['actor'], 'target': cue['target'], 'action': 'look',
                      'acceptableActions': ['look', 'turn']}
                     for cue in card['cues'] if cue['kind'] == 'gaze')
    for row in extra:
        identity = _source_identity(row)
        matching = next((event for event in events if _source_identity(event) == identity), None)
        if matching:
            additions = {key: row[key] for key in ('target', 'passageDirection') if key in row and key not in matching}
            if additions:
                events[events.index(matching)] = {**matching, **additions}
            continue
        digest = sha256(repr(identity).encode()).hexdigest()[:16]
        events.append({**row, 'eventId': f'source_{digest}'})
    return events


def _authored_direction(candidate):
    """Keep diagnostic matching safe even when the raw model candidate is malformed."""
    if not isinstance(candidate, dict):
        return {}
    def rows(value):
        return [row if isinstance(row, dict) else {} for row in value] if isinstance(value, list) else []

    return {**candidate,
            'beats': [{**beat, 'actions': rows(beat.get('actions'))} for beat in rows(candidate.get('beats'))],
            'requirements': rows(candidate.get('requirements'))}


def _declared_events(source, direction, source_events):
    """Keep literal, model-declared actions/conditions as supplemental evidence."""
    sections = source_scene_sections(source) or [{'text': source}]
    beats = direction.get('beats') or ()
    events = {}
    for req in direction.get('requirements') or ():
        kind, quote = req.get('kind'), req.get('sourceQuote')
        if kind not in ('action', 'measurement') or not _normalized(quote):
            continue
        declared_beats = req.get('beats')
        indices = [i for i in declared_beats if type(i) is int and 0 <= i < len(beats)] \
            if isinstance(declared_beats, list) else []
        cards = {beats[i].get('card', 0) for i in indices if type(beats[i].get('card', 0)) is int}
        matching = [i for i, card in enumerate(sections)
                    if _normalized(quote) in _normalized(card['text']) and (not cards or i in cards)]
        if len(matching) != 1:
            continue
        card = matching[0]
        ids = [ident for ident in req['subjects'] if isinstance(ident, str)] \
            if isinstance(req.get('subjects'), list) else []
        value = req.get('value') if isinstance(req.get('value'), str) else None
        if kind == 'action' and any(
                row['sourceCard'] == card and row.get('subject') in ids
                and _same_quote(row['sourceQuote'], quote) and value in row['acceptableActions']
                for row in source_events):
            continue
        digest = sha256(repr((kind, card, _normalized(quote), tuple(ids), value)).encode()).hexdigest()[:16]
        events[f'declared_{digest}'] = {
            'eventId': f'declared_{digest}', 'sourceCard': card, 'sourceQuote': quote,
            'action': value or kind, 'requirementKind': kind, 'subjects': ids,
            'designRequirementId': req.get('id'),
            'design': {'status': 'represented' if indices else 'unverified', 'beatIndices': indices,
                       'evidence': 'model_requirement'},
        }
    return list(events.values())


def record_design(job, source, direction=None):
    """Freeze the first available authored design. Runtime repairs cannot overwrite it."""
    trace = job.get('requiredEventTrace')
    if trace is None:
        trace = {'version': 1, 'sourceJobId': job.get('id'),
                 'sourceSha256': sha256(source.encode()).hexdigest(),
                 'coverage': 'recognized_source_events_and_literal_design_requirements', 'events': [],
                 'attempts': []}
        job['requiredEventTrace'] = trace
    elif trace.get('initialDesignRecorded'):
        return trace

    initial = direction if direction is not None else job.get('rawSceneDirection')
    authored = _authored_direction(initial)
    trace['events'] = []
    source_events = design_source_events(job, source, authored)
    explicit = {row['requirementId']: row for row in job.get('requiredActionTrace', ())}
    for event in required_event_coverage(source_events, authored, {}, source=source, prefer_event_ids=True):
        link = explicit.get(event['eventId'])
        design = {'status': ('represented' if link['design'] == 'present' else 'missing') if link else
                   event['design'] if initial is not None else 'unverified'}
        if link:
            design['actionIds'] = link['actionIds']
        if 'sourceBeat' in event:
            design['beatIndices'] = [event['sourceBeat']]
            design['evidence'] = 'action_and_source_card'
            if any(req.get('id') == event['eventId'] and isinstance(req.get('beats'), list)
                   and event['sourceBeat'] in req['beats'] and _same_quote(req.get('sourceQuote'), event['sourceQuote'])
                   for req in authored.get('requirements', ())):
                design['evidence'] = 'explicit_event_id'
        record = {key: event[key] for key in ('eventId', 'sourceCard', 'sourceQuote', 'subject', 'action',
                                              'target', 'acceptableActions', 'passageDirection', 'sideReference') if key in event}
        trace['events'].append({**record, 'origin': 'source', 'design': design})
    trace['events'].extend({**event, 'origin': 'model_declaration'}
                           for event in _declared_events(source, authored, source_events))
    trace['initialDesignRecorded'] = initial is not None or bool(explicit)
    return trace


def _first_gap(event):
    for stage in ('design', 'execution', 'measurement', 'submission'):
        status = event.get(stage, {}).get('status')
        if status in ('missing', 'mismatch'):
            return stage
    return None


def execution_revision(plan):
    from .space_prototype.pipeline import digest

    return digest({key: plan.get(key) for key in (
        'subjects', 'tracks', 'scenes', 'spatialContext', 'initialOwnership', 'executionLinks')})


def record_execution(job, source, plan, *, resume=False):
    trace = record_design(job, source)
    revision = execution_revision(plan)
    if resume and trace['attempts'] and trace['attempts'][-1].get('executionRevision') == revision:
        return trace
    # Spatial actions have explicit IDs. Declarative tracks have zero-based indices
    # into this exact execution revision, kept in diagnostics outside Blender code.
    events = [row for row in trace['events'] if row['origin'] == 'source']
    direction = _authored_direction(job.get('sceneDirection'))
    source_events = {row['eventId']: row for row in required_event_coverage(
        events, direction, plan, source=source, prefer_event_ids=True)}
    declared = {row['eventId']: row for row in _declared_events(source, direction, ())}
    tracks = plan.get('tracks', ())
    spatial_links = {row['requirementId']: row for row in job.get('requiredActionTrace', ())}
    shots = plan.get('scenes', ())
    attempt = {'number': len(trace['attempts']) + 1, 'executionRevision': revision, 'events': []}
    trace['attempts'].append(attempt)
    for event in trace['events']:
        card = event['sourceCard']
        candidates = []
        beats = []
        if explicit := spatial_links.get(event['eventId']):
            for link in explicit.get('executionTracks', ()):
                matches = [i for i, track in enumerate(tracks)
                           if track.get('sourceCard', 0) == card
                           and all(track.get(key) == link.get(key) for key in ('subject', 'action', 'target'))]
                exact = [i for i in matches if all(tracks[i][key] == link[key] for key in ('start', 'end'))]
                if len(exact) == 1:
                    candidates.extend(exact)
                elif len(matches) == 1:
                    candidates.extend(matches)
            candidates = sorted(set(candidates))
            status = 'represented' if candidates else 'missing'
        elif event['action'] == 'pass_by':
            # One travel track can satisfy both locomotion and passing the target.
            # Resolve the specific relation independently of generic track allocation.
            candidates = [i for i, track in enumerate(tracks)
                          if track.get('sourceCard', 0) == card
                          and track.get('subject') == event.get('subject')
                          and track.get('target') == event.get('target')
                          and track.get('action') in event.get('acceptableActions', ())
                          and (track.get('motion') or {}).get('mode') == 'pass_by']
            status = 'represented' if candidates else 'missing'
        elif event['eventId'] in source_events:
            mapped = source_events[event['eventId']]
            if 'trackIndex' in mapped:
                index = mapped['trackIndex']
                if event['action'] != 'pass_by' or (tracks[index].get('motion') or {}).get('mode') == 'pass_by':
                    candidates = [index]
            status = 'represented' if candidates and mapped.get('executionPossession') != 'missing' else 'missing'
        else:
            # A requirement-to-beat link alone does not prove that one of several
            # actions in the beat implements that requirement.
            current = declared.get(event['eventId'])
            beats = (current or event)['design'].get('beatIndices', ())
            subjects = event.get('subjects') or ()
            candidates = [i for i, track in enumerate(tracks)
                          if track.get('sourceCard', 0) == card and track.get('sourceBeat') in beats
                          and (not subjects or track.get('subject') in subjects)]
            exact = [i for i in candidates if tracks[i]['action'] == event['action']]
            if exact:
                candidates = exact
            status = 'represented' if exact else 'unverified'
        links = [{'trackIndex': i, **{key: tracks[i][key] for key in
                  ('sourceBeat', 'subject', 'target', 'action', 'start', 'end', 'passage')
                  if key in tracks[i]}} for i in candidates]
        windows = [[shot['start'], shot['end']] for shot in shots if shot.get('sourceCard', 0) == card]
        direction_evidence = {}
        if event['action'] == 'turn_body':
            head = re.split(r'쪽(?:으)?로|(?:을|를)?\s*향해|\btowards?\b', event['sourceQuote'], maxsplit=1)
            if len(head) > 1:
                phrase = head[0] if not re.search(r'\btowards?\b', event['sourceQuote'], re.I) else head[1]
                targets = [row['id'] for row in plan['subjects'] if row['id'] != event.get('subject')
                           and _mentions_entity(phrase, row)]
                if len(targets) == 1:
                    direction_evidence['sourceTarget'] = targets[0]
                    if links and not any(link.get('target') == targets[0] for link in links):
                        status = 'mismatch'
        if expected := event.get('passageDirection'):
            directions = {link['passage']['direction'] for link in links if link.get('passage')}
            direction_evidence = {'directionStatus': ('matched' if directions == {expected} else
                                                       'mismatch' if directions else 'unverified')}
            if directions and expected not in directions:
                status = 'mismatch'
        resolved = source_events.get(event['eventId'])
        resolved_status = (resolved.get('design', 'unverified') if resolved is not None else
                           (declared.get(event['eventId']) or {}).get('design', {}).get('status', 'unverified'))
        attempt['events'].append({'eventId': event['eventId'], 'status': status, 'tracks': links,
                                  'resolvedDesignStatus': resolved_status,
                                  'cardWindows': windows, 'requirementBeatIndices': list(beats),
                                  **direction_evidence})
    from collections import Counter

    initial = Counter(row['design']['status'] for row in trace['events'])
    corrected = Counter(row['resolvedDesignStatus'] for row in attempt['events'])
    submitted = Counter(row['status'] for row in attempt['events'])
    preservation = job.setdefault('sceneInformationPreservation', {})
    preservation['eventCoverage'] = {
        'recognized': len(trace['events']), 'initialDesign': dict(initial),
        'resolvedDesign': dict(corrected), 'executionTracks': dict(submitted),
        'blender': {'status': 'not_measured'},
    }
    actual_ids = {row['id'] for row in plan.get('subjects', ())}
    preservation['requiredObjects'] = {
        row['id']: 'present' if row['id'] in actual_ids else 'missing'
        for row in (job.get('objectRegistry') or {}).get('objects', ()) if row.get('required')
    }
    return trace


def record_measurements(job, validation, *, operation_id=None):
    trace = job.get('requiredEventTrace')
    if not trace or not trace['attempts']:
        return
    attempt = trace['attempts'][-1]
    validation['executionRevision'] = attempt.get('executionRevision')
    attempt['operationId'] = operation_id
    checks = (validation.get('requiredMeasurements') or {}).get('checks', ())
    passages = (validation.get('boundaryPassage') or {}).get('checks', ())
    locomotion = {row['eventId']: row for row in (job.get('requiredLocomotion') or {}).get('runtime', ())}
    for event, execution in zip(trace['events'], attempt['events']):
        evidence = []
        travel = locomotion.get(event['eventId'])
        if travel is None and event['action'] == 'pass_by':
            related = [row for row in locomotion.values()
                       if row.get('sourceCard') == event['sourceCard']
                       and row.get('subject') == event.get('subject') and row.get('target') == event.get('target')
                       and any(row.get('interval') == [track['start'], track['end']]
                               for track in execution['tracks'])]
            if len(related) == 1:
                travel = related[0]
        if travel:
            result = travel['trajectoryStatus']
            reason = travel.get('reason')
            evidence.append({'kind': 'requiredLocomotion', 'eventId': event['eventId'], 'status':
                             'matched' if result == 'verified' else 'mismatch' if result == 'mismatch'
                             or reason in ('stationary_root', 'motion_window_too_short') else 'unverified',
                             'reason': reason, 'distanceMetres': travel.get('measuredDistanceMetres')})
        for track in execution['tracks']:
            for index, row in enumerate(passages):
                if all(row.get(key) == track.get(key) for key in ('subject', 'start', 'end')):
                    expected = event.get('passageDirection') or {'enter': 'inward', 'exit': 'outward'}.get(event['action'])
                    evidence.append({'kind': 'boundaryPassage', 'checkIndex': index,
                                     'trackIndex': track['trackIndex'],
                                     'status': 'matched' if expected in (None, row['direction']) else 'mismatch'})
        for index, row in enumerate(checks):
            if row['kind'] == 'source_measurement':
                beats = set(row.get('sourceBeats', ()))
                ids = event.get('subjects') or ()
                applicable = (_same_quote(row.get('sourceQuote'), event['sourceQuote'])
                              and bool(beats.intersection(execution['requirementBeatIndices']))
                              and event.get('requirementKind') == 'measurement'
                              and event['action'] in (row.get('predicate'), row.get('originalPredicate'))
                              and (not ids or tuple(ids[:2]) == (row.get('subject'), row.get('target'))))
            else:
                applicable = row['kind'] not in ('root_execution', 'root_direction') and any(
                    (row.get('track') == track['trackIndex'] or
                     all(row.get(key) is not None and row[key] == track.get(key)
                         for key in ('subject', 'start', 'end'))
                     and (row.get('action') == track.get('action') or
                          row['kind'] == 'pass_by_execution' and event['action'] == 'pass_by')
                     and row.get('target') in (None, track.get('target')))
                    for track in execution['tracks'])
            if applicable:
                evidence.append({'kind': row['kind'], 'checkIndex': index, 'status': row['status'],
                                 **({'reason': row['reason']} if row.get('reason') else {})})
        statuses = {row['status'] for row in evidence}
        execution['measurement'] = {
            'status': ('not_attempted' if execution['status'] == 'missing' and not execution['tracks']
                       else 'mismatch' if execution['status'] == 'mismatch' or 'mismatch' in statuses
                       else 'verified' if statuses == {'matched'} else 'unverified'),
            'evidence': evidence,
        }


    coverage = (job.get('sceneInformationPreservation') or {}).get('eventCoverage')
    if coverage is not None:
        from collections import Counter
        coverage['blender'] = {'status': 'measured', 'events': dict(Counter(
            row['measurement']['status'] for row in attempt['events']))}


def event_rows(trace):
    executions = {row['eventId']: row for row in trace['attempts'][-1]['events']} if trace['attempts'] else {}
    for event in trace['events']:
        execution = deepcopy(executions.get(event['eventId'], {'status': 'not_attempted', 'tracks': []}))
        measurement = execution.pop('measurement', {'status': 'not_attempted', 'evidence': []})
        execution.pop('eventId', None)
        row = {**event, 'execution': execution, 'measurement': measurement}
        yield {**row, 'firstConfirmedGap': _first_gap(row)}


def submission_trace(source, prompt, *, window=None, model=None, source_job_id=None, before=None):
    trace = source.get('requiredEventTrace')
    if not trace and source.get('sceneDesign'):
        # Read-only replay for archives predating trace collection.
        replay = dict(source)
        text = replay.get('scenePrompt') or replay.get('request') or ''
        try:
            trace = record_execution(replay, text, replay['sceneDesign'])
            record_measurements(replay, replay.get('runtimeValidation') or {})
        except (TypeError, ValueError, KeyError, AttributeError):
            return {'version': 1, 'sourceJobId': source_job_id, 'model': model, 'window': window,
                    'promptSha256': sha256(prompt.encode()).hexdigest(), 'status': 'prepared',
                    'reason': 'legacy_trace_unavailable', 'events': []}
    if not trace:
        return None
    rows = []
    normalized = _normalized(prompt)
    previous = _normalized(before)
    for event in event_rows(trace):
        execution = event['execution']
        intervals = [[track['start'], track['end']] for track in execution['tracks']] or execution.get('cardWindows', ())
        if window and intervals and not any(start < window[1] and end > window[0] for start, end in intervals):
            continue
        supporting = [passage_instruction(track['passage']) for track in execution['tracks']
                      if track.get('passage') and track['passage'].get('direction') in ('inward', 'outward', 'across')
                      and (not event.get('passageDirection')
                           or track['passage']['direction'] == event['passageDirection'])]
        evidence = next((text for text in supporting if _normalized(text) in normalized), None)
        if evidence:
            status = 'structured_instruction_present'
        elif _normalized(event['sourceQuote']) in normalized:
            evidence, status = event['sourceQuote'], 'source_quote_present'
        else:
            status = 'unverified'
        event['submission'] = {'status': status, 'evidence': evidence, **(
            {'reason': 'exact_source_quote_removed' if previous and _normalized(event['sourceQuote']) in previous
             else 'no_exact_text_evidence'} if not evidence else {})}
        rows.append(event)
    return {'version': trace['version'], 'coverage': trace['coverage'],
            'sourceJobId': trace['sourceJobId'] or source_job_id,
            'sourceSha256': trace['sourceSha256'], 'model': model, 'window': window,
            'executionAttempt': trace['attempts'][-1]['number'] if trace['attempts'] else None,
            'promptSha256': sha256(prompt.encode()).hexdigest(), 'status': 'prepared', 'events': rows}
