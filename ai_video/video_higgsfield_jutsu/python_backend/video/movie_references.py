"""Soft opening-layout and edited continuity references for movie clips."""

import hashlib
from pathlib import Path

from PIL import Image

from ..movie_jobs import is_uuid
from ..movie_storyboard import STORYBOARD_STYLE, storyboard_file
from ..storage.media_archive import ArchiveError
from .errors import VideoError
from .media import inspect_video
from .segments import extract_boundary_frame


def movie_reference_options(manager, context, aspect):
    references = {}
    if link := context.get("storyboardLayout"):
        if link.get("projectId") != context["projectId"]:
            raise VideoError("콘티가 현재 영화 프로젝트에 속하지 않습니다.")
        try:
            _, frame = storyboard_file(manager.root, link["projectId"], link["boardId"], link["index"])
        except (OSError, ValueError, TypeError) as error:
            raise VideoError("클립에 연결한 콘티를 읽을 수 없습니다.") from error
        if frame.get("style") == STORYBOARD_STYLE:
            if frame["aspect"] != aspect or frame.get("lookSha256") != context["lookSha256"]:
                raise VideoError("현재 기획과 화면 비율로 손그림 콘티를 다시 생성하세요.")
            references["openingLayout"] = {**link, "sha256": frame["sha256"]}

    if "previousBoundary" in context:
        boundary = context["previousBoundary"]
        job_id = boundary.get("jobId")
        start, count = boundary.get("startFrame"), boundary.get("frameCount")
        job = manager.store.get(job_id) if is_uuid(job_id) else None
        linked = (job or {}).get("options", {}).get("movieProductionContext") or {}
        if (not job or job["state"] != "completed" or linked.get("projectId") != context["projectId"]
                or linked.get("clipId") != context.get("previousClipId")):
            raise VideoError("연속 클립에는 직전 클립의 완성 영상을 채택하세요.")
        if type(start) is not int or type(count) is not int or start < 0 or count <= 0:
            raise VideoError("직전 클립의 편집 구간을 확인하세요.")
        asset = manager.result_asset(job)
        if not asset:
            raise VideoError("직전 채택 영상의 원본을 찾을 수 없습니다.")
        references["previousEnd"] = {"jobId": job_id, "archiveKey": asset["key"], "endFrame": start + count}
    return references


def prepare_movie_reference_images(manager, references, directory, minimum_side):
    from ..movie import FPS

    directory.mkdir(parents=True, exist_ok=True)
    images = []
    if layout := references.get("openingLayout"):
        try:
            source, frame = storyboard_file(manager.root, layout["projectId"], layout["boardId"], layout["index"])
        except (OSError, ValueError) as error:
            raise VideoError("클립에 연결한 콘티를 읽을 수 없습니다.") from error
        if frame["sha256"] != layout["sha256"] or frame.get("style") != STORYBOARD_STYLE:
            raise VideoError("영상 생성 요청 이후 손그림 콘티가 변경됐습니다.")
        images.append(("openingLayout", source))
    if previous := references.get("previousEnd"):
        try:
            source = manager.service.archive.path(previous["archiveKey"])
        except (OSError, ArchiveError) as error:
            raise VideoError("직전 채택 영상의 원본이 만료되었거나 삭제되었습니다.") from error
        end_frame = previous["endFrame"]
        if end_frame > int(inspect_video(source)["duration"] * FPS + .01):
            raise VideoError("직전 클립의 편집 종료 위치가 원본 영상의 길이를 초과합니다.")
        boundary = directory / "previous-end.png"
        extract_boundary_frame(source, end_frame / FPS, boundary, fps=FPS)
        images.append(("previousEnd", boundary))

    result = []
    for purpose, source in images:
        path = Path(source)
        if minimum_side:
            with Image.open(path) as original:
                if min(original.size) < minimum_side:
                    scale = minimum_side / min(original.size)
                    path = directory / (purpose + "-resized.png")
                    original.resize(tuple(round(side * scale) for side in original.size), Image.Resampling.LANCZOS).save(path)
        result.append({"purpose": purpose, "path": path, "sha256": hashlib.sha256(path.read_bytes()).hexdigest()})
    return result


def movie_reference_prompt(image_count, references):
    lines = []
    for index, item in enumerate(references, image_count + 1):
        if item["purpose"] == "openingLayout":
            lines.append(f"Image {index} is a pencil storyboard for the opening composition only. Use its shot size, "
                         "camera angle and blocking. Render live action with the faces, wardrobe and setting from "
                         "the assigned assets. Keep the pencil lines and sketch style out of the video.")
        else:
            lines.append(f"Image {index} is the last visible frame of the previous edited clip. At the start, "
                         "continue the established pose, movement, prop contacts and wardrobe. Follow the current "
                         "shot's camera and staging instructions when the angle changes.")
    return "\n\n" + "\n".join(lines) if lines else ""
