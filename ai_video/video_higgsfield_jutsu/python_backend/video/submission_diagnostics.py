"""Describe object bindings at the outbound video boundary."""

import json
import logging
import re
from .policy import (BACKGROUND_FULL_USE, BACKGROUND_USE, BACKGROUND_WIDE_USE, submitted_unreferenced_objects)
from .errors import VideoError
from ..assets.asset_roles import canonical_asset_role


logger = logging.getLogger("uvicorn.error")

IMAGE_USE = {"identity": "외형", "wardrobe": "착용", "wear": "착용",
             "prop": "소품", "environment": "배경", "continuity": "이전 구간"}
IMAGE_ROLE = {"character": "캐릭터", "background": "배경", "object": "사물·의상", "continuity": "이전 구간"}
_WARDROBE_REFERENCE = re.compile(
    r'^(?:Image |\[Image\s*|@image)(\d+)\]?: clothing worn by '
    r'([^\r\n;]+?) (?:throughout|according to their resolved wardrobe timeline); do not stage it separately\.',
    re.MULTILINE | re.IGNORECASE,
)


def _submitted_wardrobe(prompt):
    return {(int(match[1]), wearer) for match in _WARDROBE_REFERENCE.finditer(prompt)
            for wearer in match[2].split(', ')}


def verify_wardrobe_delivery(direction, prompt, image_assets):
    bindings = direction.get('wardrobeBindings') or ()
    if not bindings:
        return
    indices = {asset['id']: index for index, asset in enumerate(image_assets, 1) if asset.get('id')}
    submitted = _submitted_wardrobe(prompt)
    for row in bindings:
        index = indices.get(row['assetId'])
        if index is None or (index, row['objectId']) not in submitted:
            raise VideoError(f"확정한 착용 에셋이 최종 이미지 또는 착용 지시와 일치하지 않습니다 · {row['objectId']}")


def _log_wan_visual_references(job_id, metadata, images, attachments, segment):
    reference = metadata.get("referenceDelivery") or {}
    backgrounds = [row["imageIndex"] for row, image in zip(attachments, images)
                   if canonical_asset_role(image.get("role")) == "background"]
    full = [row["imageIndex"] for row in attachments if row["backgroundUse"] == "full"]
    directed = [row["imageIndex"] for row in attachments if row["backgroundUse"] in ("partial", "expanded")]
    identity_owners = {}
    bindings = {row.get("characterId"): row.get("objectIds") for row in metadata.get("executionAssetBindings", ())
                if row.get("status") == "linked" and row.get("characterId")}
    for actor in (metadata.get("characterDirection") or {}).get("cast", ()):
        owners = bindings.get(actor.get("character_id")) or actor.get("source_object_ids", ())
        for ref in actor.get("asset_refs", ()):
            if ref.get("asset_id"):
                identity_owners.setdefault(ref["asset_id"], set()).update(owners)
    projection_notes = {row.get("assetId"): row for row in metadata.get("identityReferenceProjection", ())
                        if row.get("status") in ("unverified", "skipped")}
    scope = f" · 구간 {segment['index']}" if segment else ""
    lines = [f"작업 {job_id}{scope} · 제출 참조 이미지 {len(images)}장"]
    if segment is None and reference.get("startingImageCount"):
        lines.append(f"시작 프레임 {reference['startingImageCount']}장")
    if full:
        lines.append(f"전체 공간 원본 참조 이미지 {full}")
    if directed:
        lines.append(f"공간 일부·확장 참조 이미지 {directed}")
    missing = sorted(set(backgrounds) - set(full) - set(directed))
    if missing:
        lines.append(f"배경 이미지 {missing} · 공간 참조 지시 미확인")
    if not backgrounds:
        lines.append("별도 배경 참조 이미지 없음")
    for row, image in zip(attachments, images):
        asset_id = image.get("id")
        role = canonical_asset_role(image.get("role")) or image.get("role")
        digest = image.get("sha256") or ""
        label = row["label"][:100]
        fields = [f"이미지 {row['imageIndex']} {label}".rstrip(), IMAGE_ROLE.get(role, role or "역할 미확인"),
                  f"assetId={asset_id or '-'}", f"sha256={digest[:12] or '-'}"]
        prompt_links = row["promptLinks"]
        if role == "character":
            cast_targets = identity_owners.get(asset_id, set())
            prompt_targets = {link["objectId"] for link in prompt_links if link["use"] in ("identity", "cast")}
            fields.extend((f"내부 외형 대상 {', '.join(sorted(cast_targets)) or '미확인'}",
                           f"제출문 외형 대상 {', '.join(sorted(prompt_targets)) or '미확인'}"))
            if cast_targets and prompt_targets and cast_targets != prompt_targets:
                fields.append("내부·제출 대상 불일치")
            crop = row["identityProjection"]
            note = projection_notes.get(asset_id, {})
            if row["wornStyleReferenceId"]:
                fields.append(f"저장된 착용 참조 {row['wornStyleReferenceId']}")
            elif crop:
                fields.append("얼굴 중심 파생 이미지")
                fields.append(f"원본 sha256={(crop.get('sourceSha256') or '')[:12] or '-'}")
            elif note:
                if note.get("reason") == "multiple_scene_characters":
                    fields.append(f"얼굴 크롭 미사용(인물 {note['characterCount']}명 · 원본 사용)")
                else:
                    fields.append(f"얼굴 크롭 미적용({note.get('reason', '사유 미기록')})")
            else:
                fields.append("얼굴 크롭 기록 없음")
        elif prompt_links:
            uses = ', '.join(dict.fromkeys(
                f"{link['objectId']}({IMAGE_USE.get(link['use'], link['use'])})" for link in prompt_links))
            fields.append(f"제출문 연결 {uses}")
        lines.append(" · ".join(fields))
    logger.info("[wan-visual-reference] %s", "\n  ".join(lines))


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


