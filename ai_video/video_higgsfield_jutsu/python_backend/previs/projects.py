"""Remote tool calls and idempotent project creation reconciliation."""
import asyncio
import json
import re
import time

import httpx

from ai_video.jutsu_auth.connection_state import classify_failure
from ..integrations.remote_tools import call_tool, result_data, settle_operation, tool_kind

PROJECT_LOOKUP_DELAYS = (0, 1, 3)
PROJECT_LOOKUP_PAGE_LIMIT = 5
PROJECT_LOOKUP_TIMEOUT_SECONDS = 45
PROJECT_RPC_ERRORS = (RuntimeError, TimeoutError, ConnectionError, httpx.RequestError)
PROJECT_UNCONFIRMED = '프로젝트 생성 여부를 확인하지 못했습니다. 중복 생성을 중단했습니다.'


def _id_field_types(data):
    project = data.get('project')
    types = {'projectId': type(data.get('projectId')).__name__}
    if isinstance(project, dict):
        types.update({f'project.{key}': type(project.get(key)).__name__ for key in ('id', 'projectId')})
    elif 'project' in data:
        types['project'] = type(project).__name__
    return types


def _rpc_diagnostic(error):
    failure = classify_failure(error)
    diagnostic = {key: failure[key] for key in ('category', 'errorType', 'httpStatus', 'errno', 'rpcCode')
                  if failure.get(key) is not None}
    response = getattr(error, 'tool_response', None)
    diagnostic['toolResponseReceived'] = isinstance(response, dict)
    if not isinstance(response, dict):
        return diagnostic
    diagnostic['toolError'] = response.get('isError') is True
    data = result_data(response)
    if isinstance(data, dict):
        diagnostic['idFieldTypes'] = _id_field_types(data)
        detail = data.get('error')
        if isinstance(detail, dict):
            code = detail.get('code')
            if type(code) is int or isinstance(code, str) and re.fullmatch(r'[A-Z][A-Z0-9_]{2,63}', code):
                diagnostic['remoteCode'] = code
            for key, expected in (('status', int), ('retryable', bool)):
                if type(detail.get(key)) is expected:
                    diagnostic[key] = detail[key]
    return diagnostic


def _project_log(emit, message, facts):
    emit('log', f'[previs-project] {message} · ' + json.dumps(facts, ensure_ascii=False))


async def invoke(client, kind, arguments, emit):
    tool = next((t for t in client.definitions if tool_kind(t['name']) == kind), None)
    if tool is None:
        raise RuntimeError('프리비즈 실행 도구가 없습니다: ' + kind)
    emit('payload', {'endpoint': client.status.get('endpoint'), 'tool': tool['name'], 'arguments': arguments})
    response = await call_tool(client, tool['name'], arguments, emit)
    emit('response', response)
    response = await settle_operation(client, response, emit)
    data = result_data(response)
    if not isinstance(data, dict):
        error = RuntimeError('프리비즈 도구 응답이 올바르지 않습니다: ' + kind)
        error.tool_response = response
        raise error
    if data.get('ok') is False and not (
        kind == 'run_python' and (data.get('operation') or {}).get('status') in ('failed', 'timed_out', 'expired')
    ):
        error = RuntimeError(json.dumps(data.get('error') or data, ensure_ascii=False))
        error.tool_response = response
        raise error
    return data

