"""OAuth redirect and callback coordination, independent of MCP transport."""
import asyncio
from urllib.parse import parse_qs, urlparse


class OAuthFlow:
    def __init__(self, storage, update_status, on_ready=None):
        self.storage = storage
        self.update_status = update_status
        self.on_ready = on_ready
        self.authorization_url = None

    async def redirect(self, url):
        state = parse_qs(urlparse(url).query).get('state', [None])[0]
        self.storage.begin(state)
        self.authorization_url = url
        self.update_status(state='authorizing', message='Higgsfield 로그인 완료를 기다리고 있습니다.')
        if self.on_ready is not None:
            self.on_ready()

    async def callback(self):
        state = parse_qs(urlparse(self.authorization_url).query)['state'][0]
        try:
            async with asyncio.timeout(300):
                while True:
                    answer = self.storage.take(state)
                    if answer:
                        self.update_status(message='Higgsfield 인증 코드 확인 · 토큰 교환 대기')
                        return answer
                    await asyncio.sleep(.2)
        finally:
            self.authorization_url = None
