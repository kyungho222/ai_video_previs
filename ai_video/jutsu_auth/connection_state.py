"""Connection status and immediate transition diagnostics."""
import logging
import time

import httpx

logger = logging.getLogger('uvicorn.error')


class ConnectionFailure(RuntimeError):
    """Safe machine-readable failure; the uncertain remote request is never replayed."""
    def __init__(self, failure):
        self.failure = dict(failure)
        super().__init__('Higgsfield 연결 오류 · ' + self.failure['category'] + ' · 기존 원격 작업 상태를 확인하세요.')


def classify_failure(error):
    """Use exception types/status codes; never copy remote bodies into diagnostics."""
    if isinstance(error, ConnectionFailure):
        return error.failure
    children = getattr(error, 'exceptions', ())
    if children:
        results = [classify_failure(child) for child in children]
        return next((r for r in results if r['category'] != 'unknown'), results[0])
    status = getattr(getattr(error, 'response', None), 'status_code', None)
    rpc = getattr(error, 'error', None)
    # This is the installed MCP transport's explicit 404 -> JSON-RPC mapping.
    if getattr(rpc, 'code', None) == 32600 and getattr(rpc, 'message', None) == 'Session terminated':
        status = 404
    elif getattr(rpc, 'code', None) == -32000 and getattr(rpc, 'message', None) == 'Connection closed':
        status = 404
    elif getattr(rpc, 'code', None) == 408:
        error = TimeoutError()
    if status == 401:
        category, retryable, action = 'authentication_required', False, 'login'
    elif status == 403:
        category, retryable, action = 'permission_denied', False, 'check_permissions'
    elif status in (404, 410):
        category, retryable, action = 'session_lost', True, 'reconnect'
    elif status is not None and status >= 500:
        category, retryable, action = 'service_unavailable', True, 'retry_connection'
    elif isinstance(error, (TimeoutError, httpx.TimeoutException)):
        category, retryable, action = 'timeout', True, 'retry_connection'
    elif isinstance(error, (httpx.TransportError, ConnectionError, EOFError)) or type(error).__name__ in ('ClosedResourceError', 'BrokenResourceError', 'EndOfStream'):
        category, retryable, action = 'network_error', True, 'retry_connection'
    elif type(error).__name__ in ('OAuthTokenError', 'OAuthRegistrationError'):
        category, retryable, action = 'authentication_failed', False, 'login'
    else:
        category, retryable, action = 'unknown', False, 'inspect_connection'
    return {'category':category, 'retryable':retryable, 'action':action,
            'authenticationRequired':category in ('authentication_required','authentication_failed'),
            'occurredAt':time.time()}


class AuthenticationDiagnosticFilter(logging.Filter):
    """SDK exception/validation output may include tokens; emit safe identifiers only."""
    def filter(self, record):
        record.msg = '[previs-auth-sdk] diagnostic level=%s'
        record.args = (record.levelname,)
        record.exc_info = None
        record.exc_text = None
        record.stack_info = None
        return True


def protect_sdk_logs():
    for name in ('mcp.client.auth', 'mcp.client.auth.oauth2', 'mcp.client.auth.utils'):
        target = logging.getLogger(name)
        if not any(isinstance(f, AuthenticationDiagnosticFilter) for f in target.filters):
            target.addFilter(AuthenticationDiagnosticFilter())


class ConnectionState:
    def __init__(self, endpoint):
        self.status = {
            'state': 'disconnected',
            'message': 'Higgsfield 인증이 필요합니다.',
            'endpoint': endpoint,
            'tools': [],
        }

    def update(self, **values):
        previous = (self.status['state'], self.status['message'])
        self.status.update(**values)
        if previous != (self.status['state'], self.status['message']):
            logger.info('[previs-auth] state=%s %s', self.status['state'], self.status['message'])

    def authentication_completed(self, authorization_url):
        if self.status['state'] == 'authorizing' and authorization_url is None:
            self.status.pop('lastFailure', None)
            self.status.pop('browserApprovalFailed', None)
            self.update(state='connected', message='Higgsfield 재인증 완료 · 기존 연결을 계속 사용합니다.')
