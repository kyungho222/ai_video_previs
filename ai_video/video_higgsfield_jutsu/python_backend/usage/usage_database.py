"""Shared database connection and durable outbox for generation logs."""
import asyncio
from contextlib import closing
import hashlib
import json
import logging
import math
import re
import sqlite3

logger = logging.getLogger('uvicorn.error')
EXCLUDED_USAGE_DATABASES = frozenset({'dev_user'})
_SYSTEM_DATABASES = frozenset({'mysql', 'information_schema', 'performance_schema', 'sys'})


def usage_database_allowed(database, *, override=False):
    return (isinstance(database, str) and re.fullmatch(r'[A-Za-z0-9_]{1,64}', database) is not None
            and database.lower() not in _SYSTEM_DATABASES
            and (override is True or database.lower() not in EXCLUDED_USAGE_DATABASES))


def lookup_member_id(context, config):
    """Read the chatbot owner's linked ID without allowing arbitrary SQL targets."""
    database = context.get('db_name')
    chatbot = context.get('chatbotid')
    if not usage_database_allowed(database, override=context.get('usageLogOverride')) or type(chatbot) not in (str, int):
        return None
    chatbot = str(chatbot).strip()
    if not chatbot or len(chatbot) > 36:
        return None
    if not all(config.get(key) for key in
               ('MARIA_DB_HOST', 'MARIA_DB_PORT', 'MARIA_DB_USER', 'MARIA_DB_PASSWORD')):
        return None
    try:
        import pymysql
        connection = pymysql.connect(
            host=config['MARIA_DB_HOST'], port=int(config['MARIA_DB_PORT']),
            user=config['MARIA_DB_USER'], password=config['MARIA_DB_PASSWORD'],
            database=database, charset='utf8mb4', autocommit=True,
            connect_timeout=3, read_timeout=3, write_timeout=3,
        )
        try:
            with connection.cursor() as cursor:
                cursor.execute('SELECT linked_id FROM chatbot_setup WHERE chat_bot_id = %s LIMIT 2',
                               (chatbot,))
                rows = cursor.fetchall()
                if len(rows) != 1 or rows[0][0] is None:
                    return None
                member = str(rows[0][0]).strip()
                return member if member and len(member) <= 50 else None
        finally:
            connection.close()
    except Exception as error:
        logger.warning('[사용량 DB] 회원 조회 불가 · %s · 생성 작업 계속', type(error).__name__)
        return None


def resolve_member_id(context, config, *, allow_lookup=True):
    """Honor a stage's saved member, including a deliberately empty value."""
    if 'usageMemberId' in context:
        return context['usageMemberId']
    return (context.get('mb_id') or (lookup_member_id(context, config) if allow_lookup else None)
            or config.get('AI_USAGE_MB_ID') or None)


def lookup_member_name(cursor, member_id, chatbot_id):
    if not member_id:
        return ''
    import pymysql

    try:
        cursor.execute('SELECT chat_name, (chat_bot_id = %s) AS current_bot FROM chatbot_setup '
                       'WHERE linked_id = %s AND BINARY linked_id = BINARY %s '
                       'ORDER BY current_bot DESC LIMIT 2',
                       (chatbot_id, member_id, member_id))
        matches = cursor.fetchall()
        if len(matches) == 1 or (len(matches) == 2 and matches[0][1] and not matches[1][1]):
            return (matches[0][0] or '').strip()[:100]
    except pymysql.MySQLError as error:
        logger.warning('[사용량 DB] 회원 이름 조회 실패 · %s', type(error).__name__)
    return ''


def token_count(value):
    return int(value) if type(value) in (int, float) and math.isfinite(value) and value >= 0 else 0


def compact_usage(row, context, config):
    from .usage_log import compact_usage as compact

    return compact(row, context, config)


