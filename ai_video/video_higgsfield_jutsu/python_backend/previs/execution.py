"""Compile and execute a prepared scene, then retain measured execution results."""
import json
from uuid import uuid4
from ..cloud_python import prepare_cloud_python
from .rendering import finalize_current_previs
from .compiler import compile_scene
from ..scene_contract import legacy_plan
from ..scene_intent import assess_intent, request_sources
from .adaptation import prepare_execution
from .projects import invoke, ensure_project

class SceneDesignError(RuntimeError):
    """Confirmed scene-data/ROI failure that the original model may revise."""

    def __init__(self, message, issues=None):
        self.issues = issues or [{'path': 'execution', 'message': message}]
        super().__init__(message)

def execution_validation_issues(validation):
    """Keep every failed runtime check and subject in one model feedback batch."""
    issues = []
    for check, result in validation.items():
        if not isinstance(result, dict) or result.get('passed') is not False:
            continue
        subjects = result.get('subjects') or []
        blocked = [s for s in subjects if isinstance(s, dict) and s.get('blockedBodyFrames', 0) > 0]
        if blocked:
            issues.extend({'path': check, 'message': 'Subject visibility failed', **s} for s in blocked)
        else:
            issues.append({'path': check, 'message': 'Runtime validation failed', 'details': result})
    return issues or [{'path': 'execution', 'message': 'Runtime validation failed', 'details': validation}]

