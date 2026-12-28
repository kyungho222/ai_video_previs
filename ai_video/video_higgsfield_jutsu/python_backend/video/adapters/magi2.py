"""MAGI-2 reference-to-video adapter for fal's asynchronous API."""

import asyncio
from pathlib import Path
import re

import httpx

from ..errors import (
    MAX_AUDIO_BYTES,
    MAX_IMAGE_BYTES,
    MAX_REFERENCE_BYTES,
    PromptLengthError,
    VideoError,
    VideoGenerationRejected,
)
from ..media import download_video, inspect_video
from ..models import VideoCapabilities, validate_video_input


MODEL = "sand-ai/magi-2/reference-to-video"
QUEUE_URL = "https://queue.fal.run"
REQUESTS_URL = f"{QUEUE_URL}/sand-ai/magi-2/requests"
STORAGE_TOKEN_URL = "https://rest.fal.ai/storage/auth/token?storage_type=fal-cdn-v3"
UPLOAD_URL = "https://v3.fal.media/files/upload"
TASK_ID = re.compile(r"[A-Za-z0-9_-]{1,128}")
ASPECT_RATIOS = frozenset(("21:9", "16:9", "4:3", "1:1", "3:4", "9:16"))
MEDIA_FIELDS = {
    "reference_image": "reference_image_urls",
    "reference_video": "reference_video_urls",
}
UPLOAD_LIMITS = {
    "image/png": MAX_IMAGE_BYTES,
    "image/jpeg": MAX_IMAGE_BYTES,
    "image/webp": MAX_IMAGE_BYTES,
    "video/mp4": MAX_REFERENCE_BYTES,
    "video/quicktime": MAX_REFERENCE_BYTES,
    "audio/wav": MAX_AUDIO_BYTES,
    "audio/mpeg": MAX_AUDIO_BYTES,
}


def _https_url(value):
    try:
        url = httpx.URL(value)
    except (TypeError, ValueError, httpx.InvalidURL):
        return False
    return url.scheme == "https" and bool(url.host) and not url.userinfo


def _fal_media_url(value):
    if not _https_url(value):
        return False
    host = httpx.URL(value).host
    return host == "fal.media" or host.endswith(".fal.media")


