"""Model-neutral reuse and bounded repair policy for one persisted scene job."""
from copy import deepcopy
import hashlib
import json

SUPPLEMENT_FORMATS = frozenset(('scene_adapter_completion', 'previs_relationship_patch', 'previs_spatial_patch', 'previs_semantic_recovery'))


def _input_fingerprint(job):
    data = {key: job.get(key) for key in (
        'request', 'scenePrompt', 'duration', 'aspect', 'scenarioTitles', 'chatModel', 'baseVersion')}
    if job.get('scenarioProduction'):
        data['scenarioProduction'] = job['scenarioProduction']
    if 'generationRequest' in job:
        data['generationRequest'] = job['generationRequest']
    return hashlib.sha256(json.dumps(data, ensure_ascii=False, sort_keys=True,
                                    separators=(',', ':')).encode('utf-8')).hexdigest()


def bind_design(job):
    job.setdefault('adapterRecovery', {})['designInputFingerprint'] = _input_fingerprint(job)


def saved_semantic_context(job):
    context=job.get('scenarioProduction')
    if isinstance(context,dict):
        plan=context.get('plan')
        if isinstance(plan,dict) and plan.get('objects') and plan.get('segments'):return context
    plan=job.get('rawSemanticPlan')
    if isinstance(plan,dict) and plan.get('objects') and plan.get('segments'):
        return {'plan':deepcopy(plan),'source':'saved_semantic_candidate'}
    return None


def has_saved_candidate(job):
    return bool(job.get('remoteExecution') or job.get('sceneDesign') or job.get('rawSceneDirection')
        or job.get('composedSceneDirection') or job.get('rawSceneModelResponse') or saved_semantic_context(job))


def saved_design(job):
    """Select only this job's saved design; never a different request's baseline."""
    design = job.get('sceneExecutionDesign') if job.get('remoteExecution') else job.get('sceneDesign')
    recovery = job.setdefault('adapterRecovery', {})
    fingerprint = _input_fingerprint(job)
    if recovery.get('designInputFingerprint', fingerprint) != fingerprint:
        raise ValueError('저장 설계와 현재 입력이 다릅니다. 기존 작업을 덮어쓰지 말고 수정 작업으로 요청하세요.')
    source = 'sceneExecutionDesign' if job.get('remoteExecution') else 'sceneDesign'
    if not isinstance(design, dict) or not design:
        raw = job.get('composedSceneDirection') or job.get('rawSceneDirection')
        if not isinstance(raw, dict) or not raw:
            return None
        from ai_video.video_higgsfield_jutsu.python_backend.previs.planning.scene_recovery import recover_scene
        restored = recover_scene(raw, source=job.get('scenePrompt') or job.get('request',''),
                                 duration=job['duration'], titles=job.get('scenarioTitles') or ())
        design = restored['execution']
        job.update(sceneDesign=design, sceneDirection=restored['direction'],
                   normalizedSceneDirection=restored['normalized'], canonicalSceneStatus='recovered')
        from ai_video.video_higgsfield_jutsu.python_backend.contracts.scene_contract import legacy_plan
        job['plan']=legacy_plan(design)
        job['pipeline']={'version':'direction-v2','model':job.get('chatModel')}
        job['sceneReferenceRecovery']=restored.get('referenceIntegrity') or {}
        job.setdefault('directionAdjustments',[]).extend(restored['adjustments'])
        job.setdefault('normalizationChanges',[]).extend(restored['changes'])
        source = 'rawSceneDirection_recovered'
    # Legacy job checkpoints are scoped by job ID. Bind on first reuse without
    # consulting other jobs or guessing similarity from the natural-language text.
    recovery['designInputFingerprint'] = fingerprint
    recovery['reuse'] = {'status': 'saved_design',
                         'source': source}
    return design


def supplement_budget(job):
    """Snapshot legacy counters before stage helpers replace their audit rows."""
    legacy = (int(bool(job.get('sceneAdapterCompletion', {}).get('used')))
              + int(bool(job.get('relationshipRepair', {}).get('used')))
              + int(bool(job.get('spatialPatchAudit', {}).get('status') in ('requested', 'applied', 'no_effect'))))
    recovery = job.setdefault('adapterRecovery', {})
    budget = recovery.setdefault('supplementBudget', {'used': legacy, 'limit': 1, 'attempts': []})
    budget['limit'] = 1
    return budget


def claim_supplement(job, stage):
    """Charge before sending, including failed or unconfirmed provider calls."""
    budget = supplement_budget(job)
    recovery = job['adapterRecovery']
    if budget['used'] >= budget['limit']:
        recovery['blockedSupplement'] = {'stage': stage, 'reason': 'shared_budget_exhausted'}
        raise ValueError('어댑터 공통 AI 부분 보완 한도 1회를 사용했습니다. 저장 설계를 유지하고 추가 호출을 중단합니다.')
    budget['used'] += 1
    budget['attempts'].append({'stage': stage, 'status': 'claimed'})


