"""Describe object bindings at the outbound video boundary."""

import json
import logging
import re
from .policy import BACKGROUND_USE, submitted_unreferenced_objects
from ..asset_roles import canonical_asset_role


logger = logging.getLogger("uvicorn.error")

IMAGE_USE = {"identity": "외형", "wardrobe": "착용", "wear": "착용",
             "prop": "소품", "environment": "배경", "continuity": "이전 구간"}


def _prompt_cast_rows(prompt):
    _, marker, body = ("\n" + prompt).partition("\nCAST ASSETS\n")
    if not marker:
        return []
    try:
        rows, _ = json.JSONDecoder().raw_decode(body.lstrip())
    except ValueError:
        return []
    if isinstance(rows, dict):
        rows = rows.get("records", [])
    return [row for row in rows if isinstance(row, dict)]


def _in_prompt(value, prompt):
    return isinstance(value, str) and bool(value) and (
        value in prompt or json.dumps(value, ensure_ascii=False)[1:-1] in prompt
    )


def log_object_delivery(job_id, provider, model, prompt, metadata, images, *,
                        native_audio, reference_audio_count, segment=None):
    """Report submitted evidence without treating it as verified output."""
    if not logger.isEnabledFor(logging.INFO):
        return
    try:
        record = _object_delivery_record(prompt, metadata, images, segment)
        provider_name = {"wan": "WAN", "replicate_video": "시댄스"}.get(provider, provider)
        audio = "켬" if native_audio else "끔"
        lines = [f"작업 {job_id} · {provider_name} {model} · 오디오 생성 {audio}"]
        if segment is not None:
            lines.append(f"구간 {segment['index']} · {segment['start']:g}~{segment['end']:g}초")
        if reference_audio_count:
            lines.append(f"참조 음원 {reference_audio_count}개")
        for obj in record["objects"]:
            ident, label = obj["objectId"], obj["label"]
            fields = [f"{label} ({ident})" if label and label != ident else ident]
            fields.extend(obj["images"] or ["연결 이미지 없음"])
            if obj["generateAppearance"]:
                fields.append("WAN 배경 내 동일 객체 우선 활용 · 필요 시 생성")
            if obj["clothing"]:
                fields.append("의상 " + " / ".join(obj["clothing"]))
            if obj["voiceStatus"]:
                fields.append(obj["voiceStatus"])
            if obj["cueCount"]:
                times = ", ".join(f"{start:g}~{end:g}초" for start, end in obj["cueWindows"])
                fields.append(f"대사 {obj['cueCount']}개" + (f" ({times})" if times else ""))
            lines.append(" · ".join(fields))
        for image in record["images"]:
            if image["sceneBackground"]:
                lines.append(f"이미지 {image['imageIndex']} {image['label']} · 첨부 · 장면 전체 배경 우선 적용 지시")
            elif not image["promptLinks"]:
                label = " " + image["label"] if image["label"] else ""
                lines.append(f"이미지 {image['imageIndex']}{label} · 첨부 · 프롬프트에서 객체 연결 미확인")
        if len(lines) == 1:
            lines.append("연결 객체 없음")
        logger.info("[video-object-delivery] %s", "\n  ".join(lines))
        unreferenced = submitted_unreferenced_objects(prompt)
        if unreferenced:
            for ident, label in unreferenced.items():
                staging = re.findall(rf'\bopening {re.escape(ident)} [\w/-]+ [\w/-]+', prompt)
                logger.info("[wan-unreferenced-object] job=%s stage=submission object=%s label=%s "
                            "asset=none policy=background_match_or_generate backgroundImages=%s opening=%s",
                            job_id, ident, label, [row["imageIndex"] for row in record["images"]
                                                   if row["sceneBackground"]], staging)
    except (AttributeError, KeyError, TypeError, ValueError) as error:
        logger.warning("[video-object-delivery] 작업 %s · 연결 로그 작성 실패 (%s)", job_id, type(error).__name__)


