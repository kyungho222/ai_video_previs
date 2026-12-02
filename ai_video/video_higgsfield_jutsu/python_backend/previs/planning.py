"""Existing AI direction call and bounded Python recovery; no remote scene mutations."""
import json
import time
from ..creative_policy import FRONT_CAMERA_RULE, KOREAN_ATMOSPHERE_RULE
from ..object_union import extract_prompt_hints
from ..scene_contract import legacy_plan
from ..scene_response_adapter import extract_scene_object
from ..scene_direction import direction_wire_schema
from ..scene_intent import request_sources
from .policy import DESIGN_ATTEMPT_LIMIT, PLAN_INSTRUCTIONS
from .adaptation import adapt_with_completion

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
    payload['pythonExtractedHints'] = hints
    if feedback:
        payload['executionFeedback'] = {'validationIssues': feedback,
            'instruction': 'Correct ALL listed issues together in one complete scene JSON. Preserve user intent.'}
    messages = [{'role': 'user', 'content': json.dumps(payload, ensure_ascii=False)}]
    budget = job.setdefault('designBudget', {'used': 0, 'limit': DESIGN_ATTEMPT_LIMIT})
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
                                'strict': True, 'schema': direction_wire_schema()}},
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
            adapted = await adapt_with_completion(request, response, job, source=current_request if revising else request_sources(current_request, history),
                                           duration=job['duration'], titles=job.get('scenarioTitles') or ())
            if job.get('sceneAdapterCompletion', {}).get('used'):
                completion = job['sceneAdapterCompletion']
                emit('log', f"[previs-adapter] 필수값 부분 보완 · {completion['status']} · 적용 {len(completion.get('applied', []))}개")
            value = adapted['direction']
            job['normalizedSceneDirection'] = adapted['normalized']
            job['normalizationChanges'] = adapted['changes']
            job['canonicalSceneStatus'] = 'normalized'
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
                job['rawSceneDirection'] = trace['raw']
                job['normalizedSceneDirection'] = trace['normalized']
                job['normalizationChanges'] = trace['changes']
                job['sceneAdapter'] = {'version':trace['version'], 'status':'failed'}
            issues = getattr(error, 'issues', None) or [{'path': 'scene', 'message': str(error)}]
            issue = str(error)
            job['canonicalSceneStatus'] = 'failed'
            job.setdefault('designValidation', []).append({'attempt': attempt, 'model': model,
                                                          'error': issue, 'issues': issues})
            emit('checkpoint', None)
            emit('log', '[previs-design] 검증 오류: ' + json.dumps(issues, ensure_ascii=False))
            from ..scene_recovery import recover_scene
            try:
                recovered = recover_scene(job.get('rawSceneDirection'),
                    source=current_request if revising else request_sources(current_request, history), duration=job['duration'],
                    titles=job.get('scenarioTitles') or ())
            except (ValueError, TypeError, KeyError, AttributeError) as recovery_error:
                job.setdefault('designValidation', []).append({'stage':'local_recovery',
                    'error':str(recovery_error), 'issues':getattr(recovery_error,'issues',[])})
                emit('log', '[previs-design] 실행 가능한 장면 복구 실패: ' + str(recovery_error))
                continue
            design, value = recovered['execution'], recovered['direction']
            job['designValidation'][-1]['issues'] = recovered['errors'] or issues
            job['normalizedSceneDirection'] = recovered['normalized']
            job['normalizationChanges'] = recovered['changes']
            job['canonicalSceneStatus'] = 'recovered'
            job['sceneDirection'] = value
            job.setdefault('directionAdjustments', []).extend(recovered['adjustments'])
            job['sceneAdapter'] = {'version':1, 'status':'recovered',
                'conventions':recovered['conventions'], 'normalizationChanges':recovered['changes']}
            emit('log', '[previs-design] Python 복구 후 생성 계속: ' + json.dumps({
                'issues':recovered['errors'], 'changes':recovered['changes']}, ensure_ascii=False))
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
