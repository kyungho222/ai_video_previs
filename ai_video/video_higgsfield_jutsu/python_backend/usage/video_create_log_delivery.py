"""Persist shortform video logs using the shared usage outbox and transaction."""

import logging

import pymysql

from .usage_database import insert_log_row, usage_database_allowed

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
                   context.get('usageLogOverride') is True)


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
    data = item['data']
    queue_id = item['id']
    job_id = queue_id.removeprefix('video-create:')
    route = f'/api/video/jobs/{job_id}/video'
    upload_suffix = f'/previs-video/video-{job_id}.mp4'
    previous_suffix = f'/previs-video/{job_id}.mp4'
    # Older queued rows may still contain a playback or provider API URL.
    video_url = data.get('create_video') or ''
    if not video_url.startswith('https://') or not video_url.endswith((upload_suffix, previous_suffix)):
        data = {**data, 'create_video': ''}
    receipt_id = _video_log_receipt(open_queue, queue_id)
    cursor.execute('SELECT log_id, create_video, mb_id, mb_name, img_prompt, credits, video_model '
                   'FROM chatbot_video_create_log WHERE chatbot_id=%s AND '
                   '((log_id=%s AND create_video=%s) OR RIGHT(create_video, CHAR_LENGTH(%s))=%s '
                   'OR RIGHT(create_video, CHAR_LENGTH(%s))=%s OR RIGHT(create_video, CHAR_LENGTH(%s))=%s) '
                   'ORDER BY log_id',
                   (data['chatbot_id'], receipt_id, data['create_video'], route, route,
                    upload_suffix, upload_suffix, previous_suffix, previous_suffix))
    existing = cursor.fetchall()
    if existing:
        primary = next((row for row in existing if (row[1] or '').endswith((upload_suffix, previous_suffix))),
                       existing[0])
        log_id, address, member_id, member_name, image_prompt, credits, stored_model = primary
        expected_model = data.get('video_model')
        if len(existing) > 1 or (stored_model and expected_model and stored_model != expected_model):
            matches = [
                (row_id, model, '재생 API' if (url or '').endswith(route)
                 else '업로드 파일' if (url or '').endswith((upload_suffix, previous_suffix)) else '주소 없음')
                for row_id, url, _, _, _, _, model in existing
            ]
            logger.warning(
                '[영상 완료 로그] 기존 행 충돌 · job=%s · DB=%s · 선택 행=%s · 실제 모델=%s · 조회 행(번호, 저장 모델, 주소 형식)=%s',
                job_id, item['database'], log_id, expected_model or '-', matches,
            )
        same_member = [row for row in existing if row[2] and row[2] == data.get('mb_id')]
        names = {row[3].strip() for row in same_member if row[3] and row[3].strip()}
        changes = {}
        if not member_name and member_id and member_id == data.get('mb_id'):
            if name := (next(iter(names)) if len(names) == 1 else data.get('mb_name')):
                changes['mb_name'] = name
        if not image_prompt:
            if prompt := (data.get('img_prompt') or next((row[4] for row in existing if row[4]), None)):
                changes['img_prompt'] = prompt
        if not credits:
            if amount := data.get('credits') or next((row[5] for row in existing if row[5]), None):
                changes['credits'] = amount
        if (address or '').endswith(route) and data['create_video']:
            changes.update({key: data[key] for key in (
                'create_video', 'img_model', 'target_image', 'img_style', 'resolution', 'ratio', 'token',
            ) if data.get(key) not in (None, '')})
        if changes:
            columns = ','.join(f'`{key}`=%s' for key in changes)
            cursor.execute(f'UPDATE `{VIDEO_CREATE_LOG_TABLE}` SET {columns} WHERE log_id=%s',
                           (*changes.values(), log_id))
        _video_log_receipt(open_queue, queue_id, log_id)
        return bool(changes)

    if data.get('mb_id') and not data.get('mb_name'):
        try:
            cursor.execute('SELECT user_id, name FROM chatty.chatty_apply_list '
                           'WHERE user_id = %s AND BINARY user_id = BINARY %s LIMIT 2',
                           (data['mb_id'], data['mb_id']))
            members = cursor.fetchall()
            if len(members) == 1:
                member_id, member_name = members[0]
                data = {**data, 'mb_id': member_id, 'mb_name': (member_name or '').strip()[:100]}
        except pymysql.MySQLError as error:
            logger.warning('[영상 완료 로그] 회원 이름 조회 실패 · %s', type(error).__name__)

    insert_log_row(cursor, VIDEO_CREATE_LOG_TABLE, data)
    # Keep the generated ID before MariaDB commit so a lost acknowledgment is recoverable.
    _video_log_receipt(open_queue, queue_id, cursor.lastrowid)
    return True
