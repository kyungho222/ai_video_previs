"""Ordered remote phases with version guards and read-before-retry recovery."""
import hashlib
from uuid import uuid4

from ai_video.video_higgsfield_jutsu.python_backend.previs.execution.remote_scene_program import LIMIT

PHASE_LABELS = {'scene':'단일 장면 구성','library':'라이브러리 준비','data':'장면 데이터 준비',
                'phase_code':'단계 코드 준비','objects':'객체 구성','motion':'동작 적용',
                'camera':'카메라 구성','validation':'통합 검증','overlap_repair':'객체 중첩 부분 복구'}


async def execute_remote_program(client, job, project_id, program, emit, invoke):
    execution = job.get('remoteExecution')
    if execution:
        if execution['fingerprint'] != program['fingerprint'] or execution['projectId'] != project_id:
            raise RuntimeError('원격 실행 프로그램·프로젝트가 변경되어 기존 단계를 재사용하지 않았습니다.')
        if execution.get('status') == 'completed':
            return execution['lastOperation']
    else:
        execution = job['remoteExecution'] = {'fingerprint':program['fingerprint'],'mode':program['mode'],
            'projectId':project_id,'status':'running','steps':[], 'plan':program,
            'runtimeFingerprint':program.get('runtimeFingerprint')}
    execution['status'] = 'running'
    for index, step in enumerate(program['steps']):
        label = PHASE_LABELS.get(step['phase'], step['phase'])
        code = step['code']
        size = len(code.encode('utf-8'))
        if size > LIMIT:
            raise ValueError('원격 Python 코드가 256 KiB를 초과했습니다. 전송하지 않았습니다.')
        sha = hashlib.sha256(code.encode('utf-8')).hexdigest()
        if index < len(execution['steps']):
            record = execution['steps'][index]
            if record['codeSha256'] != sha:
                raise RuntimeError('저장된 실행 단계와 코드 지문이 일치하지 않습니다.')
        else:
            record = {'index':index,'phase':step['phase'],'status':'pending','codeSha256':sha,'attempts':[]}
            execution['steps'].append(record)
        if record['status'] == 'completed':
            continue
        while record['status'] != 'completed':
            pending = record['attempts'][-1] if record['attempts'] else None
            if pending and pending['status'] in ('submitted','unknown'):
                emit('log', '[previs-stage] 응답 미확정 · 기존 작업 상태 확인 · ' + label)
                content = await invoke(client, 'get_operation', {'projectId':project_id,'operationId':pending['operationId']}, emit)
            else:
                if pending and not pending.get('retrySafe'):
                    raise RuntimeError('실패 단계의 복구 안전성을 확인하지 못했습니다. 원격 편집을 반복하지 않았습니다.')
                if len(record['attempts']) >= 2:
                    raise RuntimeError('원격 실행 단계 재시도 한도 초과: ' + step['phase'])
                content = await invoke(client, 'get_project', {'projectId':project_id}, emit)
                project = content.get('project') or {}
                revision = project.get('revision')
                sequence = project.get('sceneSequence',project.get('appliedSceneSequence'))
                if type(revision) is not int or type(sequence) is not int or project.get('activeOperationId'):
                    raise RuntimeError('원격 프로젝트 버전 또는 실행 중인 작업을 확인하세요. 중복 실행하지 않았습니다.')
                if ('revision' in execution and (revision != execution['revision'] or sequence != execution['sequence'])):
                    raise RuntimeError('원격 프로젝트 버전이 마지막 완료 단계와 다릅니다. 후속 실행을 중단했습니다.')
                pending = {'operationId':'scene-' + uuid4().hex[:20], 'status':'submitted',
                           'revision':revision,'sequence':sequence}
                record['attempts'].append(pending)
                record['status'] = 'submitted'
                execution['currentStep'] = index
                operation_record = {'projectId':project_id, **pending, 'phase':step['phase'],
                                    'code':code, 'codeTransport':{'encoding':'plain', 'submittedBytes':size,
                                    'decodedBytes':size,'limitBytes':LIMIT}}
                job.setdefault('codeOperations', []).append(operation_record)
                emit('checkpoint', None)
                emit('log', '[previs-stage] ' + str(index+1) + '/' + str(len(program['steps']))
                     + ' · ' + label + ' · ' + str(size) + '바이트 · 시도 ' + str(len(record['attempts'])))
                try:
                    content = await invoke(client, 'run_python', {'projectId':project_id,
                        'operationId':pending['operationId'],'revision':revision,
                        'expectedSceneSequence':sequence,'waitSeconds':8,'code':code}, emit)
                except Exception:
                    pending['status'] = record['status'] = 'unknown'
                    execution['status'] = 'awaiting_reconciliation'
                    emit('checkpoint', None)
                    raise
            operation = content.get('operation') or {}
            if operation.get('projectId') != project_id or operation.get('id') != pending['operationId']:
                pending['status'] = record['status'] = 'unknown'
                emit('checkpoint', None)
                raise RuntimeError('원격 실행 단계 식별자가 일치하지 않습니다. 재실행하지 않았습니다.')
            status = operation.get('status')
            if status != 'succeeded':
                pending['status'] = 'unknown' if status not in ('failed','timed_out','expired') else status
                record['status'] = pending['status']
                execution['status'] = 'failed'
                emit('checkpoint', None)
                error = operation.get('error') or content.get('error') or {}
                raise RuntimeError('Python 장면 실행 실패: ' + str(error.get('message') or error or status))
            next_revision, next_sequence = operation.get('revisionAfter'), operation.get('sceneSequenceAfter')
            if program['mode'] == 'staged' and (type(next_revision) is not int or type(next_sequence) is not int):
                pending['status'] = record['status'] = 'unknown'
                emit('checkpoint', None)
                raise RuntimeError('완료 단계의 프로젝트 버전을 확인하지 못했습니다. 후속 실행을 중단했습니다.')
            if type(next_revision) is int and type(next_sequence) is int:
                execution.update(revision=next_revision,sequence=next_sequence)
            result = operation.get('result') or {}
            if step.get('textName') and (result.get('installed') != step['textName'] or result.get('sha256') != step['sha256']):
                pending['status'] = record['status'] = 'unknown'
                emit('checkpoint', None)
                raise RuntimeError('원격 의존성 설치 확인값이 일치하지 않습니다. 후속 단계를 실행하지 않았습니다.')
            phase_result = result.get('executionStage') or {}
            failed = phase_result.get('status') == 'failed'
            pending.update(status='rolled_back' if failed else 'completed',
                           retrySafe=phase_result.get('retrySafe') is True,
                           revisionAfter=next_revision,sceneSequenceAfter=next_sequence)
            for row in reversed(job.get('codeOperations', [])):
                if row['operationId'] == pending['operationId']:
                    row.update(status='succeeded',revisionAfter=next_revision,sceneSequenceAfter=next_sequence)
                    break
            if failed:
                record['status'] = execution['status'] = 'failed'
                record['error'] = phase_result
                emit('checkpoint', None)
                if not pending['retrySafe']:
                    raise RuntimeError('원격 실행 단계 복구 실패: ' + str(phase_result.get('message')))
                emit('log', '[previs-stage] 단계 복구 확인 · 해당 단계만 재시도 · ' + label)
                continue
            record['status'] = 'completed'
            execution['lastOperation'] = operation
            emit('checkpoint', None)
    execution['runtimeFingerprint']=program.get('runtimeFingerprint')
    execution['status'] = 'completed'
    emit('checkpoint', None)
    return execution['lastOperation']


