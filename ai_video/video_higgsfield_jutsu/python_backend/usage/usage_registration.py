"""Endpoint-facing usage registration, independent of scene/video generation.

Routes call request preparation and terminal recording hooks only. Member lookup,
ownership snapshots, stage naming, aggregation and delivery belong here or in
the private metering/storage modules used below.
"""
import asyncio
from dataclasses import dataclass, field
import logging
import sqlite3

from fastapi import HTTPException

from .ai_usage import MOVIE_CLIP, PREVIS, SCENARIO, SUCCESS, VIDEO
from .stage_usage import submit_stage_usage
from .usage_database import UsageDatabase, resolve_member_id, usage_database_allowed
from .video_create_log import prepare_video_log_options, record_video_creation
from .video_create_log_images import log_upload_skipped
from .wan_pricing import price_wan_usage
from ..policy.work_settings import request_work_metadata

logger = logging.getLogger('uvicorn.error')
TERMINAL = {'completed', 'failed'}


def registration_options(body, *, database=None):
    if database is None:
        database = body.get('db_name')
    if isinstance(database, str) and database.lower() == 'dev_user' and 'usageLogEnabled' not in body:
        body = {**body, 'usageLogEnabled': True}
    selected = body.get('usageLogEnabled', True) is True
    override = body.get('usageLogEnabled') is True and body.get('usageLogOverride', True) is True
    enabled = selected and usage_database_allowed(database, override=override)
    return {'usageLogEnabled': enabled, 'usageLogOverride': enabled and override}


def bind_usage_tenant(request, body):
    tenant = getattr(request.state, "tenant_db_name", None)
    if tenant is None:
        return body
    supplied = body.get('db_name')
    if supplied is not None and (not isinstance(supplied, str) or supplied.strip() != tenant):
        raise HTTPException(403, detail="db_name does not match the authenticated tenant.")
    return {**body, 'db_name': tenant}


def same_usage_scope(saved, requested):
    return not any(saved.get(key) and requested.get(key) and str(saved[key]) != str(requested[key])
                   for key in ('db_name', 'chatbotid'))


def record_request_usage(service, rows, context, *, request_id, job_type, state):
    if rows:
        submit_stage_usage(service.usage_database, rows, {
            **context, 'job_id': request_id, 'request_id': request_id, 'job_type': job_type,
        }, state=state)


def create_usage_database(config, runtime_root):
    return UsageDatabase(config, runtime_root / 'runtime/data/usage-db-outbox.sqlite3')


@dataclass
class ScenarioUsage:
    database: object
    context: dict
    rows: list = field(default_factory=list)

    def capture(self, row):
        if isinstance(row, dict):
            self.rows.append(row)

    @property
    def snapshot_fields(self):
        if not self.context['usageLogEnabled'] and not self.context.get('mb_id'):
            return {}
        return {'usageMemberId': self.context['usageMemberId'], 'usageJobId': self.context['job_id']}

    def annotate_result(self, result):
        # Some providers only expose metering in the returned response.
        for row in result.get('ai_usage', []):
            if isinstance(row, dict) and row not in self.rows:
                self.rows.append(row)
        result['ai_usage'] = [{**row, **{key: self.context[key] for key in
            ('job_id', 'session_id', 'request_id', 'job_type')}} for row in self.rows]

    def finish(self, state):
        submit_stage_usage(self.database, self.rows, self.context, state=state)

    def save_local_history(self, service):
        history = getattr(service, 'usage_history', None)
        if history is None:
            return
        try:
            for row in self.rows:
                history.record_usage(self.context['job_id'], {**row, 'job_type': self.context['job_type'],
                                                             'request_id': self.context['request_id']})
        except (OSError, ValueError, sqlite3.Error) as error:
            logger.warning('[사용기록] 시나리오 기록 지연 · job=%s · %s',
                           self.context['job_id'], type(error).__name__)


async def begin_scenario_usage(service, body, *, job_id, session_id, request_id, execution_id=None, job_type=SCENARIO):
    context = {**request_work_metadata(body), **registration_options(body),
               'job_id': job_id, 'session_id': session_id, 'request_id': request_id, 'job_type': job_type}
    if execution_id:
        context['execution_job_id'] = execution_id
    context['usageMemberId'] = (await asyncio.to_thread(resolve_member_id, context, service.config)
                                if context['usageLogEnabled'] else context.get('mb_id'))
    return ScenarioUsage(service.usage_database, context)


