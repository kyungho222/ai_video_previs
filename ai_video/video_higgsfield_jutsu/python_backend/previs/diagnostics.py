"""Restore diagnostics by bounded read-only queries, never repeat scene creation."""
import hashlib
import base64
import binascii
import json
import re
import time
import zlib
from pathlib import Path
from uuid import uuid4

import httpx

from ..video.media import PublicHTTPTransport, public_https
from ..storage.repositories import FEATURE_ROOT


MAX_DIAGNOSTICS_BYTES = 64 * 1024 * 1024
CHUNK_CHARS = 16384  # Even non-BMP JSON escapes (12 bytes/char) leave envelope room.
ENCODED_CHUNK_CHARS = 192 * 1024  # Base64 is ASCII and needs no JSON escaping.


def restore_text_payload(text, info):
    """Validate transfer separately from bounded, lossless original restoration."""
    if info.get('encoding') is None:
        raw = text.encode('utf-8')
    else:
        try:
            wire = text.encode('ascii')
            if len(wire) != info['encodedBytes'] or hashlib.sha256(wire).hexdigest() != info['encodedSha256']:
                raise ValueError('진단 압축 전송 크기 또는 해시가 일치하지 않습니다.')
            packed = base64.b64decode(wire, validate=True)
            decoder = zlib.decompressobj()
            raw = decoder.decompress(packed, info['bytes'] + 1)
            if len(raw) != info['bytes'] or not decoder.eof or decoder.unused_data or decoder.unconsumed_tail:
                raise ValueError('진단 압축 데이터가 잘렸거나 복원 크기 제한을 초과했습니다.')
        except (UnicodeError, binascii.Error, zlib.error) as error:
            raise ValueError('진단 압축 데이터 형식이 올바르지 않습니다.') from error
    value = validate_payload(raw, info)
    if len(raw.decode('utf-8')) != info['chars']:
        raise ValueError('진단 원본 문자 수가 일치하지 않습니다.')
    return raw, value


def validate_payload(raw, info):
    if len(raw) != info['bytes'] or hashlib.sha256(raw).hexdigest() != info['sha256']:
        raise ValueError('진단 파일 크기 또는 해시가 일치하지 않습니다.')
    value = json.loads(raw)
    if (not isinstance(value, dict) or not isinstance(value.get('serverCorrection'), dict)
            or not isinstance(value.get('declarativeValidation'), dict)):
        raise ValueError('진단 파일에 필수 실행 결과가 없습니다.')
    return value


