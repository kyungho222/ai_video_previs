"""Soft opening-layout and edited continuity references for movie clips."""

import hashlib
import logging
from math import ceil
from pathlib import Path
from tempfile import TemporaryDirectory

from PIL import Image, ImageOps

from ..movie_jobs import is_uuid
from ..movie_storyboard import STORYBOARD_STYLE, storyboard_file
from ..spatial.spatial_guide_frames import sample_frames
from ..storage.media_archive import ArchiveError
from .errors import GuideError, VideoError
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
        references["previousEnd"] = {"jobId": job_id, "archiveKey": asset["key"],
                                     "startFrame": start, "endFrame": start + count}
    return references


def _previous_look_sheet(source, directory, start_frame, end_frame, source_fps, edit_fps):
    first = ceil(start_frame * source_fps / edit_fps)
    last = ceil(end_frame * source_fps / edit_fps) - 1
    if last - first < 3:
        return None
    # Early, middle and late samples from the edited interval. The actual
    # boundary image is also submitted on its own.
    indices = [round(first + (last - first) * index / 3) for index in range(4)]
    with TemporaryDirectory(dir=directory) as work:
        samples = sample_frames(source, Path(work), 4, "references", frame_indices=indices)
        source_width, source_height = samples[0]["width"], samples[0]["height"]
        scale = min(1.0, 640 / max(source_width, source_height))
        width, height = max(1, round(source_width * scale)), max(1, round(source_height * scale))
        padding = 6
        sheet = Image.new("RGB", (2 * width + padding, 2 * height + padding), (20, 20, 20))
        for i, sample in enumerate(samples):
            with Image.open(sample["path"]) as frame:
                fitted = ImageOps.contain(frame.convert("RGB"), (width, height), Image.Resampling.LANCZOS)
                x = i % 2 * (width + padding) + (width - fitted.width) // 2
                y = i // 2 * (height + padding) + (height - fitted.height) // 2
                sheet.paste(fitted, (x, y))
        path = directory / "previous-look.png"
        sheet.save(path)
    return path, [sample["time"] for sample in samples]


