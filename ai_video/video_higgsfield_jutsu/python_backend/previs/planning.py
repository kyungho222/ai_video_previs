"""Existing AI direction call and bounded Python recovery; no remote scene mutations."""
import json
import logging
import time
import hashlib
from ..creative_policy import FRONT_CAMERA_RULE, KOREAN_ATMOSPHERE_RULE
from ..object_union import (extract_prompt_hints, build_object_registry,
                           bind_object_registry, verify_execution_registry, recover_registered_objects)
from ..scene_contract import legacy_plan
from ..scene_response_adapter import extract_scene_object
from ..scene_direction import direction_wire_schema
from ..scene_intent import request_sources
from .policy import DESIGN_ATTEMPT_LIMIT, PLAN_INSTRUCTIONS
from .adaptation import adapt_with_completion
from copy import deepcopy
from ..previs_diagnostics import validation_issue_details


def _record_validation_warning(job, report, stage, emit):
    if not report.get('issues'):
        return
    warning={'stage':stage,'status':'warning','issues':deepcopy(report['issues']),
             'deferredActions':deepcopy(report.get('deferredActions',[])),
             'deferredOwnership':deepcopy(report.get('deferredOwnership',[]))}
    if warning not in job.setdefault('pythonValidationWarnings',[]):
        job['pythonValidationWarnings'].append(warning)
    if emit:
        emit('log','[previs-validation] 검증 미충족 기록 · 생성 계속: '+json.dumps(warning,ensure_ascii=False))


def _verify_execution(execution, job, emit):
    report=verify_execution_registry(execution,job['objectRegistry'],warning_only=True)
    _record_validation_warning(job,report,'execution_registry',emit)


def _registered_direction(value, job, source, *, stage='registry',emit=None, warning_only=False):
    registry = job['objectRegistry']
    def record(report):
        previous=job.get('objectRegistryValidation',{})
        encoded=json.dumps(value,ensure_ascii=False,sort_keys=True,default=str).encode('utf-8')
        report.update(diagnosticVersion='registry-recovery-log-v1',jobId=job.get('id'),stage=stage,
            checkIndex=len(previous.get('checks',[]))+1,timestamp=time.time(),
            codeLocation='object_union.bind_object_registry',inputHash=hashlib.sha256(encoded).hexdigest(),
            sourceHash=hashlib.sha256(str(source).encode('utf-8')).hexdigest(),
            sourceReference='scenePrompt' if source==job.get('scenePrompt') else 'request' if source==job.get('request') else 'caller_supplied_source',
            detailSnapshot='after_id_binding_and_local_role_repair',
            requestedModel=job.get('chatModel'),responseModel=(job.get('rawSceneModelResponse') or {}).get('model'),
            budgets={k:{f:(job.get(k) or {}).get(f) for f in ('used','limit','status') if f in (job.get(k) or {})}
                     for k in ('designBudget','runtimeRepairDesignBudget','sceneAdapterCompletion')})
        job['objectRegistryValidation']={**report,'checks':[*previous.get('checks',[]),deepcopy(report)],
            'recoveryAttempts':previous.get('recoveryAttempts',[])}
        if emit:
            issue_count = len(report['issues'])
            repair_count = len(report.get('normalizationChanges', []))
            status = '정상' if report.get('status') == 'validated' and not issue_count else report.get('status', '확인 필요')
            emit('log', f"[previs-registry] 검사 · {stage} · {status} · "
                 f"문제 {issue_count}건 · 보정 {repair_count}건")
            logging.getLogger('uvicorn.error').debug(
                'job=%s [previs-registry] 검사 상세 · %s', job.get('id'),
                json.dumps(report, ensure_ascii=False))
            for detail in report.get('issueDetails',[]):
                emit('log','[previs-registry] 불일치 · '+json.dumps({'stage':stage,**detail},ensure_ascii=False))
            for candidate in report.get('candidates',[]):
                if candidate['status']=='unresolved':
                    emit('log','[previs-registry] 객체 등록 거부 · '+json.dumps({k:candidate.get(k)
                        for k in ('id','label','kind','evidenceKind','validationChecks')},ensure_ascii=False))
            trace=report.get('actionRecovery',{})
            if trace.get('decisions') or trace.get('omitted'):
                emit('log','[previs-registry] 행동 복구 판단 · '+json.dumps({'stage':stage,
                    'decisions':trace.get('decisions',[])[:16],'storedDecisionCount':len(trace.get('decisions',[])),
                    'consoleOmitted':max(0,len(trace.get('decisions',[]))-16),'omitted':trace.get('omitted',0),
                    'details':'objectRegistryValidation.checks[].actionRecovery'},ensure_ascii=False))
    try:
        result, report = bind_object_registry(value, registry, source, warning_only=warning_only)
    except (ValueError, TypeError) as error:
        if getattr(error, 'object_registry_report', None):
            record(error.object_registry_report)
        raise
    record(report)
    _record_validation_warning(job,report,stage,emit)
    if report.get('normalizationChanges'):
        job.setdefault('directionAdjustments', []).extend(deepcopy(report['normalizationChanges']))
    for proposal in report['candidates']:
        if proposal['status'] == 'source_evidence_checked':
            registry['objects'].append({'id':proposal['id'],'kind':proposal['kind'],
                'label':proposal['label'],'role':None,'required':True,
                'source':'validated_proposal','assetIds':[]})
            registry['candidateIds'].remove(proposal['id'])
    return result

