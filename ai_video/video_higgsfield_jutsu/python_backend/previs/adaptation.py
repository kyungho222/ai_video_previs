"""Common semantic adapter entry points and Python execution preparation."""
import json
from itertools import groupby
from ..scene_correction import correct_scene
from ..scene_relations import RelationError, prioritize_relations, normalize_relation_references
from ..scene_contract import SCENE_SCHEMA, validate_scene
from ..scene_state import resolve_initial_states, resolve_scene_state
from ..scene_direction import camera_target_diagnostics
from ..common_scene_adapter import prepare_scene_execution, retain_spatial_context
from ..scene_adapter_completion import adapt_with_completion, reserve_source_scene_windows


def prepare_source_dialogue(design, source, duration, registry=()):
    """Bind literal, named dialogue to the existing silent vocal channel."""
    from ..audio_policy import vocal_overlap_contract
    from ..scene_intent import source_scene_sections

    sections = source_scene_sections(source)
    if not sections:
        return design, {'cues': [], 'issues': [], 'recoveredTracks': 0}
    subjects = {row['id']: row for row in design['subjects'] if row['kind'] == 'human'}
    labels = {row['id']: row.get('label', '') for row in registry}
    cast = []
    for ident, subject in subjects.items():
        aliases = [labels.get(ident, ''), subject.get('label', '')]
        cast.append({'character_id': ident, 'source_object_ids': [ident], 'label': subject.get('label'),
                     'aliases': list(dict.fromkeys(name for label in aliases if label
                                                   for name in (label, label.replace(' ', ''))))})
    vocal = vocal_overlap_contract(cast, source, {}, duration, previs_script=True)
    issues = [row for row in vocal['unresolved'] if row['kind'] != 'vocal_duration_mismatch']
    silent_shots = [shot for shot in design['scenes'] if shot.get('sourceCard') in vocal['silentSourceScenes']]
    silent_tracks = [track for track in design['tracks'] if track['action'] == 'speak' and any(
        track['start'] >= shot['start'] - 1e-6 and track['end'] <= shot['end'] + 1e-6 for shot in silent_shots)]
    if silent_tracks:
        design = validate_scene({**design, 'tracks': [track for track in design['tracks'] if track not in silent_tracks]}, duration)
    for shot in silent_shots:
        if any(
                track['action'] == 'speak' and track['start'] < shot['end'] and track['end'] > shot['start']
                for track in design['tracks']):
            issue = {'kind': 'previs_dialogue_track_in_silence', 'sourceScene': shot['sourceCard']}
            if issue not in issues:
                issues.append(issue)
    scheduled, added, replaced = [], [], []
    for card, rows in groupby(vocal['cues'], key=lambda row: row.get('sourceScene')):
        cues = list(rows)
        shots = [s for s in design['scenes'] if s.get('sourceCard') == card]
        if not shots and len(sections) == len(design['scenes']) and all(
                s.get('sourceCard') is None for s in design['scenes']) and type(card) is int:
            shots = design['scenes'][card:card + 1]
        if not shots or any(
                abs(a['end'] - b['start']) > 1e-6 for a, b in zip(shots, shots[1:])):
            issues.append({'kind': 'previs_dialogue_window_unresolved', 'sourceScene': card})
            continue
        start, end = shots[0]['start'], shots[-1]['end']
        if any(cue.get('sceneInterval') and (
                abs(cue['sceneInterval'][0] - start) > 1e-6 or abs(cue['sceneInterval'][1] - end) > 1e-6)
                for cue in cues):
            issues.append({'kind': 'previs_dialogue_window_mismatch', 'sourceScene': card})
            continue
        if any(speaker not in subjects for cue in cues for speaker in cue['speaker_ids']):
            issues.append({'kind': 'previs_dialogue_proxy_unavailable', 'sourceScene': card})
            continue
        # Group only source-marked overlap. Similar text or a shared scene
        # never makes independent speakers simultaneous.
        groups = [list(group) for _, group in groupby(
            cues, key=lambda cue: cue.get('overlapGroup') or cue['order'])]
        weights = [max(1, max(sum(ch.isalnum() for ch in cue['text']) for cue in group)) for group in groups]
        if any(len({speaker for cue in group for speaker in cue['speaker_ids']}) !=
               sum(len(cue['speaker_ids']) for cue in group) for group in groups):
            issues.append({'kind': 'previs_dialogue_overlap_unresolved', 'sourceScene': card})
            continue
        existing = [t for t in design['tracks'] if t['action'] == 'speak' and t['start'] < end and t['end'] > start]
        assigned = []
        remaining = sorted(existing, key=lambda track: track['start'])
        if existing:
            for group in groups:
                ids = {speaker for cue in group for speaker in cue['speaker_ids']}
                matched = [next((t for t in remaining if t['subject'] == ident), None) for ident in ids]
                if any(t is None or t['start'] < start-1e-6 or t['end'] > end+1e-6 for t in matched):
                    break
                if ((len(matched) > 1 and max(t['start'] for t in matched) >= min(t['end'] for t in matched))
                        or (assigned and max(t['end'] for t in assigned[-1]) > min(t['start'] for t in matched)+1e-6)):
                    break
                assigned.append(matched)
                remaining = [t for t in remaining if t not in matched]
            if len(assigned) == len(groups) and not remaining:
                scheduled.extend({**cue, 'start': min(t['start'] for t in group_tracks if t['subject'] in cue['speaker_ids']),
                                  'end': max(t['end'] for t in group_tracks if t['subject'] in cue['speaker_ids']),
                                  'implementation': 'existing_previs_track'}
                                 for group, group_tracks in zip(groups, assigned) for cue in group)
                continue
            # A full-card synthetic speak track has no independent word timing.
            # Preserve all other authored tracks and report ambiguous conflicts.
            speakers = [speaker for cue in cues for speaker in cue['speaker_ids']]
            if (sorted(speakers) != sorted(t['subject'] for t in existing) or any(
                    abs(t['start']-start) > 1e-6 or abs(t['end']-end) > 1e-6 for t in existing)):
                issues.append({'kind': 'previs_dialogue_track_conflict', 'sourceScene': card})
                continue
        capacity = SCENE_SCHEMA['properties']['tracks']['maxItems']
        count = sum(len(cue['speaker_ids']) for cue in cues)
        span_per_weight = (end-start) / sum(weights)
        if (min(weights) * span_per_weight < 1/24
                or len(design['tracks']) + len(added) - len(replaced) + count - len(existing) > capacity):
            issues.append({'kind': 'previs_dialogue_track_budget', 'sourceScene': card})
            continue
        at = start
        for index, (group, weight) in enumerate(zip(groups, weights)):
            until = end if index == len(groups)-1 else at + weight*span_per_weight
            for cue in group:
                scheduled.append({**cue, 'start': at, 'end': until, 'implementation': 'approximate_previs_track'})
                for ident in cue['speaker_ids']:
                    actor = subjects[ident]
                    added.append({'subject': ident, 'action': 'speak', 'channel': 'vocal', 'target': None,
                                  'position': actor['position'][:], 'yaw': actor['yaw'], 'sourceCard': card,
                                  'start': at, 'end': until})
            at = until
        replaced.extend(existing)
    if added:
        tracks = [track for track in design['tracks'] if track not in replaced]
        design = validate_scene({**design, 'tracks': sorted([*tracks, *added], key=lambda t: t['start'])}, duration)
    return design, {'cues': scheduled, 'issues': issues, 'recoveredTracks': len(added),
                    'replacedTracks': len(replaced), 'removedSilentTracks': len(silent_tracks), 'additionalAiCalls': 0}


