"""Guide image requests and bounded generation/verification lifecycle."""
import asyncio
import base64
from copy import deepcopy
import hashlib
from io import BytesIO
import json
import logging
import re
import time
from pathlib import Path
import httpx
from PIL import Image
from ai_video.image_settings import IMAGE_MODEL, IMAGE_QUALITY
from ..video.errors import GuideError
from ..policy.prompt_filter import MODEL_INPUT_GUARD, attach_presentation_rules
from ..assets.character_asset_policy import SINGLE_CHARACTER_RULE
from ..video.policy import ASSET_AUTHORITY_RULES, BACKGROUND_ASSET_STAGING_RULE, BACKGROUND_REFERENCE_RULES
from ..previs.previs_reference import scene_brief_for_frame
from .spatial_guide_verification import geometry_warning_summary, guide_verification_diagnostic

GUIDE_ASSET_AUTHORITY_RULES = ASSET_AUTHORITY_RULES.replace(
    BACKGROUND_REFERENCE_RULES,
    'Use the matching prop references for their type, appearance and materials. '
    'Use environmentMood only for atmosphere, palette, lighting and general style. '
    'Generate a fresh background around the characters and their planned movement. Use the scene brief '
    'and layout image to determine the camera view, usable space, surfaces and clearances needed for the action. '
    'Keep the background connected across views and integrate the characters with consistent perspective, '
    'contact and lighting. Never reproduce the background reference composition.',
)

ACTIVITY_SPACE_RULES = (
    'ACTIVITY SPACE: Evaluate whether the depicted surface and usable clearance support each subject\'s '
    'current posture, action and intended route, not merely whether feet touch a surface. '
    'Use activityContext and this instant\'s scene brief; do not execute later events or expose offscreen actors. '
    'Projection is not visibility proof. Do not invent a safe region or claim physical suitability from an '
    'unmeasured background photo. Extend unspecified areas to fit the activity while retaining '
    'the layout and scene brief, actor staging and named supports. Honor explicit unusual staging. '
    'Report unresolved conflicts with fixed environmental features or explicit spatial constraints. '
    'During verification, a visible activity-space contradiction fails sceneStatePreserved and must appear '
    'in issues with subject, observed surface, conflicting action and a concrete correction. '
    'If the region cannot be judged, record that uncertainty in issues; do not certify it as suitable. '
)


def guide_activity_context(contract, time):
    """Project existing execution facts, without inferring geometry from asset labels."""
    execution = (contract or {}).get('execution', {})
    samples = (contract or {}).get('samples', [])
    sample = min(samples, key=lambda row: abs(row['time'] - time)) if samples else None
    if sample and abs(sample['time'] - time) > .125:
        sample = None
    measured = {row['id']: row for row in (sample or {}).get('subjects', [])}
    tracks = execution.get('tracks', [])
    end = (contract or {}).get('duration')
    actors = []
    for subject in execution.get('subjects', []):
        ident = subject['id']
        active = [row for row in tracks if row.get('subject') == ident
                  and row['start'] <= time and (time < row['end'] or time == row['end'] == end)]
        observation = measured.get(ident, {})
        presence = [observation.get(key) for key in ('rendered', 'inFront', 'intersectsFrame')]
        actors.append({'id': ident, 'kind': subject.get('kind'),
            'actions': list(dict.fromkeys(row['action'] for row in active)),
            'targets': list(dict.fromkeys(row['target'] for row in active if row.get('target'))),
            'posture': observation.get('state', {}).get('posture') or
                       (subject.get('initialState') or {}).get('posture'),
            'projectedInFrame': (False if any(value is False for value in presence) else
                                 True if all(value is True for value in presence) else None)})
    return {'time': time, 'measurementStatus': 'sampled_execution' if sample else 'unverified',
            'actors': actors,
            'supports': [dict(row) for row in execution.get('spatialContext', {}).get('relations', [])
                         if row.get('kind') == 'supported_by']}


def guide_snapshot_context(contract, time):
    """Deliver one still's state, never the full execution/measurement history."""
    if not contract or not contract.get('execution'):
        return None
    execution = contract['execution']
    samples = contract.get('samples', [])
    sample = min(samples, key=lambda row: abs(row['time'] - time)) if samples else None
    if sample and abs(sample['time'] - time) > .125:
        sample = None
    measured = {row['id']: row for row in (sample or {}).get('subjects', [])}
    scene = next((row for row in execution.get('scenes', [])
                  if row['start'] <= time < row['end'] or time == row['end'] == contract.get('duration')), {})
    camera = {key: deepcopy(value) for key, value in scene.get('camera', {}).items()
              if key in ('focus', 'framing', 'directionPolicy', 'azimuth', 'elevation')}
    camera.update({key: deepcopy(value) for key, value in (sample or {}).get('camera', {}).items()
                   if key in ('position', 'rotation', 'lens', 'directionPolicy')})
    subjects = []
    for subject in execution.get('subjects', []):
        ident = subject['id']
        observation = measured.get(ident, {})
        row = {key: deepcopy(subject[key]) for key in ('id', 'kind', 'label') if key in subject}
        for key in ('bbox', 'worldPosition', 'worldYaw', 'headWorldYaw', 'faceAngle',
                    'rendered', 'inFront', 'intersectsFrame', 'ownership'):
            if key in observation:
                row[key] = deepcopy(observation[key])
        state = observation.get('state', {})
        row['state'] = {key: deepcopy(value) for key, value in state.items()
                        if key in ('action', 'phase', 'posture', 'target', 'headYaw', 'gazeTarget')}
        if not observation and time == 0:
            row['worldPosition'] = deepcopy(subject.get('position'))
            row['worldYaw'] = subject.get('yaw')
            row['state'] = {key: deepcopy(value) for key, value in subject.get('initialState', {}).items()
                            if key in ('posture', 'facingTarget', 'gazeTarget')}
        subjects.append(row)
    return {'time': time, 'measurementStatus': 'sampled_execution' if sample else 'unverified',
            'background': deepcopy(execution.get('background', {})),
            **({'settingContext': deepcopy(execution['flow']['initialContext'])}
               if time == 0 and execution.get('flow', {}).get('initialContext') else {}),
            'subjects': subjects,
            'camera': camera, 'supports': [deepcopy(row) for row in execution.get('spatialContext', {}).get('relations', [])
                                         if row.get('kind') == 'supported_by']}


