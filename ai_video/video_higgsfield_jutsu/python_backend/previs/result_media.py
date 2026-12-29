"""Archive previs results and build their public media descriptors."""
import sqlite3
import time

from ..service.pipeline_log import logger
from ..storage.media_archive import ArchiveError


async def archive_result_media(archive, job, safe_event, timing):
    if job["media"]:
        logger.info("[작업 %s] 프리비즈 결과 저장 중 · 파일 %d개", job["id"], len(job["media"]))
        safe_event(
            "log", "결과 파일을 서버에 저장합니다. 저장된 파일은 영구 보관됩니다."
        )
    archived = []
    for index, item in enumerate(job["media"]):
        save_started = time.monotonic()
        try:
            archived.append(await archive.save(job["id"], index, item))
        finally:
            elapsed = time.monotonic() - save_started
            timings = job.setdefault('pipelineTiming', {})
            timings['file_storage'] = timings.get('file_storage', 0) + elapsed
            timing(f"결과 파일 {index + 1} 저장", elapsed)
    job["media"] = archived
    job["media"] = archive.complete(job["id"], job["media"])
    try:
        archive.save_scene_reference(job)
    except (OSError, ValueError, sqlite3.Error, ArchiveError):
        safe_event("log", "3D 장면 연결 정보 보관을 완료하지 못했습니다. 프로젝트 주소를 함께 보관하세요.")


def public_result_media(job, media):
    return [
        {
            "name": item["name"],
            "mediaType": item["mediaType"],
            "url": f"/api/jobs/{job['id']}/media/{index}",
            "expiresAt": item["archive"]["expiresAt"],
            **(
                {
                    "videoSource": {"jobId": job["id"], "mediaIndex": index},
                    "wanSource": {"jobId": job["id"], "mediaIndex": index},
                    "scenePrompt": job.get("scenePrompt", ""),
                    "sourceDuration": job["duration"],
                    **({"workSettings": job["workSettings"]} if job.get("workSettings") else {}),
                }
                if item["mediaType"] == "video/mp4"
                else {}
            ),
        }
        for index, item in enumerate(media)
    ]