def _log_wan_speech(job_id, prompt, metadata, *, native_audio, reference_audio_count, segment):
    delivery = metadata.get("deliveryDirection") or {}
    trace = (metadata.get("voiceDiagnostics") or {}).get("trace") or {}
    assigned = trace.get("assignedCues") if segment is None and trace.get("stage") == "submission_boundary" else None
    cues = assigned if assigned else delivery.get("vocalCueContract") or ()
    cast = (metadata.get("characterDirection") or {}).get("cast", ())
    actors = {ident: actor for actor in cast for ident in
              (actor.get("character_id"), *actor.get("source_object_ids", ())) if ident}
    scope = f" · 구간 {segment['index']}" if segment else ""
    source = ("WAN 오디오 생성 켬" if native_audio else
              "별도 음원 합성" if metadata.get("voiceMaster") else "WAN 오디오 생성 끔")
    mode_labels = {"speech": "대사", "dialogue": "대사", "spoken": "대사", "sing": "가창",
                   "singing": "가창", "rap": "랩", "hum": "허밍", "humming": "허밍",
                   "narration": "내레이션", "nonverbal": "비언어 발성"}
    lines = [f"작업 {job_id}{scope} · {source} · 첨부 참조 음원 {reference_audio_count}개"]
    for cue in cues:
        if not _in_prompt(cue.get("text"), prompt):
            continue
        window = [cue["start"], cue["end"]] if "start" in cue and "end" in cue else cue.get("sceneInterval")
        if segment and window and (window[0] >= segment["end"] or window[1] <= segment["start"]):
            continue
        speakers = cue.get("speakers") or cue.get("speaker_ids") or ()
        names = [", ".join(actors.get(ident, {}).get("source_object_ids") or [ident]) for ident in speakers]
        profiles = sum(_in_prompt(actors.get(ident, {}).get("voice_description"), prompt) for ident in speakers)
        time = f"{window[0]:g}~{window[1]:g}초" if window else "시간 미지정"
        if window and "start" not in cue:
            time += " (씬 범위)"
        mode = cue.get("mode")
        language = cue.get("language") or "미확인"
        lines.append(f"계약 {time} · {', '.join(names) or '화자 미확인'} · "
                     f"{mode_labels.get(mode, '모드 미지정')} · 언어 {language} · 텍스트 보이스 {profiles}/{len(speakers)}")
    if len(lines) == 1:
        lines.append("제출문에서 계약 대사 확인 0건")
    logger.info("[wan-speech-delivery] %s", "\n  ".join(lines))