class GuideImageRequestError(GuideError):
    def __init__(self, status_code):
        self.provider_status = status_code
        super().__init__(f"공간 가이드 이미지 생성 실패 (HTTP {status_code}).")


class OpenAIGuideImageEditor:
    def __init__(self, api_key, *, transport=None, presentation_rules="",
                 usage_stage="spatial_guide_image"):
        self.api_key = api_key
        self.transport = transport
        self.presentation_rules = presentation_rules
        self.usage_stage = usage_stage

    async def __call__(self, body):
        if not self.api_key:
            raise GuideError("공간 가이드 이미지 생성에 OPENAI_API_KEY가 필요합니다.")
        prompt = body.get("prompt", "")
        if not prompt.startswith(MODEL_INPUT_GUARD):
            body = {**body, "prompt": MODEL_INPUT_GUARD + "\n\n" + prompt}
        body = {**body, "prompt": attach_presentation_rules(body["prompt"], self.presentation_rules)}
        from ..usage.ai_usage import model_attempt_meter
        from ..usage.stage_usage import STAGE_USAGE_SINK

        meter = model_attempt_meter('images/edits', {}, STAGE_USAGE_SINK.get(),
                                    stage_label=self.usage_stage, modality='image')
        started = time.monotonic()

        def record(response, error=None):
            if meter is not None:
                meter('openai', IMAGE_MODEL, response, error, round((time.monotonic() - started) * 1000))

        try:
            async with httpx.AsyncClient(
                timeout=httpx.Timeout(240, connect=15),
                transport=self.transport,
                trust_env=False,
                follow_redirects=False,
            ) as http:
                response = await http.post(
                    "https://api.openai.com/v1/images/edits",
                    headers={"Authorization": "Bearer " + self.api_key},
                    json={**body, "model": IMAGE_MODEL, "quality": IMAGE_QUALITY},
                )
        except (httpx.TransportError, asyncio.CancelledError) as error:
            record(None, type(error).__name__)
            raise
        if not response.is_success:
            try:
                rejected = response.json()
            except ValueError:
                rejected = None
            error = rejected.get('error') if isinstance(rejected, dict) else None
            code = error.get('code') or error.get('type') if isinstance(error, dict) else None
            code = code if isinstance(code, str) and re.fullmatch(r'[A-Za-z0-9_.-]{1,50}', code) else None
            record(response, code or f"http_{response.status_code}")
            if response.status_code == 429:
                logging.getLogger('uvicorn.error').warning(
                    '[공간 가이드 이미지] OpenAI HTTP 429 · code=%s · request=%s',
                    code or 'unknown', response.headers.get('x-request-id', '-'),
                )
            raise GuideImageRequestError(response.status_code)
        try:
            content = base64.b64decode(response.json()["data"][0]["b64_json"], validate=True)
            if not 0 < len(content) <= 20 * 1024 * 1024:
                raise ValueError("image too large")
            with Image.open(BytesIO(content)) as image:
                image.verify()
        except (ValueError, KeyError, IndexError, TypeError, OSError):
            record(response, 'invalid_image_response')
            raise GuideError("공간 가이드 이미지 결과를 확인할 수 없습니다.") from None
        record(response)
        return content


