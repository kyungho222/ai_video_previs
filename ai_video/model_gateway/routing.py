"""Resolve server-owned model aliases and send with the matching credential.

Only model identifiers come from callers. Endpoints and keys come from the
packaged mapping or server environment. Providers never borrow OpenAI keys.
"""
import asyncio
from dataclasses import dataclass, field
from functools import lru_cache
import json
import logging
import os
from pathlib import Path
import re
import time
from urllib.parse import urlsplit

from dotenv import dotenv_values
import httpx

from .protocol import chat_payload, chat_usage, response_payload


BASES = {
    'openai': 'https://api.openai.com/v1',
    'deepseek': 'https://api.deepseek.com/v1',
    'xai': 'https://api.x.ai/v1',
    'mistral': 'https://api.mistral.ai/v1',
    'qwen': 'https://dashscope-intl.aliyuncs.com/compatible-mode/v1',
    'alibaba': 'https://dashscope-intl.aliyuncs.com/compatible-mode/v1',
    'moonshot': 'https://api.moonshot.ai/v1',
    'kimi': 'https://api.moonshot.ai/v1',
    'google': 'https://generativelanguage.googleapis.com/v1beta/openai',
    'anthropic': 'https://api.anthropic.com/v1',
}
KEYS = {
    'openai': ('OPENAI_API_KEY',), 'deepseek': ('DEEPSEEK_API_KEY',),
    'xai': ('XAI_API_KEY',), 'mistral': ('MISTRAL_API_KEY',),
    'qwen': ('ALIBABA_API_KEY','DASHSCOPE_API_KEY','QWEN_API_KEY'),
    'alibaba': ('ALIBABA_API_KEY','DASHSCOPE_API_KEY'),
    'moonshot': ('MOONSHOT_API_KEY','KIMI_API_KEY'),
    'kimi': ('MOONSHOT_API_KEY','KIMI_API_KEY'),
    'google': ('GOOGLE_API_KEY','GEMINI_API_KEY'),
    'anthropic': ('ANTHROPIC_API_KEY',), 'local': ('LOCAL_API_KEY',),
}
FALLBACK_MODEL = 'gpt-6-luna'


@dataclass(frozen=True)
class ModelRoute:
    requested: str
    provider: str
    model: str
    base_url: str
    api_key: str = field(repr=False)
    options: dict = field(default_factory=dict, repr=False)


@lru_cache(maxsize=1)
def _catalog():
    path = Path(__file__).with_name('model_mapping.json')
    value = json.loads(path.read_text(encoding='utf-8-sig'))
    return value.get('model_mappings', {}), value.get('disabled_model_mappings', {})


def available_models():
    mappings = _catalog()[0]
    return list(dict.fromkeys([*mappings, *(item['api_model'] for item in mappings.values())]))


def canonical_model(requested):
    """Resolve aliases; missing, disabled or unknown identifiers use the safe default."""
    if not isinstance(requested, str):
        return _fallback_model(requested, 'missing' if requested is None else 'invalid_type')
    requested = requested.strip()
    mappings, disabled = _catalog()
    if requested in disabled:
        return _fallback_model(requested, 'disabled')
    if requested in mappings:
        return mappings[requested]['api_model']
    if any(item.get('api_model') == requested for item in mappings.values()):
        return requested
    return _fallback_model(requested, 'unmatched' if requested else 'missing')


def _fallback_model(requested, reason):
    # Model fields are untrusted: do not echo URLs, credentials, multiline data or objects.
    safe_requested = (requested if isinstance(requested, str)
                      and re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._/-]{0,99}', requested)
                      else '<' + type(requested).__name__ + '>')
    logging.getLogger('uvicorn.error').warning(
        '[model-routing] fallback · 모델 매칭 실패 · requested=%s · selected=%s · reason=%s',
        safe_requested, FALLBACK_MODEL, reason,
    )
    return FALLBACK_MODEL


def model_options(config, *, default=FALLBACK_MODEL):
    """Return unique API model identifiers and public configuration status only."""
    options = {}
    for alias, mapping in _catalog()[0].items():
        value = mapping['api_model']
        if value in options:
            continue
        try:
            resolve_model(alias, config=config)
            configured = True
        except ValueError:
            configured = False
        label = alias if alias == value else alias + ' · ' + value
        options[value] = {'value':value, 'label':label, 'provider':mapping['provider'], 'configured':configured}
    first = canonical_model(default)
    return sorted(options.values(), key=lambda item: (item['value'] != first, item['provider'], item['value']))