class Magi2Adapter:
    capabilities = VideoCapabilities(
        provider="fal_video", label="MAGI-2", model=MODEL,
        regions=("global",), resolutions=("1080P",),
        reference_modes=("images", "video", "spatial", "spatial_motion"),
        spatial_inputs=("references",), reference_image_limit=10, reference_audio_limit=5,
        min_duration=4, max_duration=30, max_landscape_aspect="21:9", prompt_limit=15000, require_concrete_ratio=True,
        audio_reference_control="general_reference_not_speaker_bound",
    )

    def __init__(self, token, *, transport=None):
        self.token = (token or "").strip()
        self.transport = transport

    @property
    def configured(self):
        return bool(self.token)

    async def _request(self, method, url, action, *, authorization=None, headers=None, **kwargs):
        if not self.configured:
            raise VideoError("MAGI-2를 사용하려면 fal API 키가 필요합니다.")
        request_headers = {
            "Authorization": authorization if authorization is not None else f"Key {self.token}",
            "Accept": "application/json",
        }
        request_headers.update(headers or {})
        try:
            async with httpx.AsyncClient(
                timeout=httpx.Timeout(90, connect=15), follow_redirects=False,
                trust_env=False, transport=self.transport,
            ) as client:
                response = await client.request(method, url, headers=request_headers, **kwargs)
        except httpx.RequestError:
            raise VideoError(f"MAGI-2 {action} 연결에 실패했습니다.") from None
        if not response.is_success:
            raise VideoError(f"MAGI-2 {action} 실패 (HTTP {response.status_code}).",
                             status_code=response.status_code)
        try:
            data = response.json()
        except ValueError:
            data = None
        if not isinstance(data, dict):
            raise VideoError(f"MAGI-2 {action} 응답 형식을 확인할 수 없습니다.")
        return data

    async def upload(self, path, region, *, media_type="video/mp4"):
        path = Path(path)
        limit = UPLOAD_LIMITS.get(media_type)
        if limit is None:
            raise VideoError("MAGI-2가 지원하지 않는 참조 파일 형식입니다.")
        size = path.stat().st_size
        if not 0 < size <= limit:
            raise VideoError("MAGI-2 참조 파일이 비어 있거나 서비스 크기 한도를 초과했습니다.")
        if media_type.startswith("video/"):
            info = await asyncio.to_thread(inspect_video, path)
            if not 2 <= info["duration"] <= 30:
                raise VideoError("MAGI-2 참조 영상 길이는 2~30초여야 합니다.")

        credentials = await self._request("POST", STORAGE_TOKEN_URL, "업로드 인증", json={})
        token, token_type = credentials.get("token"), credentials.get("token_type")
        if not isinstance(token, str) or not token or not isinstance(token_type, str) or not token_type:
            raise VideoError("MAGI-2 참조 파일 업로드 인증을 확인할 수 없습니다.")
        result = await self._request(
            "POST", UPLOAD_URL, "참조 파일 업로드", authorization=f"{token_type} {token}",
            headers={"Content-Type": media_type},
            content=await asyncio.to_thread(path.read_bytes),
        )
        url = result.get("access_url")
        if not _fal_media_url(url):
            raise VideoError("MAGI-2 참조 파일 주소를 확인할 수 없습니다.")
        return url

    def build_media(self, mode, spatial_input, assets, guides, motion_url):
        if mode in ("spatial", "spatial_motion") and (spatial_input != "references" or not guides):
            raise VideoError("MAGI-2 시작 구도는 참조 이미지로 전달해야 합니다.")
        media = [{"type": "reference_image", "url": item["url"]} for item in [*assets, *guides]]
        if mode in ("video", "spatial_motion"):
            if not motion_url:
                raise VideoError("MAGI-2 참조 영상이 없습니다.")
            media.append({"type": "reference_video", "url": motion_url})
        if not media:
            raise VideoError("MAGI-2 참조 이미지 또는 영상이 필요합니다.")
        return media

    async def submit(self, reference, prompt, duration, resolution, region, *,
                     reference_images=None, reference_audio=None, scene_prompt="",
                     reference_mode="video", ratio="adaptive", final_prompt=None,
                     guide_frames=None, spatial_input="references", generate_audio=True):
        assets, guides, audio = reference_images or [], guide_frames or [], reference_audio or []
        validate_video_input(self, reference_mode, spatial_input, duration, resolution, region,
                             len(assets) + len(guides))
        ratio = "16:9" if ratio == "adaptive" else ratio
        if ratio not in ASPECT_RATIOS:
            raise VideoError("MAGI-2 화면비를 확인하세요.")
        if len(audio) > self.capabilities.reference_audio_limit:
            raise VideoError("MAGI-2 참조 음원은 최대 5개입니다.")
        if type(generate_audio) is not bool:
            raise VideoError("MAGI-2 오디오 생성 설정을 확인하세요.")

        prompt = final_prompt if final_prompt is not None else prompt
        if not isinstance(prompt, str):
            raise VideoError("MAGI-2 프롬프트 형식을 확인하세요.")
        if len(prompt) > self.capabilities.prompt_limit:
            raise PromptLengthError("MAGI-2 프롬프트가 15,000자 한도를 초과했습니다.")
        payload = {"duration": duration, "aspect_ratio": ratio, "generate_audio": generate_audio,
                   "enable_prompt_expansion": False}
        if prompt.strip():
            payload["prompt"] = prompt
        for item in self.build_media(reference_mode, spatial_input, assets, guides, reference):
            payload.setdefault(MEDIA_FIELDS[item["type"]], []).append(item["url"])
        if audio:
            payload["reference_audio_urls"] = list(audio)
        if any(not _https_url(url) for field in (*MEDIA_FIELDS.values(), "reference_audio_urls")
               for url in payload.get(field, ())):
            raise VideoError("MAGI-2 참조 파일은 외부에서 접근 가능한 HTTPS 주소가 필요합니다.")

        # A connection failure may occur after acceptance. Leave the POST unretried.
        try:
            result = await self._request("POST", f"{QUEUE_URL}/{MODEL}", "영상 생성 제출", json=payload)
        except VideoError as error:
            if error.status_code in (400, 401, 402, 403, 404, 413, 415, 422, 429):
                raise VideoGenerationRejected(str(error), status_code=error.status_code) from error
            raise
        task_id = result.get("request_id")
        if not isinstance(task_id, str) or not TASK_ID.fullmatch(task_id):
            raise VideoError("MAGI-2 영상 생성 접수 ID를 확인할 수 없습니다.")
        return task_id

    async def poll(self, task_id, region):
        if not isinstance(task_id, str) or not TASK_ID.fullmatch(task_id):
            raise VideoError("MAGI-2 작업 ID가 올바르지 않습니다.")
        url = f"{REQUESTS_URL}/{task_id}"
        data = await self._request("GET", f"{url}/status", "작업 상태 조회")
        state = data.get("status")
        if state == "IN_QUEUE":
            return {"task_status": "PENDING"}
        if state == "IN_PROGRESS":
            return {"task_status": "RUNNING"}
        if state != "COMPLETED":
            raise VideoError("MAGI-2 영상 작업 상태를 확인할 수 없습니다.")
        if data.get("error") or data.get("error_type"):
            return {"task_status": "FAILED"}

        result = await self._request("GET", url, "결과 조회")
        video = result.get("video")
        video_url = video.get("url") if isinstance(video, dict) else None
        if not _fal_media_url(video_url):
            raise VideoError("MAGI-2 결과 영상 주소를 확인할 수 없습니다.")
        return {"task_status": "SUCCEEDED", "video_url": video_url}

    async def download(self, url, target, *, max_bytes=MAX_REFERENCE_BYTES):
        if not _fal_media_url(url):
            raise VideoError("MAGI-2 결과 영상 저장소 주소가 올바르지 않습니다.")
        await download_video(url, target, max_bytes=max_bytes, transport=self.transport)

    @staticmethod
    def failure_message(result):
        return "MAGI-2 영상 작업을 완료하지 못했습니다. fal 작업 내역을 확인하세요."