def guide_mapping_for_frame(mapping, requested_appearance, wardrobe_links=None, *,
                            hidden_objects=(), omitted_assets=(), frame_index=None):
    """Project resolved attributes for delivery; preserve original asset analysis."""
    result = deepcopy(mapping)
    attached = set(omitted_assets)
    for index, wearers in (wardrobe_links or {}).items():
        for wearer in wearers:
            targets = [entity for entity in result['entities']
                       if requested_appearance.get(entity['id'], {}).get('objectId') == wearer
                       and requested_appearance[entity['id']]['attributes'].get('clothing')]
            if len(targets) == 1:
                targets[0].setdefault('wardrobeAssetIndices', []).append(index)
                attached.add(index)
    if attached:
        for entity in result['entities']:
            entity['assetIndices'] = [index for index in entity['assetIndices'] if index not in attached]
        result['entities'] = [entity for entity in result['entities'] if entity['assetIndices']]
    for entity in result['entities']:
        resolved = requested_appearance.get(entity['id'])
        roots = entity.get('executionObjectIds') or entity.get('sourceObjectIds') or ()
        ident = resolved['objectId'] if resolved else roots[0] if len(roots) == 1 else None
        if ident in hidden_objects:
            entity['frames'] = [{**sample, 'visible': False, 'bbox': [0, 0, 0, 0]}
                                if sample['index'] == frame_index else sample for sample in entity['frames']]
            entity['label'] = ident
        if resolved:
            # requestedAppearance carries the complete resolved state once. Do not
            # repeat either the old description or its replacement in mapping.
            entity.pop('appearance', None)
            # A source label may itself contain the replaced wardrobe or age.
            entity['label'] = resolved['objectId']
    return result


def guide_scene_context(scene_brief, user_request, mapping, requested_appearance):
    """One frame-local authority for edits, checks and bounded corrections.

    Keep literal story/location/action context, but do not send the same prose a
    second time as an independent appearance request after casting an asset.
    Role IDs remain stable handles, even when their words suggest another look.
    """
    assignments = []
    for entity in mapping['entities']:
        resolved = requested_appearance.get(entity['id'], {})
        roots = entity.get('executionObjectIds', [])
        if (entity.get('appearanceAuthority') == 'registered_asset' and len(roots) == 1
                and resolved.get('objectId') == roots[0] and resolved.get('attributes')):
            assignments.append((roots[0], entity['id']))
    # Conflicting links cannot create a fabricated appearance authority.
    authority = {obj: asset for obj, asset in assignments
                 if sum(other == obj for other, _ in assignments) == 1}
    if not authority:
        return {'sceneBrief': scene_brief, 'userAppearanceRequest': user_request}
    if isinstance(scene_brief, dict) and 'subjects' in scene_brief:
        scene_brief = {**scene_brief, 'subjects': [
            {key: value for key, value in subject.items() if key != 'label'}
            if subject.get('id') in authority else subject
            for subject in scene_brief['subjects']
        ]}
    return {'sceneBrief': {
        'storyContext': scene_brief,
        'appearanceAuthority': authority,
        'scope': 'Story supplies actions, location, props and camera. For the listed object IDs, '
                 'use the assigned asset for face, apparent age, gender and other physical traits. '
                 'Role IDs, labels and story descriptions cannot override asset age or gender. '
                 'Apply resolved styling in requestedAppearance, including profile clothing defaults. '
                 'Use linked character images for identity and any features unspecified by requestedAppearance.'},
        'userAppearanceRequest': {'scope': 'unassigned_roles_only',
                                  'source': 'sceneBrief.storyContext'}}


