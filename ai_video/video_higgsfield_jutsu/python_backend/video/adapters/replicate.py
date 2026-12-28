"""Replicate video transport and model-specific input adapters."""

import asyncio
from base64 import b64encode
from dataclasses import replace
from datetime import datetime
from decimal import Decimal
from io import BytesIO
import json
import math
from pathlib import Path
import re
import subprocess
from tempfile import TemporaryDirectory

import httpx
from PIL import Image, ImageOps

from ...storage.store import redact
from ..errors import MAX_REFERENCE_BYTES, PromptLengthError, VideoError, VideoGenerationRejected
from ..media import download_video, inspect_video
from ..models import VideoCapabilities, validate_video_input


API = "https://api.replicate.com/v1"
MODEL = "bytedance/seedance-2.0-fast"
HAILUO_MODEL = "minimax/h3"
SEEDANCE_26_MODEL = "bytedance/seedance-2.6"
HAPPYWAN_MODEL = "alibaba/happywan"
_HAPPYWAN_DEFAULT_STYLE = (
    "Unless a different visual style is explicitly requested, render photorealistic live action with natural "
    "skin texture, realistic materials and lighting. Use previs for direction, not its proxy rendering style."
)


def happywan_visual_prompt(prompt, limit, *, enabled=False):
    if not enabled or _HAPPYWAN_DEFAULT_STYLE in prompt:
        return prompt
    styled = "\n\n".join(section for section in (prompt, _HAPPYWAN_DEFAULT_STYLE) if section)
    return styled if len(styled) <= limit else prompt


HAILUO_USD_PER_SECOND = {"768P": Decimal("0.08"), "2K": Decimal("0.13")}
SEEDANCE_VARIANTS = {
    "bytedance/seedance-2.0": ("Seedance 2.0", 15, ("480P", "720P", "1080P", "4K"), 9, 3),
    MODEL: ("Seedance 2.0 Fast", 15, ("480P", "720P"), 9, 3),
    "bytedance/seedance-2.0-mini": ("Seedance 2.0 Mini", 15, ("480P", "720P"), 9, 3),
    "bytedance/seedance-2.5": ("Seedance 2.5", 30, ("480P", "720P", "1080P", "4K"), 30, 10),
    SEEDANCE_26_MODEL: ("Seedance 2.6", 30, ("720P", "4K"), 30, 10),
}
ASPECTS = ("adaptive", "16:9", "9:16", "1:1", "4:3", "3:4", "21:9")
INLINE_IMAGE_BYTES = 256_000
REFERENCE_VIDEO_MIN_PIXELS = {"bytedance/seedance-2.0": 407_696, SEEDANCE_26_MODEL: 407_696}
IMAGE_PRIVACY_CODE = 'InputImageSensitiveContentDetected.PrivacyInformation'
PREDICTION_ID = re.compile(r"[A-Za-z0-9_-]{1,128}")
STATES = {
    "starting": "PENDING",
    "processing": "RUNNING",
    "succeeded": "SUCCEEDED",
    "failed": "FAILED",
    "canceled": "CANCELED",
    "aborted": "CANCELED",
}


def _image_data_uri(path, min_side):
    """Give Seedance typed image bytes without using a file metadata URL."""
    try:
        with Image.open(path) as original:
            native_mime = {'PNG': 'image/png', 'JPEG': 'image/jpeg'}.get(original.format)
            if (native_mime and not getattr(original, 'is_animated', False)
                    and original.getexif().get(274, 1) == 1 and path.stat().st_size <= INLINE_IMAGE_BYTES):
                original.load()
                return f'data:{native_mime};base64,' + b64encode(path.read_bytes()).decode('ascii')
            image = ImageOps.exif_transpose(original)
            transparent = 'A' in image.getbands() or 'transparency' in image.info
            image = image.convert('RGBA' if transparent else 'RGB')
    except (OSError, ValueError, Image.DecompressionBombError):
        raise VideoError('Seedance 참고 이미지를 읽을 수 없습니다.') from None

    # Preserve the full composition and alpha. Reduce only the submission copy.
    short_side, long_side = sorted(image.size)
    max_side = max(1536, round(long_side * min(min_side, short_side) / short_side))
    image.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)
    image_format, mime_type = ('PNG', 'image/png') if transparent else ('JPEG', 'image/jpeg')
    while True:
        settings = ({'optimize': True},) if transparent else (
            {'quality': 90, 'optimize': True}, {'quality': 80, 'optimize': True})
        for options in settings:
            with BytesIO() as buffer:
                image.save(buffer, image_format, **options)
                if buffer.tell() <= INLINE_IMAGE_BYTES:
                    return f'data:{mime_type};base64,' + b64encode(buffer.getvalue()).decode('ascii')
        short_side = min(image.size)
        if short_side <= min_side:
            break
        scale = max(.8, min_side / short_side)
        image = image.resize(tuple(max(1, round(side * scale)) for side in image.size), Image.Resampling.LANCZOS)
    raise VideoError('Seedance 참고 이미지를 인라인 전송 크기 256KB 이내로 준비할 수 없습니다.')


