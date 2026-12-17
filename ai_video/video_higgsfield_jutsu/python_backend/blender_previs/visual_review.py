"""Capture and review low-resolution stills from the committed Gemma scene."""
import base64
import json
from uuid import uuid4

import httpx

from ..previs.diagnostics import download_diagnostics
from ..previs.projects import invoke
from ..integrations.remote_tools import operation_recovery_needed
from .generation import FPS, MAX_REVIEW_IMAGES, STAGE, limit_review_images

MAX_IMAGE_BYTES = 512 * 1024
PREVIEW_ENGINE = 'BLENDER_WORKBENCH'
WORKBENCH_MATERIALS = """
for material in bpy.data.materials:
    if not material.use_nodes or not material.node_tree:
        continue
    default_color = material.bl_rna.properties['diffuse_color'].default_array
    if any(abs(channel - default) > 1e-6 for channel, default in zip(material.diffuse_color, default_color)):
        continue
    for output in material.node_tree.nodes:
        if output.type != 'OUTPUT_MATERIAL' or not output.is_active_output:
            continue
        links = output.inputs['Surface'].links
        if not links or links[0].from_node.type != 'BSDF_PRINCIPLED':
            continue
        base = links[0].from_node.inputs['Base Color']
        if not base.is_linked:
            material.diffuse_color = base.default_value
        break
"""

REVIEW = """Review the supplied Blender previs frames against the user's scenario. This is blocking
and animation review, so judge actual framing, connected limbs, visible contacts, character and prop
continuity and the requested actions at the supplied frames. Check that costumes, props and setting
read in color where relevant, the hands and feet follow the intended poses, and foreground geometry
does not unintentionally obscure actors or dominate the composition. Respect intentional crops, low-poly
proxies and entering or exiting the frame. Avoid inferences about action intervals you cannot see.
Reply PASS if no material discrepancy is visible. Otherwise start with FAIL on its own line and
list up to five concrete visible defects with the corresponding frame numbers and expected state.
Use UNVERIFIED on its own line when the images are unavailable or unusable. Do not return code."""

RENDER_STILLS = """
import bpy
""" + WORKBENCH_MATERIALS + """
scene = bpy.context.scene
render = scene.render
image = render.image_settings
original_frame, original_camera = scene.frame_current, scene.camera
original_path, original_percent = render.filepath, render.resolution_percentage
original_codec, original_media = image.file_format, image.media_type
original_engine = render.engine
shading = scene.display.shading
original_color_type = shading.color_type
try:
    render.engine = 'BLENDER_WORKBENCH'
    shading.color_type = 'MATERIAL'
    render.resolution_percentage = 75
    image.media_type = 'IMAGE'
    image.file_format = 'JPEG'
    for frame in frames:
        scene.frame_set(frame)
        target = artifacts.file(name=f'review-{frame}.jpg', media_type='image/jpeg')
        render.filepath = str(target.path)
        bpy.ops.render.render(write_still=True)
        target.publish()
finally:
    render.engine, shading.color_type = original_engine, original_color_type
    render.filepath, render.resolution_percentage = original_path, original_percent
    image.media_type = original_media
    image.file_format = original_codec
    scene.frame_set(original_frame)
    scene.camera = original_camera
result = {'reviewFrames': frames, 'renderEngine': 'BLENDER_WORKBENCH'}
"""


