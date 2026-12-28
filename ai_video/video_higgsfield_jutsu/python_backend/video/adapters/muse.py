"""Meta Muse Video 2 transport for the shared video generation pipeline."""

import asyncio
import math
from pathlib import Path
import re
import subprocess
from tempfile import TemporaryDirectory
from uuid import uuid4

import httpx

from ..errors import MAX_REFERENCE_BYTES, PromptLengthError, VideoError, VideoGenerationRejected
from ..media import inspect_video
from ..models import VideoCapabilities, validate_video_input


API = "https://api.meta.ai/v1"
MODEL = "muse-video-2.0"
SIZES = {
    "16:9": (1280, 720), "9:16": (720, 1280), "4:3": (960, 720),
    "3:4": (720, 960), "1:1": (720, 720), "21:9": (1680, 720),
}
VIDEO_ID = re.compile(r"video[_-][A-Za-z0-9_-]{1,160}")
FILE_ID = re.compile(r"file[_-][A-Za-z0-9_-]{1,160}")
CONTENT_URL = re.compile(re.escape(API) + r"/videos/(video[_-][A-Za-z0-9_-]{1,160})/content")
MEDIA_MENTIONS = re.compile(
    r'"(?:\\[^\r\n]|[^"\\\r\n])*"|“[^”\r\n]*”|(?<![@\w])(?P<kind>Image|Video|Audio)[ \t]+(?P<index>[1-9]\d?)\b',
    re.IGNORECASE,
)
STATES = {"queued": "PENDING", "in_progress": "RUNNING", "completed": "SUCCEEDED", "failed": "FAILED"}


def _prepare_reference(source, target):
    info = inspect_video(source)
    if not 4 <= info["duration"] <= 30:
        raise VideoError("Muse Video 2 참조 영상은 4~30초여야 합니다.")
    ratio = info["width"] / info["height"]
    width, height = min(SIZES.values(), key=lambda size: abs(math.log(size[0] / size[1] / ratio)))
    filters = (
        f"scale={width}:{height}:force_original_aspect_ratio=decrease:force_divisible_by=2,"
        f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2,setsar=1,fps=24"
    )
    try:
        subprocess.run(
            ["ffmpeg", "-nostdin", "-v", "error", "-i", str(source), "-map", "0:v:0",
             "-map_metadata", "-1", "-vf", filters, "-an", "-c:v", "libx264", "-pix_fmt",
             "yuv420p", "-movflags", "+faststart", str(target)],
            check=True, capture_output=True, timeout=120,
        )
    except (OSError, subprocess.SubprocessError):
        raise VideoError("Muse Video 2의 720p·24fps 참조 영상 변환에 실패했습니다.") from None
    normalized = inspect_video(target)
    if not 4 <= normalized["duration"] <= 30 or normalized["fps"] != 24 or (
        normalized["width"], normalized["height"]
    ) != (width, height):
        raise VideoError("변환된 Muse Video 2 참조 영상의 규격이 맞지 않습니다.")


