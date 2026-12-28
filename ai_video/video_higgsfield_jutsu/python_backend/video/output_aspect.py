"""Prepare aspect-constrained provider frames and crop final MP4s."""

import os
from pathlib import Path
import subprocess
from uuid import uuid4

from PIL import Image, ImageOps

from ..policy.aspect import CUSTOM_OUTPUT_ASPECTS
from .errors import VideoError
from .media import inspect_video


def provider_aspect(aspect, capabilities, mode):
    if aspect == '7:5':
        if capabilities.provider == 'runway_video' and mode == 'text':
            return '16:9'
        return capabilities.max_landscape_aspect
    if aspect == '5:7':
        return '9:16'
    return aspect


def prepare_provider_frame(source, directory, aspect, capabilities):
    width, height = map(int, aspect.split(':'))
    with Image.open(source) as original:
        original = ImageOps.exif_transpose(original)
        if original.width * height == original.height * width:
            return source
        scale = max((original.width + width - 1) // width,
                    (original.height + height - 1) // height,
                    (capabilities.image_min_side + min(width, height) - 1) // min(width, height))
        scale = min(scale, capabilities.image_max_side // max(width, height))
        canvas = (width * scale, height * scale)
        target = directory / f'aspect-frame-{uuid4().hex}.png'
        ImageOps.pad(original.convert('RGB'), canvas, method=Image.Resampling.LANCZOS).save(target)
        return target


def crop_completed_video(path, aspect):
    """Crop without stretching or dropping the soundtrack, then atomically replace the candidate."""
    if aspect not in CUSTOM_OUTPUT_ASPECTS:
        return None
    source = inspect_video(path)
    aw, ah = map(int, aspect.split(':'))
    factor = min(source['width'] // (2 * aw), source['height'] // (2 * ah)) * 2
    if not factor:
        raise VideoError('완료 영상이 요청 화면 비율로 자르기에는 너무 작습니다.')
    width, height = aw * factor, ah * factor
    cropped = Path(path).with_name(f'aspect-{uuid4().hex}.mp4')
    try:
        # Normalize sample aspect even if the provider happens to return anamorphic media.
        subprocess.run([
            'ffmpeg', '-nostdin', '-v', 'error', '-filter_threads', '1', '-i', str(path),
            '-map', '0:v:0', '-map', '0:a?', '-map_metadata', '-1',
            '-vf', f'crop={width}:{height}:exact=1,setsar=1',
            '-c:v', 'libx264', '-threads', '2', '-preset', 'veryfast', '-crf', '18',
            '-pix_fmt', 'yuv420p', '-c:a', 'copy', '-movflags', '+faststart', str(cropped),
        ], check=True, capture_output=True, timeout=180,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0)
        result = inspect_video(cropped)
        if (result['width'], result['height']) != (width, height):
            raise VideoError('완료 영상의 화면 비율을 확인할 수 없습니다.')
        if abs(result['duration'] - source['duration']) > 1 / source['fps']:
            raise VideoError('화면 비율 변환 후 영상 길이가 원본과 다릅니다.')
        cropped.replace(path)
    except (OSError, subprocess.SubprocessError) as error:
        raise VideoError('완료 영상의 요청 화면 비율 변환에 실패했습니다.') from error
    finally:
        cropped.unlink(missing_ok=True)
    return {'aspect': aspect, 'width': width, 'height': height,
            'sourceWidth': source['width'], 'sourceHeight': source['height']}
