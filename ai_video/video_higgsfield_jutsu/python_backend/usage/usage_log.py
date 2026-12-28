"""Serialize and persist AIPRO API usage receipts through the shared outbox."""

import json
import logging
import re

from .ai_usage import SUCCESS
from .usage_database import insert_log_row, resolve_member_id, token_count, usage_database_allowed

logger = logging.getLogger('uvicorn.error')
USAGE_LOG_TABLE = 'AIPRO_API_USAGE_LOG'


def compact_usage(row, context, config):
    """Persist metering, trace IDs and published file references."""
    original = row.get('raw_usage') or {}
    calls = original.get('calls') if isinstance(original, dict) else None
    calls = calls if isinstance(calls, list) else [row]
    raw = {}
    detail_keys = {
        'input_tokens_details': {'cache_write_tokens', 'cache_write_tokens_details'},
        'output_tokens_details': {'reasoning_tokens'},
        'cache_write_tokens_details': {'ttl_30m_tokens', 'ttl_12h_tokens'},
    }
    def add_details(target, source, kind):
        if not isinstance(source, dict):
            return
        for key in detail_keys[kind]:
            value = source.get(key)
            if key == 'cache_write_tokens_details' and isinstance(value, dict):
                nested = target.get(key, {})
                add_details(nested, value, key)
                if nested:
                    target[key] = nested
            elif token_count(value):
                target[key] = target.get(key, 0) + token_count(value)

    details = {'input_tokens_details': {}, 'output_tokens_details': {}}
    provider_ids = []
    stages = {}
    for call in calls:
        usage = call.get('raw_usage') or {}
        if isinstance(usage, dict):
            for kind, target in details.items():
                add_details(target, usage.get(kind), kind)
            stage = usage.get('call_stage')
            if isinstance(stage, str) and stage:
                summary = stages.setdefault(stage, {'calls': 0})
                summary['calls'] += 1
                if call.get('call_status') not in ('completed', 'succeeded', 'success'):
                    summary['unsuccessful'] = summary.get('unsuccessful', 0) + 1
                if type(call.get('total_tokens')) in (int, float):
                    summary['tokens'] = summary.get('tokens', 0) + token_count(call['total_tokens'])
        provider_id = call.get('provider_request_id')
        if provider_id and provider_id not in provider_ids:
            provider_ids.append(provider_id)
    raw.update({kind: values for kind, values in details.items() if values})
    if stages:
        raw['stages'] = stages
    if provider_ids:
        raw['provider_request_ids'] = provider_ids
    if config.get('OPENAI_ACCOUNT'):
        raw['openai_account'] = config['OPENAI_ACCOUNT']
    pricing = [(call.get('raw_usage') or {}).get('pricing') for call in calls]
    pricing = [item for item in pricing if isinstance(item, dict)]
    if pricing:
        raw['pricing'] = pricing[0] if len(pricing) == 1 else pricing
    stage_status = original.get('stage_status') if isinstance(original, dict) else None
    if stage_status and stage_status != row.get('call_status'):
        raw['stage_status'] = stage_status
    if isinstance(original, dict):
        for key in ('partial_fields', 'duration_source'):
            if original.get(key):
                raw[key] = original[key]
    # Keep only the fields needed for replay protection and stage linkage.
    raw['_tracking'] = {key: value for key, value in {
        'usage_id': row['id'],
        'source_job_id': context.get('source_job_id'),
        'execution_job_id': context.get('execution_job_id'),
    }.items() if value is not None}
    if files := context.get('output_files'):
        raw['output_files'] = files
    return raw


