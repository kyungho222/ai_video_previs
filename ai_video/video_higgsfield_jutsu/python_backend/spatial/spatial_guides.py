"""Asset-based still guides, independent of optional motion/video adapters."""

import asyncio
import base64
from copy import deepcopy
import hashlib
from io import BytesIO
import json
import logging
import math
import re
import sqlite3
import time
from ..scene.contract_validation import contract_issues
from pathlib import Path
import httpx
from PIL import Image, ImageOps
from ..compat.video_errors import VideoError
from ..compat.video_prompt import PREVIS_RULES
from ..previs.previs_reference import scene_brief_for_frame
from ..scene.scene_flow import FIRST_SCENE_CONTINUITY, SCENE_FLOW_RULES
from ..policy.prompt_filter import MODEL_INPUT_GUARD, attach_presentation_rules
from ..layout.sheet_layout import detect_sheet_layout
from ..assets.character_sheet_adapter import compare_sheet_layout
from ..assets.analysis_sheet import create_analysis_sheets, analysis_image_max_side
from ..assets.asset_mapping_inventory import build_asset_inventory, assess_asset_inventory, complement_mapping_from_native, attach_environment_references, refresh_mapping_quality
from ..assets.asset_diagnostics import asset_rows, log_asset_event, log_mapping_attempt
from ..assets.asset_analysis_contract import build_asset_analysis_contract, asset_mapping_schema, normalize_asset_mapping
from ..assets.asset_object_bindings import (asset_key, binding_scope as make_binding_scope, explicit_bindings,
    capture_bindings, mapping_from_bindings, apply_confirmed_links)
from ..assets.character_asset_policy import SINGLE_CHARACTER_RULE, single_character_parts


# Compatibility exports: existing callers retain the spatial_guides interface.
from ..video.errors import GuideError
from .spatial_guide_frames import (sample_frames, scene_candidates, spatial_guide_budget,
    SCENE_CRITERIA, SCENE_REASON_LABELS, SCENE_SELECTION_SCHEMA, select_key_scenes, prepare_guide_frames)
from .spatial_guide_verification import (read_json_response, _response_diagnostic_error,
    guide_verification_diagnostic, VERIFY_SCHEMA, verify_guide_response, guide_measurement_format_only)
from .spatial_guide_generation import (OpenAIGuideImageEditor, ACTIVITY_SPACE_RULES, GUIDE_ASSET_AUTHORITY_RULES,
    guide_activity_context, generate_guide_frames)
from .spatial_guide_storage import (replace_guide_manifest, reuse_guide_bundle,
    invalidate_visibility_guides, prepare_guide_bundle, save_guide_bundle, guide_implementation_digest)

GUIDE_VERSION = "spatial-guides-v14-background-mood"


GUIDE_GENERATION_ATTEMPTS = 1
ENDPOINT_GENERATION_ATTEMPTS = 1
MAPPING_REPAIR_ATTEMPTS = 2
MAPPING_REGENERATION_ATTEMPTS = 0

VIDEO_ONLY_MAPPING_RULES = (
    "This is video-frame-only asset mapping. No original 3D object metadata is available in this task. "
    "Match the supplied assets to observed 2D regions in the video frames. "
    "For EVERY entity return sourceObjectIds=[] without exception. Do not invent, infer or request "
    "original 3D object IDs, meshes or transforms. Names in scene descriptions are not 3D metadata. "
    "Create stable entity id values only for the 2D mapping and preserve each identity across frames, "
    "including separately cropped members of a combined character sheet. "
)








def normalize_model_mapping(value):
    from .mapping_coordinates import normalize_model_mapping as convert
    return convert(value,error_type=GuideError)


def normalize_mapping_for_repair(candidate, coordinate_issues):
    try:
        return normalize_model_mapping(candidate)
    except GuideError:
        entities = candidate.get('entities')
        if not isinstance(entities, list):
            raise
        indices = [i for entity in entities for i in entity.get('assetIndices', ())]
        ids = [entity.get('id') for entity in entities]
        if (any(type(i) is not int for i in indices) or len(set(indices)) != len(indices)
                or any(not isinstance(ident, str) or not ident for ident in ids) or len(set(ids)) != len(ids)):
            raise
        normalized = []
        for entity in entities:
            try:
                normalized.extend(normalize_model_mapping({'entities': [entity]})['entities'])
            except GuideError as error:
                if not entity.get('assetIndices'):
                    raise
                coordinate_issues.append({'assetIndices': entity['assetIndices'], 'label': entity.get('label'),
                                          'frames': entity.get('frames'), 'reason': str(error)})
        return {**candidate, 'entities': normalized}


def entity_original_refs(bundle, entity):
    parts = bundle.get("assetParts")
    if parts is None:
        return [{"sourceIndex": index} for index in entity["assetIndices"]]
    return [parts[index - 1] for index in entity["assetIndices"]]


def spatial_prompt_context(bundle, input_format, *, scene_flow_policy=None):
    entities = []
    for entity in bundle["mapping"]["entities"]:
        item = {key: entity[key] for key in ("id", "label", "appearance")}
        if input_format == "references":
            refs = entity_original_refs(bundle, entity)
            item["assetIndices"] = sorted({ref["sourceIndex"] for ref in refs})
            regions = [
                {"imageIndex": ref["sourceIndex"], "label": ref["label"], "bbox": ref["bbox"]}
                for ref in refs
                if "bbox" in ref
            ]
            if regions:
                item["assetRegions"] = regions
        entities.append(item)
    return {
        **({"sceneFlowPolicy": scene_flow_policy, "sceneFlowRules": SCENE_FLOW_RULES}
           if scene_flow_policy == FIRST_SCENE_CONTINUITY else {}),
        "inputFormat": input_format,
        "entities": entities,
        "cameraSummary": bundle["mapping"]["cameraSummary"],
        'environmentReferences':deepcopy(bundle['mapping'].get('environmentReferences',[])),
    }


def scene_text_without_asset_indices(text, bundle):
    import re

    labels = {}
    for ref in bundle['mapping'].get('environmentReferences',[]):
        labels.setdefault(ref['sourceIndex'],[]).append('background environment reference')
    for entity in bundle["mapping"]["entities"]:
        for ref in entity_original_refs(bundle, entity):
            labels.setdefault(ref["sourceIndex"], []).append(entity["label"])
    labels = {index: ", ".join(dict.fromkeys(names)) for index, names in labels.items()}
    return re.sub(
        r"\b(?:Image|Img)\s*(\d+)\b",
        lambda match: labels.get(int(match[1]), "the corresponding character"),
        text,
        flags=re.I,
    )


def bind_spatial_prompt(prompt, bundle, asset_count, input_format, motion_enabled, scene_flow_policy=None):
    lines = ["SPATIAL IMAGE ROLES", "Keep the mapped identities through every shot; no extra cast."]
    if input_format == "references":
        for image_number, guide in enumerate(sorted(bundle["guides"], key=lambda item: item["index"]), asset_count + 1):
            if scene_flow_policy == FIRST_SCENE_CONTINUITY:
                role = "OPENING STATE ANCHOR" if guide["index"] == 0 else "LATER SCENE INTENT REFERENCE"
                lines.append(f"Image {image_number}: {role} near {guide['time']:.2f}s; same cast. Later positions and poses are not mandatory resets.")
                continue
            lines.append(
                f"Image {image_number}: asset-based spatial composition near {guide['time']:.2f}s of the planning reference; same entities, not extra characters. Its pose is not a mandatory motion keyframe."
            )
        for entity in bundle["mapping"]["entities"]:
            refs = ", ".join(
                (
                    f"Image {ref['sourceIndex']} panel {ref['label']} at normalized box {ref['bbox']}"
                    if "bbox" in ref
                    else f"Image {ref['sourceIndex']}"
                )
                for ref in entity_original_refs(bundle, entity)
            )
            lines.append(f"{entity['id']} ({entity['label']}): {refs}; {entity['appearance']}")
    else:
        lines.append(
            "The supplied first frame"
            + (" and last frame" if input_format == "first_last" else "")
            + " defines the visible cast and environment at those instants. Do not force offscreen cast into those frames. Generate natural movement from/between those compositions; no separate asset images or motion video are included."
        )
        for entity in bundle["mapping"]["entities"]:
            lines.append(
                f"{entity['id']} ({entity['label']}): {entity['appearance']}; maintain this identity on every later appearance."
            )
    lines.append("Camera/staging intent: " + bundle["mapping"]["cameraSummary"])
    for ref in bundle['mapping'].get('environmentReferences',[]):
        if input_format=='references':
            lines.append(f"Image {ref['sourceIndex']}: background/environment appearance reference, not an additional character. Preserve the guide camera; no measured foreground bbox is assigned.")
    if motion_enabled and PREVIS_RULES not in prompt:
        lines.append(PREVIS_RULES)
    if scene_flow_policy == FIRST_SCENE_CONTINUITY:
        lines.append(SCENE_FLOW_RULES)
    return prompt + "\n\n" + "\n".join(lines)


def image_data_url(path, max_side=1536):
    with Image.open(path) as original:
        image = ImageOps.exif_transpose(original).convert("RGB")
        image.thumbnail((max_side, max_side))
        output = BytesIO()
        image.save(output, format="JPEG", quality=92)
    return "data:image/jpeg;base64," + base64.b64encode(output.getvalue()).decode()













