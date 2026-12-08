"""MCP session owner, tool discovery, connection recovery and call queue."""
import asyncio
import contextlib
import logging
import re
import time

from anyio import CancelScope

from .storage import OAuthStorage
from .oauth_flow import OAuthFlow
from .call_wait import wait_connected, wait_call_result
from .connection_state import classify_failure, ConnectionFailure

ENDPOINT = "https://mcp.higgsfield.ai/mcp"
TOOL_DISCOVERY_TIMEOUT_SECONDS = 180
PRESET_TOOL_TIMEOUT_SECONDS = 25
TOOL_PATTERN = re.compile(
    r"(?:^|_)scene_builder_3d_(create_project|list_projects|get_project|query_python|"
    r"run_python|get_operation|get_artifact|get_blend|get_glb|search_assets|import_asset|show_scene)$"
)
WORKFLOW_TOOL_PATTERN = re.compile(r"(?:^|_)get_preset_instructions$")
PROJECT_CALL_PATTERN = re.compile(r"(?:^|_)scene_builder_3d_(create_project|list_projects)$")


class JutsuPythonClient:
    def __init__(self, storage_path, redirect_url):
        self.storage = OAuthStorage(storage_path)
        self.redirect_url = redirect_url
        self.definitions = []
        self.status = {
            "state": "disconnected",
            "message": "Higgsfield 인증이 필요합니다.",
            "endpoint": ENDPOINT,
            "tools": [],
        }
        self._task = None
        self._ready = asyncio.Event()
        self._calls = asyncio.Queue()
        self._oauth_flow = OAuthFlow(self.storage, self.status.update, self._ready.set)
        self._authorization_url = None
        self._active_call = None
        self._active_future = None
        self._transport_scope = None
        self._health_lock = asyncio.Lock()
        self._recovery_lock = asyncio.Lock()

    @property
    def _authorization_url(self):
        return self._oauth_flow.authorization_url

    @_authorization_url.setter
    def _authorization_url(self, value):
        self._oauth_flow.authorization_url = value

    async def _redirect(self, url):
        return await self._oauth_flow.redirect(url)

    async def _callback(self):
        return await self._oauth_flow.callback()

    @contextlib.asynccontextmanager
    async def _open_transport(self, provider):
        from mcp.client.streamable_http import streamablehttp_client

        # SDK cleanup may itself wait on the dead transport. Keep cancellation
        # active through that cleanup when a project call loses its deadline.
        with CancelScope() as scope:
            self._transport_scope = scope
            try:
                async with streamablehttp_client(ENDPOINT, auth=provider) as streams:
                    yield streams
            finally:
                self._transport_scope = None

    async def _run(self):
        # A transport task group can cancel call_tool before raising its grouped
        # network error. Keep the dequeued receipt until the owner has unwound.
        pending_future = None
        pending_name = None
        pending_started = None
        connection_failure = None
        started = time.time()
        try:
            from mcp import ClientSession
            from .oauth_provider import create_provider
            from mcp.shared.auth import OAuthClientMetadata
            from pydantic import AnyUrl

            provider = create_provider(
                server_url=ENDPOINT,
                client_metadata=OAuthClientMetadata(
                    client_name="3D Jutsu Previs Console Python",
                    redirect_uris=[AnyUrl(self.redirect_url)],
                    grant_types=["authorization_code", "refresh_token"],
                    response_types=["code"],
                    token_endpoint_auth_method="none",
                ),
                storage=self.storage,
                redirect_handler=self._redirect,
                callback_handler=self._callback,
            )
            # All transport contexts are entered/exited in this owner task.
            async with self._open_transport(provider) as (read, write, _):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    self._authorization_url = None
                    self.status.update(
                        state="connecting",
                        message="Higgsfield 인증 완료. 3D 도구 목록을 확인하고 있습니다.",
                    )
                    self._ready.set()
                    tools, cursor = [], None
                    try:
                        async with asyncio.timeout(TOOL_DISCOVERY_TIMEOUT_SECONDS):
                            while True:
                                page = await session.list_tools(cursor=cursor)
                                tools.extend(page.tools)
                                cursor = page.nextCursor
                                if not cursor:
                                    break
                    except TimeoutError:
                        self.status.update(
                            state="unavailable",
                            message="Higgsfield 인증은 완료됐지만 도구 목록 조회 시간이 초과되었습니다. 잠시 후 다시 연결하세요.",
                            tools=[],
                        )
                        return
                    self.definitions = [
                        t.model_dump(mode="json", by_alias=True)
                        for t in tools
                        if TOOL_PATTERN.search(t.name) or WORKFLOW_TOOL_PATTERN.search(t.name)
                    ]
                    kinds = {
                        match.group(1)
                        for t in self.definitions
                        if (match := TOOL_PATTERN.search(t["name"]))
                    }
                    available = {
                        "create_project",
                        "get_project",
                        "run_python",
                        "get_operation",
                        "get_artifact",
                    } <= kinds and any(
                        WORKFLOW_TOOL_PATTERN.search(t["name"]) for t in self.definitions
                    )
                    self.status.update(
                        state="connected" if available else "unavailable",
                        message=(
                            "Higgsfield 3D Jutsu 연결됨"
                            if available
                            else "인증은 완료됐지만 필요한 3D Jutsu 도구를 제공하지 않습니다."
                        ),
                        tools=[t["name"] for t in self.definitions],
                        availableTools=[t.name for t in tools],
                    )
                    self.storage.record_event('tools_verified', success=available)
                    self._authorization_url = None
                    self._ready.set()
                    while True:
                        name, args, future = await self._calls.get()
                        if future.cancelled():
                            continue
                        pending_future, pending_name = future, name
                        pending_started = time.time()
                        self._active_call = name
                        self._active_future = future
                        try:
                            if name == "__auth_ping__":
                                await session.send_ping()
                                result = {"ok": True}
                            elif WORKFLOW_TOOL_PATTERN.search(name):
                                # Expire the read inside the MCP owner, so the next
                                # attempt can open a fresh transport instead of queuing
                                # behind a hung read on the old session.
                                async with asyncio.timeout(PRESET_TOOL_TIMEOUT_SECONDS):
                                    response = await session.call_tool(name, arguments=args)
                                result = response.model_dump(mode="json", by_alias=True)
                            else:
                                result = (await session.call_tool(name, arguments=args)).model_dump(
                                    mode="json", by_alias=True
                                )
                            self._authentication_completed()
                            if not future.done():
                                future.set_result(result)
                        except Exception as error:
                            details = classify_failure(error)
                            if details['retryable']:
                                self.status.update(state='disconnected', message='Higgsfield 연결 복구 필요 · 실행된 명령은 재전송하지 않습니다.')
                            if not future.done():
                                future.set_exception(ConnectionFailure(details))
                            if name == "__auth_ping__" or details['retryable']:
                                raise
                        finally:
                            self._active_call = None
                            self._active_future = None
                        pending_future, pending_name, pending_started = None, None, None
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            details = classify_failure(exc)
            connection_failure = ConnectionFailure(details)
            try:
                self.storage.record_event(
                    'connection', success=False, reason=details['category'], started=pending_started or started,
                )
            except Exception as audit_error:
                # Audit failure must not strand start()/authorize() in connecting.
                logging.getLogger(__name__).warning('[previs-auth] 연결 오류 기록 실패 (%s)',type(audit_error).__name__)
            # Never expose exception bodies that may contain OAuth credentials.
            logging.getLogger(__name__).error(
                "Higgsfield Python connection failed (%s) category=%s activeTool=%s "
                "errorType=%s errno=%s httpStatus=%s",
                type(exc).__name__, details['category'],
                pending_name, details.get('errorType'), details.get('errno'), details.get('httpStatus'),
            )
            self.status.update(
                state="disconnected",
                message="Python Higgsfield 연결 실패. SDK 설치와 연결 설정을 확인하고 다시 연결하세요.",
                lastFailure=details,
            )
            self._authorization_url = None
            self._ready.set()
        finally:
            failure = connection_failure or ConnectionFailure({
                'category': 'session_lost', 'retryable': True, 'httpStatus': None,
                'authenticationRequired': False, 'action': 'reconnect',
            })
            if pending_future is not None and not pending_future.done():
                pending_future.set_exception(failure)
            if self.status['state'] == 'connected':
                self.status.update(state='disconnected', message='Higgsfield 연결이 종료되었습니다.')
            while not self._calls.empty():
                _, _, future = self._calls.get_nowait()
                if not future.done():
                    future.set_exception(ConnectionFailure(failure.details))

    async def start(self):
        if self._task is None or self._task.done():
            self._ready.clear()
            self._task = asyncio.create_task(self._run())
        await asyncio.wait_for(self._ready.wait(), 45)

    async def check_connection(self):
        """Backend-owned restoration and idle-session ping; never replay scene mutations."""
        async with self._health_lock:
            await self.start()
            if self.status["state"] != "connected" or self._active_call or not self._calls.empty():
                self.status['connectionCheck'] = {'outcome':'skipped_busy' if self._active_call or not self._calls.empty() else 'not_connected'}
                return self.status
            future = asyncio.get_running_loop().create_future()
            await self._calls.put(("__auth_ping__", {}, future))
            try:
                await asyncio.wait_for(future, 20)
                self.status["checkedAt"] = time.time()
                self.status['connectionCheck'] = {'outcome':'passed', 'checkedAt':self.status['checkedAt']}
            except (TimeoutError, RuntimeError):
                # OAuth may be waiting for interactive consent; keep that flow alive.
                if self.status["state"] == "authorizing":
                    return self.status
                if self._active_call == "__auth_ping__":
                    await self.close()
                self.status.update(
                    state="disconnected", message="Higgsfield 연결을 자동으로 복구하고 있습니다."
                )
                self.status['connectionCheck'] = {'outcome':'failed'}
            return self.status

    def _authentication_completed(self):
        if self.status['state'] == 'authorizing':
            self.status.update(state='connected', message='Higgsfield 재인증 완료 · 기존 연결 작업 계속')
            self._authorization_url = None
            self.storage.record_event('reauthentication_completed', success=True)
            logging.getLogger('uvicorn.error').info('[previs-auth] 재인증 완료 · 현재 도구 호출 결과 재사용')

    async def _wait_connected(self, timeout=300):
        return await wait_connected(self.start, self.status, timeout=timeout)

    async def _wait_call_result(self, future, *, tool_timeout=70, auth_timeout=300):
        return await wait_call_result(future, self.status, tool_timeout=tool_timeout, auth_timeout=auth_timeout)

    async def recover_connection(self):
        async with self._recovery_lock:
            if self.status['state'] == 'connected' and self._task and not self._task.done():
                return
            try:
                await self._wait_connected()
            except Exception:
                self.storage.record_event('reconnect', success=False, reason='connection_not_ready')
                raise
            self.storage.record_event('reconnect', success=True)

    async def authorize(self):
        await self.start()
        if self.status["state"] == "disconnected":
            raise RuntimeError(self.status["message"])
        return self._authorization_url

    async def call(self, name, arguments):
        try:
            await self._wait_connected()
        except TimeoutError:
            raise RuntimeError('Higgsfield 재인증 대기 시간이 초과되었습니다.') from None
        if not any(t["name"] == name for t in self.definitions):
            raise ValueError("허용되지 않은 Higgsfield 도구입니다.")
        future = asyncio.get_running_loop().create_future()
        await self._calls.put((name, arguments, future))
        try:
            return await self._wait_call_result(future)
        except (TimeoutError, asyncio.CancelledError) as error:
            authorizing = self.status['state'] == 'authorizing'
            if PROJECT_CALL_PATTERN.search(name) and self._active_future is future and not authorizing:
                # Only retire the session owning this abandoned call. A queued
                # timeout must never interrupt another caller's in-flight edit.
                self.status.update(
                    state='disconnected', message='Higgsfield 프로젝트 응답을 확인하기 위해 다시 연결합니다.',
                )
                if isinstance(error, TimeoutError):
                    self.status['lastFailure'] = classify_failure(error)
                self._transport_scope.cancel()
                logging.getLogger(__name__).warning(
                    'Higgsfield Python project call abandoned activeTool=%s errorType=%s',
                    name, type(error).__name__,
                )
            raise

    async def close(self):
        if self._task:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
        self.status.update(state='disconnected', message='Higgsfield 연결이 종료되었습니다.')