def environment_config():
    root = Path(__file__).resolve().parents[2]
    return {**dotenv_values(root / '.env'),
            **dotenv_values(root / 'ai_video/video_higgsfield_jutsu/.env'), **os.environ}


def _model_mapping(model):
    mappings, _ = _catalog()
    return next((item for item in mappings.values() if item.get('api_model') == model), {})


def model_provider(requested):
    return _model_mapping(canonical_model(requested)).get('provider', 'openai')


def resolve_model(requested, *, config=None, openai_key=None, openai_key_override=None):
    original = requested
    requested = canonical_model(requested)
    mapping = _model_mapping(requested)
    provider = mapping.get('provider', 'openai')
    config = environment_config() if config is None else config
    key_provider = mapping.get('api_key_name') or provider
    names = KEYS.get(key_provider)
    if names is None:
        raise ValueError('지원하지 않는 AI 공급사입니다: ' + provider)
    key = next((config.get(name) for name in names if config.get(name)), None)
    if key_provider == 'openai':
        key = openai_key_override if openai_key_override is not None else (key or openai_key)
    if not key and key_provider == 'local':
        key = 'LOCAL_EMPTY'
    if not key:
        raise ValueError('선택한 AI 모델의 API 키를 .env에 설정하세요: ' + ' / '.join(names))
    base = (config.get(provider.upper() + '_API_BASE_URL')
            or (config.get('OPENAI_BASE_URL') if provider == 'openai' else None)
            or mapping.get('api_base') or BASES.get(provider))
    parsed = urlsplit(base or '')
    if parsed.scheme != 'https' or not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ValueError('AI API 주소는 인증정보와 쿼리가 없는 HTTPS 주소여야 합니다.')
    return ModelRoute(original if isinstance(original,str) else '', provider, requested, base.rstrip('/'), str(key), mapping)


async def _post_once(http, openai_key, path, body, *, config=None, route=None, read_timeout=None):
    # Moderation is a separate OpenAI safety service, not a chat-model alias.
    if path != 'responses':
        if path != 'moderations':
            raise ValueError('지원하지 않는 AI 요청 경로입니다.')
        if not openai_key:
            raise ValueError('콘텐츠 안전 검사를 위한 OPENAI_API_KEY가 필요합니다.')
        return await http.post('https://api.openai.com/v1/' + path,
                               headers={'Authorization':'Bearer ' + openai_key}, json=body)
    route = route or resolve_model(body.get('model'), config=config, openai_key=openai_key)
    headers = {'Authorization':'Bearer ' + route.api_key}
    settings = environment_config() if config is None else config
    if route.provider == 'anthropic' and settings.get('ANTHROPIC_WORKSPACE_ID'):
        headers['anthropic-workspace-id'] = settings['ANTHROPIC_WORKSPACE_ID']
    native = route.provider == 'openai'
    payload = {**body,'model':route.model} if native else chat_payload(body,route)
    request_options = {}
    if read_timeout is not None:
        timeout = http.timeout
        request_options['timeout'] = httpx.Timeout(
            connect=timeout.connect, read=read_timeout, write=timeout.write, pool=timeout.pool,
        )
    response = await http.post(route.base_url + ('/responses' if native else '/chat/completions'),
                               headers=headers, json=payload, **request_options)
    if not native:
        clean_headers = {key: value for key, value in response.headers.items()
                         if key.lower() not in ('content-length', 'content-encoding')}
        received = None
        try:
            received = response.json()
            if response.is_success:
                value = response_payload(received)
            elif isinstance(received, dict):
                value = {**received, 'usage': chat_usage(received)}
            else:
                value = None
        except (ValueError, KeyError, TypeError, IndexError, AttributeError):
            value = None
        status = response.status_code
        if value is None and response.is_success:
            status = 502
            value = {'error': {'code': 'INVALID_MODEL_RESPONSE'}, 'usage': chat_usage(received)}
            if isinstance(received, dict) and received.get('id'):
                value['id'] = received['id']
        if value is not None:
            response = httpx.Response(status, headers=clean_headers, request=response.request, json=value)
    response.extensions['model_route'] = {'provider':route.provider,'model':route.model}
    return response


SAFETY_ERRORS = {'content_policy_violation', 'content_filter', 'safety_violation', 'moderation_blocked'}


