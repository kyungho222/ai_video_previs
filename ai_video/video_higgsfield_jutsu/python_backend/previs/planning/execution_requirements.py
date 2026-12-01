"""Required structure must have measured evidence; final presentation is forwarded."""
from ai_video.video_higgsfield_jutsu.python_backend.contracts.requirement_ledger import build_requirement_ledger


def required_execution_issues(direction,design,runtime,source):
    ledger=build_requirement_ledger(direction,design,runtime,source)
    kinds={'object','spatial','action','interaction','continuity','time','camera','visibility'}
    issues=[]
    for row in ledger['requirements']:
        if (row.get('stage') not in ('previs','common') or row.get('priority')!='required'
                or row.get('kind') not in kinds or not row.get('sourceVerified')):continue
        if row['validationStatus']!='fulfilled':
            issues.append(dict(kind='required_execution_evidence_missing' if row['validationStatus']=='unverified' else 'required_execution_violation',
                requirementId=row['id'],objects=row.get('subjects',[]),severity='core',
                validationStatus=row['validationStatus'],evidence=row.get('evidence',[])))
    return issues


def split_deferred_expression_issues(issues, expressions, direction):
    """Defer missing articulation evidence, never a proven or structural violation."""
    affected = {row['objectId'] for row in expressions if isinstance(row, dict) and isinstance(row.get('objectId'), str)}
    requirements = {row['id']: row for row in (direction or {}).get('requirements', [])
                    if isinstance(row, dict) and isinstance(row.get('id'), str)}
    blocking, deferred = [], []
    for issue in issues:
        requirement = requirements.get(issue.get('requirementId'), {})
        objects = set(issue.get('objects') or requirement.get('subjects') or [])
        permitted = (issue.get('kind') == 'required_execution_evidence_missing'
                     and requirement.get('kind') in ('action', 'interaction')
                     and bool(objects) and objects <= affected)
        (deferred if permitted else blocking).append(issue)
    return blocking, deferred


def split_unsupported_requirement_issues(issues, direction):
    """A missing action selector is an authoring diagnostic, not measured failure.

    Only null/empty action values qualify. Supported checks missing runtime
    evidence and all proven violations remain blocking.
    """
    requirements = {r.get('id'): r for r in (direction or {}).get('requirements', []) if isinstance(r, dict)}
    blocking, warnings = [], []
    for issue in issues:
        row = requirements.get(issue.get('requirementId'), {})
        if (issue.get('kind') == 'required_execution_evidence_missing'
                and row.get('kind') in ('action', 'interaction') and row.get('value') in (None, '')):
            warnings.append({**issue, 'reason': 'missing_action_validation_value',
                             'originalRequirement': row.copy(), 'status': 'unverified',
                             'handling': 'warning_and_forward_user_intent'})
        else:
            blocking.append(issue)
    return blocking, warnings


