"""Frame sampling and existing key-scene selection."""
import asyncio
import json
import math
from pathlib import Path
from ..video.errors import GuideError

def sample_frames(source, directory, count, input_format, *, frame_indices=None, frame_fractions=None):
    import cv2

    if type(count) is not int or not 1 <= count <= 64:
        raise GuideError("공간 가이드는 1~64장으로 지정하세요.")
    count = 1 if input_format == "first_frame" else 2 if input_format == "first_last" else count
    cap = cv2.VideoCapture(str(source))
    try:
        total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
        fps = cap.get(cv2.CAP_PROP_FPS)
        if total < 1 or not fps or not math.isfinite(fps):
            raise GuideError("프리비즈에서 공간 가이드 프레임을 읽을 수 없습니다.")
        if frame_fractions is not None:
            frame_indices = [min(total - 1, int(fraction * total)) for fraction in frame_fractions]
        result = []
        if frame_indices is not None:
            count = len(frame_indices)
        for index in range(count):
            frame = (
                frame_indices[index]
                if frame_indices is not None
                else round(index * (total - 1) / (count - 1)) if count > 1 else 0
            )
            if type(frame) is not int or not 0 <= frame < total:
                raise GuideError("선택한 공간 가이드 프레임이 올바르지 않습니다.")
            cap.set(cv2.CAP_PROP_POS_FRAMES, frame)
            ok, pixels = cap.read()
            if not ok:
                raise GuideError("공간 가이드의 원본 프레임을 읽지 못했습니다.")
            path = directory / f"layout-{index}.png"
            if not cv2.imwrite(str(path), pixels):
                raise GuideError("공간 가이드 원본 프레임 저장에 실패했습니다.")
            result.append(
                {
                    "index": index,
                    "frame": frame,
                    "time": round(frame / fps, 4),
                    "path": path,
                    "width": pixels.shape[1],
                    "height": pixels.shape[0],
                }
            )
        return result
    finally:
        cap.release()


SCENE_CRITERIA = (
    "scene_transition",
    "camera_change",
    "character_appearance",
    "staging_change",
    "final_framing",
)


SCENE_REASON_LABELS = {
    "scene_transition": "씬 전환",
    "camera_change": "카메라 변화",
    "character_appearance": "캐릭터 등장·재등장",
    "staging_change": "배치 변화",
    "final_framing": "최종 구도",
}


def spatial_guide_budget(asset_count, requested="auto", *, image_limit=10):
    capacity = image_limit - asset_count
    if capacity < 1:
        raise GuideError(f"원본 에셋과 공간 가이드 합계가 모델 한도 {image_limit}장을 초과합니다.")
    if requested == "auto":
        return capacity
    if type(requested) is not int or not 1 <= requested <= 64 or requested > capacity:
        raise GuideError(f"에셋과 공간 가이드 합계를 모델 한도 {image_limit}장 이내로 설정하세요.")
    return requested