def prepare_execution(design, job, emit):
    scene_count = None if job.get('pipeline', {}).get('version') == 'direction-v2' else len(job.get('scenarioTitles') or []) or None
    source = job.get('scenePrompt') or job.get('request', '')
    direction = job.get('sceneDirection')
    source_cards = job.get('scenarioSourceCards') if not job.get('baseSnapshot') else None
    if direction:
        reserved = reserve_source_scene_windows({'direction': direction, 'execution': design, 'adjustments': []},
                                                source, job['duration'], sections=source_cards)
        design = reserved['execution']
        if reserved['adjustments']:
            job.setdefault('directionAdjustments', []).extend(reserved['adjustments'])
    context_reports=[]
    if isinstance(design.get('spatialContext'),dict):
        design=retain_spatial_context(design,design['spatialContext'].get('relations') or [],diagnostics=context_reports)
    design = validate_scene(design, job['duration'], scene_count)
    try:
        prepared = prepare_scene_execution(design,
            relations=(job.get('sceneDirection') or {}).get('relations') or [],
            request=job.get('scenePrompt') or job.get('request', ''),
            revision_request=job.get('request','') if job.get('baseSnapshot') else None)
    except RelationError as error:
        job['relationQuality'] = {'status': 'warning', 'error': str(error)}
        emit('log', '[previs-relations] 관계 보정 오류 · 기존 유효 장면으로 계속: ' + str(error))
        emit('checkpoint', None)
        fallback, correction = correct_scene(retain_spatial_context(design,
            (job.get('sceneDirection') or {}).get('relations') or [],diagnostics=context_reports))
        # A rejected unrelated relation must not skip known support/root handling.
        supports=[r for r in (fallback.get('spatialContext') or {}).get('relations',[])
                  if r.get('kind')=='supported_by']
        fallback, support_state = resolve_scene_state(fallback, supports)
        fallback, initial = resolve_initial_states(fallback)
        prepared = {'execution':fallback, 'objects':{}, 'beforeCorrection':design,
                    'correction':correction, 'relationQuality':job['relationQuality'],
                    'sceneState':{**support_state, 'initialStates':initial,
                        'warnings':[{'stage':'relations','message':str(error)}, *support_state['warnings'], *initial['warnings']]},
                    'version':1, 'conventions':{},
                    'unresolved':[{'stage':'relations','message':str(error)}, *initial['warnings']]}
    if context_reports:
        prepared['correction']['contextReferenceValidation']=context_reports
        issues=[issue for report in context_reports for issue in report['issues']]
        prepared['unresolved'].extend(issues)
        prepared['sceneState']['warnings'].extend(issues)
        if issues:prepared['relationQuality'].update(status='unresolved_references',passed=False)
    for adjustment in job.get('directionAdjustments') or []:
        if adjustment.get('reason')=='initial_facing_reference_unresolved':
            prepared['unresolved'].append(adjustment)
            prepared['sceneState']['warnings'].append(adjustment)
        elif adjustment.get('reason')=='source_backed_passive_environment_recovery':
            warning={**adjustment,'stage':'object_registry','status':'unverified'}
            prepared['unresolved'].append(warning)
            prepared['sceneState']['warnings'].append(warning)
        elif adjustment.get('reason') in ('bimanual_grip_not_measured','source_tool_motion_keeps_root','owned_prop_continuity_retained'):
            warning={**adjustment,'stage':'manipulation','status':'unverified'}
            prepared['unresolved'].append(warning)
            prepared['sceneState']['warnings'].append(warning)
    for warning in job.get('pythonValidationWarnings',[]):
        pending={'stage':'python_validation','reason':'validation_unmet','status':'unverified',**warning}
        prepared['unresolved'].append(pending)
        prepared['sceneState']['warnings'].append(pending)
    finalization=job.get('semanticFinalization') or {}
    if finalization.get('status') not in (None,'repaired'):
        for issue in finalization.get('remainingIssues',finalization.get('issues',[])):
            warning={**issue,'stage':'semantic_finalization','reason':issue['reason'],'path':issue['path'],
                     'status':'unverified','repairStatus':finalization['status']}
            prepared['unresolved'].append(warning)
            prepared['sceneState']['warnings'].append(warning)
    if finalization:job.setdefault('sceneAdapter',{})['semanticFinalization']=finalization
    reference_report=prepared['relationQuality'].get('referenceValidation') or {}
    if reference_report.get('issues') or reference_report.get('changes') or context_reports:
        emit('log','[previs-reference] '+json.dumps({'references':reference_report,'context':context_reports},ensure_ascii=False))
    design = prepared['execution']
    if job.get('baseSnapshot'):
        from ..scene_revision import revision_diagnostics
        job['revisionApplication']=revision_diagnostics(job['baseSnapshot'],design,job.get('request',''),
                                                       duration=job['duration'])
        emit('log','[previs-revision] 기존 장면 수정 · 기준 '+str(job['baseSnapshot'].get('id'))
             +' · 객체 삭제 '+str(len(job['revisionApplication']['removedObjectIds']))
             +'개 · 변경 '+str(len(job['revisionApplication']['changedObjectIds']))+'개'
             +' · 길이 '+str(job['baseSnapshot'].get('duration'))+' → '+str(job['duration'])+'초')
    job['objectUnion'] = prepared['objects']
    job['sceneDesignBeforeCorrection'] = prepared['beforeCorrection']
    job['serverSceneCorrection'] = prepared['correction']
    job['relationQuality'] = prepared['relationQuality']
    job['sceneState'] = prepared['sceneState']
    support_validation=job['sceneState'].get('supportValidation') or {}
    if design.get('spatialContext',{}).get('relations') or correction_has_environment(prepared['correction']):
        from ..resources.scene_visibility_policy import scene_visibility_roles
        emit('log','[previs-environment] '+json.dumps({
            'protection':scene_visibility_roles(design),'supportValidation':{
                'passed':support_validation.get('passed'),'checkCount':len(support_validation.get('checks',[])),
                'issues':support_validation.get('issues',[])},
            'geometryChanges':[c for c in prepared['correction'].get('changes',[]) if c.get('environmentType')]},ensure_ascii=False))
    initial = job['sceneState'].get('initialStates') or {}
    if initial.get('subjects'):
        emit('log', '[previs-initial-state] 최초 상태 적용 · 대상 ' + str(len(initial['subjects']))
             + '개 · 방향 보정 ' + str(len(initial.get('changes',[])))
             + '개 · 미확정 ' + str(len(initial.get('warnings',[]))) + '개 · AI 호출 0회')
        if initial.get('warnings'):
            emit('log', '[previs-initial-state-details] ' + json.dumps(initial['warnings'],ensure_ascii=False))
    job.setdefault('sceneAdapter', {}).update(version=prepared['version'],
        conventions=prepared['conventions'], unresolved=prepared['unresolved'], status='execution_ready')
    camera_targets = camera_target_diagnostics(job.get('sceneDirection'), design, job.get('directionAdjustments') or [])
    job['sceneAdapter']['cameraTargets'] = camera_targets
    if camera_targets:
        emit('log', '[previs-camera-targets] ' + json.dumps(camera_targets,ensure_ascii=False))
    design = validate_scene(design, job['duration'], scene_count)
    from ..scene_direction import direction_candidate
    from ..scene_execution_audit import audit_execution_fields
    expected=direction_candidate(job['sceneDirection'],job['duration'],
        source_text=job.get('scenePrompt') or job.get('request','')) if job.get('sceneDirection') else design
    if job.get('sceneDirection'):
        expected=reserve_source_scene_windows({'direction':job['sceneDirection'],'execution':expected,'adjustments':[]},
            source, job['duration'], sections=source_cards)['execution']
    from ..scene_state import resolve_scene_flow
    expected,_=resolve_scene_flow(expected)
    if job.get('sceneDirection'):
        resolved_relations,_=normalize_relation_references(design,job['sceneDirection'].get('relations') or [])
        _,provenance=prioritize_relations(design,resolved_relations,job.get('scenePrompt') or job.get('request',''))
        distances=[{k:r[k] for k in ('subject','target','distance')} for r in provenance.get('distances',[])]
        if distances:
            expected={**expected,'executionConstraints':{'distances':distances}}
            if not design.get('executionConstraints'):
                design['executionConstraints']={'distances':distances}
                job['sceneState']['validationConditionRecovery']={'reason':'source_confirmed_distance_conditions','distances':distances,'aiCalls':0}
    design, dialogue = prepare_source_dialogue(design, source, job['duration'],
        (job.get('objectRegistry') or {}).get('objects', []))
    job['sceneAdapter']['dialogue'] = dialogue
    if dialogue['cues'] or dialogue['issues'] or dialogue.get('removedSilentTracks'):
        emit('log', f"[previs-dialogue] 연결 {len(dialogue['cues'])}건 · "
                    f"트랙 보정 {dialogue['recoveredTracks']}개 · 무음 위반 제거 {dialogue.get('removedSilentTracks', 0)}개"
                    f" · 미확정 {len(dialogue['issues'])}건")
        job['sceneAdapter']['unresolved'].extend(dialogue['issues'])
    design=validate_scene(design,job['duration'],scene_count)
    job['sceneAdapter']['executionIntegrity']=audit_execution_fields(expected,design,
        [prepared['correction'],prepared['sceneState'],prepared['relationQuality']],job.get('scenePrompt') or job.get('request',''))
    return design


def correction_has_environment(correction):
    return any(c.get('environmentType') for c in correction.get('changes',[]))
