"""Replicate transport for the official Seedance video models."""

import asyncio
from dataclasses import replace
from pathlib import Path
import re

import httpx

from .errors import MAX_REFERENCE_BYTES, PromptLengthError, VideoError
from .media import download_video, inspect_video
from .models import VideoCapabilities, validate_video_input


API = "https://api.replicate.com/v1"
MODEL = "bytedance/seedance-2.0-fast"
SEEDANCE_VARIANTS = {
    "bytedance/seedance-2.0": ("Seedance 2.0", 15, ("480P", "720P", "1080P", "4K"), 9, 3),
    MODEL: ("Seedance 2.0 Fast", 15, ("480P", "720P"), 9, 3),
    "bytedance/seedance-2.0-mini": ("Seedance 2.0 Mini", 15, ("480P", "720P"), 9, 3),
    "bytedance/seedance-2.5": ("Seedance 2.5", 30, ("480P", "720P", "1080P", "4K"), 30, 10),
}
ASPECTS = ("adaptive", "16:9", "9:16", "1:1", "4:3", "3:4", "21:9")
PREDICTION_ID = re.compile(r"[A-Za-z0-9_-]{1,128}")
STATES = {
    "starting": "PENDING",
    "processing": "RUNNING",
    "succeeded": "SUCCEEDED",
    "failed": "FAILED",
    "canceled": "CANCELED",
    "aborted": "CANCELED",
}