async def prepare_previs_usage(service, job, body, *, scenario, metadata, request_id, revision=None):
    inherited = scenario if scenario is not None else (revision or {})
    settings = (inherited.get('settings') if scenario is not None else inherited.get('workSettings')) or {}
    saved_database = inherited.get('usageDbName') or settings.get('db_name')
    database = body.get('db_name', saved_database)
    if not same_usage_scope({**settings, 'db_name': saved_database}, {**metadata, 'db_name': database}):
        inherited, settings = {}, {}
    identity = {'db_name': database, 'chatbotid': metadata.get('chatbotid', settings.get('chatbotid'))}
    if any(value is not None for value in identity.values()):
        job['workSettings'] = {'model': job['chatModel'], **(job.get('workSettings') or {}),
                               **{key: value for key, value in identity.items() if value is not None}}
    registration = registration_options(body, database=database)
    job.update(**registration, usageDbName=database, requestId=request_id)
    inherited_job_id = inherited.get('productionJobId') or inherited.get('usageJobId') or inherited.get('job_id')
    if inherited_job_id or inherited.get('id') or job.get('id'):
        job['productionJobId'] = inherited_job_id or inherited.get('id') or job['id']
    if inherited_job_id:
        job['usageJobId'] = inherited_job_id
    member = settings.get('mb_id') or inherited.get('usageMemberId') or metadata.get('mb_id')
    if not member and 'usageMemberId' not in inherited and job['usageLogEnabled']:
        member = await asyncio.to_thread(resolve_member_id, {**metadata, **identity, **registration},
                                         service.config)
    job['usageMemberId'] = member


def record_previs_usage(service, job_id):
    try:
        snapshot = service.store.get(job_id)
        if not snapshot or snapshot['state'] not in TERMINAL:
            return
        job = snapshot['data']
        settings = job.get('workSettings') or {}
        context = {**settings, 'db_name': job.get('usageDbName') or settings.get('db_name'),
                   'usageLogEnabled': job.get('usageLogEnabled') is True,
                   'usageLogOverride': job.get('usageLogOverride') is True,
                   'job_id': job.get('productionJobId') or job.get('usageJobId') or job_id, 'execution_job_id': job_id,
                   'session_id': job.get('sessionId'),
                   'request_id': job.get('requestId'),
                   'job_type': MOVIE_CLIP if job.get('movieProductionContext') else PREVIS,
                   'usage_identity_stage': PREVIS}
        if 'usageMemberId' in job:
            context['usageMemberId'] = job['usageMemberId']
        rows = [event['value'] for event in snapshot['events'] if event['type'] == 'ai_usage']
        submit_stage_usage(service.usage_database, rows, context, state=snapshot['state'])
    except Exception as error:
        logger.warning('[사용량 DB] 프리비즈 집계 지연 · job=%s · %s', job_id, type(error).__name__)


def video_source_usage(service, descriptor, reference=None):
    """Read billing identity from the selected previs and its linked scenario."""
    source_id = descriptor.get('jobId')
    history_store = getattr(service, 'usage_history', None)
    history = (history_store.get(source_id) or {}) if history_store and source_id else {}
    if reference is None:
        from ..spatial.camera_reference import source_scene_reference
        reference = (source_scene_reference(service, descriptor) or {}
                     if hasattr(service, 'store') else {})
    source = {**history, **reference}
    settings = {**(history.get('workSettings') or {}),
                **{key: value for key, value in (reference.get('workSettings') or {}).items() if value}}
    if not settings.get('db_name') and source.get('usageDbName'):
        settings['db_name'] = source['usageDbName']

    scenario = {}
    scenario_settings = {}
    scenarios = getattr(service, 'scenarios', None)
    if scenarios is not None:
        session_ids = dict.fromkeys(value for key in ('scenarioSessionId', 'usageJobId', 'sessionId')
                                    if isinstance(value := source.get(key), str) and value)
        for session_id in session_ids:
            try:
                saved = scenarios.get(session_id)
            except (OSError, ValueError):
                continue
            saved_settings = saved.get('settings') or {}
            if same_usage_scope(settings, saved_settings):
                scenario, scenario_settings = saved, saved_settings
                break

    settings = {**{key: scenario_settings[key] for key in ('model', 'db_name', 'chatbotid')
                  if scenario_settings.get(key)}, **settings}
    if settings:
        source['workSettings'] = settings
    member = (scenario_settings.get('mb_id') or scenario.get('usageMemberId') or reference.get('usageMemberId')
              or history.get('usageMemberId') or settings.get('mb_id'))
    if member:
        source['usageMemberId'] = member
    if scenario.get('job_id'):
        source['scenarioSessionId'] = scenario['job_id']
    elif scenarios is not None:
        # A studio clip uses its own draft and references the original scenario only for billing.
        movie_scenario_id = (source.get('movieProductionContext') or {}).get('scenarioJobId')
        if isinstance(movie_scenario_id, str) and movie_scenario_id:
            try:
                movie_scenario = scenarios.get(movie_scenario_id)
            except (OSError, ValueError):
                movie_scenario = {}
            movie_settings = movie_scenario.get('settings') or {}
            if (movie_scenario.get('job_id') == movie_scenario_id and
                    all(settings.get(key) and settings[key] == movie_settings.get(key)
                        for key in ('db_name', 'chatbotid'))):
                source['scenarioSessionId'] = movie_scenario_id
    if not source.get('usageJobId'):
        source['usageJobId'] = history.get('usageJobId') or scenario.get('usageJobId') or scenario.get('job_id')
    return source


