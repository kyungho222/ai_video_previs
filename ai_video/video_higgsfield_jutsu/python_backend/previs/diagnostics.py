"""Restore diagnostics by bounded read-only queries, never repeat scene creation."""
import hashlib
import json
import re
from pathlib import Path
from uuid import uuid4

import httpx

from ..video.media import PublicHTTPTransport, public_https
from ..repositories import FEATURE_ROOT


MAX_DIAGNOSTICS_BYTES = 64 * 1024 * 1024
CHUNK_CHARS = 8192  # Worst case JSON escapes stay well below the 256 KiB result cap.


def validate_payload(raw, info):
    if len(raw) != info['bytes'] or hashlib.sha256(raw).hexdigest() != info['sha256']:
        raise ValueError('진단 파일 크기 또는 해시가 일치하지 않습니다.')
    value = json.loads(raw)
    if (not isinstance(value, dict) or not isinstance(value.get('serverCorrection'), dict)
            or not isinstance(value.get('declarativeValidation'), dict)):
        raise ValueError('진단 파일에 필수 실행 결과가 없습니다.')
    return value


async def read_text_diagnostics(client, operation, job, emit, info, invoke, directory):
    chars = info.get('chars')
    if type(chars) is not int or not 0 < chars <= info['bytes']:
        raise RuntimeError('Blender 진단 텍스트 길이가 올바르지 않습니다.')
    job_key = str(job.get('id') or info['sha256'])
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,128}', job_key):
        raise RuntimeError('진단 파일 작업 ID가 올바르지 않습니다.')
    folder = Path(directory) if directory is not None else FEATURE_ROOT.parent / 'runtime/diagnostics/scene-results' / job_key
    path = folder / info['name']
    job['sceneDiagnosticsRef'] = {**info, 'projectId': operation['projectId'],
        'operationId': operation['id'], 'revision': operation.get('revisionAfter')}
    emit('checkpoint', None)
    if path.is_file() and path.stat().st_size == info['bytes']:
        try:
            value = validate_payload(path.read_bytes(), info)
        except (ValueError, UnicodeError):
            pass
        else:
            job['sceneDiagnosticsRef']['localPath'] = str(path)
            return value
    chunks = []
    for offset in range(0, chars, CHUNK_CHARS):
        end = min(chars, offset + CHUNK_CHARS)
        code = (f"_text=bpy.data.texts.get({info['name']!r})\n"
                "if _text is None:\n    raise RuntimeError('Diagnostic text missing')\n"
                "_value=_text.as_string()\n"
                f"result={{'offset':{offset},'chars':len(_value),'text':_value[{offset}:{end}]}}")
        data = await invoke(client, 'query_python', {'projectId': operation['projectId'],
            'operationId': 'diagnostics-read-' + uuid4().hex[:20], 'waitSeconds': 8, 'code': code}, emit)
        query = data.get('operation') or {}
        if (query.get('status') != 'succeeded' or query.get('projectId', operation['projectId']) != operation['projectId']
                or operation.get('revisionAfter') is not None and query.get('revisionBefore') != operation['revisionAfter']):
            raise RuntimeError('진단 조회 중 장면 리비전이 변경되었거나 조회가 실패했습니다. 장면을 재실행하지 않았습니다.')
        part = query.get('result')
        if (not isinstance(part, dict) or part.get('offset') != offset or part.get('chars') != chars
                or not isinstance(part.get('text'), str) or len(part['text']) != end - offset):
            raise RuntimeError('진단 텍스트 조각의 순서 또는 길이가 일치하지 않습니다.')
        chunks.append(part['text'])
    raw = ''.join(chunks).encode('utf-8')
    value = validate_payload(raw, info)
    folder.mkdir(parents=True, exist_ok=True)
    partial = path.with_name(path.name + '.' + uuid4().hex + '.part')
    try:
        partial.write_bytes(raw)
        partial.replace(path)
    finally:
        partial.unlink(missing_ok=True)
    job['sceneDiagnosticsRef']['localPath'] = str(path)
    emit('checkpoint', None)
    emit('log', '[previs-diagnostics] JSON 저장 완료 · ' + info['name'] + ' · '
         + str(len(raw)) + '바이트 · 분할 조회 ' + str(len(chunks)) + '회 · 추가 AI 호출 없음')
    return value


