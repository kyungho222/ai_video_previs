"""Submit a Gemma-authored scene, inspect it, and render without the scene compiler."""
import re
from uuid import uuid4

from ..previs.projects import ensure_project, invoke
from ..previs.rendering import finalize_current_previs
from ..remote_tools import operation_recovery_needed
from .composition import INSPECT, INSPECT_RENDER_STATE, action_inspection_code
from .generation import (FPS, MAX_REPAIRS, RENDER_MAX_PIXELS, RENDER_MAX_SIDE, CodeRepairExhausted,
                         claim_code_repair, generate_script)
from .visual_review import PREVIEW_ENGINE, WORKBENCH_MATERIALS, render_review_frames, review_scene

RENDER_QUALITY_CHECK_ENABLED = False

RENDER = f"""import bpy
{WORKBENCH_MATERIALS}
scene = bpy.context.scene
settings = scene.render
settings.engine = {PREVIEW_ENGINE!r}
scene.display.shading.color_type = 'MATERIAL'
target = artifacts.file(name='previs.mp4', media_type='video/mp4')
settings.filepath = str(target.path)
settings.image_settings.media_type = 'VIDEO'
settings.image_settings.file_format = 'FFMPEG'
settings.ffmpeg.format = 'MPEG4'
settings.ffmpeg.codec = 'H264'
bpy.ops.render.render(animation=True)
target.publish()
result = {{'renderEngine': settings.engine, 'renderedFrames': [scene.frame_start, scene.frame_end]}}
"""


async def submit_scene(client, job, project_id, script, emit, *, inspected_version=None):
    content = await invoke(client, 'get_project', {'projectId': project_id}, emit)
    project = content.get('project') or {}
    revision = project.get('revision')
    sequence = project.get('sceneSequence', project.get('appliedSceneSequence'))
    if type(revision) is not int or type(sequence) is not int or project.get('activeOperationId'):
        raise RuntimeError('Blender 장면을 제출할 프로젝트 상태가 확정되지 않았습니다.')
    if inspected_version is not None and inspected_version != (revision, sequence):
        raise RuntimeError('검사 이후 Blender 장면이 변경되어 보정 코드 제출을 중단했습니다.')

    operation_id = 'direct-' + uuid4().hex[:20]
    arguments = {'projectId': project_id, 'operationId': operation_id}
    record = {**arguments, 'status': 'submitted', 'scriptSha256': script['sha256']}
    job.setdefault('codeOperations', []).append(record)
    job['composition'] = {'state': 'building', 'projectId': project_id}
    emit('checkpoint', None)
    emit('log', f"[previs-blender-script] Gemma 코드 MCP 제출 · {script['bytes']}바이트 · {operation_id}")
    try:
        content = await invoke(client, 'run_python', {
            **arguments, 'revision': revision, 'expectedSceneSequence': sequence,
            'waitSeconds': 8, 'code': job['blenderScript']['code'],
        }, emit)
    except Exception as error:
        record['status'] = 'unknown'
        emit('checkpoint', None)
        if not operation_recovery_needed(error):
            raise
        content = await invoke(client, 'get_operation', arguments, emit)
    operation = content.get('operation') or {}
    if operation.get('id') != operation_id or operation.get('projectId') != project_id:
        record['status'] = 'unknown'
        emit('checkpoint', None)
        raise RuntimeError('Blender 원격 작업의 식별자가 일치하지 않습니다.')
    record['status'] = operation.get('status', 'unknown')
    emit('checkpoint', None)
    return operation