async def prepare_video_usage(service, options, body, *, source, previous_job, settings, metadata, request_id):
    saved = (previous_job or {}).get('options', {})
    database = saved.get('usageDbName', body.get('db_name', (settings or {}).get('db_name')))
    requested = {**metadata, 'db_name': database}
    inherited_settings = settings or {}
    if not same_usage_scope(inherited_settings, requested):
        inherited_settings = {}
    identity = {**inherited_settings, **requested}
    inherited = source if same_usage_scope(source.get('workSettings') or {}, identity) else {}
    registration = registration_options(body, database=database)
    registration.update({key: saved[key] for key in registration if key in saved})
    options.update(**registration, usageDbName=database,
                   usageJobId=saved.get('usageJobId', inherited.get('usageJobId') or inherited.get('jobId') or inherited.get('id')),
                   usageRequestId=saved.get('usageRequestId', request_id),
                   usageSessionId=saved.get('usageSessionId', inherited.get('sessionId')))
    if previous_job is None:
        descriptor = body.get('source') or {}
        parent_id = descriptor.get('jobId')
        matched_source = same_usage_scope(source.get('workSettings') or {}, identity)
        root_id = ((inherited.get('productionJobId') or options.get('usageJobId') or parent_id)
                   if matched_source else None)
        if root_id or body.get('requestId'):
            options['productionJobId'] = root_id or body['requestId']
    elif 'productionJobId' in saved:
        options['productionJobId'] = saved['productionJobId']
    scenario_id = saved.get('videoLogScenarioJobId') if previous_job is not None else inherited.get('scenarioSessionId')
    if scenario_id:
        options['videoLogScenarioJobId'] = scenario_id
    prepare_video_log_options(options, previous_job)
    if saved.get('usageMemberId'):
        options['usageMemberId'] = saved['usageMemberId']
    elif inherited.get('usageMemberId'):
        options['usageMemberId'] = inherited['usageMemberId']
    elif previous_job is None and metadata.get('mb_id'):
        options['usageMemberId'] = metadata['mb_id']
    elif 'usageMemberId' in inherited:
        options['usageMemberId'] = inherited['usageMemberId']
    elif previous_job is None and registration['usageLogEnabled']:
        options['usageMemberId'] = await asyncio.to_thread(
            resolve_member_id, {**identity, **registration}, service.config)


def video_usage_scope(service, descriptor, options):
    source = video_source_usage(service, descriptor)
    requested = dict(options.get('workSettings') or {})
    if options.get('usageDbName'):
        requested['db_name'] = options['usageDbName']
    if not same_usage_scope(source.get('workSettings') or {}, requested):
        source = {}
    return source, {**(source.get('workSettings') or {}), **requested}