def _upscale_reference_video(source, target, info, min_pixels, max_duration, *, label='Seedance'):
    width, height = info['width'], info['height']
    scale = math.sqrt(min_pixels / (width * height))
    # H.264 yuv420p needs even dimensions. FFmpeg preserves the display ratio via SAR.
    scaled_width, scaled_height = (2 * math.ceil(side * scale / 2) for side in (width, height))
    try:
        subprocess.run([
            'ffmpeg', '-nostdin', '-v', 'error', '-i', str(source),
            '-map', '0:v:0', '-map', '0:a:0?', '-vf', f'scale={scaled_width}:{scaled_height}:flags=lanczos',
            '-fps_mode', 'passthrough', '-c:v', 'libx264', '-pix_fmt', 'yuv420p',
            '-c:a', 'copy', '-movflags', '+faststart', str(target),
        ], check=True, capture_output=True, timeout=120)
    except (OSError, subprocess.SubprocessError):
        raise VideoError(f'{label} 참고 MP4를 공급사 최소 해상도로 변환하지 못했습니다.') from None
    prepared = inspect_video(target, max_duration=max_duration)
    if prepared['width'] * prepared['height'] < min_pixels:
        raise VideoError(f'{label} 참고 MP4는 {min_pixels:,}픽셀 이상이어야 합니다.')
    if (abs(prepared['fps'] - info['fps']) > .001
            or abs(prepared['duration'] - info['duration']) > .5 / info['fps']):
        raise VideoError(f'{label} 참고 MP4 변환 후 프레임 속도 또는 재생 길이가 달라졌습니다.')


def _privacy_failure(error):
    _, marker, payload = error.partition('Failed to generate video:')
    if not marker:
        return None
    try:
        body, _ = json.JSONDecoder().raw_decode(payload.lstrip())
    except ValueError:
        return None
    record = body.get('error') if isinstance(body, dict) else None
    if not isinstance(record, dict) or record.get('code') != IMAGE_PRIVACY_CODE:
        return None
    failure = {'kind': 'reference_image_privacy', 'code': IMAGE_PRIVACY_CODE, 'retryable': False}
    if '(E005)' in error:
        failure['outerCode'] = 'E005'
    param = record.get('param')
    if isinstance(param, str) and re.fullmatch(r'content\[\d{1,3}\]', param):
        failure['param'] = param
    message = record.get('message')
    request_id = re.search(r'\bRequest id:\s*([A-Za-z0-9_-]{8,128})\b', message, re.I) if isinstance(message, str) else None
    if request_id:
        failure['requestId'] = request_id[1]
    return failure


def prediction_submission_path(model):
    return f"/models/{model}/predictions"


