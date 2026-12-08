"""Optional camera and staging MP4 delivery policy."""

from .media import inspect_video

CAMERA_MP4_MODE = "camera_mp4"
CAMERA_MP4_RULE = (
    "Use the reference video for camera framing, camera path, subject placement, "
    "travel direction and shot timing. Use the opening guide and asset images for "
    "appearance. Reconstruct fine body motion, gestures and expressions naturally "
    "from the action and dialogue cues. Replace proxy geometry with the intended assets."
)


def uses_camera_staging(options, *, sends_video, confirmed):
    return sends_video and (
        bool(options.get("cameraMp4Reference"))
        or (options.get("characterMotion") == "independent" and not confirmed)
    )


def supports_video_edit(adapter, options):
    return not options.get("cameraMp4Reference") and getattr(adapter, "supports_reference_edit", False)


def inspect_camera_mp4(path, provider):
    if provider == "wan":
        return inspect_video(path, max_duration=15, min_fps=16, check_dimensions=True)
    return inspect_video(path, max_duration=15)