def record_video_usage(manager, job_id):
    try:
        current = manager.store.get(job_id)
        if not current or current['state'] not in TERMINAL:
            return
        from ..video.models import effective_video_options

        options = effective_video_options(current)
        config = getattr(manager.service, 'config', {})
        report_upload = current['state'] == 'completed' and config.get('PREVIS_STORAGE_MODE') == 'server'
        if options.get('usageLogEnabled') is not True:
            if report_upload:
                log_upload_skipped(job_id, '최종 영상', 'DB 기록 꺼짐')
            return
        descriptor = current.get('source', {})
        source_id = descriptor.get('jobId')
        source, settings = video_usage_scope(manager.service, descriptor, options)
        context = {**settings, 'db_name': options.get('usageDbName') or settings.get('db_name'),
                   'usageLogEnabled': True, 'usageLogOverride': options.get('usageLogOverride') is True,
                   'job_id': options.get('productionJobId') or options.get('usageJobId') or source.get('usageJobId') or source_id or job_id,
                   'execution_job_id': job_id, 'source_job_id': source_id,
                   'scenario_job_id': options.get('videoLogScenarioJobId') or source.get('scenarioSessionId'),
                   'session_id': options.get('usageSessionId') or source.get('sessionId'), 'request_id': options.get('usageRequestId'),
                   'job_type': MOVIE_CLIP if options.get('movieProductionContext') else VIDEO,
                   'usage_identity_stage': VIDEO}
        if report_upload and not usage_database_allowed(context['db_name'], override=context['usageLogOverride']):
            log_upload_skipped(job_id, '최종 영상', 'DB 등록 대상 아님')
        if options.get('model'):
            provider = options.get('provider', 'wan')
            context['videoModel'] = ('dashscope' if provider == 'wan' else provider, options['model'])
        if options.get('usageMemberId'):
            context['usageMemberId'] = options['usageMemberId']
        elif 'usageMemberId' in source:
            context['usageMemberId'] = source['usageMemberId']
        elif 'usageMemberId' in options:
            context['usageMemberId'] = options['usageMemberId']
        parts = (current['metadata'].get('segmentedDelivery') or {}).get('parts', ())
        part_durations = {part['taskId']: part['end'] - part['start'] for part in parts if part.get('taskId')}
        receipts = current['metadata'].get('ai_usage', [])
        if final_model := context.get('videoModel'):
            video_receipts = [
                row for row in receipts if row.get('modality') == 'video'
                and (row.get('provider'), row.get('model')) == final_model
            ]
            if current['state'] == 'completed':
                successful = [row for row in video_receipts if row.get('call_status') in SUCCESS]
                video_receipts = successful or video_receipts
            if not parts:
                video_receipts = video_receipts[-1:]
            receipts = [row for row in receipts if row.get('modality') != 'video'] + video_receipts
        rows = [price_wan_usage(row, resolution=options.get('resolution'),
                                duration=part_durations.get(row.get('provider_request_id'), options.get('duration')))
                for row in receipts]
        database = manager.service.usage_database
        requested_duration = current['options'].get('duration')

        def record_completion(metering):
            video_rows = [row for row in metering if row.get('modality') == 'video']
            if type(requested_duration) is int and requested_duration > 0:
                for row in video_rows:
                    row.update(duration_seconds=requested_duration, quantity=requested_duration)
                    raw = row['raw_usage']
                    raw['duration_source'] = 'user_request'
                    raw['partial_fields'] = [
                        field for field in raw['partial_fields'] if field not in ('duration_seconds', 'quantity')
                    ]
            video_row = next(iter(video_rows), None)
            if video_row is None or current['state'] != 'completed':
                return {}
            if video_row.get('duration_seconds') is None or 'duration_seconds' in video_row['raw_usage']['partial_fields']:
                from ..storage.video_paths import VideoJobPaths
                from ..video.errors import VideoError
                from ..video.media import inspect_video

                try:
                    duration = inspect_video(VideoJobPaths(manager.root, job_id).result)['duration']
                    video_row['duration_seconds'] = round(duration, 3)
                    video_row['raw_usage']['duration_source'] = 'published_mp4'
                    if 'duration_seconds' in video_row['raw_usage']['partial_fields']:
                        video_row['raw_usage']['partial_fields'].remove('duration_seconds')
                except (OSError, VideoError) as error:
                    logger.warning('[사용량 DB] 완성 영상 길이 확인 실패 · job=%s · %s',
                                   job_id, type(error).__name__)
            try:
                files = record_video_creation(database, current, options, context, metering,
                                              archive=getattr(manager.service, 'archive', None))
                return {'output_files': files} if files else {}
            except Exception as error:
                logger.warning('[영상 완료 로그] 완료 로그 준비 실패 · job=%s · %s', job_id, type(error).__name__)
                return {}

        submit_stage_usage(database, rows, context, state=current['state'], before_submit=record_completion)
    except Exception as error:
        logger.warning('[사용량 DB] 영상 집계 지연 · job=%s · %s', job_id, type(error).__name__)
