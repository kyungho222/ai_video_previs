"""Best-effort normalization of provider usage for job responses."""

from datetime import datetime, timezone
import json
import re
from uuid import NAMESPACE_URL, uuid4, uuid5


COLUMNS = (
    "id", "message_id", "chatbot_id", "session_id", "job_id", "request_id", "mb_id",
    "job_type", "provider", "model", "modality", "billing_unit", "input_tokens",
    "output_tokens", "cached_tokens", "total_tokens", "quantity", "duration_seconds",
    "credits_charged", "cost_usd", "call_status", "error_code", "latency_ms",
    "provider_request_id", "raw_usage", "created_at",
)
SUCCESS = {'completed', 'succeeded', 'success'}
SCENARIO = 'shortform_scenario'
PREVIS = 'shortform_previs'
VIDEO = 'shortform_video'
MOVIE_PLAN = 'movie_plan'
MOVIE_SCENARIO = 'movie_scenario'
MOVIE_CLIP = 'movie_clip'
MOVIE_MAKING = 'movie_making'
TERMINAL_VIDEO_STATES = {"SUCCEEDED", "FAILED", "CANCELED", "UNKNOWN"}


def usage_row(provider, model, response, *, job_id=None, session_id=None,
              provider_request_id=None, status=None, error_code=None, latency_ms=None, video=False,
              video_task_id=None):
    """Return a JSON-safe row, omitting unavailable columns."""
    try:
        return _usage_row(provider, model, response, job_id, session_id,
                          provider_request_id, status, error_code, latency_ms, video, video_task_id)
    except Exception:
        return None


def _usage_row(provider, model, response, job_id, session_id, request_id, status, error_code, latency_ms, video, video_task_id):
    response = response if isinstance(response, dict) else {}
    raw = response.get("usage")
    usage = raw if isinstance(raw, dict) else {}
    try:
        json.dumps(usage, allow_nan=False)
    except (TypeError, ValueError, OverflowError):
        raw = None
    video = video or provider == "dashscope"
    details = usage.get("input_tokens_details")
    cached = details.get("cached_tokens") if isinstance(details, dict) else None
    identity = f"ai-usage:{provider}:{job_id}"
    if video_task_id:
        identity += f":{video_task_id}"
    identifier = uuid5(NAMESPACE_URL, identity) if video and job_id else uuid4()
    row = {
        "id": str(identifier), "session_id": session_id, "job_id": job_id,
        "job_type": "video_generation" if video else "previs_chat",
        "provider": provider, "model": model, "modality": "video" if video else "text",
        "billing_unit": "second" if video else "token",
        "input_tokens": usage.get("input_tokens"), "output_tokens": usage.get("output_tokens"),
        "cached_tokens": cached, "total_tokens": usage.get("total_tokens"),
        "quantity": usage.get("duration" if video else "total_tokens"),
        "duration_seconds": usage.get("output_video_duration") if video else None,
        "credits_charged": usage.get("credits_charged"), "cost_usd": usage.get("cost_usd"),
        "call_status": status, "error_code": error_code, "latency_ms": latency_ms,
        "provider_request_id": request_id or response.get("request_id") or response.get("id"),
        "raw_usage": raw if isinstance(raw, dict) else None,
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    for key in ("input_tokens", "output_tokens", "cached_tokens", "total_tokens", "quantity",
                "duration_seconds", "credits_charged", "cost_usd", "latency_ms"):
        value = row[key]
        if type(value) not in (int, float) or not 0 <= value < float("inf"):
            row[key] = None
    for key in ("error_code", "provider_request_id"):
        value = row[key]
        if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,200}", value):
            row[key] = None
    return {key: row[key] for key in COLUMNS if row.get(key) is not None}


def model_attempt_meter(path, body, sink, *, job_id=None, session_id=None, stage_label=None, modality=None):
    if sink is None:
        return None
    stage = body.get('text', {}).get('format', {}).get('name') or stage_label or path

    def capture(provider, model, response, failure, latency_ms):
        request_id = None
        data = {}
        if response is not None:
            request_id = response.headers.get('x-request-id') or response.headers.get('request-id')
            try:
                received = response.json()
            except ValueError:
                received = None
            if isinstance(received, dict):
                data = received
        status = 'unknown' if response is None else 'failed' if failure else 'completed'
        if data.get('status') in ('incomplete', 'failed', 'cancelled'):
            status = data['status']
        row = usage_row(provider, model, data, job_id=job_id, session_id=session_id,
                        provider_request_id=request_id, status=status, error_code=failure, latency_ms=latency_ms)
        if row is not None:
            if modality:
                row['modality'] = modality
            row['raw_usage'] = {**(row.get('raw_usage') or {}), 'call_stage': stage}
            report_usage(sink, row)

    return capture


def report_usage(sink, row):
    if sink is not None and row is not None:
        try:
            sink({key: row[key] for key in COLUMNS if key in row})
        except Exception:
            pass