async def read_text_diagnostics(client, operation, job, emit, info, invoke, directory, *, inline=None):
    started = time.monotonic()
    chars = info.get('chars')
    if type(chars) is not int or not 0 < chars <= info['bytes']:
        raise RuntimeError('Blender 진단 텍스트 길이가 올바르지 않습니다.')
    encoding = info.get('encoding')
    if encoding not in (None, 'zlib-base64'):
        raise RuntimeError('지원하지 않는 진단 텍스트 인코딩입니다.')
    if encoding and (type(info.get('encodedChars')) is not int
            or not 0 < info['encodedChars'] <= MAX_DIAGNOSTICS_BYTES * 2
            or type(info.get('encodedBytes')) is not int
            or info.get('encodedBytes') != info['encodedChars']
            or not isinstance(info.get('encodedSha256'), str)
            or not re.fullmatch(r'[a-f0-9]{64}', info['encodedSha256'])):
        raise RuntimeError('진단 압축 전송 메타데이터가 올바르지 않습니다.')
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
            cached = path.read_bytes()
            value = validate_payload(cached, info)
            if len(cached.decode('utf-8')) != chars:
                raise ValueError('진단 캐시 문자 수가 일치하지 않습니다.')
        except (ValueError, UnicodeError):
            pass
        else:
            job['sceneDiagnosticsRef']['localPath'] = str(path)
            job['sceneDiagnosticsRef']['transfer'] = {'cacheHit': True, 'queryCount': 0,
                'seconds': time.monotonic() - started}
            return value
    transfer_chars = info['encodedChars'] if encoding else chars
    restored = None
    if (encoding == 'zlib-base64' and isinstance(inline, str)
            and len(inline) == transfer_chars <= 32 * 1024):
        try:
            restored = restore_text_payload(inline, info)
        except ValueError:
            pass  # Re-read from the committed scene if the operation response was corrupted.
    if restored is None:
        chunks = []
        query_seconds = []
        chunk_chars = ENCODED_CHUNK_CHARS if encoding else CHUNK_CHARS
        for offset in range(0, transfer_chars, chunk_chars):
            end = min(transfer_chars, offset + chunk_chars)
            code = (f"_text=bpy.data.texts.get({info['name']!r})\n"
                    "if _text is None:\n    raise RuntimeError('Diagnostic text missing')\n"
                    "_value=_text.as_string()\n"
                    f"result={{'offset':{offset},'chars':len(_value),'text':_value[{offset}:{end}]}}")
            query_started = time.monotonic()
            query_id = 'diagnostics-read-' + uuid4().hex[:20]
            data = await invoke(client, 'query_python', {'projectId': operation['projectId'],
                'operationId': query_id, 'waitSeconds': 8, 'code': code}, emit)
            query_seconds.append(time.monotonic() - query_started)
            query = data.get('operation') or {}
            if (query.get('status') != 'succeeded' or query.get('id', query_id) != query_id
                    or query.get('projectId', operation['projectId']) != operation['projectId']
                    or operation.get('revisionAfter') is not None and query.get('revisionBefore') != operation['revisionAfter']):
                raise RuntimeError('진단 조회 중 장면 리비전이 변경되었거나 조회가 실패했습니다. 장면을 재실행하지 않았습니다.')
            part = query.get('result')
            if (not isinstance(part, dict) or part.get('offset') != offset or part.get('chars') != transfer_chars
                    or not isinstance(part.get('text'), str) or len(part['text']) != end - offset):
                raise RuntimeError('진단 텍스트 조각의 순서 또는 길이가 일치하지 않습니다.')
            chunks.append(part['text'])
        raw, value = restore_text_payload(''.join(chunks), info)
    else:
        raw, value = restored
        chunks, query_seconds = [], []
    folder.mkdir(parents=True, exist_ok=True)
    partial = path.with_name(path.name + '.' + uuid4().hex + '.part')
    try:
        partial.write_bytes(raw)
        partial.replace(path)
    finally:
        partial.unlink(missing_ok=True)
    job['sceneDiagnosticsRef']['localPath'] = str(path)
    job['sceneDiagnosticsRef']['transfer'] = {'cacheHit': False, 'encoding': encoding or 'plain',
        'originalBytes': len(raw), 'transferredChars': transfer_chars,
        'queryCount': len(chunks), 'querySeconds': query_seconds, 'inline': restored is not None,
        'seconds': time.monotonic() - started}
    emit('checkpoint', None)
    emit('log', '[previs-diagnostics] JSON 저장 완료 · ' + info['name'] + ' · '
         + str(len(raw)) + '바이트 · 전송 ' + str(transfer_chars) + '문자 · 조회 '
         + str(len(chunks)) + '회 · 추가 AI 호출 없음')
    return value


async def download_diagnostics(download, *, max_bytes=MAX_DIAGNOSTICS_BYTES):
    url = download.get('url')
    await public_https(url)
    chunks, size = [], 0
    async with httpx.AsyncClient(timeout=60, follow_redirects=False, trust_env=False,
                                 transport=PublicHTTPTransport()) as http:
        async with http.stream('GET', url, headers=download.get('headers')) as response:
            response.raise_for_status()
            async for chunk in response.aiter_bytes():
                size += len(chunk)
                if size > max_bytes:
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
        return await read_text_diagnostics(client, operation, job, emit, info, invoke, directory,
                                           inline=summary.get('sceneDiagnosticsInline'))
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