def log_object_delivery(job_id, provider, model, prompt, metadata, images, *,
                        native_audio, reference_audio_count, segment=None):
    """Report submitted evidence without treating it as verified output."""
    if not logger.isEnabledFor(logging.INFO):
        return
    try:
        record = _object_delivery_record(prompt, metadata, images, segment)
        if provider == "replicate_video":
            model_label = f"시댄스 {model}" if model.startswith("bytedance/seedance-") else model
        else:
            provider_name = "WAN" if provider == "wan" else provider
            model_label = f"{provider_name} {model}"
        audio = "켬" if native_audio else "끔"
        lines = [f"작업 {job_id} · {model_label} · 오디오 생성 {audio}"]
        if segment is not None:
            lines.append(f"구간 {segment['index']} · {segment['start']:g}~{segment['end']:g}초")
        if reference_audio_count:
            lines.append(f"참조 음원 {reference_audio_count}개")
        for obj in record["objects"]:
            ident, label = obj["objectId"], obj["label"]
            lines.append(f"{label} ({ident})" if label and label != ident else ident)
            fields = list(obj["images"] or ["연결 이미지 없음"])
            if obj["generateAppearance"]:
                fields.append("배경 내 동일 객체 우선 활용 · 필요 시 생성")
            if obj["clothing"]:
                fields.append("의상 " + " / ".join(obj["clothing"]))
            if obj["voiceStatus"]:
                fields.append(obj["voiceStatus"])
            if obj["cueCount"]:
                times = ", ".join(f"{start:g}~{end:g}초" for start, end in obj["cueWindows"])
                fields.append(f"대사 {obj['cueCount']}개" + (f" ({times})" if times else ""))
            lines.extend(f"  {field}" for field in fields)
        for image in record["images"]:
            if image["sceneBackground"]:
                lines.append(f"이미지 {image['imageIndex']} {image['label']} · 첨부")
                lines.append("  전체 공간 원본 · 카메라 구도 재구성" if image["backgroundUse"] == "full"
                             else "  공간 일부·확장 참조 지시")
            elif not image["promptLinks"]:
                label = " " + image["label"] if image["label"] else ""
                bindings = ', '.join(dict.fromkeys(
                    f"{row['objectId']}({IMAGE_USE.get(row['purpose'], row['purpose'] or '참조')})"
                    for row in image["contractBindings"]
                ))
                lines.append(f"이미지 {image['imageIndex']}{label} · 첨부")
                if bindings:
                    lines.append(f"  내부 연결 {bindings}")
                lines.append("  프롬프트에서 객체 연결 미확인")
        if len(lines) == 1:
            lines.append("연결 객체 없음")
        if provider == "wan":
            _log_wan_visual_references(job_id, metadata, images, record["images"], segment)
            _log_wan_speech(job_id, prompt, metadata, native_audio=native_audio,
                            reference_audio_count=reference_audio_count, segment=segment)
        logger.info("[video-object-delivery] %s", "\n  ".join(lines))
        unreferenced = submitted_unreferenced_objects(prompt)
        if unreferenced:
            scope = f" · 구간 {segment['index']}" if segment is not None else ""
            backgrounds = ", ".join(f"{row['imageIndex']}번" for row in record["images"] if row["sceneBackground"])
            policy = (f"배경 참조 이미지 {backgrounds} · 대응 객체 우선 활용, 없으면 생성"
                      if backgrounds else "배경 참조 이미지 없음 · 장면 지시에 따라 생성")
            staging = {ident: (presence, position.split("/") if position else ())
                       for ident, presence, position in re.findall(
                           r"\bopening ([\w-]+) ([\w-]+)(?: ([\w-]+/[\w-]+))?", prompt)}
            visibility = {"in_frame": "화면 안", "out_of_frame": "화면 밖", "offscreen": "화면 밖",
                          "occluded": "가려짐", "partial": "일부 보임", "unknown": "가시성 미확인"}
            positions = {"left": "왼쪽", "center": "중앙", "right": "오른쪽",
                         "upper": "상단", "middle": "중단", "lower": "하단"}
            entries = [policy]
            for ident, label in unreferenced.items():
                presence, position = staging.get(ident, ("", ()))
                visible = visibility.get(presence, "가시성 미확인")
                location = " ".join(positions[part] for part in position if part in positions)
                opening = f"시작 {visible}" + (f", {location}" if location else "") if presence else "시작 배치 지시 없음"
                entries.append(f"{label} ({ident}) · {opening}")
            logger.info("[video-unreferenced-object] 작업 %s%s · 제출 · 전용 에셋 없는 객체 %d개\n  %s",
                        job_id, scope, len(unreferenced), "\n  ".join(entries))
    except (AttributeError, KeyError, TypeError, ValueError) as error:
        logger.warning("[video-object-delivery] 작업 %s · 연결 로그 작성 실패 (%s)", job_id, type(error).__name__)


