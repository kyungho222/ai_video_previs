"""Adapters for the video models advertised by the central catalog."""

import asyncio
import math
from pathlib import Path
from tempfile import TemporaryDirectory

from .replicate import ReplicateVideoAdapter, _upscale_reference_video
from .replicate_models import _reference_mentions
from ..errors import PromptLengthError, VideoError
from ..media import inspect_video
from ..models import VideoCapabilities, validate_video_input


KLING_40 = "kwaivgi/kling-v4.0"
KLING_30 = "kwaivgi/kling-v3-video"
HAILUO_02 = "minimax/hailuo-02"
VEO_31 = "google/veo-3.1"
GROK_15 = "xai/grok-imagine-video-1.5"


def validate_prompt(capabilities, prompt, *, utf16=False):
    if not isinstance(prompt, str) or not prompt.strip():
        raise PromptLengthError(f"{capabilities.label} 프롬프트를 입력하세요.")
    length = len(prompt.encode("utf-16-le")) // 2 if utf16 else len(prompt)
    if length > capabilities.prompt_limit:
        raise PromptLengthError(f"{capabilities.label} 프롬프트는 {capabilities.prompt_limit:,}자 이하여야 합니다.")


def frame_inputs(adapter, mode, spatial_input, assets, guides, reference, audio):
    if reference or audio:
        raise VideoError("선택한 모델은 참조 MP4 또는 참조 음원 입력을 지원하지 않습니다.")
    if mode == "text":
        if assets or guides:
            raise VideoError("텍스트 방식에서는 이미지 입력을 해제하세요.")
        return []
    if mode == "images":
        if len(assets) != 1 or guides:
            raise VideoError("시작 이미지 한 장을 선택하세요.")
        return [{"type": "first_frame", "url": assets[0]["url"]}]
    if assets:
        raise VideoError("시작·종료 프레임과 별도 참조 이미지를 함께 전달할 수 없습니다.")
    return adapter.build_media(mode, spatial_input, [], guides, None)


def add_frames(payload, frames, first_key, last_key=None):
    fields = {"first_frame": first_key, "last_frame": last_key}
    for frame in frames:
        key = fields[frame["type"]]
        if key is None:
            raise VideoError("선택한 모델은 종료 프레임을 지원하지 않습니다.")
        payload[key] = frame["url"]


class Kling40Adapter(ReplicateVideoAdapter):
    capabilities = VideoCapabilities(
        provider="replicate_video", model=KLING_40, label="콰이쇼우 클링 4.0", regions=("global",),
        resolutions=("720P", "1080P"), min_duration=3, max_duration=30, prompt_limit=11000, max_landscape_aspect="21:9",
        reference_modes=("text", "images", "video", "spatial", "spatial_motion"),
        reference_image_limit=10, image_min_side=300, image_max_aspect=2.5,
        strict_selection=True, asset_only_min=1,
        reference_note="참조 MP4는 3~30초이며 종횡비를 유지해 최소 700px로 변환합니다. 이미지 합계 최대 10장.",
    )

    async def upload(self, path, region, *, media_type="video/mp4"):
        if not media_type.startswith("video/"):
            return await super().upload(path, region, media_type=media_type)
        path = Path(path)
        info = await asyncio.to_thread(inspect_video, path, max_duration=30)
        width, height = info["width"], info["height"]
        if info["duration"] < 3 or max(width, height) > 4553:
            raise VideoError("클링 4.0 참조 MP4는 3~30초, 각 변 700~4553px이어야 합니다.")
        if min(width, height) >= 700:
            return await self._upload_file(path, media_type)
        scale = 700 / min(width, height)
        if math.ceil(max(width, height) * scale / 2) * 2 > 4553:
            raise VideoError("클링 4.0 참조 MP4의 가로세로 비율로는 공급사 해상도 조건을 충족할 수 없습니다.")
        with TemporaryDirectory(prefix="kling-reference-", dir=path.parent) as folder:
            prepared = Path(folder) / "reference.mp4"
            await asyncio.to_thread(_upscale_reference_video, path, prepared, info,
                                    math.ceil(width * height * scale ** 2), 30, label="클링 4.0")
            return await self._upload_file(prepared, media_type)

    @staticmethod
    def prepare_prompt(prompt, *, image_count, video_count, audio_count, generate_audio=True):
        return _reference_mentions(prompt, {"image": image_count, "video": video_count, "audio": 0},
                                   lambda kind, index: f"@{kind}_{index}")

    async def submit(self, reference, prompt, duration, resolution, region, *,
                     reference_images=None, reference_audio=None, scene_prompt="",
                     reference_mode="text", ratio="adaptive", final_prompt=None,
                     guide_frames=None, spatial_input="references"):
        prompt = prompt if final_prompt is None else final_prompt
        assets, guides = reference_images or [], guide_frames or []
        validate_video_input(self, reference_mode, spatial_input, duration, resolution, region, len(assets) + len(guides))
        validate_prompt(self.capabilities, prompt)
        if reference_audio:
            raise VideoError("클링 4.0은 참조 음원 입력을 지원하지 않습니다.")
        spatial = reference_mode in ("spatial", "spatial_motion")
        has_video = reference_mode in ("video", "spatial_motion")
        if has_video != bool(reference):
            raise VideoError("클링 4.0 참조 MP4와 선택된 입력 방식을 확인하세요.")
        if spatial and spatial_input != "references" and assets:
            raise VideoError("클링 4.0의 현재 프레임 방식에서는 별도 에셋을 함께 보낼 수 없습니다.")
        media = (self.build_media(reference_mode, spatial_input, assets, guides, reference) if spatial else
                 [{"type": "reference_image", "url": item["url"]} for item in assets])
        if (reference_mode == "images" and not media) or (reference_mode == "text" and media):
            raise VideoError("클링 4.0의 참조 이미지와 생성 방식을 확인하세요.")
        payload = {"prompt": prompt, "duration": duration, "resolution": resolution.lower()}
        for item in media:
            kind = item["type"]
            if kind in ("first_frame", "last_frame"):
                add_frames(payload, [item], "start_image", "end_image")
            elif kind == "reference_image":
                payload.setdefault("reference_images", []).append(item["url"])
        if has_video:
            payload["reference_videos"] = [reference]
        if "start_image" not in payload:
            ratio = "16:9" if ratio == "adaptive" else ratio
            if ratio not in ("16:9", "9:16", "1:1", "21:9"):
                raise VideoError("클링 4.0 화면 비율을 확인하세요.")
            payload["aspect_ratio"] = ratio
        return await self._submit_prediction(payload)


