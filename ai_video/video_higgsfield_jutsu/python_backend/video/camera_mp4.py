"""Camera and staging MP4 delivery policy and clip preparation."""

from dataclasses import dataclass
from pathlib import Path
import subprocess

from .errors import VideoError
from .media import inspect_video

CAMERA_MP4_MODE = "camera_mp4"
REFERENCE_CLIP_SECONDS = 15
CAMERA_MP4_RULE = (
    "Use the reference video for camera framing, camera path, subject placement, "
    "travel direction and shot timing. Use the opening guide and asset images for "
    "appearance. Reconstruct fine body motion, gestures and expressions naturally "
    "from the action and dialogue cues. Replace proxy geometry with the intended assets."
)


def uses_camera_staging(options, *, sends_video, confirmed, provider=None):
    return sends_video and (
        provider == "wan"
        or bool(options.get("cameraMp4Reference"))
        or (options.get("characterMotion") == "independent" and not confirmed)
    )


def supports_video_edit(adapter, options):
    return not options.get("cameraMp4Reference") and getattr(adapter, "supports_reference_edit", False)


def inspect_camera_mp4(path, provider):
    if provider == "wan":
        return inspect_video(path, max_duration=REFERENCE_CLIP_SECONDS, min_fps=16, check_dimensions=True)
    return inspect_video(path, max_duration=REFERENCE_CLIP_SECONDS)


@dataclass(frozen=True)
class ReferenceClip:
    start: int
    end: int
    path: Path


def reference_windows(duration):
    if type(duration) is not int or duration < 1:
        raise VideoError("참조 영상 길이는 양의 정수여야 합니다.")
    return [(start, min(start + REFERENCE_CLIP_SECONDS, duration))
            for start in range(0, duration, REFERENCE_CLIP_SECONDS)]


def split_reference_mp4(source, directory, *, duration):
    """Create independently decodable reference clips while preserving the source."""
    info = inspect_video(source, min_fps=16, check_dimensions=True)
    if type(duration) is not int or duration < 1 or abs(info["duration"] - duration) > 1 / info["fps"]:
        raise VideoError("프리비즈 원본 길이와 분할 기준 시간이 일치하지 않습니다.")
    directory.mkdir(parents=True, exist_ok=True)
    clips = []
    for start, end in reference_windows(duration):
        path = directory / f"reference-{start:03d}-{end:03d}.mp4"
        partial = path.with_suffix(".partial.mp4")
        try:
            subprocess.run([
                "ffmpeg", "-nostdin", "-v", "error", "-y", "-ss", str(start),
                "-i", str(source), "-t", str(end - start), "-map", "0:v:0",
                "-map", "0:a:0?", "-c:v", "libx264", "-pix_fmt", "yuv420p",
                "-r", "30", "-c:a", "aac", "-movflags", "+faststart", str(partial),
            ], check=True, capture_output=True, timeout=120)
            encoded = inspect_camera_mp4(partial, "wan")
            if abs(encoded["duration"] - (end - start)) > 1 / encoded["fps"]:
                raise VideoError("분할된 참조 영상 길이가 지정 구간과 일치하지 않습니다.")
            partial.replace(path)
        except (OSError, subprocess.SubprocessError) as error:
            raise VideoError("참조 MP4 분할에 실패했습니다.") from error
        finally:
            partial.unlink(missing_ok=True)
        clips.append(ReferenceClip(start, end, path))
    return clips
