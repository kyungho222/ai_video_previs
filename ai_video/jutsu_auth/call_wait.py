"""Connection and in-flight wait budgets; never dispatch or repeat commands."""
import asyncio
import time


async def wait_connected(start, status, *, timeout=300):
    try:
        async with asyncio.timeout(timeout):
            await start()
            while status['state'] != 'connected':
                if status['state'] == 'unavailable':
                    raise RuntimeError(status['message'])
                await asyncio.sleep(.05)
                if status['state'] == 'disconnected':
                    await start()
    except TimeoutError:
        raise RuntimeError('Higgsfield 재인증 대기 시간이 초과되었습니다.') from None


async def wait_call_result(future, status, *, tool_timeout=70, auth_timeout=300):
    remaining, auth_remaining = tool_timeout, auth_timeout
    try:
        while not future.done():
            auth = status['state'] == 'authorizing'
            budget = auth_remaining if auth else remaining
            if budget <= 0:
                raise TimeoutError('Higgsfield 재인증 대기 시간 초과' if auth
                                   else 'Higgsfield 도구 응답 대기 시간 초과')
            started = time.monotonic()
            await asyncio.wait([future], timeout=min(.05, budget))
            elapsed = time.monotonic() - started
            if auth:
                auth_remaining -= elapsed
            else:
                remaining -= elapsed
        return future.result()
    except BaseException:
        future.cancel()
        raise
