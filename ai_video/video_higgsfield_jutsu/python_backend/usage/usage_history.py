"""Durable, read-only console history grouped by the source previs job."""

from contextlib import contextmanager
from itertools import islice
import json
from pathlib import Path
import re
import sqlite3
import time
from threading import Lock

from ..storage.video_paths import VideoJobPaths
from .ai_usage import COLUMNS, MOVIE_SCENARIO, SCENARIO
from ..storage.retention_policy import is_expired
from ..storage.repositories import runtime_base
from ..storage.store import redact
from ..previs.previs_diagnostics import previs_validation_signatures

UUID = r'[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}'


class UsageHistory:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._import_lock = Lock()
        self._legacy_imported = False
        with self.db() as db:
            db.execute('CREATE TABLE IF NOT EXISTS history_jobs(job_id TEXT PRIMARY KEY,data TEXT,created REAL)')
            db.execute('CREATE TABLE IF NOT EXISTS history_usage(id TEXT PRIMARY KEY,job_id TEXT,data TEXT)')
            db.execute('CREATE INDEX IF NOT EXISTS history_usage_job ON history_usage(job_id)')
            db.execute('CREATE TABLE IF NOT EXISTS history_deleted(job_id TEXT PRIMARY KEY)')
            db.execute('CREATE TABLE IF NOT EXISTS history_hidden(job_id TEXT PRIMARY KEY)')
            db.execute('CREATE INDEX IF NOT EXISTS history_created ON history_jobs(created DESC,job_id)')

    @contextmanager
    def db(self):
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def save_previs(self, job, state, *, created=None, kind='job', only_if_missing=False):
        identifier = job.get('id')
        if not isinstance(identifier, str) or not re.fullmatch(UUID, identifier):
            return
        fields = ('previsRequestFingerprint', 'sceneId', 'baseVersion', 'previsMode', 'duration', 'aspect', 'request', 'scenePrompt', 'chatModel', 'sessionId', 'version', 'promptFilter', 'plan', 'workSettings', 'scenarioSessionId', 'productionJobId', 'usageMemberId', 'usageJobId', 'usageDbName', 'usageLogEnabled', 'usageLogOverride', 'requestId', 'directorAttempts', 'unresolvedValidation', 'intentQuality', 'generationOutcome', 'completionStatus', 'requestCompliance', 'pythonValidationWarnings', 'previsFallback')
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            if db.execute('SELECT 1 FROM history_deleted WHERE job_id=?',(identifier,)).fetchone():
                return
            previous = db.execute('SELECT data FROM history_jobs WHERE job_id=?', (identifier,)).fetchone()
            if previous and only_if_missing:
                return
            record = json.loads(previous['data']) if previous else {'jobId':identifier, 'kind':kind}
            record.update({key:job[key] for key in fields if key in job})
            if state in ('completed', 'failed'):
                record['previsValidationSignatures'] = list(previs_validation_signatures(job))
            if (gate := job.get('sceneRenderGate')) is not None:
                record['previsModelHandoff'] = gate.get('status') == 'ready_with_warnings' or any(
                    row.get('passageDetail') for row in gate.get('videoGripDetails', ()))
            record['state'] = state
            if state == 'completed':
                record['previsMediaIndex']=next((i for i,item in enumerate(job.get('media',[]))
                    if item.get('mediaType')=='video/mp4' and item.get('archive')),None)

            db.execute('INSERT INTO history_jobs VALUES(?,?,?) ON CONFLICT(job_id) DO UPDATE SET data=excluded.data',
                       (identifier,json.dumps(redact(record),ensure_ascii=False),created or time.time()))

    def was_deleted(self, job_id):
        with self.db() as db:
            return db.execute('SELECT 1 FROM history_deleted WHERE job_id=?',(job_id,)).fetchone() is not None

    def import_transferred(self, record, usage):
        """Merge a completed remote snapshot without resurrecting deleted jobs."""
        job_id = record['jobId']
        if not re.fullmatch(UUID, job_id) or record.get('state') != 'completed':
            raise ValueError('완료된 프리비즈 History 레코드가 아닙니다.')
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            if db.execute('SELECT 1 FROM history_deleted WHERE job_id=?',(job_id,)).fetchone():
                return False
            db.execute('INSERT INTO history_jobs VALUES(?,?,?) ON CONFLICT(job_id) DO UPDATE SET data=excluded.data',
                       (job_id, json.dumps(redact(record),ensure_ascii=False), float(record['createdAt'])))
            for row in usage:
                if isinstance(row, dict) and isinstance(row.get('id'), str):
                    db.execute('INSERT OR IGNORE INTO history_usage VALUES(?,?,?)',
                               (row['id'], job_id, json.dumps(redact(row,usage=True),ensure_ascii=False)))
        return True

    def latest_session_submission(self, session_id):
        with self.db() as db:
            row=db.execute("SELECT data,created FROM history_jobs WHERE json_extract(data,'$.sessionId')=? "
                           "ORDER BY created DESC,rowid DESC LIMIT 1",(session_id,)).fetchone()
        return {**json.loads(row['data']),'createdAt':row['created']} if row else None

    def latest_completed_session_job(self, session_id):
        """Recover revision provenance after process-local state is lost."""
        with self.db() as db:
            row=db.execute("SELECT job_id FROM history_jobs WHERE json_extract(data,'$.sessionId')=? "
                           "AND json_extract(data,'$.state')='completed' ORDER BY created DESC LIMIT 1",
                           (session_id,)).fetchone()
        return row['job_id'] if row else None

    def recent_previs_validation_signatures(self, session_id, current_job_id):
        with self.db() as db:
            rows = db.execute(
                """SELECT job_id, json_extract(data, '$.previsValidationSignatures') AS signatures
                   FROM history_jobs
                   WHERE json_extract(data, '$.sessionId') = ? AND job_id != ?
                     AND json_extract(data, '$.previsValidationSignatures[0]') IS NOT NULL
                   ORDER BY created DESC LIMIT 30""", (session_id, current_job_id),
            ).fetchall()
        matches = {}
        for row in rows:
            for signature in json.loads(row['signatures']):
                matches.setdefault(signature, row['job_id'])
        return matches

    def record_usage(self, job_id, row):
        if not isinstance(row, dict) or not isinstance(row.get('id'),str):
            return
        value = redact({key:row.get(key) for key in COLUMNS},usage=True)
        value['job_id'] = job_id
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            if db.execute('SELECT 1 FROM history_deleted WHERE job_id=?',(job_id,)).fetchone():
                return
            db.execute('INSERT INTO history_usage VALUES(?,?,?) ON CONFLICT(id) DO UPDATE SET data=excluded.data',
                       (row['id'],job_id,json.dumps(value,ensure_ascii=False)))

    def delete(self, job_id):
        self.delete_many((job_id,))

    def delete_many(self, job_ids):
        rows = [(job_id,) for job_id in job_ids]
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            db.executemany('INSERT OR IGNORE INTO history_deleted VALUES(?)', rows)
            db.executemany('DELETE FROM history_usage WHERE job_id=?', rows)
            db.executemany('DELETE FROM history_jobs WHERE job_id=?', rows)
            db.executemany('DELETE FROM history_hidden WHERE job_id=?', rows)

    def set_note(self, job_id, note):
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT data FROM history_jobs WHERE job_id=?', (job_id,)).fetchone()
            if row is None:
                return False
            record = json.loads(row['data'])
            record['note'] = note
            db.execute('UPDATE history_jobs SET data=? WHERE job_id=?',
                       (json.dumps(record, ensure_ascii=False), job_id))
        return True

    def set_hidden(self, job_id, hidden):
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            if not db.execute('SELECT 1 FROM history_jobs WHERE job_id=?',(job_id,)).fetchone():
                return False
            if hidden:
                db.execute('INSERT OR IGNORE INTO history_hidden VALUES(?)',(job_id,))
            else:
                db.execute('DELETE FROM history_hidden WHERE job_id=?',(job_id,))
        return True

    def get(self, job_id):
        with self.db() as db:
            row = db.execute('SELECT data,created FROM history_jobs WHERE job_id=?',(job_id,)).fetchone()
        return {**json.loads(row['data']),'createdAt':row['created']} if row else None

    def usage(self, job_id):
        with self.db() as db:
            rows = db.execute('SELECT data FROM history_usage WHERE job_id=? ORDER BY rowid',(job_id,)).fetchall()
        return [json.loads(row['data']) for row in rows]

    def sync(self, service, manager):
        with self._import_lock:
            if not self._legacy_imported:
                self._import_legacy(service, manager)
                self._legacy_imported = True

    def _import_legacy(self, service, manager):
        # Existing archive snapshots recover old prompts even after process-local chats disappear.
        storage_root = runtime_base(service.root)
        for directory, kind, pattern in ((storage_root/'runtime/archive','job','scene-*.json'),
                                         (storage_root/'runtime/recovered','recovered','*.json')):
            for path in directory.glob(pattern):
                identifier = path.stem.removeprefix('scene-')
                if path.is_symlink() or not re.fullmatch(UUID,identifier):
                    continue
                try:
                    data = json.loads(path.read_text(encoding='utf-8-sig'))
                    self.save_previs({'id':identifier,**{k:data[k] for k in ('request','scenePrompt','plan','productionJobId','usageJobId','scenarioSessionId','workSettings','usageDbName') if k in data}},
                                     'completed',created=path.stat().st_mtime,kind=kind,only_if_missing=True)
                except (ValueError,OSError,TypeError):
                    continue
        jobs, events = service.store.history_snapshot()
        for identifier,state,data in jobs:
            self.save_previs({**data,'id':identifier},state)
        for identifier,value in events:
            self.record_usage(identifier,value)
        videos = manager.store.all_jobs()
        for video in videos:
            self.record_video_source(video)

    def record_video_source(self, video):
        source = video['source']
        kind = 'uploaded' if source.get('uploadedId') else 'recovered' if source.get('recoveredId') else 'job'
        self.save_previs({'id':self.source_id(video),'scenePrompt':video['options'].get('scenePrompt','')},
                         'archived',created=video['created'],kind=kind,only_if_missing=True)

    def media(self, record, service, manager):
        identifier = record['jobId']
        result = []
        if record.get('kind') == 'uploaded':
            try:
                value,path = manager.previs.get(identifier)
                if path.is_file() and not is_expired(value['expiresAt']):
                    result.append({'url':value['videoUrl'],'expiresAt':value['expiresAt']})
            except (ValueError,OSError,RuntimeError,AttributeError,KeyError):
                pass
            return result
        directory = runtime_base(service.root) / ('runtime/recovered' if record.get('kind')=='recovered' else 'runtime/archive')
        pattern = identifier+'.mp4' if record.get('kind')=='recovered' else identifier+'-*.mp4'
        for path in directory.glob(pattern):
            match = re.fullmatch(identifier+r'-(\d+)\.mp4',path.name)
            if record.get('kind')!='recovered' and not match:
                continue
            if path.is_symlink() or not path.is_file():
                continue
            index = int(match[1]) if match else 0
            key = 'recovered-'+identifier+'-mp4' if record.get('kind')=='recovered' else f'{identifier}-{index}'
            asset = service.archive.record(key)
            try:
                expires = asset['expiresAt'] if asset else None
            except FileNotFoundError:
                continue
            if not is_expired(expires):
                url = '/api/recovered/'+path.name if record.get('kind')=='recovered' else f'/api/jobs/{identifier}/media/{index}'
                result.append({'url':url,'expiresAt':expires,'index':index})
        return result

    def video_summary(self, video, service):
        path = VideoJobPaths(runtime_base(service.root), video['id']).result
        asset = service.archive.record('wan-' + video['id'])
        expires = asset['expiresAt'] if asset else None
        available = video['state']=='completed' and path.is_file() and not path.is_symlink() and not is_expired(expires)
        options = video.get('options') or {}
        return {'id':video['id'],'state':video['state'],'createdAt':video['created'],
                'job_id':options.get('productionJobId') or options.get('usageJobId') or self.source_id(video) or video['id'],
                'videoUrl':'/api/video/jobs/'+video['id']+'/video' if available else None,
                'expiresAt':expires}

    @staticmethod
    def source_id(video):
        source = video['source']
        return source.get('jobId') or source.get('uploadedId') or source.get('recoveredId')

    def list_records(self, service, manager, *, offset=0, limit=20, hidden=False, without_completed_video=False):
        self.sync(service,manager)
        query = ('SELECT job_id,data,created FROM history_jobs WHERE '
                 'EXISTS(SELECT 1 FROM history_hidden h WHERE h.job_id=history_jobs.job_id)=? '
                 'ORDER BY created DESC,job_id')
        with self.db() as db:
            if without_completed_video:
                cursor = db.execute(query, (int(hidden),))
                matches = self._rows_without_completed_video(cursor, manager)
                rows = list(islice(matches, offset, offset + limit + 1))
            else:
                rows = db.execute(query + ' LIMIT ? OFFSET ?', (int(hidden), limit + 1, offset)).fetchall()
        videos = manager.store.for_sources([row['job_id'] for row in rows[:limit]])
        items = []
        for row in rows[:limit]:
            record = {**json.loads(row['data']), 'createdAt':row['created']}
            record['job_id'] = record.get('productionJobId') or record.get('usageJobId') or record['jobId']
            record['hidden'] = hidden
            record.pop('promptFilter',None)
            plan = record.pop('plan',None)
            record['appliedPrompt'] = plan.get('prompt_markdown') if isinstance(plan,dict) else None
            record['previs'] = self.media(record,service,manager)
            record['videos'] = [self.video_summary(v, service) for v in videos
                                if self.source_id(v) == record['jobId'] and self._retained_completed_video(v)]
            items.append(record)
        return {'items':items,'nextOffset':offset+limit if len(rows)>limit else None}

    @staticmethod
    def _retained_completed_video(video):
        return video['state'] == 'completed' and not video['metadata'].get('outputDeleted')

    def _rows_without_completed_video(self, cursor, manager):
        while rows := cursor.fetchmany(100):
            completed_sources = {self.source_id(video) for video in manager.store.for_sources(
                [row['job_id'] for row in rows]) if self._retained_completed_video(video)}
            yield from (row for row in rows if row['job_id'] not in completed_sources)

    def production_details(self, job_id, service, manager, *, tenant=None):
        self.sync(service, manager)
        with self.db() as db:
            rows = db.execute(
                "SELECT data,created FROM history_jobs WHERE "
                "COALESCE(NULLIF(json_extract(data,'$.productionJobId'),''),"
                "NULLIF(json_extract(data,'$.usageJobId'),''),job_id)=? ORDER BY created", (job_id,),
            ).fetchall()
        previs = [{**json.loads(row['data']), 'createdAt': row['created']} for row in rows]

        def visible(settings):
            database = settings.get('usageDbName') or (settings.get('workSettings') or {}).get('db_name')
            return tenant is None or database == tenant

        previs = [record for record in previs if visible(record)]
        previs_by_id = {record['jobId']: record for record in previs}
        videos = {video['id']: video for video in manager.store.for_production(job_id) if visible(video['options'])}
        for video in manager.store.for_sources(list(previs_by_id)):
            options = video['options']
            if video['id'] in videos or options.get('productionJobId') or options.get('usageJobId') or not visible(options):
                continue
            parent = previs_by_id[self.source_id(video)]
            parent_settings = parent.get('workSettings') or {}
            video_settings = options.get('workSettings') or {}
            parent_db = parent.get('usageDbName') or parent_settings.get('db_name')
            video_db = options.get('usageDbName') or video_settings.get('db_name')
            if parent_db and video_db and parent_db != video_db:
                continue
            if (parent_settings.get('chatbotid') and video_settings.get('chatbotid')
                    and parent_settings['chatbotid'] != video_settings['chatbotid']):
                continue
            videos[video['id']] = video

        scenario = None
        scenario_sessions = dict.fromkeys([job_id, *(row.get('scenarioSessionId') for row in previs)])
        for session_id in scenario_sessions:
            if not session_id:
                continue
            try:
                saved = service.scenarios.get(session_id)
            except (OSError, ValueError, AttributeError):
                continue
            if saved.get('job_id') == job_id and visible({'workSettings': saved.get('settings')}):
                scenario = {'title': redact(saved.get('title')), 'summary': redact(saved.get('summary')),
                            'sessionId': session_id, 'sceneCount': len(saved.get('scenes') or ())}
                break
        if not (scenario or previs or videos):
            return None

        def unique_usage(rows):
            return list({row['id']: row for row in rows if row.get('id')}.values())

        def token_total(rows):
            values = [row.get('total_tokens') for row in rows if type(row.get('total_tokens')) is int]
            return sum(values) if values else None

        scenario_usage = unique_usage(row for row in self.usage(job_id)
                                     if scenario and row.get('job_type') in (SCENARIO, MOVIE_SCENARIO))
        previs_rows = []
        all_usage = list(scenario_usage)
        for record in previs:
            rows = unique_usage(row for row in self.usage(record['jobId'])
                                if row.get('job_type') not in (SCENARIO, MOVIE_SCENARIO))
            all_usage.extend(rows)
            previs_rows.append({**{key: record.get(key) for key in
                                  ('jobId', 'sceneId', 'version', 'state', 'createdAt')},
                                'media': self.media(record, service, manager), 'totalTokens': token_total(rows)})
        database = getattr(service, 'usage_database', None)
        receipts = database.video_creation_receipts(videos) if database else {}
        from ..video.models import effective_video_options
        video_rows = []
        for video in sorted(videos.values(), key=lambda item: item['created']):
            if video['metadata'].get('outputDeleted'):
                continue
            rows = unique_usage(video['metadata'].get('ai_usage', ()))
            all_usage.extend(rows)
            effective = effective_video_options(video)
            video_rows.append({**self.video_summary(video, service), 'source': video['source'],
                               'model': effective.get('model'), 'provider': effective.get('provider'),
                               'totalTokens': token_total(rows), 'completionLog': receipts.get(video['id'])})
        if scenario:
            scenario['totalTokens'] = token_total(scenario_usage)
        return {'job_id': job_id, 'scenario': scenario, 'previs': previs_rows, 'videos': video_rows,
                'totalTokens': token_total(unique_usage(all_usage))}

    def details(self, job_id, service, manager):
        self.sync(service,manager)
        record = self.get(job_id)
        if record is None:
            return None
        usage = self.usage(job_id)
        associated = []
        for video in manager.store.for_source(job_id):
            rows = [{key:row.get(key) for key in COLUMNS} for row in video['metadata'].get('ai_usage',[])]
            rows = redact(rows,usage=True)
            usage.extend(rows)
            associated.append({'job_id':video['id'],'state':video['state'],'source':video['source'],
                               'prompt':video['options'].get('prompt'),
                               'submitted_prompt':video['metadata'].get('submittedPrompt'),'ai_usage':rows})
        return redact({'job_id':job_id,'columns':list(COLUMNS),'ai_usage':usage,
                       'previs':record,'videos':associated},usage=True)
