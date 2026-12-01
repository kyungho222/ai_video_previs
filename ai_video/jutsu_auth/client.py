"""Single owner of the MCP session, tool discovery and queued tool dispatch."""
import asyncio
import contextlib
import logging
import re
import time

from .call_wait import AUTH_WAIT_SECONDS, wait_connected, wait_call_result
from .connection_state import ConnectionState, ConnectionFailure, classify_failure
from .oauth_flow import OAuthFlow
from .oauth_provider import create_provider
from .storage import OAuthStorage

ENDPOINT = "https://mcp.higgsfield.ai/mcp"
logger = logging.getLogger('uvicorn.error')
TOOL_DISCOVERY_TIMEOUT_SECONDS = 180
TOOL_PATTERN = re.compile(
    r"(?:^|_)scene_builder_3d_(create_project|list_projects|get_project|query_python|"
    r"run_python|get_operation|get_artifact|get_blend|get_glb|search_assets|import_asset|show_scene)$"
)
WORKFLOW_TOOL_PATTERN = re.compile(r"(?:^|_)get_preset_instructions$")


class JutsuPythonClient:
    def __init__(self, storage_path, redirect_url):
        self.storage = OAuthStorage(storage_path)
        self.redirect_url = redirect_url
        self.definitions = []
        self._connection = ConnectionState(ENDPOINT)
        self.status = self._connection.status
        self._oauth = OAuthFlow(self.storage, self._set_status)
        self._task = None
        self._ready = asyncio.Event()
        self._calls = asyncio.Queue()
        self._active_call = None
        self._health_lock = asyncio.Lock()
        self._recovery_lock = asyncio.Lock()

    @property
    def _authorization_url(self):
        return self._oauth.authorization_url

    @_authorization_url.setter
    def _authorization_url(self, value):
        self._oauth.authorization_url = value

    def _set_status(self, **values):
        self._connection.update(**values)

    def _authentication_completed(self):
        self._connection.authentication_completed(self._authorization_url)

    async def _wait_connected(self, timeout=AUTH_WAIT_SECONDS):
        await wait_connected(self, timeout=timeout)

    async def _wait_call_result(self, future, *, tool_timeout=70, auth_timeout=AUTH_WAIT_SECONDS):
        return await wait_call_result(self, future, tool_timeout=tool_timeout, auth_timeout=auth_timeout)

    async def _redirect(self, url):
        await self._oauth.redirect(url)
        self._ready.set()

    async def _callback(self):
        return await self._oauth.callback()

    async def _run(self):
        started = time.time()
        try:
            from mcp import ClientSession
            from mcp.client.streamable_http import streamablehttp_client
            from mcp.shared.auth import OAuthClientMetadata
            from pydantic import AnyUrl

            provider = create_provider(
                flow=self._oauth,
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
            async with streamablehttp_client(ENDPOINT, auth=provider) as (read, write, _):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    self._authorization_url = None
                    self._set_status(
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
                        self._set_status(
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
                    self._set_status(
                        state="connected" if available else "unavailable",
                        message=(
                            "Higgsfield 3D Jutsu 연결됨"
                            if available
                            else "인증은 완료됐지만 필요한 3D Jutsu 도구를 제공하지 않습니다."
                        ),
                        tools=[t["name"] for t in self.definitions],
                        availableTools=[t.name for t in tools],
                    )
                    self._authorization_url = None
                    self._ready.set()
                    self.status.pop('lastFailure', None)
                    self.storage.record_event('connection', started=started, success=available,
                                              reason=None if available else 'not_ready')
                    while True:
                        name, args, future = await self._calls.get()
                        if future.cancelled():
                            continue
                        self._active_call = name
                        try:
                            if name == "__auth_ping__":
                                await session.send_ping()
                                result = {"ok": True}
                            else:
                                result = (await session.call_tool(name, arguments=args)).model_dump(
                                    mode="json", by_alias=True
                                )
                            self._authentication_completed()
                            if not future.done():
                                future.set_result(result)
                        except Exception as error:
                            failure = classify_failure(error)
                            if name == '__auth_ping__' or failure['category'] != 'unknown':
                                self.status['lastFailure'] = failure
                            self.storage.record_event('tool_failure', success=False, reason=failure['category'])
                            logger.warning('[previs-auth] MCP 도구 호출 실패 · 도구 %s · 오류 %s', name, type(error).__name__)
                            if self.status['state'] == 'authorizing' and self._authorization_url is None:
                                self._set_status(state='disconnected', message='Higgsfield 재인증 후 도구 호출을 완료하지 못했습니다. 연결을 다시 확인합니다.')
                            if not future.done():
                                future.set_exception(ConnectionFailure(failure))
                            if name == "__auth_ping__" or failure['category'] != 'unknown':
                                raise
                        finally:
                            self._active_call = None
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            failure = classify_failure(exc)
            self.status['lastFailure'] = failure
            self.storage.record_event('connection', started=started, success=False, reason=failure['category'])
            # Never expose exception bodies that may contain OAuth credentials.
            logger.error(
                "[previs-auth] Higgsfield 연결 실패 · 오류 %s", type(exc).__name__
            )
            self._set_status(
                state="disconnected",
                message=("Higgsfield 로그인·승인이 필요합니다. 연결 버튼에서 인증을 완료하세요."
                         if failure['authenticationRequired'] else
                         "Higgsfield 연결이 끊겼습니다. 기존 작업을 유지하고 연결을 다시 확인합니다."),
            )
            self._authorization_url = None
            self._ready.set()
        finally:
            while not self._calls.empty():
                _, _, future = self._calls.get_nowait()
                if not future.done():
                    future.set_exception(
                        RuntimeError("Higgsfield 연결이 종료되었습니다. 다시 연결하세요.")
                    )

    async def start(self):
        if self._task is None or self._task.done():
            self._ready.clear()
            self._task = asyncio.create_task(self._run())
        await asyncio.wait_for(self._ready.wait(), 45)

    async def check_connection(self):
        """Backend-owned restoration and idle-session ping; never replay scene mutations."""
        async with self._health_lock:
            started = time.time()
            await self.start()
            if self.status["state"] != "connected" or self._active_call or not self._calls.empty():
                self.status['connectionCheck'] = {'outcome':'skipped_busy' if self._active_call or not self._calls.empty() else 'not_ready',
                                                  'attemptedAt':started}
                return self.status
            future = asyncio.get_running_loop().create_future()
            await self._calls.put(("__auth_ping__", {}, future))
            try:
                await asyncio.wait_for(future, 20)
                self.status["checkedAt"] = time.time()
                self.status['connectionCheck'] = {'outcome':'passed', 'checkedAt':self.status['checkedAt']}
                self.status.pop('lastFailure', None)
                self.storage.record_event('connection_check', started=started, success=True)
            except (TimeoutError, RuntimeError):
                self.status['connectionCheck'] = {'outcome':'failed', 'attemptedAt':started,
                                                  'completedAt':time.time()}
                self.storage.record_event('connection_check', started=started, success=False,
                                          reason=(self.status.get('lastFailure') or {}).get('category', 'timeout'))
                # OAuth may be waiting for interactive consent; keep that flow alive.
                if self.status["state"] == "authorizing":
                    return self.status
                if self._active_call == "__auth_ping__":
                    await self.close()
                self._set_status(
                    state="disconnected", message="Higgsfield 연결을 자동으로 복구하고 있습니다."
                )
            return self.status

    async def authorize(self):
        await self.start()
        if self.status["state"] == "disconnected":
            raise RuntimeError(self.status["message"])
        return self._authorization_url

    async def recover_connection(self, timeout=AUTH_WAIT_SECONDS):
        """Restore transport/auth only; never dispatch or recreate scene work."""
        async with self._recovery_lock:
            try:
                async with asyncio.timeout(timeout):
                    while True:
                        failure = self.status.get('lastFailure') or {}
                        if failure and not failure.get('retryable') and not failure.get('authenticationRequired'):
                            raise ConnectionFailure(failure)
                        # Let the failed owner leave all its transport contexts first.
                        if failure and self._task is not None and not self._task.done() and self.status['state'] != 'authorizing':
                            await asyncio.sleep(.1)
                            continue
                        await self.check_connection()
                        if self.status['state'] == 'connected':
                            return
                        await asyncio.sleep(.5)
            except TimeoutError:
                raise ConnectionFailure({'category':'timeout','retryable':True,
                    'authenticationRequired':self.status['state'] == 'authorizing',
                    'action':'login' if self.status['state'] == 'authorizing' else 'retry_connection'}) from None

    async def call(self, name, arguments):
        await self.start()
        await self._wait_connected()
        if not any(t["name"] == name for t in self.definitions):
            raise ValueError("허용되지 않은 Higgsfield 도구입니다.")
        future = asyncio.get_running_loop().create_future()
        await self._calls.put((name, arguments, future))
        return await self._wait_call_result(future)

    async def close(self):
        if self._task:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
        self._set_status(state='disconnected', message='Higgsfield 연결이 종료되었습니다. 기존 작업은 유지됩니다.')
