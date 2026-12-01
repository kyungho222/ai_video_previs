"""SDK OAuth policy: persistent expiry, worker coordination and safe audit events."""
import asyncio
import json
import time

import httpx

from .connection_state import classify_failure, protect_sdk_logs


def create_provider(*, storage, flow, **kwargs):
    """Keep the SDK OAuth protocol, serialize credentials across local workers."""
    from mcp.client.auth import OAuthClientProvider
    from mcp.shared.auth import OAuthMetadata

    class Provider(OAuthClientProvider):
        async def _initialize(self):
            await super()._initialize()
            # SDK initializes stored tokens without restoring their absolute expiry.
            self.context.token_expiry_time = storage.token_expiry()
            metadata = storage.load('oauth_metadata')
            if metadata:
                self.context.oauth_metadata = OAuthMetadata.model_validate(metadata)

        async def _refresh_token(self):
            self._refresh_started = time.time()
            return await super()._refresh_token()

        async def _handle_refresh_response(self, response):
            if response.status_code >= 500:
                storage.record_event('token_refresh', started=self._refresh_started, success=False, reason='service_unavailable')
                self._refresh_started = None
                response.raise_for_status()
            previous = self.context.current_tokens
            if response.status_code == 200 and previous and previous.refresh_token:
                data = json.loads(await response.aread())
                # OAuth refresh responses may omit a replacement refresh token.
                if isinstance(data, dict) and not data.get('refresh_token'):
                    data['refresh_token'] = previous.refresh_token
                    response = httpx.Response(200, json=data, request=response.request)
            result = await super()._handle_refresh_response(response)
            storage.record_event('token_refresh', started=self._refresh_started, success=result,
                                 reason=None if result else 'authentication_failed')
            self._refresh_started = None
            if not result:
                with storage.connect() as db:
                    db.execute("DELETE FROM credentials WHERE name IN ('tokens','token_timing')")
            return result

        async def _handle_token_response(self, response):
            try:
                await super()._handle_token_response(response)
            except Exception:
                storage.record_event('browser_authorization', started=flow.started, success=False, reason='authentication_failed')
                raise
            storage.record_event('browser_authorization', started=flow.started, success=True)

        async def async_auth_flow(self, request):
            # Reload AFTER acquiring the lock: another worker may have rotated tokens.
            async with storage.exclusive('oauth'):
                started = time.time()
                await self._initialize()
                self._refresh_started = None
                reused = self.context.current_tokens is not None and self.context.is_token_valid()
                delegate = super().async_auth_flow(request)
                try:
                    outgoing = await anext(delegate)
                    while True:
                        response = yield outgoing
                        outgoing = await delegate.asend(response)
                except StopAsyncIteration:
                    if reused and response.status_code < 400 and not getattr(self, '_reuse_reported', False):
                        storage.record_event('token_reuse', started=started, success=True)
                        self._reuse_reported = True
                except BaseException as error:
                    if self._refresh_started is not None:
                        # HTTPX closes auth generators on transport failure rather than
                        # throwing the original exception into them. Do not invent its cause.
                        reason = 'cancelled' if isinstance(error, asyncio.CancelledError) else classify_failure(error)['category']
                        storage.record_event('token_refresh', started=self._refresh_started, success=False, reason=reason)
                    raise
                finally:
                    await delegate.aclose()
                    if self.context.oauth_metadata:
                        storage.save('oauth_metadata', self.context.oauth_metadata.model_dump(mode='json'))

    protect_sdk_logs()
    return Provider(storage=storage, **kwargs)

