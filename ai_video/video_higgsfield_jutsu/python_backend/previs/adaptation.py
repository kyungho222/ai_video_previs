"""Common semantic adapter entry points and Python execution preparation."""
import json
from ..scene_correction import correct_scene
from ..scene_relations import RelationError, prioritize_relations, normalize_relation_references
from ..scene_contract import validate_scene
from ..scene_state import resolve_initial_states, resolve_scene_state
from ..scene_direction import camera_target_diagnostics
from ..common_scene_adapter import prepare_scene_execution, retain_spatial_context
from ..scene_adapter_completion import adapt_with_completion

def prepare_execution(design, job, emit):
    scene_count = None if job.get('pipeline', {}).get('version') == 'direction-v2' else len(job.get('scenarioTitles') or []) or None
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
        from ..scene_adapter_completion import reserve_source_scene_windows
        expected=reserve_source_scene_windows({'direction':job['sceneDirection'],'execution':expected,'adjustments':[]},
            job.get('scenePrompt') or job.get('request',''),job['duration'])['execution']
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
    design=validate_scene(design,job['duration'],scene_count)
    job['sceneAdapter']['executionIntegrity']=audit_execution_fields(expected,design,
        [prepared['correction'],prepared['sceneState'],prepared['relationQuality']],job.get('scenePrompt') or job.get('request',''))
    return design


def correction_has_environment(correction):
    return any(c.get('environmentType') for c in correction.get('changes',[]))