def log_cast_review(job_id, metadata, report):
    direction = metadata.get("characterDirection") or {}
    subjects = ((metadata.get("executionContract") or {}).get("execution") or {}).get("subjects") or []
    expected = {row["id"] for row in subjects if row.get("kind") == "human" and row.get("id")}
    for actor in direction.get("cast", []):
        if actor.get("casting_kind", "human") == "human":
            expected.update(actor.get("source_object_ids") or [actor["character_id"]])
    if not expected:
        return

    reference = metadata.get("referenceDelivery") or {}
    status_labels = {"pass": "표본 일치", "issue": "불일치", "unknown": "미확인"}
    checks = {row["category"]: row for row in report["checks"]
              if row["category"] in ("cast", "identity")}
    cast = checks.get("cast", {})
    times = ", ".join(f"{value:g}" for value in report.get("sampledTimes", [])[:16])
    lines = [
        f"작업 {job_id} · 예상 인물 {len(expected)}명 · 검수 {status_labels.get(cast.get('status'), '미확인')}",
        f"배역 {', '.join(sorted(expected))} · 영상 참조 {'있음' if reference.get('referenceVideoSent') else '없음'}"
        f" · 참조 이미지 {reference.get('imageCount', 0)}장",
    ]
    if times:
        lines.append(f"검수 표본 {times}초")
    for category, label in (("cast", "인원"), ("identity", "외형·의상")):
        check = checks.get(category, {})
        if check.get("status") == "issue":
            observed_times = ", ".join(f"{value:g}" for value in check.get("times", [])[:12])
            detail = " ".join((check.get("detail") or "").split())[:350]
            lines.append(f"{label} · {observed_times + '초 · ' if observed_times else ''}{detail}")

    if cast.get("status") == "issue":
        lines.append("근거는 생성 결과의 화면 표본이며 영상 모델 내부 원인은 미확인")
        logger.warning("[video-cast-review] %s", "\n  ".join(lines))
    else:
        logger.info("[video-cast-review] %s", "\n  ".join(lines))