async def run_scene(client, job, design, history, emit):
    design = prepare_execution(design, job, emit)
    emit('log', '[previs-adapter] 공통 장면 변환 완료 · 미확정 ' + str(len(job['sceneAdapter']['unresolved'])) + '건')
    emit('checkpoint', None)
    code = compile_scene(design, job['duration'], job['aspect'], job_id=job['id'])
    # Parse/compile locally before any project mutation; model strings are literals only.
    compile(code, '<server-owned-scene>', 'exec')
    project_id = await ensure_project(client, job, emit)
    content = await invoke(client, 'get_project', {'projectId': project_id}, emit)
    project = content.get('project') or {}
    revision = project.get('revision')
    sequence = project.get('sceneSequence', project.get('appliedSceneSequence'))
    if type(revision) is not int or type(sequence) is not int:
        raise RuntimeError('프로젝트 리비전 정보를 확인하지 못했습니다.')
    if project.get('activeOperationId'):
        raise RuntimeError('기존 프로젝트 작업이 실행 중입니다. 중복 실행을 중단했습니다.')
    operation_id = 'scene-' + uuid4().hex[:20]
    record = {'projectId': project_id, 'operationId': operation_id, 'status': 'submitted', 'code': code}
    job.setdefault('codeOperations', []).append(record)
    job['composition'] = {'state': 'building', 'projectId': project_id}
    emit('checkpoint', None)
    emit('log', '[previs-scene] Python 장면·동작·카메라 구성 시작')
    content = await invoke(client, 'run_python', {
        'projectId': project_id, 'operationId': operation_id, 'revision': revision,
        'expectedSceneSequence': sequence, 'waitSeconds': 8,
        'code': prepare_cloud_python(code),
    }, emit)
    operation = content.get('operation') or {}
    if operation.get('projectId') != project_id or operation.get('id') != operation_id:
        record['status'] = 'unknown'
        emit('checkpoint', None)
        raise RuntimeError('원격 작업 식별자가 일치하지 않습니다. 재실행하지 않았습니다.')
    record['status'] = operation.get('status', 'unknown')
    emit('checkpoint', None)
    if operation.get('status') != 'succeeded':
        error = operation.get('error') or content.get('error') or {}
        message = str(error.get('message') or error)
        if error.get('code') == 'PYTHON_EXCEPTION' and 'Python camera framing could not fit focus geometry' in message:
            raise SceneDesignError(message)
        raise RuntimeError('Python 장면 실행 실패: ' + message)
    from .diagnostics import load_scene_diagnostics
    execution_result = await load_scene_diagnostics(client, operation, job, emit, invoke=invoke)
    validation = execution_result.get('declarativeValidation') or {}
    job['runtimeValidation'] = validation
    job['serverSceneCorrection']['runtime'] = execution_result.get('serverCorrection', {})
    from ..previs_reference import screen_order_changes
    runtime = job['serverSceneCorrection']['runtime']
    emit('log', '[previs-runtime-validation] ' + json.dumps(validation, ensure_ascii=False))
    for diagnostic_key in ('projectionWarnings', 'cameraMotionWarnings', 'secondaryVisibility'):
        if runtime.get(diagnostic_key):
            emit('log', '[previs-runtime-' + diagnostic_key + '] ' + json.dumps(runtime[diagnostic_key], ensure_ascii=False))
    hidden_secondary=(runtime.get('secondaryVisibility') or {}).get('hidden') or []
    if hidden_secondary:
        emit('log','[previs-visibility] 주 피사체 가림 완화 · 보조 객체 표시 제외 '
             + str(len(hidden_secondary))+'개 · 재검사 완료 · 객체 데이터 유지')
    if runtime.get('screenComposition'):
        runtime['screenComposition']['orderChanges'] = screen_order_changes(runtime)
        emit('log', '[previs-composition] 실제 화면 배치 기록 · 표본 '
             + str(len(runtime['screenComposition'].get('samples', []))) + '개 · 좌우 순서 변경 '
             + str(len(runtime['screenComposition']['orderChanges'])) + '건')
    projection_warnings = job['serverSceneCorrection']['runtime'].get('projectionWarnings') or []
    seen_projection_issues = set()
    for row in projection_warnings:
        if not isinstance(row, dict):
            continue
        fresh = [issue for issue in row.get('issues', []) if issue not in seen_projection_issues]
        if fresh:
            seen_projection_issues.update(fresh)
            emit('log', '[previs-camera] 구도 검사 측정 · ' + json.dumps(row, ensure_ascii=False))
    motion_warnings = job['serverSceneCorrection']['runtime'].get('cameraMotionWarnings', [])
    if motion_warnings:
        emit('log', f'[previs-correction] 화면 맞춤 추가 이동 {len(motion_warnings)}프레임 · 보정 기록 저장 · 추가 AI 호출 없음')
    if not validation.get('passed'):
        issues = execution_validation_issues(validation)
        job.setdefault('designExecutionValidation', []).append({'issues': issues, 'validation': validation})
        issue = '장면 구도·가시성 검증 실패: ' + json.dumps(issues, ensure_ascii=False)
        job.setdefault('designExecutionWarnings', []).append(issue)
        emit('log', '[previs-design] 검증 경고 · 현재 최종 장면으로 렌더링 계속: ' + json.dumps(issues, ensure_ascii=False))
    job['sceneDesign'], job['plan'] = design, legacy_plan(design)
    job['mutated'] = True
    job['composition']['state'] = 'completed'
    runtime = job['serverSceneCorrection']['runtime']
    quality = assess_intent(job.get('sceneDirection'), design, runtime, request_sources(job.get('request', ''), history))
    recovery_issues = [issue for row in job.get('designValidation', []) for issue in row.get('issues', [])]
    relation_issues = [{'path':'relations', 'message':job['relationQuality']['error']}] if job.get('relationQuality',{}).get('error') else []
    if recovery_issues or relation_issues:
        quality['status'] = 'mismatch'
        quality['issues'].extend(recovery_issues + relation_issues)
    if not validation.get('passed'):
        quality['status'] = 'mismatch'
        quality['issues'].extend(i for i in execution_validation_issues(validation)
                                 if i.get('path') != 'camera' or not runtime.get('cameraQuality'))
    quality['limitations'] = [r for r in job.get('directionAdjustments', [])
                              if r.get('reason') == 'front_start_only_for_turn']
    job['intentQuality'] = quality
    job['cameraQuality'] = {'projectId': project_id, 'issues': quality['issues'],
                            'status': 'mismatch' if quality['issues'] else quality['camera']['status'],
                            'framingChecked': bool(runtime.get('cameraQuality'))}
    emit('log', '[previs-intent] 실행 불일치 ' + str(len(quality['issues'])) + '건 · 의미 일치 확인 불가 · 추가 AI 호출 없음')
    if quality['issues']:
        emit('log', '[previs-intent-details] ' + json.dumps(quality['issues'], ensure_ascii=False))
    if quality.get('status') == 'mismatch':
        job.setdefault('qualityWarnings', []).append({'stage': 'previs_execution', 'issues': quality.get('issues', [])})
        emit('log', '[previs-quality] 장면 실행 조건 미달 · 경고 기록 후 렌더링 계속')
        emit('checkpoint', None)
    job['reviewBudget'] = {'used': 0, 'limit': 2, 'buildCommitted': True}
    emit('checkpoint', None)
    emit('log', '[previs-scene] ' + ('Python 구도 검증 완료' if validation.get('passed') else 'Python 구도 검증 경고')
         + ' · MP4 렌더링 시작')
    # Read-only queries can advance the tool's operation sequence. Refresh guards
    # before rendering instead of reusing the preceding mutation's sequence.
    settled = None if (job.get('sceneDiagnosticsRef') or {}).get('transport') == 'blender_text_chunks' else operation
    return await finalize_current_previs(client, job, history, emit, settled_operation=settled)
