"""Build the completed shortform video log from the final job and usage receipts."""

from datetime import datetime, timezone
from decimal import Decimal
import logging
import re
from urllib.parse import urlsplit

from ..scenario.contract import clean_scene_output
from ..scenario.sections import SCENE_HEADING, mask_dialogue
from ..video.gif_export import preview_gif_name
from .usage_database import resolve_member_id, token_count
from .video_create_log_delivery import submit_video_creation, video_create_log_enabled
from .video_create_log_images import completed_video_url, image_log_fields

logger = logging.getLogger('uvicorn.error')


def prepare_video_log_options(options, body, previous_job):
    if video_create_log_enabled(options['usageDbName'], options['usageLogEnabled'], options['usageLogOverride']):
        if previous_job is not None:
            for key in ('videoLogImageModel', 'videoLogBaseUrl', 'videoLogTitle',
                        'videoLogMemberName', 'videoLogImagePrompt'):
                if key in previous_job['options']:
                    options[key] = previous_job['options'][key]
        else:
            title = video_log_title(options)
            if title:
                options['videoLogTitle'] = title
            image_model = body.get('img_model')
            if isinstance(image_model, str) and 0 < len(image_model.strip()) <= 50:
                options['videoLogImageModel'] = image_model.strip()


def _video_model_fields(options):
    model = options.get('model') or ''
    provider = options.get('provider', 'wan')
    if provider == 'wan':
        if model in ('wan3.0-video', 'wan3.0'):
            model = 'wan-3.0'
    elif provider == 'replicate_video':
        from ..video.replicate import HAILUO_MODEL

        if model == HAILUO_MODEL:
            model = 'hailuo-03'
        elif model.startswith('bytedance/seedance-'):
            model = model.removeprefix('bytedance/')

    return {'video_model': model or None}


def video_log_title(options):
    if options.get('videoLogTitle'):
        return options['videoLogTitle']
    title = (options.get('scenarioDirection') or {}).get('title')
    if isinstance(title, str) and title.strip():
        return clean_scene_output(title, title=True)[:255]

    for field in ('prompt', 'scenePrompt'):
        prompt = options.get(field)
        if not isinstance(prompt, str):
            continue
        for match in re.finditer(r'^ {0,3}#[ \t]+([^\r\n]+)', mask_dialogue(prompt), re.MULTILINE):
            heading = prompt[match.start(1):match.end(1)].strip()
            heading = re.sub(r'[ \t]+#+$', '', heading).strip()
            if heading and SCENE_HEADING.match(heading) is None:
                return clean_scene_output(heading, title=True)[:255]
    return None


def _provider_credits(metering):
    values = []
    for row in metering:
        for call in (row.get('raw_usage') or {}).get('calls', ()):
            amount = call.get('credits_charged')
            pricing = (call.get('raw_usage') or {}).get('pricing') or {}
            if type(amount) in (int, float) and 0 <= amount < float('inf') and not pricing.get('currency'):
                values.append(Decimal(str(amount)))
    if values:
        total = format(sum(values), 'f')
        if len(total) <= 20:
            return total
    return None


def record_video_creation(database, current, options, context, metering, *, source=None, archive=None):
    if current['state'] != 'completed' or not video_create_log_enabled(
        context.get('db_name'), context.get('usageLogEnabled'), context.get('usageLogOverride')
    ):
        return
    metadata = current['metadata']
    completed_at = metadata.get('completedAt')
    if completed_at is None:
        return
    job_id = current['id']
    token_totals = [row['total_tokens'] for row in metering if row.get('total_tokens') is not None]
    token_total = str(sum(token_count(value) for value in token_totals)) if token_totals else None

    source = source or {}
    member_id = resolve_member_id(context, database.config, allow_lookup=False) or ''
    member_name = options.get('videoLogMemberName')
    if not member_name and member_id and member_id == source.get('usageMemberId'):
        member_name = source.get('usageMemberName')
    image_prompt = options.get('videoLogImagePrompt') or source.get('videoLogScenarioSummary')
    data = {
        'chatbot_id': str(context.get('chatbotid') or ''),
        'mb_id': member_id,
        'mb_name': member_name or '',
        'img_prompt': image_prompt,
        'video_title': video_log_title(options),
        'video_prompt': options.get('prompt'),
        **_video_model_fields(options),
        'device': 'p',
        'credits': _provider_credits(metering),
        'token': token_total,
        'created_at': datetime.fromtimestamp(completed_at, timezone.utc).replace(
            tzinfo=None).isoformat(sep=' '),
    }
    data.update(image_log_fields(metadata, options, metering, job_id=job_id, db_name=context['db_name'],
                                 chatbot_id=context.get('chatbotid'), config=database.config, archive=archive))
    data['create_video'] = completed_video_url(
        archive, database.config, context['db_name'], context.get('chatbotid'), job_id,
    )
    try:
        submit_video_creation(database, job_id, data, context)
    except Exception as error:
        logger.warning('[영상 완료 로그] 등록 대기 기록 실패 · job=%s · %s', job_id, type(error).__name__)
    files = {}
    for kind, column, extension in (('image', 'target_image', '.png'), ('video', 'create_video', '.mp4')):
        url = data[column]
        path = urlsplit(url).path
        filename = path.rsplit('/', 1)[-1]
        if path == f'/api/video/jobs/{job_id}/guides/{filename}' and filename.isascii() and filename.isdecimal():
            filename = f'spatial-{filename}.png'
        if filename.endswith(extension):
            files[kind] = {'file_name': filename, 'url': url}
    if 'video' in files:
        files['gif'] = {'file_name': preview_gif_name(job_id),
                        'url': f'/api/video/jobs/{job_id}/gif', 'on_demand': True}
    return files
