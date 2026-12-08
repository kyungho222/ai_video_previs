"""Remote tool calls and idempotent project creation reconciliation."""
import asyncio
import json

import httpx

from ai_video.jutsu_auth.connection_state import classify_failure
from ..remote_tools import call_tool, result_data, settle_operation, tool_kind

PROJECT_LOOKUP_DELAYS = (0, 1, 3)
PROJECT_LOOKUP_PAGE_LIMIT = 5
PROJECT_LOOKUP_TIMEOUT_SECONDS = 45
PROJECT_RPC_ERRORS = (RuntimeError, TimeoutError, ConnectionError, httpx.RequestError)
PROJECT_UNCONFIRMED = '프로젝트 생성 여부를 확인하지 못했습니다. 중복 생성을 중단했습니다.'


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
        raise RuntimeError('프리비즈 도구 응답이 올바르지 않습니다: ' + kind)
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
                emit('log', f'[previs-project] 목록 확인 · 회차={attempt} · 페이지={page} · 일치={len(matches)}')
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
    if not previous or previous.get('state') not in ('submitted', 'unconfirmed', 'confirmed'):
        job['projectCreation'] = {'name': name, 'state': 'submitted'}
        emit('checkpoint', None)
        try:
            data = await invoke(client, 'create_project', {'name': name}, emit)
            project = data.get('project')
            ident = data.get('projectId')
            if not ident and isinstance(project, dict):
                ident = project.get('id') or project.get('projectId')
        except PROJECT_RPC_ERRORS as error:
            failure = classify_failure(error)
            emit('log', f"[previs-project] 생성 응답 확인 실패 · {failure['category']} · {failure.get('errorType')}")

    if not isinstance(ident, str) or not ident:
        job['projectCreation'] = {'name': name, 'state': 'unconfirmed'}
        emit('checkpoint', None)
        emit('log', '[previs-project] 생성 확인 지연 · 새로 생성하지 않고 목록 확인')
        try:
            ident = await _find_project(client, name, emit)
        except PROJECT_RPC_ERRORS as error:
            failure = classify_failure(error)
            emit('log', f"[previs-project] 목록 확인 실패 · {failure['category']} · {failure.get('errorType')}")
            if failure.get('authenticationRequired') or getattr(client, 'status', {}).get('state') == 'authorizing':
                raise RuntimeError(PROJECT_UNCONFIRMED + ' Higgsfield 인증을 다시 연결하세요.') from None
        if not ident:
            raise RuntimeError(PROJECT_UNCONFIRMED)
    job['sceneProjectId'] = ident
    job['remoteProjects'] = [ident]
    job['projectCreation']['state'] = 'confirmed'
    emit('checkpoint', None)
    return ident
