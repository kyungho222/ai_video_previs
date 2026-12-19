import asyncio
import json

import httpx
import pytest

from ai_video.video_higgsfield_jutsu.python_backend.video.errors import VideoError
from ai_video.video_higgsfield_jutsu.python_backend.video.models import video_adapters, video_model_adapters
from ai_video.video_higgsfield_jutsu.python_backend.video.replicate import HAPPYWAN_MODEL, HappyWanAdapter, happywan_visual_prompt


def test_happywan_registered_thirty_second_multimodal_request():
    submitted = []

    def handle(request):
        assert request.url.path == "/v1/models/alibaba/happywan/predictions"
        submitted.append(json.loads(request.content)["input"])
        return httpx.Response(201, json={"id": "happywanmockid"})

    providers = video_adapters({"REPLICATE_API_TOKEN": "test"}, transport=httpx.MockTransport(handle))
    adapter = video_model_adapters(providers)["replicate_video", HAPPYWAN_MODEL]
    prompt = 'Use Video 1. Korean dialogue: "안녕하세요."'
    asyncio.run(adapter.submit("mp4", prompt, 30, "720P", "global", ratio="16:9",
                               reference_mode="spatial_motion", reference_images=[{"url": "character"}],
                               guide_frames=[{"url": "layout"}], reference_audio=["voice"]))

    assert adapter.capabilities.direction_provider == "wan"
    actual_prompt = submitted[0]["prompt"]
    assert actual_prompt == prompt
    assert submitted == [{
        "prompt": actual_prompt, "duration": 30, "resolution": "720p", "aspect_ratio": "16:9",
        "generate_audio": True, "task_type": "reference",
        "reference_images": ["character", "layout"], "reference_videos": ["mp4"],
        "reference_audios": ["voice"],
    }]


def test_happywan_photorealism_is_optional_and_idempotent():
    prompt = "Use face reference Image 1."
    assert happywan_visual_prompt(prompt, 25000) == prompt
    styled = happywan_visual_prompt(prompt, 25000, enabled=True)
    assert "photorealistic live action" in styled
    assert happywan_visual_prompt(styled, 25000, enabled=True) == styled
    assert happywan_visual_prompt(prompt, len(prompt), enabled=True) == prompt


def test_happywan_first_frame_cannot_mix_with_reference_audio():
    adapter = HappyWanAdapter("test")
    with pytest.raises(VideoError, match="참조 에셋"):
        asyncio.run(adapter.submit(None, "prompt", 30, "480P", "global", reference_mode="spatial",
                                   spatial_input="first_frame", guide_frames=[{"url": "layout"}],
                                   reference_audio=["voice"]))