CAST_SHEET_SCHEMA = {
    "type": "object",
    "properties": {
        "sheets": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "imageIndex": {"type": "integer"},
                    "members": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "label": {"type": "string"},
                                "bbox": {"type": "array", "minItems": 4, "maxItems": 4,
                                         "items": {"type": "number", "minimum": 0, "maximum": 1}},
                            },
                            "required": ["label", "bbox"],
                            "additionalProperties": False,
                        },
                    },
                },
                "required": ["imageIndex", "members"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["sheets"],
    "additionalProperties": False,
}


def normalize_character_sheet_indices(analysis, characters):
    """Translate complete, unambiguous image sequences to original asset indices."""
    result = deepcopy(analysis)
    sheets = result.get('sheets') if isinstance(result, dict) else None
    if not isinstance(sheets, list) or len(sheets) != len(characters):
        return result
    indices = [row.get('imageIndex') if isinstance(row, dict) else None for row in sheets]
    if any(type(index) is not int for index in indices) or len(set(indices)) != len(indices):
        return result
    originals = [index for index, _ in characters]
    if set(indices) == set(originals):
        return result
    if set(indices) == set(range(len(characters))):
        mapping = dict(enumerate(originals))
    elif set(indices) == set(range(1, len(characters) + 1)):
        mapping = {i + 1: value for i, value in enumerate(originals)}
    else:
        return result
    for sheet in sheets:
        sheet['imageIndex'] = mapping[sheet['imageIndex']]
    return result


def character_asset_parts(assets, analysis):
    sheets = analysis.get("sheets")
    characters = {index for index, asset in enumerate(assets, 1) if asset["role"] == "character"}
    if not isinstance(sheets, list):
        raise GuideError("캐릭터 시트 분석 결과가 올바르지 않습니다.")
    members_by_source = {}
    for sheet in sheets:
        index, members = sheet.get("imageIndex"), sheet.get("members")
        if type(index) is not int or index not in characters or index in members_by_source:
            raise GuideError("캐릭터 시트 이미지 번호가 올바르지 않습니다.")
        if not isinstance(members, list) or len(members) == 1 or len(members) > 10:
            raise GuideError(
                "통합 시트는 서로 다른 멤버를 2~10개 영역으로 분리할 수 있어야 합니다."
            )
        boxes = []
        labels = set()
        for member_index, member in enumerate(members, 1):
            if not isinstance(member, dict):
                raise GuideError(f"통합 시트 {index}번의 멤버 {member_index}: 객체 형식이 필요합니다.")
            box, label = member.get("bbox"), member.get("label")
            if not isinstance(label, str) or not label.strip() or label.strip() in labels:
                raise GuideError(f"통합 시트 {index}번의 멤버 {member_index}: label이 비었거나 중복됐습니다.")
            if (
                not isinstance(box, list)
                or len(box) != 4
                or any(type(value) not in (int, float) or not 0 <= value <= 1 for value in box)
                or box[2] - box[0] < 0.02
                or box[3] - box[1] < 0.02
            ):
                raise GuideError(
                    f"통합 시트 {index}번의 멤버 {member_index}: bbox는 0..1 범위의 "
                    "[left,top,right,bottom] 좌표 4개이며 너비·높이는 각각 0.02 이상이어야 합니다."
                )
            left, top, right, bottom = box
            for previous_index, (x1, y1, x2, y2) in enumerate(boxes):
                intersection = max(0, min(right, x2) - max(left, x1)) * max(
                    0, min(bottom, y2) - max(top, y1)
                )
                if intersection > 0.15 * min(
                    (right - left) * (bottom - top), (x2 - x1) * (y2 - y1)
                ):
                    detail = {'imageIndex': index,
                              'members': [{'label': members[previous_index]['label'], 'bbox': boxes[previous_index]},
                                          {'label': label, 'bbox': box}],
                              'overlapRatio': round(intersection / min(
                                  (right-left)*(bottom-top), (x2-x1)*(y2-y1)), 4),
                              'limit': .15}
                    raise GuideError("통합 시트의 멤버 영역이 서로 겹칩니다. "
                                     + json.dumps(detail, ensure_ascii=False)
                                     + " 동일 인물의 앞·뒤·얼굴 참고 이미지라면 members=[]로 원본을 유지해야 합니다.")
            labels.add(label.strip())
            boxes.append(box)
        members_by_source[index] = members
    if members_by_source.keys() != characters:
        raise GuideError("일부 캐릭터 시트의 분석 결과가 누락되었습니다. " + json.dumps({
            'expectedImageIndices':sorted(characters), 'receivedImageIndices':sorted(members_by_source),
            'missingImageIndices':sorted(characters-set(members_by_source))},ensure_ascii=False))

    parts = []
    for index in range(1, len(assets) + 1):
        members = members_by_source.get(index)
        if members:
            for member in sorted(members, key=lambda item: (item["bbox"][1], item["bbox"][0])):
                parts.append(
                    {"sourceIndex": index, "label": member["label"].strip(), "bbox": member["bbox"]}
                )
        else:
            parts.append({"sourceIndex": index})
    return parts


def prepare_asset_parts(assets, parts, directory, *, image_constraints=None):
    working = []
    for index, part in enumerate(parts, 1):
        original = assets[part["sourceIndex"] - 1]
        item = {**original, **part}
        if "bbox" in part:
            target = directory / f"asset-part-{index}.png"
            with Image.open(original["path"]) as image:
                image = ImageOps.exif_transpose(image)
                box = tuple(
                    round(value * size)
                    for value, size in zip(part["bbox"], (*image.size, *image.size))
                )
                temporary = target.with_suffix(".part")
                crop = image.crop(box)
                if image_constraints:
                    crop = crop.convert("RGB")
                    width, height = crop.size
                    padded_width = max(width, math.ceil(height / image_constraints["max_aspect"]))
                    padded_height = max(height, math.ceil(width / image_constraints["max_aspect"]))
                    if (padded_width, padded_height) != crop.size:
                        crop = ImageOps.pad(crop, (padded_width, padded_height))
                    crop.thumbnail(
                        (min(2048, image_constraints["max_side"]),) * 2, Image.Resampling.LANCZOS
                    )
                    if min(crop.size) < image_constraints["min_side"]:
                        ratio = image_constraints["min_side"] / min(crop.size)
                        crop = crop.resize(
                            tuple(math.ceil(side * ratio) for side in crop.size),
                            Image.Resampling.LANCZOS,
                        )
                crop.save(temporary, format="PNG")
                temporary.replace(target)
            item["path"] = target
        working.append(item)
    return working


MAPPING_SCHEMA = {
    "type": "object",
    "properties": {
        "cameraSummary": {"type": "string"},
        "entities": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "string"},
                    "assetIndices": {"type": "array", "items": {"type": "integer"}},
                    "label": {"type": "string"},
                    "appearance": {"type": "string", "description": "Final appearance from the asset references only; never describe layout proxy geometry as the asset appearance."},
                    "sourceObjectIds": {"type": "array", "items": {"type": "string"}},
                    "confidence": {"type": "number"},
                    "frames": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "index": {"type": "integer"},
                                "visible": {"type": "boolean"},
                                "bbox": {"type": "array", "items": {"type": "number"}},
                            },
                            "required": ["index", "visible", "bbox"],
                            "additionalProperties": False,
                        },
                    },
                },
                "required": [
                    "id",
                    "assetIndices",
                    "label",
                    "appearance",
                    "sourceObjectIds",
                    "confidence",
                    "frames",
                ],
                "additionalProperties": False,
            },
        },
    },
    "required": ["cameraSummary", "entities"],
    "additionalProperties": False,
}








def mapping_field_issues(value, schema=None, path="$"):
    """Locate missing or mistyped mapping fields using the model's output contract."""
    schema = MAPPING_SCHEMA if schema is None else schema
    issues = contract_issues(value, schema, path, allow_extra=True)
    for issue in issues:
        if issue['message'].startswith('expected '):
            issue['message'] = 'Expected ' + issue['message'][9:]
        elif issue['message'] == 'required field missing':
            issue['message'] = 'Required field missing'
    return issues