async def inspect_scene(client, job, project_id, operation, emit):
    query_id = 'direct-inspect-' + uuid4().hex[:12]
    analysis = job.get('directBlenderAnalysis') or {}
    phases = (analysis.get('plan') or {}).get('phases', []) if analysis.get('status') == 'completed' else []
    base = INSPECT if RENDER_QUALITY_CHECK_ENABLED else INSPECT_RENDER_STATE
    inspection_code = action_inspection_code(base, phases)
    inspected = await invoke(client, 'query_python', {
        'projectId': project_id, 'operationId': query_id, 'waitSeconds': 8,
        'code': inspection_code,
    }, emit)
    observed = inspected.get('operation') or {}
    facts = observed.get('result') or {}
    job['directBlenderInspection'] = facts
    resolution = facts.get('resolution') if isinstance(facts, dict) else None
    if (observed.get('status') != 'succeeded' or observed.get('id') != query_id
            or observed.get('projectId') != project_id
            or type(operation.get('revisionAfter')) is not int
            or observed.get('revisionBefore') != operation['revisionAfter']
            or type(observed.get('sceneSequenceAfter')) is not int
            or not isinstance(facts, dict)
            or (inspection_code != base and not isinstance(facts.get('actionIssues'), list))
            or not isinstance(resolution, list) or len(resolution) != 2
            or any(type(side) is not int or side <= 0 for side in resolution)
            or type(facts.get('meshCount')) is not int or facts['meshCount'] < 0):
        emit('checkpoint', None)
        raise RuntimeError('Blender 실제 장면의 검사 응답 또는 측정값을 확인하지 못했습니다.')
    return observed, facts


