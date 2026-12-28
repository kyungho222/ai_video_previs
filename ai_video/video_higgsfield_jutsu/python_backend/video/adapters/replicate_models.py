"""Model-specific payloads for Replicate's current video models."""

import asyncio
from dataclasses import replace
from pathlib import Path
import re

from ..errors import PromptLengthError, VideoError
from ..media import inspect_video
from ..models import VideoCapabilities, validate_video_input
from .replicate import ASPECTS, SEEDANCE_26_MODEL, ReplicateVideoAdapter, SeedanceAdapter


KLING_45_MODEL = "kwaivgi/kling-v4.5-preview"
PIXVERSE_V7_MODEL = "pixverse/pixverse-v7"
_MEDIA_MENTION = re.compile(
    r'"(?:\\[^\r\n]|[^"\\\r\n])*"|“[^”\r\n]*”|'
    r'(?<![@[\w])(?P<kind>image|video|audio)[ \t]+(?P<index>[1-9]\d?)\b',
    re.IGNORECASE,
)


def _reference_mentions(prompt, counts, format_reference):
    def replace_mention(match):
        kind = match["kind"]
        if not kind:
            return match[0]
        kind = kind.lower()
        index = int(match["index"])
        return format_reference(kind, index) if index <= counts[kind] else match[0]

    return _MEDIA_MENTION.sub(replace_mention, prompt)


class Seedance26Adapter(SeedanceAdapter):
    capabilities = replace(
        SeedanceAdapter.capabilities, model=SEEDANCE_26_MODEL,
        reference_modes=("text", "images", "video", "spatial", "spatial_motion"),
        image_min_side=300, image_max_side=6000, image_max_aspect=2.5,
    )

    def __init__(self, token, *, transport=None):
        super().__init__(token, transport=transport, model=SEEDANCE_26_MODEL)

    def build_media(self, mode, spatial_input, assets, guides, motion_url):
        if spatial_input != "references" and (assets or motion_url):
            raise VideoError("Seedance 2.6 시작·종료 프레임은 다른 참조 에셋과 함께 사용할 수 없습니다.")
        return super().build_media(mode, spatial_input, assets, guides, motion_url)

    @staticmethod
    def prepare_prompt(prompt, *, image_count, video_count, audio_count, generate_audio=True):
        return _reference_mentions(
            prompt, {"image": image_count, "video": video_count, "audio": audio_count},
            lambda kind, index: f"[{kind.title()}{index}]",
        )


class Kling45PreviewAdapter(ReplicateVideoAdapter):
    capabilities = VideoCapabilities(
        provider="replicate_video", label="Kling 4.5 Preview", model=KLING_45_MODEL,
        catalog_aliases=(("replicate_video", "kling-4.5-preview"),),
        regions=("global",), resolutions=("480P", "1080P"),
        reference_modes=("text", "spatial"), spatial_inputs=("first_frame", "first_last"),
        reference_image_limit=2, image_min_side=300, image_max_aspect=2.5,
        min_duration=3, max_duration=45, prompt_limit=22000, use_wan_direction=True, max_landscape_aspect="21:9",
    )

    async def submit(self, reference, prompt, duration, resolution, region, *,
                     reference_images=None, reference_audio=None, scene_prompt="",
                     reference_mode="text", ratio="adaptive", final_prompt=None,
                     guide_frames=None, spatial_input="references"):
        prompt = final_prompt if final_prompt is not None else prompt
        assets, guides = reference_images or [], guide_frames or []
        validate_video_input(self, reference_mode, spatial_input, duration, resolution, region,
                             len(assets) + len(guides))
        if reference or assets or reference_audio:
            raise VideoError("Kling 4.5 Preview에는 시작·종료 프레임만 이미지 입력으로 사용할 수 있습니다.")
        if not isinstance(prompt, str) or not 1 <= len(prompt.strip()) <= self.capabilities.prompt_limit:
            raise PromptLengthError("Kling 4.5 Preview 프롬프트는 1~22,000자로 입력하세요.")
        inputs = {"prompt": prompt, "duration": duration, "resolution": resolution.lower()}
        if reference_mode == "spatial":
            for item in self.build_media(reference_mode, spatial_input, [], guides, None):
                inputs["start_image" if item["type"] == "first_frame" else "end_image"] = item["url"]
        else:
            ratio = "16:9" if ratio == "adaptive" else ratio
            if ratio not in ("16:9", "9:16", "1:1", "21:9"):
                raise VideoError("Kling 4.5 Preview 텍스트 영상의 화면비를 확인하세요.")
            inputs["aspect_ratio"] = ratio
        return await self._submit_prediction(inputs)