async def _find_project(client, name, emit):
    async with asyncio.timeout(PROJECT_LOOKUP_TIMEOUT_SECONDS):
        for attempt, delay in enumerate(PROJECT_LOOKUP_DELAYS, start=1):
            if delay:
                await asyncio.sleep(delay)
            arguments, cursors, matches = {}, set(), set()
            for page in range(1, PROJECT_LOOKUP_PAGE_LIMIT + 1):
                data = await invoke(client, 'list_projects', arguments, emit)
                rows = data.get('projects', data.get('items'))
                if isinstance(rows, dict):
                    rows = rows.get('items')
                if not isinstance(rows, list):
                    raise RuntimeError('프로젝트 목록 응답 형식이 올바르지 않습니다.')
                for project in rows:
                    if isinstance(project, dict) and project.get('name') == name:
                        ident = project.get('id') or project.get('projectId')
                        if not isinstance(ident, str) or not ident:
                            raise RuntimeError('확인된 프로젝트 식별자가 없습니다.')
                        matches.add(ident)
                cursor = data.get('nextCursor')
                next_page = '다음 페이지 있음' if cursor else '마지막 페이지'
                emit('log', f'[previs-project] 목록 확인 · 회차={attempt} · 페이지={page} '
                            f'· 조회={len(rows)} · 일치={len(matches)} · {next_page}')
                if len(matches) > 1:
                    emit('log', '[previs-project] 같은 이름의 프로젝트가 여러 개입니다.')
                    raise RuntimeError('같은 이름의 프로젝트가 여러 개입니다.')
                if cursor is None or cursor == '':
                    if matches:
                        return matches.pop()
                    break
                if not isinstance(cursor, str) or cursor in cursors:
                    emit('log', '[previs-project] 다음 페이지 커서가 잘못되었거나 반복되었습니다.')
                    raise RuntimeError('프로젝트 목록의 다음 페이지를 확인할 수 없습니다.')
                cursors.add(cursor)
                arguments = {'cursor': cursor}
            else:
                emit('log', '[previs-project] 프로젝트 목록 조회 범위를 초과했습니다.')
                if matches:
                    # An incomplete scan cannot establish a unique match.
                    return None
    return None


async def ensure_project(client, job, emit):
    """One unique project per job; an uncertain create is reconciled, never replayed."""
    if job.get('sceneProjectId'):
        return job['sceneProjectId']
    name = 'Previs-' + str(job['id'])
    previous = job.get('projectCreation')
    ident = None
    confirmation_source = 'create_project'
    if not previous or previous.get('state') not in ('submitted', 'unconfirmed', 'confirmed'):
        job['projectCreation'] = {'name': name, 'state': 'submitted'}
        started = time.monotonic()
        emit('checkpoint', None)
        try:
            data = await invoke(client, 'create_project', {'name': name}, emit)
            project = data.get('project')
            ident = data.get('projectId')
            if not ident and isinstance(project, dict):
                ident = project.get('id') or project.get('projectId')
            diagnostic = {'result': 'id_received' if isinstance(ident, str) and ident else 'id_missing',
                          'toolResponseReceived': True, 'idFieldTypes': _id_field_types(data)}
        except PROJECT_RPC_ERRORS as error:
            diagnostic = {'result': 'call_failed', **_rpc_diagnostic(error)}
        diagnostic['seconds'] = round(time.monotonic() - started, 2)
        job['projectCreation']['createDiagnostic'] = diagnostic
        if diagnostic['result'] != 'id_received':
            _project_log(emit, '생성 응답', diagnostic)

    if not isinstance(ident, str) or not ident:
        confirmation_source = 'list_projects'
        job.setdefault('projectCreation', {'name': name})['state'] = 'unconfirmed'
        emit('checkpoint', None)
        emit('log', f'[previs-project] 목록 확인 시작 · 이름={name} · 회당 최대 {PROJECT_LOOKUP_PAGE_LIMIT}페이지')
        lookup_started = time.monotonic()
        lookup_error = None
        try:
            ident = await _find_project(client, name, emit)
        except PROJECT_RPC_ERRORS as error:
            failure = classify_failure(error)
            lookup_error = _rpc_diagnostic(error)
            if failure.get('authenticationRequired') or getattr(client, 'status', {}).get('state') == 'authorizing':
                job['projectCreation']['lookupDiagnostic'] = {'result': 'call_failed', **lookup_error}
                _project_log(emit, '목록 확인 실패', lookup_error)
                emit('checkpoint', None)
                raise RuntimeError(PROJECT_UNCONFIRMED + ' Higgsfield 인증을 다시 연결하세요.') from None
        lookup = {'result': 'confirmed' if ident else 'call_failed' if lookup_error else 'no_confirmed_match',
                  'seconds': round(time.monotonic() - lookup_started, 2), **(lookup_error or {})}
        job['projectCreation']['lookupDiagnostic'] = lookup
        if not ident:
            _project_log(emit, '목록 확인 결과', lookup)
            emit('checkpoint', None)
            raise RuntimeError(PROJECT_UNCONFIRMED)
    job['sceneProjectId'] = ident
    job['remoteProjects'] = [ident]
    job['projectCreation'].update(state='confirmed', confirmationSource=confirmation_source)
    emit('log', f'[previs-project] projectId={ident}')
    emit('checkpoint', None)
    return ident