class SeedanceAdapter:
    capabilities = VideoCapabilities(
        provider="replicate_video",
        label="Seedance 2.0 Fast",
        model=MODEL,
        regions=("global",),
        resolutions=("480P", "720P"),
        min_duration=4,
        max_duration=15,
        reference_image_limit=9,
        prompt_limit=4000,
        prompt_target=2000,
        prompt_profile="seedance-v2",
        reference_audio_limit=3,
        audio_reference_control="general_reference_not_speaker_bound",
    )

    def __init__(self, token, *, transport=None, model=MODEL):
        label, duration, resolutions, images, audio = SEEDANCE_VARIANTS[model]
        self.capabilities = replace(
            type(self).capabilities, label=label, model=model, max_duration=duration,
            resolutions=resolutions, reference_image_limit=images, reference_audio_limit=audio,
        )
        self.token = (token or "").strip()
        self.transport = transport

    @property
    def configured(self):
        return bool(self.token)

    async def _request(self, method, path, action, **kwargs):
        if not self.configured:
            raise VideoError("Seedance 영상 생성을 위한 Replicate API 인증이 필요합니다.")
        try:
            async with httpx.AsyncClient(
                timeout=httpx.Timeout(90, connect=15),
                follow_redirects=False,
                trust_env=False,
                transport=self.transport,
                headers={"Authorization": "Bearer " + self.token, "Accept": "application/json"},
            ) as client:
               response = await client.request(method, API + path, **kwargs)
        except httpx.RequestError:
            raise VideoError(f"Replicate {action} 연결에 실패했습니다.") from None
        if not response.is_success:
            messages = {
                401: "API 인증을 확인하세요.",
                402: "결제 상태를 확인하세요.",
                403: "모델 사용 권한을 확인하세요.",
                422: "입력 규격을 확인하세요.",
                429: "요청 한도에 도달했습니다.",
            }
            detail = messages.get(response.status_code, "공급사 작업 내역을 확인하세요.")
            raise VideoError(f"Replicate {action} 실패 (HTTP {response.status_code}). {detail}",
                             status_code=response.status_code)
        try:
            data = response.json()
        except ValueError:
            data = None
        if not isinstance(data, dict):
            raise VideoError(f"Replicate {action} 응답 형식을 확인할 수 없습니다.")
        return data

    async def upload(self, path, region, *, media_type="video/mp4"):
        path = Path(path)
        if path.stat().st_size > MAX_REFERENCE_BYTES:
            raise VideoError("Replicate 로컬 참고 파일은 100MB 이하여야 합니다.")
        if media_type.startswith("video/"):
            await asyncio.to_thread(inspect_video, path, max_duration=self.capabilities.max_duration)
        with path.open("rb") as content:
            result = await self._request("POST", "/files", "참고 파일 업로드",
                                         files={"content": (path.name, content, media_type)})
        urls = result.get("urls")
        location = urls.get("get") if isinstance(urls, dict) else None
        if not isinstance(location, str) or not location.startswith(API + "/files/"):
            raise VideoError("Replicate 참고 파일 주소를 확인할 수 없습니다.")
        return location

    def build_media(self, mode, spatial_input, assets, guides, motion_url):
        if mode not in ("spatial", "spatial_motion") or spatial_input not in (
            "first_frame", "first_last", "references",
        ):
            raise VideoError("Seedance 공간 가이드 입력 방식을 확인하세요.")
        if not guides:
            raise VideoError("Seedance 공간 가이드 이미지가 없습니다.")
        if mode == "spatial_motion" and (spatial_input != "references" or not motion_url):
            raise VideoError("Seedance 동작 영상은 공간 참조 이미지 방식에서 함께 전달할 수 있습니다.")
        if spatial_input == "first_frame":
            if len(guides) != 1:
                raise VideoError("Seedance 시작 이미지 방식에는 가이드 한 장이 필요합니다.")
            return [{"type": "first_frame", "url": guides[0]["url"]}]
        if spatial_input == "first_last":
            if len(guides) != 2:
                raise VideoError("Seedance 시작·종료 이미지 방식에는 가이드 두 장이 필요합니다.")
            return [{"type": kind, "url": guide["url"]}
                    for kind, guide in zip(("first_frame", "last_frame"), guides)]
        limit = self.capabilities.reference_image_limit
        if len(assets) + len(guides) > limit:
            raise VideoError(f"Seedance 참고 에셋과 가이드는 합계 {limit}장까지 전달할 수 있습니다.")
        media = [{"type": "reference_image", "url": item["url"]} for item in [*assets, *guides]]
        if mode == "spatial_motion":
            media.append({"type": "reference_video", "url": motion_url})
        return media

    async def submit(self, reference, prompt, duration, resolution, region, *,
                     reference_images=None, reference_audio=None, scene_prompt="",
                     reference_mode="video", ratio="adaptive", final_prompt=None,
                     guide_frames=None, spatial_input="references"):
        prompt = final_prompt if final_prompt is not None else prompt
        if not isinstance(prompt, str) or not prompt.strip():
            raise PromptLengthError("Seedance 최종 영상 프롬프트가 비어 있습니다.")
        limit = self.capabilities.prompt_limit
        if len(prompt) > limit:
            raise PromptLengthError(f"Seedance 최종 프롬프트 {len(prompt):,}자 · 한도 {limit:,}자 · "
                                    f"초과 {len(prompt) - limit:,}자")
        assets = reference_images or []
        audio = reference_audio or []
        spatial = reference_mode in ("spatial", "spatial_motion")
        validate_video_input(
            self, reference_mode, spatial_input, duration, resolution, region,
            len(assets) if not spatial or spatial_input == "references" else 0,
        )
        if ratio not in ASPECTS:
            raise VideoError("Seedance 영상 화면비를 확인하세요.")
        if spatial:
            media = self.build_media(reference_mode, spatial_input, assets, guide_frames or [], reference)
        else:
            if reference_mode == "video" and not reference:
                raise VideoError("Seedance 동작 참조 영상이 없습니다.")
            media = [{"type": "reference_image", "url": item["url"]} for item in assets]
            if reference_mode == "video":
                media.append({"type": "reference_video", "url": reference})
        if not media:
            raise VideoError("Seedance 참고 이미지를 추가하세요.")
        anchored = media[0]["type"] == "first_frame"
        if len(audio) > self.capabilities.reference_audio_limit or audio and anchored:
            raise VideoError(f"Seedance 참고 음원은 참조 모드에서 최대 {self.capabilities.reference_audio_limit}개까지 전달할 수 있습니다.")
        inputs = {
            "prompt": prompt,
            "duration": duration,
            "resolution": resolution.lower(),
            "aspect_ratio": "adaptive" if anchored else ratio,
            "generate_audio": True,
        }
        fields = {
            "reference_image": "reference_images",
            "reference_video": "reference_videos",
        }
        for item in media:
            kind, url = item["type"], item["url"]
            if kind in fields:
                inputs.setdefault(fields[kind], []).append(url)
            else:
                inputs["image" if kind == "first_frame" else "last_frame_image"] = url
        if audio:
            inputs["reference_audios"] = audio
        # Prediction creation is asynchronous. Do not retry a paid POST.
        response = await self._request("POST", f"/models/{self.capabilities.model}/predictions", "영상 생성 제출",
                                       json={"input": inputs})
        task_id = response.get("id")
        if not isinstance(task_id, str) or not PREDICTION_ID.fullmatch(task_id):
            raise VideoError("Seedance 요청의 접수 ID를 확인할 수 없습니다.")
        return task_id

    async def poll(self, task_id, region):
        if not isinstance(task_id, str) or not PREDICTION_ID.fullmatch(task_id):
            raise VideoError("Replicate 작업 ID가 올바르지 않습니다.")
        data = await self._request("GET", "/predictions/" + task_id, "작업 상태 조회")
        if data.get("id") != task_id:
            raise VideoError("Replicate 작업 조회 응답의 ID가 일치하지 않습니다.")
        state = data.get("status")
        result = {"task_status": STATES.get(state, "UNKNOWN") if isinstance(state, str) else "UNKNOWN"}
        if result["task_status"] == "SUCCEEDED":
            url = data.get("output")
            if not isinstance(url, str):
                raise VideoError("Seedance 결과 영상 주소를 확인할 수 없습니다.")
            result["video_url"] = url
        return result

    async def download(self, url, target, *, max_bytes=MAX_REFERENCE_BYTES):
        try:
            parsed = httpx.URL(url)
        except (ValueError, httpx.InvalidURL, TypeError):
            raise VideoError("Seedance 결과 영상 주소가 올바르지 않습니다.") from None
        host = parsed.host
        if parsed.scheme != "https" or not (host == "replicate.delivery" or host.endswith(".replicate.delivery")):
            raise VideoError("Seedance 결과 영상 저장소 주소가 올바르지 않습니다.")
        await download_video(url, target, max_bytes=max_bytes, transport=self.transport)

    @staticmethod
    def failure_message(result):
        if result.get("task_status") == "CANCELED":
            return "Seedance 영상 작업이 취소되었습니다."
        return "Seedance 영상 작업을 완료하지 못했습니다. Replicate 작업 내역을 확인하세요."
