import asyncio
import json

import httpx
import pytest

from ai_video.video_higgsfield_jutsu.python_backend.video.errors import VideoError, VideoGenerationRejected
from ai_video.video_higgsfield_jutsu.python_backend.video.models import (
    default_video_adapter, resolve_video_model, video_adapters, video_model_adapters,
)
from ai_video.video_higgsfield_jutsu.python_backend.video.muse import API, MODEL, MuseVideoAdapter


def test_muse_selection_preserves_default_model():
    baseline = video_adapters({"REPLICATE_API_TOKEN": "test"})
    providers = video_adapters({"META_MODEL_API_KEY": "test", "REPLICATE_API_TOKEN": "test"})
    models = video_model_adapters(providers)
    default = default_video_adapter(providers, models)
    chosen, selection = resolve_video_model(models, default, "meta_video", MODEL)
    assert default.capabilities.model == default_video_adapter(
        baseline, video_model_adapters(baseline)
    ).capabilities.model
    assert chosen.configured and selection["fallbackReason"] is None
    assert not video_adapters({})["meta_video"].configured


def test_muse_submission_and_resume(tmp_path):
    states = iter(("queued", "in_progress", "completed"))
    payloads = []

    def handle(request):
        assert request.url.host == "api.meta.ai"
        assert request.headers["Authorization"] == "Bearer test"
        if request.url.path == "/v1/files":
            assert b'name="purpose"\r\n\r\nuser_data' in request.content
            assert b'name="expires_after[seconds]"\r\n\r\n86400' in request.content
            return httpx.Response(200, json={"id": "file-character"})
        if request.url.path == "/v1/videos":
            payloads.append(json.loads(request.content))
            return httpx.Response(200, json={"id": "video_example", "status": "queued"})
        if request.url.path.endswith("/content"):
            return httpx.Response(200, content=b"mp4 bytes")
        return httpx.Response(200, json={"id": "video_example", "status": next(states)})

    async def run():
        source = tmp_path / "character.png"
        source.write_bytes(b"image bytes")
        transport = httpx.MockTransport(handle)
        adapter = MuseVideoAdapter("test", transport=transport)
        image = await adapter.upload(source, "global", media_type="image/png")
        task_id = await adapter.submit(
            "file-motion", 'Follow Video 1. Image 1 speaks in the voice from Audio 1: "Image 1입니다."',
            30, "720P", "global", ratio="16:9", reference_images=[{"url": image}],
            reference_audio=["file-voice"],
        )
        # Resume with a fresh adapter, using just the persisted task ID.
        resumed = MuseVideoAdapter("test", transport=transport)
        assert (await resumed.poll(task_id, "global"))["task_status"] == "PENDING"
        assert (await resumed.poll(task_id, "global"))["task_status"] == "RUNNING"
        result = await resumed.poll(task_id, "global")
        assert result["task_status"] == "SUCCEEDED"
        target = tmp_path / "result.mp4"
        await resumed.download(result["video_url"], target)
        assert target.read_bytes() == b"mp4 bytes"

    asyncio.run(run())
    assert payloads == [{
        "model": MODEL, "prompt": 'Follow @Video1. @Image1 speaks in the voice from @Audio1: "Image 1입니다."',
        "duration": 30, "resolution": "720p", "ratio": "16:9",
        "reference_videos": [{"file_id": "file-motion"}],
        "reference_images": [{"file_id": "file-character"}],
        "reference_audios": [{"file_id": "file-voice"}],
    }]


@pytest.mark.parametrize(("duration", "resolution"), [(3, "720P"), (31, "720P"), (15, "1080P")])
def test_muse_rejects_unsupported_output_before_submission(duration, resolution):
    adapter = MuseVideoAdapter("test", transport=httpx.MockTransport(
        lambda _: pytest.fail("invalid output must be rejected before the request")
    ))
    with pytest.raises(VideoError):
        asyncio.run(adapter.submit(None, "A street at noon.", duration, resolution, "global",
                                   reference_mode="text"))


def test_muse_does_not_retry_ambiguous_post_or_leak_provider_details():
    def handle(request):
        if request.method == "POST":
            raise httpx.ReadTimeout("private provider detail", request=request)
        return httpx.Response(200, json={
            "id": "video_example", "status": "failed",
            "error": {"code": "content_policy_violation", "retryable": True},
        })

    adapter = MuseVideoAdapter("test", transport=httpx.MockTransport(handle))
    with pytest.raises(VideoError, match="연결에 실패") as error:
        asyncio.run(adapter.submit(None, "A street at noon.", 15, "720P", "global", reference_mode="text"))
    assert not isinstance(error.value, VideoGenerationRejected)
    failed = asyncio.run(adapter.poll("video_example", "global"))
    assert failed["provider_failure"] == {"kind": "content_policy_violation", "retryable": False}


def test_muse_download_cannot_use_other_hosts(tmp_path):
    adapter = MuseVideoAdapter("test", transport=httpx.MockTransport(
        lambda _: pytest.fail("must not forward the Meta credential")
    ))
    with pytest.raises(VideoError, match="주소"):
        asyncio.run(adapter.download(API.replace("api.meta.ai", "example.com") +
                                     "/videos/video_example/content", tmp_path / "result.mp4"))