def log_unreferenced_object_review(job_id, prompt, checks):
    objects = submitted_unreferenced_objects(prompt)
    if not objects:
        return
    categories = {"staging": "공간·배치", "identity": "외형·의상"}
    findings = {}
    for check in checks:
        label = categories.get(check.get("category"))
        if label is None or check.get("status") != "issue":
            continue
        mentions = set(re.findall(r"[\w-]+", check.get("detail") or ""))
        times = ", ".join(f"{time:g}" for time in check.get("times", []))
        for ident in objects.keys() & mentions:
            findings.setdefault(ident, []).append(f"{label} {times}초" if times else label)
    lines = [f"{label} ({ident}) · {', '.join(dict.fromkeys(findings[ident]))}"
             for ident, label in objects.items() if ident in findings]
    unmatched = len(objects) - len(findings)
    if unmatched:
        lines.append(f"객체 ID가 명시된 개별 문제 기록 없음 {unmatched}개")
    logger.info("[video-unreferenced-object] 작업 %s · 결과 검수 · 전용 에셋 없는 객체 %d개\n  %s",
                job_id, len(objects), "\n  ".join(lines))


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
    wardrobe = _submitted_wardrobe(prompt)
    identity_targets = {}
    for match in re.finditer(r'^Image (\d+): character reference for ([^\r\n]+)\.$', prompt, re.MULTILINE):
        identity_targets.setdefault(int(match[1]), set()).update(match[2].split(', '))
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
            if (index, ident) in wardrobe:
                use = "wardrobe"
            elif ident in identity_targets.get(index, ()):
                use = "identity"
            elif index in cast_row.get("images", ()) or cast_row.get("image") == index:
                use = cast_row.get("referenceUse") or ("identity" if asset.get("role") == "character" else "reference")
            if use:
                prompt_links.append({"objectId": ident, "use": use})
        bindings = [{"objectId": row["objectId"], "purpose": row.get("purpose")}
                    for row in contract.get("assetBindings", ()) if asset_id and row.get("assetId") == asset_id]
        for row in bindings:
            purpose = row["purpose"] or "reference"
            if purpose != 'prop' and f"Image {index}: {asset.get('role', 'visual')} reference for {row['objectId']} ({purpose})." in prompt_lines:
                prompt_links.append({"objectId": row["objectId"], "use": purpose})
        prop_prefix = f"Image {index}: object reference for "
        for line in prompt_lines:
            if line.startswith(prop_prefix) and line.endswith('.'):
                for target in line[len(prop_prefix):-1].split(', '):
                    object_id, separator, _ = target.partition(' (prop)')
                    if separator and object_id in subjects:
                        link = {"objectId": object_id, "use": "prop"}
                        if link not in prompt_links:
                            prompt_links.append(link)
        label = " ".join((asset.get("label") or asset.get("name") or "").split())
        background_use = None
        if canonical_asset_role(asset.get("role")) == "background":
            for use, directive in (("full", BACKGROUND_FULL_USE), ("partial", BACKGROUND_USE),
                                   ("expanded", BACKGROUND_WIDE_USE)):
                if any(line.startswith(f"Image {index}: {directive}") for line in prompt_lines) or any(
                    row.get("image") == index and row.get("referenceUse") == directive for row in submitted_rows
                ):
                    background_use = use
                    break
        projection = projections.get((asset_id, asset.get("sha256")))
        attachments.append({"imageIndex": index, "label": label, "promptLinks": prompt_links,
                            "sceneBackground": bool(background_use), "backgroundUse": background_use, "identityProjection": projection,
                            "wornStyleReferenceId": asset.get("wornStyleReferenceId"),
                            "contractBindings": bindings})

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
                        if image["wornStyleReferenceId"]:
                            image_label += " (저장된 착용 참조)"
                        elif projection:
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
