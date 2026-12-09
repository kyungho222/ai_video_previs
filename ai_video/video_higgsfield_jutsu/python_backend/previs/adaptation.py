"""Common semantic adapter entry points and Python execution preparation."""
import json
import re
from copy import deepcopy
from itertools import groupby
import httpx
from ..scene_correction import correct_scene
from ..scene_relations import RelationError, prioritize_relations, normalize_relation_references
from ..scene_contract import SCENE_SCHEMA, validate_scene
from ..scene_state import resolve_initial_states, resolve_scene_state
from ..scene_direction import camera_target_diagnostics
from ..scene_intent import restore_source_camera_phases
from ..scenario.sessions import deduplicate_scenario_echo
from ..common_scene_adapter import prepare_scene_execution, retain_spatial_context
from ..scene_adapter_completion import adapt_with_completion, reserve_source_scene_windows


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


def prepare_source_dialogue(design, source, duration, registry=()):
    """Bind literal, named dialogue to the existing silent vocal channel."""
    from ..audio_policy import vocal_overlap_contract
    from ..scene_intent import source_scene_sections

    sections = source_scene_sections(source)
    if not str(source or '').strip():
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
    def card_for(shot,index):
        if not sections:
            return 0
        if shot.get('sourceCard') is not None:
            return shot['sourceCard']
        return index if len(sections)==len(design['scenes']) and all(
            row.get('sourceCard') is None for row in design['scenes']) else None

    silent_shots = [shot for index,shot in enumerate(design['scenes'])
                    if card_for(shot,index) in vocal['silentSourceScenes']]
    changes=[]
    changed=0
    kept=[]
    for track in design['tracks']:
        pieces=[track]
        if track['action']=='speak':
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
            if pieces!=[track]:
                changed+=1
                changes.append({'reason':'source_dialogue_silence','before':[track],'after':pieces})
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
                    'replacedTracks': len(replaced), 'removedSilentTracks': changed, 'changes':changes, 'additionalAiCalls': 0}


def prepare_execution(design, job, emit):
    scene_count = None if job.get('pipeline', {}).get('version') == 'direction-v2' else len(job.get('scenarioTitles') or []) or None
    source = deduplicate_scenario_echo(job.get('scenePrompt') or job.get('request', ''))
    direction = job.get('sceneDirection')
    source_cards = job.get('scenarioSourceCards') if not job.get('baseSnapshot') else None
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
        from ..compound_layout import exclude_prohibited_tracks
        design, removed = exclude_prohibited_tracks(design, direction.get('requirements') or [], source)
        if removed:
            job.setdefault('directionAdjustments', []).extend(removed)
    context_reports=[]
    if isinstance(design.get('spatialContext'),dict):
        design=retain_spatial_context(design,design['spatialContext'].get('relations') or [],diagnostics=context_reports)
    design = validate_scene(design, job['duration'], scene_count)
    try:
        prepared = prepare_scene_execution(design,
            relations=(job.get('sceneDirection') or {}).get('relations') or [],
            request=source,
            revision_request=job.get('request','') if job.get('baseSnapshot') else None,
            allow_camera_split=scene_count is None, authored_direction=bool(direction))
    except RelationError as error:
        job['relationQuality'] = {'status': 'warning', 'error': str(error)}
        emit('log', '[previs-relations] 관계 보정 오류 · 기존 유효 장면으로 계속: ' + str(error))
        emit('checkpoint', None)
        from ..scene_state import normalize_support_relations, validated_support_relations, validate_support_state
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
        source_text=source) if job.get('sceneDirection') else design
    if job.get('sceneDirection'):
        expected=reserve_source_scene_windows({'direction':job['sceneDirection'],'execution':expected,'adjustments':[]},
            source, job['duration'], sections=source_cards)['execution']
        if scene_count is None:
            expected, _ = restore_source_camera_phases(expected, source, sections=source_cards)
    from ..scene_state import resolve_scene_flow
    expected,_=resolve_scene_flow(expected)
    if job.get('sceneDirection'):
        resolved_relations,_=normalize_relation_references(design,job['sceneDirection'].get('relations') or [])
        _,provenance=prioritize_relations(design,resolved_relations,source)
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
    from ..scene_execution_audit import apply_dialogue_plan_changes
    expected=apply_dialogue_plan_changes(expected,dialogue.get('changes',[]))
    job['sceneAdapter']['executionIntegrity']=audit_execution_fields(expected,design,
        [prepared['correction'],prepared['sceneState'],prepared['relationQuality']],source)
    return design


