"""Resolve compact video requests against their saved previs, without AI calls."""
import re
from uuid import uuid4

from fastapi import HTTPException
from ..previs.previs_reference import ensure_video_reference
from ..policy.aspect import CUSTOM_OUTPUT_ASPECTS
from .errors import UUID

ASPECTS = frozenset(('21:9', '16:9', '4:3', '1:1', '3:4', '9:16', *CUSTOM_OUTPUT_ASPECTS))


def inherit_video_request(body, manager, service, *, read_reference):
    body = dict(body)
    generated_id = 'requestId' not in body
    if generated_id:
        body['requestId'] = str(uuid4())
    request_id = body['requestId']
    if not isinstance(request_id, str) or not re.fullmatch(UUID, request_id):
        raise HTTPException(400, detail='요청 ID가 올바르지 않습니다.')
    previous = manager.store.get(request_id)
    saved = (previous or {}).get('options') or {}
    source = body.get('source')
    job_id = body.get('jobId')
    if job_id is not None:
        if not isinstance(job_id, str) or not re.fullmatch(UUID, job_id):
            raise HTTPException(400, detail='프리비즈 jobId가 올바르지 않습니다.')
        if source is not None and (not isinstance(source, dict) or source.get('jobId') != job_id):
            raise HTTPException(400, detail='jobId와 source의 프리비즈가 일치하지 않습니다.')
        source = source if source is not None else {'jobId': job_id}
    if not isinstance(source, dict):
        raise HTTPException(400, detail='완료된 프리비즈 jobId 또는 source를 전달하세요.')
    source = dict(source)
    if 'uploadedId' in source and not previous:
        raise HTTPException(410, detail='프리비즈 파일 업로드 기능이 종료되었습니다. 생성된 프리비즈를 선택하세요.')
    if 'jobId' in source:
        source.setdefault('mediaIndex', 0)
    body['source'] = source
    # Validate availability using the existing media/archive resolver, before downloads or AI.
    resolved_source = manager.source(source)
    reference = read_reference(service, source) or {}
    has_possible_assets = any((body.get('assets'), body.get('category'), saved.get('assets'),
                               reference.get('previsCharacterAssets')))
    if not has_possible_assets and not (previous or {}).get('provider_id'):
        try:
            ensure_video_reference(reference)
        except ValueError as error:
            raise HTTPException(409, detail=str(error)) from None
    if source.get('uploadedId') and not reference:
        reference = manager.previs.get(source['uploadedId'])[0]

    inherited = []
    if 'assets' not in body and 'category' not in body:
        inherited_assets = (
            [*saved.get('assets', []), *saved.get('audioAssets', [])]
            if previous else reference.get('previsCharacterAssets', [])
        )
        asset_ids = [asset['id'] for asset in inherited_assets or []]
        if asset_ids:
            body['assets'] = asset_ids
            inherited.append('assets')
    if 'prompt' not in body:
        prompt = saved.get('prompt') or manager.scene_prompt(source)
        if not isinstance(prompt, str) or not prompt.strip():
            raise HTTPException(400, detail='프리비즈에 저장된 시나리오가 없습니다. prompt를 전달하세요.')
        body['prompt'] = prompt
        inherited.append('prompt')
    if 'duration' not in body:
        duration = saved.get('duration', reference.get('duration'))
        if isinstance(duration, str) and duration.isascii() and duration.isdigit():
            duration = int(duration)
        if type(duration) is not int or duration <= 0:
            raise HTTPException(400, detail='프리비즈에 저장된 영상 길이가 없습니다. duration을 전달하세요.')
        body['duration'] = duration
        inherited.append('duration')
    if 'resolution' not in body:
        body['resolution'] = saved.get('resolution', '480P')
        inherited.append('resolution')
    if body.get('resolution') == 480 or body.get('resolution') == '480':
        body['resolution'] = '480P'
    aspect = body.get('aspect', saved.get('aspect', reference.get('aspect')))
    if aspect is not None:
        if not isinstance(aspect, str) or aspect not in ASPECTS:
            raise HTTPException(400, detail='저장된 프리비즈 또는 요청의 화면 비율을 확인하세요.')
        if 'aspect' not in body:
            inherited.append('aspect')
        body['aspect'] = aspect
    return body, resolved_source, previous, {
        'requestIdGenerated': generated_id, 'inheritedFields': inherited, 'source': source,
    }