def scene_candidates(source, directory, *, maximum=64):
    """Survey the entire clip; retain temporal coverage plus strong visual-change candidates."""
    import cv2
    import numpy as np

    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    cap = cv2.VideoCapture(str(source))
    try:
        total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
        fps = cap.get(cv2.CAP_PROP_FPS)
        if total < 1 or not math.isfinite(fps) or fps <= 0:
            raise GuideError("주요 씬 분석용 프리비즈를 읽을 수 없습니다.")
        # All of the clip is surveyed; bound analysis work for very long uploads.
        step = max(1, round(fps * 0.5), math.ceil(total / 4096))
        changes = []
        previous = None
        for frame in range(0, total, step):
            cap.set(cv2.CAP_PROP_POS_FRAMES, frame)
            ok, pixels = cap.read()
            if not ok:
                continue
            small = cv2.resize(pixels, (160, 90))
            gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
            hist = cv2.calcHist([small], [0, 1, 2], None, [8, 8, 8], [0, 256, 0, 256, 0, 256])
            cv2.normalize(hist, hist)
            if previous is not None:
                score = (
                    float(cv2.compareHist(previous[1], hist, cv2.HISTCMP_BHATTACHARYYA))
                    + 0.5 * float(np.mean(cv2.absdiff(previous[0], gray))) / 255
                )
                if score > 0.12:
                    changes.append((score, frame))
            previous = (gray, hist)
        uniform_count = min(maximum, total, max(3, math.ceil(total / (fps * 0.5)) + 1))
        anchors = (
            {round(i * (total - 1) / (uniform_count - 1)) for i in range(uniform_count)}
            if uniform_count > 1
            else {0}
        )
        if len(anchors) >= maximum:
            anchors = {round(i * (total - 1) / (maximum // 2 - 1)) for i in range(maximum // 2)}
        for score, frame in sorted(changes, reverse=True):
            if len(anchors) >= maximum:
                break
            if all(abs(frame - other) > max(1, fps * 0.15) for other in anchors):
                anchors.add(frame)
        result = []
        for index, frame in enumerate(sorted(anchors)):
            cap.set(cv2.CAP_PROP_POS_FRAMES, frame)
            ok, pixels = cap.read()
            if not ok:
                raise GuideError("주요 씬 후보 프레임을 읽지 못했습니다.")
            h, w = pixels.shape[:2]
            pixels = cv2.resize(
                pixels,
                (
                    max(1, round(w * min(1, 512 / max(w, h)))),
                    max(1, round(h * min(1, 512 / max(w, h)))),
                ),
            )
            path = directory / f"candidate-{index}.png"
            if not cv2.imwrite(str(path), pixels):
                raise GuideError("주요 씬 후보 저장에 실패했습니다.")
            result.append(
                {"index": index, "frame": frame, "time": round(frame / fps, 4), "path": path}
            )
        return result
    finally:
        cap.release()


SCENE_SELECTION_SCHEMA = {
    "type": "object",
    "properties": {
        "scenes": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "candidateIndex": {"type": "integer"},
                    "reasons": {
                        "type": "array",
                        "items": {"type": "string", "enum": list(SCENE_CRITERIA)},
                    },
                    "label": {"type": "string"},
                    "importance": {"type": "number"},
                },
                "required": ["candidateIndex", "reasons", "label", "importance"],
                "additionalProperties": False,
            },
        },
        "coverageNotes": {"type": "string"},
    },
    "required": ["scenes", "coverageNotes"],
    "additionalProperties": False,
}


