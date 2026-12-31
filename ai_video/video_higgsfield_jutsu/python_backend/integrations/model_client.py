"""OpenAI request retry, error normalization and usage recording."""

import asyncio
import logging
import re
import time
import math
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime

import httpx
from ai_video.model_gateway import resolve_model, routed_post
from ai_video.model_gateway.routing import FALLBACK_MODEL, model_provider
from ..usage.ai_usage import model_attempt_meter
from ..policy.prompt_filter import guard_model_request
from ..policy.work_settings import shortform_text_model
from .openai_accounts import openai_accounts, openai_routing_options


def shortform_text_available(api_key=None):
    model = shortform_text_model()
    try:
        resolve_model(model, openai_key=api_key)
    except ValueError:
        return openai_accounts.has_account and model_provider(model) == 'openai'
    return True


class MappingRequestInterrupted(RuntimeError):
    def __init__(self, message, retry_delay):
        super().__init__(message)
        self.retry_delay = retry_delay


async def request_openai(http, api_key, path, body, emit, *, stage_label=None, sleep=asyncio.sleep,
                         usage_sink=None, job_id=None, session_id=None, allow_fallback=True,
                         gemma_fallback_read_timeout=None, fallback_model=FALLBACK_MODEL, max_attempts=2,
                         gemma_attempt_timeout=None, fallback_attempt_timeout=None, shortform=True,
                         shortform_fallback=False):
    if shortform and path == 'responses':
        model = shortform_text_model()
        body = {**body, 'model': model}
        allow_fallback = allow_fallback and shortform_fallback
    stage = body.get('text',{}).get('format',{}).get('name','')
    mapping_request = path == 'responses' and stage == 'spatial_asset_mapping'
    if path == 'responses' and not mapping_request and 'max_output_tokens' not in body:
        limits = {'shortform_scenario':1600, 'previs_scene_design':20000,
                  'character_direction':2200, 'video_input_review':900,
                  'video_output_review':2400, 'spatial_guide_verification':1000}
        default_limit = limits.get(stage, 3000)
        if stage == 'previs_scene_design' and model_provider(body.get('model')) == 'gemma':
            default_limit = 40000
        body = {**body, 'max_output_tokens': default_limit}
    body = guard_model_request(path, body)
    started = time.monotonic()
    route_metadata = {'provider':'openai', 'model':body.get('model')}
    fallback_used = False
    label = stage_label or ("입력 검토" if path == "moderations" else "메인 워커 통합")
    permanent_limits = {
        "insufficient_quota",
        "credit_balance_exhausted",
        "organization_spend_limit_exceeded",
        "project_spend_limit_exceeded",
        "organization_usage_limit_exceeded",
    }

    meter = model_attempt_meter(path, body, usage_sink, job_id=job_id, session_id=session_id, stage_label=stage_label)

    try:
        for attempt in range(max_attempts):
            delay = float(2**attempt)
            may_retry_design = attempt + 1 < max_attempts and stage == 'previs_scene_design'
            try:
                response = await routed_post(http, api_key, path, body, allow_fallback=allow_fallback,
                                             on_attempt=meter, fallback_model=fallback_model,
                                             gemma_fallback_read_timeout=gemma_fallback_read_timeout,
                                             retry_primary_read_timeout=max_attempts > 1,
                                             gemma_attempt_timeout=gemma_attempt_timeout,
                                             fallback_attempt_timeout=fallback_attempt_timeout,
                                             failure_log_level=logging.DEBUG if may_retry_design else logging.WARNING,
                                             **openai_routing_options())
                route_metadata = response.extensions.get('model_route', route_metadata)
                if response.status_code in (401, 403):
                    emit('log', '[api-auth] provider=' + str(route_metadata['provider'])
                        + ' model=' + str(route_metadata['model']) + ' HTTP=' + str(response.status_code)
                        + ' · API 키/권한 확인 필요 · Higgsfield 재인증 대상 아님')
                if response.extensions.get('model_fallback'):
                    fallback_used = True
                    # Keep subsequent retries on the selected fallback.
                    body = {**body, 'model':route_metadata['model']}
                try:
                    data = response.json()
                except ValueError:
                    data = None
                if response.is_success and isinstance(data, dict):
                    if fallback_used:
                        data = {**data, '_model_route':route_metadata}
                    return data
                error = data.get("error", {}) if isinstance(data, dict) else {}
                error = error if isinstance(error, dict) else {}
                code = error.get("code") or error.get("type") or "unknown_error"
                retry = response.status_code in (408, 429) or response.status_code >= 500
                if code in permanent_limits:
                    retry = False
                safe_code = (
                    code
                    if isinstance(code, str) and re.fullmatch(r"[A-Za-z0-9_.-]{1,100}", code)
                    else "unknown_error"
                )
                reason = f"HTTP {response.status_code}, {safe_code}"
                if response.is_success:
                    retry = True
                    reason = "INVALID_JSON_RESPONSE"
                if not retry or attempt + 1 == max_attempts:
                    if may_retry_design:
                        logging.getLogger('uvicorn.error').warning(
                            '[model-routing] 호출 실패 · stage=%s · provider=%s · model=%s · %s',
                            stage, route_metadata['provider'], route_metadata['model'], reason,
                        )
                    raise RuntimeError(f"AI {label} 요청 실패 ({reason}).")
                retry_after = response.headers.get("Retry-After")
                if retry_after:
                    try:
                        wait = float(retry_after)
                    except ValueError:
                        try:
                            wait = (
                                parsedate_to_datetime(retry_after) - datetime.now(timezone.utc)
                            ).total_seconds()
                        except (ValueError, TypeError, OverflowError):
                            wait = delay
                    if math.isfinite(wait):
                        delay = max(delay, wait)
                if mapping_request:
                    raise MappingRequestInterrupted(f"AI {label} 요청 실패 ({reason}).", delay)
            except httpx.TransportError as error:
                if mapping_request:
                    raise
                fallback_route = getattr(error, 'model_fallback', None)
                if fallback_route:
                    fallback_used = True
                    route_metadata = fallback_route
                    body = {**body, 'model':fallback_route['model']}
                reason = type(error).__name__
                if attempt + 1 == max_attempts:
                    raise RuntimeError(
                        f"AI {label} 연결·응답 대기가 {max_attempts}회 실패했습니다 ({reason})."
                    ) from error
            emit(
                "log",
                f"[previs-recovery] AI {label} 일시 오류 ({reason}) · {delay:g}초 후 {attempt+2}/{max_attempts}차 재시도",
            )
            await sleep(delay)
    finally:
        emit("log", f"[previs-timing] {label}: {time.monotonic()-started:.2f}초")