async def execute_direct_previs(request, client, job, history, emit):
    script = await generate_script(request, job, emit)
    project_id = await ensure_project(client, job, emit)
    inspected_version = None
    renderable = None
    warnings = []
    while True:
        operation = await submit_scene(client, job, project_id, script, emit, inspected_version=inspected_version)
        error = operation.get('error') or {}
        if operation.get('status') == 'succeeded':
            renderable = None
            observed, facts = await inspect_scene(client, job, project_id, operation, emit)
            operation = {**operation, 'sceneSequenceAfter': observed['sceneSequenceAfter']}
            resolution = facts['resolution']
            scale = facts.get('resolutionPercent')
            safe_render_settings = (facts.get('engine') in {'BLENDER_WORKBENCH', 'BLENDER_EEVEE'}
                                    and max(resolution) <= RENDER_MAX_SIDE and resolution[0] * resolution[1] <= RENDER_MAX_PIXELS
                                    and type(scale) is int and 0 < scale <= 100)
            if not facts['meshCount']:
                reason = 'Blender 형상 누락'
                detail = 'No mesh geometry was created. Construct the full scene using Blender APIs.'
            elif (not facts.get('camera') or facts.get('frames') != [1, job['duration'] * FPS, 1]
                  or facts.get('fps') != FPS):
                reason = 'Blender 카메라 또는 프레임 설정 불일치'
                detail = (f"Measured camera={facts.get('camera')}, frames={facts.get('frames')}, fps={facts.get('fps')}. "
                          f"Set an active camera and use frames 1–{job['duration'] * FPS} at {FPS} fps with step 1.")
            elif not safe_render_settings or scale != 100:
                reason = 'Blender 프리비즈 렌더 설정 불일치'
                detail = (f"Measured engine={facts.get('engine')}, resolution={facts.get('resolution')}, "
                          f"scale={facts.get('resolutionPercent')}. Use BLENDER_WORKBENCH or BLENDER_EEVEE, keep the required "
                          "aspect and resolution limits, and set resolution_percentage=100.")
            elif facts.get('actionIssues'):
                reason = 'Blender 행동·지지 실측 불일치'
                detail = f"Correct the measured phase actions and target geometry: {facts['actionIssues'][:12]}"
            elif not RENDER_QUALITY_CHECK_ENABLED:
                job['directBlenderVisualReview'] = {'status': 'disabled', 'sampleCount': 0, 'sampleFrames': []}
                emit('log', '[previs-blender-script] 렌더링 품질 검사 생략 · 현재 장면 렌더링 계속')
                break
            else:
                warnings.extend(
                    {'kind': 'shot_focus_never_visible', **shot,
                     'message': f"샷 {shot['camera']} · 프레임 {shot['frame']} · 검토 표본 전체에서 지정 피사체 미노출"}
                    for shot in facts.get('unusableShots', ())
                )
                warnings.extend(facts.get('compositionIssues') or ())
                sample_frames = []
                if warnings:
                    visual = {'status': 'geometry_issues'}
                else:
                    operation, images, sample_frames = await render_review_frames(
                        client, job, project_id, operation, facts, emit,
                    )
                    visual = await review_scene(request, job, images)
                    if visual['status'] == 'issues_found':
                        warnings.append({'kind': 'direct_blender_visual_review', 'message': visual['detail']})
                job['directBlenderVisualReview'] = {
                    **visual, 'sampleCount': len(sample_frames), 'sampleFrames': sample_frames,
                }
                emit('log', f"[previs-blender-script] 검토 프레임 판정 · {visual['status']}")
                if warnings:
                    emit('log', f'[previs-blender-script] 품질 검사 경고 {len(warnings)}건 기록 · 현재 장면 렌더링 계속')
                break
            frames = facts.get('frames')
            if (safe_render_settings and facts['meshCount']
                    and facts.get('camera') and facts.get('fps')
                    and isinstance(frames, list) and len(frames) == 3 and all(type(n) is int for n in frames)
                    and frames[2] > 0 and 0 <= frames[1] - frames[0] < job['duration'] * FPS):
                renderable = (operation, script, job['blenderScript'], detail)
            inspected_version = (operation['revisionAfter'], operation['sceneSequenceAfter'])
        elif operation.get('status') == 'failed' and error.get('code') == 'PYTHON_EXCEPTION':
            reason = 'Blender 실행 오류'
            detail = str(error.get('message') or 'PYTHON_EXCEPTION')[:1000]
            arity = re.search(r'should contain (\d+) items?, not (\d+)', detail)
            if arity:
                line = error.get('lineNumber')
                location = f'{line}행' if type(line) is int and line > 0 else '실행 행 미제공'
                reason += (f" · 벡터 길이 불일치 · 필요 {arity[1]}개, 입력 {arity[2]}개"
                           f" · {location} · 원격 작업 {operation.get('id') or '미제공'}")
        else:
            raise RuntimeError(f"Gemma Blender 장면 실행 실패 · {error.get('code', operation.get('status'))} · {error.get('message', '')}")
        try:
            if not claim_code_repair(job, emit, reason):
                raise CodeRepairExhausted(detail)
            script = await generate_script(request, job, emit, repair=detail)
        except CodeRepairExhausted as exhausted:
            if renderable is None:
                raise RuntimeError(f'Gemma Blender 보정 {MAX_REPAIRS}회 소진 · 렌더링 가능한 장면 없음 · {exhausted}') from exhausted
            settled, script, source, remaining = renderable
            if settled is not operation:
                # A failed mutation can leave the previously inspected revision intact.
                project = (await invoke(client, 'get_project', {'projectId': project_id}, emit)).get('project') or {}
                if (project.get('revision') != settled['revisionAfter']
                        or project.get('sceneSequence', project.get('appliedSceneSequence')) != settled['sceneSequenceAfter']
                        or project.get('activeOperationId')):
                    raise RuntimeError('보정 한도 소진 후 마지막 렌더링 가능 장면의 버전을 확인하지 못했습니다.') from exhausted
            operation = settled
            job['blenderScript'] = source
            warnings.append({'kind': 'direct_blender_repair_exhausted', 'message': remaining})
            if str(exhausted) != remaining:
                warnings.append({'kind': 'direct_blender_last_repair_failed', 'message': str(exhausted)})
            emit('log', f'[previs-blender-script] 보정 {MAX_REPAIRS}회 소진 · 마지막 확인 장면을 경고와 함께 렌더링')
            break

    job['composition']['state'] = 'executed'
    job['mutated'] = True
    job['sceneRenderGate'] = {'status': 'ready_with_warnings', 'issues': warnings} if warnings else {'status': 'ready'}
    emit('checkpoint', None)
    emit('log', '[previs-blender-script] Blender 기본 렌더 조건 확인 완료')
    output = await finalize_current_previs(
        client, job, history, emit, settled_operation=operation, render_source=RENDER,
    )
    output['blenderScript'] = script
    output['directBlenderVisualReview'] = job.get('directBlenderVisualReview')
    return output