def correction_has_environment(correction):
    return any(c.get('environmentType') for c in correction.get('changes',[]))


_REVIEW_FIELDS = re.compile(
    r'(?:subjects\[\d+\]\.(?:size|position)|'
    r'beats\[\d+\]\.actions\[\d+\]\.(?:action|position|target|interactionTarget|releaseTarget|hand|ownership)|'
    r'relations\[\d+\]\.(?:target|kind|scope)|initialOwnership\[\d+\]\.(?:owner|hand|prop))'
)


async def review_prepared_execution(request, job, design, emit):
    """Ask the repair model to compare source intent with the plan before Blender."""
    from .policy import DEFAULT_REPAIR_MODEL
    from ..contract_validation import contract_issues
    from ..scene_contract import array, obj
    from ..scene_direction import DIRECTION_SCHEMA
    from ..scene_response_adapter import extract_scene_object
    from ..scene_adapter_completion import apply_field_patches, missing_field_items, request_missing_fields
    from ..scene_contract import SceneValidationError
    from ..scene_recovery import recover_scene

    source = deduplicate_scenario_echo(job.get('scenePrompt') or job.get('request', ''))
    direction = job.get('sceneDirection')
    if job.get('executionPreflight') or direction is None or not source or (
            job.get('previsFallback') or {}).get('mode') == 'minimal':
        return design
    model = job.get('repairModel') or DEFAULT_REPAIR_MODEL
    support = (job.get('sceneState') or {}).get('supportValidation') or {}
    support_issues = support.get('issues', [])
    report = {'model': model, 'status': 'unverified', 'issues': []}
    job['executionPreflight'] = report
    schema = obj({
        'status': {'type': 'string', 'enum': ['matched', 'issues_found', 'unverified']},
        'issues': {**array(obj({
            'path': {'type': 'string', 'maxLength': 120},
            'message': {'type': 'string', 'maxLength': 300},
            'evidence': {'type': 'string', 'maxLength': 240},
        })), 'maxItems': 10},
    })
    execution = {key: design[key] for key in (
        'subjects', 'scenes', 'tracks', 'initialOwnership', 'spatialContext',
    ) if key in design}
    body = {
        'model': model, 'max_output_tokens': 1800,
        'instructions': (
            'Compare the user source to the prepared previs execution before rendering. Review dimensions, '
            'physical support, initial ownership, and travel routes including direction, destination and '
            'support exits. Check action, subject, target, order and shot continuity against the source. '
            'Distinguish missing intent from ordinary proxy rendering limits. Each issue must cite a verbatim '
            'source excerpt. For an incorrect existing field give its exact path in authoredFieldIndex; '
            'use an empty path for omissions or ambiguity. Return findings only, with no new design or coordinates. '
            'Use matched only when you found no issue or uncertainty.'
        ),
        'input': json.dumps({
            'source': source, 'execution': execution, 'pythonSupportChecks': support_issues,
            'authoredFieldIndex': {
                'subjects': [row['id'] for row in direction.get('subjects', [])],
                'beats': [{'card': beat.get('card'), 'actions': [
                    {key: row[key] for key in ('subject', 'action', 'target') if key in row}
                    for row in beat.get('actions', [])
                ]} for beat in direction.get('beats', [])],
                'relations': [{key: row[key] for key in ('subject', 'target', 'kind', 'scope') if key in row}
                              for row in direction.get('relations', [])],
                'initialOwnership': direction.get('initialOwnership', []),
            },
        }, ensure_ascii=False, separators=(',', ':')),
        'text': {'format': {'type': 'json_schema', 'name': 'previs_execution_review', 'strict': True, 'schema': schema}},
    }
    try:
        response = await request('responses', body, stage_label='프리비즈 실행 전 AI 검증')
        review = extract_scene_object(response)
        if contract_issues(review, schema):
            raise ValueError('invalid_execution_review')
        report['actualModel'] = response.get('model') or model
        report['issues'] = [
            {'kind': 'ai_execution_preflight', 'status': 'mismatch',
             'path': row['path'].removeprefix('authoredFieldIndex.'),
             'message': row['message'], 'sourceQuote': row['evidence']}
            for row in review['issues'] if row['evidence'].strip() and row['evidence'] in source
        ]
        if len(report['issues']) != len(review['issues']):
            report['issues'].append({'kind': 'ai_execution_preflight', 'status': 'unverified',
                                     'message': '일부 AI 검증 결과의 원문 근거를 확인하지 못했습니다.'})
        report['status'] = ('issues_found' if any(row['status'] == 'mismatch' for row in report['issues'])
                            else 'matched' if review['status'] == 'matched' and not review['issues']
                            else 'unverified')
    except (ValueError, TypeError, KeyError, AttributeError, RuntimeError,
            TimeoutError, ConnectionError, httpx.HTTPError) as error:
        report['errorType'] = type(error).__name__
    if report['status'] == 'unverified' and not report['issues']:
        report['issues'].append({'kind': 'ai_execution_preflight', 'status': 'unverified',
                                 'message': '실행 전 AI 검증 결과를 확인하지 못했습니다.'})
    repair_findings = {
        row['path']: row for row in report['issues'] if _REVIEW_FIELDS.fullmatch(row.get('path', ''))
    }
    items = []
    for path, finding in repair_findings.items():
        field_error = SceneValidationError([{'path': path, 'message': 'required field missing'}])
        fields = missing_field_items(field_error, direction, finding['sourceQuote'], DIRECTION_SCHEMA)
        for item in fields:
            item['context'].update(issue=finding['message'])
        items.extend(fields)
    patches = await request_missing_fields(request, job, items, {})
    if patches:
        candidate_job = deepcopy(job)
        try:
            candidate = apply_field_patches(direction, patches)
            recovered = recover_scene(candidate, source=source, duration=job['duration'],
                                      titles=job.get('scenarioTitles') or ())
            candidate_job['sceneDirection'] = recovered['direction']
            candidate_design = prepare_execution(recovered['execution'], candidate_job, lambda *_: None)

            from ..scene_contract import action_channel

            def track_keys(plan, *, compare_action=True):
                return sorted((t['subject'], t.get('channel') or action_channel(t['action'], t.get('bodyPart')),
                               t['start'], t['end'], t['action'] if compare_action else '') for t in plan['tracks'])

            allow_action_patch = any(path.endswith('.action') for path in patches)
            if (track_keys(candidate_design, compare_action=not allow_action_patch)
                    != track_keys(design, compare_action=not allow_action_patch)
                    or candidate_design['scenes'] != design['scenes']
                    or candidate_job['sceneState'].get('supportValidation', {}).get('issues')):
                raise ValueError('prepared_execution_revalidation_failed')
        except (ValueError, TypeError, KeyError, AttributeError, RuntimeError) as error:
            job['sceneAdapterCompletion'].update(applied=[], revalidation={
                'status': 'rejected', 'errorType': type(error).__name__,
            })
        else:
            job.update(candidate_job)
            report = job['executionPreflight']
            job['sceneAdapterCompletion']['revalidation'] = {'status': 'accepted', 'scope': 'execution_preflight'}
            report['patchedPaths'] = list(patches)
            report['issues'] = [row for row in report['issues'] if row.get('path') not in patches]
            report['status'] = 'issues_found' if report['issues'] else 'patched_pending_measurement'
            design = candidate_design
            support_issues = []
    for issue in support_issues:
        report['issues'].append({**issue, 'kind': 'python_support_preflight', 'status': 'mismatch',
                                 'message': '실행 전 지지·이동 경로 검증 미충족'})
    if support_issues:
        report['status'] = 'issues_found'
    emit('log', f"[previs-validation] 실행 전 AI 검증 · {report['status']} · 문제 {len(report['issues'])}건")
    emit('checkpoint', None)
    return design
