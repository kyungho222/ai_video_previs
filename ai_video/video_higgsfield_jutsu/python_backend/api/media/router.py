"""Media HTTP endpoints; registered by api/router.py."""

from ai_video.video_higgsfield_jutsu.python_backend.storage.video_media import LimitedUploadRoute
import asyncio
import json
from pathlib import Path
import re
from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse
from ai_video.video_higgsfield_jutsu.python_backend.shared.video_errors import VideoError
from ai_video.video_higgsfield_jutsu.python_backend.storage.repositories import runtime_base
from ai_video.video_higgsfield_jutsu.python_backend.storage.media_archive import MediaExpired, ArchiveError
from ai_video.video_higgsfield_jutsu.python_backend.storage.retention_policy import is_expired
from ai_video.video_higgsfield_jutsu.python_backend.shared.settings import UUID


def create_media_router(service):
    router = APIRouter()

    @router.get("/api/recovered")
    async def recovered():
        results = []
        directory = runtime_base(service.root) / "runtime/recovered"
        for file in sorted(directory.glob("*.json")):
            if not re.fullmatch(UUID, file.stem):
                continue
            try:
                data = json.loads(file.read_text(encoding="utf-8-sig"))
            except (ValueError, OSError):
                continue
            media = []
            for ext, kind in (("mp4", "video/mp4"), ("blend", "application/x-blender")):
                path = directory / (file.stem + "." + ext)
                if path.is_symlink():
                    continue
                try:
                    asset = service.archive.track(
                        "recovered-" + file.stem + "-" + ext, path, created=path.stat().st_mtime
                    )
                    service.archive.path(asset["key"])
                except (MediaExpired, FileNotFoundError):
                    continue
                media.append(
                    {
                        "name": "previs." + ext,
                        "mediaType": kind,
                        "url": "/api/recovered/" + file.stem + "." + ext,
                        "expiresAt": asset["expiresAt"],
                        **(
                            {
                                "videoSource": {"recoveredId": file.stem},
                                "wanSource": {"recoveredId": file.stem},
                            }
                            if ext == "mp4"
                            else {}
                        ),
                    }
                )
                if ext == "mp4":
                    media[-1]["scenePrompt"] = (
                        data.get("scenePrompt", "")
                        if isinstance(data.get("scenePrompt", ""), str)
                        else ""
                    )
                    media[-1]["sourceDuration"] = data.get("durationSeconds", 5)
            if media:
                results.append(
                    {
                        "message": f"복구된 프리비즈가 준비되었습니다. {data.get('durationSeconds', '')}초 · {data.get('fps', 24)}fps",
                        "media": media,
                    }
                )
        return {"results": results}

    @router.get("/api/recovered/{filename}")
    async def recovered_file(filename: str, download: bool = False):
        if not re.fullmatch(UUID + r"\.(mp4|blend)", filename):
            raise HTTPException(404, detail="결과물이 없습니다.")
        file = runtime_base(service.root) / "runtime/recovered" / filename
        key = "recovered-" + filename.rsplit(".", 1)[0] + "-" + file.suffix[1:]
        record = service.archive.record(key)
        if record and is_expired(record["expiresAt"]):
            raise HTTPException(410, detail=str(MediaExpired()))
        if not file.is_file() or file.is_symlink():
            raise HTTPException(404, detail="결과물이 없습니다.")
        asset = service.archive.track(key, file, created=file.stat().st_mtime)
        try:
            file = service.archive.path(asset["key"])
        except MediaExpired as error:
            raise HTTPException(410, detail=str(error)) from None
        return FileResponse(
            file,
            media_type="video/mp4" if file.suffix == ".mp4" else "application/x-blender",
            filename=f"previs-{Path(filename).stem}{file.suffix}",
            content_disposition_type="attachment" if download else "inline",
            headers={"cache-control": "no-store"},
        )

    @router.get("/api/jobs/{job_id}/media/{index}")
    async def media(job_id: str, index: int, request: Request, download: bool = False):
        job = service.store.get(job_id)
        if job is None:
            try:
                archived = service.archive.previs(job_id, index)
            except MediaExpired as error:
                raise HTTPException(410, detail=str(error)) from None
            except FileNotFoundError:
                raise HTTPException(404, detail="저장된 결과 파일이 없습니다.") from None
            except ArchiveError as error:
                raise HTTPException(502, detail=str(error)) from None
            return FileResponse(
                archived["path"],
                media_type="video/mp4",
                filename=f"previs-{job_id}-{index}.mp4",
                content_disposition_type="attachment" if download else "inline",
                headers={"cache-control": "no-store"},
            )
        if index < 0 or index >= len(job["data"]["media"]):
            raise HTTPException(404, detail="결과물이 없습니다.")
        item = job["data"]["media"][index]
        try:
            if "archive" not in item:
                # Older jobs can be archived on first access, within their
                # original retention window. Reading never resets the clock.
                from datetime import datetime

                completed = next(
                    (
                        event["time"]
                        for event in reversed(job["events"])
                        if event["type"] == "complete"
                    ),
                    None,
                )
                created = datetime.fromisoformat(completed).timestamp() if completed else 0
                item = await service.archive.save(job_id, index, item, created=created)
                service.store.replace_media(job_id, index, item)
            path = service.archive.path(item["archive"]["key"])
        except MediaExpired as error:
            raise HTTPException(410, detail=str(error)) from None
        except FileNotFoundError:
            raise HTTPException(404, detail="저장된 결과 파일이 없습니다.") from None
        except ArchiveError as error:
            raise HTTPException(502, detail=str(error)) from None
        extension = ".mp4" if item["mediaType"] == "video/mp4" else ".blend"
        return FileResponse(
            path,
            media_type=item["mediaType"],
            filename=f"previs-{job_id}-{index}{extension}",
            content_disposition_type="attachment" if download else "inline",
            headers={"cache-control": "no-store"},
        )

    return router


def create_previs_upload_router(previs, *, api_prefix=None):
    from ai_video.video_higgsfield_jutsu.python_backend.storage.media_archive import MediaExpired

    api_prefix = previs.api_prefix if api_prefix is None else api_prefix
    router = APIRouter(route_class=LimitedUploadRoute)

    @router.post(api_prefix + "/previs", status_code=201)
    async def upload_previs(
        file: UploadFile = File(...), scene_prompt: str = Form("", alias="scenePrompt")
    ):
        try:
            return await previs.save(file, scene_prompt)
        except VideoError as error:
            raise HTTPException(error.status_code or 400, detail=str(error)) from None
        finally:
            await file.close()

    @router.get(api_prefix + "/previs")
    async def list_previs():
        return {"sources": await asyncio.to_thread(previs.recent)}

    @router.get(api_prefix + "/previs/{source_id}/video")
    async def preview_previs(source_id: str):
        try:
            _, path = previs.get(source_id)
        except MediaExpired as error:
            raise HTTPException(410, detail=str(error)) from None
        except FileNotFoundError:
            raise HTTPException(404, detail="등록된 프리비즈 파일이 없습니다.") from None
        except VideoError as error:
            raise HTTPException(400, detail=str(error)) from None
        return FileResponse(
            path,
            media_type="video/mp4",
            headers={"cache-control": "no-store", "x-content-type-options": "nosniff"},
        )

    return router
