"""Common semantic adapter entry points and Python execution preparation."""
import json
import re
import time
from copy import deepcopy
from itertools import groupby
import httpx
from ..scene.scene_correction import correct_scene
from ..scene.scene_relations import RelationError, prioritize_relations, normalize_relation_references
from ..scene.scene_contract import SCENE_SCHEMA, validate_scene
from ..scene.scene_state import resolve_initial_states, resolve_scene_state
from ..scene.scene_direction import camera_target_diagnostics
from ..scene.scene_intent import restore_source_camera_phases
from ..scenario.sessions import deduplicate_scenario_echo
from ..scene.common_scene_adapter import prepare_scene_execution, retain_spatial_context
from ..scene.scene_adapter_completion import adapt_with_completion, reserve_source_scene_windows


def _schedule_previs_cues(groups, start, end):
    """Use cue timestamps verbatim; distribute untimed groups only in bounded gaps."""
    result=[]
    pending=[]
    cursor=start

    def fill(until):
        if not pending:
            return True
        weights=[max(1,max(sum(ch.isalnum() for ch in cue['text']) for cue in group)) for group in pending]
        scale=(until-cursor)/sum(weights)
        if scale*min(weights)<1/24:
            return False
        begin=cursor
        for group,weight in zip(pending,weights):
            span=weight*scale
            stagger=len(group)>1 and any(cue['delivery']=='overlap' for cue in group)
            for index,cue in enumerate(group):
                offset=index/(len(group)-1) if stagger else 0.
                a=begin+.35*span*offset
                b=begin+span*(.80+.20*offset if stagger else 1.)
                if b-a<1/24:
                    return False
                result.append({**cue,'start':a,'end':b,'implementation':'approximate_previs_track'})
            begin+=span
        pending.clear()
        return True

    for group in groups:
        timed=[cue for cue in group if 'start' in cue and 'end' in cue]
        if not timed:
            pending.append(group)
            continue
        if (len(timed)!=len(group) or any(cue['start']<start or cue['end']>end
                or cue['end']-cue['start']<1/24-1e-9 for cue in timed)
                or not fill(min(cue['start'] for cue in timed))):
            return None
        result.extend({**cue,'implementation':'source_timed_previs_track'} for cue in timed)
        cursor=max(cursor,*(cue['end'] for cue in timed))
    if not fill(end):
        return None
    # Different actors may overlap; one actor cannot perform two cues at once.
    ends={}
    for cue in sorted(result,key=lambda row:row['start']):
        for ident in cue['speaker_ids']:
            if cue['start']<ends.get(ident,start)-1e-6:
                return None
            ends[ident]=cue['end']
    return result