def submit_usage_log(outbox, row, context):
    if context.get('usageLogEnabled') is not True or row.get('call_status') not in SUCCESS:
        return
    try:
        database = context.get('db_name')
        table = outbox.config.get('AI_USAGE_TABLE_NAME', USAGE_LOG_TABLE)
        if not usage_database_allowed(database, override=context.get('usageLogOverride')):
            raise ValueError('unapproved database')
        if not re.fullmatch(r'[A-Za-z0-9_]+', table):
            raise ValueError('invalid table')
        for key in ('MARIA_DB_HOST', 'MARIA_DB_PORT', 'MARIA_DB_USER', 'MARIA_DB_PASSWORD'):
            if not outbox.config.get(key):
                raise ValueError('missing connection setting')
        chatbot = str(context.get('chatbotid') or row.get('chatbot_id') or '')
        if not chatbot or len(chatbot) > 36:
            raise ValueError('chatbotid required, max 36 characters')
        ident = row['id']
        raw = compact_usage(row, context, outbox.config)
        data = {key: row.get(key) for key in (
            'job_id', 'request_id', 'message_id', 'input_tokens', 'output_tokens',
            'cached_tokens', 'total_tokens', 'quantity', 'duration_seconds',
            'cost_usd', 'error_code', 'latency_ms')}
        data.update(chatbot_id=chatbot, session_id=None,
                    job_id=context.get('job_id') or row.get('job_id'),
                    request_id=context.get('request_id') or row.get('request_id') or ident,
                    mb_id=resolve_member_id(context, outbox.config, allow_lookup=False),
                    job_type=context.get('job_type') or row.get('job_type', 'previs_chat'),
                    provider=row.get('provider', 'unknown'), model=row.get('model', 'unknown'),
                    modality='llm' if row.get('modality', 'text') == 'text' else row['modality'],
                    billing_unit=row.get('billing_unit', 'token'),
                    credits_charged=row.get('credits_charged') or 0,
                    call_status='success',
                    raw_usage=None)
        data['raw_usage'] = json.dumps(raw, ensure_ascii=False, allow_nan=False, separators=(',', ':'))
        for key in ('input_tokens', 'output_tokens', 'cached_tokens', 'total_tokens'):
            data[key] = token_count(data.get(key))
        # Bounds reflect the existing table; never truncate identifiers silently.
        limits = {'job_id':128, 'session_id':128, 'request_id':128, 'mb_id':50, 'job_type':32,
                  'provider':32, 'model':64, 'modality':16, 'billing_unit':16, 'error_code':64}
        for key, limit in limits.items():
            if data.get(key) is not None and len(str(data[key])) > limit:
                raise ValueError('column length exceeded: ' + key)
        paired = {'image_creation': context['imageCreation']} if 'imageCreation' in context else {}
        outbox.enqueue(ident, database, table, data, context.get('usageLogOverride') is True, **paired)
    except Exception as error:
        logger.warning('[사용량 DB] 등록 대기 기록 실패 · job=%s · %s',
                       context.get('job_id'), type(error).__name__)


def insert_usage_log(cursor, item):
    table = item['table']
    if not re.fullmatch(r'[A-Za-z0-9_]+', table):
        raise ValueError('invalid table')
    # Apply the current table policy to legacy queued deliveries too.
    data = {**item['data'], 'session_id': None}
    if data.get('raw_usage'):
        raw = json.loads(data['raw_usage'])
        if isinstance(raw, dict) and raw.keys() & {'session_id', 'provider_request_id', 'call_count'}:
            raw.pop('session_id', None)
            raw.pop('call_count', None)
            if provider_id := raw.pop('provider_request_id', None):
                provider_ids = raw.setdefault('provider_request_ids', [])
                if provider_id not in provider_ids:
                    provider_ids.append(provider_id)
            data['raw_usage'] = json.dumps(raw, ensure_ascii=False, allow_nan=False, separators=(',', ':'))
    cursor.execute(f'SELECT id FROM `{table}` WHERE request_id=%s AND '
                   "CASE WHEN JSON_VALID(raw_usage) THEN JSON_UNQUOTE(JSON_EXTRACT(raw_usage, '$._tracking.usage_id')) END=%s LIMIT 1",
                   (data['request_id'], item['id']))
    if cursor.fetchone() is not None:
        return False
    if (image_creation := item.get('imageCreation')) is not None:
        from .image_create_log import insert_image_creation

        log_id = insert_image_creation(cursor, image_creation, member_id=data.get('mb_id'))
        raw = json.loads(data['raw_usage'] or '{}')
        raw.setdefault('_tracking', {}).update(job_id=data['job_id'], job_type=data['job_type'])
        data.update(job_id=str(log_id), job_type='image_gen', quantity=image_creation['count'],
                    session_id=image_creation.get('session_id'),
                    raw_usage=json.dumps(raw, ensure_ascii=False, allow_nan=False, separators=(',', ':')))
    data.pop('created_at', None)
    insert_log_row(cursor, table, data, use_kst_insert_time=True)
    return True