async def _repair_camera_or_overlap(client, job, emit, invoke, kind):
    """Reuse the revision-guarded executor for one checkpointed local patch."""
    from copy import deepcopy
    import base64
    import json
    import zlib
    from ai_video.video_higgsfield_jutsu.python_backend.previs.execution.remote_scene_program import compile_native_program, select_dependencies
    from ai_video.video_higgsfield_jutsu.python_backend.previs.execution.scene_result_transport import unpack_scene_result
    key='cameraPartialRecovery' if kind=='camera' else 'overlapPartialRecovery'
    entry='repair_existing_scene_camera' if kind=='camera' else 'repair_existing_scene_overlaps'
    audit=job.get(key)
    if not audit:
        original=job['remoteExecution']
        previous=unpack_scene_result(original['lastOperation']['result'])
        payload=base64.b64encode(zlib.compress(json.dumps([job['sceneExecutionDesign'],previous]).encode('utf-8'))).decode('ascii')
        driver=('import json,base64,zlib\n'
            +'_overlap_plan,_overlap_previous=json.loads(zlib.decompress(base64.b64decode('+repr(payload)+')))\n'
            +'result=pack_scene_result('+entry+'(_overlap_plan,_overlap_previous))\n')
        native=compile_native_program(job['sceneExecutionDesign'],job['duration'],job['aspect'],
            extra_entry=entry)
        code=select_dependencies(native['library'],driver)+'\n'+driver
        if len(code.encode('utf-8'))>LIMIT:raise ValueError(kind+' partial repair exceeds native transport limit')
        compile(code,'<overlap-partial-repair>','exec')
        program={'mode':'single','runtimeFingerprint':native.get('runtimeFingerprint'),'fingerprint':hashlib.sha256(code.encode('utf-8')).hexdigest(),
                 'steps':[{'phase':kind+'_repair','code':code}]}
        audit=job[key]={'attempted':True,'status':'submitted',
            'originalOperation':deepcopy(original['lastOperation']), 'additionalAiCalls':0,
            'context':{'remoteExecution':{'fingerprint':program['fingerprint'],'mode':'single',
                'projectId':job['sceneProjectId'],'status':'running','steps':[], 'plan':program,
                **{k:original[k] for k in ('revision','sequence') if k in original}}}}
        emit('checkpoint',None)
    elif audit.get('status') not in ('submitted','awaiting_reconciliation'):
        raise ValueError(kind+' partial repair was already settled; no duplicate mutation submitted')
    context=audit['context']
    emit('log','[previs-'+kind+'] 기존 객체·메시 유지 · 관련 구간 부분 보정 및 재검증 · 추가 AI 호출 없음')
    try:
        operation=await execute_remote_program(client,context,job['sceneProjectId'],
            context['remoteExecution']['plan'],emit,invoke)
    except Exception:
        state=context['remoteExecution']
        uncertain=any(r.get('status') in ('submitted','unknown') for r in state['steps'])
        audit['status']='awaiting_reconciliation' if uncertain else 'failed'
        emit('checkpoint',None)
        raise
    original=job['remoteExecution'];patched=context['remoteExecution']
    original['lastOperation']=operation
    original.update({k:patched[k] for k in ('revision','sequence','runtimeFingerprint') if k in patched})
    job.setdefault('codeOperations',[]).extend(context.get('codeOperations',[]))
    audit.update(status='completed',operationId=operation['id'])
    job.pop('finalization',None)
    emit('checkpoint',None)
    return operation


async def repair_overlap_execution(client, job, emit, invoke):
    return await _repair_camera_or_overlap(client, job, emit, invoke, 'overlap')


async def repair_camera_execution(client, job, emit, invoke):
    return await _repair_camera_or_overlap(client, job, emit, invoke, 'camera')
