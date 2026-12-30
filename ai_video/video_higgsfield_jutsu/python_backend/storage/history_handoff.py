"""Private pull-based export and local import of completed console jobs."""

import asyncio
import hashlib
import logging
import os
import re
import secrets
import sqlite3
import time
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

import httpx
from fastapi import APIRouter, Header, HTTPException
from fastapi.responses import FileResponse

from .media_archive import UUID, ArchiveError
from .store import redact
from .video_paths import VideoJobPaths

logger = logging.getLogger(__name__)
BATCH = 12
MAX_BYTES = 500 * 1024 * 1024
ACK_GRACE_SECONDS = 24 * 60 * 60
POLL_INTERVAL_SECONDS = 120


def _id(value):
    if not isinstance(value, str) or not re.fullmatch(UUID, value):
        raise ValueError("올바르지 않은 작업 ID입니다.")
    return value


def _sha(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _write_json(path, data):
    import json
    path.parent.mkdir(parents=True, exist_ok=True)
    part = path.with_name(f"{path.name}.{uuid4().hex}.part")
    try:
        part.write_text(json.dumps(data, ensure_ascii=False, allow_nan=False), encoding="utf-8")
        part.replace(path)
    finally:
        part.unlink(missing_ok=True)


class HistoryHandoff:
    def __init__(self, service, manager):
        self.archive = service.archive
        self.history = service.usage_history
        self.videos = manager.store
        self.enabled = service.config.get("PREVIS_HANDOFF_EXPORT") == "1"
        self.source = (service.config.get("PREVIS_HANDOFF_SOURCE") or "").strip().rstrip("/")
        self.token = (service.config.get("PREVIS_HANDOFF_TOKEN") or "").strip()
        if (self.enabled or self.source) and len(self.token) < 32:
            raise ValueError("PREVIS_HANDOFF_TOKEN에는 32자 이상의 전용 인증값이 필요합니다.")
        if self.enabled and self.source:
            raise ValueError("같은 프로세스에서 운영 내보내기와 로컬 가져오기를 동시에 설정할 수 없습니다.")
        if self.source:
            source_url = urlsplit(self.source)
            if (not source_url.hostname or source_url.username or source_url.password
                    or source_url.query or source_url.fragment or source_url.scheme != "https"):
                raise ValueError("PREVIS_HANDOFF_SOURCE에는 운영 HTTPS API 주소를 입력하세요.")
        if self.enabled:
            try:
                self.ack_grace = int(service.config.get("PREVIS_HANDOFF_ACK_GRACE_SECONDS", ACK_GRACE_SECONDS))
            except (TypeError, ValueError):
                raise ValueError("PREVIS_HANDOFF_ACK_GRACE_SECONDS에는 초 단위 정수를 입력하세요.") from None
            if not 600 <= self.ack_grace <= 86400:
                raise ValueError("PREVIS_HANDOFF_ACK_GRACE_SECONDS 범위는 600~86400초입니다.")
            self.receipts = self.archive.root / "runtime/data/history-handoff.sqlite3"
            self._receipt_query(
                "CREATE TABLE IF NOT EXISTS receipts(kind TEXT, job TEXT, saved REAL, PRIMARY KEY(kind,job))")

    def _receipt_query(self, sql, params=()):
        # Close on every query, including Windows cleanup and retry paths.
        db = sqlite3.connect(self.receipts, timeout=10)
        try:
            with db:
                return db.execute(sql, params).fetchall()
        finally:
            db.close()

    def _export_paths(self, kind, job_id):
        if kind == "previs":
            record = self.history.get(job_id)
            scene = self.archive.scene_reference(job_id)
            if not record or record.get("state") != "completed" or not scene:
                raise FileNotFoundError(job_id)
            files = [path for path in self.archive.directory.glob(f"{job_id}-*.mp4")
                     if re.fullmatch(re.escape(job_id) + r"-\d+\.mp4", path.name)]
            data = {"history": record, "scene": scene, "usage": self.history.usage(job_id)}
        elif kind == "video":
            job = self.videos.get(job_id)
            if not job or job["state"] != "completed":
                raise FileNotFoundError(job_id)
            path = VideoJobPaths(self.archive.root, job_id).result
            files = [path]
            data = {"video": {key: job[key] for key in ("id","source","options","created","metadata","message")}}
        else:
            raise ValueError("지원하지 않는 결과 종류입니다.")
        paths = [self.archive.safe_path(path.relative_to(self.archive.root)) for path in sorted(files)]
        if not paths or any(not path.is_file() or not 0 < path.stat().st_size <= MAX_BYTES for path in paths):
            raise FileNotFoundError(job_id)
        return paths, data

    def pending(self):
        acknowledged = set(self._receipt_query("SELECT kind,job FROM receipts"))
        pending = []
        ids = {match[1] for path in self.archive.directory.glob("*.mp4")
               if (match := re.fullmatch(rf"({UUID})-\d+\.mp4", path.name))}
        sources = (
            ("previs", (row for job in ids if (row := self.history.get(job)) and row["state"] == "completed")),
            ("video", (job for job in self.videos.all_jobs() if job["state"] == "completed")),
        )
        # Prefer previs first so that a downloaded final video already has a local source.
        for kind, rows in sources:
            for row in sorted(rows, key=lambda item: item.get("createdAt", item.get("created", 0))):
                job_id = row.get("jobId") if kind == "previs" else row["id"]
                if (kind, job_id) in acknowledged:
                    continue
                try:
                    self._export_paths(kind, _id(job_id))
                except (FileNotFoundError, ArchiveError, ValueError):
                    continue
                pending.append({"kind": kind, "jobId": job_id})
                if len(pending) == BATCH:
                    return pending
        return pending

    def manifest(self, kind, job_id):
        paths, data = self._export_paths(kind, _id(job_id))
        return {"version": 1, "kind": kind, "jobId": job_id, "data": redact(data, usage=True),
                "files": [{"index": int(path.stem.rsplit("-",1)[1]) if kind == "previs" else 0,
                           "size": path.stat().st_size, "sha256": _sha(path)}
                          for path in paths]}

    def media(self, kind, job_id, index):
        paths, _ = self._export_paths(kind, _id(job_id))
        for path in paths:
            actual = int(path.stem.rsplit("-",1)[1]) if kind == "previs" else 0
            if actual == index:
                return path
        raise FileNotFoundError(job_id)

    def acknowledge(self, kind, job_id):
        job_id = _id(job_id)
        if not self._receipt_query("SELECT 1 FROM receipts WHERE kind=? AND job=?", (kind, job_id)):
            self._export_paths(kind, job_id)
            self._receipt_query("INSERT OR IGNORE INTO receipts VALUES(?,?,?)", (kind, job_id, time.time()))

    @property
    def headers(self):
        return {"Authorization": "Bearer " + self.token}

    async def _download(self, client, kind, job_id, entry):
        index, size, digest = entry["index"], entry["size"], entry["sha256"]
        if (type(index) is not int or not 0 <= index <= 100
                or kind == "video" and index != 0 or type(size) is not int or not 0 < size <= MAX_BYTES
                or not isinstance(digest,str) or not re.fullmatch(r"[a-f0-9]{64}", digest)):
            raise ValueError("잘못된 결과 파일 정보입니다.")
        relative = (Path("runtime/archive") / f"{job_id}-{index}.mp4" if kind == "previs"
                    else Path("runtime/video") / job_id / "result.mp4")
        path = self.archive.safe_path(relative)
        if path.exists():
            if path.stat().st_size == size and await asyncio.to_thread(_sha, path) == digest:
                return path
            raise ValueError("로컬 작업 ID에 내용이 다른 MP4가 존재합니다.")
        path.parent.mkdir(parents=True, exist_ok=True)
        part = path.with_name(f"{path.name}.{uuid4().hex}.part")
        counted, received = 0, hashlib.sha256()
        try:
            async with client.stream("GET", f"{self.source}/api/history-handoff/{kind}/{job_id}/media/{index}") as response:
                response.raise_for_status()
                with part.open("xb") as stream:
                    async for block in response.aiter_bytes():
                        counted += len(block)
                        if counted > size:
                            raise ValueError("운영 파일 크기가 작업 정보와 다릅니다.")
                        received.update(block)
                        stream.write(block)
            if counted != size or received.hexdigest() != digest:
                raise ValueError("운영 MP4의 수신 무결성을 확인하지 못했습니다.")
            try:
                # Same directory and same filesystem; never overwrite a racing import.
                os.link(part, path)
            except FileExistsError:
                if await asyncio.to_thread(_sha, path) != digest:
                    raise ValueError("저장 중 같은 로컬 작업 ID에 다른 MP4가 등록됐습니다.") from None
            return path
        finally:
            part.unlink(missing_ok=True)

    def _register(self, kind, job_id, data, paths):
        if kind == "previs":
            scene, record = data["scene"], data["history"]
            if scene["id"] != job_id or scene["version"] != 1 or record["jobId"] != job_id:
                raise ValueError("프리비즈 작업 메타데이터가 일치하지 않습니다.")
            scene_path = self.archive.safe_path(Path("runtime/archive") / f"scene-{job_id}.json")
            _write_json(scene_path, scene)
            self.archive.track(f"scene-{job_id}", scene_path, created=record["createdAt"])
            for path in paths:
                self.archive.track(path.stem, path, created=record["createdAt"])
            self.history.import_transferred(record, data.get("usage", ()))
        else:
            job = data["video"]
            if job["id"] != job_id:
                raise ValueError("영상 작업 메타데이터가 일치하지 않습니다.")
            self.archive.track("wan-" + job_id, paths[0], created=job["created"])
            self.videos.import_completed(job)
            self.history.record_video_source(job)

    async def pull_once(self, client):
        response = await client.get(self.source + "/api/history-handoff")
        response.raise_for_status()
        for item in response.json()["pending"][:BATCH]:
            kind, job_id = item["kind"], _id(item["jobId"])
            if kind not in ("previs", "video"):
                raise ValueError("지원하지 않는 결과 종류입니다.")
            url = f"{self.source}/api/history-handoff/{kind}/{job_id}"
            try:
                result = await client.get(url)
                result.raise_for_status()
                payload = result.json()
                if (payload["version"], payload["kind"], payload["jobId"]) != (1, kind, job_id):
                    raise ValueError("전송할 작업 메타데이터가 일치하지 않습니다.")
                entries = payload["files"]
                if not entries or len(entries) > 24 or len({entry["index"] for entry in entries}) != len(entries):
                    raise ValueError("유효하지 않은 결과 파일 목록입니다.")
                if kind == "video" and len(entries) != 1:
                    raise ValueError("영상 원본 수가 올바르지 않습니다.")
                source_id = (job_id if kind == "previs"
                             else self.history.source_id(payload["data"]["video"]))
                if source_id and await asyncio.to_thread(self.history.was_deleted, source_id):
                    # A deleted local History is intentional. Leave the remote copy available.
                    continue
                paths = [await self._download(client, kind, job_id, entry) for entry in entries]
                await asyncio.to_thread(self._register, kind, job_id, payload["data"], paths)
                ack = await client.post(url + "/ack")
                ack.raise_for_status()
                logger.info("[로컬 History] 수신 완료 · %s · %s", kind, job_id)
            except (httpx.HTTPError, OSError, ValueError, TypeError, KeyError, sqlite3.Error, ArchiveError) as error:
                logger.warning("[로컬 History] 수신 보류 · %s · %s · %s", kind, job_id, type(error).__name__)

    async def run(self):
        async with httpx.AsyncClient(headers=self.headers, timeout=httpx.Timeout(60, connect=10),
                                     follow_redirects=False, trust_env=False) as client:
            while True:
                try:
                    await self.pull_once(client)
                except (httpx.HTTPError, ValueError, TypeError, KeyError) as error:
                    logger.warning("[로컬 History] 운영 연결 재시도 예정 · %s", type(error).__name__)
                await asyncio.sleep(POLL_INTERVAL_SECONDS)

    def cleanup_acknowledged(self, now=None):
        """Only touch this handoff's working copies, once local storage is confirmed."""
        cutoff = (time.time() if now is None else now) - self.ack_grace
        for kind, job_id in self._receipt_query("SELECT kind,job FROM receipts WHERE saved<=?", (cutoff,)):
            # Keep the scene metadata and job records for running work and monitoring.
            job_id = _id(job_id)
            if kind == "previs" and any(row["state"] not in ("completed","failed","cancelled")
                                        for row in self.videos.for_source(job_id)):
                continue
            paths = ([path for path in self.archive.directory.glob(f"{job_id}-*.mp4")
                      if re.fullmatch(re.escape(job_id) + r"-\d+\.mp4", path.name)] if kind == "previs"
                     else [VideoJobPaths(self.archive.root, job_id).result])
            relative = [path.relative_to(self.archive.root).as_posix() for path in paths]
            for name in relative:
                self.archive.safe_path(name).unlink(missing_ok=True)
            self.archive.forget_paths(relative)


def handoff_router(handoff):
    router = APIRouter(prefix="/api/history-handoff")

    def authorize(authorization):
        if not handoff.enabled:
            raise HTTPException(404)
        provided = (authorization or "").removeprefix("Bearer ")
        if not secrets.compare_digest(provided.encode(), handoff.token.encode()) or not (authorization or "").startswith("Bearer "):
            raise HTTPException(401, headers={"WWW-Authenticate": "Bearer"})

    def lookup(operation, *args):
        try:
            return operation(*args)
        except (FileNotFoundError, ValueError, ArchiveError):
            raise HTTPException(404, detail="완료된 파일이나 작업 정보를 찾을 수 없습니다.") from None

    @router.get("")
    def pending(authorization: str | None = Header(None)):
        authorize(authorization)
        return {"pending": handoff.pending()}

    @router.get("/{kind}/{job_id}")
    def manifest(kind: str, job_id: str, authorization: str | None = Header(None)):
        authorize(authorization)
        return lookup(handoff.manifest, kind, job_id)

    @router.get("/{kind}/{job_id}/media/{index}")
    def media(kind: str, job_id: str, index: int, authorization: str | None = Header(None)):
        authorize(authorization)
        return FileResponse(lookup(handoff.media, kind, job_id, index), media_type="video/mp4",
                            headers={"Cache-Control": "private, no-store"})

    @router.post("/{kind}/{job_id}/ack")
    def acknowledge(kind: str, job_id: str, authorization: str | None = Header(None)):
        authorize(authorization)
        lookup(handoff.acknowledge, kind, job_id)
        return {"saved": True}

    return router