def prepare_movie_reference_images(manager, references, directory, minimum_side, *, include_previous_look=False):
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
        images.append(("openingLayout", source, {}))
    if previous := references.get("previousEnd"):
        try:
            source = manager.service.archive.path(previous["archiveKey"])
        except (OSError, ArchiveError) as error:
            raise VideoError("직전 채택 영상의 원본이 만료되었거나 삭제되었습니다.") from error
        end_frame = previous["endFrame"]
        source_info = inspect_video(source)
        if end_frame > int(source_info["duration"] * FPS + .01):
            raise VideoError("직전 클립의 편집 종료 위치가 원본 영상의 길이를 초과합니다.")
        boundary = directory / "previous-end.png"
        extract_boundary_frame(source, end_frame / FPS, boundary, fps=FPS)
        images.append(("previousEnd", boundary, {}))
        start_frame = previous.get("startFrame")
        if include_previous_look and type(start_frame) is int and 0 <= start_frame < end_frame:
            try:
                if sampled := _previous_look_sheet(source, directory, start_frame, end_frame, source_info["fps"], FPS):
                    path, times = sampled
                    images.append(("previousLook", path, {"sampleTimes": times}))
            except (GuideError, OSError, ValueError) as error:
                logging.getLogger(__name__).info("직전 채택 영상의 구간 참조 추출 생략 · %s · %s",
                                                previous["jobId"], type(error).__name__)

    result = []
    for purpose, source, evidence in images:
        path = Path(source)
        if minimum_side:
            with Image.open(path) as original:
                if min(original.size) < minimum_side:
                    scale = minimum_side / min(original.size)
                    path = directory / (purpose + "-resized.png")
                    original.resize(tuple(round(side * scale) for side in original.size), Image.Resampling.LANCZOS).save(path)
        result.append({"purpose": purpose, "path": path, "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                       **evidence})
    return result


def movie_continuity_appearance(store, previous, metadata, direction):
    from ..movie import FPS

    prior = (store.get(previous["jobId"]) or {}).get("metadata") or {}
    previous_timeline = (prior.get("deliveryDirection") or {}).get("appearanceTimeline") or {}
    boundary_time = (previous["endFrame"] - 0.5) / FPS
    prior_scene = next((scene for scene in previous_timeline.get("scenes", ())
                        if scene["time"][0] <= boundary_time < scene["time"][1]), {})
    states = {row["id"]: row["appearance"] for row in previous_timeline.get("states", ())}
    previous_delivery = prior.get("referenceDelivery") or {}
    prior_looks = {row["objectId"]: dict(row) for row in previous_delivery.get("movieAppearance", ())}
    for row in previous_delivery.get("movieWardrobe", ()):
        prior_looks.setdefault(row["objectId"], {}).setdefault("clothing", row["clothing"])
    for actor in (prior.get("characterDirection") or {}).get("cast", ()):
        for ident in actor.get("source_object_ids", ()):
            for key in ("description", "clothing"):
                if value := (actor.get("appearance") or {}).get(key):
                    prior_looks.setdefault(ident, {}).setdefault(key, value)
    for actor in prior_scene.get("objects", ()):
        for key in ("description", "clothing"):
            if value := states.get(actor["state"], {}).get(key):
                prior_looks.setdefault(actor["object"], {})[key] = value

    # Explicit wardrobe assets retain their existing image-to-wearer instructions.
    asset_wearers = {row["objectId"] for row in direction.get("wardrobeBindings", ())}
    looks = {}
    for actor in (metadata.get("characterDirection") or {}).get("cast", ()):
        for ident in actor.get("source_object_ids", ()):
            prior_look = prior_looks.get(ident, {})
            current = actor.get("appearance") or {}
            fields = {}
            for key in ("description", "clothing"):
                if key == "clothing" and ident in asset_wearers:
                    continue
                if value := prior_look.get(key) or current.get(key):
                    fields[key] = " ".join(value.split())
            if fields:
                looks[ident] = {"objectId": ident, **fields}
    return list(looks.values())


def movie_continuity_context(store, previous, current):
    prior = (store.get(previous["jobId"]) or {}).get("options", {}).get("movieProductionContext") or {}
    prior_location, current_location = prior.get("location") or {}, current.get("location") or {}
    same_place = "location" not in current or not prior_location or current_location.get("id") == prior_location.get("id")
    fields = {"style": prior.get("visualStyle") or current.get("visualStyle"),
              "setting": (current.get("setting") or prior.get("setting")) if same_place else current.get("setting"),
              "previousAction": current.get("previousAction"), "previousEnding": current.get("previousVisual")}
    return {key: value for key, value in fields.items() if value}


def movie_reference_prompt(image_count, references, appearance=(), context=None):
    lines = []
    for index, item in enumerate(references, image_count + 1):
        if item["purpose"] == "openingLayout":
            lines.append(f"Image {index} is a pencil storyboard for the opening composition only. Use its shot size, "
                         "camera angle and blocking. Render live action with the faces, wardrobe and setting from "
                         "the assigned assets. Keep the pencil lines and sketch style out of the video.")
        elif item["purpose"] == "previousEnd":
            lines.append(f"Image {index} is the last visible frame of the previous edited clip. At the start, "
                         "continue visible poses and prop contacts. If it shows only a detail, use the other references "
                         "for off-camera performers and the wider environment. Follow the current shot's framing.")
        elif item["purpose"] == "previousLook":
            lines.append(f"Image {index} is a chronological four-frame reference sheet from the previous edited clip. "
                         "Read top left to bottom right. Use it to keep visible faces, clothing, lighting, mood, setting "
                         "and the effects of earlier actions consistent. Never render the sheet or replay its shots.")
    if appearance:
        lines.append("Prior appearance by character. Keep these traits unless the current scene specifies a change. "
                     "Follow assigned character and wardrobe images.")
        lines.extend(f'{row["objectId"]}: ' + " | ".join(row[key] for key in ("description", "clothing") if key in row)
                     for row in appearance)
    for key, label in (("style", "Continue the visual tone where compatible"),
                       ("setting", "Keep this location and lighting unless the scene changes"),
                       ("previousAction", "Prior scripted action for context only"),
                       ("previousEnding", "Prior ending state to carry into the current action")):
        if value := (context or {}).get(key):
            lines.append(f"{label}: {value}")
    if any(item["purpose"] == "previousEnd" for item in references):
        lines.append("Continue the current scene from the prior outcome. Do not replay earlier actions or dialogue.")
    return "\n\n" + "\n".join(lines) if lines else ""