async def generate_guide_frames(self, *, frames, bundle, directory, assets, original_assets,
        generation_limit, requested_appearance, appearance_repairs, execution_contract,
        opening_state, brief, user_request, save, check_owner, image_data_url,
        create_analysis_sheets, verify_guide_response, guide_measurement_format_only,
        entrance_cards=None, omitted_wardrobe=()):
    environment_mood = list(dict.fromkeys(
        ref['appearance'] for ref in bundle['mapping'].get('environmentReferences', ())
        if isinstance(ref.get('appearance'), str) and ref['appearance'].strip()
    ))
    background_indices = {
        index for index, asset in enumerate(assets, 1) if asset.get('role') in ('background', 'environment')
    }
    background_paths = [asset['path'] for index, asset in enumerate(assets, 1) if index in background_indices]
    authority_rules = GUIDE_ASSET_AUTHORITY_RULES
    if background_paths:
        authority_rules = ASSET_AUTHORITY_RULES.replace(
            BACKGROUND_REFERENCE_RULES,
            'Use matching prop references for type, appearance and materials. ' + BACKGROUND_ASSET_STAGING_RULE,
        )
    for frame in frames:
        index = frame["index"]
        entry = next((item for item in bundle["guides"] if item["index"] == index), None)
        if entry is None:
            entry = {
                key: frame[key]
                for key in ("index", "frame", "time", "width", "height", "reasons", "label", "scenarioSceneIndex")
                if key in frame
            }
            entry.update(name=f"spatial-{index}.png", status="pending")
            bundle["guides"].append(entry)
        target = directory / entry["name"]
        expected_appearance = requested_appearance(frame)
        wardrobe_links = {}
        from ..assets.character_direction import _wardrobe_asset_names, _wardrobe_name_matches
        clothing = {row['objectId']: row['attributes'].get('clothing')
                    for row in expected_appearance.values()}
        inactive_wardrobe = set()
        for row in bundle.get('wardrobeBindings', []):
            asset_index, wearer = row['assetIndex'], row['objectId']
            inactive_wardrobe.add(asset_index)
            if any(_wardrobe_name_matches(title, clothing.get(wearer))
                   for title, _ in _wardrobe_asset_names(assets[asset_index - 1])):
                wardrobe_links.setdefault(asset_index, []).append(wearer)
        scenes = ((execution_contract or {}).get('execution') or {}).get('scenes', ())
        scene = next((shot for shot in scenes if shot['start'] <= frame['time'] < shot['end']), {})
        card = scene.get('sourceCard', frame.get('scenarioSceneIndex', 0 if frame['time'] == 0 else None))
        hidden_objects = {ident for ident, entrance in (entrance_cards or {}).items()
                          if isinstance(card, int) and card < entrance}
        frame_mapping = guide_mapping_for_frame(bundle["mapping"], expected_appearance, wardrobe_links,
            hidden_objects=hidden_objects, omitted_assets=set(omitted_wardrobe) | (inactive_wardrobe - wardrobe_links.keys()),
            frame_index=index)
        frame_mapping.pop('environmentReferences', None)
        visible_appearance = {key: row for key, row in expected_appearance.items()
                              if row['objectId'] not in hidden_objects}
        snapshot = guide_snapshot_context(execution_contract, frame['time'])
        if hidden_objects:
            entry['authoredOffscreenObjects'] = sorted(hidden_objects)
            if snapshot is not None:
                snapshot['subjects'] = [row for row in snapshot['subjects'] if row['id'] not in hidden_objects]
                snapshot['authoredOffscreenObjects'] = sorted(hidden_objects)
        scene_context = guide_scene_context(
            snapshot if snapshot is not None else scene_brief_for_frame(index, opening_state, brief),
            '' if snapshot is not None else brief if user_request is None else user_request,
            frame_mapping, visible_appearance)
        if snapshot is not None:
            delivered_snapshot = scene_context['sceneBrief'].get('storyContext', snapshot)
            entry['snapshotDelivery'] = {'version': 'instant-state-v1', 'time': frame['time'],
                'characters': len(json.dumps(delivered_snapshot, ensure_ascii=False)),
                'excluded': ['future_actions', 'dialogue', 'mesh_bounds', 'joint_samples', 'duplicate_initial_state']}
        authority = scene_context['sceneBrief']
        if isinstance(authority, dict) and 'appearanceAuthority' in authority:
            entry['appearanceAuthority'] = deepcopy(authority['appearanceAuthority'])
        else:
            entry.pop('appearanceAuthority', None)
        allowed = {(row['objectId'], key, value) for row in visible_appearance.values()
                   for key, value in row['attributes'].items() if isinstance(value, str)}
        corrections = [deepcopy(row) for row in (appearance_repairs or []) if isinstance(row, dict)
                       and type(row.get('index')) is int and row['index'] == index
                       and isinstance(row.get('observed'), str) and row['observed'].strip()
                       and all(isinstance(row.get(k), str) for k in ('objectId', 'attribute', 'expected'))
                       and (row['objectId'], row['attribute'], row['expected']) in allowed]
        if corrections:
            repair_key = hashlib.sha256(json.dumps(corrections, sort_keys=True).encode()).hexdigest()
            if entry.get('appearanceRepairRequest') != repair_key and entry.get('status') != 'requesting':
                if entry.get('generationAttempts', generation_limit) >= generation_limit:
                    entry['inputAppearanceRepairStatus'] = 'budget_exhausted'
                else:
                    entry.setdefault('appearanceRepairHistory', []).append({
                        'request': repair_key, 'beforeSha256': entry.get('sha256'),
                        'beforeVerification': deepcopy(entry.get('verification')),
                        'attemptsBefore': entry.get('generationAttempts', 0), 'corrections': corrections})
                    entry.update(status='invalid', appearanceRepairRequest=repair_key,
                                 inputAppearanceCorrections=corrections, inputAppearanceRepairStatus='pending')
                save()
        previous = next((item for item in bundle["guides"]
                         if item["index"] == index - 1 and item.get("status") in ("verified", "unverified", "invalid", "excluded")
                         and item.get("sha256")), None)
        previous_path = directory / previous["name"] if previous else None
        if previous_path is not None and (
            not previous_path.is_file()
            or hashlib.sha256(previous_path.read_bytes()).hexdigest() != previous.get("sha256")
        ):
            raise GuideError("직전 씬의 공간 가이드 이미지가 변경되거나 누락되었습니다.")
        while entry["status"] not in ("excluded", "unknown", "requesting"):
            if (
                entry["status"] == "invalid"
                and entry.get("generationAttempts", 1) >= generation_limit
            ):
                entry["status"] = "excluded"
                save()
                break
            if entry["status"] in ("verified","unverified") and (
                not target.is_file()
                or hashlib.sha256(target.read_bytes()).hexdigest() != entry.get("sha256")
            ):
                raise GuideError("저장된 공간 가이드 이미지가 변경되거나 누락되었습니다.")
            if entry['status']=='unverified' and guide_measurement_format_only(entry.get('verification')):
                entry['imageRepairDecision']={'action':'reuse_image','reason':'measurement_format_only'}
                save()
            elif entry['status']=='unverified' and entry.get('generationAttempts',0)<generation_limit:
                entry['status']='invalid'  # Existing bounded image repair, never silent approval.
            if entry["status"] not in ("generated", "verified", "unverified"):
                if check_owner:
                    check_owner()
                entry["generationAttempts"] = entry.get("generationAttempts", 0) + 1
                entry["status"] = "requesting"
                save()
                width, height = frame["width"], frame["height"]
                if not 1 / 3 <= width / height <= 3:
                    raise GuideError("공간 가이드 이미지 비율은 1:3~3:1이어야 합니다.")
                scale = 1536 / max(width, height)
                size = (
                    max(16, round(width * scale / 16) * 16),
                    max(16, round(height * scale / 16) * 16),
                )
                entities = []
                visible_indices = set(background_indices)
                hidden = []
                for entity in frame_mapping["entities"]:
                    sample = next(
                        sample for sample in entity["frames"] if sample["index"] == index
                    )
                    if not sample["visible"]:
                        hidden.append(entity["label"])
                        continue
                    visible_indices.update(entity["assetIndices"])
                    visible_indices.update(entity.get('wardrobeAssetIndices', ()))
                    entities.append(
                        {
                            **{
                                key: entity[key]
                                for key in ("id", "label", "assetIndices")
                            },
                            "bbox": sample["bbox"],
                            'wardrobeAssetIndices': entity.get('wardrobeAssetIndices', ()),
                        }
                    )
                visible_assets = [
                    (i, asset) for i, asset in enumerate(assets, 1) if i in visible_indices
                ]
                asset_limit = 13 if previous_path else 14
                if len(visible_assets) > asset_limit:
                    # Reserve layout, preceding scene, and rejected candidate on repair.
                    parent_indices = sorted(
                        {asset["sourceIndex"] for _, asset in visible_assets}
                    )
                    visible_assets = [
                        (number, original_assets[number - 1]) for number in parent_indices
                    ]
                    if len(visible_assets) > asset_limit:
                        raise GuideError("공간 가이드의 에셋 수가 이미지 참조 한도를 초과합니다.")
                    edit_indices = {
                        index: parent_indices.index(assets[index - 1]["sourceIndex"]) + 2
                        for index in visible_indices
                    }
                    for entity in entities:
                        entity["sheetPanels"] = [
                            {
                                "image": edit_indices[index],
                                "label": assets[index - 1]["label"],
                                "bbox": assets[index - 1]["bbox"],
                            }
                            for index in entity["assetIndices"]
                            if "bbox" in assets[index - 1]
                        ]
                else:
                    edit_indices = {
                        original: position + 2
                        for position, (original, _) in enumerate(visible_assets)
                    }
                for entity in entities:
                    wardrobe = entity.pop('wardrobeAssetIndices')
                    entity['assetReferences'] = [
                        {'image': image_number, 'role': role}
                        for image_number, role in sorted({
                            (edit_indices[value], assets[value - 1]['role'])
                            for value in entity['assetIndices']
                        })
                    ]
                    entity['assetReferences'].extend({'image': edit_indices[value], 'role': 'wardrobe'} for value in wardrobe)
                    entity["editImageNumbers"] = sorted(
                        {edit_indices[value] for value in (*entity.pop("assetIndices"), *wardrobe)}
                    )
                appearance_request = scene_context['userAppearanceRequest']
                if (isinstance(appearance_request, str) and appearance_request
                        and appearance_request == scene_context['sceneBrief']
                        and len(json.dumps(appearance_request, ensure_ascii=False)) > len('{"source":"sceneBrief"}')):
                    appearance_request = {'source': 'sceneBrief'}
                prompt = (
                    (SINGLE_CHARACTER_RULE+' ' if self.character_layout=='single' else '') +
                    authority_rules + ' ' + ACTIVITY_SPACE_RULES +
                    ("Reframe the supplied background using Image 1 as a staging guide at this SINGLE instant. "
                     if background_paths else
                     "Edit Image 1 as an exact camera-layout reconstruction at this SINGLE instant. ") +
                    "Resolve input conflicts by these separate authorities, before considering scene descriptions: "
                    "Authored offscreen exclusions override projected visibility. Remove those actors from this frame "
                    "even if the rough layout contains a partial proxy or an earlier reference shows them. "
                    "1. APPEARANCE: Preserve each linked character's face from its assigned asset image. Apply the resolved styling attributes in requestedAppearance from this frame; use the asset for other features. For a visible role without a character asset, create its appearance from requestedAppearance and sceneBrief. Keep its established look across guide frames. "
                    "Use the resolved requestedAppearance clothing even if the character image shows a different outfit. "
                    "Apply supplied assetReferences/editImageNumbers to their assigned visible entities. "
                    "A wardrobe reference shows the named person's clothing. Dress that person in it; never stage it as a separate object or copy clothing from the identity reference. "
                    "Image 1 supplies NO final character appearance. "
                    "Replace its neutral proxy bodies completely; do not retain proxy geometry with a texture applied. "
                    + ("2. LAYOUT GEOMETRY: Use backgroundReferenceImages for room geometry and furniture placement. "
                       "Image 1 supplies shot intent, facing, subjects and action phase. Its projected positions and "
                       "camera placement may shift for clearances and contacts in the supplied space. "
                       if background_paths else
                       "2. LAYOUT GEOMETRY: Image 1 alone is authoritative for camera viewpoint, framing, facing direction, subject centers, "
                       "approximate bounding-box scale, poses, supports, contact and occlusion. ") +
                    "Never copy the asset images' subject scale, position or pose. "
                    "Keep a coherent support surface, human scale, perspective "
                    "and contact lighting around the established actors. Preserve Image 1's front/side/back view. "
                    "3. SCENE STATE: Use sceneBrief for unassigned surroundings and action at this timestamp. "
                    "Do not execute later actions early. "
                    "Keep animals perched as shown and preserve the composition. "
                    "Maintain connected indoor/outdoor geography and persistent doorway, wall and prop structures across endpoints. "
                    + ("Use proxy boxes as a starting point for relative framing. Preserve the background asset’s "
                       "architecture, furniture positions and their spatial relationships while adapting the staging. "
                       if background_paths else
                       "The normalized bbox for each entity is a spatial constraint: retain its screen center and approximate extent with natural asset proportions. "
                       "Rebuild this instant's environment from sceneBrief, replacing neutral proxy backgrounds. ") +
                    "Only listed visible story entities may appear; environment dressing must not add foreground actors or interfere with their actions. "
                    "Excluded/offscreen story entities MUST remain absent, even when in the overall story. "
                    "No panels, labels, text annotations or reference sheets. "
                    "requestedAppearance supplies resolved attributes for each named object at this instant. "
                    + ("APPEARANCE CORRECTION: Fix only the listed observed mismatches while retaining the same person, camera, pose and spatial relations: "
                       + json.dumps(entry['inputAppearanceCorrections'], ensure_ascii=False) + " "
                       if entry.get('inputAppearanceCorrections') else "")
                    + "Snapshot constraints: "
                    + json.dumps(
                        {
                            "time": frame["time"],
                            **({} if snapshot is not None else {"activityContext": guide_activity_context(execution_contract, frame['time'])}),
                            "sceneBrief": scene_context["sceneBrief"],
                            "userAppearanceRequest": appearance_request,
                            "requestedAppearance": visible_appearance,
                            "visibleEntities": entities,
                            **({"backgroundReferenceImages": sorted({edit_indices[i] for i in background_indices})}
                               if background_paths else {}),
                            'environmentMood': environment_mood,
                            "excludedEntities": sorted(set(hidden) | hidden_objects),
                        },
                        ensure_ascii=False, separators=(',', ':'),
                    )
                )
                body = {
                    "images": [{"image_url": image_data_url(frame["path"])}]
                    + [
                        {"image_url": image_data_url(asset["path"])}
                        for original, asset in visible_assets
                    ],
                    "prompt": prompt,
                    "quality": IMAGE_QUALITY,
                    "size": f"{size[0]}x{size[1]}",
                    "output_format": "png",
                    "n": 1,
                    "background": "opaque",
                }
                if previous_path:
                    body["images"].append({"image_url": image_data_url(previous_path)})
                    body["prompt"] += (
                        f" Image {len(body['images'])} is the PREVIOUS SCENE continuity reference. "
                        "Inherit its environment, landmarks, materials, lighting, styling unchanged by this frame's requestedAppearance, "
                        "prop identity and physical state. Evolve character positions, facing, contacts and camera "
                        "naturally toward the CURRENT Image 1 layout and action phase; do not freeze or copy "
                        "the previous pose or reset the environment. Original assets remain authoritative for identity. "
                        "Allow explicit location changes, cuts and time jumps stated in the scene brief; "
                        "otherwise preserve the same connected space and persistent objects."
                    )
                    entry["continuityReference"] = {"index": previous["index"], "sha256": previous["sha256"]}
                if entry.get("verification"):
                    body["prompt"] += (
                        " REPAIR INSTRUCTIONS: Compare the original layout (Image 1) with the rejected last image. "
                        + ("Use the numbered background images to correct room and furniture placement. "
                           "Fit actors, props and camera into that space while preserving shot intent and contacts. "
                           if background_paths else
                           "Fix each verification issue using the original camera angle, depth order, relative sizes, "
                           "bounding boxes and occlusion. For an oblique lineup, keep its diagonal recession and "
                           "overlap where shown. Preserve the asset identity and keep the original layout as the target. ") +
                        "Verification issues: "
                        + json.dumps({'issues':entry["verification"]["issues"],
                                      'geometryReview':entry['verification'].get('geometryReview')}, ensure_ascii=False)
                        + ("" if background_paths else
                           " Resolve uncertain composition against Image 1: retain its crop and subject size, "
                           "and keep performers on their source support surface, never in front of it. "
                           "Camera motion must not be replaced with actor locomotion.")
                    )
                    body["images"].append({"image_url": image_data_url(target)})
                entry['inputBudget'] = {
                    'path': 'execution_snapshot' if snapshot is not None else 'scene_brief_fallback',
                    'promptCharacters': len(body['prompt']),
                    'sceneBriefCharacters': len(json.dumps(scene_context['sceneBrief'], ensure_ascii=False)),
                    'userAppearanceRequestCharacters': len(
                        json.dumps(appearance_request, ensure_ascii=False, separators=(',', ':'))
                    ),
                    'imageCount': len(body['images']),
                }
                try:
                    content = await self.image_editor(body)
                    with Image.open(BytesIO(content)) as image:
                        image.verify()
                except (httpx.HTTPError, GuideError, OSError, ValueError) as error:
                    entry.update(status="unknown", generationIssue=type(error).__name__)
                    entry.pop("generationHttpStatus", None)
                    if isinstance(error, GuideImageRequestError):
                        entry["generationHttpStatus"] = error.provider_status
                    save()
                    break
                if check_owner:
                    check_owner()
                temporary = target.with_suffix(".part")
                temporary.write_bytes(content)
                temporary.replace(target)
                with Image.open(target) as image:
                    entry.update(width=image.width, height=image.height)
                entry.update(status="generated", sha256=hashlib.sha256(content).hexdigest())
                entry.pop("generationIssue", None)
                entry.pop("generationHttpStatus", None)
                if entry.get("inputAppearanceCorrections"):
                    entry["inputAppearanceRepairStatus"] = "generated"
                save()
            if entry["status"] not in ("verified","unverified"):
                try:
                    verify_sheets, verify_refs = await asyncio.to_thread(
                        create_analysis_sheets, assets, directory / 'verification-analysis',
                        max_sheets=2-int(previous_path is not None), exclude_roles=('background', 'environment'))
                    verification, verification_attempts = await verify_guide_response(
                        self.analyze,
                        ACTIVITY_SPACE_RULES + authority_rules + " " +
                        "Verify the edited guide: first image=rough layout, next "
                        + str(len(verify_sheets))
                        + "=numbered asset contact sheets, then " + str(len(background_paths))
                        + " background asset images, then an optional previous-scene reference, final image=generated spatial guide. "
                        + ("Judge locationContinuityPreserved against the supplied background images. Compare visible "
                           "architecture, relative furniture placement and newly revealed areas. Judge camera composition "
                           "by shot intent and relative staging. Allow physically necessary reframing or repositioning "
                           "while preserving facing, cast count, action phase and required contacts. "
                           if background_paths else "")
                        +
                        "Contact sheet regions and source references: " + json.dumps(verify_refs, ensure_ascii=False) + ". "
                        "For roles listed in appearanceAuthority, use the assigned image to judge face, apparent age and gender. "
                        "An age or gender difference between the asset and the role is a casting choice: asset matches that differ from the role description are valid. "
                        "Do not fail assetIdentityPreserved or sceneStatePreserved for that casting difference. "
                        "Reject an actual wrong or swapped asset identity. Check resolved styling attributes in requestedAppearance at this timestamp and report observed style mismatches in sceneStatePreserved and issues. "
                        "For unbound roles and other entities, check their resolved requestedAppearance where supplied and use the scenario for the remaining attributes. "
                        "Check only entities expected visible in this frame; preserve hidden/offscreen state. Judge asset identity/proportions/materials, camera composition/positions, removal of proxy geometry, and intended cast count. "
                        "An authoredOffscreenObjects actor visible before their entrance is a sceneStatePreserved failure. "
                        "Use registered character references and requestedAppearance for assigned role appearance; use source layout for geometry/camera, not character identity. "
                        "Check environmental perspective, human scale, support/contact and lighting together with actor staging; report observed contradictions in sceneStatePreserved and issues. "
                        + "Use mapping appearance as a default where requestedAppearance has no resolved state. Check facial identity against the asset and explicit styling against requestedAppearance when provided. "
                        + "For an assigned wardrobe, report a clearly observed garment mismatch as APPEARANCE_CONFLICT with the expected and observed clothing. Do not use this code for uncertainty. "
                        "Compare visible garment features against the assigned outfit image and any specified attributes. "
                        "Different generic labels for the same visually matching outfit are not a mismatch. "
                        +
                        "A textured proxy or extra mannequin is a failure. Do not require an off-screen entity to appear. "
                        "For each issue specify the correction needed, including perspective and overlap when relevant. "
                        + ("Check that newly visible areas connect naturally to the depicted location. "
                           if background_paths else
                           "Check locationContinuityPreserved against the scene brief and source layout: retain the "
                           "indoor/outdoor location and connected doorways at this timestamp. ") +
                        "Use the previous-scene reference, when present, "
                        "to check architecture, landmarks, lighting and persistent prop continuity. Allow explicit location changes "
                        "and time jumps in the brief. Do not require identical screen positions or poses: use the current layout "
                        "and action phase to judge natural state progression. Check sceneStatePreserved for the exact action phase, "
                        "At time zero explicitly compare openingSubjects facingCamera and ownership to the generated image: "
                        "a source back view changed to a visible face/profile, a duplicated actor, an extra held prop, "
                        "or a later receiving pose shown early fails sceneStatePreserved even if asset faces look correct. "
                        "cast positions, carrying/supporting contacts and prop/lid state; a carrier standing outside a bin remains outside. "
                        "Identify the specific image correction for a disagreement. Keep the source action sequence intact. "
                        "Mapping and frame: "
                        + json.dumps(
                            {"mapping": frame_mapping, "environmentMood": environment_mood,
                             "index": index, "time": frame["time"],
                             **({} if snapshot is not None else {"activityContext": guide_activity_context(execution_contract, frame['time'])}),
                             "sceneBrief": scene_context["sceneBrief"],
                             "userAppearanceRequest": scene_context["userAppearanceRequest"],
                             "requestedAppearance": visible_appearance,
                             "previousSceneIncluded": previous_path is not None,
                             "previousSceneIndex": previous["index"] if previous else None},
                            ensure_ascii=False,
                        ),
                        [frame["path"]] + list(verify_sheets)
                        + background_paths
                        + ([previous_path] if previous_path else [])
                        + [target], model=self.model, index=index,
                        expected_geometry=None if background_paths else [{'id':entity['id'],
                            **({'authoredOffscreen': True} if entity['label'] in hidden_objects else {}),
                            **{k:next(s for s in entity['frames'] if s['index']==index)[k] for k in ('visible','bbox')}}
                            for entity in frame_mapping['entities']
                            if any(assets[i-1].get('role')=='character' for i in entity['assetIndices'])],
                    )
                    entry['verificationAttempts'] = verification_attempts
                except (httpx.HTTPError, RuntimeError) as error:
                    diagnostic = guide_verification_diagnostic(error, model=self.model, index=index)
                    if getattr(error, 'verification_attempts', None):
                        entry['verificationAttempts'] = error.verification_attempts
                    entry.update(status="excluded", verificationIssue=type(error).__name__, verificationDiagnostic=diagnostic)
                    logging.getLogger('uvicorn.error').warning('[spatial-guide-verification] 검증 실패 · %s', json.dumps(diagnostic, ensure_ascii=False))
                    save()
                    break
                valid = verification.get('issues') == [] and all(
                    verification.get(key) is True
                    for key in (
                        "assetIdentityPreserved",
                        "cameraCompositionPreserved",
                        "proxyShapesRemoved",
                        "castCountPreserved",
                        "locationContinuityPreserved",
                        "sceneStatePreserved",
                    )
                )
                entry.update(
                    status=("unverified" if verification.get('geometryReview',{}).get('status')=='unverified' else "verified") if valid else "invalid",
                    verification=verification
                )
                if not valid:
                    checks = ('assetIdentityPreserved', 'cameraCompositionPreserved', 'proxyShapesRemoved',
                              'castCountPreserved', 'locationContinuityPreserved', 'sceneStatePreserved')
                    diagnostic = {'stage': 'guide_verification', 'index': index, 'model': self.model,
                                  'code': 'verification_rejected',
                                  'failedFields': [key for key in checks if verification.get(key) is False],
                                  'issues': verification.get('issues', []),
                                  'missingFields': [key for key in checks if key not in verification],
                                  'invalidFields': [key for key in checks if key in verification and type(verification[key]) is not bool]}
                    entry['verificationDiagnostic'] = diagnostic
                    logger = logging.getLogger('uvicorn.error')
                    logger.info('[spatial-guide-verification] 에셋 변경 · index=%s · 항목=%s',
                                index, ', '.join(diagnostic['failedFields']) or diagnostic['code'])
                    logger.debug('[spatial-guide-verification] 검증 상세 · %s',
                                 json.dumps(diagnostic, ensure_ascii=False))
                else:
                    entry.pop('verificationDiagnostic', None)
                    if entry['status']=='unverified':
                        entry['verificationDiagnostic']={'stage':'guide_verification','index':index,'model':self.model,
                            'code':'geometry_measurement_unconfirmed','failedFields':[],
                            'geometryReview':verification['geometryReview']}
                        geometry_issues = verification['geometryReview'].get('issues', [])
                        subject_names = {row['id']: row.get('label') for row in
                                         ((execution_contract or {}).get('execution') or {}).get('subjects', ())}
                        subject_labels = {}
                        for entity in bundle['mapping']['entities']:
                            ident = entity['id']
                            objects = entity.get('executionObjectIds') or entity.get('sourceObjectIds') or ()
                            object_id = expected_appearance.get(ident, {}).get('objectId')
                            if not object_id and len(objects) == 1:
                                object_id = objects[0]
                            label = subject_names.get(object_id) or entity.get('label')
                            subject_labels[ident] = (f'{label} ({object_id})' if label and object_id and label != object_id
                                                     else label or object_id or ident)
                        logging.getLogger('uvicorn.error').debug(
                            '[spatial-guide-verification] 측정 불확실 · job=%s · index=%s · %g초 · 항목=%s · '
                            '프리비즈 투영과 AI 관측 비교(정규화 xyxy) · %s',
                            bundle.get('jobId') or '-', index, frame['time'], len(geometry_issues),
                            geometry_warning_summary(geometry_issues, subject_labels,
                                model_camera_composition_preserved=verification['geometryReview'].get(
                                    'modelCameraCompositionPreserved')))
                        logging.getLogger('uvicorn.error').debug('[spatial-guide-verification] 측정 상세 · %s',
                            json.dumps(entry['verificationDiagnostic'], ensure_ascii=False))
                save()
                if not valid:
                    continue
                if entry['status']=='unverified' and guide_measurement_format_only(verification):
                    entry['imageRepairDecision']={'action':'reuse_image','reason':'measurement_format_only'}
                    save()
                elif entry['status']=='unverified' and entry.get('generationAttempts',0)<generation_limit:
                    entry['status']='invalid'
                    save()
                    continue
            break