async def plan_scene(request, job, history, emit, *, feedback=None):
    model = job['chatModel']
    current_request = job.get('request', '')
    context = [item for item in history[-6:] if not (
        item.get('role') == 'user' and item.get('content', '').strip() == current_request.strip())]
    payload = {'request': job.get('request', ''), 'duration': job['duration'], 'aspect': job['aspect'],
               'scenarioTitles': job.get('scenarioTitles', []), 'history': context,
               'baseline': job.get('sceneDirection') or (job.get('baseSnapshot') or {}).get('sceneDirection')
                   or job.get('sceneDesign') or (job.get('baseSnapshot') or {}).get('sceneDesign')}
    revising=bool(job.get('baseSnapshot'))
    if revising:
        executed=(job['baseSnapshot'].get('sceneDesign') or {}).get('subjects',[])
        authored={s['id']:s for s in (payload.get('baseline') or {}).get('subjects',[])}
        actual_overrides=[{'id':s['id'],**{key:s[key] for key in ('size','position','yaw')
                            if key in s and s.get(key)!=authored.get(s['id'],{}).get(key)}}
                          for s in executed]
        actual_overrides=[s for s in actual_overrides if len(s)>1]
        payload['revision']={'sourceJobId':job['baseSnapshot'].get('id'), 'baseVersion':job.get('baseVersion'),
                             'latestRequest':current_request,
                             'executedObjectOverrides':actual_overrides,
                             'rule':'Return the complete revised scene. Apply requested object removals and changes to actions, staging, camera and timing. Preserve unrelated baseline details. Latest request supersedes old constraints.'}
    hints = extract_prompt_hints(current_request if revising else job.get('scenePrompt') or current_request)
    job['pythonPromptHints'] = hints
    # Identity facts are owned by the registry, not repeated as competing hints.
    payload['pythonExtractedHints'] = {key:value for key,value in hints.items() if key not in ('people','objects')}
    registry_source = current_request if revising else job.get('scenePrompt') or current_request
    if not job.get('objectRegistry'):
        job['objectRegistry'] = build_object_registry(registry_source, baseline=payload.get('baseline'), assets=job.get('assets') or ())
    payload['objectRegistry'] = job['objectRegistry']
    emit('log', f"[previs-registry] 객체 확정 {len(job['objectRegistry']['objects'])}개 · 추가 후보는 원문 근거 검증 후 등록")
    emit('checkpoint', None)
    from ..scene_intent import source_scene_sections
    cards=source_scene_sections(job.get('scenePrompt') or current_request) if not revising else []
    if cards:payload['sourceCards']=[{'card':i,'heading':s['heading']} for i,s in enumerate(cards)]
    if feedback:
        payload['executionFeedback'] = {'validationIssues': feedback,
            'instruction': 'Correct ALL listed issues together in one complete scene JSON. Preserve user intent, registered object IDs, source-card order, duration and unaffected actions. Use measured failures as evidence; do not delete requirements to pass validation.'}
    messages = [{'role': 'user', 'content': json.dumps(payload, ensure_ascii=False)}]
    budget_key='runtimeRepairDesignBudget' if feedback else 'designBudget'
    budget = job.setdefault(budget_key, {'used': 0, 'limit': DESIGN_ATTEMPT_LIMIT})
    budget['limit'] = DESIGN_ATTEMPT_LIMIT
    while budget['used'] < DESIGN_ATTEMPT_LIMIT:
        budget['used'] += 1
        attempt = budget['used']
        emit('log', f'[previs-design] AI 장면 설계 {attempt}/{DESIGN_ATTEMPT_LIMIT} · 모델 {model}')
        design_started=time.monotonic()
        response = await request('responses', {
            'model': model, 'instructions': PLAN_INSTRUCTIONS + '\n' + KOREAN_ATMOSPHERE_RULE + '\n' + FRONT_CAMERA_RULE,
            'input': messages,
            'text': {'format': {'type': 'json_schema', 'name': 'previs_scene_design',
                                'strict': True, 'schema': direction_wire_schema(source=registry_source, object_registry=job['objectRegistry'])}},
        }, stage_label='프리비즈 장면 설계')
        job.setdefault('pipelineTiming',{})['ai_design']=time.monotonic()-design_started
        adapter_started=time.monotonic()
        job['rawSceneModelResponse'] = response
        if any(p.get('type') == 'refusal' for o in response.get('output', []) for p in o.get('content', [])):
            raise RuntimeError('선택 모델의 안전 정책으로 장면 설계가 거절되었습니다.')
        value = None
        try:
            value = extract_scene_object(response)
            job['rawSceneDirection'] = value
            registered = _registered_direction(value, job, registry_source,stage='raw_registry',emit=emit,warning_only=True)
            adapted = await adapt_with_completion(request, {**response, 'structuredContent':registered}, job, source=current_request if revising else request_sources(current_request, history),
                                           duration=job['duration'], titles=job.get('scenarioTitles') or ())
            if job.get('sceneAdapterCompletion', {}).get('used'):
                completion = job['sceneAdapterCompletion']
                emit('log', f"[previs-adapter] 필수값 부분 보완 · {completion['status']} · 적용 {len(completion.get('applied', []))}개")
            value = adapted['direction']
            value = _registered_direction(value, job, registry_source,stage='adapted_registry',emit=emit,warning_only=True)
            _verify_execution(adapted['execution'],job,emit)
            job['normalizedSceneDirection'] = adapted['normalized']
            job['normalizationChanges'] = adapted['changes']
            job['canonicalSceneStatus'] = 'recovered' if adapted.get('errors') else 'normalized'
            job.setdefault('directionAdjustments', []).extend(adapted['adjustments'])
            job['lastSceneDesignCandidate'] = value
            job['lastSceneDirectionCandidate'] = value
            design = adapted['execution']
            job['sceneDirection'] = value
            job['sceneAdapter'] = {'version': adapted['version'], 'conventions': adapted['conventions'],
                                   'normalizationChanges': adapted['changes'], 'status': 'authored_ready'}

        except (ValueError, TypeError, KeyError, AttributeError) as error:
            trace = getattr(error, 'scene_adapter_trace', None)
            if trace:
                if not isinstance(job.get('rawSceneDirection'),dict):job['rawSceneDirection'] = trace['raw']
                job['normalizedSceneDirection'] = trace['normalized']
                job['normalizationChanges'] = trace['changes']
                job['sceneAdapter'] = {'version':trace['version'], 'status':'failed'}
            issues = getattr(error, 'issues', None) or [{'path': 'scene', 'message': str(error)}]
            issue = str(error)
            job['canonicalSceneStatus'] = 'failed'
            job.setdefault('designValidation', []).append({'attempt': attempt, 'model': model,
                'error': issue, 'issues': issues,
                'issueDetails':deepcopy(getattr(error,'object_registry_report',{}).get('issueDetails'))
                    or validation_issue_details((trace or {}).get('direction') or value,issues,job['objectRegistry'])})
            emit('checkpoint', None)
            emit('log', '[previs-design] 검증 오류: ' + json.dumps(issues, ensure_ascii=False))
            from ..scene_recovery import recover_scene
            recovery_audit={'stage':'registry_recovery','status':'started','timestamp':time.time(),'limit':128,'decisions':[],'omitted':0}
            job.setdefault('objectRegistryValidation',{}).setdefault('recoveryAttempts',[]).append(recovery_audit)
            recovery_input=None
            try:
                recovery_input,registry_changes = recover_registered_objects(
                    job.get('rawSceneDirection'),job['objectRegistry'],registry_source,diagnostics=recovery_audit)
                recovery_input = _registered_direction(recovery_input, job, registry_source,stage='recovery_registry',emit=emit,warning_only=True)
                if registry_changes:
                    job.setdefault('directionAdjustments',[]).extend(deepcopy(registry_changes))
                    job.setdefault('designValidation',[]).append({'stage':'registry_recovery',
                        'changes':deepcopy(registry_changes),'status':'revalidated'})
                if getattr(error,'object_registry_report',None):
                    # A repaired registry now enters the same structural and
                    # semantic adapter as a normal response, with its existing
                    # single completion budget; never bypass that pass.
                    recovered = await adapt_with_completion(request,{'structuredContent':recovery_input},job,
                        source=current_request if revising else request_sources(current_request,history),
                        duration=job['duration'],titles=job.get('scenarioTitles') or ())
                else:
                    recovered = recover_scene(recovery_input,
                        source=current_request if revising else request_sources(current_request, history), duration=job['duration'],
                        titles=job.get('scenarioTitles') or ())
                _registered_direction(recovered['direction'], job, registry_source,stage='recovered_registry',emit=emit,warning_only=True)
                _verify_execution(recovered['execution'],job,emit)
                recovery_audit['status']='revalidated'
            except (ValueError, TypeError, KeyError, AttributeError) as recovery_error:
                recovery_audit.update(status='revalidated_failed',errorType=type(recovery_error).__name__,error=str(recovery_error))
                job.setdefault('designValidation', []).append({'stage':'local_recovery',
                    'error':str(recovery_error), 'issues':getattr(recovery_error,'issues',[]),
                    'issueDetails':deepcopy(getattr(recovery_error,'object_registry_report',{}).get('issueDetails'))
                        or validation_issue_details(recovery_input,getattr(recovery_error,'issues',[]),job['objectRegistry'])})
                emit('log', '[previs-design] 실행 가능한 장면 복구 실패: ' + str(recovery_error))
                continue
            finally:
                recovery_audit['finishedAt']=time.time()
                emit('log','[previs-registry] 복구 판단 · '+json.dumps({
                    'stage':recovery_audit['stage'],'status':recovery_audit['status'],
                    'decisions':recovery_audit['decisions'][:16],'storedDecisionCount':len(recovery_audit['decisions']),
                    'consoleOmitted':max(0,len(recovery_audit['decisions'])-16),'omitted':recovery_audit['omitted'],
                    'details':'objectRegistryValidation.recoveryAttempts'},ensure_ascii=False))
            design, value = recovered['execution'], recovered['direction']
            job.setdefault('designValidation',[]).append({'stage':'local_recovery',
                'status':'recovered','issues':deepcopy(recovered.get('errors') or issues)})
            job['normalizedSceneDirection'] = recovered['normalized']
            job['normalizationChanges'] = recovered['changes']
            job['canonicalSceneStatus'] = 'recovered'
            job['sceneDirection'] = value
            job.setdefault('directionAdjustments', []).extend(recovered['adjustments'])
            job['sceneAdapter'] = {'version':1, 'status':'recovered',
                'conventions':recovered['conventions'], 'normalizationChanges':recovered['changes']}
            emit('log', '[previs-design] Python 복구 후 생성 계속: ' + json.dumps({
                'issues':recovered.get('errors',[]), 'changes':recovered['changes']}, ensure_ascii=False))
        finally:
            job.setdefault('pipelineTiming',{})['normalization_and_recovery']=time.monotonic()-adapter_started
        job['sceneDesign'] = design
        job['plan'] = legacy_plan(design)
        job['pipeline'] = {'version': 'direction-v2', 'model': model}
        if job.get('normalizationChanges'):
            emit('log', '[previs-normalization] ' + json.dumps(job['normalizationChanges'], ensure_ascii=False))
        if job.get('sceneAdapterCompletion'):
            emit('log', '[previs-adapter-diagnostics] ' + json.dumps(job['sceneAdapterCompletion'], ensure_ascii=False))
        if job.get('designValidation'):
            emit('log', '[previs-validation-history] ' + json.dumps(job['designValidation'], ensure_ascii=False))
        emit('checkpoint', None)
        emit('log', '[previs-design] 장면 설계 검증 완료 · Python 실행 준비')
        return design
    failures = job.get('designValidation') or []
    detail = failures[-1].get('error', '알 수 없는 형식 오류') if failures else '알 수 없는 형식 오류'
    emit('checkpoint', None)
    raise RuntimeError('장면 정규화·실행 검증 실패: ' + str(detail))
