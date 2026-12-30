"""History-owned local media lifecycle. Planning is read-only; deletion is explicit."""

import json
import os
from pathlib import Path
import re
import time
from threading import RLock

from .video_paths import VideoJobPaths
from .repositories import runtime_base

IDENTIFIER = re.compile(r'[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}')
GRACE_SECONDS = 24 * 60 * 60
TERMINAL = {'completed', 'failed', 'archived'}
LIFECYCLE_LOCK = RLock()


def _linked(path):
    # Python 3.11 on the deployment image has no Path.is_junction().
    try:
        return path.is_symlink() or bool(getattr(path.lstat(), 'st_file_attributes', 0) & 0x400)
    except FileNotFoundError:
        return False


class CleanupBusy(RuntimeError):
    pass


class CleanupChanged(RuntimeError):
    pass


class CleanupFailed(RuntimeError):
    pass


class RuntimeCleanup:
    def __init__(self, service, manager):
        self.service = service
        self.manager = manager
        self.root = runtime_base(service.root).resolve() / 'runtime'

    def cleanup_shared_assets(self):
        def active_ids():
            # Read under the asset lock, including queued and interrupted work.
            active = [job for job in self.manager.store.all_jobs() if job['state'] not in TERMINAL]
            identifiers, _ = self._references(active)
            return identifiers
        return self.manager.assets.cleanup_shared(active_ids)

    def _idle(self):
        jobs, _ = self.service.store.history_snapshot()
        videos = self.manager.store.all_jobs()
        if any(state not in TERMINAL for _, state, _ in jobs) or any(
            video['state'] not in TERMINAL for video in videos
        ):
            raise CleanupBusy('진행 중인 생성 작업이 있습니다. 완료 후 다시 삭제·정리하세요.')
        return jobs, videos

    def _records(self):
        records = []
        for hidden in (False, True):
            offset = 0
            while True:
                page = self.service.usage_history.list_records(
                    self.service, self.manager, offset=offset, limit=100, hidden=hidden)
                records.extend(page['items'])
                offset = page.get('nextOffset')
                if offset is None:
                    break
        return records

    def _safe(self, relative):
        value = Path(relative)
        if value.is_absolute() or '..' in value.parts or not value.parts:
            raise ValueError('runtime 상대 경로가 올바르지 않습니다.')
        if _linked(self.root):
            raise ValueError('runtime 링크 경로는 정리하지 않습니다.')
        path = self.root
        for part in value.parts:
            path = path / part
            if _linked(path):
                raise ValueError('링크 경로는 정리하지 않습니다.')
        if not path.resolve().is_relative_to(self.root):
            raise ValueError('runtime 외부 경로는 정리하지 않습니다.')
        return path

    @staticmethod
    def _eligible(relative):
        parts = relative.parts
        if not parts:
            return False
        if parts[0] in {'archive', 'recovered'}:
            return len(parts) == 2 and bool(IDENTIFIER.search(parts[1])) and relative.suffix in {
                '.mp4', '.blend', '.json', '.part'}
        if parts[0] in {'video', 'wan', 'wan-inputs'}:
            return len(parts) > 2 and bool(IDENTIFIER.fullmatch(parts[1]))
        if parts[0] == 'data':
            return len(parts) > 2 and (
                parts[1] == 'wan-assets' and bool(IDENTIFIER.match(parts[2]))
                or parts[1] == 'remote-executions' and bool(IDENTIFIER.match(parts[2]))
                or parts[1] == 'scenario-sessions' and bool(IDENTIFIER.fullmatch(relative.stem)) and relative.suffix == '.json')
        if parts[0] == 'local-state':
            return len(parts) > 1 and parts[1] not in {
                'history.json', 'previs.json', 'media.json', 'videos.json',
                'history.json.lock', 'previs.json.lock', 'media.json.lock', 'videos.json.lock'
            } and relative.suffix not in {'.log', '.lock'}
        return parts[0].startswith(('aa-', 'am-', 'auth-', 'asset-link-', 'consistency-',
                                    'delivery-', 'diagnostic-', 'diag-', 'generation-', 'prompt-',
                                    'shot-boundary-', 'validation-', 'voice-', 'analysis-', 'review-', 'structured-', 'stage-replay-', 'job-transfer-',
                                    'mapping-check-', 'adapter-recovery-tests-')) or parts[0] in {
            'optimization-tests', 'previs-reviews', 'diagnostics',
            'server-correction-review', 'shared-environment-review'}

    def _files(self, *, mp4_only=False):
        if not self.root.exists():
            return
        # os.walk does not follow symlinks; explicitly prune Windows junctions too.
        for parent, directories, filenames in os.walk(self.root, followlinks=False):
            directories[:] = [name for name in directories if not _linked(Path(parent)/name)]
            for name in filenames:
                if mp4_only and not name.lower().endswith('.mp4'):
                    continue
                relative = (Path(parent)/name).relative_to(self.root)
                if self._eligible(relative):
                    try:
                        path = self._safe(relative)
                    except ValueError:
                        continue
                    if path.is_file():
                        if relative.parts[:2] == ('data', 'wan-assets'):
                            metadata = path.with_suffix('.json')
                            try:
                                value = json.loads(metadata.read_text(encoding='utf-8'))
                                if not isinstance(value, dict) or value.get('sourceKind') == 'shared_stylesheet':
                                    continue  # Managed by the seven-day policy, including provenance.
                            except (OSError, ValueError):
                                continue  # Unknown ownership must not be guessed.
                        yield relative, path

    def _references(self, values):
        ids, paths = set(), set()
        def visit(value):
            if isinstance(value, dict):
                for item in value.values():
                    visit(item)
            elif isinstance(value, (list, tuple)):
                for item in value:
                    visit(item)
            elif isinstance(value, str):
                ids.update(IDENTIFIER.findall(value.lower()))
                candidate = value.replace('\\', '/')
                if candidate.startswith('http:') or candidate.startswith('https:'):
                    return
                marker = candidate.find('runtime/')
                if marker >= 0:
                    relative = Path(candidate[marker+8:])
                    try:
                        self._safe(relative)
                    except ValueError:
                        return
                    paths.add(relative.as_posix())
        visit(values)
        # Follow stored scene/checkpoint dependencies; never traverse arbitrary metadata paths.
        read = set()
        while ids - read:
            pending = ids - read
            read.update(pending)
            for identifier in pending:
                for relative in (f'archive/scene-{identifier}.json', f'recovered/{identifier}.json',
                                 f'data/remote-executions/{identifier}.json',
                                 f'data/scenario-sessions/{identifier}.json'):
                    path = self._safe(relative)
                    if path.is_file():
                        # Corrupt retained metadata must stop cleanup rather than lose dependencies.
                        visit(json.loads(path.read_text(encoding='utf-8-sig')))
        return ids, paths

    @staticmethod
    def _protected(relative, ids, paths):
        text = relative.as_posix()
        return bool(set(IDENTIFIER.findall(text)) & ids) or any(
            text == path or text.startswith(path.rstrip('/')+'/') for path in paths)

    def plan(self, *, delete_job_id=None, delete_job_ids=(), now=None, grace_seconds=GRACE_SECONDS,
             retain=(), mp4_only=False):
        with LIFECYCLE_LOCK:
            selected_ids = set(delete_job_ids)
            if delete_job_id is not None:
                selected_ids.add(delete_job_id)
            if any(not IDENTIFIER.fullmatch(identifier) for identifier in selected_ids):
                raise ValueError('작업 ID 형식이 올바르지 않습니다.')
            jobs, videos = self._idle()
            records = self._records()
            kept = [r for r in records if r['jobId'] not in selected_ids]
            kept_ids = {r['jobId'] for r in kept}
            owned = selected_ids | {v['id'] for v in videos if self._history_id(v) in selected_ids}
            kept_videos = [v for v in videos if v['id'] not in owned and (
                selected_ids or self._history_id(v) in kept_ids or self._source_id(v) in kept_ids
            )]
            stored = [self.service.usage_history.get(r['jobId']) for r in kept] if hasattr(self.service.usage_history, 'get') else []
            keep_values = [kept, stored, kept_videos, [job for ident, _, job in jobs if ident in kept_ids], retain]
            protected_ids, protected_paths = self._references(keep_values)
            selected_videos = [v for v in videos if v['id'] in owned]
            # A retained video can keep its source files even if that source has its own selected history row.
            published = [] if mp4_only else self._published_files(
                [v for v in selected_videos if v['id'] not in protected_ids])
            selected_records = [r for r in records if r['jobId'] in selected_ids]
            if hasattr(self.service.usage_history, 'get'):
                selected_records.extend(self.service.usage_history.get(identifier) for identifier in selected_ids)
            owned_assets, _ = self._references([selected_videos, selected_records]) if selected_ids else (set(), set())
            current = time.time() if now is None else now
            files = []
            for relative, path in self._files(mp4_only=mp4_only):
                if self._protected(relative, protected_ids, protected_paths):
                    continue
                path_ids = set(IDENTIFIER.findall(relative.as_posix()))
                if selected_ids:
                    targeted = bool(path_ids & owned) or (
                        relative.parts[:2] in {('data', 'wan-assets'), ('data', 'scenario-sessions')} and bool(path_ids & owned_assets))
                    if not targeted:
                        continue
                stat = path.stat()
                if not selected_ids and stat.st_mtime > current - grace_seconds:
                    continue
                files.append({'path':relative.as_posix(), 'size':stat.st_size, 'mtimeNs':stat.st_mtime_ns})
            return {'jobId':delete_job_id, 'jobIds':sorted(selected_ids), 'ownedIds':sorted(owned),
                    'files':files, 'publishedFiles':published, 'filesPlanned':len(files) + len(published),
                    'bytesPlanned':sum(item['size'] for item in files + published),
                    'historyRecordsKept':len(kept), 'graceSeconds':grace_seconds,
                    'protectedIds':sorted(protected_ids), 'protectedPaths':sorted(protected_paths),
                    **({'mp4Only': True} if mp4_only else {})}

    def _published_files(self, videos):
        config = getattr(self.service, 'config', {})
        if config.get('PREVIS_STORAGE_MODE') != 'server':
            return []
        from ..usage.usage_registration import video_usage_scope
        from ..usage.video_create_log_images import published_job_files

        files = {}
        for video in videos:
            options = video.get('options') or {}
            _, scope = video_usage_scope(self.service, video['source'], options)
            db_name, chatbot_id = scope.get('db_name'), scope.get('chatbotid')
            if not db_name or not chatbot_id:
                continue
            for relative, path in published_job_files(config, db_name, chatbot_id, video['id']):
                stat = path.stat()
                name = relative.as_posix()
                files[name] = {'path': name, 'size': stat.st_size, 'mtimeNs': stat.st_mtime_ns}
        return list(files.values())

    @classmethod
    def _history_id(cls, video):
        options = video.get('options') or {}
        return options.get('productionJobId') or options.get('usageJobId') or cls._source_id(video) or video['id']

    @staticmethod
    def _source_id(video):
        source = video['source']
        return source.get('jobId') or source.get('uploadedId') or source.get('recoveredId')

    def apply(self, plan, *, retain=()):
        with LIFECYCLE_LOCK:
            self._idle()
            # Recompute from live History; never accept arbitrary client-supplied file lists.
            current = self.plan(delete_job_id=plan.get('jobId'), delete_job_ids=plan.get('jobIds', ()),
                                grace_seconds=plan.get('graceSeconds', GRACE_SECONDS), retain=retain,
                                mp4_only=plan.get('mp4Only') is True)
            allowed = {item['path']:item for item in current['files']}
            paths = []
            for item in plan['files']:
                path = self._safe(item['path'])
                if not self._eligible(Path(item['path'])):
                    raise ValueError('정리 대상이 아닌 경로입니다.')
                if not path.exists():
                    continue  # idempotent retry after partial completion
                if allowed.get(item['path']) != item:
                    raise CleanupChanged('파일 또는 History 참조가 변경되었습니다. 다시 확인하세요.')
                paths.append((item, path, False))
            from ..usage.video_create_log_images import _upload_path

            published = {item['path']: item for item in current['publishedFiles']}
            planned_published = plan.get('publishedFiles', ())
            if current['jobIds'] and (allowed.keys() - {item['path'] for item in plan['files']}
                                      or published.keys() - {item['path'] for item in planned_published}):
                raise CleanupChanged('새로 저장된 파일이 있습니다. 다시 확인하세요.')
            published_paths = []
            for item in planned_published:
                path = _upload_path(self.service.config, Path(item['path']))
                if not path.exists():
                    continue
                if published.get(item['path']) != item:
                    raise CleanupChanged('게시 파일 또는 History 참조가 변경되었습니다. 다시 확인하세요.')
                published_paths.append((item, path, True))
            removed, byte_count, failures = [], 0, []
            published_removed = 0
            for index, (item, path, is_published) in enumerate(published_paths + paths):
                if index == len(published_paths) and failures:
                    break  # Keep source data available for resolving the tenant on retry.
                if index % 32 == 0:
                    self._idle()
                try:
                    stat = path.stat()
                    if stat.st_size != item['size'] or stat.st_mtime_ns != item['mtimeNs']:
                        raise CleanupChanged('정리 중 파일이 변경되었습니다. 다시 확인하세요.')
                    path.unlink()
                    if is_published:
                        published_removed += 1
                    else:
                        removed.append('runtime/' + item['path'])
                    byte_count += item['size']
                except FileNotFoundError:
                    continue
                except OSError:
                    failures.append(item['path'])
            self.service.archive.forget_paths(removed)
            if failures:
                raise CleanupFailed('파일 삭제를 완료하지 못했습니다. 파일 사용 종료 후 다시 시도하세요: '
                                    + ', '.join(failures[:5]))
            # Only remove empty output directories; never recurse through deletion targets.
            for _, path, is_published in reversed(paths):
                if is_published:
                    continue
                parent = path.parent
                while parent != self.root and parent not in {
                    self.root/'data', self.root/'archive', self.root/'recovered', self.root/'video', self.root/'wan', self.root/'wan-inputs'}:
                    try:
                        parent.rmdir()
                    except OSError:
                        break
                    parent = parent.parent
            # Remove pre-existing empty test/output folders as well, without following links.
            directories_removed = 0
            owned_directories = set(current['ownedIds'])
            protected_ids = set(current['protectedIds'])
            protected_paths = set(current['protectedPaths'])
            directory_candidates = []
            if not current.get('mp4Only'):
                for parent, directories, _ in os.walk(self.root, followlinks=False):
                    directories[:] = [name for name in directories if not _linked(Path(parent)/name)]
                    directory_candidates.append((parent, list(directories)))
            for parent, directories in reversed(directory_candidates):
                for name in directories:
                    path = Path(parent)/name
                    if _linked(path):
                        continue
                    relative = path.relative_to(self.root)
                    if not self._eligible(relative/'cleanup-marker.json'):
                        continue
                    if owned_directories and not (set(IDENTIFIER.findall(relative.as_posix())) & owned_directories):
                        continue
                    if self._protected(relative, protected_ids, protected_paths):
                        continue
                    try:
                        self._safe(relative).rmdir()
                        directories_removed += 1
                    except OSError:
                        pass
            return {'filesDeleted':len(removed) + published_removed, 'bytesDeleted':byte_count,
                    'publishedFilesDeleted': published_removed,
                    'emptyDirectoriesDeleted':directories_removed}

    def delete_generated_videos(self, video_ids):
        """Remove selected final MP4s, keeping their source records and usage."""
        deleted, failed = [], []
        with LIFECYCLE_LOCK:
            for video_id in dict.fromkeys(video_ids):
                video = self.manager.store.get(video_id)
                if video is None or video['state'] != 'completed':
                    failed.append({'id': video_id, 'detail': '완료된 영상 작업을 찾을 수 없습니다.'})
                    continue
                relative = VideoJobPaths(self.root.parent, video_id).result.relative_to(self.root)
                try:
                    self._safe(relative).unlink(missing_ok=True)
                    self.service.archive.forget_paths(['runtime/' + relative.as_posix()])
                except (OSError, ValueError):
                    failed.append({'id': video_id, 'detail': '영상 파일을 삭제하지 못했습니다. 다시 시도하세요.'})
                    continue
                metadata = video['metadata']
                if not metadata.get('outputDeleted'):
                    self.manager.store.update(video_id, metadata={**metadata, 'outputDeleted': True})
                deleted.append(video_id)
        return {'deletedIds': deleted, 'failures': failed}

    def delete_history(self, job_id):
        with LIFECYCLE_LOCK:
            result = self.apply(self.plan(delete_job_id=job_id))
            self.service.usage_history.delete(job_id)
            return result

    def delete_history_batch(self, job_ids):
        job_ids = tuple(job_ids)
        if not job_ids:
            raise ValueError('삭제할 작업을 선택하세요.')
        with LIFECYCLE_LOCK:
            result = self.apply(self.plan(delete_job_ids=job_ids))
            history = self.service.usage_history
            delete_many = getattr(history, 'delete_many', None)
            if delete_many is not None:
                delete_many(job_ids)
            else:
                for job_id in job_ids:
                    history.delete(job_id)
            return result

