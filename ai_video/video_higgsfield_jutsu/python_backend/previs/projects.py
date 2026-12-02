"""Remote tool calls and idempotent project creation reconciliation."""
import json
import httpx
from ..remote_tools import call_tool, result_data, settle_operation, tool_kind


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

async def ensure_project(client, job, emit):
    """One unique project per job; an uncertain create is reconciled, never replayed."""
    if job.get('sceneProjectId'):
        return job['sceneProjectId']
    name = 'Previs-' + str(job['id'])
    previous = job.get('projectCreation')
    job['projectCreation'] = {'name': name, 'state': 'submitted'}
    emit('checkpoint', None)
    try:
        if previous and previous.get('state') in ('submitted', 'unconfirmed'):
            raise RuntimeError('이전 프로젝트 생성 요청을 먼저 확인합니다.')
        data = await invoke(client, 'create_project', {'name': name}, emit)
        project = data.get('project') or {}
        ident = data.get('projectId') or project.get('id') or project.get('projectId')
        if not isinstance(ident, str) or not ident:
            raise RuntimeError('프로젝트 생성 결과에 식별자가 없습니다.')
    except (RuntimeError, TimeoutError, ConnectionError, httpx.RequestError):
        emit('log', '[previs-project] 생성 확인 지연 · 새로 생성하지 않고 목록 확인')
        data = await invoke(client, 'list_projects', {}, emit)
        rows = data.get('projects') or data.get('items') or []
        if isinstance(rows, dict):
            rows = rows.get('items', [])
        matches = [p for p in rows if isinstance(p, dict) and p.get('name') == name]
        if len(matches) != 1:
            job['projectCreation']['state'] = 'unconfirmed'
            emit('checkpoint', None)
            raise RuntimeError('프로젝트 생성 여부를 확인하지 못했습니다. 중복 생성을 중단했습니다.') from None
        ident = matches[0].get('id') or matches[0].get('projectId')
        if not isinstance(ident, str) or not ident:
            raise RuntimeError('확인된 프로젝트 식별자가 없습니다.')
    job['sceneProjectId'] = ident
    job['remoteProjects'] = [ident]
    job['projectCreation']['state'] = 'confirmed'
    emit('checkpoint', None)
    return ident