class Kling30Adapter(ReplicateVideoAdapter):
    capabilities = VideoCapabilities(
        provider="replicate_video", model=KLING_30, label="콰이쇼우 클링 3", regions=("global",),
        resolutions=("720P", "1080P", "4K"), min_duration=3, max_duration=15, prompt_limit=2500,
        reference_modes=("text", "spatial"), spatial_inputs=("first_frame", "first_last"),
        reference_image_limit=2, image_min_side=300, image_max_aspect=2.5,
        strict_selection=True, native_audio_switch=True, use_wan_direction=True,
        reference_note="텍스트 또는 시작·종료 프레임을 사용합니다.",
    )

    async def submit(self, reference, prompt, duration, resolution, region, *,
                     reference_images=None, reference_audio=None, scene_prompt="",
                     reference_mode="text", ratio="adaptive", final_prompt=None,
                     guide_frames=None, spatial_input="references", generate_audio=True):
        prompt = prompt if final_prompt is None else final_prompt
        assets, guides = reference_images or [], guide_frames or []
        validate_video_input(self, reference_mode, spatial_input, duration, resolution, region, len(assets) + len(guides))
        validate_prompt(self.capabilities, prompt)
        frames = frame_inputs(self, reference_mode, spatial_input, assets, guides, reference, reference_audio)
        payload = {"prompt": prompt, "duration": duration, "generate_audio": generate_audio,
                   "mode": {"720P": "standard", "1080P": "pro", "4K": "4k"}[resolution]}
        add_frames(payload, frames, "start_image", "end_image")
        if not frames:
            ratio = "16:9" if ratio == "adaptive" else ratio
            if ratio not in ("16:9", "9:16", "1:1"):
                raise VideoError("클링 3 텍스트 영상은 16:9, 9:16, 1:1을 지원합니다.")
            payload["aspect_ratio"] = ratio
        return await self._submit_prediction(payload)