def insert_log_row(cursor, table, data):
    columns = ','.join('`' + key + '`' for key in data)
    placeholders = ','.join(['%s'] * len(data))
    cursor.execute(f'INSERT INTO `{table}` ({columns}) VALUES ({placeholders})', tuple(data.values()))


class UsageDatabase:
    def __init__(self, config, path):
        self.config = config
        self.path = path
        self._flush_lock = asyncio.Lock()
        self._delivery_cursor = 0

    def _db(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(self.path, timeout=5)
        db.row_factory = sqlite3.Row
        db.execute('CREATE TABLE IF NOT EXISTS deliveries '
                   '(id TEXT PRIMARY KEY, data TEXT NOT NULL, delivered INTEGER NOT NULL DEFAULT 0)')
        return db

    def video_creation_receipts(self, job_ids):
        receipts = {}
        with closing(self._db()) as db:
            for job_id in job_ids:
                row = db.execute(
                    "SELECT delivered, json_extract(data,'$.videoLogId') AS log_id "
                    "FROM deliveries WHERE id=?", (f'video-create:{job_id}',),
                ).fetchone()
                if row:
                    receipts[job_id] = {'delivered': bool(row['delivered']), 'logId': row['log_id']}
        return receipts

    def submit(self, row, context):
        from .usage_log import submit_usage_log

        submit_usage_log(self, row, context)

    def enqueue(self, ident, database, table, data, override, *, image_creation=None):
        delivery = {'database': database, 'table': table, 'data': data, 'overrideExcludedDatabase': override}
        if image_creation is not None:
            delivery['imageCreation'] = image_creation
        payload = json.dumps(delivery, allow_nan=False)
        db = self._db()
        try:
            with db:
                db.execute('INSERT OR IGNORE INTO deliveries(id,data) VALUES(?,?)', (ident, payload))
        finally:
            db.close()

    def has_delivery(self, ident):
        if not self.path.exists():
            return False
        with closing(self._db()) as db:
            return db.execute("SELECT 1 FROM deliveries WHERE id=?", (ident,)).fetchone() is not None

    def pending(self, *, after=0):
        if not self.path.exists():
            return []
        excluded = tuple(sorted(EXCLUDED_USAGE_DATABASES))
        placeholders = ','.join('?' for _ in excluded)
        db = self._db()
        try:
            return [{'id': r['id'], '_queue_sequence': r['queue_sequence'], **json.loads(r['data'])} for r in db.execute(
                "SELECT rowid AS queue_sequence,id,data FROM deliveries WHERE delivered=0 AND rowid>? "
                "AND json_extract(data,'$.data.call_status') IS NOT 'failed' "
                "AND json_type(data,'$.database') = 'text' "
                "AND length(json_extract(data,'$.database')) BETWEEN 1 AND 64 "
                "AND json_extract(data,'$.database') NOT GLOB '*[^A-Za-z0-9_]*' "
                "AND (lower(json_extract(data,'$.database')) NOT IN (" + placeholders + ") "
                "OR json_type(data,'$.overrideExcludedDatabase') = 'true') ORDER BY rowid LIMIT 20",
                (after, *excluded))]
        finally:
            db.close()

    def _link_video_usage(self, item):
        data = item['data']
        if data.get('job_type') != 'shortform_video' or not data.get('raw_usage'):
            return item
        raw = json.loads(data['raw_usage'])
        tracking = raw.get('_tracking') if isinstance(raw, dict) else None
        if not tracking or not tracking.get('execution_job_id'):
            return item
        with closing(self._db()) as db:
            receipt = db.execute(
                "SELECT delivered, json_extract(data,'$.videoLogId') AS log_id FROM deliveries "
                "WHERE id=? AND json_extract(data,'$.database')=? "
                "AND json_extract(data,'$.data.chatbot_id')=?",
                ('video-create:' + tracking['execution_job_id'], item['database'], data['chatbot_id']),
            ).fetchone()
        # Failed videos and historical usage without a completion row retain their production ID.
        if receipt is None:
            return item
        if not receipt['delivered'] or receipt['log_id'] is None:
            raise RuntimeError('video creation log is pending')
        if data.get('job_id') is not None:
            tracking['job_id'] = data['job_id']
        return {**item, 'data': {**data, 'job_id': str(receipt['log_id']),
                'raw_usage': json.dumps(raw, ensure_ascii=False, allow_nan=False, separators=(',', ':'))}}

    def _insert(self, item):
        from .usage_log import insert_usage_log
        from .video_create_log_delivery import VIDEO_CREATE_LOG_TABLE, insert_video_creation

        if not usage_database_allowed(item.get('database'), override=item.get('overrideExcludedDatabase')):
            raise ValueError('unapproved database')
        video_creation = item.get('table') == VIDEO_CREATE_LOG_TABLE
        if not video_creation:
            item = self._link_video_usage(item)
        import pymysql
        conn = pymysql.connect(host=self.config['MARIA_DB_HOST'],
                               port=int(self.config['MARIA_DB_PORT']),
                               user=self.config['MARIA_DB_USER'], password=self.config['MARIA_DB_PASSWORD'],
                               database=item['database'], charset='utf8mb4',
                               connect_timeout=3, read_timeout=5, write_timeout=5)
        lock = 'usage-' + hashlib.sha256((item['database'] + ':' + item['id']).encode()).hexdigest()[:48]
        try:
            with conn.cursor() as cur:
                cur.execute("SET time_zone = '+00:00'")
                cur.execute('SELECT GET_LOCK(%s, 2)', (lock,))
                if cur.fetchone()[0] != 1:
                    raise RuntimeError('usage lock unavailable')
                try:
                    inserted = (insert_video_creation(cur, item, self._db) if video_creation
                                else insert_usage_log(cur, item))
                    if inserted:
                        conn.commit()
                finally:
                    cur.execute('SELECT RELEASE_LOCK(%s)', (lock,))
        finally:
            conn.close()

    async def flush(self):
        from .video_create_log_delivery import VIDEO_CREATE_LOG_TABLE

        async with self._flush_lock:
            try:
                items = self.pending(after=self._delivery_cursor)
                if not items and self._delivery_cursor:
                    self._delivery_cursor = 0
                    items = self.pending()
                for item in items:
                    self._delivery_cursor = item['_queue_sequence']
                    video_creation = item['table'] == VIDEO_CREATE_LOG_TABLE
                    job = (item['id'].removeprefix('video-create:') if video_creation
                           else item['data'].get('job_id') or item['id'])
                    target = ('영상 완료 로그' if video_creation else
                              '이미지 생성 로그' if item.get('imageCreation') else '사용량 DB')
                    try:
                        await asyncio.to_thread(self._insert, item)
                    except Exception as error:
                        logger.warning('[%s] 등록 실패 · 재시도 대기 · job=%s · %s',
                                       target, job, type(error).__name__)
                        continue
                    db = self._db()
                    try:
                        with db:
                            if video_creation:
                                receipt = db.execute(
                                    "UPDATE deliveries SET delivered=1 WHERE id=? RETURNING json_extract(data,'$.videoLogId')",
                                    (item['id'],),
                                ).fetchone()
                            else:
                                db.execute('UPDATE deliveries SET delivered=1 WHERE id=?', (item['id'],))
                    finally:
                        db.close()
                    if video_creation:
                        logger.info('[영상 완료 로그] 백엔드 저장 확인 · job=%s · DB=%s · 행=%s · 실제 모델=%s',
                                    job, item['database'], receipt[0] if receipt else None,
                                    item['data'].get('video_model') or '-')
                    else:
                        logger.info('[%s] 등록 완료 · job=%s', target, job)
            except Exception as error:
                logger.warning('[사용량 DB] 대기열 점검 실패 · %s', type(error).__name__)

    async def run(self):
        while True:
            await self.flush()
            await asyncio.sleep(5)