def execution_failure(job, error):
    """Preserve evidence; a committed bad result is not an invitation to replan."""
    issues = getattr(error, 'issues', None) or job.get('requiredExecutionValidation', {}).get('issues') or []
    completed = job.get('remoteExecution', {}).get('status') == 'completed'
    blocking = completed and (any(i.get('severity') == 'core' for i in issues)
                              or job.get('requiredExecutionValidation', {}).get('blocking') is True)
    job['executionRecovery'] = {
        'status': 'partial_repair_required' if blocking else 'execution_resume_required',
        'projectId': job.get('sceneProjectId'), 'issues': deepcopy(issues),
        'error': str(error), 'fullRebuilds': 0, 'additionalAiCalls': 0,
        'resultFingerprint': _result_fingerprint(job) if blocking else None,
    }


def _result_fingerprint(job):
    execution = job.get('remoteExecution') or {}
    operation = execution.get('lastOperation') or {}
    value = [execution.get('fingerprint'), execution.get('projectId'),
             execution.get('revision'), execution.get('sequence'), operation.get('id')]
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode('utf-8')).hexdigest()


def camera_evidence_refresh_needed(job):
    """Only migrate missing camera proof; never retry a measured violation."""
    runtime=(job.get('serverSceneCorrection') or {}).get('runtime') or {}
    issues=(job.get('requiredExecutionValidation') or {}).get('issues') or []
    requirements={r.get('id'):r for r in (job.get('sceneDirection') or {}).get('requirements',[])}
    return bool(job.get('sceneProjectId') and job.get('remoteExecution',{}).get('status')=='completed'
        and job.get('sceneExecutionDesign') is not None and not job.get('cameraEvidenceRecovery',{}).get('attempted')
        and runtime.get('spatialValidation',{}).get('passed') is True
        and runtime.get('screenComposition',{}).get('version',0)<4 and issues
        and all(i.get('kind')=='required_execution_evidence_missing'
                and requirements.get(i.get('requirementId'),{}).get('kind')=='camera' for i in issues))


def overlap_repair_needed(job):
    """A bounded geometry patch, with uncertain mutations reconciled in place."""
    audit = job.get('overlapPartialRecovery') or {}
    if audit.get('attempted'):
        return audit.get('status') in ('submitted', 'awaiting_reconciliation')
    runtime = (job.get('serverSceneCorrection') or {}).get('runtime') or {}
    issues = (job.get('executionRecovery') or {}).get('issues') or job.get('requiredExecutionValidation',{}).get('issues') or (runtime.get('overlapRecovery') or {}).get('unresolved') or []
    kinds = {'unintended_overlap', 'object_collision', 'body_overlap', 'body_prop_penetration', 'swept_object_collision'}
    return bool(job.get('sceneProjectId') and job.get('sceneExecutionDesign')
        and job.get('remoteExecution', {}).get('status') == 'completed' and issues
        and any(row.get('kind') in kinds for row in issues))


def camera_repair_needed(job):
    """One bounded patch of a completed project; uncertain calls reconcile."""
    audit=job.get('cameraPartialRecovery') or {}
    if audit.get('attempted'):return audit.get('status') in ('submitted','awaiting_reconciliation')
    if overlap_repair_needed(job):return False
    issues=(job.get('executionRecovery') or {}).get('issues') or (job.get('requiredExecutionValidation') or {}).get('issues') or []
    requirements={r.get('id'):r for r in (job.get('sceneDirection') or {}).get('requirements',[])}
    return bool(job.get('sceneProjectId') and job.get('sceneExecutionDesign')
        and job.get('remoteExecution',{}).get('status')=='completed' and issues
        and any(i.get('kind')=='required_camera_framing' or
            i.get('kind') in ('required_execution_violation','required_execution_evidence_missing')
            and requirements.get(i.get('requirementId'),{}).get('kind')=='camera' for i in issues))


def next_python_repair(job):
    """Reconcile pending mutations first, then placement before camera fitting."""
    for kind,key in (('overlap','overlapPartialRecovery'),('camera','cameraPartialRecovery')):
        if (job.get(key) or {}).get('status') in ('submitted','awaiting_reconciliation'):return kind
    if overlap_repair_needed(job):return 'overlap'
    if camera_repair_needed(job):return 'camera'
    return None


def validation_refresh_needed(job):
    """Changed code remeasures committed geometry, never replays mutations."""
    from ai_video.video_higgsfield_jutsu.python_backend.previs.execution.remote_scene_program import runtime_dependency_fingerprint
    execution=job.get('remoteExecution') or {};current=runtime_dependency_fingerprint()
    audit=job.get('executionRevalidation') or {}
    if audit.get('runtimeFingerprint')==current and audit.get('attempted'):
        return audit.get('status') in ('prepared','submitted','awaiting_reconciliation')
    return bool(job.get('sceneProjectId') and job.get('sceneExecutionDesign')
        and execution.get('status')=='completed' and execution.get('runtimeFingerprint')!=current)