def validate_mapping(mapping, assets, frames, scene_manifest, *, allow_ambiguous=False):
    field_issues = mapping_field_issues(mapping)
    if field_issues:
        raise GuideError("에셋 매핑 필수값 오류: " + json.dumps(field_issues, ensure_ascii=False))
    if not isinstance(mapping, dict) or not isinstance(mapping.get("cameraSummary"), str):
        raise GuideError("카메라·공간 분석 정보가 없습니다.")
    covered = []
    shared_targets = {index: set(asset['sourceObjectIds']) for index, asset in enumerate(assets, 1)
                      if len(asset.get('sourceObjectIds', ())) > 1 and asset.get('role') not in ('background','environment')}
    shared_covered = {index: set() for index in shared_targets}
    warnings = []
    ids = set()
    known = {
        item["id"]
        for item in (scene_manifest or {}).get("objects", [])
        if isinstance(item, dict) and "id" in item
    }
    for entity_index, entity in enumerate(mapping.get("entities", [])):
        if not entity.get("id") or entity["id"] in ids:
            raise GuideError("객체별 에셋 매핑 ID가 중복되거나 비어 있습니다.")
        ids.add(entity["id"])
        confidence = entity.get("confidence")
        if (
            type(confidence) not in (int, float)
            or not math.isfinite(confidence)
            or not 0 <= confidence <= 1
        ):
            raise GuideError(
                "에셋과 프리비즈 대상의 대응 관계가 불명확합니다: " + str(entity.get("label", ""))
            )
        indices = entity.get("assetIndices", [])
        if confidence < 0.65 and any(sample.get("visible") for sample in entity.get("frames", [])):
            issue = "에셋과 프리비즈 대상의 대응 관계가 불명확합니다: " + str(entity.get("label", ""))
            if not allow_ambiguous:
                raise GuideError(issue)
            warnings.append(issue)
        if not indices or any(
            type(index) is not int or not 1 <= index <= len(assets) for index in indices
        ):
            details = {
                "path": f"$.entities[{entity_index}].assetIndices",
                "entityId": entity["id"],
                "label": entity["label"],
                "receivedAssetIndices": indices,
                "allowedAssetIndices": list(range(1, len(assets) + 1)),
            }
            raise GuideError("에셋 이미지 매핑 번호가 올바르지 않습니다. "
                             + json.dumps(details, ensure_ascii=False))
        sheet_indices = [
            assets[index - 1]["sourceIndex"] for index in indices if "bbox" in assets[index - 1]
        ]
        from ..assets.asset_roles import canonical_asset_role
        entity_roles={canonical_asset_role(assets[index-1].get('role')) for index in indices}
        if len(entity_roles)>1 or 'audio' in entity_roles:
            raise GuideError('캐릭터·사물·배경은 서로 다른 유형의 매핑으로 분리해야 합니다. 음원은 시각 매핑에 포함할 수 없습니다.')
        if len(sheet_indices) != len(set(sheet_indices)):
            raise GuideError("통합 시트의 서로 다른 멤버를 하나의 인물로 매핑했습니다.")
        for index in indices:
            if index not in shared_targets:
                covered.append(index)
                continue
            targets = entity.get('sourceObjectIds', [])
            if (len(targets) != 1 or targets[0] not in shared_targets[index]
                    or targets[0] in shared_covered[index]):
                raise GuideError('공유 에셋은 확정된 개별 실행 객체에 한 번씩 매핑되어야 합니다.')
            shared_covered[index].add(targets[0])
        unknown = [value for value in entity.get("sourceObjectIds", []) if value not in known]
        if unknown:
            raise GuideError("원본에 없는 3D 객체 ID가 매핑되었습니다: " + json.dumps({
                'entityId': entity['id'], 'unknownSourceObjectIds': unknown,
                'knownSourceObjectIds': sorted(known),
            }, ensure_ascii=False))
        samples = entity.get("frames", [])
        received = [sample["index"] for sample in samples]
        expected = list(range(len(frames)))
        if sorted(received) != expected:
            details = {
                "path": f"$.entities[{entity_index}].frames",
                "entityId": entity["id"],
                "expectedIndices": expected,
                "receivedIndices": received,
                "missingIndices": sorted(set(expected) - set(received)),
                "unexpectedIndices": sorted(set(received) - set(expected)),
                "duplicateIndices": sorted({i for i in received if received.count(i) > 1}),
            }
            raise GuideError("공간 가이드 프레임별 대상 매핑이 누락되거나 중복되었습니다. "
                             + json.dumps(details, ensure_ascii=False))
        for sample in samples:
            box = sample.get("bbox", [])
            if (
                len(box) != 4
                or any(
                    type(value) not in (int, float)
                    or not math.isfinite(value)
                    or not 0 <= value <= 1
                    for value in box
                )
                or type(sample.get("visible")) is not bool
            ):
                raise GuideError("공간 가이드의 2D 위치 정보가 올바르지 않습니다.")
            if sample["visible"] and (box[2] <= box[0] or box[3] <= box[1]):
                raise GuideError("보이는 대상의 화면 경계가 올바르지 않습니다.")
    refs=mapping.get('environmentReferences',[])
    if not isinstance(refs,list):
        raise GuideError('배경 참조 목록 형식이 올바르지 않습니다.')
    for ref in refs:
        index=ref.get('assetIndex') if isinstance(ref,dict) else None
        if (type(index) is not int or not 1<=index<=len(assets)
                or assets[index-1].get('role') not in ('background','environment')
                or ref.get('role')!=assets[index-1].get('role')
                or ref.get('assetId')!=str(assets[index-1].get('id') or assets[index-1].get('assetId') or f'input-{index}')
                or ref.get('bbox') is not None or ref.get('visible') is not None):
            raise GuideError('배경 참조가 등록 에셋과 일치하지 않습니다.')
        covered.append(index)
    covered.extend(index for index, targets in shared_targets.items() if shared_covered[index] == targets)
    if sorted(covered) != list(range(1, len(assets) + 1)):
        missing = sorted(set(range(1, len(assets) + 1)) - set(covered))
        details = {
            "missingAssets": [{"index": i, "role": assets[i - 1].get("role"),
                               "label": assets[i - 1].get("label", ""),
                               "name": assets[i - 1].get("name") or Path(str(assets[i - 1].get("path", ""))).name,
                               "sourceIndex": assets[i - 1].get("sourceIndex")} for i in missing],
            "duplicateAssetIndices": sorted({i for i in covered if covered.count(i) > 1}),
            "receivedAssetIndices": covered,
        }
        raise GuideError("일부 에셋이 누락되거나 중복 매핑되었습니다. "
                         + json.dumps(details, ensure_ascii=False))
    return warnings