def select_review_frames(facts, *, previous_frames=()):
    shots = facts.get('shotFrames', ())
    issue_frames = [issue['frame'] for issue in facts.get('compositionIssues', ())
                    if type(issue.get('frame')) is int and issue['frame'] > 0]
    groups = (issue_frames, [shot[len(shot) // 2] for shot in shots if shot],
              facts.get('actionFrames', ()), [frame for shot in shots for frame in shot])
    previous = set(previous_frames)
    candidates_by_priority = [set(group) for group in groups]
    fresh = [group - previous for group in candidates_by_priority]
    seen = [group & previous for group in candidates_by_priority]
    selected = set()
    for group in (*fresh, *seen):
        candidates = sorted(group - selected)
        remaining = MAX_REVIEW_IMAGES - len(selected)
        if not remaining:
            break
        if len(candidates) <= remaining:
            selected.update(candidates)
        elif remaining == 1:
            selected.add(candidates[len(candidates) // 2])
        elif remaining > 1:
            selected.update(candidates[round(i * (len(candidates) - 1) / (remaining - 1))]
                            for i in range(remaining))
    return sorted(selected)


async def render_review_frames(client, job, project_id, operation, facts, emit, *, previous_frames=()):
    frames = select_review_frames(facts, previous_frames=previous_frames)
    if not frames:
        return operation, [], []
    operation_id = 'direct-review-' + uuid4().hex[:16]
    identity = {'projectId': project_id, 'operationId': operation_id}
    record = {**identity, 'status': 'submitted', 'purpose': 'visual_review'}
    job.setdefault('codeOperations', []).append(record)
    emit('checkpoint', None)
    emit('log', f'[previs-blender-script] 저해상도 검토 프레임 렌더 · {frames}')
    try:
        reply = await invoke(client, 'run_python', {
            **identity, 'revision': operation['revisionAfter'],
            'expectedSceneSequence': operation['sceneSequenceAfter'],
            'waitSeconds': 8, 'code': f'frames = {frames!r}\n' + RENDER_STILLS,
        }, emit)
    except Exception as error:
        record['status'] = 'unknown'
        emit('checkpoint', None)
        if not operation_recovery_needed(error):
            raise
        reply = await invoke(client, 'get_operation', identity, emit)
    settled = reply.get('operation') or {}
    if (settled.get('id') != operation_id or settled.get('projectId') != project_id
            or settled.get('revisionBefore') != operation['revisionAfter']):
        raise RuntimeError('검토 프레임 작업과 검사한 Blender 버전이 일치하지 않습니다.')
    status = settled.get('status')
    record['status'] = status or 'unknown'
    emit('checkpoint', None)
    if status in ('failed', 'timed_out', 'expired'):
        return operation, [], []
    if (status != 'succeeded' or type(settled.get('revisionAfter')) is not int
            or type(settled.get('sceneSequenceAfter')) is not int):
        raise RuntimeError('검토 프레임 렌더 완료 여부가 확인되지 않았습니다.')
    artifacts = {item.get('name'): item['id'] for item in (settled.get('generatedArtifacts') or [])
                 if item.get('id') and item.get('mediaType') == 'image/jpeg'}
    parts = []
    downloaded_frames = []
    for frame in frames:
        artifact_id = artifacts.get(f'review-{frame}.jpg')
        if not artifact_id:
            continue
        try:
            item = await invoke(client, 'get_artifact', {**identity, 'artifactId': artifact_id}, emit)
            download = item.get('download') or {}
            if download.get('method') != 'GET':
                continue
            raw = await download_diagnostics(download, max_bytes=MAX_IMAGE_BYTES)
        except (ValueError, RuntimeError, httpx.HTTPError) as error:
            emit('log', f'[previs-blender-script] 검토 프레임 {frame} 수신 실패 · {type(error).__name__}')
            continue
        if raw.startswith(b'\xff\xd8\xff'):
            downloaded_frames.append(frame)
            parts.extend([
                {'type': 'input_text', 'text': f'Frame {frame} ({(frame-1)/FPS:.3f}s)'},
                {'type': 'input_image', 'image_url': 'data:image/jpeg;base64,' + base64.b64encode(raw).decode('ascii')},
            ])
    return settled, parts, downloaded_frames


async def review_scene(request, job, images):
    images = limit_review_images(images)
    if not images:
        return {'status': 'unverified', 'reason': '검토 프레임 없음'}
    try:
        response = await request('responses', {
            'model': job['chatModel'], 'instructions': REVIEW, 'max_output_tokens': 700,
            'input': [{'role': 'user', 'content': [
                {'type': 'input_text', 'text': json.dumps({'scenario': job['request']}, ensure_ascii=False)},
                *images,
            ]}],
        }, stage_label=STAGE)
    except (ValueError, RuntimeError, httpx.HTTPError) as error:
        return {'status': 'unverified', 'reason': type(error).__name__}
    if response.get('status') not in (None, 'completed'):
        return {'status': 'unverified', 'reason': 'Gemma 이미지 응답 미완료'}
    answer = (response.get('output_text') or ''.join(
        part.get('text', '') for item in response.get('output', ())
        for part in item.get('content', ()) if part.get('type') == 'output_text'
    )).strip()
    if answer == 'PASS':
        return {'status': 'passed_samples'}
    verdict, _, detail = answer.partition('\n')
    if verdict.strip() == 'FAIL' and detail.strip():
        return {'status': 'issues_found', 'detail': detail.strip()[:2000]}
    return {'status': 'unverified', 'reason': 'Gemma 이미지 검토 결과 미확정'}
