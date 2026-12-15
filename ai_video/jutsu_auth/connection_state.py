"""Safe structural failure categories; never include remote exception bodies."""
import logging
import httpx


class ConnectionFailure(RuntimeError):
    def __init__(self, details):
        self.details = dict(details)
        super().__init__('Higgsfield 연결 오류 · ' + self.details.get('category', 'unknown'))


def classify_failure(error):
    pending = [error]
    seen = set()
    category, retryable, status = 'unknown', False, None
    error_type, errno, rpc_code = None, None, None
    while pending:
        item = pending.pop(0)
        if id(item) in seen:
            continue
        seen.add(id(item))
        if isinstance(item, ConnectionFailure):
            return item.details
        if isinstance(item, BaseExceptionGroup):
            pending.extend(item.exceptions)
        elif isinstance(item, httpx.HTTPStatusError):
            error_type = type(item).__name__
            status = item.response.status_code
            category = {401:'authentication_required', 403:'permission_denied',
                        404:'session_lost'}.get(status, 'service_unavailable' if status >= 500 else 'http_error')
            retryable = status in (401, 404, 408, 429) or status >= 500
            break
        elif isinstance(item, (httpx.TransportError, ConnectionError, TimeoutError)):
            if category != 'network_error':
                error_type = type(item).__name__
            category, retryable = 'network_error', True
        elif getattr(item, 'error', None) is not None:
            from mcp.types import CONNECTION_CLOSED
            data = item.error
            code = getattr(data, 'code', None)
            if type(code) is int:
                rpc_code = code
            if code == CONNECTION_CLOSED or (code == 32600 and getattr(data, 'message', None) == 'Session terminated'):
                category, retryable = 'session_lost', True
                error_type = type(item).__name__
        if isinstance(item, OSError) and isinstance(item.errno, int) and errno is None:
            errno = item.errno
        if item.__cause__:
            pending.append(item.__cause__)
    return {'category':category, 'retryable':retryable, 'httpStatus':status,
            'authenticationRequired':category == 'authentication_required',
            'action':'reconnect' if retryable else 'inspect',
            'errorType':error_type or type(error).__name__, 'errno':errno,
            **({'rpcCode': rpc_code} if rpc_code is not None else {})}


class _SDKLogFilter(logging.Filter):
    def filter(self, record):
        # The SDK logs ValidationError and token endpoint bodies with exc_info.
        record.msg, record.args = '[previs-auth] SDK event level=%s', (record.levelname,)
        record.exc_info = record.exc_text = record.stack_info = None
        return True


def protect_sdk_logs():
    logger = logging.getLogger('mcp.client.auth.oauth2')
    if not any(isinstance(f, _SDKLogFilter) for f in logger.filters):
        logger.addFilter(_SDKLogFilter())