class ReplicateVideoAdapter:
    def __init__(self, token, *, transport=None):
        self.token = (token or "").strip()
        self.transport = transport

    @property
    def configured(self):
        return bool(self.token)

    def _classify_failure(self, error):
        return _privacy_failure(error)

    async def _request(self, method, path, action, **kwargs):
        if not self.configured:
            raise VideoError("Replicate 영상 생성을 위한 Replicate API 인증이 필요합니다.")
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
        if media_type.startswith('image/'):
            return await asyncio.to_thread(_image_data_uri, path, self.capabilities.image_min_side)
        if media_type.startswith("video/"):
            max_duration = self.capabilities.max_duration
            info = await asyncio.to_thread(inspect_video, path, max_duration=max_duration)
            min_pixels = REFERENCE_VIDEO_MIN_PIXELS.get(self.capabilities.model, 0)
            if info['width'] * info['height'] < min_pixels:
                with TemporaryDirectory(prefix='seedance-reference-', dir=path.parent) as folder:
                    prepared = Path(folder) / 'reference.mp4'
                    await asyncio.to_thread(_upscale_reference_video, path, prepared, info, min_pixels, max_duration)
                    return await self._upload_file(prepared, media_type)
        return await self._upload_file(path, media_type)

    async def _upload_file(self, path, media_type):
        if path.stat().st_size > MAX_REFERENCE_BYTES:
            raise VideoError("Replicate 로컬 참고 파일은 100MB 이하여야 합니다.")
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
            raise VideoError("Replicate 공간 가이드 입력 방식을 확인하세요.")
        if not guides:
            raise VideoError("Replicate 공간 가이드 이미지가 없습니다.")
        if mode == "spatial_motion" and (spatial_input != "references" or not motion_url):
            raise VideoError("Replicate 동작 영상은 공간 참조 이미지 방식에서 함께 전달할 수 있습니다.")
        if spatial_input == "first_frame":
            if len(guides) != 1:
                raise VideoError("Replicate 시작 이미지 방식에는 가이드 한 장이 필요합니다.")
            return [{"type": "first_frame", "url": guides[0]["url"]}]
        if spatial_input == "first_last":
            if len(guides) != 2:
                raise VideoError("Replicate 시작·종료 이미지 방식에는 가이드 두 장이 필요합니다.")
            return [{"type": kind, "url": guide["url"]}
                    for kind, guide in zip(("first_frame", "last_frame"), guides)]
        limit = self.capabilities.reference_image_limit
        if len(assets) + len(guides) > limit:
            raise VideoError(f"Replicate 참고 에셋과 가이드는 합계 {limit}장까지 전달할 수 있습니다.")
        media = [{"type": "reference_image", "url": item["url"]} for item in [*assets, *guides]]
        if mode == "spatial_motion":
            media.append({"type": "reference_video", "url": motion_url})
        return media

    async def poll(self, task_id, region):
        if not isinstance(task_id, str) or not PREDICTION_ID.fullmatch(task_id):
            raise VideoError("Replicate 작업 ID가 올바르지 않습니다.")
        data = await self._request("GET", "/predictions/" + task_id, "작업 상태 조회")
        if data.get("id") != task_id:
            raise VideoError("Replicate 작업 조회 응답의 ID가 일치하지 않습니다.")
        state = data.get("status")
        result = {"task_status": STATES.get(state, "UNKNOWN") if isinstance(state, str) else "UNKNOWN"}
        raw_usage = data.get("usage")
        usage = dict(raw_usage) if isinstance(raw_usage, dict) else {}
        metrics = data.get("metrics")
        metrics = metrics if isinstance(metrics, dict) else {}
        output_seconds = metrics.get("video_output_duration_seconds")
        if result["task_status"] == "SUCCEEDED" and _numeric_measurement(output_seconds) and output_seconds > 0:
            usage.update(output_video_duration=output_seconds, duration=output_seconds)
        result["_usage"] = usage
        runtime = metrics.get("total_time")
        if not _numeric_measurement(runtime):
            try:
                started = datetime.fromisoformat(data["created_at"])
                completed = datetime.fromisoformat(data["completed_at"])
                runtime = (completed - started).total_seconds()
            except (KeyError, ValueError, TypeError):
                pass
        if _numeric_measurement(runtime):
            result["_latency_ms"] = round(runtime * 1000)
        if result["task_status"] == "SUCCEEDED":
            url = data.get("output")
            if not isinstance(url, str):
                raise VideoError("Replicate 결과 영상 주소를 확인할 수 없습니다.")
            result["video_url"] = url
        elif result['task_status'] in ('FAILED', 'CANCELED') and isinstance(data.get('error'), str):
            if result['task_status'] == 'FAILED' and (failure := self._classify_failure(data['error'])):
                result['provider_failure'] = {**failure, 'provider': self.capabilities.provider,
                                              'model': self.capabilities.model}
                return result
            detail = redact(data['error'])
            detail = re.sub(r'(?:https?://|data:)[^\s"<>]+', '[주소 숨김]', detail)
            detail = re.sub(r'(?<!\w)(?:/tmp/|/var/tmp/)[^\s"<>]+', '[임시 파일]', detail)
            detail = re.sub(r'\br8_[\w-]+', '[인증정보 숨김]', detail)
            if self.token:
                detail = detail.replace(self.token, '[인증정보 숨김]')
            result['error_detail'] = ' '.join(detail.split())[:500].rstrip()
        return result

    async def download(self, url, target, *, max_bytes=MAX_REFERENCE_BYTES):
        try:
            parsed = httpx.URL(url)
        except (ValueError, httpx.InvalidURL, TypeError):
            raise VideoError("Replicate 결과 영상 주소가 올바르지 않습니다.") from None
        host = parsed.host
        if parsed.scheme != "https" or not (host == "replicate.delivery" or host.endswith(".replicate.delivery")):
            raise VideoError("Replicate 결과 영상 저장소 주소가 올바르지 않습니다.")
        await download_video(url, target, max_bytes=max_bytes, transport=self.transport)

    @staticmethod
    def failure_message(result):
        failure = result.get('provider_failure') or {}
        if failure.get('code') == 'FaceDetectionSuspect':
            return 'HappyWan 공급사가 얼굴 감지 정책에 따라 영상 생성을 거절했습니다.'
        if failure.get('kind') == 'reference_image_privacy':
            stylesheet = (failure.get('imageAsset') or {}).get('stylesheetId')
            asset = f'디자인시트 {stylesheet}번 참조 이미지' if type(stylesheet) is int else '참조 이미지'
            return (f'Replicate가 {asset}를 실존 인물 가능성으로 차단했습니다. '
                    '같은 요청을 다시 보내기 전에 에셋 또는 영상 모델을 확인하세요.')
        detail = result.get('error_detail')
        if result.get("task_status") == "CANCELED":
            return "Replicate 영상 작업이 취소되었습니다." + (f' {detail}' if detail else '')
        if detail:
            return f'Replicate 영상 작업 실패 · {detail}'
        return "Replicate 영상 작업을 완료하지 못했습니다. Replicate 작업 내역을 확인하세요."

    async def _submit_prediction(self, inputs):
        # Prediction creation is asynchronous. Do not retry a paid POST.
        try:
            response = await self._request("POST", prediction_submission_path(self.capabilities.model), "영상 생성 제출",
                                           json={"input": inputs})
        except VideoError as error:
            if error.status_code in (400, 401, 402, 403, 404, 405, 413, 415, 422, 429):
                raise VideoGenerationRejected(str(error), status_code=error.status_code) from error
            raise
        task_id = response.get("id")
        if not isinstance(task_id, str) or not PREDICTION_ID.fullmatch(task_id):
            raise VideoError("Replicate 요청의 접수 ID를 확인할 수 없습니다.")
        return task_id