def _object_delivery_record(prompt, metadata, images, segment):
    delivery = metadata.get("deliveryDirection") or {}
    contract = metadata.get("executionContract") or {}
    cast = (metadata.get("characterDirection") or {}).get("cast", ())
    actors = {ident: actor for actor in cast for ident in actor.get("source_object_ids", ())}
    links = {ident: row for row in metadata.get("executionAssetBindings", ())
             for ident in row.get("objectIds", ())}
    timeline = delivery.get("appearanceTimeline") or {}
    states = timeline.get("states", ())
    usage = timeline.get("scenes", ())
    if segment is not None and usage:
        active = {(row["object"], row["state"]) for scene in usage for row in scene["objects"]
                  if scene["time"][0] < segment["end"] and segment["start"] < scene["time"][1]}
        states = [row for row in states if (row["object"], row["id"]) in active]
    submitted_rows = _prompt_cast_rows(prompt)
    cast_rows = {row["id"]: row for row in submitted_rows if "id" in row}
    subjects = {row["id"]: row for row in (contract.get("execution") or {}).get("subjects", ())}
    for ident in (*actors, *links, *cast_rows, *(row["object"] for row in states)):
        subjects.setdefault(ident, {})

    prompt_lines = set(prompt.splitlines())
    generated = submitted_unreferenced_objects(prompt)
    wardrobe = {int(match[1]): set(match[2].split(', ')) for match in re.finditer(
        r'^Image (\d+): clothing worn by ([^\r\n;]+) throughout; do not stage it separately\.$',
        prompt, re.MULTILINE)}
    projections = {(row.get("assetId"), row.get("derivedSha256")): row
                   for row in metadata.get("identityReferenceProjection") or ()
                   if row.get("status") == "identity_only" and row.get("derivedSha256")}
    attachments = []
    for index, asset in enumerate(images, 1):
        asset_id = asset.get("id")
        prompt_links = []
        for ident in subjects:
            cast_row = cast_rows.get(ident, {})
            use = None
            if ident in wardrobe.get(index, ()):
                use = "wardrobe"
            elif f"Image {index}: character reference for {ident}." in prompt_lines:
                use = "identity"
            elif index in cast_row.get("images", ()) or cast_row.get("image") == index:
                use = cast_row.get("referenceUse") or ("identity" if asset.get("role") == "character" else "reference")
            if use:
                prompt_links.append({"objectId": ident, "use": use})
        bindings = [{"objectId": row["objectId"], "purpose": row.get("purpose")}
                    for row in contract.get("assetBindings", ()) if asset_id and row.get("assetId") == asset_id]
        for row in bindings:
            purpose = row["purpose"] or "reference"
            if f"Image {index}: {asset.get('role', 'visual')} reference for {row['objectId']} ({purpose})." in prompt_lines:
                prompt_links.append({"objectId": row["objectId"], "use": purpose})
        label = " ".join((asset.get("label") or asset.get("name") or "").split())
        background = canonical_asset_role(asset.get("role")) == "background" and (
            any(line.startswith(f"Image {index}: {BACKGROUND_USE}.") for line in prompt_lines)
            or any(row.get("image") == index and row.get("referenceUse") == BACKGROUND_USE for row in submitted_rows))
        projection = projections.get((asset_id, asset.get("sha256")))
        attachments.append({"imageIndex": index, "label": label, "promptLinks": prompt_links,
                            "sceneBackground": background, "identityProjection": projection})

    objects = []
    for ident, subject in subjects.items():
        actor, link = actors.get(ident, {}), links.get(ident, {})
        character_id = actor.get("character_id") or link.get("characterId")
        clothes = dict.fromkeys(state.get("appearance", {}).get("clothing") for state in states
                                if state["object"] == ident)
        binding = delivery.get("vocalVoiceBindings", {}).get(ident) or delivery.get("vocalVoiceBindings", {}).get(character_id, {})
        description = binding.get("voice_description") or actor.get("voice_description")
        cues = [cue for cue in delivery.get("vocalCueContract", ())
                if {ident, character_id} & set(cue.get("speakers", ())) and _in_prompt(cue.get("text"), prompt)
                and (segment is None or "start" not in cue
                     or (cue["start"] < segment["end"] and segment["start"] < cue["end"]))]
        image_labels = []
        for image in attachments:
            for row in image["promptLinks"]:
                if row["objectId"] == ident:
                    label = " " + image["label"] if image["label"] else ""
                    use = IMAGE_USE.get(row["use"], "참조")
                    image_label = f"{use} 이미지 {image['imageIndex']}{label}"
                    if row["use"] == "identity":
                        projection = image["identityProjection"]
                        if projection:
                            left, top, right, bottom = projection["sourceCrop"]
                            image_label += f" (얼굴 중심 크롭 {right - left}×{bottom - top})"
                        else:
                            image_label += " (얼굴 크롭 미사용)"
                    image_labels.append(image_label)
        voice_status = None
        if description:
            voice_status = "보이스 설명 원문 확인" if _in_prompt(description, prompt) else "보이스 설명 원문 미확인"
        elif cues:
            voice_status = "보이스 미지정"
        objects.append({"objectId": ident, "label": " ".join((subject.get("label") or "").split()),
                        "images": list(dict.fromkeys(image_labels)), "voiceStatus": voice_status,
                        "generateAppearance": ident in generated,
                        "clothing": [" ".join(value.split()) for value in clothes if _in_prompt(value, prompt)],
                        "cueCount": len(cues),
                        "cueWindows": list(dict.fromkeys((cue["start"], cue["end"]) for cue in cues
                                                         if "start" in cue and "end" in cue))})
    return {"objects": objects, "images": attachments}
