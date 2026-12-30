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
PROJECT_RATE_LIMIT_WAIT_SECONDS = 8
PROJECT_RATE_LIMIT_MAX_PAUSE = 30


class ExternalPrevisError(RuntimeError):
    '''Exterior transport failed without invalidating the prepared scene.'''


class DeferredPrevisConnection:
    def __init__(self, agent):
        self.agent = agent
        self.checked = False

    async def ready(self, job, emit):
        if not self.checked:
            try:
                await self.agent._connect(job, emit)
            except (RuntimeError, TimeoutError, OSError, httpx.HTTPError) as error:
                raise ExternalPrevisError('Higgsfield 연결 실패 · 준비된 실행 데이터 보존') from error
            self.checked = True

    def __getattr__(self, name):
        return getattr(self.agent.client, name)


def _confirmed_rate_rejection(diagnostic):
    return (diagnostic.get('status') == 429 and diagnostic.get('retryable') is True
            and diagnostic.get('remoteCode') in ('RATE_LIMITED', 'TOO_MANY_REQUESTS'))


def _rate_pause(diagnostic):
    delay = diagnostic.get('retryAfterSeconds', PROJECT_RATE_LIMIT_WAIT_SECONDS)
    return max(1, delay)
PROJECT_RPC_ERRORS = (RuntimeError, TimeoutError, ConnectionError, httpx.HTTPError)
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
            for key, expected in (('status', int), ('retryable', bool), ('retryAfterSeconds', int)):
                if type(detail.get(key)) is expected:
                    diagnostic[key] = detail[key]
            upstream = detail.get('cause')
            if isinstance(upstream, dict):
                code = upstream.get('code')
                if isinstance(code, str) and re.fullmatch(r'[A-Z][A-Z0-9_]{2,63}', code):
                    diagnostic['upstreamCode'] = code
                if type(upstream.get('status')) is int:
                    diagnostic['upstreamStatus'] = upstream['status']
            request_id = detail.get('requestId') or data.get('requestId')
            if isinstance(request_id, str) and re.fullmatch(r'(?:req[_-][a-zA-Z0-9_-]{6,64}|[a-fA-F0-9-]{16,64})', request_id):
                diagnostic['remoteRequestId'] = request_id
            # Retain a provider-reported reason without logging arbitrary error
            # text, which can include credentials and private URLs.
            message = detail.get('message')
            if isinstance(message, str):
                for reason, pattern in (
                    ('project_limit', r'project (?:quota|limit)|maximum number of projects'),
                    ('queue_full', r'queue (?:is )?full|queue capacity'),
                    ('concurrency_limit', r'concurren(?:t|cy) (?:request |job )?limit'),
                    ('credit_limit', r'insufficient credits|out of credits'),
                    ('rate_limit', r'rate.limit|too many requests'),
                ):
                    if re.search(pattern, message, re.I):
                        diagnostic['remoteReason'] = reason
                        break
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
    creation = previous or {'name': name, 'state': 'new'}
    job['projectCreation'] = creation
    while creation['state'] in ('new', 'rate_limited'):
        if creation['state'] == 'rate_limited':
            delay = max(0, creation['resumeAfter'] - time.time())
            if creation['attempts'] >= 2 or delay > PROJECT_RATE_LIMIT_MAX_PAUSE:
                raise ExternalPrevisError('Higgsfield 호출 제한 · 준비된 실행 데이터 보존')
            emit('log', f'[previs-project] 호출 제한 · {delay:.1f}초 대기 후 같은 설계로 한 번 재개')
            if delay:
                await asyncio.sleep(delay)
        creation.update(state='submitted', attempts=creation.get('attempts', 0) + 1)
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
        creation['createDiagnostic'] = diagnostic
        if diagnostic.get('status', diagnostic.get('httpStatus')) == 429:
            pause = _rate_pause(diagnostic)
            creation['resumeAfter'] = time.time() + pause
            if _confirmed_rate_rejection(diagnostic):
                creation['state'] = 'rate_limited'
                action = ('대기 후 같은 설계로 재시도'
                          if creation['attempts'] < 2 and pause <= PROJECT_RATE_LIMIT_MAX_PAUSE
                          else '재시도 한도 도달 · 준비된 설계 보존')
            else:
                # The provider did not confirm rejection. Wait before read-only reconciliation.
                creation['state'] = 'unconfirmed'
                action = ('대기 후 기존 프로젝트 조회' if pause <= PROJECT_RATE_LIMIT_MAX_PAUSE
                          else '대기 한도 초과 · 준비된 설계 보존')
            reasons = {'project_limit': '프로젝트 한도', 'queue_full': '공급사 대기열 가득 참',
                       'concurrency_limit': '동시 실행 한도', 'credit_limit': '크레딧 한도',
                       'rate_limit': '요청 빈도 제한'}
            reason = reasons.get(diagnostic.get('remoteReason'), '세부 사유 미확인')
            code = diagnostic.get('remoteCode') or diagnostic.get('upstreamCode') or '-'
            request_id = diagnostic.get('remoteRequestId', '-')
            retry_after = diagnostic.get('retryAfterSeconds')
            retry_hint = '미제공' if retry_after is None else f'{retry_after}초'
            emit('log', f'[previs-project] Higgsfield 호출 제한 · 작업={job["id"]} · 프로젝트 생성 · HTTP 429 '
                        f'· 사유={reason} · 코드={code} · 공급사 요청 ID={request_id} '
                        f'· 공급사 대기 안내={retry_hint} · 적용 대기={pause:g}초 · {action}')
            emit('checkpoint', None)
        elif diagnostic['result'] != 'id_received':
            _project_log(emit, '생성 응답', diagnostic)

    if not isinstance(ident, str) or not ident:
        confirmation_source = 'list_projects'
        job.setdefault('projectCreation', {'name': name})['state'] = 'unconfirmed'
        emit('checkpoint', None)
        emit('log', f'[previs-project] 목록 확인 시작 · 이름={name} · 회당 최대 {PROJECT_LOOKUP_PAGE_LIMIT}페이지')
        lookup_started = time.monotonic()
        pause = max(0, creation.get('resumeAfter', 0) - time.time())
        if pause > PROJECT_RATE_LIMIT_MAX_PAUSE:
            raise ExternalPrevisError(PROJECT_UNCONFIRMED)
        if pause:
            await asyncio.sleep(pause)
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
                raise ExternalPrevisError(PROJECT_UNCONFIRMED + ' Higgsfield 인증을 다시 연결하세요.') from None
        lookup = {'result': 'confirmed' if ident else 'call_failed' if lookup_error else 'no_confirmed_match',
                  'seconds': round(time.monotonic() - lookup_started, 2), **(lookup_error or {})}
        job['projectCreation']['lookupDiagnostic'] = lookup
        if not ident:
            _project_log(emit, '목록 확인 결과', lookup)
            emit('checkpoint', None)
            raise ExternalPrevisError(PROJECT_UNCONFIRMED)
    job['sceneProjectId'] = ident
    job['remoteProjects'] = [ident]
    job['projectCreation'].update(state='confirmed', confirmationSource=confirmation_source)
    emit('log', f'[previs-project] projectId={ident}')
    emit('checkpoint', None)
    return ident