def ensure_resume_allowed(job):
    if validation_refresh_needed(job) or camera_repair_needed(job) or camera_evidence_refresh_needed(job) or overlap_repair_needed(job):return
    recovery = job.get('executionRecovery') or {}
    if (job.get('remoteExecution', {}).get('status') == 'completed'
            and recovery.get('status') == 'partial_repair_required'
            and recovery.get('resultFingerprint') == _result_fingerprint(job)):
        raise ValueError('동일 실행 결과에서 필수 조건 위반이 확인됐습니다. 객체·동작·카메라 부분 보정 후 재개해야 합니다. 전체 AI 설계를 반복하지 않았습니다.')


def rebuild_failed_code(job, emit):
    """Regenerate owned code after an update, only before any functional commit.

    Preserve the old project and receipts. A fresh execution project avoids
    touching unknown in-memory effects of a terminal failed Python operation.
    """
    from ai_video.video_higgsfield_jutsu.python_backend.previs.execution.remote_scene_program import runtime_dependency_fingerprint
    current=runtime_dependency_fingerprint();execution=job.get('remoteExecution') or {}
    audit=job.setdefault('executionCodeRecovery',{'history':[]})
    if (execution.get('status')!='failed' or execution.get('runtimeFingerprint')==current
            or not job.get('sceneExecutionDesign') or any(r.get('runtimeFingerprint')==current for r in audit['history'])):return False
    steps=execution.get('steps') or []
    if not steps or any(r.get('status') in ('submitted','unknown') or
            any(a.get('status') in ('submitted','unknown') for a in r.get('attempts',[])) for r in steps):return False
    if any(r.get('status')=='completed' and r.get('phase') in ('scene','objects','motion','camera','validation') for r in steps):return False
    audit['history'].append({'runtimeFingerprint':current,'projectId':job.get('sceneProjectId'),
        'previousExecution':deepcopy(execution),'additionalAiCalls':0,'status':'recompile_saved_design_in_new_project'})
    job['sceneDesign']=deepcopy(job['sceneExecutionDesign'])
    job.pop('remoteExecution',None);job.pop('sceneProjectId',None);job.pop('finalization',None)
    emit('log','[previs-recovery] 코드 변경된 실패 작업 · 저장 설계 재사용 · 이전 프로젝트 보존 · 추가 AI 호출 없음')
    emit('checkpoint',None)
    return True


def select_repair_model(job):
    """Use configured shared fallback only for repeated recorded semantic failures."""
    primary=job.get('chatModel')
    failures=(job.get('adapterRecovery') or {}).get('designFailures') or []
    count=sum(1 if row.get('fingerprint') else row.get('occurrences',1) for row in failures
              if row.get('category')=='semantic' and row.get('model')==primary and row.get('status')!='candidate_recovered')
    if count>=2:
        from ai_video.model_gateway.routing import FALLBACK_MODEL
        if primary!=FALLBACK_MODEL:return FALLBACK_MODEL,'repeated_semantic_failure'
    return primary,'selected_model'


def begin_model_request(job, path, body):
    """Job-scoped logical call dedupe independent of replaceable stage audits."""
    fingerprint=hashlib.sha256(json.dumps([path,body],ensure_ascii=False,sort_keys=True,separators=(',',':')).encode()).hexdigest()
    recovery=job.setdefault('adapterRecovery',{})
    records=recovery.setdefault('modelRequests',[])
    if any(row.get('fingerprint')==fingerprint for row in records):
        recovery['duplicateModelRequest']={'fingerprint':fingerprint,'status':'blocked','additionalAiCalls':0}
        raise ValueError('동일 입력의 AI 요청을 이미 실행했습니다. 저장 결과와 오류를 재사용하고 반복 호출하지 않습니다.')
    row={'fingerprint':fingerprint,'kind':body.get('text',{}).get('format',{}).get('name') or path,
         'model':body.get('model'),'status':'submitted','providerUsageRows':0,'inputTokens':None,'outputTokens':None}
    records.append(row)
    if row['kind'] in SUPPLEMENT_FORMATS:
        recovery.setdefault('repairModelDecision',{}).update(model=body.get('model'),called=True)
    return row


