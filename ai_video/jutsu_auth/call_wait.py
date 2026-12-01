"""Bounded authentication and response waits; never sends or replays requests."""
import asyncio
import logging

AUTH_WAIT_SECONDS = 300
logger = logging.getLogger('uvicorn.error')


async def wait_connected(client, timeout=AUTH_WAIT_SECONDS):
    try:
        async with asyncio.timeout(timeout):
            while client.status['state'] in ('authorizing', 'connecting'):
                if client._task is not None and client._task.done():
                    raise RuntimeError('Higgsfield 인증 연결 작업이 종료되었습니다. 다시 연결하세요.')
                await asyncio.sleep(.1)
    except TimeoutError:
        logger.warning('[previs-auth] 후속 도구 호출 인증 대기 시간 초과 · 요청 전송 안 함')
        raise RuntimeError('Higgsfield 재인증 대기 시간이 초과되었습니다. 로그인·승인을 완료하세요.') from None
    if client.status['state'] != 'connected':
        raise RuntimeError(client.status['message'])


async def wait_call_result(client, future, *, tool_timeout=70, auth_timeout=AUTH_WAIT_SECONDS):
    # One dispatch only. Pause the local tool deadline during OAuth, while
    # retaining a separate bounded auth deadline and the original future.
    tool_elapsed = auth_elapsed = 0.
    loop = asyncio.get_running_loop()
    try:
        while not future.done():
            authorizing = client.status['state'] == 'authorizing'
            remaining = (auth_timeout - auth_elapsed) if authorizing else (tool_timeout - tool_elapsed)
            if remaining <= 0:
                logger.warning('[previs-auth] %s 시간 초과 · 기존 원격 요청 자동 재전송 안 함',
                               '인증 대기' if authorizing else '도구 응답 대기')
                raise TimeoutError('Higgsfield 인증 또는 도구 응답 대기 시간이 초과되었습니다.')
            started = loop.time()
            await asyncio.wait({future}, timeout=min(.1, remaining))
            elapsed = loop.time() - started
            if authorizing:
                auth_elapsed += elapsed
            else:
                tool_elapsed += elapsed
        return future.result()
    finally:
        if not future.done():
            future.cancel()
