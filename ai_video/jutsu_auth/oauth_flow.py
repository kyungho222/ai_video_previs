"""OAuth approval and callback consumption, independent of MCP transport."""
import asyncio
import logging
import time
from urllib.parse import parse_qs, urlparse

logger = logging.getLogger('uvicorn.error')


class OAuthFlow:
    def __init__(self, storage, set_status):
        self.storage = storage
        self._set_status = set_status
        self.authorization_url = None
        self.started = None

    async def redirect(self, url):
        state = parse_qs(urlparse(url).query).get("state", [None])[0]
        self.storage.begin(state)
        self.authorization_url = url
        self.started = time.time()
        self._set_status(
            state="authorizing", message="Higgsfield 로그인 완료를 기다리고 있습니다."
        )

    async def callback(self):
        state = parse_qs(urlparse(self.authorization_url).query)["state"][0]
        try:
            async with asyncio.timeout(300):
                while True:
                    answer = self.storage.take(state)
                    if answer:
                        self._set_status(state='authorizing', message='인증 코드 확인 완료. Higgsfield 토큰 교환을 진행합니다.')
                        return answer
                    await asyncio.sleep(0.2)
        except TimeoutError:
            self.storage.record_event('browser_authorization', started=self.started, success=False, reason='timeout')
            logger.warning('[previs-auth] 인증 콜백 대기 시간 초과')
            raise
        finally:
            self.authorization_url = None