def prepare_source_dialogue(design, source, duration, registry=(), *, text_requirements=()):
    """Bind literal, named dialogue to the existing silent vocal channel."""
    from ..audio.audio_policy import vocal_overlap_contract
    from ..scene.scene_intent import source_scene_sections

    sections = source_scene_sections(source)
    if not str(source or '').strip():
        return design, {'cues': [], 'issues': [], 'recoveredTracks': 0}
    subjects = {row['id']: row for row in design['subjects'] if row['kind'] == 'human'}
    identities = {row['id']: row for row in registry}
    cast = []
    for ident, subject in subjects.items():
        identity = identities.get(ident, {})
        aliases = [identity.get('label', ''), subject.get('label', ''), *identity.get('aliases', ())]
        cast.append({'character_id': ident, 'source_object_ids': [ident], 'label': subject.get('label'),
                     'aliases': list(dict.fromkeys(name for label in aliases if label
                                                   for name in (label, label.replace(' ', ''))))})
    vocal = vocal_overlap_contract(cast, source, {}, duration, previs_script=True,
                                   text_requirements=text_requirements)
    nonspoken_cards = {
        index for index, section in enumerate(sections)
        if any(index in row['sourceCards'] for row in vocal.get('textDirections', ()))
        and not any(cue.get('sourceScene') == index for cue in vocal['cues'])
        and not any(row.get('kind') == 'dialogue' and row.get('sourceQuote')
                    and row['sourceQuote'] in section['text'] for row in text_requirements)
        and not any(row.get('sourceScene') == index for row in vocal['unresolved'])
    }
    issues = [row for row in vocal['unresolved'] if row['kind'] != 'vocal_duration_mismatch']
    def card_for(shot,index):
        if not sections:
            return 0
        if shot.get('sourceCard') is not None:
            return shot['sourceCard']
        return index if len(sections)==len(design['scenes']) and all(
            row.get('sourceCard') is None for row in design['scenes']) else None

    silent_shots = [shot for index,shot in enumerate(design['scenes'])
                    if card_for(shot,index) in set(vocal['silentSourceScenes']) | nonspoken_cards]
    cues_by_card = {}
    for cue in vocal['cues']:
        cues_by_card.setdefault(cue.get('sourceScene'), []).append(cue)
    unresolved_cards = {row.get('sourceScene') for row in issues}
    windows = {}
    for index, shot in enumerate(design['scenes']):
        windows.setdefault(card_for(shot, index), []).append(shot)
    changes=[]
    changed=0
    kept=[]
    for track in design['tracks']:
        pieces=[track]
        if track['action']=='speak':
            card = track.get('sourceCard')
            scripted = cues_by_card.get(card, ())
            if scripted and None not in unresolved_cards and card not in unresolved_cards:
                matching = [cue for cue in scripted if track['subject'] in cue['speaker_ids']]
                if not matching or all(cue.get('start') is not None
                                       and (track['end'] <= cue['start'] or cue['end'] <= track['start'])
                                       for cue in matching):
                    changed += 1
                    changes.append({'reason':'unassigned_previs_speech', 'before':[track], 'after':[]})
                    continue
                owned = windows.get(card, ())
                if owned and all(abs(a['end']-b['start']) <= 1e-6 for a,b in zip(owned, owned[1:])):
                    # Generic track repair can stretch a duplicate vocal track into the next card.
                    # Keep each resolved speaker's proxy inside its own confirmed source window.
                    a = max(track['start'], owned[0]['start'])
                    b = min(track['end'], owned[-1]['end'])
                    if (a,b) != (track['start'],track['end']):
                        pieces = [{**track, 'start':a, 'end':b}] if b-a >= 1/24-1e-9 else []
                        changed += 1
                        changes.append({'reason':'source_dialogue_window_ownership', 'before':[track], 'after':pieces})
            before_silence = pieces
            for shot in silent_shots:
                parts=[]
                for piece in pieces:
                    a,b=piece['start'],piece['end']
                    if a>=shot['end'] or b<=shot['start']:
                        parts.append(piece)
                        continue
                    if shot['start']-a>=1/24-1e-9:
                        parts.append({**piece,'end':shot['start']})
                    if b-shot['end']>=1/24-1e-9:
                        parts.append({**piece,'start':shot['end']})
                pieces=parts
            if pieces!=before_silence:
                changed+=1
                changes.append({'reason':'source_dialogue_silence','before':before_silence,'after':pieces})
        kept.extend(pieces)
    if changed:
        design=validate_scene({**design,'tracks':sorted(kept,key=lambda track:track['start'])},duration)
    scheduled, added, replaced = [], [], []
    budget=SCENE_SCHEMA['properties']['tracks']['maxItems']
    for card, rows in groupby(vocal['cues'], key=lambda row: row.get('sourceScene')):
        cues = list(rows)
        shots = [shot for index,shot in enumerate(design['scenes']) if card_for(shot,index)==card]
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
        explicit=any('start' in cue for cue in cues)
        if explicit and any(row.get('sourceScene') in (None,card) and
                            row['kind'] in ('speaker_unresolved','vocal_timing_unresolved') for row in issues):
            continue
        existing = [t for t in design['tracks'] if t['action'] == 'speak' and t['start'] < end and t['end'] > start]
        assigned = []
        remaining = sorted(existing, key=lambda track: track['start'])
        if explicit and any(t['start']<start-1e-6 or t['end']>end+1e-6 for t in existing):
            issues.append({'kind':'previs_dialogue_track_conflict','sourceScene':card})
            continue
        if existing and not explicit:
            for group in groups:
                ids = {speaker for cue in group for speaker in cue['speaker_ids']}
                matched = [next((t for t in remaining if t['subject'] == ident), None) for ident in ids]
                if any(t is None or t['start'] < start-1e-6 or t['end'] > end+1e-6 for t in matched):
                    break
                stagger=any(cue['delivery']=='overlap' for cue in group)
                if ((stagger and len(matched)>1 and max(t['start'] for t in matched)-min(t['start'] for t in matched)<1/24)
                        or (len(matched) > 1 and max(t['start'] for t in matched) >= min(t['end'] for t in matched))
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
        count=sum(len(cue['speaker_ids']) for cue in cues)
        if len(design['tracks'])+len(added)-len(replaced)+count-len(existing)>budget:
            issues.append({'kind':'previs_dialogue_track_budget','sourceScene':card})
            continue
        timing=_schedule_previs_cues(groups,start,end)
        if timing is None:
            issues.append({'kind':'previs_dialogue_timing_unresolved','sourceScene':card})
            continue
        first_added=len(added)
        for cue in timing:
            scheduled.append(cue)
            for ident in cue['speaker_ids']:
                actor=subjects[ident]
                added.append({'subject':ident,'action':'speak','channel':'vocal','target':None,
                              'position':actor['position'][:],'yaw':actor['yaw'],'sourceCard':card,
                              'start':cue['start'],'end':cue['end']})
        changes.append({'reason':'source_dialogue_schedule','before':existing,'after':added[first_added:]})
        replaced.extend(existing)
    if added:
        tracks = [track for track in design['tracks'] if track not in replaced]
        design = validate_scene({**design, 'tracks': sorted([*tracks, *added], key=lambda t: t['start'])}, duration)
    return design, {'cues': scheduled, 'issues': issues, 'recoveredTracks': len(added),
                    'textDirections': vocal.get('textDirections', []),
                    'replacedTracks': len(replaced), 'removedSilentTracks': changed, 'changes':changes, 'additionalAiCalls': 0}


def prepare_execution(design, job, emit):
    direction = job.get('sceneDirection')
    # A recovered authored direction can contain several shots for one source card
    # before the planner has recorded the pipeline version.
    authored_direction = bool(direction) or (job.get('pipeline') or {}).get('version') == 'direction-v2'
    scene_count = None if authored_direction else (len(job.get('scenarioTitles') or []) or None)
    source = deduplicate_scenario_echo(job.get('scenePrompt') or job.get('request', ''))
    source_cards = job.get('scenarioSourceCards') if not job.get('baseSnapshot') else None
    revision_source = job.get('request', '') if job.get('baseSnapshot') else None
    if direction:
        reserved = reserve_source_scene_windows({'direction': direction, 'execution': design, 'adjustments': []},
                                                source, job['duration'], sections=source_cards)
        design = reserved['execution']
        if reserved['adjustments']:
            job.setdefault('directionAdjustments', []).extend(reserved['adjustments'])
    if scene_count is None:
        design, camera_changes = restore_source_camera_phases(design, source, sections=source_cards)
        if camera_changes:
            job.setdefault('directionAdjustments', []).extend(camera_changes)
    if direction:
        from ..layout.compound_layout import exclude_prohibited_tracks
        design, removed = exclude_prohibited_tracks(design, direction.get('requirements') or [], source)
        if removed:
            job.setdefault('directionAdjustments', []).extend(removed)
    context_reports=[]
    if isinstance(design.get('spatialContext'),dict):
        design=retain_spatial_context(design,design['spatialContext'].get('relations') or [],diagnostics=context_reports)
    from ..scene.track_timing import validate_execution_timing, validate_partial_execution
    validate_timing = validate_partial_execution if job.get('previsPartialExecution') else validate_execution_timing
    design, timing_changes = validate_timing(design, job['duration'], scene_count)
    if timing_changes:
        job.setdefault('executionTimingRepairs', []).extend(timing_changes)
        emit('log', f'[previs-timing] 충돌 동작 구간 보정 · {len(timing_changes)}건 · 씬·카메라 유지')
    try:
        prepared = prepare_scene_execution(design,
            relations=(job.get('sceneDirection') or {}).get('relations') or [],
            request=source,
            revision_request=revision_source,
            allow_camera_split=scene_count is None, authored_direction=bool(direction),
            object_registry=job.get('objectRegistry'))
    except RelationError as error:
        job['relationQuality'] = {'status': 'warning', 'error': str(error)}
        emit('log', '[previs-relations] 관계 보정 오류 · 기존 유효 장면으로 계속: ' + str(error))
        emit('checkpoint', None)
        from ..scene.scene_state import normalize_support_relations, validated_support_relations, validate_support_state
        relations,reference_report=normalize_relation_references(design,
            (job.get('sceneDirection') or {}).get('relations') or [])
        context_reports.append(reference_report)
        supports,other,changes=normalize_support_relations(design,relations,source)
        usable,support_issues=validated_support_relations(design,supports)
        fallback=retain_spatial_context(design,[*other,*usable])
        fallback, correction=correct_scene(fallback,request=source)
        fallback,support_state=resolve_scene_state(fallback,usable)
        support_state['warnings'].extend(support_issues)
        support_state['relationNormalization']=changes
        support_state['supportValidation']=validate_support_state(fallback,usable)
        if support_issues:
            support_state['supportValidation']['issues'].extend(support_issues)
            support_state['supportValidation'].update(passed=False,status='unverified')
        fallback, initial = resolve_initial_states(fallback)
        prepared = {'execution':fallback, 'objects':{}, 'beforeCorrection':design,
                    'correction':correction, 'relationQuality':job['relationQuality'],
                    'sceneState':{**support_state, 'initialStates':initial,
                        'warnings':[{'stage':'relations','message':str(error)}, *support_state['warnings'], *initial['warnings']]},
                    'version':1, 'conventions':{},
                    'unresolved':[{'stage':'relations','message':str(error)}, *support_issues, *initial['warnings']]}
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
    restored_registry_ids = set()
    registry = job.get('objectRegistry') or {}
    generated_seats = {row['id'] for row in prepared['correction'].get('meetingLayout', {}).get('changes', [])
                       if row.get('reason') == 'meeting_geometry_recovery'}
    if registry and generated_seats:
        from ..scene.object_union import verify_execution_registry
        revalidated = verify_execution_registry(prepared['execution'], registry, warning_only=True)
        missing = {issue['objectId'] for issue in revalidated['issues']}
        restored_registry_ids = {row['id'] for row in registry['objects'] if row.get('role') == 'chair'
                                 and row['id'] in generated_seats and row['id'] not in missing}
        if restored_registry_ids:
            emit('log', '[previs-validation] 착석 지지 객체 복구 확인 · ' + ', '.join(sorted(restored_registry_ids)))
    for warning in job.get('pythonValidationWarnings',[]):
        issues = [issue for issue in warning.get('issues', []) if not (
            issue.get('objectId') in restored_registry_ids and issue.get('path') == 'subjects'
            and warning.get('stage') in ('raw_registry', 'adapted_registry', 'execution_registry'))]
        if not (issues or warning.get('deferredActions') or warning.get('deferredOwnership')):
            continue
        pending={'stage':'python_validation','reason':'validation_unmet','status':'unverified',**warning,'issues':issues}
        prepared['unresolved'].append(pending)
        prepared['sceneState']['warnings'].append(pending)
    finalization=job.get('semanticFinalization') or {}
    if finalization.get('status') not in (None,'repaired'):
        for issue in finalization.get('remainingIssues',finalization.get('issues',[])):
            reason = issue.get('reason') or issue.get('kind') or 'semantic_issue'
            path = issue.get('path')
            if not path:
                event_id, card = issue.get('eventId'), issue.get('sourceCard')
                path = (f'eventStates.{event_id}' if event_id else
                        f'cards[{card}]' if type(card) is int else 'eventStates')
            warning = {**issue, 'stage': 'semantic_finalization', 'reason': reason, 'path': path,
                       'status': 'unverified', 'repairStatus': finalization['status']}
            prepared['unresolved'].append(warning)
            prepared['sceneState']['warnings'].append(warning)
    if finalization:job.setdefault('sceneAdapter',{})['semanticFinalization']=finalization
    reference_report=prepared['relationQuality'].get('referenceValidation') or {}
    if reference_report.get('issues') or reference_report.get('changes') or context_reports:
        emit('log','[previs-reference] '+json.dumps({'references':reference_report,'context':context_reports},ensure_ascii=False))
    design = prepared['execution']
    if job.get('baseSnapshot'):
        from ..scene.scene_revision import revision_diagnostics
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
    from ..scene.track_timing import validate_execution_timing, validate_partial_execution
    validate_timing = validate_partial_execution if job.get('previsPartialExecution') else validate_execution_timing
    design, timing_changes = validate_timing(design, job['duration'], scene_count)
    if timing_changes:
        job.setdefault('executionTimingRepairs', []).extend(timing_changes)
        emit('log', f'[previs-timing] 충돌 동작 구간 보정 · {len(timing_changes)}건 · 씬·카메라 유지')
    from ..scene.scene_direction import direction_candidate
    from ..scene.scene_execution_audit import audit_execution_fields
    expected=direction_candidate(job['sceneDirection'],job['duration'],
        source_text=source) if job.get('sceneDirection') else design
    if job.get('sceneDirection'):
        expected=reserve_source_scene_windows({'direction':job['sceneDirection'],'execution':expected,'adjustments':[]},
            source, job['duration'], sections=source_cards)['execution']
        if scene_count is None:
            expected, _ = restore_source_camera_phases(expected, source, sections=source_cards)
    from ..scene.scene_state import resolve_scene_flow
    # Compare only endpoint ownership supported by the same source as execution.
    expected,_=resolve_scene_flow(expected, source=source if revision_source is None else revision_source)
    from ..scene.scene_relations import restore_source_gaze
    expected, _ = restore_source_gaze(expected, source)
    if job.get('sceneDirection'):
        resolved_relations,_=normalize_relation_references(design,job['sceneDirection'].get('relations') or [])
        _,provenance=prioritize_relations(design,resolved_relations,source)
        distances=[{k:r[k] for k in ('subject','target','distance')} for r in provenance.get('distances',[])]
        if distances:
            expected={**expected,'executionConstraints':{'distances':distances}}
            if not design.get('executionConstraints'):
                design['executionConstraints']={'distances':distances}
                job['sceneState']['validationConditionRecovery']={'reason':'source_confirmed_distance_conditions','distances':distances,'aiCalls':0}
    if job.get('previsExecution') == 'spatial_v1':
        from .interaction_staging import preserve_authored_card_clock

        if retimed := preserve_authored_card_clock(design, source):
            job['sourceCardTimingRecovery'] = retimed
            preserve_authored_card_clock(expected, source)
    design, dialogue = prepare_source_dialogue(design, source, job['duration'],
        (job.get('objectRegistry') or {}).get('objects', []),
        text_requirements=(job.get('sceneDirection') or {}).get('requirements', ()))
    job['sceneAdapter']['dialogue'] = dialogue
    if dialogue['cues'] or dialogue['issues'] or dialogue.get('removedSilentTracks'):
        emit('log', f"[previs-dialogue] 연결 {len(dialogue['cues'])}건 · "
                    f"트랙 보정 {dialogue['recoveredTracks']}개 · 무음 위반 제거 {dialogue.get('removedSilentTracks', 0)}개"
                    f" · 미확정 {len(dialogue['issues'])}건")
        job['sceneAdapter']['unresolved'].extend(dialogue['issues'])
    validate_timing = validate_partial_execution if job.get('previsPartialExecution') else validate_execution_timing
    design, timing_changes = validate_timing(design, job['duration'], scene_count)
    if timing_changes:
        job.setdefault('executionTimingRepairs', []).extend(timing_changes)
    from ..scene.scene_execution_audit import apply_dialogue_plan_changes
    expected=apply_dialogue_plan_changes(expected,dialogue.get('changes',[]))
    job['sceneAdapter']['executionIntegrity']=audit_execution_fields(expected,design,
        [prepared['correction'],prepared['sceneState'],prepared['relationQuality']],source)
    return design


def correction_has_environment(correction):
    return any(c.get('environmentType') for c in correction.get('changes',[]))


async def review_prepared_execution(request, job, design, emit):
    from .execution_agent import review_execution
    return await review_execution(request, job, design, emit, prepare_execution)
