"""Common semantic adapter entry points and Python execution preparation."""
import json
import re
import time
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


def prepare_source_dialogue(design, source, duration, registry=(), *, text_requirements=()):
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
                    'textDirections': vocal.get('textDirections', []),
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
            allow_camera_split=scene_count is None, authored_direction=bool(direction),
            object_registry=job.get('objectRegistry'))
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
    restored_registry_ids = set()
    registry = job.get('objectRegistry') or {}
    generated_seats = {row['id'] for row in prepared['correction'].get('meetingLayout', {}).get('changes', [])
                       if row.get('reason') == 'meeting_geometry_recovery'}
    if registry and generated_seats:
        from ..object_union import verify_execution_registry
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
        (job.get('objectRegistry') or {}).get('objects', []),
        text_requirements=(job.get('sceneDirection') or {}).get('requirements', ()))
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
_REVIEW_ACTION_FIELD = re.compile(r'(beats\[(\d+)\]\.actions\[(\d+)\])\.action')


def _feasible_action_replacements(item, direction, repair_findings, subjects):
    from ..scene_contract import PAIR_ACTIONS, PROP_ACTIONS, action_channel
    from ..resources.scene_interaction import _OPERATION_KINDS
    from ..resources.scene_props import scene_prop_key

    match = _REVIEW_ACTION_FIELD.fullmatch(item['path'])
    row = direction['beats'][int(match[2])]['actions'][int(match[3])]
    current = row.get('action')
    channel = action_channel(current, row.get('bodyPart'))
    evidence = item['context']['source']
    linked = {
        requirement['value'] for requirement in direction.get('requirements') or []
        if requirement.get('kind') == 'action' and isinstance(requirement.get('value'), str)
        and isinstance(quote := requirement.get('sourceQuote'), str) and quote.strip()
        and (quote in evidence or evidence in quote)
        and int(match[2]) in (requirement.get('beats') or [])
        and row.get('subject') in (requirement.get('subjects') or [])
    }
    target_path = f'{match[1]}.target'
    coupled = (target_path in repair_findings and
               repair_findings[target_path]['sourceQuote'] == repair_findings[item['path']]['sourceQuote'])
    targets = list(subjects.values()) if coupled else [subjects.get(row.get('target'), {})]
    if coupled:
        targets = [target for target in targets if target['id'] != row.get('subject')]

    def eligible(action):
        if (action == current or action_channel(action, row.get('bodyPart')) != channel
                or (current == 'idle' or linked) and action not in linked):
            return False
        if action in PROP_ACTIONS or action in ('sit_up', 'press_pedal'):
            kinds = _OPERATION_KINDS.get(action)
            if action in ('write', 'pour', 'chop') and subjects.get(row.get('interactionTarget'), {}).get('kind') != 'prop':
                return False
            return any(target.get('kind') == 'prop' and
                       (not kinds or scene_prop_key(target.get('label')) in kinds) for target in targets)
        if action in PAIR_ACTIONS or action == 'listen':
            return any(target.get('kind') == 'human' and target.get('id') != row.get('subject')
                       for target in targets)
        return True

    return [action for action in item['schema']['enum'] if eligible(action)], target_path if coupled else None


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
    coarse_previs = bool(job.get('regenerateIncomplete'))
    if coarse_previs:
        findings = schema['properties']['issues']['items']
        findings['properties']['scope'] = {'type': 'string', 'enum': ['essential', 'proxy_detail']}
        findings['required'].append('scope')
    execution = {key: design[key] for key in (
        'scenes', 'tracks', 'initialOwnership', 'spatialContext', 'appearanceDefaults',
    ) if key in design}
    if 'subjects' in design:
        execution['subjects'] = [
            {key: value for key, value in subject.items() if key not in ('color', 'shape')}
            for subject in design['subjects']
        ]
    dialogue = (job.get('sceneAdapter') or {}).get('dialogue') or {}
    support_summary = {}
    for issue in support_issues:
        key = (issue.get('subject'), issue.get('target') or issue.get('support'), issue.get('reason'))
        entry = support_summary.setdefault(key, {**issue, 'samples': 0})
        entry['samples'] += 1
    body = {
        'model': model, 'max_output_tokens': 1800,
        'instructions': (
            ('Review ONLY the blocking-level requirements of the preview. Report issues only for missing scenes, '
             'gross body blocking (travel, posture changes and major interactions with registered objects), '
             'required subjects, necessary object relationships, explicit camera or '
             'scene timing requirements, and missing dialogue words, speaker or vocal window. '
             'Never report fine-grained performance details. Ignore facial expressions, emotion, subtle gaze, '
             'small hand and body motions, self-contact or adjustments to the actor’s own wardrobe or body, '
             'incidental gesture timing and tone nuances. A generic gesture or a static pose is sufficient for '
             'a beat whose only requested motions are such details. Ignore soundtrack and wardrobe rendering. '
             'Invented or unsupported physical contact with a registered object is a blocking mismatch. '
             'Check whether reach, hold and ownership refer to the object actually handled in the source. '
             'Proximity or gaze at an object does not justify contact. Cite the source phrase that identifies '
             'the actual interaction or describes the object as a visual or spatial reference. '
             'If one phrase contains both gross blocking and details, review only the gross blocking. '
             'If you classify a detail, its scope is proxy_detail; use essential only for the '
             'blocking-level requirements above. Return matched when those requirements are satisfied. '
             if coarse_previs else
             'Use dialogue.cues to verify exact words, speaker, time and delivery. Still check vocal windows, '
             'coarse reactions and gaze, actual ownership, and authored clothing in appearanceDefaults and '
             'scene appearance changes. ')
            + 'Compare the user source to the prepared previs execution before rendering. Review dimensions, '
            'physical support, initial ownership, and travel direction when interpreting the source. '
            'Python checks execution schema, timing and numeric support samples. '
            'Focus on unsupported or conflicting meaning, missing essential action, subject, target or shot. '
            'Use the supplied Python findings for physical issues rather than repeating their calculations. '
            'Vocal execution tracks represent timing and motion; spoken text belongs in dialogue.cues. '
            'The Blender proxy does not output soundtrack, synthesized vocals or fine facial acting; '
            'its mannequin also does not render authored wardrobe. '
            'Held vocal props with a vocal grip follow the vocal track at runtime. '
            'Distinguish missing intent from ordinary proxy rendering limits. Each issue must cite a verbatim '
            'source excerpt. For an incorrect existing field give its exact path in authoredFieldIndex; '
            'use an empty path for omissions or ambiguity. Return findings only, with no new design or coordinates. '
            'Use matched only when you found no issue or uncertainty within the review scope.'
        ),
        'input': json.dumps({
            'source': source, 'execution': execution, 'pythonSupportChecks': list(support_summary.values()),
            'dialogue': {key: dialogue.get(key, []) for key in ('cues', 'issues')},
            'authoredFieldIndex': {
                'subjects': [row['id'] for row in direction.get('subjects', [])],
                'beats': [{'card': beat.get('card'), 'actions': [
                    {key: row[key] for key in ('subject', 'action', 'target') if key in row}
                    for row in beat.get('actions', [])
                ]} for beat in direction.get('beats', [])],
                'relations': [{key: row[key] for key in ('subject', 'target', 'kind', 'scope') if key in row}
                              for row in direction.get('relations', [])],
                'initialOwnership': direction.get('initialOwnership', []),
                'requirements': [
                    row for row in direction.get('requirements', [])
                    if isinstance(row.get('sourceQuote'), str)
                    and row['sourceQuote'].strip() and row['sourceQuote'] in source
                ],
            },
        }, ensure_ascii=False, separators=(',', ':')),
        'text': {'format': {'type': 'json_schema', 'name': 'previs_execution_review', 'strict': True, 'schema': schema}},
    }
    report['inputChars'] = len(body['input'])
    timings = job.setdefault('pipelineTiming', {})
    review_started = time.monotonic()
    try:
        response = await request('responses', body, stage_label='프리비즈 실행 전 AI 검증')
        review = extract_scene_object(response)
        if contract_issues(review, schema):
            raise ValueError('invalid_execution_review')
        report['actualModel'] = response.get('model') or model
        essential = [row for row in review['issues'] if row.get('scope') != 'proxy_detail']
        report['issues'] = [
            {'kind': 'ai_execution_preflight', 'status': 'mismatch',
             'path': row['path'].removeprefix('authoredFieldIndex.'),
             'message': row['message'], 'sourceQuote': row['evidence']}
            for row in essential if row['evidence'].strip() and row['evidence'] in source
        ]
        if len(report['issues']) != len(essential):
            report['issues'].append({'kind': 'ai_execution_preflight', 'status': 'unverified',
                                     'message': '일부 AI 검증 결과의 원문 근거를 확인하지 못했습니다.'})
        report['status'] = ('issues_found' if any(row['status'] == 'mismatch' for row in report['issues'])
                            else 'matched' if not report['issues'] and (
                                review['status'] == 'matched' or (
                                    review['status'] == 'issues_found' and review['issues'] and not essential))
                            else 'unverified')
    except (ValueError, TypeError, KeyError, AttributeError, RuntimeError,
            TimeoutError, ConnectionError, httpx.HTTPError) as error:
        report['errorType'] = type(error).__name__
    finally:
        timings['ai_execution_preflight'] = time.monotonic() - review_started
    if report['status'] == 'unverified' and not report['issues']:
        report['issues'].append({'kind': 'ai_execution_preflight', 'status': 'unverified',
                                 'message': '실행 전 AI 검증 결과를 확인하지 못했습니다.'})
    if job.get('regenerateIncomplete'):
        emit('log', f"[previs-validation] 실행 전 AI 검증 · {report['status']} · 문제 {len(report['issues'])}건")
        emit('checkpoint', None)
        return design
    relations = direction.get('relations') or []
    repair_findings, support_paths = {}, set()
    for row in report['issues']:
        path = row.get('path', '')
        if _REVIEW_FIELDS.fullmatch(path):
            repair_findings[path] = row
        match = re.fullmatch(r'(relations\[(\d+)\])(?:\.(?:target|kind|scope))?', path)
        if match and int(match[2]) < len(relations) and relations[int(match[2])].get('kind') == 'supported_by':
            for leaf in ('target', 'kind'):
                field = f'{match[1]}.{leaf}'
                repair_findings.setdefault(field, row)
                support_paths.add(field)
        action_row = re.fullmatch(r'beats\[\d+\]\.actions\[\d+\]', path)
        if action_row:
            repair_findings.setdefault(f'{path}.action', row)

    # Several sampled frames may describe the same authored support relation.
    # Send one set of fields and use only evidence already present in the source.
    support_pairs = {(row.get('subject'), row.get('target') or row.get('support')) for row in support_issues}
    for index, relation in enumerate(relations):
        evidence = relation.get('evidence')
        if (relation.get('kind') != 'supported_by' or (relation.get('subject'), relation.get('target')) not in support_pairs
                or not isinstance(evidence, str) or not evidence.strip() or evidence not in source):
            continue
        for leaf in ('target', 'kind', 'scope'):
            field = f'relations[{index}].{leaf}'
            support_paths.add(field)
            repair_findings.setdefault(field, {
                'sourceQuote': evidence,
                'message': 'Fix the physically unsupported relation. Choose a registered support and source-backed scope.',
            })
    items = []
    skipped_fields = []
    coupled_actions = {}
    subjects = {row['id']: row for row in direction.get('subjects', [])}
    for path, finding in repair_findings.items():
        field_error = SceneValidationError([{'path': path, 'message': 'required field missing'}])
        fields = missing_field_items(field_error, direction, finding['sourceQuote'], DIRECTION_SCHEMA)
        for item in fields:
            item['context'].update(issue=finding['message'])
            if match := _REVIEW_ACTION_FIELD.fullmatch(path):
                beat = int(match[2])
                authored = direction['beats'][beat]['actions'][int(match[3])]
                if not any(track.get('subject') == authored.get('subject')
                           and track.get('action') == authored.get('action')
                           and track.get('sourceBeat', beat) == beat
                           for track in design.get('tracks', [])):
                    skipped_fields.append({'path': path, 'reason': 'execution_track_missing'})
                    target_path = f'{match[1]}.target'
                    if (target_path in repair_findings and
                            repair_findings[target_path]['sourceQuote'] == finding['sourceQuote']):
                        coupled_actions[path] = target_path
                    continue
                actions, target_path = _feasible_action_replacements(item, direction, repair_findings, subjects)
                if not actions:
                    skipped_fields.append({'path': path, 'reason': 'no_executable_action_replacement'})
                    if target_path:
                        coupled_actions[path] = target_path
                    continue
                item['schema']['enum'] = actions
                if target_path:
                    coupled_actions[path] = target_path
            if path in support_paths:
                index = int(path.split('[', 1)[1].split(']', 1)[0])
                item['context'].update(operation='resolve_physical_support',
                    relation={key: relations[index].get(key) for key in ('subject', 'target', 'kind', 'scope')})
            if path.endswith('.target'):
                item['context']['subjects'] = [
                    {key: obj[key] for key in ('id', 'label', 'kind') if key in obj}
                    for obj in direction.get('subjects', []) if path not in support_paths or obj.get('kind') == 'prop'
                ]
            items.append(item)
    indexed = {item['path']: item for item in items}
    for action_path, target_path in coupled_actions.items():
        if action_path in indexed and target_path in indexed:
            for path in (action_path, target_path):
                indexed[path]['repairGroup'] = action_path
        else:
            for path in (action_path, target_path):
                if indexed.pop(path, None):
                    skipped_fields.append({'path': path, 'reason': 'incomplete_action_target_group'})
    repair_started = time.monotonic()
    try:
        patches = await request_missing_fields(request, job, list(indexed.values()), {}, preflight=True)
    finally:
        timings['ai_execution_preflight_repair'] = time.monotonic() - repair_started
    if skipped_fields:
        report.setdefault('repair', {'used': 0, 'status': 'skipped_no_executable_fields',
                                     'paths': [], 'applied': []}).setdefault('skippedFields', []).extend(skipped_fields)
    repair = report.get('repair', {})
    if patches:
        for path, value in list(patches.items()):
            if path.endswith('.target') and (value != 'camera' or path.startswith('relations[')):
                field = next(item for item in items if item['path'] == path)
                if value not in {row['id'] for row in field['context']['subjects']}:
                    repair.setdefault('fieldRejections', []).append({'path': path, 'reason': 'unregistered_target'})
                    del patches[path]
        for action_path, target_path in coupled_actions.items():
            confirmed_paths = {action_path, target_path}.intersection(patches)
            if not confirmed_paths:
                continue
            if len(confirmed_paths) == 2:
                candidate = apply_field_patches(direction, {target_path: patches[target_path]})
                feasible, _ = _feasible_action_replacements(indexed[action_path], candidate, {}, subjects)
                if patches[action_path] in feasible:
                    continue
            for path in confirmed_paths:
                repair.setdefault('fieldRejections', []).append(
                    {'path': path, 'reason': 'incompatible_action_target_group'})
                patches.pop(path, None)
        patches = {path: value for path, value in patches.items()
                   if apply_field_patches(direction, {path: value}) != direction}
        repair['applied'] = list(patches)
        if not patches:
            repair['revalidation'] = {'status': 'rejected', 'reason': 'no_effective_change'}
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
            repair.update(applied=[], revalidation={
                'status': 'rejected', 'errorType': type(error).__name__,
            })
        else:
            job.update(candidate_job)
            report = job['executionPreflight']
            report['repair']['revalidation'] = {'status': 'accepted', 'scope': 'execution_preflight'}
            report['patchedPaths'] = list(patches)
            report['issues'] = [row for row in report['issues']
                                if not any(repair_findings[path] == row for path in patches)]
            report['status'] = 'issues_found' if report['issues'] else 'patched_pending_measurement'
            design = candidate_design
            support_issues = []
    for issue in support_issues:
        report['issues'].append({**issue, 'kind': 'python_support_preflight', 'status': 'mismatch',
                                 'message': '실행 전 지지·이동 경로 검증 미충족'})
    if support_issues:
        report['status'] = 'issues_found'
        for issue in support_issues[:3]:
            if issue.get('reason') == 'unresolved_support_exit' and isinstance(issue.get('start'), (int, float)):
                emit('log', f"[previs-validation] 지지면을 벗어나는 경로 · {issue.get('subject', '?')} · {issue['start']:.3f}초")
    if (repair := report.get('repair')) is not None:
        emit('log', f"[previs-validation] 실행 전 보정 · {(repair.get('revalidation') or {}).get('status', repair['status'])}"
                    f" · 요청 필드 {len(repair.get('paths', []))}건 · 적용 {len(repair.get('applied', []))}건"
                    f" · 생략 {len(repair.get('skippedFields', []))}건")
    emit('log', f"[previs-validation] 실행 전 AI 검증 · {report['status']} · 문제 {len(report['issues'])}건")
    emit('checkpoint', None)
    return design
