from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

from ai_video.video_higgsfield_jutsu.python_backend.storage.media_archive import MediaArchive
from ai_video.video_higgsfield_jutsu.python_backend.storage.runtime_cleanup import CleanupFailed, RuntimeCleanup


@pytest.mark.parametrize("batch", [False, True])
def test_history_removes_private_originals_and_public_copies(tmp_path, monkeypatch, batch):
    from ai_video.video_higgsfield_jutsu.python_backend.spatial import camera_reference

    source_id, history_id, video_id, other_id, bot_id = [str(uuid4()) for _ in range(5)]
    records = {identifier: {"jobId": identifier} for identifier in (source_id, history_id, other_id)}
    monkeypatch.setattr(camera_reference, "source_scene_reference", lambda *_: {})
    video = {"id": video_id, "state": "completed", "source": {"jobId": source_id}, "options": {
        "productionJobId": history_id, "usageDbName": "aniestkh", "workSettings": {"chatbotid": bot_id},
    }}
    web = tmp_path / "FileUpload"
    service = SimpleNamespace(
        root=tmp_path, archive=MediaArchive(tmp_path),
        config={"PREVIS_STORAGE_MODE": "server", "VIDEO_LOG_IMAGE_WEB_ROOT": str(web)},
        store=SimpleNamespace(history_snapshot=lambda: ([], [])),
        usage_history=SimpleNamespace(
            list_records=lambda *_args, hidden, **_kwargs: {"items": [] if hidden else list(records.values())},
            get=records.get, delete=records.pop,
        ),
    )
    cleanup = RuntimeCleanup(service, SimpleNamespace(store=SimpleNamespace(all_jobs=lambda: [video])))
    private = [cleanup.root / "video" / video_id / path for path in (
        "result.mp4", "guides/spatial-0.png", "exports/preview.gif", "work/hailuo/segments/result-001.mp4",
    )]
    tenant = web / "aniestkh.han.kr" / bot_id.rsplit("-", 1)[1]
    published = [tenant / path for path in (
        f"previs-video/video-{video_id}.mp4", f"previs-video/{video_id}.mp4",
        f"guide-images/guide-{video_id}-0.png", f"guide-images/guide-{video_id}-3.png",
    )]
    preserved = [cleanup.root / "archive" / f"{source_id}-0.mp4",
                 tenant / "previs-video" / f"video-{other_id}.mp4",
                 tenant / "guide-images" / "guide-sample.png"]
    for path in private + published + preserved:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"media")

    original_unlink = Path.unlink

    def blocked_unlink(path, *args, **kwargs):
        if path == published[0]:
            raise PermissionError
        return original_unlink(path, *args, **kwargs)

    def delete():
        return cleanup.delete_history_batch([history_id]) if batch else cleanup.delete_history(history_id)

    with monkeypatch.context() as blocked:
        blocked.setattr(Path, "unlink", blocked_unlink)
        with pytest.raises(CleanupFailed):
            delete()
    assert history_id in records
    assert all(path.is_file() for path in private)

    result = delete()
    assert result["publishedFilesDeleted"] == 1
    assert history_id not in records
    assert all(path.is_file() for path in preserved)
    assert not any(path.exists() for path in private + published)