async def refresh_camera_evidence(client, job, emit, invoke):
    """Remeasure the existing scene once, without changing objects or animation."""
    from copy import deepcopy
    import json
    from ai_video.video_higgsfield_jutsu.python_backend.previs.execution.remote_scene_program import compile_native_program, select_dependencies
    from ai_video.video_higgsfield_jutsu.python_backend.previs.execution.scene_result_transport import unpack_scene_result, pack_scene_result
    from ai_video.video_higgsfield_jutsu.python_backend.previs.execution.remote_tools import tool_kind
    design=job['sceneExecutionDesign']
    runtime=job['serverSceneCorrection']['runtime']
    names={key:row['rootName'] for key,row in runtime['objectPositions'].items()}
    driver=('import bpy, json\n_scene_plan=json.loads('+repr(json.dumps(design))+')\n'
        +'_names=json.loads('+repr(json.dumps(names))+')\n'
        +'_rigs={}\n'
        +'for ident,name in _names.items():\n'
        +' root=bpy.data.objects.get(name)\n'
        +' if root is None:raise ValueError("Missing existing object: "+ident)\n'
        +' _rigs[ident]={"root":root,"parts":{o.name:o for o in [root,*root.children_recursive] if o.type=="MESH"}}\n'
        +'result=pack_scene_result({"screenComposition":_scene_capture_composition(bpy.context.scene,_rigs,_scene_plan)})\n')
    program=compile_native_program(design,job['duration'],job['aspect'])
    code=select_dependencies(program['library'],driver)+'\n'+driver
    if len(code.encode('utf-8'))>256*1024:raise ValueError('Camera evidence query exceeds native limit')
    compile(code,'<camera-evidence-only>','exec')
    audit=job['cameraEvidenceRecovery']={'attempted':True,'status':'querying','version':4,
        'projectId':job['sceneProjectId'],'additionalAiCalls':0,'sceneMutations':0}
    emit('checkpoint',None)
    emit('log','[previs-recovery] 기존 장면 카메라 근거만 재측정 · 객체·동작·카메라 변경 없음 · AI 재설계 없음')
    tool=next(t for t in client.definitions if tool_kind(t['name'])=='query_python')
    arguments={'projectId':job['sceneProjectId'],'operationId':'camera-evidence-'+job['id'][:12],
               'code':code,'waitSeconds':8}
    properties=tool.get('inputSchema',{}).get('properties')
    if properties:arguments={k:v for k,v in arguments.items() if k in properties}
    data=await invoke(client,'query_python',arguments,emit)
    query=data.get('operation') or data
    measured=unpack_scene_result(query.get('result') or data.get('result') or {})
    composition=measured.get('screenComposition') or {}
    if composition.get('version')!=4 or not composition.get('samples'):
        audit['status']='invalid_measurement'
        raise ValueError('Required camera remeasurement did not return evaluated evidence')
    previous={s['frame']:s for s in runtime.get('screenComposition',{}).get('samples',[])}
    for sample in composition['samples']:
        sample['actions']=deepcopy(previous.get(sample['frame'],{}).get('actions',[]))
    operation=deepcopy(job['remoteExecution']['lastOperation'])
    result=unpack_scene_result(operation['result'])
    result['serverCorrection']['screenComposition']=composition
    operation['result']=pack_scene_result(result)
    audit.update(status='measured',queryOperationId=query.get('id'),sampleCount=len(composition['samples']))
    emit('checkpoint',None)
    return operation


def split_camera_proxy_details(issues, direction):
    """Keep minor internal proxy fit shortfalls as explicit final-model work.

    Never waive missing/clipped targets, explicit numeric goals, camera locks,
    order, or substantial size failures. This is not a fulfilled verdict.
    """
    requirements={r.get('id'):r for r in (direction or {}).get('requirements',[])}
    blocking=[];deferred=[]
    for issue in issues:
        row=requirements.get(issue.get('requirementId'),{});evidence=issue.get('evidence') or []
        permitted=(row.get('kind')=='camera' and row.get('value') in ('close','medium','full','wide')
                   and issue.get('kind')=='required_execution_violation' and bool(evidence))
        for item in evidence:
            m=item.get('measurement') or {};policy=m.get('policy') or {};individuals=m.get('individuals') or {}
            permitted=permitted and (m.get('source')=='evaluated_blender_geometry'
                and not m.get('missingFocus') and bool(individuals)
                and policy.get('thresholdSource')=='internal_default'
                and set(m.get('issues',[]))<= {'too_small','individual_too_small'}
                and max(m.get('width') or 0,m.get('height') or 0)>=policy.get('minimumSize',1)*.9
                and all(max(v.get('width') or 0,v.get('height') or 0)>=policy.get('individualMinimum',1)*.9
                        and not any(r in ('outside_frame','missing_geometry') for r in v.get('issues',[])) for v in individuals.values()))
        if permitted:
            deferred.append({**issue,'status':'deferred_to_video_model','validationStatus':'proxy_detail_unmet',
                'instruction':'Reconstruct the requested '+row['value']+' composition for all named subjects; the proxy missed an internal size heuristic slightly. '
                              'Preserve subjects, screen order, event timing and intended camera motion.',
                'originalRequirement':row.copy()})
        else:blocking.append(issue)
    return blocking,deferred