async def select_key_scenes(
    self, source, directory, *, limit, brief="", scene_manifest=None, on_sampled=None,
    sample_frames=sample_frames, scene_candidates=scene_candidates
):
    if type(limit) is not int or not 1 <= limit <= 64:
        raise GuideError("주요 씬 가이드 한도는 1~64장입니다.")
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    candidates = await asyncio.to_thread(scene_candidates, source, directory / "candidates")
    if on_sampled:
        on_sampled()
    descriptions = [
        {key: value for key, value in frame.items() if key != "path"} for frame in candidates
    ]
    native = []
    for candidate in candidates:
        values = (scene_manifest or {}).get("frames", [])
        if values:
            nearest = min(
                values, key=lambda value: abs(value.get("time", 0) - candidate["time"])
            )
            native.append(
                {
                    "candidateIndex": candidate["index"],
                    "camera": nearest.get("camera"),
                    "subjects": nearest.get("subjects", []),
                }
            )
    prompt = (
        "Select the major SPATIAL guide scenes from the ENTIRE chronological previs survey, not equally spaced instants. "
        "Use exactly these criteria: scene_transition = a new setting/background/location; "
        "camera_change = substantial viewpoint or shot-size change such as front to side or wide to close; "
        "character_appearance = first entry or reappearance after occlusion/offscreen absence; "
        "staging_change = major change in relative character/object placement; final_framing = ending composition. "
        "Select the clearest frame at/just after each change so the new scene/cast is visible. "
        "Do not select minor joint pose changes or near-duplicate views. One frame may cover several criteria. "
        f"The image budget is {limit}; opening and final frames will be reserved when budget permits. "
        "Rank additional scenes by importance and coverage of distinct cast, settings, viewpoints and reappearances. "
        "Do not fill unused slots with duplicates. If important events exceed capacity, choose representative scenes and explain omitted coverage in coverageNotes. "
        "Return only valid candidateIndex values, one entry per candidate, with reasons and short labels. "
        "Frame images are ordered exactly as candidate indices. Data: "
        + json.dumps(
            {"brief": brief, "candidates": descriptions, "native": native}, ensure_ascii=False
        )
    )
    selected = await self.analyze(
        "spatial_scene_selection",
        SCENE_SELECTION_SCHEMA,
        prompt,
        [frame["path"] for frame in candidates],
    )
    scenes = selected.get("scenes")
    seen = set()
    if not isinstance(scenes, list) or not isinstance(selected.get("coverageNotes"), str):
        raise GuideError("주요 씬 선택 응답이 올바르지 않습니다.")
    for scene in scenes:
        idx = scene.get("candidateIndex")
        score = scene.get("importance")
        reasons = scene.get("reasons")
        if (
            type(idx) is not int
            or not 0 <= idx < len(candidates)
            or idx in seen
            or type(score) not in (int, float)
            or not math.isfinite(score)
            or not 0 <= score <= 1
            or not isinstance(scene.get("label"), str)
            or not isinstance(reasons, list)
            or not reasons
            or any(reason not in SCENE_CRITERIA for reason in reasons)
        ):
            raise GuideError("주요 씬 선택의 프레임 번호·선정 사유가 올바르지 않습니다.")
        seen.add(idx)
    by_index = {scene["candidateIndex"]: scene for scene in scenes}
    final = len(candidates) - 1
    reserved = [final] if limit == 1 else list(dict.fromkeys([0, final]))
    for idx in reserved:
        if idx not in by_index:
            by_index[idx] = {
                "candidateIndex": idx,
                "reasons": ["final_framing" if idx == final else "camera_change"],
                "label": "최종 구도" if idx == final else "시작 구도",
                "importance": 1,
            }
    if "final_framing" not in by_index[final]["reasons"]:
        by_index[final]["reasons"].append("final_framing")
    additional = sorted(
        (scene for idx, scene in by_index.items() if idx not in reserved),
        key=lambda scene: (-scene["importance"], scene["candidateIndex"]),
    )
    indices = sorted(
        reserved
        + [scene["candidateIndex"] for scene in additional[: max(0, limit - len(reserved))]]
    )
    frames = await asyncio.to_thread(
        sample_frames,
        source,
        directory,
        len(indices),
        "references",
        frame_indices=[candidates[idx]["frame"] for idx in indices],
    )
    for frame, idx in zip(frames, indices):
        frame.update(
            {key: by_index[idx][key] for key in ("reasons", "label", "importance")},
            candidateIndex=idx,
        )
    report = {
        "policy": "key_scenes_v1",
        "budget": limit,
        "candidateCount": len(candidates),
        "coverageNotes": selected["coverageNotes"],
        "omittedCandidateCount": len(set(by_index) - set(indices)),
        "scenes": [
            {key: value for key, value in frame.items() if key != "path"} for frame in frames
        ],
    }
    return {"frames": frames, "report": report}


async def prepare_guide_frames(builder, *, source, directory, count, input_format,
        scenario_frames, selection, brief, scene_manifest, bundle, save, sample_frames):
    if scenario_frames and input_format == "references":
        frames = await asyncio.to_thread(
            sample_frames, source, directory, len(scenario_frames), input_format,
            frame_fractions=[scene["fraction"] for scene in scenario_frames],
        )
        for frame, scene in zip(frames, scenario_frames):
            frame.update(label=scene["title"], scenarioSceneIndex=scene["index"])
    elif selection == "key_scenes_v1" and input_format == "references":
        if "selection" not in bundle:
            chosen = await builder.select_key_scenes(
                source,
                directory,
                limit=count,
                brief=brief,
                scene_manifest=scene_manifest,
                on_sampled=save,
            )
            bundle["selection"] = chosen["report"]
            save()
            frames = chosen["frames"]
        else:
            chosen = bundle["selection"]["scenes"]
            frames = await asyncio.to_thread(
                sample_frames,
                source,
                directory,
                len(chosen),
                "references",
                frame_indices=[item["frame"] for item in chosen],
            )
            for frame, item in zip(frames, chosen):
                frame.update(
                    {
                        key: item[key]
                        for key in ("reasons", "label", "importance", "candidateIndex")
                    }
                )
    else:
        frames = await asyncio.to_thread(sample_frames, source, directory, count, input_format)
    timeline_directory = directory / "timeline"
    timeline_directory.mkdir(exist_ok=True)
    timeline = (
        []
        if input_format == "first_frame"
        else await asyncio.to_thread(sample_frames, source, timeline_directory, 3, "references")
    )
    return frames, timeline