class SpatialGuideBuilder:
    def __init__(self, request, image_editor, *, model="gpt-6.1-terra", image_model="gpt-image-2", character_layout="single"):
        self.request = request
        self.image_editor = image_editor
        self.model = model
        self.image_model = image_model
        self.character_layout = character_layout

    async def analyze(self, name, schema, prompt, images):
        content=[{'type':'input_text','text':'Analyze the images in their numbered order.'}]
        for number,path in enumerate(images,1):
            if name=='spatial_guide_verification':
                role=('SOURCE_LAYOUT: intentional proxy geometry; never evaluate its mannequin as candidate residue.'
                      if number==1 else
                      'CANDIDATE_GUIDE: evaluate replacement, composition, support and ALL result boxes ONLY in this image.'
                      if number==len(images) else 'REFERENCE_ONLY: identity sheet or previous-scene continuity, not the candidate.')
                content.append({'type':'input_text','text':f'IMAGE {number}/{len(images)} — {role}'})
            content.append({'type':'input_image','image_url':image_data_url(path,analysis_image_max_side(path))})
        body = {
            "model": self.model,
            "instructions": prompt,
            "input": [
                {
                    "role": "user",
                    "content": content,
                }
            ],
            "text": {
                "format": {"type": "json_schema", "name": name, "strict": True, "schema": schema}
            },
        }
        return read_json_response(await self.request("responses", body))

    async def repair_mapping(self, bundle, prompt, images, assets, frames, scene_manifest,
                             save, check_owner, *, mapping_request=None, analysis_sheets=None, sheet_refs=None,
                             binding_store=None, binding_scope=None):
        attempts = bundle.setdefault("mappingAttempts", [])
        inventory = build_asset_inventory(assets)
        log_asset_event('mapping_inputs',job_id=bundle.get('jobId'),mappingAssetCount=len(assets),
                        assets=asset_rows(assets),cachedAttemptCount=len(attempts),
                        layoutIndices=[f.get('index') for f in frames])
        bundle['assetMappingInventory'] = assess_asset_inventory(inventory, {}, frames, scene_manifest)
        save()
        candidates = []
        known_source_ids = sorted({item['id'] for item in (scene_manifest or {}).get('objects', [])
                                   if isinstance(item, dict) and isinstance(item.get('id'), str)})
        confirmed = binding_store.load(binding_scope, assets) if binding_store and binding_scope and known_source_ids else []
        confirmed_by_key = {r['assetKey']:r for r in confirmed}
        confirmed_by_key.update({r['assetKey']:r for r in explicit_bindings(assets, scene_manifest)})
        confirmed = list(confirmed_by_key.values())
        native_seed = None

        def remember_links(value):
            records = {r['assetKey']:r for r in capture_bindings(value, assets, scene_manifest)}
            records.update(confirmed_by_key)
            bundle['assetObjectBindings'] = list(records.values())
            _, bundle['assetBindingStatus'] = mapping_from_bindings(
                list(records.values()), assets, frames, scene_manifest)
            if binding_store and binding_scope and records:
                binding_store.save(binding_scope, list(records.values()))

        if confirmed and scene_manifest:
            native_mapping, report = mapping_from_bindings(confirmed, assets, frames, scene_manifest)
            bundle['assetBindingStatus'] = report
            try:
                validate_mapping(native_mapping, assets, frames, scene_manifest)
            except (GuideError, ValueError, TypeError, KeyError, AttributeError):
                if native_mapping['entities'] and not mapping_field_issues(native_mapping):
                    native_seed = native_mapping
                    bundle['nativeMappingSeed'] = deepcopy(native_mapping)
            else:
                bundle.update(mapping=native_mapping, mappingWarnings=[], mappingStatus='ready',
                              mappingSource='saved_binding_and_blender_measurements')
                remember_links(native_mapping)
                bundle['assetMappingInventory'] = assess_asset_inventory(inventory, native_mapping, frames, scene_manifest)
                save()
                logging.getLogger('uvicorn.error').info(
                    '[asset-mapping] 확정된 객체 연결과 Blender 측정값 재사용 · AI 매핑 호출 생략')
                return

        def apply_source_id_policy(value):
            # With no exported 3D metadata there is no source-ID namespace to map.
            # Entity identities, asset assignments and observed 2D boxes stay intact.
            if not isinstance(value, dict):
                return value, []
            from ..assets.asset_mapping_inventory import attach_environment_references
            value=attach_environment_references(value,assets)
            value = deepcopy(value)
            changes = []
            entities = value.get('entities')
            if isinstance(entities, list):
                for entity in entities:
                    if not isinstance(entity, dict):
                        continue
                    # Missing native linkage means unknown, not missing visual analysis.
                    # Keep invalid supplied values for validation; never infer an ID.
                    if 'sourceObjectIds' not in entity:
                        entity['sourceObjectIds'] = []
                        changes.append({'entityId': entity.get('id'), 'added': [],
                                        'reason': 'missing_native_reference'})
                    source_ids = entity.get('sourceObjectIds')
                    if not known_source_ids and isinstance(source_ids, list) and source_ids and all(isinstance(i, str) for i in source_ids):
                        changes.append({'entityId': entity.get('id'), 'removed': source_ids[:],
                                        'reason': 'no_native_object_metadata'})
                        entity['sourceObjectIds'] = []
            value, native_changes = apply_confirmed_links(value, confirmed, assets, frames, scene_manifest)
            return value, changes + native_changes

        def consider(value, record=None):
            try:
                value, changes = apply_source_id_policy(value)
                warnings = validate_mapping(value, assets, frames, scene_manifest, allow_ambiguous=True)
            except (GuideError, ValueError, TypeError, KeyError, AttributeError):
                return None
            candidates.append((value, warnings))
            if changes and record is not None:
                record['sourceObjectIdAdjustments'] = changes
            return warnings

        for previous in attempts:
            log_mapping_attempt(bundle,previous,assets)
            warnings = consider(previous.get("candidate"), previous)
            if warnings == []:
                bundle.update(mapping=candidates[-1][0], mappingWarnings=[], mappingStatus="ready")
                remember_links(bundle['mapping'])
                bundle['assetMappingInventory'] = assess_asset_inventory(inventory, bundle['mapping'], frames, scene_manifest)
                save()
                return
        if not attempts and frames and scene_manifest:
            camera_data = []
            for frame in frames:
                t = frame.get('time')
                matches = [row for row in scene_manifest.get('frames', []) if isinstance(row, dict)
                           and type(t) in (int, float) and type(row.get('time')) in (int, float)
                           and abs(row['time'] - t) < 1e-5]
                camera = matches[0].get('camera') if len(matches) == 1 else None
                location = camera.get('location') if isinstance(camera, dict) else None
                lens = camera.get('lens') if isinstance(camera, dict) else None
                if (not isinstance(location, list) or len(location) != 3
                        or any(type(v) not in (int, float) or not math.isfinite(v) for v in location)
                        or type(lens) not in (int, float) or not math.isfinite(lens)):
                    break
                camera_data.append({'index': frame['index'], 'position': location, 'lens': lens})
            if len(camera_data) == len(frames):
                native_mapping, adjustments = complement_mapping_from_native(
                    {'cameraSummary': 'Blender camera measurements: ' + json.dumps(camera_data, ensure_ascii=False),
                     'entities': []}, assets, frames, scene_manifest)
                try:
                    validate_mapping(native_mapping, assets, frames, scene_manifest)
                except (GuideError, ValueError, TypeError, KeyError, AttributeError):
                    pass
                else:
                    bundle.update(mapping=native_mapping, mappingWarnings=[], mappingStatus='ready',
                                  nativeMappingAdjustments=adjustments)
                    remember_links(native_mapping)
                    bundle['assetMappingInventory'] = assess_asset_inventory(inventory, native_mapping, frames, scene_manifest)
                    save()
                    return
        total_limit = MAPPING_REPAIR_ATTEMPTS + MAPPING_REGENERATION_ATTEMPTS
        mapping_schema = deepcopy(MAPPING_SCHEMA)
        source_id_schema = mapping_schema['properties']['entities']['items']['properties']['sourceObjectIds']
        if known_source_ids:
            source_id_schema['items']['enum'] = known_source_ids
            source_id_rules = (
                "Original 3D object metadata is supplied. sourceObjectIds may contain ONLY exact "
                "entries from knownSourceObjectIds. Never derive 3D source IDs from names, asset "
                "labels, descriptions or pixels. "
            )
        else:
            source_id_schema['maxItems'] = 0
            source_id_rules = VIDEO_ONLY_MAPPING_RULES
        frame_schema = mapping_schema["properties"]["entities"]["items"]["properties"]["frames"]
        frame_schema.update(minItems=len(frames), maxItems=len(frames))
        frame_schema["items"]["properties"]["index"]["enum"] = list(range(len(frames)))
        mapping_schema["properties"]["entities"]["items"]["properties"]["assetIndices"] = {
            "type": "array",
            "minItems": 1,
            "items": {"type": "integer", "enum": list(range(1, len(assets) + 1))},
        }
        box_schema = mapping_schema['properties']['entities']['items']['properties']['frames']['items']['properties']['bbox']
        box_schema.update(minItems=4,maxItems=4,items={'type':'integer','minimum':0,'maximum':1000})
        numbering_rules = source_id_rules + (SINGLE_CHARACTER_RULE if self.character_layout=='single' else '') + (
            "LAYOUT IMAGES ARE FIRST. Measure boxes ONLY in those layout images, never in asset images. "
            "bbox convention is [y_min,x_min,y_max,x_max], four integer coordinates on 0..1000. "
            "The server converts this explicit convention to internal normalized xyxy. "
            "Asset images follow layouts and supply identity only, not object positions. "
            "Describe only the asset. For people, use separate sentences for face/body/skin, hair, clothing, footwear, accessories and makeup. "
            "Never describe a layout's gray/wooden proxy as the final asset appearance. "
            "Return each requested assetMappings key exactly once; Python assigns its registered asset index. "
            "Hidden objects use visible=false and [0,0,0,0]. "
            "Background/environment references are required assets too: map their intended regions "
            "under their registered asset key even when they are not a discrete foreground object. "
            "Multiple complementary references may share one stable identity. "
            "EVERY requested asset analysis MUST have exactly one sample for EACH "
            "layout index listed in layoutIndices, including index 0. Never omit unchanged, hidden, "
            "or offscreen samples. Inspect each layout independently for visibility and position; "
            "do not copy another frame's box or treat missing observations as hidden. "
            "Entity id is a new stable mapping identity, distinct from sourceObjectIds. "
            "Do not invent visible boxes for hidden props. "
        )
        if analysis_sheets:
            numbering_rules += (
                ' After the layout images, asset references are ANALYSIS CONTACT SHEETS, '
                'not one image per asset. Use analysisSheetReferences to locate each numbered '
                'asset by imageNumber and bbox. assetIndex identifies the registered asset, '
                'never contact sheet number. Preserve distinct identities. '
            )
        contract = {
            "sceneRequest": prompt if mapping_request is None else mapping_request,
            "assetIndices": list(range(1, len(assets) + 1)),
            "assets": [{"index": index, "imageNumber":len(frames)+index, "role": asset["role"],
                        **({'characterLayout':'single'} if asset['role']=='character' and self.character_layout=='single' else {}),
                        "label": asset.get("label", ""), "sourceIndex": asset.get("sourceIndex")}
                       for index, asset in enumerate(assets, 1)],
            "layoutIndices": list(range(len(frames))),
            "layoutImages": [{"index":f["index"],"imageNumber":i+1,"time":f["time"]} for i,f in enumerate(frames)],
            "knownSourceObjectIds": known_source_ids,
            "nativeObjectFacts": [{k:obj[k] for k in ('id','name','role','kind','label','parentId') if k in obj}
                                  for obj in (scene_manifest or {}).get('objects',[])
                                  if isinstance(obj,dict) and not obj.get('parentId')
                                  and obj.get('type') not in ('CAMERA','LIGHT')],
            "mappingMode": "native_objects" if known_source_ids else "video_frames_only",
            "hiddenEntitySample": {"index": 0, "visible": False, "bbox": [0, 0, 0, 0]},
        }
        if analysis_sheets:
            contract['analysisSheetReferences'] = [{**ref, 'imageNumber': len(frames) + ref['sheetIndex']} for ref in sheet_refs]
            for asset, ref in zip(contract['assets'], sheet_refs):
                asset['imageNumber'] = len(frames) + ref['sheetIndex']
        asset_facts = build_asset_analysis_contract(assets, frames, sheet_refs if analysis_sheets else (), len(frames))
        contract['pythonAssetFacts'] = asset_facts
        for asset, facts in zip(assets, asset_facts.values()):
            previous_binding = confirmed_by_key.get(asset_key(asset))
            if previous_binding:
                facts['confirmedSourceObjectIds'] = previous_binding['sourceObjectIds'][:]
        bundle['assetAnalysisContract'] = deepcopy(asset_facts)
        save()
        while len(attempts) < total_limit:
            # Ambiguous but structurally usable mappings already have a warning fallback.
            if len(attempts) >= MAPPING_REPAIR_ATTEMPTS and candidates:
                break
            regenerating = len(attempts) >= MAPPING_REPAIR_ATTEMPTS
            if check_owner:
                check_owner()
            target_indices, target_frames, target_entity, prior_mapping = [], [], None, None
            if not attempts and native_seed:
                prior_mapping = deepcopy(native_seed)
                covered = {i for entity in prior_mapping['entities'] for i in entity['assetIndices']}
                covered.update(r['assetIndex'] for r in prior_mapping.get('environmentReferences', []))
                target_indices = [i for i in range(1,len(assets)+1) if i not in covered]
            if attempts and not regenerating:
                prior_mapping = attempts[-1].get('candidate')
                try:
                    validate_mapping(prior_mapping, assets, frames, scene_manifest)
                except GuideError as error:
                    prefix = '일부 에셋이 누락되거나 중복 매핑되었습니다. '
                    message = str(error)
                    if message.startswith(prefix):
                        try:
                            details = json.loads(message[len(prefix):])
                        except (ValueError, TypeError):
                            details = {}
                        if not details.get('duplicateAssetIndices'):
                            target_indices = [row['index'] for row in details.get('missingAssets', [])
                                              if type(row.get('index')) is int]
                    frame_prefix = '공간 가이드 프레임별 대상 매핑이 누락되거나 중복되었습니다. '
                    if message.startswith(frame_prefix):
                        try:
                            details = json.loads(message[len(frame_prefix):])
                        except (ValueError, TypeError):
                            details = {}
                        if not details.get('duplicateIndices') and not details.get('unexpectedIndices'):
                            target_frames = [i for i in details.get('missingIndices', []) if type(i) is int]
                            target_entity = next((e for e in prior_mapping.get('entities', [])
                                                  if e.get('id') == details.get('entityId')), None)
                            if target_entity and target_frames:
                                target_indices = target_entity.get('assetIndices', [])
                except (ValueError, TypeError, KeyError, AttributeError):
                    prior_mapping = None
                # Do not repeat the full analysis when the missing part cannot
                # be isolated safely from the previous response.
                if not target_indices:
                    break
            feedback = ""
            if attempts:
                feedback = (
                    "\nREPAIR THE MAPPING. Correct the reported issue and return the complete mapping. "
                    "Preserve valid assignments and camera framing. Confidence reflects assignment consistency. "
                    "For background references, determine their intended environment regions and appearance roles "
                    "from the brief and assets. Several background assets may form complementary regions of one "
                    "environment. Use layout frames for viewpoint and placement; proxy texture resemblance is not "
                    "an identity requirement. Keep genuinely uncertain assignments marked uncertain. "
                    + json.dumps({"validationIssue": attempts[-1].get("issue"),
                                  "previousCandidate": attempts[-1].get("candidate")}, ensure_ascii=False)
                )
            if regenerating:
                feedback = (
                    "\nREGENERATE THE COMPLETE MAPPING FROM THE ORIGINAL IMAGES. "
                    "Previous repair responses lack usable required data. Re-evaluate the current assets and layouts "
                    "and return a fresh complete mapping; retain only identities supported by the current inputs. "
                    "Hidden or not-yet-introduced characters still require one visible=false, zero-bbox sample "
                    "per layout. Do not force an offscreen character into the shot or invent positions. "
                    + json.dumps({"validationIssues": [attempt.get("issue") for attempt in attempts],
                                  "fieldIssues": attempts[-1].get("fieldIssues", [])}, ensure_ascii=False)
                )
            request_schema = deepcopy(mapping_schema)
            request_contract = deepcopy(contract)
            request_rules = numbering_rules
            if target_indices and isinstance(prior_mapping, dict):
                request_contract['assetIndices'] = target_indices
                request_contract['assets'] = [row for row in contract['assets'] if row['index'] in target_indices]
                if 'analysisSheetReferences' in request_contract:
                    request_contract['analysisSheetReferences'] = [row for row in request_contract['analysisSheetReferences']
                                                                  if row.get('assetIndex') in target_indices]
                request_schema['properties']['entities']['items']['properties']['assetIndices']['items']['enum'] = target_indices
                feedback = ('\nAnalyze ONLY the missing asset indices. Return assetMappings only for their requested keys; '
                            'do not repeat or change already mapped analyses. '
                            'Provide a separate observation for every requested layout frame. '
                            'Do not guess visibility or positions.')
                if attempts and attempts[-1].get('coordinateIssues'):
                    feedback += ' A visible observation requires y_min < y_max and x_min < x_max; never use a zero box.'
                if target_frames and target_entity:
                    request_contract['layoutIndices'] = target_frames
                    request_contract['layoutImages'] = [row for row in contract['layoutImages'] if row['index'] in target_frames]
                    frame_spec = request_schema['properties']['entities']['items']['properties']['frames']
                    frame_spec.update(minItems=len(target_frames), maxItems=len(target_frames))
                    frame_spec['items']['properties']['index']['enum'] = target_frames
                    feedback = ('\nAnalyze ONLY the missing layout frames for identity ' + target_entity['id'] +
                                '. Return the requested assetMappings keys with the same id and only the missing frame observations. '
                                'Do not guess visibility or positions.')
            if target_indices:
                request_contract['pythonAssetFacts'] = {key: value for key, value in asset_facts.items()
                                                        if value['assetIndex'] in target_indices}
            requested_indices = target_indices or list(range(1, len(assets) + 1))
            request_schema = asset_mapping_schema(request_schema, requested_indices)
            feedback += (
                '\nPYTHON-OWNED ASSET ANALYSIS CONTRACT: Return cameraSummary and assetMappings. '
                'assetMappings must contain EVERY key in pythonAssetFacts, each with its actual analysis. '
                'Copy no additional keys. Python owns registration, roles, IDs, indices and measured image facts; '
                'do not omit, renumber, replace or reclassify registered assets. Do not return an entities array or assetIndices. '
                'Analyze appearance, entity identity, confidence, native linkage and every requested layout frame for EACH asset. '
                'The declared referenceImageNumber and referenceRegion locate the asset reference; they are NOT its position in the scene. '
                'Use only layout images or supplied native evidence for scene boxes and visibility. '
                'An omitted analysis is an incomplete response, never an offscreen asset. '
                'Use visible=false and zero bbox ONLY when the observed layout supports absence. '
                'If multiple references truly depict the same entity, reuse its id and consistent layout observations. '
                'Otherwise keep character, object and environment analyses separate. '
                'No invented observations or unknown placeholders.\n'
                'MANDATORY MAPPING INPUT/OUTPUT CONTRACT\n' + json.dumps(request_contract, ensure_ascii=False))
            record = {"attempt": len(attempts) + 1, "candidate": None,
                      "mode": "regenerate" if regenerating else "repair"}
            record['requiredAssetKeys'] = list(request_contract['pythonAssetFacts'])
            if target_indices:
                record['targetAssetIndices'] = target_indices
            if target_frames:
                record['targetFrameIndices'] = target_frames
            try:
                record["candidate"] = await self.analyze(
                    "spatial_asset_mapping", request_schema, request_rules + feedback,
                    [f["path"] for f in frames] + (list(analysis_sheets) if analysis_sheets else [Path(a["path"]) for a in assets]),
                )
                record["rawCandidate"] = deepcopy(record["candidate"])
                record['candidate'] = normalize_asset_mapping(record['candidate'], requested_indices)
                record["coordinateConvention"] = "yxyx_1000"
                coordinate_issues = []
                record['coordinateIssues'] = coordinate_issues
                record["candidate"] = normalize_mapping_for_repair(record["candidate"], coordinate_issues)
                record['candidate'], changes = apply_source_id_policy(record['candidate'])
                if target_indices:
                    partial_issues = mapping_field_issues(record['candidate'])
                    if partial_issues:
                        record['fieldIssues'] = partial_issues
                        raise GuideError('에셋 매핑 필수값 오류: ' + json.dumps(partial_issues, ensure_ascii=False))
                    new_entities = record['candidate'].get('entities') if isinstance(record['candidate'], dict) else None
                    if not isinstance(new_entities, list) or any(
                        not isinstance(entity, dict) or not isinstance(entity.get('assetIndices'), list)
                        or any(type(i) is not int or i not in target_indices for i in entity['assetIndices'])
                        for entity in new_entities):
                        raise GuideError('누락 에셋 전용 응답에 기존 에셋이나 잘못된 번호가 포함되었습니다.')
                    record['partialCandidate'] = deepcopy(record['candidate'])
                    if target_frames:
                        if (len(new_entities) != 1 or new_entities[0].get('id') != target_entity.get('id')
                                or new_entities[0].get('assetIndices') != target_entity.get('assetIndices')
                                or sorted(f.get('index') for f in new_entities[0].get('frames', [])) != sorted(target_frames)):
                            raise GuideError('누락 프레임 전용 응답이 기존 대상 또는 요청 프레임과 일치하지 않습니다.')
                        merged = deepcopy(prior_mapping)
                        existing = next(e for e in merged['entities'] if e.get('id') == target_entity['id'])
                        existing['frames'].extend(deepcopy(new_entities[0]['frames']))
                        existing['frames'].sort(key=lambda row: row['index'])
                        record['candidate'] = merged
                    else:
                        record['candidate'] = {**deepcopy(prior_mapping),
                            'entities': deepcopy(prior_mapping['entities']) + deepcopy(new_entities)}
                if changes:
                    record['sourceObjectIdAdjustments'] = changes
                record['candidate'], native_changes = complement_mapping_from_native(
                    record['candidate'], assets, frames, scene_manifest)
                if native_changes:
                    record['nativeMappingAdjustments'] = native_changes
                record["fieldIssues"] = mapping_field_issues(record["candidate"])
                try:
                    validate_mapping(record["candidate"], assets, frames, scene_manifest)
                except GuideError:
                    # Some providers return an incomplete canonical list alongside
                    # a complete versioned list. Accept only an exact extension of
                    # the canonical entries, after the usual full validation.
                    raw = record['rawCandidate']
                    primary = raw.get('entities') if isinstance(raw, dict) else None
                    viable = []
                    if isinstance(primary, list) and all(isinstance(e, dict) and isinstance(e.get('id'), str) for e in primary):
                        for key, alternate in raw.items():
                            if not re.fullmatch(r'entities_v[0-9]+', key) or not isinstance(alternate, list):
                                continue
                            ids = [e.get('id') for e in alternate if isinstance(e, dict)]
                            if len(ids) != len(alternate) or len(ids) != len(set(ids)) or not all(e in alternate for e in primary):
                                continue
                            proposed = {k: deepcopy(v) for k, v in raw.items() if not re.fullmatch(r'entities_v[0-9]+', k)}
                            proposed['entities'] = deepcopy(alternate)
                            try:
                                proposed = normalize_model_mapping(proposed)
                                proposed, adjustments = apply_source_id_policy(proposed)
                                validate_mapping(proposed, assets, frames, scene_manifest)
                            except (GuideError, ValueError, TypeError, KeyError, AttributeError):
                                continue
                            viable.append((key, proposed, adjustments))
                    if len(viable) != 1:
                        raise
                    key, record['candidate'], adjustments = viable[0]
                    record['entityListNormalization'] = {'source': key, 'reason': 'complete_consistent_entity_list'}
                    if adjustments:
                        record['sourceObjectIdAdjustments'] = adjustments
                    record['fieldIssues'] = mapping_field_issues(record['candidate'])
                record["issue"] = None
            except (GuideError, ValueError, TypeError, KeyError, AttributeError, httpx.HTTPError) as error:
                if isinstance(error, httpx.HTTPStatusError):
                    record["issue"] = f"모델 요청 실패: HTTP {error.response.status_code}"
                elif isinstance(error, httpx.HTTPError):
                    record["issue"] = f"모델 통신 실패: {type(error).__name__}"
                else:
                    record["issue"] = str(error)
            if check_owner:
                check_owner()
            status_candidate = prior_mapping if target_indices and record.get('issue') else record.get('candidate')
            bundle['assetMappingInventory'] = assess_asset_inventory(
                inventory, status_candidate, frames, scene_manifest)
            record['assetMappingStatus'] = [
                {'index': item['index'], 'registrationStatus': item['registrationStatus'],
                 'linkStatus': item['linkStatus'], 'analysisStatus': item['analysisStatus']}
                for item in bundle['assetMappingInventory']]
            attempts.append(record)
            for issue in record.get('coordinateIssues', []):
                logging.getLogger('uvicorn.error').warning(
                    '[asset-mapping] 좌표 오류 · 작업 %s · 에셋 %s %s\n  %s · 프레임 좌표=%s',
                    bundle.get('jobId'), issue['assetIndices'], issue['label'],
                    issue['reason'], json.dumps(issue['frames'], ensure_ascii=False),
                )
            log_mapping_attempt(bundle,record,assets)
            consider(record["candidate"])
            bundle["mappingStatus"] = "repairing" if record["issue"] else "ready"
            save()
            if not record["issue"]:
                bundle.update(mapping=record["candidate"], mappingWarnings=[])
                remember_links(bundle['mapping'])
                save()
                return
            logging.getLogger("uvicorn.error").info(
                "[asset-mapping] 검증 실패 %d/%d · %s",
                record["attempt"], total_limit, record["issue"],
            )
        if candidates:
            mapping, warnings = min(candidates, key=lambda item: (
                len(item[1]), -min(entity["confidence"] for entity in item[0]["entities"]),
            ))
            bundle.update(mapping=mapping, mappingWarnings=warnings, mappingStatus="ready_with_warnings")
            remember_links(mapping)
            bundle['assetMappingInventory'] = assess_asset_inventory(inventory, mapping, frames, scene_manifest)
            save()
            logging.getLogger("uvicorn.error").info(
                "[asset-mapping] 보정 3회 완료 · 보정 필요 %d건 · 이미지 생성 계속", len(warnings),
            )
            return
        bundle["mappingStatus"] = "unresolved"
        error_attempts = [
            {"attempt": attempt.get("attempt", index + 1),
             "mode": attempt.get("mode"),
             "issue": str(attempt.get("issue") or "필수 매핑 데이터 누락")[:1200]}
            for index, attempt in enumerate(attempts)
        ]
        bundle["mappingErrorSummary"] = {"attempts": error_attempts}
        save()
        attempt_details = " / ".join(
            f"{item['attempt']}차: {item['issue']}" for item in error_attempts
        ) or "검증 결과가 없습니다."
        raise GuideError(
            f"에셋 매핑을 {len(error_attempts)}회 시도했으나 완료하지 못했습니다. "
            f"{attempt_details}. 상세 정보는 mappingAttempts를 확인하세요."
        )

    async def detect_asset_parts(self, assets, *, on_attempt=None):
        characters = [
            (index, asset) for index, asset in enumerate(assets, 1) if asset["role"] == "character"
        ]
        if self.character_layout=='single':
            if on_attempt:
                on_attempt({'attempt':0,'status':'declared_single','aiCalls':0,'issue':None,
                    'expectedImageIndices':[i for i,_ in characters],
                    'candidate':{'sheets':[{'imageIndex':i,'members':[]} for i,_ in characters]},
                    'reason':'one_person_per_character_image_keep_complete_reference'})
            return single_character_parts(assets)
        analysis = {"sheets": []}
        if not characters:
            return character_asset_parts(assets, analysis)
        layout_hints = []
        for index, asset in characters:
            try:
                with Image.open(asset['path']) as image:
                    hint = detect_sheet_layout(image)
            except (OSError, ValueError):
                hint = None
            if hint:
                layout_hints.append({'imageIndex': index, **hint})
        prompt = (
                "Inspect these character references for structured sheets of DIFFERENT named or visually distinct people. "
                "Return one sheets entry per input, using these original imageIndex values in order: "
                + json.dumps([index for index, _ in characters])
                + ". "
                "For a multi-person sheet locate one non-overlapping rectangular panel per distinct person. "
                "Inspect rows as well as columns: a top row with one person's front/back/face views "
                "and a bottom row with another person's views is TWO members. Each member's panel "
                "must include their entire row, not just a face or one turnaround view. "
                "Also inspect vertical columns: a column containing one person's portrait, front/back "
                "outfits and details is ONE member, and adjacent columns with distinct people are separate members. "
                "Choose row or column grouping from the content, not the image aspect ratio. "
                "Include their face and full-body turnaround views together in their panel. Use the label printed "
                "for that person when readable. Front, side, back and detail views of one person are a single identity. "
                "For a single-person sheet or a group photo without separable panels return an empty members list. "
                "Evaluate identity count independently WITHIN EACH input image, not across the batch. "
                "A headless outfit front, the matching outfit back and one face portrait in the same image "
                "are views of ONE character: return members=[] for that image, even with two or three divider panels. "
                "Never create overlapping whole-image and face/outfit members for the same identity. "
                "bbox is [left, top, right, bottom] relative to the full input image in the range 0..1. "
                "Use normalized fractions, never pixel or 0..1000 coordinates. "
                "Labels must be nonempty and unique within each sheet; use distinct descriptive labels "
                "when there are no printed names."
                " Python detected the following regular divider candidates (xyxy normalized coordinates): "
                + json.dumps(layout_hints, ensure_ascii=False)
                + ". These are layout hints, not confirmed people: verify each region visually and group "
                  "multiple views of the same identity. Do not treat outfit details as extra people."
        )
        feedback = ''
        sheet_schema = deepcopy(CAST_SHEET_SCHEMA)
        sheet_schema['properties']['sheets'].update(minItems=len(characters),maxItems=len(characters))
        sheet_schema['properties']['sheets']['items']['properties']['imageIndex']['enum'] = [i for i,_ in characters]
        for attempt in range(1, 3):
            analysis = await self.analyze(
                "spatial_character_sheet", sheet_schema, prompt + feedback,
                [Path(asset['path']) for _, asset in characters],
            )
            raw_analysis = deepcopy(analysis)
            analysis = normalize_character_sheet_indices(analysis, characters)
            record = {'attempt': attempt, 'rawCandidate': raw_analysis, 'candidate': deepcopy(analysis), 'issue': None}
            expected_indices = {i for i,_ in characters}
            sheets = analysis.get('sheets') if isinstance(analysis,dict) else None
            received_indices = {s['imageIndex'] for s in sheets if isinstance(s,dict) and type(s.get('imageIndex')) is int} if isinstance(sheets,list) else set()
            missing_indices = expected_indices-received_indices
            record.update(expectedImageIndices=sorted(expected_indices),receivedImageIndices=sorted(received_indices),
                          missingImageIndices=sorted(missing_indices))
            try:
                parts = character_asset_parts(assets, analysis)
            except (GuideError, ValueError, TypeError, KeyError, AttributeError) as error:
                record['issue'] = str(error)
                if attempt == 2 and missing_indices and isinstance(sheets,list):
                    # Keep only validated authored crops; an omitted image stays
                    # whole and explicitly unresolved, never guessed single-person.
                    completed = {'sheets':deepcopy(sheets)+[
                        {'imageIndex':i,'members':[]} for i in sorted(missing_indices)]}
                    try:
                        parts = character_asset_parts(assets,completed)
                    except (GuideError,ValueError,TypeError,KeyError,AttributeError):
                        pass
                    else:
                        for part in parts:
                            if part['sourceIndex'] in missing_indices:
                                part.update(analysisStatus='unresolved',analysisReason='missing_sheet_analysis')
                        record['recovery']={'status':'continued_with_warnings',
                            'keptWholeImageIndices':sorted(missing_indices),
                            'reason':'missing_analysis_kept_original_without_inventing_members'}
                        if on_attempt:
                            on_attempt(record)
                        logging.getLogger('uvicorn.error').warning(
                            '[캐릭터 시트] 분석 누락 · 원본 이미지 유지 후 계속 · %s',json.dumps(record['recovery'],ensure_ascii=False))
                        return parts
                if on_attempt:
                    on_attempt(record)
                if attempt == 2:
                    raise GuideError('캐릭터 통합 시트 분석 2회 실패: ' + str(error)) from error
                feedback = ('\nCorrect the previous sheet analysis using the same images. '
                            'Do not merge different people or guess missing image regions. Error: '
                            + str(error) + '\nPrevious response: '
                            + json.dumps(analysis, ensure_ascii=False))
                continue
            record['layoutComparison'] = compare_sheet_layout(analysis, layout_hints)
            for comparison in record['layoutComparison']:
                if comparison['status'] == 'layout_hint_difference':
                    logging.getLogger('uvicorn.error').info(
                        '[캐릭터 시트] 구분선 영역과 인물 분석 차이 · 이미지 %s · 영역 %s개 · 인물 %s · %s',
                        comparison['imageIndex'], comparison['detectedRegionCount'],
                        comparison['identityCount'] if comparison['identityCount'] is not None else '단일 또는 미분리',
                        '분석된 인물 영역 유지' if comparison['identityCount'] is not None else '원본 이미지 유지')
            if on_attempt:
                on_attempt(record)
            empty_indices = {sheet['imageIndex'] for sheet in analysis['sheets'] if not sheet['members']}
            if empty_indices and attempt == 1:
                first_analysis = deepcopy(analysis)
                empty_indices_first = empty_indices
                feedback = (
                    '\nRECHECK all images with empty members, imageIndex=' + json.dumps(sorted(empty_indices))
                    + '. Count distinct faces and identities. Independently inspect entire rows AND columns, '
                    'including face portraits paired with headless front/back outfits and detail panels. '
                    'A row or column is one person; multiple views of the same person remain one identity. '
                    'Return empty members only when the image contains one person or no separable panels. '
                    'Return the complete sheets list for all inputs.'
                )
                continue
            if attempt == 2 and 'first_analysis' in locals():
                # Only reconsider sheets initially classified as single. Preserve
                # confirmed multi-person panels from the first independent pass.
                revised = {sheet['imageIndex']: sheet for sheet in analysis['sheets']}
                merged = {'sheets': [revised[sheet['imageIndex']] if sheet['imageIndex'] in empty_indices_first
                                     else sheet for sheet in first_analysis['sheets']]}
                parts = character_asset_parts(assets, merged)
            return parts

    async def select_key_scenes(
        self, source, directory, *, limit, brief="", scene_manifest=None, on_sampled=None
    ):
        return await select_key_scenes(
            self, source, directory, limit=limit, brief=brief,
            scene_manifest=scene_manifest, on_sampled=on_sampled,
            sample_frames=sample_frames, scene_candidates=scene_candidates)

    async def _prepare_guide_mapping(self, *, assets, directory, frames, timeline, bundle,
            scene_manifest, signature, brief, mapping_request, user_request, job_id,
            binding_store, binding_source, casting_scope, casting_order,
            appearance_contract, execution_contract, save, check_owner):
        original_assets = assets
        if 'inputAssetInventory' not in bundle:
            bundle['inputAssetInventory'] = build_asset_inventory(original_assets)
            save()
        if "assetParts" not in bundle and "mapping" not in bundle:
            def save_sheet_attempt(record):
                bundle.setdefault('assetPartAttempts', []).append(record)
                log_asset_event('sheet_analysis',job_id=bundle.get('jobId'),
                                attempt=record.get('attempt'),candidate=record.get('candidate'),
                                status=record.get('status'),aiCalls=record.get('aiCalls'),reason=record.get('reason'),
                                error=record.get('issue'),layoutComparison=record.get('layoutComparison'),
                                expectedImageIndices=record.get('expectedImageIndices'),
                                receivedImageIndices=record.get('receivedImageIndices'),
                                missingImageIndices=record.get('missingImageIndices'),recovery=record.get('recovery'))
                if record.get('recovery'):
                    bundle.setdefault('assetPartWarnings',[]).append(deepcopy(record['recovery']))
                save()

            bundle["assetParts"] = await self.detect_asset_parts(assets, on_attempt=save_sheet_attempt)
            save()
        if "assetParts" in bundle:
            assets = await asyncio.to_thread(
                prepare_asset_parts, assets, bundle["assetParts"], directory
            )
            log_asset_event('asset_parts',job_id=bundle.get('jobId'),originalAssetCount=len(original_assets),
                            mappingAssetCount=len(assets),assets=asset_rows(assets),
                            invalidSourceIndices=[p.get('sourceIndex') for p in bundle['assetParts']
                                if type(p.get('sourceIndex')) is not int or not 1<=p['sourceIndex']<=len(original_assets)])
            save()
        if "mapping" in bundle:
            try:
                validate_mapping(bundle["mapping"], assets, frames, scene_manifest, allow_ambiguous=True)
            except (GuideError, ValueError, TypeError, KeyError, AttributeError):
                bundle.pop("mapping")
                bundle["mappingStatus"] = "repairing"
                save()
        if "mapping" not in bundle:
            native = {"objects": (scene_manifest or {}).get("objects", []), "frames": []}
            for frame in frames:
                candidates = (scene_manifest or {}).get("frames", [])
                if candidates:
                    native["frames"].append(
                        min(candidates, key=lambda value: abs(value.get("time", 0) - frame["time"]))
                    )
            prompt = (
                "Map asset identities to the same entities across every layout frame. The first "
                + str(len(assets))
                + " images are ASSETS in listed order; the next "
                + str(len(frames))
                + " are SELECTED layouts to map. The final "
                + str(len(timeline))
                + " images are TIMELINE-ONLY context, not additional mapping samples. "
                "Assets supply identity, proportions and default styling. Separate character identity and styling into distinct sentences. Layouts supply position/camera/visibility. "
                "Use a separate entity for every labeled member panel of the same original sheet. "
                "Group separate references of the same person under one ID. Include every input asset once. "
                "Anchor assignments in a clear wide frame. If identical proxy models lack identity cues, assign the sheet "
                "members in panel order to distinct people in that anchor frame, then follow motion continuity or stable "
                "native object IDs through every frame. Keep IDs during occlusion and do not reassign by screen order "
                "after the camera moves. Confidence measures the consistency of the assignment, not the face resemblance "
                "of a stylized proxy to the asset. "
                "For background assets, map their intended final environment regions using the brief and asset "
                "roles. Multiple background references can describe complementary regions of one environment. "
                "A plain proxy sea or terrain need not resemble the final background texture. "
                "For each entity provide one sample per selected layout index ONLY; do not create mapping samples for timeline-only images. bbox=[left,top,right,bottom] normalized 0..1; hidden entities have visible=false and bbox=[0,0,0,0]. "
                "Only assign sourceObjectIds present in native metadata; leave empty for uploaded MP4. Do not invent 3D positions. "
                "Give low confidence for unresolved visible identities; an offscreen asset need not be matched to a visible proxy. Camera summary must state viewpoint/framing, travel direction and end framing, not mannequin poses. "
                "Input data: "
                + json.dumps(
                    {
                        "brief": brief,
                        "assets": [
                            {
                                "index": i + 1,
                                "role": asset["role"],
                                **{
                                    key: asset[key]
                                    for key in ("sourceIndex", "label", "bbox")
                                    if key in asset
                                },
                            }
                            for i, asset in enumerate(assets)
                        ],
                        "layouts": [
                            {
                                "index": frame["index"],
                                "time": frame["time"],
                                "imageNumber": len(assets) + i + 1,
                            }
                            for i, frame in enumerate(frames)
                        ],
                        "timelineOnly": [
                            {
                                "time": frame["time"],
                                "imageNumber": len(assets) + len(frames) + i + 1,
                            }
                            for i, frame in enumerate(timeline)
                        ],
                        "native": native,
                    },
                    ensure_ascii=False,
                )
            )
            if len(frames) >= 4:
                raise GuideError('에셋 매핑 프레임이 분석 이미지 4장 한도를 초과합니다. 가이드 수를 줄여 주세요.')
            analysis_sheets, sheet_refs = await asyncio.to_thread(
                create_analysis_sheets, assets, directory / 'mapping-analysis', max_sheets=4-len(frames))
            logging.getLogger('uvicorn.error').info(
                '[작업 %s] [에셋] 분석 시트 준비 · 원본 %d개 유지 · 시트 %d장',
                job_id, len(assets), len(analysis_sheets))
            logging.getLogger('uvicorn.error').debug(
                '[asset-mapping] 분석 시트 크기 · %s',
                json.dumps([r['renderedSize'] for r in sheet_refs]))
            bundle['analysisSheetReferences'] = sheet_refs
            save()
            await self.repair_mapping(
                bundle, prompt,
                [Path(asset["path"]) for asset in assets]
                + [frame["path"] for frame in frames]
                + [frame["path"] for frame in timeline],
                assets, frames, scene_manifest, save, check_owner,
                mapping_request=brief if mapping_request is None else mapping_request,
                analysis_sheets=analysis_sheets, sheet_refs=sheet_refs,
                binding_store=binding_store,
                binding_scope=make_binding_scope(binding_source or signature['source'], scene_manifest) if scene_manifest else None,
            )
        if casting_scope and appearance_contract:
            from ..assets.asset_object_bindings import apply_automatic_casting
            from ..previs.previs_reference import derive_execution_object_links
            cast_links = derive_execution_object_links(
                [s['id'] for s in appearance_contract.get('subjects', [])], scene_manifest) if scene_manifest else {}
            bundle['mapping'], bundle['automaticCasting'] = apply_automatic_casting(
                bundle['mapping'], assets, appearance_contract, store=binding_store, scope=casting_scope,
                role_order=casting_order, object_links=cast_links,
                confirmed_bindings=bundle.get('assetObjectBindings', []),
                request=brief if user_request is None else user_request)
            save()
            logging.getLogger('uvicorn.error').info('[asset-casting] 작업 %s · 배역 연결 %d건 · 미확정 %d건', job_id,
                sum(r['status'] == 'linked' for r in bundle['automaticCasting']),
                sum(r['status'] != 'linked' for r in bundle['automaticCasting']))
        if execution_contract:
            from ..assets.asset_object_bindings import apply_execution_geometry
            bundle['mapping'],bundle['executionLinkStatus']=apply_execution_geometry(
                bundle['mapping'],execution_contract,frames,assets=assets,
                request=brief if user_request is None else user_request)
            invalidate_visibility_guides(bundle,bundle['executionLinkStatus'])
            save()
        # Normalize cached and newly returned mappings on the delivery copy.
        # Original AI candidates remain in mappingAttempts/rawCandidate.
        bundle['mapping'] = attach_environment_references(bundle['mapping'], assets, reference_request=brief if user_request is None else user_request)
        validate_mapping(bundle["mapping"], assets, frames, scene_manifest,
                         allow_ambiguous=bool(bundle.get("mappingWarnings")))
        bundle['assetMappingInventory'] = assess_asset_inventory(
            build_asset_inventory(assets), bundle['mapping'], frames, scene_manifest)
        unresolved = refresh_mapping_quality(bundle)
        if unresolved:
            save()
            logging.getLogger('uvicorn.error').warning('[asset-mapping] 연결·공간 분석 조건 미달 · 경고 기록 후 계속 진행 · %s',
                                                       json.dumps(unresolved, ensure_ascii=False))
        save()
        return assets

    async def build(
        self,
        source,
        assets,
        directory,
        *,
        count=3,
        brief="",
        input_format="references",
        scene_manifest=None,
        progress=None,
        check_owner=None,
        selection="uniform",
        scenario_frames=None,
        opening_state="",
        mapping_request=None,
        user_request=None,
        job_id=None,
        binding_store=None,
        binding_source=None,
        appearance_contract=None,
        appearance_repairs=None,
        casting_scope=None,
        casting_order=None,
        execution_contract=None,
        reuse_lookup=None,
        authored_entrances=None,
        validate_cast=None,
    ):
        generation_limit = ENDPOINT_GENERATION_ATTEMPTS if input_format in ("first_frame", "first_last") else GUIDE_GENERATION_ATTEMPTS
        directory = Path(directory)
        directory.mkdir(parents=True, exist_ok=True)
        if directory.is_symlink():
            raise GuideError("공간 가이드 저장 경로가 올바르지 않습니다.")
        if not assets:
            raise GuideError("공간 가이드를 만들 캐릭터·배경 에셋을 등록하세요.")
        bundle, signature, manifest_path = await prepare_guide_bundle(
            self, source=source, assets=assets, directory=directory, brief=brief,
            input_format=input_format, count=count, scene_manifest=scene_manifest,
            selection=selection, scenario_frames=scenario_frames, opening_state=opening_state,
            mapping_request=mapping_request, user_request=user_request, job_id=job_id,
            appearance_contract=appearance_contract, appearance_repairs=appearance_repairs,
            casting_scope=casting_scope, casting_order=casting_order,
            execution_contract=execution_contract, reuse_lookup=reuse_lookup,
            implementation_digest=guide_implementation_digest(), guide_version=GUIDE_VERSION,
            asset_authority_rules=GUIDE_ASSET_AUTHORITY_RULES, activity_space_rules=ACTIVITY_SPACE_RULES,
            single_character_rule=SINGLE_CHARACTER_RULE, reuse_guide_bundle=reuse_guide_bundle,
            authored_entrances=authored_entrances)

        def save():
            save_guide_bundle(bundle, manifest_path, progress, replace=replace_guide_manifest)

        frames, timeline = await prepare_guide_frames(
            self, source=source, directory=directory, count=count, input_format=input_format,
            scenario_frames=scenario_frames, selection=selection, brief=brief,
            scene_manifest=scene_manifest, bundle=bundle, save=save, sample_frames=sample_frames)
        save()  # Retain/register sampled files even if subsequent mapping fails.
        original_assets = assets
        assets = await self._prepare_guide_mapping(
            assets=assets, directory=directory, frames=frames, timeline=timeline, bundle=bundle,
            scene_manifest=scene_manifest, signature=signature, brief=brief,
            mapping_request=mapping_request, user_request=user_request, job_id=job_id,
            binding_store=binding_store, binding_source=binding_source, casting_scope=casting_scope,
            casting_order=casting_order, appearance_contract=appearance_contract,
            execution_contract=execution_contract, save=save, check_owner=check_owner)
        if validate_cast is not None:
            validate_cast(bundle)
        from ..assets.character_direction import (resolve_scene_appearance, recover_authored_appearance,
                                          guide_appearance_at, match_wardrobe_references,
                                          unassigned_wardrobe_indices)
        from ..previs.previs_reference import derive_execution_object_links
        from ..scene.scene_intent import authored_entrance_cards, source_scene_sections
        design = appearance_contract or {}
        subject_ids = {s['id'] for s in design.get('subjects', [])}
        appearance_links = derive_execution_object_links(
            sorted(subject_ids), scene_manifest) if scene_manifest else {}
        asset_objects = set()
        for entity in bundle['mapping']['entities']:
            if entity.get('appearanceAuthority') != 'registered_asset':
                continue
            roots = set(entity.get('executionObjectIds') or
                        [appearance_links.get(ident, ident) for ident in entity.get('sourceObjectIds', [])])
            if not roots and entity['id'] in subject_ids:
                roots.add(entity['id'])
            if len(roots) == 1:
                asset_objects.update(roots)
        appearance_design,appearance_recovery = recover_authored_appearance(
            design, brief if user_request is None else user_request,
            change_sources=(mapping_request,), asset_objects=asset_objects)
        bundle['appearanceRecovery']=appearance_recovery
        appearance_scenes = appearance_design.get('scenes', [])
        requested_timeline = (resolve_scene_appearance(appearance_design, [], appearance_scenes[-1]['end'])
                              if appearance_scenes else {'states': [], 'scenes': []})
        mapped_objects = [{'assetId': assets[index-1]['id']}
                          for entity in bundle['mapping']['entities']
                          if entity.get('sourceObjectIds') or entity.get('executionObjectIds')
                          for index in entity['assetIndices'] if assets[index-1]['role'] == 'object']
        wardrobe_links = match_wardrobe_references(requested_timeline, assets,
            subjects=appearance_design.get('subjects', []), bindings=[*mapped_objects,
                *((execution_contract or {}).get('assetBindings') or []), *bundle.get('assetObjectBindings', [])],
            appearance_recovery=appearance_recovery, previs_samples=(execution_contract or {}).get('samples', ()),
            job_id=job_id)
        from ..assets.character_direction import apply_bound_wardrobe_defaults
        appearance_design, wardrobe_defaults = apply_bound_wardrobe_defaults(
            appearance_design, requested_timeline, wardrobe_links, latest=user_request or brief,
            original=mapping_request, assets=assets)
        if wardrobe_defaults:
            requested_timeline = resolve_scene_appearance(appearance_design, [], appearance_scenes[-1]['end'])
        bundle['wardrobeBindings'] = [{'assetIndex': index, 'assetId': assets[index-1]['id'],
                                      'objectId': wearer, 'purpose': 'wear'}
                                     for index, wearers in wardrobe_links.items() for wearer in wearers]
        omitted_wardrobe = unassigned_wardrobe_indices(assets, wardrobe_links, bindings=[
            *((execution_contract or {}).get('assetBindings') or []), *bundle.get('assetObjectBindings', [])])
        source_request = user_request or brief
        entrance_cards = authored_entrances
        if entrance_cards is None:
            request_sections = source_scene_sections(source_request)
            source_sections = request_sections or source_scene_sections(brief)
            entrance_cards = authored_entrance_cards([section['text'] for section in source_sections],
                design.get('subjects', ()), latest=source_request if not request_sections and source_request != brief else '')
        bundle['authoredEntranceCards'] = entrance_cards
        bundle['omittedWardrobeAssetIndices'] = sorted(omitted_wardrobe)
        from ..assets.character_profiles import guide_profile_mapping
        appearance_mapping = guide_profile_mapping(bundle['mapping'], bundle['assetParts'], original_assets)

        def requested_appearance(frame):
            return guide_appearance_at(frame, timeline=requested_timeline,
                mapping=appearance_mapping, object_links=appearance_links, design=appearance_design)

        await generate_guide_frames(
            self, frames=frames, bundle=bundle, directory=directory, assets=assets,
            original_assets=original_assets, generation_limit=generation_limit,
            requested_appearance=requested_appearance, appearance_repairs=appearance_repairs,
            execution_contract=execution_contract, opening_state=opening_state, brief=brief,
            user_request=user_request, save=save, check_owner=check_owner,
            image_data_url=image_data_url, create_analysis_sheets=create_analysis_sheets,
            verify_guide_response=verify_guide_response,
            guide_measurement_format_only=guide_measurement_format_only,
            entrance_cards=entrance_cards, omitted_wardrobe=omitted_wardrobe)
        bundle["status"] = (
            "ready"
            if all(guide["status"] == "verified" for guide in bundle["guides"])
            else "partial"
        )
        save()
        return bundle