async def refresh_execution_validation(client, job, emit, invoke):
    """Reconcile one query after a code update, keeping the mutation receipt."""
    from copy import deepcopy
    import json
    from ai_video.video_higgsfield_jutsu.python_backend.previs.execution.remote_scene_program import compile_native_program, select_dependencies, runtime_dependency_fingerprint
    from ai_video.video_higgsfield_jutsu.python_backend.previs.execution.scene_result_transport import unpack_scene_result,pack_scene_result
    fingerprint=runtime_dependency_fingerprint();audit=job.get('executionRevalidation') or {}
    if audit.get('runtimeFingerprint')!=fingerprint:
        if audit:job.setdefault('executionRevalidationHistory',[]).append(deepcopy(audit))
        audit=job['executionRevalidation']={'attempted':True,'status':'prepared','runtimeFingerprint':fingerprint,
            'operationId':'revalidate-'+job['id'][:12]+'-'+fingerprint[:8],
            'originalOperation':deepcopy(job['remoteExecution']['lastOperation']),
            'additionalAiCalls':0,'sceneMutations':0}
    previous=unpack_scene_result(audit['originalOperation']['result']);runtime=previous['serverCorrection']
    if audit['status'] not in ('prepared','submitted','awaiting_reconciliation'):
        raise ValueError('Current runtime validation was already settled')
    try:
        if audit['status'] in ('submitted','awaiting_reconciliation'):
            data=await invoke(client,'get_operation',{'projectId':job['sceneProjectId'],'operationId':audit['operationId']},emit)
        else:
            names={k:v['rootName'] for k,v in runtime['objectPositions'].items()}
            design=job['sceneExecutionDesign']
            native=compile_native_program(design,job['duration'],job['aspect'],extra_entry='revalidate_existing_scene')
            driver='result=pack_scene_result(revalidate_existing_scene(json.loads('+repr(json.dumps(design))+'),json.loads('+repr(json.dumps(names))+')))'
            code=select_dependencies(native['library'],driver)+'\n'+driver
            if len(code.encode('utf-8'))>256*1024:raise ValueError('Validation query exceeds transport limit')
            audit['status']='submitted';emit('checkpoint',None)
            emit('log','[previs-recovery] 코드 변경 감지 · 기존 장면 재측정 · AI 호출 0 · 장면 변경 0')
            data=await invoke(client,'query_python',{'projectId':job['sceneProjectId'],'operationId':audit['operationId'],'code':code,'waitSeconds':8},emit)
        operation=data.get('operation') or data
        if operation.get('status') in ('running','pending','queued'):
            audit['status']='awaiting_reconciliation';emit('checkpoint',None)
            raise RuntimeError('기존 재검증 작업이 실행 중입니다. 같은 operationId로 상태를 확인합니다.')
        expected_revision=job['remoteExecution'].get('revision')
        observed_revision=operation.get('baseRevision')
        if type(expected_revision) is int and type(observed_revision) is int and expected_revision!=observed_revision:
            audit.update(status='failed',error='project_changed_since_saved_execution')
            raise ValueError('원격 장면이 저장된 실행 버전 이후 변경되어 자동 재개하지 않았습니다.')
        if operation.get('status') in ('failed','timed_out','expired'):
            audit.update(status='failed',error=deepcopy(operation.get('error')))
            raise ValueError('Execution revalidation query failed')
        measured=unpack_scene_result(operation.get('result') or data.get('result') or {})
        if measured.get('spatial',{}).get('source')!='evaluated_world_geometry':
            audit['status']='failed'
            raise ValueError('Missing evaluated revalidation evidence')
        result=deepcopy(previous);new=result['serverCorrection'];validation=result['declarativeValidation']
        composition=measured['composition'];old_actions={r['frame']:r.get('actions',[]) for r in runtime.get('screenComposition',{}).get('samples',[])}
        for row in composition.get('samples',[]):row['actions']=deepcopy(old_actions.get(row['frame'],[]))
        new.update(spatialValidation=measured['spatial'],environmentExecution=measured['environment'],screenComposition=composition)
        overlap={**new.get('overlapRecovery',{}),**measured['overlap']};new['overlapRecovery']=overlap
        if measured.get('camera'):
            validation['camera']=deepcopy(measured['camera'])
            new['cameraQuality']={'status':'matched' if measured['camera']['passed'] else 'mismatch','issues':deepcopy(measured['camera']['issues']),'source':'current_evaluated_geometry'}
        validation.update(spatial=measured['spatial'],visibility=measured['visibility'],overlap={k:v for k,v in overlap.items() if k!='executionPlan'})
        validation['passed']=all(v.get('passed') is not False for v in validation.values() if isinstance(v,dict))
        receipt=deepcopy(audit['originalOperation']);receipt['result']=pack_scene_result(result)
        job['remoteExecution'].update(lastOperation=receipt,runtimeFingerprint=fingerprint)
        audit.update(status='completed',queryOperationId=operation.get('id'),spatialPassed=measured['spatial'].get('passed'))
        job.pop('finalization',None);emit('checkpoint',None)
        return receipt
    except Exception:
        if audit.get('status')=='submitted':audit['status']='awaiting_reconciliation'
        elif audit.get('status')=='prepared':audit['status']='failed'
        emit('checkpoint',None)
        raise