class SeedanceAdapter(ReplicateVideoAdapter):
    capabilities = VideoCapabilities(
        provider="replicate_video",
        label="Seedance 2.0 Fast",
        model=MODEL,
        regions=("global",),
        resolutions=("480P", "720P"),
        min_duration=4,
        max_duration=15,
        max_landscape_aspect="21:9",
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
        super().__init__(token, transport=transport)

    async def submit(self, reference, prompt, duration, resolution, region, *,
                     reference_images=None, reference_audio=None, scene_prompt="",
                     reference_mode="video", ratio="adaptive", final_prompt=None,
                     guide_frames=None, spatial_input="references", generate_audio=True):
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
        if not media and reference_mode != "text":
            raise VideoError("Seedance 참고 이미지를 추가하세요.")
        anchored = bool(media and media[0]["type"] == "first_frame")
        if len(audio) > self.capabilities.reference_audio_limit or audio and (anchored or not media):
            raise VideoError(f"Seedance 참고 음원은 참조 모드에서 최대 {self.capabilities.reference_audio_limit}개까지 전달할 수 있습니다.")
        inputs = {
            "prompt": prompt,
            "duration": duration,
            "resolution": resolution.lower(),
            "aspect_ratio": "adaptive" if anchored else ratio,
            "generate_audio": generate_audio,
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
        return await self._submit_prediction(inputs)


def _numeric_measurement(value):
    return type(value) in (int, float) and math.isfinite(value) and value >= 0


def hailuo_billing_usage(usage, *, duration, resolution, reference_seconds):
    """Apply Replicate list-price metering to a successful H3 prediction."""
    usage = dict(usage or {})
    output_seconds = usage.get("output_video_duration")
    source = "provider_output"
    if not _numeric_measurement(output_seconds) or output_seconds == 0:
        output_seconds, source = duration, "requested_output"
    if not _numeric_measurement(output_seconds) or output_seconds == 0:
        return usage
    usage.update(output_video_duration=output_seconds, duration=output_seconds)
    rate = HAILUO_USD_PER_SECOND.get(str(resolution).upper())
    if rate is None or not _numeric_measurement(reference_seconds) or _numeric_measurement(usage.get("credits_charged")):
        return usage
    amount = float(rate * (Decimal(str(output_seconds)) + Decimal(str(reference_seconds))))
    usage["credits_charged"] = amount
    usage["pricing"] = {
        "formula": "replicate-h3-output-and-reference-v1", "currency": "USD",
        "resolution": resolution, "usd_per_second": float(rate),
        "duration_seconds": output_seconds, "duration_source": source,
        "reference_video_seconds": reference_seconds, "amount": amount,
    }
    return usage


class HailuoAdapter(ReplicateVideoAdapter):
    capabilities = VideoCapabilities(
        provider="replicate_video",
        label="Hailuo 03 (MiniMax H3)",
        model=HAILUO_MODEL,
        prompt_limit=7000,
        prompt_profile="hailuo-03",
        catalog_aliases=(("replicate_video", "hailuo-03"),),
        regions=("global",),
        resolutions=("768P", "2K"),
        reference_modes=("text", "images", "video", "spatial", "spatial_motion"),
        reference_image_limit=9,
        reference_audio_limit=3,
        audio_reference_control="general_reference_not_speaker_bound",
        min_duration=4,
        max_duration=15,
        max_sequence_duration=30,
        use_wan_direction=True,
        require_concrete_ratio=True,
    )

    async def upload(self, path, region, *, media_type="video/mp4"):
        if media_type.startswith("image/"):
            return await self._upload_file(Path(path), media_type)
        return await super().upload(path, region, media_type=media_type)

    async def submit(self, reference, prompt, duration, resolution, region, *,
                     reference_images=None, reference_audio=None, scene_prompt="",
                     reference_mode="video", ratio="adaptive", final_prompt=None,
                     guide_frames=None, spatial_input="references"):
        prompt = final_prompt if final_prompt is not None else prompt
        if not isinstance(prompt, str) or not prompt.strip() or len(prompt) > self.capabilities.prompt_limit:
            raise PromptLengthError("Hailuo 03 최종 영상 프롬프트 길이를 확인하세요.")
        assets = reference_images or []
        audio = reference_audio or []
        spatial = reference_mode in ("spatial", "spatial_motion")
        validate_video_input(self, reference_mode, spatial_input, duration, resolution, region,
                             len(assets) if not spatial or spatial_input == "references" else 0)
        if ratio not in ASPECTS:
            raise VideoError("Hailuo 03 영상 화면비를 확인하세요.")
        if spatial:
            media = self.build_media(reference_mode, spatial_input, assets, guide_frames or [], reference)
        else:
            media = [{"type": "reference_image", "url": item["url"]} for item in assets]
            if reference_mode == "video":
                if not reference:
                    raise VideoError("Hailuo 03 동작 참조 영상이 없습니다.")
                media.append({"type": "reference_video", "url": reference})
        if reference_mode == "images" and not media:
            raise VideoError("Hailuo 03 참고 이미지를 추가하세요.")
        anchored = bool(media and media[0]["type"] == "first_frame")
        if audio and (not media or anchored or len(audio) > self.capabilities.reference_audio_limit):
            raise VideoError("Hailuo 03 참고 음원은 이미지·영상 참조 방식에서 최대 3개까지 사용할 수 있습니다.")
        inputs = {"prompt": prompt, "duration": duration, "resolution": resolution,
                  "ratio": "adaptive" if anchored else "16:9" if ratio == "adaptive" else ratio}
        for item in media:
            kind, url = item["type"], item["url"]
            if kind in ("first_frame", "last_frame"):
                inputs[kind + "_image"] = url
            else:
                inputs.setdefault(kind + "_urls", []).append(url)
        if audio:
            inputs["reference_audio_urls"] = audio
        return await self._submit_prediction(inputs)

class HappyWanAdapter(ReplicateVideoAdapter):
    capabilities = VideoCapabilities(
        provider="replicate_video", label="HappyWan", model=HAPPYWAN_MODEL,
        catalog_aliases=(("replicate_video", "happywan"),),
        regions=("global",), reference_modes=("text", "images", "video", "spatial", "spatial_motion"),
        reference_image_limit=50, reference_audio_limit=10, prompt_limit=25000,
        min_duration=2, max_duration=45, use_wan_direction=True, max_landscape_aspect="21:9",
        audio_reference_control="general_reference_not_speaker_bound",
    )

    def _classify_failure(self, error):
        if re.search(r'\bE005\b', error) and re.search(r'\bFaceDetectionSuspect\b', error):
            return {'kind': 'content_policy_violation', 'code': 'FaceDetectionSuspect',
                    'outerCode': 'E005', 'retryable': False}
        return super()._classify_failure(error)

    async def upload(self, path, region, *, media_type="video/mp4"):
        if media_type.startswith("video/"):
            info = await asyncio.to_thread(inspect_video, path, max_duration=45, min_fps=24, check_dimensions=True)
            if info["duration"] < 2 or info["fps"] > 60:
                raise VideoError("HappyWan 참조 영상은 2~45초, 24~60fps여야 합니다.")
        return await self._upload_file(Path(path), media_type)

    async def submit(self, reference, prompt, duration, resolution, region, *,
                     reference_images=None, reference_audio=None, scene_prompt="",
                     reference_mode="video", ratio="adaptive", final_prompt=None,
                     guide_frames=None, spatial_input="references", generate_audio=True):
        prompt = final_prompt if final_prompt is not None else prompt
        if not isinstance(prompt, str) or len(prompt) > self.capabilities.prompt_limit:
            raise PromptLengthError("HappyWan 프롬프트는 25,000자 이하여야 합니다.")
        assets, guides, audio = reference_images or [], guide_frames or [], reference_audio or []
        validate_video_input(self, reference_mode, spatial_input, duration, resolution, region,
                             len(assets) + len(guides))
        if ratio not in ASPECTS:
            raise VideoError("HappyWan 화면비를 확인하세요.")
        if reference_mode in ("spatial", "spatial_motion"):
            if spatial_input != "references" and (assets or audio or reference):
                raise VideoError("HappyWan 시작·종료 프레임은 참조 에셋·영상·음원과 함께 사용할 수 없습니다.")
            media = self.build_media(reference_mode, spatial_input, assets, guides, reference)
        else:
            media = [{"type": "reference_image", "url": item["url"]} for item in assets]
            if reference_mode == "video":
                if not reference:
                    raise VideoError("HappyWan 참조 영상이 없습니다.")
                media.append({"type": "reference_video", "url": reference})
        if len(audio) > self.capabilities.reference_audio_limit:
            raise VideoError("HappyWan 참조 음원은 최대 10개입니다.")
        if reference_mode == "images" and not media:
            raise VideoError("HappyWan 참조 이미지가 없습니다.")
        if not (prompt.strip() or media or audio):
            raise VideoError("HappyWan 프롬프트 또는 참조 자료가 필요합니다.")
        inputs = {"prompt": prompt, "duration": duration, "resolution": resolution.lower(),
                  "aspect_ratio": ratio, "generate_audio": generate_audio,
                  "task_type": "reference" if audio or any(i["type"].startswith("reference_") for i in media) else "auto"}
        for item in media:
            kind, url = item["type"], item["url"]
            if kind in ("first_frame", "last_frame"):
                inputs[kind + "_image"] = url
            else:
                inputs.setdefault(kind + "s", []).append(url)
        if audio:
            inputs["reference_audios"] = audio
        return await self._submit_prediction(inputs)
