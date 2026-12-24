"""One database usage receipt per stage, provider, model and metering unit."""

from datetime import datetime, timezone
from contextvars import ContextVar
import json
import logging
import math
from uuid import NAMESPACE_URL, uuid5

from .ai_usage import COLUMNS, SUCCESS
from ..storage.store import redact
from .usage_database import usage_database_allowed

METRICS = ('input_tokens', 'output_tokens', 'cached_tokens', 'total_tokens', 'quantity',
           'duration_seconds', 'credits_charged', 'cost_usd', 'latency_ms')
STAGE_USAGE_SINK = ContextVar('stage_usage_sink', default=None)


def aggregate_stage_usage(rows, context, *, state):
    """Never mix different providers, models, modalities, billing units or jobs."""
    identity = context.get('execution_job_id') or context.get('job_id') or context.get('request_id')
    if not identity:
        raise ValueError('stage job_id or request_id required')
    stage = context['job_type']
    identity_stage = context.get('usage_identity_stage', stage)
    unique = {}
    video_attempted = False
    for row in rows:
        if not isinstance(row, dict):
            continue
        video_attempted |= row.get('modality') == 'video'
        if row.get('call_status') not in SUCCESS:
            continue
        value = redact({key: row[key] for key in COLUMNS if key in row}, usage=True)
        signature = tuple(str(value.get(key) or default) for key, default in (
            ('provider', 'unknown'), ('model', 'unknown'), ('modality', 'text'), ('billing_unit', 'token')))
        key = (signature, value.get('id') or json.dumps(value, sort_keys=True))
        unique[key] = value
    groups = {}
    for (signature, _), value in unique.items():
        groups.setdefault(signature, []).append(value)
    # Retain completion bookkeeping for videos with no provider receipt.
    if state == 'completed' and context.get('videoModel') and not video_attempted:
        groups[(*context['videoModel'], 'video', 'second')] = []
    for signature, calls in groups.items():
        provider, model, modality, unit = signature
        row = {'id': str(uuid5(NAMESPACE_URL, json.dumps(['stage-usage-v1', identity_stage, identity, *signature]))),
               'job_id': context.get('job_id'), 'job_type': stage,
               'provider': provider, 'model': model, 'modality': modality, 'billing_unit': unit,
               'call_status': 'completed',
               'created_at': datetime.now(timezone.utc).isoformat()}
        partial = []
        for field in METRICS:
            values = [call.get(field) for call in calls]
            known = [value for value in values if type(value) in (int, float) and
                     math.isfinite(value) and value >= 0]
            row[field] = (sum(known) if all(type(value) is int for value in known) else math.fsum(known)) if known else None
            if known and len(known) != len(values):
                partial.append(field)
        row['raw_usage'] = {'aggregation': 'stage_provider_model_unit', 'stage_status': state,
                            'call_count': len(calls), 'partial_fields': partial, 'calls': calls}
        yield row


def submit_stage_usage(database, rows, context, *, state, before_submit=None):
    """Bookkeeping must never prevent scenario, previs or video completion."""
    if context.get('usageLogEnabled') is not True or not usage_database_allowed(
            context.get('db_name'), override=context.get('usageLogOverride')):
        return []
    aggregated = []
    try:
        aggregated = list(aggregate_stage_usage(rows, context, state=state))
        if aggregated and before_submit is not None:
            context = {**context, **before_submit(aggregated)}
        for row in aggregated:
            database.submit(row, context)
    except Exception as error:
        logging.getLogger('uvicorn.error').warning(
            '[사용량 DB] 단계별 집계 기록 실패 · job=%s · %s', context.get('job_id'), type(error).__name__)
    return aggregated
