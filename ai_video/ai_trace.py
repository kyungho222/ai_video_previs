"""Job-local JSON diagnostics at the provider HTTP boundary; never retries."""
from contextvars import ContextVar
from datetime import datetime, timezone
import logging
import re
import time
from urllib.parse import urlsplit
from uuid import uuid4
from ai_video.json_integrity import load_model_json, ModelJSONIntegrityError, sanitize_json_text

AI_TRACE_SINK = ContextVar('ai_exchange_sink', default=None)
logger = logging.getLogger('uvicorn.error')


def sanitize_trace(value):
    if isinstance(value, dict):
        return {key: (sanitize_json_text(item, sanitize_scalar=sanitize_trace,
                      redact_key=lambda name: re.search(r'authorization|api[_-]?key|secret|password|access_token|refresh_token|headers|b64_json|base64|bytes', name, re.I))
                      if key == 'rawResponseText' and isinstance(item, str)
                      else '[redacted]' if re.search(r'authorization|api[_-]?key|secret|password|access_token|refresh_token|headers', key, re.I)
                      else '[binary omitted]' if key in ('b64_json', 'base64', 'bytes')
                      else sanitize_trace(item)) for key, item in value.items()}
    if isinstance(value, list):
        return [sanitize_trace(item) for item in value]
    if isinstance(value, str):
        value = re.sub(r'data:[^\s"<>]+', '[binary omitted]', value)
        value = re.sub(r'(?i)bearer\s+[^\s"\x27]+', 'Bearer [redacted]', value)
        return re.sub(r'https?://[^\s"<>]+\?[^\s"<>]+', '[signed URL hidden]', value)
    return value


def merge_exchanges(*groups):
    rows = {}
    for group in groups:
        for row in group or []:
            if isinstance(row, dict) and row.get('id'):
                if rows.get(row['id'], {}).get('status') in ('completed', 'failed') and row.get('status') == 'running':
                    continue
                rows[row['id']] = row
    return list(rows.values())


def record_result(stage, request, response, *, model=None, endpoint=None):
    """Capture a terminal asynchronous model result, without logging each poll."""
    sink = AI_TRACE_SINK.get()
    if sink is not None:
        try:
            sink(sanitize_trace({'id': str(uuid4()), 'stage': stage, 'model': model,
                                 'endpoint': endpoint, 'request': request, 'response': response,
                                 'status': 'failed' if response.get('output', {}).get('task_status') in ('FAILED', 'CANCELED') else 'completed',
                                 'createdAt': datetime.now(timezone.utc).isoformat()}))
        except Exception as error:
            logger.warning('[ai-trace] 결과 기록 실패 · %s', type(error).__name__)


async def traced_post(http, url, *, trace_stage=None, trace_sender=None, trace_metadata=None, **kwargs):
    sink = AI_TRACE_SINK.get()
    if sink is None:
        return await trace_sender(http, url, **kwargs) if trace_sender else await http.post(url, **kwargs)
    body = kwargs.get('json') or {}
    path = urlsplit(str(url)).path
    stage = trace_stage or ('공간 가이드 이미지 생성' if '/images/' in path else
                            '최종 영상 생성' if 'video' in path else 'AI 요청')
    row = {'id': str(uuid4()), 'stage': stage, 'endpoint': str(url),
           'model': body.get('model'), 'request': body, 'response': None,
           'status': 'running', 'createdAt': datetime.now(timezone.utc).isoformat()}
    if trace_metadata:
        row['outputContract'] = trace_metadata

    def publish():
        try:
            sink(sanitize_trace(row))
        except Exception as error:
            logger.warning('[ai-trace] 요청·반환 기록 실패 · %s', type(error).__name__)

    started = time.monotonic()
    publish()
    try:
        response = await trace_sender(http, url, **kwargs) if trace_sender else await http.post(url, **kwargs)
        row['httpStatus'] = response.status_code
        # Keep the wire representation before any dictionary parser can erase
        # duplicate keys. The same redaction rules apply to raw and parsed views.
        row['rawResponseText'] = response.text
        try:
            row['responseIntegrity'] = {}
            row['response'] = load_model_json(response.text, audit=row['responseIntegrity'])
        except ModelJSONIntegrityError:
            row['response'] = {'format': 'ambiguous_json', 'text': response.text}
        except ValueError:
            row['response'] = {'format': 'non_json', 'text': response.text}
        row['status'] = 'completed' if response.is_success else 'failed'
        parsed = row.get('response')
        diagnostics = parsed.get('generation_diagnostics', {}) if isinstance(parsed, dict) else {}
        if diagnostics.get('abortReason') or diagnostics.get('finishReason') == 'length':
            row['status'] = 'failed'
        return response
    except BaseException as error:
        row['status'] = 'failed'
        row['error'] = {'type': type(error).__name__}
        raise
    finally:
        row['latencyMs'] = round((time.monotonic() - started) * 1000)
        publish()