def _safe_code(value):
    return value if isinstance(value,str) and re.fullmatch(r'[A-Za-z0-9_.-]{1,100}',value) else 'unknown_error'


def _response_failure(response, body):
    try:
        return _response_failure_data(response, body)
    except (TypeError, AttributeError, KeyError, IndexError):
        return 'invalid_model_response', False


def _response_failure_data(response, body):
    try:
        data = response.json()
    except ValueError:
        return 'invalid_json_response', False
    if not isinstance(data,dict):
        return 'invalid_json_response', False
    error = data.get('error') or {}
    if not isinstance(error,dict):
        error = {}
    code = _safe_code(error.get('code') or error.get('type'))
    if not response.is_success or error:
        return code, code in SAFETY_ERRORS
    for item in data.get('output') or []:
        if any(part.get('type') == 'refusal' for part in item.get('content') or []):
            return None, True
    if data.get('status') in ('failed','incomplete','cancelled'):
        reason = (data.get('incomplete_details') or {}).get('reason')
        return 'incomplete_response', reason in SAFETY_ERRORS
    fmt = body.get('text',{}).get('format',{})
    if fmt.get('type') == 'json_schema' and not any(item.get('type') == 'function_call' for item in data.get('output') or []):
        text = data.get('output_text') or ''.join(
            part.get('text','') for item in data.get('output') or []
            for part in item.get('content') or [] if part.get('type') == 'output_text')
        if text:
            try:
                json.loads(text)
            except (ValueError,TypeError):
                return 'invalid_structured_response', False
    return None, False


def _error_diagnostics(response, body):
    """Extract bounded provider diagnostics, never arbitrary response bodies."""
    if response is None:
        return 'unavailable', '-', '-'
    request_id = _safe_code(response.headers.get('x-request-id') or response.headers.get('request-id'))
    if response.status_code == 401:
        return 'API authentication rejected', '-', request_id
    try:
        data = response.json()
    except (ValueError, TypeError):
        return 'non_json_response', '-', request_id
    if not isinstance(data, dict):
        return 'unstructured_response', '-', request_id
    error = data.get('error')
    if not isinstance(error, dict):
        detail = data.get('detail') or error or data.get('message')
        if isinstance(detail, str):
            error = {'message': detail}
        elif isinstance(detail, dict):
            error = detail
    if not isinstance(error, dict):
        status = data.get('status')
        if status in ('incomplete', 'failed', 'cancelled'):
            incomplete = data.get('incomplete_details')
            reason = _safe_code(incomplete.get('reason')) if isinstance(incomplete, dict) else 'unknown_error'
            usage = data.get('usage')
            output = usage.get('output_tokens') if isinstance(usage, dict) else None
            limit = body.get('max_output_tokens')
            count = (f' · 출력 토큰 {output}/{limit}'
                     if type(output) is int and type(limit) is int else '')
            return f'응답 상태={status} · 사유={reason}{count}', '-', request_id
        return 'no_structured_error', '-', request_id
    param = _safe_code(error.get('param'))
    message = error.get('message')
    if not isinstance(message, str):
        return 'no_error_message', param, request_id
    # Provider messages may echo user input, URLs, or credentials. Exclude
    # quoted values and any complete input strings before recording a summary.
    message = re.sub(r'(?i)bearer\s+[^\s,;]+', 'Bearer [redacted]', message)
    message = re.sub(r'(?i)\b(?:sk|api[_-]?key)[-_][a-z0-9_-]{6,}', '[redacted]', message)
    message = re.sub(r'https?://\S+', '[url]', message)
    message = re.sub(r'([\"\']).*?\1', '[quoted]', message)
    def redact_input(value):
        nonlocal message
        if isinstance(value, str) and len(value) >= 8:
            message = message.replace(value, '[input]')
        elif isinstance(value, list):
            for item in value:
                redact_input(item)
        elif isinstance(value, dict):
            for item in value.values():
                redact_input(item)
    redact_input(body.get('input'))
    message = ' '.join(message.split())[:500]
    return message or 'empty_error_message', param, request_id


