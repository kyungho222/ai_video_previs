"""Runway Gen-4.5 transport."""

import asyncio
from pathlib import Path
from uuid import UUID

import httpx

from .catalog_models import frame_inputs, validate_prompt
from .replicate import _image_data_uri
from ..errors import MAX_REFERENCE_BYTES, VideoError, VideoGenerationRejected
from ..media import download_video
from ..models import VideoCapabilities, validate_video_input


API = "https://api.dev.runwayml.com/v1"
MODEL = "gen4.5"
VERSION = "2024-11-06"
RATIOS = {
    "16:9": "1280:720", "9:16": "720:1280", "21:9": "1584:672",
    "4:3": "1104:832", "3:4": "832:1104", "1:1": "960:960",
}
STATES = {
    "PENDING": "PENDING", "THROTTLED": "PENDING", "RUNNING": "RUNNING",
    "SUCCEEDED": "SUCCEEDED", "FAILED": "FAILED", "CANCELED": "CANCELED",
}


def task_uuid(value):
    try:
        return str(UUID(value)) if isinstance(value, str) else None
    except ValueError:
        return None


class RunwayGen45Adapter:
    capabilities = VideoCapabilities(
        provider="runway_video", model=MODEL, label="런웨이 젠 4.5", regions=("global",),
        resolutions=("720P",), min_duration=2, max_duration=10, prompt_limit=1000, max_landscape_aspect="21:9",
        reference_modes=("text", "images", "spatial"), spatial_inputs=("first_frame",),
        reference_image_limit=1, image_min_side=256, image_max_aspect=2,
        strict_selection=True, asset_only_min=1, default_reference_mode="text",
        reference_note="텍스트 방식은 16:9·9:16, 이미지 방식은 시작 이미지 한 장을 사용합니다.",
    )

    def __init__(self, token, *, transport=None):
        self.token = (token or "").strip()
        self.transport = transport

    @property
    def configured(self):
        return bool(self.token)

    async def _request(self, method, path, **kwargs):
        if not self.configured:
            raise VideoError("Runway API 키를 설정하세요.")
        try:
            async with httpx.AsyncClient(
                transport=self.transport, timeout=httpx.Timeout(90, connect=15), trust_env=False,
                headers={"Authorization": f"Bearer {self.token}", "X-Runway-Version": VERSION},
            ) as client:
                response = await client.request(method, API + path, **kwargs)
        except httpx.RequestError:
            raise VideoError("Runway 영상 API 연결에 실패했습니다.") from None
        if not response.is_success:
            error_type = VideoGenerationRejected if method == "POST" and response.status_code < 500 else VideoError
            raise error_type(f"Runway 영상 API 요청 실패 (HTTP {response.status_code}).",
                             status_code=response.status_code)
        try:
            data = response.json()
        except ValueError:
            data = None
        if not isinstance(data, dict):
            raise VideoError("Runway 영상 API 응답을 확인할 수 없습니다.")
        return data

    async def upload(self, path, region, *, media_type="video/mp4"):
        if not media_type.startswith("image/"):
            raise VideoError("Runway Gen-4.5는 이미지 한 장을 받을 수 있습니다.")
        return await asyncio.to_thread(_image_data_uri, Path(path), self.capabilities.image_min_side)

    def build_media(self, mode, spatial_input, assets, guides, motion_url):
        if mode != "spatial" or spatial_input != "first_frame" or assets or len(guides) != 1 or motion_url:
            raise VideoError("Runway Gen-4.5에는 시작 가이드 이미지 한 장이 필요합니다.")
        return [{"type": "first_frame", "url": guides[0]["url"]}]

    async def submit(self, reference, prompt, duration, resolution, region, *,
                     reference_images=None, reference_audio=None, scene_prompt="",
                     reference_mode="text", ratio="adaptive", final_prompt=None,
                     guide_frames=None, spatial_input="references"):
        prompt = prompt if final_prompt is None else final_prompt
        assets, guides = reference_images or [], guide_frames or []
        validate_video_input(self, reference_mode, spatial_input, duration, resolution, region, len(assets) + len(guides))
        validate_prompt(self.capabilities, prompt, utf16=True)
        frames = frame_inputs(self, reference_mode, spatial_input, assets, guides, reference, reference_audio)
        ratio = "16:9" if ratio == "adaptive" else ratio
        if ratio not in RATIOS or (not frames and ratio not in ("16:9", "9:16")):
            raise VideoError("Runway Gen-4.5의 생성 방식과 화면 비율을 확인하세요.")
        payload = {"model": MODEL, "promptText": prompt, "duration": duration, "ratio": RATIOS[ratio]}
        if frames:
            payload["promptImage"] = frames[0]["url"]
        task = await self._request("POST", "/image_to_video" if frames else "/text_to_video", json=payload)
        if not (task_id := task_uuid(task.get("id"))):
            raise VideoError("Runway 작업 접수 ID를 확인할 수 없습니다.")
        return task_id

    async def poll(self, task_id, region):
        if task_uuid(task_id) != task_id:
            raise VideoError("Runway 작업 ID가 올바르지 않습니다.")
        task = await self._request("GET", f"/tasks/{task_id}")
        status = STATES.get(task.get("status"), "UNKNOWN")
        if task_uuid(task.get("id")) != task_id:
            raise VideoError("Runway 작업 조회 응답의 ID가 일치하지 않습니다.")
        result = {"task_status": status}
        if status == "SUCCEEDED":
            urls = task.get("output")
            if not isinstance(urls, list) or not urls or not isinstance(urls[0], str):
                raise VideoError("Runway 결과 영상 주소를 확인할 수 없습니다.")
            result["video_url"] = urls[0]
        elif status == "FAILED":
            blocked = str(task.get("failureCode") or "").startswith(("SAFETY", "MODERATION"))
            result["provider_failure"] = {"kind": "content_policy_violation" if blocked else "runway_generation_failed",
                                          "retryable": False}
        return result

    async def download(self, url, target, *, max_bytes=MAX_REFERENCE_BYTES):
        await download_video(url, target, max_bytes=max_bytes, transport=self.transport)

    @staticmethod
    def failure_message(result):
        if (result.get("provider_failure") or {}).get("kind") == "content_policy_violation":
            return "Runway가 콘텐츠 정책에 따라 영상 생성을 거절했습니다."
        return "Runway Gen-4.5 영상 작업을 완료하지 못했습니다."
