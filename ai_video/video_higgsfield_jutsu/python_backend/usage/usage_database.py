"""Shared database connection and durable outbox for generation logs."""
import asyncio
from contextlib import closing
import hashlib
import json
import logging
import math
import re
import sqlite3

from .ai_usage import MOVIE_CLIP, MOVIE_SCENARIO, SCENARIO, VIDEO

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


def insert_log_row(cursor, table, data, *, use_kst_insert_time=False):
    columns = ','.join('`' + key + '`' for key in data)
    placeholders = ','.join(['%s'] * len(data))
    if use_kst_insert_time:
        columns += ',`created_at`'
        placeholders += ',CURRENT_TIMESTAMP(3)'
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

    def _usage_table(self):
        from .usage_log import USAGE_LOG_TABLE

        table = self.config.get('AI_USAGE_TABLE_NAME', USAGE_LOG_TABLE)
        if not re.fullmatch(r'[A-Za-z0-9_]+', table):
            raise ValueError('invalid usage table')
        return table

    def _has_completed_video_for_previs(self, cursor, item, previs_id):
        database, chatbot = item['database'], item['data']['chatbot_id']
        table = self._usage_table()
        cursor.execute(
            f"SELECT 1 FROM `{table}` usage_log "
            "JOIN chatbot_video_create_log video_log ON video_log.log_id=CAST(usage_log.job_id AS UNSIGNED) "
            "WHERE usage_log.chatbot_id=%s AND video_log.chatbot_id=%s "
            "AND usage_log.job_type IN ('shortform_video','movie_clip') AND usage_log.job_id REGEXP '^[0-9]+$' "
            "AND IF(JSON_VALID(usage_log.raw_usage), "
            "JSON_UNQUOTE(JSON_EXTRACT(usage_log.raw_usage, '$._tracking.source_job_id')), NULL)=%s "
            "AND IF(JSON_VALID(usage_log.raw_usage), "
            "JSON_UNQUOTE(JSON_EXTRACT(usage_log.raw_usage, '$._tracking.execution_job_id')), NULL)<>%s LIMIT 1",
            (chatbot, chatbot, previs_id, item['id'].removeprefix('video-create:')),
        )
        if cursor.fetchone() is not None:
            return True

        # The video log commits before its usage rows. The shared outbox receipt covers that window.
        with closing(self._db()) as db:
            receipts = db.execute(
                "SELECT json_extract(data,'$.videoLogId') FROM deliveries "
                "WHERE id<>? AND json_extract(data,'$.database')=? "
                "AND json_extract(data,'$.data.chatbot_id')=? "
                "AND json_extract(data,'$.videoSource.previsJobId')=? "
                "AND json_extract(data,'$.videoLogId') IS NOT NULL",
                (item['id'], database, chatbot, previs_id),
            ).fetchall()
        for (log_id,) in receipts:
            # A receipt can exist before a failed MariaDB commit.
            cursor.execute("SELECT 1 FROM chatbot_video_create_log WHERE chatbot_id=%s AND log_id=%s",
                           (chatbot, log_id))
            if cursor.fetchone() is not None:
                return True
        return False

    def upstream_video_tokens(self, cursor, item):
        scope = item.get('videoSource') or {}
        previs_id = scope.get('previsJobId')
        if not previs_id or self._has_completed_video_for_previs(cursor, item, previs_id):
            return None
        scenario_id = scope.get('scenarioJobId')
        production_id = scope.get('productionJobId') or previs_id
        chatbot = item['data']['chatbot_id']
        ids = tuple(dict.fromkeys(key for key in (production_id, previs_id, scenario_id) if key))
        table = self._usage_table()

        def selected(job_id, job_type, execution_id):
            if job_type in (SCENARIO, MOVIE_SCENARIO):
                return job_id == scenario_id
            return execution_id == previs_id or (not execution_id and job_id == previs_id)

        # Read the queue first so a receipt committed during the SQL read is counted once.
        sqlite_params = ','.join('?' for _ in ids)
        with closing(self._db()) as db:
            queued = {
                receipt_id: int(tokens) for receipt_id, tokens, job_id, job_type, execution_id in db.execute(
                    "SELECT id, json_extract(data,'$.data.total_tokens'), json_extract(data,'$.data.job_id'), "
                    "json_extract(data,'$.data.job_type'), "
                    "json_extract(json_extract(data,'$.data.raw_usage'),'$._tracking.execution_job_id') "
                    "FROM deliveries WHERE json_extract(data,'$.database')=? "
                    "AND json_extract(data,'$.data.chatbot_id')=? "
                    f"AND json_extract(data,'$.data.job_id') IN ({sqlite_params}) "
                    "AND json_extract(data,'$.data.job_type') IN ('shortform_scenario','shortform_previs','movie_scenario','movie_clip') "
                    "AND json_extract(data,'$.data.call_status')='success' "
                    "AND json_extract(data,'$.data.total_tokens') IS NOT NULL",
                    (item['database'], chatbot, *ids),
                ) if selected(job_id, job_type, execution_id)
            }
        sql_params = ','.join('%s' for _ in ids)
        cursor.execute(
            "SELECT id,total_tokens,job_id,job_type,CASE WHEN JSON_VALID(raw_usage) THEN "
            "JSON_UNQUOTE(JSON_EXTRACT(raw_usage,'$._tracking.execution_job_id')) END, "
            "CASE WHEN JSON_VALID(raw_usage) THEN JSON_UNQUOTE(JSON_EXTRACT(raw_usage,'$._tracking.usage_id')) END "
            f"FROM `{table}` WHERE chatbot_id=%s AND job_id IN ({sql_params}) "
            "AND job_type IN ('shortform_scenario','shortform_previs','movie_scenario','movie_clip') "
            "AND call_status='success' AND total_tokens IS NOT NULL",
            (chatbot, *ids),
        )
        for row_id, tokens, job_id, job_type, execution_id, receipt_id in cursor.fetchall():
            if selected(job_id, job_type, execution_id):
                queued[receipt_id or ('persisted', row_id)] = int(tokens)
        return sum(queued.values()) if queued else None

    def submit(self, row, context):
        from .usage_log import submit_usage_log

        submit_usage_log(self, row, context)

    def enqueue(self, ident, database, table, data, override, *, image_creation=None,
                video_source=None):
        delivery = {'database': database, 'table': table, 'data': data, 'overrideExcludedDatabase': override}
        if image_creation is not None:
            delivery['imageCreation'] = image_creation
        if video_source:
            delivery['videoSource'] = video_source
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
        if data.get('job_type') not in (VIDEO, MOVIE_CLIP) or not data.get('raw_usage'):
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
        previs_id = (item.get('videoSource') or {}).get('previsJobId') if video_creation else None
        lock_scope = (json.dumps(['video-source', item['database'], item['data']['chatbot_id'], previs_id])
                      if previs_id else item['database'] + ':' + item['id'])
        lock = 'usage-' + hashlib.sha256(lock_scope.encode()).hexdigest()[:48]
        try:
            with conn.cursor() as cur:
                # DATETIME stores wall time, while TIMESTAMP uses this session offset.
                cur.execute("SET time_zone = '+09:00'")
                cur.execute('SELECT GET_LOCK(%s, 2)', (lock,))
                if cur.fetchone()[0] != 1:
                    raise RuntimeError('usage lock unavailable')
                try:
                    if previs_id:
                        upstream = self.upstream_video_tokens(cur, item)
                        if upstream is not None:
                            video_tokens = int(item['data'].get('token') or 0)
                            item = {**item, 'data': {**item['data'], 'token': str(upstream + video_tokens)}}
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