def stabilization_metrics(job):
    """Keep candidate preservation, measured fulfilment and repair effort separate."""
    ledger=job.get('requirementLedger') or {}
    required=[r for r in ledger.get('requirements',[]) if r.get('sourceVerified') and r.get('priority')=='required' and r.get('stage') in ('previs','common')]
    fulfilled=sum(r.get('validationStatus')=='fulfilled' for r in required)
    deferred=sum(r.get('validationStatus') in ('deferred','not_applicable') for r in required)
    records=(job.get('adapterRecovery') or {}).get('modelRequests') or []
    def reported(key):
        values=[r[key] for r in records if type(r.get(key)) in (int,float)]
        return sum(values) if values else None
    repairs=[r for r in records if r.get('kind') in SUPPLEMENT_FORMATS]
    runtime=(job.get('serverSceneCorrection') or {}).get('runtime') or {}
    reports=[r for key in ('overlapRecovery','cameraRecovery') if isinstance((r:=runtime.get(key)),dict) and (r.get('changes') or r.get('hidden') or r.get('unresolved'))]
    verified=sum(r.get('passed') is True for r in reports)
    inventory=(job.get('sourceRequirementValidation') or ledger.get('sourceInventory') or {}).get('checks',[])
    present=sum(r.get('validationStatus')=='candidate_present' for r in inventory)
    result={'version':1,'semanticCoverage':'partial; not a full intent-certification score',
        'candidatePreservation':{'eligible':len(inventory),'preserved':present,'rate':present/len(inventory) if inventory else None,'executionConfirmed':False},
        'intentFulfillment':{'eligible':len(required),'fulfilled':fulfilled,'deferredOrNotApplicable':deferred,'rate':fulfilled/len(required) if required else None,'basis':'source_verified_requirement_ledger'},
        'automaticRecovery':{'attempted':len(reports),'verified':verified,'rate':verified/len(reports) if reports else None,'basis':'evaluated_runtime_reports'},
        'additionalAi':{'logicalRequests':len(repairs),'allLogicalRequests':len(records),'share':len(repairs)/len(records) if records else None,
            'requestsWithoutUsage':sum(not r.get('providerUsageRows') or r.get('inputTokens') is None or r.get('outputTokens') is None for r in records),'tokenCoverage':'reported_provider_usage_only',
            'providerUsageRows':sum(r.get('providerUsageRows',0) for r in records),'inputTokens':reported('inputTokens'),'outputTokens':reported('outputTokens')},
        'implementationStatus':'core_unresolved' if job.get('requiredExecutionValidation',{}).get('blocking') else
            'skeleton_with_deferred_details' if job.get('requiredExecutionValidation',{}).get('deferred') or job.get('sceneAdapter',{}).get('expressionStatus')=='skeleton_with_deferred_details' else
            'measured_candidate' if runtime.get('spatialValidation',{}).get('passed') is True else 'not_measured'}
    return result


def record_design_failure(job,error,*,phase,model=None):
    """Keep a bounded, fingerprinted audit; never translate failure to success."""
    from ai_video.video_higgsfield_jutsu.python_backend.contracts.requirement_ledger import extract_source_requirements
    selected_model=model or job.get('chatModel')
    issues=deepcopy(getattr(error,'issues',[]) or [])
    text=str(error)
    category=('transient' if phase=='transport' else 'format' if any(i.get('message')=='required field missing' for i in issues)
              or any(word in text.lower() for word in ('json','required field missing','배열','자료형'))
              else 'implementation' if phase=='execution' else 'semantic')
    source=str((job.get('request') if job.get('baseSnapshot') else job.get('scenePrompt') or job.get('request')) or '')
    job['sourceRequirements']=extract_source_requirements(source,job.get('assets') or [])
    recovery=job.setdefault('adapterRecovery',{})
    signature=hashlib.sha256(json.dumps({'input':_input_fingerprint(job),'phase':phase,
        'model':selected_model,'issues':issues,'error':text},ensure_ascii=False,sort_keys=True).encode()).hexdigest()
    failures=recovery.setdefault('designFailures',[])
    previous=next((r for r in failures if r.get('fingerprint')==signature),None)
    if previous:previous['occurrences']+=1
    else:failures.append({'fingerprint':signature,'phase':phase,'category':category,'model':selected_model,
        'occurrences':1,'issues':issues,'error':text,'status':'unresolved','executionConfirmed':False})
    model,reason=select_repair_model(job)
    recovery['repairModelDecision']={'model':model,'reason':reason,'called':False,
        'policy':'one_shared_partial_supplement; no_full_design_loop'}
    job['directVideoHandoff']={'version':1,'status':'not_ready','previsImplemented':False,
        'sourceRequest':source,'sourceRequirements':deepcopy(job['sourceRequirements']),
        'startImagePolicy':'single_start_frame','additionalAiCalls':0,
        'blockers':['existing_video_route_requires_previs_source','start_image_and_asset_bindings_require_validation'],
        'policy':'do_not_auto_submit_paid_video_or_certify_missing_previs',
        'candidateAvailable':bool(source.strip())}
    return failures[-1] if previous is None else previous
