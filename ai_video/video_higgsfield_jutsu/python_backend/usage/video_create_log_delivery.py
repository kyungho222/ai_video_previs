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
    receipt_id = _video_log_receipt(open_queue, queue_id)
    cursor.execute('SELECT log_id FROM chatbot_video_create_log WHERE chatbot_id=%s AND '
                   '((log_id=%s AND create_video=%s) OR RIGHT(create_video, CHAR_LENGTH(%s))=%s '
                   'OR RIGHT(create_video, CHAR_LENGTH(%s))=%s OR RIGHT(create_video, CHAR_LENGTH(%s))=%s) LIMIT 1',
                   (data['chatbot_id'], receipt_id, data['create_video'], route, route,
                    upload_suffix, upload_suffix, previous_suffix, previous_suffix))
    if cursor.fetchone() is not None:
        return False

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
