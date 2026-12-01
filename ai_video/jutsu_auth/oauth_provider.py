"""Small compatibility wrapper around the installed MCP OAuth implementation."""
import time
import httpx
from mcp.client.auth import OAuthClientProvider
from mcp.shared.auth import OAuthMetadata
from .connection_state import protect_sdk_logs


class PersistentOAuthProvider(OAuthClientProvider):
    async def _initialize(self):
        await super()._initialize()
        self.context.token_expiry_time = self.context.storage.token_expiry()
        metadata = self.context.storage.load('oauth_metadata')
        if metadata:
            self.context.oauth_metadata = OAuthMetadata.model_validate(metadata)
        if self.context.current_tokens:
            self.context.storage.record_event('token_reused', success=True,
                reason='expired_refresh_needed' if not self.context.is_token_valid() else 'loaded')

    async def async_auth_flow(self, request):
        storage = self.context.storage
        async with storage.exclusive('oauth'):
            # Another process may have rotated tokens while this one waited.
            self._initialized = False
            self._refresh_started = None
            generator = super().async_auth_flow(request)
            response = None
            try:
                while True:
                    try:
                        outgoing = await generator.asend(response)
                    except StopAsyncIteration:
                        break
                    response = yield outgoing
            finally:
                await generator.aclose()
                if self._refresh_started is not None:
                    storage.record_event('token_refresh', success=False, reason='unknown', started=self._refresh_started)
                    self._refresh_started = None
                metadata = self.context.oauth_metadata
                if metadata:
                    storage.save('oauth_metadata', metadata.model_dump(mode='json'))

    async def _refresh_token(self):
        self._refresh_started = time.time()
        self._refresh_original = self.context.current_tokens
        return await super()._refresh_token()

    async def _handle_refresh_response(self, response):
        storage = self.context.storage
        started = self._refresh_started
        if response.status_code in (408, 429) or response.status_code >= 500:
            storage.record_event('token_refresh', success=False, reason='service_unavailable', started=started)
            self._refresh_started = None
            response.raise_for_status()
        # Some providers rotate only access tokens. Keep the old refresh token.
        if response.status_code == 200:
            await response.aread()
            try:
                data = response.json()
                if not data.get('refresh_token') and self._refresh_original.refresh_token:
                    data['refresh_token'] = self._refresh_original.refresh_token
                    response = httpx.Response(200, json=data, request=response.request)
            except (ValueError, AttributeError):
                pass
        result = await super()._handle_refresh_response(response)
        storage.record_event('token_refresh', success=result, reason=None if result else 'rejected', started=started)
        self._refresh_started = None
        return result

    async def _handle_token_response(self, response):
        try:
            await super()._handle_token_response(response)
        except Exception:
            self.context.storage.record_event('browser_authorization', success=False, reason='token_exchange_failed')
            raise
        self.context.storage.record_event('browser_authorization', success=True)


def create_provider(*, storage, flow=None, **kwargs):
    protect_sdk_logs()
    return PersistentOAuthProvider(storage=storage, **kwargs)