class PixVerseV7Adapter(ReplicateVideoAdapter):
    capabilities = VideoCapabilities(
        provider="replicate_video", label="PixVerse V7", model=PIXVERSE_V7_MODEL,
        regions=("global",), resolutions=("480P", "720P", "1080P", "2K"),
        reference_modes=("text", "images", "video", "spatial", "spatial_motion"),
        spatial_inputs=("references", "first_frame"),
        reference_image_limit=30, reference_audio_limit=5, image_max_side=4096, image_max_aspect=4,
        min_duration=3, max_duration=60, use_wan_direction=True, max_landscape_aspect="21:9",
        audio_reference_control="general_reference_not_speaker_bound",
    )

    async def upload(self, path, region, *, media_type="video/mp4"):
        path = Path(path)
        if media_type.startswith("video/"):
            if path.stat().st_size > 50 * 1024 * 1024:
                raise VideoError("PixVerse V7 참조 영상은 50MB 이하여야 합니다.")
            info = await asyncio.to_thread(inspect_video, path, max_duration=30)
            if info["duration"] < 3 or max(info["width"], info["height"]) > 1920:
                raise VideoError("PixVerse V7 참조 영상은 3~30초, 긴 변 1920px 이하여야 합니다.")
            return await self._upload_file(path, media_type)
        return await super().upload(path, region, media_type=media_type)

    @staticmethod
    def prepare_prompt(prompt, *, image_count, video_count, audio_count, generate_audio=True):
        return _reference_mentions(
            prompt, {"image": image_count, "video": video_count, "audio": audio_count},
            lambda kind, index: f"@{kind}{index}",
        )

    async def submit(self, reference, prompt, duration, resolution, region, *,
                     reference_images=None, reference_audio=None, scene_prompt="",
                     reference_mode="text", ratio="adaptive", final_prompt=None,
                     guide_frames=None, spatial_input="references", generate_audio=True):
        prompt = final_prompt if final_prompt is not None else prompt
        assets, guides, audio = reference_images or [], guide_frames or [], reference_audio or []
        validate_video_input(self, reference_mode, spatial_input, duration, resolution, region,
                             len(assets) + len(guides))
        if not isinstance(prompt, str) or not 1 <= len(prompt.strip()) <= self.capabilities.prompt_limit:
            raise PromptLengthError("PixVerse V7 프롬프트는 1~20,000자로 입력하세요.")
        if ratio not in (*ASPECTS, "3:2", "2:3"):
            raise VideoError("PixVerse V7 영상 화면비를 확인하세요.")
        spatial = reference_mode in ("spatial", "spatial_motion")
        anchored = spatial and spatial_input == "first_frame"
        if anchored and (assets or audio or reference):
            raise VideoError("PixVerse V7 시작 프레임은 다른 참조 미디어와 함께 사용할 수 없습니다.")
        if spatial:
            media = self.build_media(reference_mode, spatial_input, assets, guides, reference)
        else:
            media = [{"type": "reference_image", "url": item["url"]} for item in assets]
            if reference_mode == "video":
                if not reference:
                    raise VideoError("PixVerse V7 참조 영상이 없습니다.")
                media.append({"type": "reference_video", "url": reference})
        if len(audio) > self.capabilities.reference_audio_limit or audio and not media:
            raise VideoError("PixVerse V7 참조 음원은 이미지 또는 영상과 함께 최대 5개를 사용할 수 있습니다.")
        if reference_mode == "images" and not media:
            raise VideoError("PixVerse V7 참조 이미지가 없습니다.")
        inputs = {"prompt": prompt, "duration": duration, "quality": resolution.lower(),
                  "generate_audio_switch": generate_audio}
        if anchored:
            inputs["image"] = media[0]["url"]
        else:
            inputs["aspect_ratio"] = ("auto" if media else "16:9") if ratio == "adaptive" else ratio
            for item in media:
                inputs.setdefault(item["type"] + "s", []).append(item["url"])
            if audio:
                inputs["reference_audios"] = audio
        return await self._submit_prediction(inputs)