class MuseVideoAdapter:
    capabilities = VideoCapabilities(
        provider="meta_video", label="Muse Video 2", model=MODEL,
        regions=("global",), resolutions=("720P",),
        reference_modes=("text", "images", "video", "spatial", "spatial_motion"),
        spatial_inputs=("references",), reference_image_limit=20, reference_audio_limit=5,
        min_duration=4, max_duration=30, max_landscape_aspect="21:9", use_wan_direction=True, require_concrete_ratio=True,
        audio_reference_control="general_reference_not_speaker_bound",
    )

    def __init__(self, token, *, transport=None):
        self.token = (token or "").strip()
        self.transport = transport

    @property
    def configured(self):
        return bool(self.token)

    def _client(self):
        if not self.configured:
            raise VideoError("Muse Video 2를 사용하려면 Meta Model API 키가 필요합니다.")
        return httpx.AsyncClient(
            timeout=httpx.Timeout(90, connect=15), follow_redirects=False, trust_env=False,
            transport=self.transport, headers={"Authorization": f"Bearer {self.token}"},
        )

    async def _request(self, method, path, action, **kwargs):
        try:
            async with self._client() as client:
                response = await client.request(method, API + path, **kwargs)
        except httpx.RequestError:
            raise VideoError(f"Meta {action} 연결에 실패했습니다.") from None
        try:
            data = response.json()
        except ValueError:
            data = None
        if not response.is_success:
            error = data.get("error") if isinstance(data, dict) else None
            code = error.get("code") if isinstance(error, dict) else None
            message = f"Meta {action} 실패 (HTTP {response.status_code})."
            if code == "content_policy_violation":
                raise VideoError("Meta가 콘텐츠 정책에 따라 영상 입력을 거부했습니다.",
                                 status_code=response.status_code)
            if path == "/videos" and method == "POST" and response.status_code in (
                400, 401, 402, 403, 404, 413, 415, 422, 429,
            ):
                raise VideoGenerationRejected(message, status_code=response.status_code)
            raise VideoError(message, status_code=response.status_code)
        if not isinstance(data, dict):
            raise VideoError(f"Meta {action} 응답 형식을 확인할 수 없습니다.")
        return data

    async def upload(self, path, region, *, media_type="video/mp4"):
        path = Path(path)
        if not media_type.startswith("video/"):
            return await self._upload_file(path, media_type)
        with TemporaryDirectory(prefix="muse-reference-", dir=path.parent) as directory:
            target = Path(directory) / "reference.mp4"
            await asyncio.to_thread(_prepare_reference, path, target)
            return await self._upload_file(target, "video/mp4")

    async def _upload_file(self, path, media_type):
        if path.stat().st_size > MAX_REFERENCE_BYTES:
            raise VideoError("Muse Video 2 참고 파일은 서비스 한도인 100MB 이하여야 합니다.")
        with path.open("rb") as content:
            data = await self._request(
                "POST", "/files", "참고 파일 업로드",
                data={"purpose": "user_data", "expires_after[anchor]": "created_at",
                      "expires_after[seconds]": "86400"},
                files={"file": (path.name, content, media_type)},
            )
        file_id = data.get("id")
        if not isinstance(file_id, str) or not FILE_ID.fullmatch(file_id):
            raise VideoError("Meta 참고 파일 ID를 확인할 수 없습니다.")
        return file_id

    def build_media(self, mode, spatial_input, assets, guides, motion_url):
        if mode in ("spatial", "spatial_motion") and (spatial_input != "references" or not guides):
            raise VideoError("Muse Video 2 공간 가이드는 참조 이미지 방식으로 전달해야 합니다.")
        media = [{"type": "reference_image", "url": item["url"]} for item in [*assets, *guides]]
        if mode in ("video", "spatial_motion"):
            if not motion_url:
                raise VideoError("Muse Video 2 참조 영상이 없습니다.")
            media.append({"type": "reference_video", "url": motion_url})
        if mode == "images" and not media:
            raise VideoError("Muse Video 2 참조 이미지가 없습니다.")
        return media

    @staticmethod
    def prepare_prompt(prompt, *, image_count, video_count, audio_count, generate_audio=True):
        counts = {"image": image_count, "video": video_count, "audio": audio_count}

        def replace(match):
            if match["kind"] is None:
                return match[0]
            kind = match["kind"].lower()
            index = int(match["index"])
            return f"@{kind.title()}{index}" if index <= counts[kind] else match[0]

        prompt = MEDIA_MENTIONS.sub(replace, prompt)
        silence = "Keep the clip silent, with no dialogue, music or sound effects."
        if not generate_audio and not audio_count and not prompt.endswith(silence):
            prompt += f"\n{silence}"
        return prompt

    async def submit(self, reference, prompt, duration, resolution, region, *,
                     reference_images=None, reference_audio=None, scene_prompt="",
                     reference_mode="video", ratio="adaptive", final_prompt=None,
                     guide_frames=None, spatial_input="references", generate_audio=True):
        prompt = final_prompt if final_prompt is not None else prompt
        assets, guides, audio = reference_images or [], guide_frames or [], reference_audio or []
        validate_video_input(self, reference_mode, spatial_input, duration, resolution, region,
                             len(assets) + len(guides))
        ratio = "16:9" if ratio == "adaptive" else ratio
        if ratio not in SIZES:
            raise VideoError("Muse Video 2 화면비를 확인하세요.")
        if len(audio) > self.capabilities.reference_audio_limit:
            raise VideoError("Muse Video 2 참조 음원은 최대 5개입니다.")
        if not isinstance(prompt, str) or not prompt.strip():
            raise VideoError("Muse Video 2 프롬프트가 필요합니다.")
        media = self.build_media(reference_mode, spatial_input, assets, guides, reference)
        prompt = self.prepare_prompt(
            prompt, image_count=len(assets) + len(guides),
            video_count=int(reference_mode in ("video", "spatial_motion")),
            audio_count=len(audio), generate_audio=generate_audio,
        )
        if len(prompt) > self.capabilities.prompt_limit:
            raise PromptLengthError("Muse Video 2 프롬프트가 서비스 입력 한도를 초과했습니다.")
        payload = {"model": MODEL, "prompt": prompt, "duration": duration,
                   "resolution": resolution.lower(), "ratio": ratio}
        for item in [*media, *({"type": "reference_audio", "url": value} for value in audio)]:
            file_id = item["url"]
            if not isinstance(file_id, str) or not FILE_ID.fullmatch(file_id):
                raise VideoError("Muse Video 2 참조는 업로드된 Meta 파일 ID가 필요합니다.")
            payload.setdefault(item["type"] + "s", []).append({"file_id": file_id})
        data = await self._request("POST", "/videos", "영상 생성 제출", json=payload)
        task_id = data.get("id")
        if not isinstance(task_id, str) or not VIDEO_ID.fullmatch(task_id):
            raise VideoError("Meta 영상 생성 접수 ID를 확인할 수 없습니다.")
        return task_id

    async def poll(self, task_id, region):
        if not isinstance(task_id, str) or not VIDEO_ID.fullmatch(task_id):
            raise VideoError("Meta 작업 ID가 올바르지 않습니다.")
        data = await self._request("GET", "/videos/" + task_id, "작업 상태 조회")
        state = data.get("status")
        if data.get("id") != task_id or not isinstance(state, str) or state not in STATES:
            raise VideoError("Meta 영상 작업 상태를 확인할 수 없습니다.")
        status = STATES[state]
        result = {"task_status": status}
        if status == "SUCCEEDED":
            result["video_url"] = f"{API}/videos/{task_id}/content"
        elif status == "FAILED":
            error = data.get("error")
            error = error if isinstance(error, dict) else {}
            blocked = error.get("code") == "content_policy_violation"
            result["provider_failure"] = {
                "kind": "content_policy_violation" if blocked else "meta_generation_failed",
                "retryable": not blocked and error.get("retryable") is True,
            }
        started, completed = data.get("created_at"), data.get("completed_at")
        if type(started) is int and type(completed) is int and completed >= started:
            result["_latency_ms"] = (completed - started) * 1000
        return result

    async def download(self, url, target, *, max_bytes=MAX_REFERENCE_BYTES):
        if not isinstance(url, str) or not CONTENT_URL.fullmatch(url):
            raise VideoError("Meta 결과 영상 주소가 올바르지 않습니다.")
        target = Path(target)
        target.parent.mkdir(parents=True, exist_ok=True)
        temporary = target.with_name(f".{target.name}.{uuid4().hex}.part")
        try:
            async with self._client() as client, client.stream("GET", url) as response:
                if not response.is_success:
                    raise VideoError(f"Meta 결과 영상 다운로드 실패 (HTTP {response.status_code}).",
                                     status_code=response.status_code)
                size = 0
                with temporary.open("xb") as content:
                    async for chunk in response.aiter_bytes():
                        size += len(chunk)
                        if size > max_bytes:
                            raise VideoError("Meta 결과 영상이 서비스 다운로드 한도를 초과했습니다.")
                        content.write(chunk)
                if not size:
                    raise VideoError("Meta 결과 영상이 비어 있습니다.")
            temporary.replace(target)
        except httpx.RequestError:
            raise VideoError("Meta 결과 영상 다운로드 연결에 실패했습니다.") from None
        finally:
            temporary.unlink(missing_ok=True)

    @staticmethod
    def failure_message(result):
        if (result.get("provider_failure") or {}).get("kind") == "content_policy_violation":
            return "Meta가 콘텐츠 정책에 따라 생성 결과를 거부했습니다."
        return "Meta Muse Video 2 영상 작업을 완료하지 못했습니다."
