"""Camera and staging MP4 delivery policy and clip preparation."""

from dataclasses import dataclass
import logging
from pathlib import Path
import subprocess

from .errors import VideoError
from .media import inspect_video

CAMERA_MP4_MODE = "camera_mp4"
REFERENCE_CLIP_SECONDS = 15
REFERENCE_CLIP_FPS = 30
CAMERA_MP4_RULE = (
    "Use the reference video for camera framing, camera path, subject placement, "
    "travel direction and shot timing. Use the opening guide and asset images for "
    "appearance. Reconstruct fine body motion, gestures and expressions naturally "
    "from the action and dialogue cues. Replace proxy geometry with the intended assets."
)


def uses_original_reference_mp4(source, source_scene, options, mode):
    if options.get('sceneProjectId') or options.get('cameraActorReference'):
        return False
    if mode == 'video' and source.get('uploadedId'):
        return True
    # Saved previews from the retired local renderer have no remote scene to re-render.
    return (source_scene.get('executionStructure') or {}).get('renderer') == 'local_blender'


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


def wan_reference_trace(job_id, source, *, image_count, first_frame_count=0, has_video=True,
                        guide_image_index=None, guide_status=None, segment=None):
    title = "참조 영상 제출" if has_video else "영상 입력 제출"
    lines = [f"작업 {job_id} · {title}"]
    if source_job := source.get("jobId"):
        lines.append(f"원본 프리비즈 {source_job}")
    if segment is not None:
        label = "카메라·배치 영상 · " if has_video else ""
        lines.append(f"{label}구간 {segment['index']} ({segment['start']:g}~{segment['end']:g}초)")
    elif has_video:
        lines.append("카메라·배치 영상")
    lines.append(f"참조 이미지 {image_count}장")
    if first_frame_count:
        lines.append(f"시작 프레임 지정 · first_frame {first_frame_count}장")
    elif not has_video:
        if image_count:
            reason = "이미지 참조 방식으로 제출"
        else:
            reason = "시작 이미지 없이 제출"
        lines.append(f"시작 프레임 미지정 · first_frame 0장 · {reason}")
    if guide_image_index is not None:
        status = {"verified": "검증 통과", "unverified": "검증 미확정",
                  "rejected": "검증 불일치"}.get(guide_status)
        lines.append(f"공간가이드 Image {guide_image_index} · reference_image · 첫 장면 구도 참조"
                     + (f" · {status}" if status else ""))
    logging.getLogger("uvicorn.error").info("[wan-reference] %s", "\n  ".join(lines))


@dataclass(frozen=True)
class ReferenceClip:
    start: int | float
    end: int | float
    path: Path


def reference_windows(duration):
    if type(duration) is not int or duration < 1:
        raise VideoError("참조 영상 길이는 양의 정수여야 합니다.")
    return [(start, min(start + REFERENCE_CLIP_SECONDS, duration))
            for start in range(0, duration, REFERENCE_CLIP_SECONDS)]


def scene_reference_windows(duration, contract, cues=()):
    """Prefer scene boundaries without cutting a vocal cue, then minimize submissions."""
    fixed = reference_windows(duration)
    if not contract or len(fixed) == 1:
        return fixed
    scale = duration / contract['duration']
    fps = REFERENCE_CLIP_FPS
    total, limit = duration * fps, REFERENCE_CLIP_SECONDS * fps
    scenes = contract['execution']['scenes']
    boundaries = {0, total}
    for previous, current in zip(scenes, scenes[1:]):
        # Prefer scenario scenes over camera sub-shots within the same scene.
        old_scene = previous.get('sourceCard', previous.get('sourceBeat'))
        new_scene = current.get('sourceCard', current.get('sourceBeat'))
        if old_scene is not None and old_scene == new_scene:
            continue
        frame = round(current['start'] * scale * fps)
        if 0 < frame < total:
            boundaries.add(frame)
    natural = sorted(boundaries)
    forced = {frame for left, right in zip(natural, natural[1:])
              for frame in range(left + limit, right, limit)}
    points = sorted(boundaries | forced)
    speech = [(cue['start'], cue['end']) if 'start' in cue and 'end' in cue else cue['sceneInterval']
              for cue in cues]
    actions = [(track['start'] * scale, track['end'] * scale)
               for track in contract['execution'].get('tracks', [])
               if track.get('action') not in ('idle', 'speak') and track.get('channel') != 'expression']

    def crossing(intervals, frame):
        return sum(start < frame / fps - 1e-6 and frame / fps + 1e-6 < end for start, end in intervals)

    costs, next_point = {total: (0, 0, 0, 0)}, {}
    for index in range(len(points) - 2, -1, -1):
        start = points[index]
        candidates = []
        for end in points[index + 1:]:
            if end - start > limit:
                break
            cuts, voice, count, motion = costs[end]
            candidates.append((cuts + (end in forced), voice + crossing(speech, end), count + 1,
                               motion + crossing(actions, end), -end))
        result = min(candidates)
        costs[start], next_point[start] = result[:4], -result[4]
    windows = []
    start = 0
    while start < total:
        end = next_point[start]
        windows.append(tuple(frame // fps if frame % fps == 0 else frame / fps for frame in (start, end)))
        start = end
    return windows


def split_reference_mp4(source, directory, *, duration, windows=None):
    """Create independently decodable reference clips while preserving the source."""
    info = inspect_video(source, min_fps=16, check_dimensions=True)
    if type(duration) is not int or duration < 1 or abs(info["duration"] - duration) > 1 / info["fps"]:
        raise VideoError("프리비즈 원본 길이와 분할 기준 시간이 일치하지 않습니다.")
    directory.mkdir(parents=True, exist_ok=True)
    clips = []
    for start, end in reference_windows(duration) if windows is None else windows:
        path = directory / (f"reference-{start:03d}-{end:03d}.mp4" if type(start) is int and type(end) is int
                            else f"reference-frames-{round(start * REFERENCE_CLIP_FPS):05d}-{round(end * REFERENCE_CLIP_FPS):05d}.mp4")
        partial = path.with_suffix(".partial.mp4")
        try:
            subprocess.run([
                "ffmpeg", "-nostdin", "-v", "error", "-y", "-ss", str(start),
                "-i", str(source), "-t", str(end - start), "-map", "0:v:0",
                "-map", "0:a:0?", "-c:v", "libx264", "-pix_fmt", "yuv420p",
                "-r", str(REFERENCE_CLIP_FPS), "-c:a", "aac", "-movflags", "+faststart", str(partial),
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
