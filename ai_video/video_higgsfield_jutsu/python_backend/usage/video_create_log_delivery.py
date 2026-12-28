"""Persist shortform video logs using the shared usage outbox and transaction."""

import logging

from .usage_database import insert_log_row, lookup_member_name, usage_database_allowed

logger = logging.getLogger('uvicorn.error')
VIDEO_CREATE_LOG_TABLE = 'chatbot_video_create_log'


def video_create_log_enabled(database, enabled, override):
    return enabled is True and usage_database_allowed(database, override=override)


def submit_video_creation(outbox, job_id, data, context):
    database = context.get('db_name')
    if not video_create_log_enabled(database, context.get('usageLogEnabled'), context.get('usageLogOverride')):
        return
    if not data['chatbot_id'] or len(data['chatbot_id']) > 36:
        return
    if not all(outbox.config.get(key) for key in
               ('MARIA_DB_HOST', 'MARIA_DB_PORT', 'MARIA_DB_USER', 'MARIA_DB_PASSWORD')):
        return
    outbox.enqueue(f'video-create:{job_id}', database, VIDEO_CREATE_LOG_TABLE, data,
                   context.get('usageLogOverride') is True, video_source={
                       'previsJobId': context.get('source_job_id'),
                       'scenarioJobId': context.get('scenario_job_id'),
                       'productionJobId': context.get('job_id'),
                   })


def _video_log_receipt(open_queue, queue_id, log_id=None):
    db = open_queue()
    try:
        with db:
            if log_id is not None:
                db.execute("UPDATE deliveries SET data=json_set(data,'$.videoLogId',?) WHERE id=?",
                           (log_id, queue_id))
            row = db.execute("SELECT json_extract(data,'$.videoLogId') FROM deliveries WHERE id=?",
                             (queue_id,)).fetchone()
        return row[0] if row else None
    finally:
        db.close()


def insert_video_creation(cursor, item, open_queue):
    data = dict(item['data'])
    # Pending rows from older versions can still contain the removed columns.
    for key in ('img_prompt', 'img_style', 'img_model', 'target_image'):
        data.pop(key, None)
    queue_id = item['id']
    job_id = queue_id.removeprefix('video-create:')
    route = f'/api/video/jobs/{job_id}/video'
    upload_suffix = f'/previs-video/video-{job_id}.mp4'
    previous_suffix = f'/previs-video/{job_id}.mp4'
    preview_suffix = f'/previs-video/preview-{job_id}.mp4'
    upload_suffixes = (preview_suffix, upload_suffix, previous_suffix)
    # Older queued rows may still contain a playback or provider API URL.
    video_url = data.get('create_video') or ''
    if not video_url.startswith('https://') or not video_url.endswith(upload_suffixes):
        data = {**data, 'create_video': ''}
    receipt_id = _video_log_receipt(open_queue, queue_id)
    cursor.execute('SELECT log_id, create_video, mb_id, mb_name, credits, video_model '
                   'FROM chatbot_video_create_log WHERE chatbot_id=%s AND '
                   '((log_id=%s AND create_video=%s) OR RIGHT(create_video, CHAR_LENGTH(%s))=%s '
                   'OR RIGHT(create_video, CHAR_LENGTH(%s))=%s OR RIGHT(create_video, CHAR_LENGTH(%s))=%s '
                   'OR RIGHT(create_video, CHAR_LENGTH(%s))=%s) '
                   'ORDER BY log_id',
                   (data['chatbot_id'], receipt_id, data['create_video'], route, route,
                    preview_suffix, preview_suffix, upload_suffix, upload_suffix, previous_suffix, previous_suffix))
    existing = cursor.fetchall()
    if existing:
        primary = next((row for row in existing if (row[1] or '').endswith(upload_suffixes)),
                       existing[0])
        log_id, address, member_id, member_name, credits, stored_model = primary
        expected_model = data.get('video_model')
        if len(existing) > 1 or (stored_model and expected_model and stored_model != expected_model):
            matches = [
                (row_id, model, '재생 API' if (url or '').endswith(route)
                 else '업로드 파일' if (url or '').endswith(upload_suffixes) else '주소 없음')
                for row_id, url, _, _, _, model in existing
            ]
            logger.warning(
                '[영상 완료 로그] 기존 행 충돌 · job=%s · DB=%s · 선택 행=%s · 실제 모델=%s · 조회 행(번호, 저장 모델, 주소 형식)=%s',
                job_id, item['database'], log_id, expected_model or '-', matches,
            )
        changes = {}
        supplied_member = data.get('mb_id')
        if supplied_member and not member_id:
            changes['mb_id'] = supplied_member
            member_id = supplied_member
        if not member_name and member_id and member_id == supplied_member:
            if name := lookup_member_name(cursor, member_id, data['chatbot_id']):
                changes['mb_name'] = name
        if not credits:
            if amount := data.get('credits') or next((row[4] for row in existing if row[4]), None):
                changes['credits'] = amount
        if (address or '').endswith(route) and data['create_video']:
            changes.update({key: data[key] for key in (
                'create_video', 'resolution', 'ratio',
            ) if data.get(key) not in (None, '')})
        if changes:
            columns = ','.join(f'`{key}`=%s' for key in changes)
            cursor.execute(f'UPDATE `{VIDEO_CREATE_LOG_TABLE}` SET {columns} WHERE log_id=%s',
                           (*changes.values(), log_id))
        _video_log_receipt(open_queue, queue_id, log_id)
        return bool(changes)

    member_id = data.get('mb_id')
    data['mb_name'] = lookup_member_name(cursor, member_id, data['chatbot_id'])

    data.pop('created_at', None)
    insert_log_row(cursor, VIDEO_CREATE_LOG_TABLE, data, use_kst_insert_time=True)
    # Keep the generated ID before MariaDB commit so a lost acknowledgment is recoverable.
    _video_log_receipt(open_queue, queue_id, cursor.lastrowid)
    return True