async def download_diagnostics(download):
    url = download.get('url')
    await public_https(url)
    chunks, size = [], 0
    async with httpx.AsyncClient(timeout=60, follow_redirects=False, trust_env=False,
                                 transport=PublicHTTPTransport()) as http:
        async with http.stream('GET', url, headers=download.get('headers')) as response:
            response.raise_for_status()
            async for chunk in response.aiter_bytes():
                size += len(chunk)
                if size > MAX_DIAGNOSTICS_BYTES:
                    raise RuntimeError('장면 진단 파일의 다운로드 크기 제한을 초과했습니다.')
                chunks.append(chunk)
    return b''.join(chunks)


async def load_scene_diagnostics(client, operation, job, emit, *, invoke, download=None, directory=None):
    """Support legacy inline results and restore all new artifact data losslessly."""
    summary = operation.get('result') or {}
    if not isinstance(summary, dict):
        raise RuntimeError('장면 실행 결과 형식이 올바르지 않습니다.')
    if 'sceneDiagnostics' not in summary:
        return summary
    info = summary['sceneDiagnostics']
    if (not isinstance(info, dict) or info.get('version') != 1
            or not isinstance(info.get('name'), str)
            or not re.fullmatch(r'previs-diagnostics(?:-[A-Za-z0-9_]{1,64})?\.json', info['name'])
            or info.get('mediaType') != 'application/json'
            or type(info.get('bytes')) is not int or not 0 < info['bytes'] <= MAX_DIAGNOSTICS_BYTES
            or not isinstance(info.get('sha256'), str)
            or not re.fullmatch(r'[a-f0-9]{64}', info['sha256'])):
        raise RuntimeError('장면 진단 파일 참조 형식이 올바르지 않습니다.')
    if info.get('transport') == 'blender_text_chunks':
        return await read_text_diagnostics(client, operation, job, emit, info, invoke, directory)
    if info.get('transport') is not None:
        raise RuntimeError('지원하지 않는 진단 전달 방식입니다.')
    artifacts = [a for a in operation.get('generatedArtifacts', []) if isinstance(a, dict)
                 and a.get('name') == info['name'] and a.get('mediaType') == 'application/json' and a.get('id')]
    if len(artifacts) != 1:
        raise RuntimeError('장면 구성 후 진단 JSON 파일을 식별하지 못했습니다. 장면을 재실행하지 않았습니다.')
    arguments = {'projectId': operation['projectId'], 'operationId': operation['id'],
                 'artifactId': artifacts[0]['id']}
    tool = next((t['name'] for t in getattr(client, 'definitions', [])
                 if t['name'].endswith('scene_builder_3d_get_artifact')), 'scene_builder_3d_get_artifact')
    job['sceneDiagnosticsRef'] = {'tool': tool, 'arguments': arguments, **info}
    emit('checkpoint', None)
    try:
        content = await invoke(client, 'get_artifact', arguments, emit)
        link = content.get('download') or {}
        if link.get('method') != 'GET':
            raise ValueError('JSON 파일 다운로드 방식이 올바르지 않습니다.')
        raw = await (download or download_diagnostics)(link)
        value = validate_payload(raw, info)
    except (ValueError, KeyError, TypeError, httpx.HTTPError, RuntimeError) as error:
        # Do not echo signed URLs or response headers into operational logs.
        raise RuntimeError('장면 구성 후 진단 파일을 복원하지 못했습니다 · '
                           + type(error).__name__ + ' · 장면을 재실행하지 않았습니다.') from error
    emit('log', '[previs-diagnostics] JSON 파일 복원 완료 · ' + info['name']
         + ' · ' + str(len(raw)) + '바이트 · 추가 AI 호출 없음')
    return value