def _log_failure(body, route, status, code, *, fallback_model=None, response=None,
                 level=logging.WARNING, elapsed=None, read_timeout=None):
    stage = _safe_code(body.get('text',{}).get('format',{}).get('name') or 'responses')
    detail, param, request_id = _error_diagnostics(response, body)
    if code == 'ReadTimeout' and elapsed is not None:
        read_limit = f'{read_timeout}초' if read_timeout is not None else '미설정'
        detail = (f'호출 경과 {elapsed:.2f}초 · 읽기 제한 {read_limit}'
                  f" · 출력 토큰 상한 {body.get('max_output_tokens', '-')}")
    logging.getLogger('uvicorn.error').log(
        level,
        '[model-routing] %s · 호출 실패 · stage=%s · provider=%s · model=%s · HTTP=%s · code=%s · param=%s · provider_request_id=%s · detail=%s · selected=%s',
        'fallback' if fallback_model else 'call_failed', stage,
        route.provider if route else 'unresolved', route.model if route else canonical_model(body.get('model')),
        status, code, param, request_id, detail, fallback_model or 'none',
    )


async def routed_post(http, openai_key, path, body, *, config=None, allow_fallback=True,
                      openai_key_resolver=None, on_attempt=None, failure_log_level=logging.WARNING,
                      gemma_fallback_read_timeout=None, fallback_model=FALLBACK_MODEL,
                      retry_primary_read_timeout=True, gemma_attempt_timeout=None, fallback_attempt_timeout=None):
    """Retry the selected model once, with optional early fallback on a Gemma read timeout."""

    async def post_attempt(payload, *, route=None, read_timeout=None, attempt_timeout=None):
        if attempt_timeout is not None:
            read_timeout = min(attempt_timeout, read_timeout or attempt_timeout)
        read_options = {} if read_timeout is None else {'read_timeout': read_timeout}

        async def send():
            try:
                async with asyncio.timeout(attempt_timeout):
                    return await _post_once(http, openai_key, path, payload, config=config, route=route, **read_options)
            except TimeoutError as error:
                if attempt_timeout is None:
                    raise
                raise httpx.ReadTimeout(f'Model attempt exceeded {attempt_timeout:g}s') from error

        if on_attempt is None:
            return await send()
        started = time.monotonic()
        provider = route.provider if route else 'openai'
        model = route.model if route else payload.get('model')
        try:
            response = await send()
        except (httpx.TransportError, asyncio.CancelledError) as error:
            on_attempt(provider, model, None, type(error).__name__, round((time.monotonic() - started) * 1000))
            raise
        failure, _ = _response_failure(response, payload)
        on_attempt(provider, model, response, failure, round((time.monotonic() - started) * 1000))
        return response

    if path != 'responses':
        if path == 'moderations' and openai_key_resolver is not None:
            openai_key = await openai_key_resolver(openai_key)
        max_attempts = 3
        for attempt in range(1, max_attempts + 1):
            try:
                response = await post_attempt(body)
            except httpx.TransportError as error:
                if path != 'moderations' or attempt == max_attempts:
                    raise
                retry_reason = type(error).__name__
            else:
                if (path != 'moderations' or attempt == max_attempts
                        or response.status_code not in (408, 502, 503, 504)
                        or 'retry-after' in response.headers):
                    break
                retry_reason = str(response.status_code)
            logging.getLogger('uvicorn.error').warning(
                '[model-routing] 재시도 · stage=moderations · provider=openai · reason=%s · attempt=%d/%d',
                retry_reason, attempt + 1, max_attempts,
            )
            await asyncio.sleep(0.5)
        if not response.is_success:
            code, _ = _response_failure(response, body)
            logging.getLogger('uvicorn.error').warning(
                '[model-routing] call_failed · stage=%s · provider=openai · model=%s · HTTP=%s · code=%s · fallback=not_applicable',
                path, _safe_code(body.get('model')), response.status_code, code,
            )
        return response
    route = None
    response = None
    error = None
    code = None
    safety = False
    async def account_key(model):
        if openai_key_resolver is None:
            return None
        mapping = _model_mapping(canonical_model(model))
        if mapping.get('provider', 'openai') == 'openai' and mapping.get('api_key_name', 'openai') == 'openai':
            return await openai_key_resolver(openai_key)
        return None

    fallback_model = canonical_model(fallback_model)
    fallback_mapping = _model_mapping(fallback_model)
    fallback_provider = fallback_mapping.get('provider', 'openai')
    fallback_key_provider = fallback_mapping.get('api_key_name') or fallback_provider
    key_override = await account_key(body.get('model'))
    client_read_timeout = getattr(getattr(http, 'timeout', None), 'read', None)
    for attempt in range(2):
        attempt_started = time.monotonic()
        response = None
        error = None
        safety = False
        read_timeout = None
        try:
            route = resolve_model(body.get('model'), config=config, openai_key=openai_key,
                                  openai_key_override=key_override)
            if allow_fallback and route.provider == 'gemma' and gemma_fallback_read_timeout is not None:
                read_timeout = gemma_fallback_read_timeout
                if client_read_timeout is not None:
                    read_timeout = min(read_timeout, client_read_timeout)
            primary_timeout = gemma_attempt_timeout if route.provider == 'gemma' else None
            if primary_timeout is not None:
                read_timeout = min(primary_timeout, read_timeout or primary_timeout)
            response = await post_attempt(body, route=route, read_timeout=read_timeout, attempt_timeout=primary_timeout)
            code, safety = _response_failure(response, body)
            if code is None:
                return response
            if (response.status_code == 401 and route.provider == 'openai'
                    and (route.options.get('api_key_name') or route.provider) == 'openai'):
                # Retry only through a fallback with a separate credential.
                allow_fallback = allow_fallback and fallback_key_provider != 'openai'
                break
        except (httpx.TransportError, ValueError) as caught:
            error = caught
            code = type(caught).__name__
        selected_model = route.model if route else canonical_model(body.get('model'))
        timed_gemma_retry = bool(retry_primary_read_timeout and gemma_attempt_timeout is not None and route and route.provider == 'gemma'
                                 and isinstance(error, httpx.ReadTimeout))
        if attempt or selected_model == fallback_model or safety:
            break
        if not timed_gemma_retry and (not allow_fallback or (
                not retry_primary_read_timeout and read_timeout is not None and isinstance(error, httpx.ReadTimeout))):
            break
        if timed_gemma_retry:
            logging.getLogger('uvicorn.error').info(
                '[model-routing] Gemma 읽기 시간 초과 · 같은 모델로 1회 재시도 · model=%s · 제한 %g초',
                selected_model, gemma_attempt_timeout,
            )
        _log_failure(body, route, response.status_code if response is not None else '-',
                     code, response=response, level=logging.DEBUG,
                     elapsed=time.monotonic() - attempt_started,
                 read_timeout=client_read_timeout if read_timeout is None else read_timeout)
    selected_model = route.model if route else canonical_model(body.get('model'))
    fallback = allow_fallback and selected_model != fallback_model and not safety
    _log_failure(body, route, response.status_code if response is not None else '-', code,
                 fallback_model=fallback_model if fallback else None, response=response,
                 level=logging.INFO if fallback else failure_log_level,
                 elapsed=time.monotonic() - attempt_started,
                 read_timeout=client_read_timeout if read_timeout is None else read_timeout)
    if not fallback:
        if error:
            raise error
        return response
    fallback_body = {**body, 'model':fallback_model}
    if fallback_provider == 'openai':
        fallback_body['max_output_tokens'] = max(4096, body.get('max_output_tokens') or 0)
    fallback_key = key_override if fallback_key_provider == 'openai' else None
    if fallback_key is None:
        fallback_key = await account_key(fallback_model)
    try:
        fallback_route = resolve_model(fallback_model, config=config, openai_key=openai_key,
                                       openai_key_override=fallback_key)
    except ValueError as error:
        raise RuntimeError(f'대체 모델 {fallback_model}의 연결 설정을 확인하세요.') from error
    fallback_started = time.monotonic()
    fallback_read_timeout = (min(fallback_attempt_timeout, client_read_timeout or fallback_attempt_timeout)
                             if fallback_attempt_timeout is not None else None)
    try:
        result = await post_attempt(fallback_body, route=fallback_route, read_timeout=fallback_read_timeout,
                                    attempt_timeout=fallback_attempt_timeout)
    except httpx.TransportError as error:
        # Preserve the selected fallback even when no HTTP response is available.
        error.model_fallback = {'provider':fallback_route.provider, 'model':fallback_route.model}
        _log_failure(fallback_body, fallback_route, '-', type(error).__name__, level=failure_log_level,
                     elapsed=time.monotonic() - fallback_started, read_timeout=fallback_read_timeout or client_read_timeout)
        raise
    result.extensions['model_fallback'] = {'from':selected_model, 'to':fallback_model, 'reason':code}
    fallback_code, _ = _response_failure(result, fallback_body)
    if fallback_code:
        _log_failure(fallback_body, fallback_route, result.status_code, fallback_code, response=result, level=failure_log_level)
    return result