class Hailuo02Adapter(ReplicateVideoAdapter):
    capabilities = VideoCapabilities(
        provider="replicate_video", model=HAILUO_02, label="미니맥스 하일루오 02", regions=("global",),
        resolutions=("768P", "1080P", "512P"), min_duration=6, max_duration=10,
        duration_choices=(6, 10), duration_by_resolution=(("1080P", (6,)), ("512P", (6,))),
        reference_modes=("text", "spatial"), spatial_inputs=("first_frame", "first_last"),
        reference_image_limit=2, prompt_limit=2000, strict_selection=True,
        reference_note="10초는 768P에서 선택할 수 있습니다. 텍스트 또는 시작·종료 프레임을 사용합니다.",
    )

    async def submit(self, reference, prompt, duration, resolution, region, *,
                     reference_images=None, reference_audio=None, scene_prompt="",
                     reference_mode="text", ratio="adaptive", final_prompt=None,
                     guide_frames=None, spatial_input="references"):
        prompt = prompt if final_prompt is None else final_prompt
        assets, guides = reference_images or [], guide_frames or []
        validate_video_input(self, reference_mode, spatial_input, duration, resolution, region, len(assets) + len(guides))
        validate_prompt(self.capabilities, prompt)
        frames = frame_inputs(self, reference_mode, spatial_input, assets, guides, reference, reference_audio)
        payload = {"prompt": prompt, "duration": duration, "resolution": resolution.lower(), "prompt_optimizer": False}
        add_frames(payload, frames, "first_frame_image", "last_frame_image")
        return await self._submit_prediction(payload)


class Veo31Adapter(ReplicateVideoAdapter):
    capabilities = VideoCapabilities(
        provider="replicate_video", model=VEO_31, label="구글 비오 3.1", regions=("global",),
        resolutions=("720P", "1080P"), min_duration=4, max_duration=8, duration_choices=(4, 6, 8),
        duration_by_reference=(("images", (8,)), ("references", (8,))),
        reference_modes=("text", "images", "spatial"), spatial_inputs=("references", "first_frame", "first_last"),
        reference_image_limit=3, image_min_side=300, strict_selection=True, asset_only_min=1,
        native_audio_switch=True, use_wan_direction=True,
        reference_note="캐릭터·배경 참조 이미지는 1~3장, 출력 8초를 사용합니다. 시작·종료 프레임은 별도 방식입니다.",
    )

    async def submit(self, reference, prompt, duration, resolution, region, *,
                     reference_images=None, reference_audio=None, scene_prompt="",
                     reference_mode="text", ratio="adaptive", final_prompt=None,
                     guide_frames=None, spatial_input="references", generate_audio=True):
        prompt = prompt if final_prompt is None else final_prompt
        assets, guides = reference_images or [], guide_frames or []
        validate_video_input(self, reference_mode, spatial_input, duration, resolution, region, len(assets) + len(guides))
        validate_prompt(self.capabilities, prompt)
        ratio = "16:9" if ratio == "adaptive" else ratio
        if ratio not in ("16:9", "9:16"):
            raise VideoError("비오 3.1은 16:9와 9:16을 지원합니다.")
        payload = {"prompt": prompt, "duration": duration, "resolution": resolution.lower(),
                   "aspect_ratio": ratio, "generate_audio": generate_audio}
        if reference_mode == "images" or reference_mode == "spatial" and spatial_input == "references":
            if reference or reference_audio or not (assets or guides):
                raise VideoError("비오 3.1 참조 모드에는 참조 이미지 1~3장이 필요합니다.")
            payload["reference_images"] = [item["url"] for item in (*assets, *guides)]
        else:
            frames = frame_inputs(self, reference_mode, spatial_input, assets, guides, reference, reference_audio)
            add_frames(payload, frames, "image", "last_frame")
        return await self._submit_prediction(payload)


class GrokImagine15Adapter(ReplicateVideoAdapter):
    capabilities = VideoCapabilities(
        provider="replicate_video", model=GROK_15, label="그록 이매진 비디오 1.5", regions=("global",),
        resolutions=("480P", "720P"), min_duration=1, max_duration=15, reference_modes=("images", "spatial"),
        spatial_inputs=("first_frame",), reference_image_limit=1, strict_selection=True, asset_only_min=1,
        reference_note="시작 이미지 1장이 필수입니다.",
    )

    async def submit(self, reference, prompt, duration, resolution, region, *,
                     reference_images=None, reference_audio=None, scene_prompt="",
                     reference_mode="images", ratio="adaptive", final_prompt=None,
                     guide_frames=None, spatial_input="references"):
        prompt = prompt if final_prompt is None else final_prompt
        assets, guides = reference_images or [], guide_frames or []
        validate_video_input(self, reference_mode, spatial_input, duration, resolution, region, len(assets) + len(guides))
        validate_prompt(self.capabilities, prompt)
        frames = frame_inputs(self, reference_mode, spatial_input, assets, guides, reference, reference_audio)
        ratio = "auto" if ratio == "adaptive" else ratio
        if ratio not in ("auto", "16:9", "9:16", "1:1", "4:3", "3:4", "3:2", "2:3"):
            raise VideoError("그록 이매진 비디오 1.5 화면 비율을 확인하세요.")
        return await self._submit_prediction({"prompt": prompt, "image": frames[0]["url"], "duration": duration,
                                              "resolution": resolution.lower(), "aspect_ratio": ratio})
