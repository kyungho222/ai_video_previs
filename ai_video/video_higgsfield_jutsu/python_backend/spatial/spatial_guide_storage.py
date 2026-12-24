"""Guide fingerprints, persisted bundles and unchanged-evidence reuse."""
import asyncio
from copy import deepcopy
import hashlib
import json
import logging
from pathlib import Path
import re
import sqlite3
import time
from ai_video.image_settings import IMAGE_QUALITY
from ..video.errors import GuideError
from ..assets.asset_diagnostics import asset_rows, log_asset_event

def replace_guide_manifest(temporary, target):
    """Keep atomic writes, tolerating short Windows scanner/sharing locks only."""
    for attempt in range(4):
        try:
            temporary.replace(target)
            return
        except PermissionError:
            if attempt==3:raise
            time.sleep(.02*2**attempt)


def invalidate_mapping_guides(bundle, report):
    """Invalidate only guides whose source visibility or projected bounds changed."""
    visibility = [c for row in report for c in row.get('visibilityCorrections', [])]
    geometry = [c for row in report for c in row.get('geometryCorrections', [])]
    for guide in bundle.get('guides',[]):
        if guide.get('status') not in ('generated', 'verified', 'unverified'):
            continue
        affected_visibility = [c for c in visibility if c['index'] == guide['index']]
        affected_geometry = [c for c in geometry if c['index'] == guide['index']]
        if not (affected_visibility or affected_geometry):
            continue
        if affected_visibility:
            guide.setdefault('sourceVisibilityCorrections', []).extend(deepcopy(affected_visibility))
        if affected_geometry:
            guide.setdefault('sourceGeometryCorrections', []).extend(deepcopy(affected_geometry))
        guide['status']='invalid'
        guide.setdefault('verification',{}).setdefault('issues',[]).append(
            'Source visibility or framing changed according to execution measurements. Use the corrected layout.')


def reuse_guide_bundle(candidate, directory, fingerprint, policy=None):
    """Copy unchanged completed guide evidence; never turn uncertainty into approval."""
    if not isinstance(candidate, dict):
        return {}
    bundle = candidate.get('bundle') or {}
    if bundle.get('fingerprint') != fingerprint or not bundle.get('mapping') or not bundle.get('guides'):
        return {}
    if policy is not None and bundle.get('reusePolicySha256') != policy:
        return {}
    checks = ('assetIdentityPreserved', 'cameraCompositionPreserved', 'proxyShapesRemoved',
              'castCountPreserved', 'locationContinuityPreserved', 'sceneStatePreserved')
    files = []
    try:
        source = Path(candidate['directory'])
        for guide in bundle['guides']:
            name = guide.get('name', '')
            verification = guide.get('verification') or {}
            if (not re.fullmatch(r'spatial-[0-9]{1,2}\.png', name)
                    or guide.get('status') not in ('verified', 'unverified')
                    or not all(verification.get(k) is True for k in checks)
                    or verification.get('issues') != [] or (source/name).is_symlink()):
                return {}
            content = (source/name).read_bytes()
            if hashlib.sha256(content).hexdigest() != guide.get('sha256'):
                return {}
            files.append((name, content))
        for name, content in files:
            target = Path(directory)/name
            if target.is_symlink():
                return {}
        for name, content in files:
            target = Path(directory)/name
            temporary = target.with_suffix('.reuse.tmp')
            temporary.write_bytes(content)
            temporary.replace(target)
    except (OSError, KeyError, TypeError, ValueError):
        return {}
    result = deepcopy(bundle)
    result['preparationReuse'] = {'sourceJobId':candidate.get('jobId'),
        'fingerprint':fingerprint,'imageCount':len(files),'status':'unchanged_evidence_reused'}
    return result


async def prepare_guide_bundle(builder, *, source, assets, directory, brief, input_format,
        count, scene_manifest, selection, scenario_frames, opening_state, mapping_request,
        user_request, job_id, appearance_contract, appearance_repairs, casting_scope,
        casting_order, execution_contract, reuse_lookup, implementation_digest,
        guide_version, asset_authority_rules, activity_space_rules, single_character_rule,
        reuse_guide_bundle, authored_entrances=None, automatic_wardrobe=None):
    reuse_policy = hashlib.sha256(json.dumps({
        'implementation':implementation_digest,
        'presentation':getattr(builder.image_editor, 'presentation_rules', ''),
        'rules':[asset_authority_rules, activity_space_rules, single_character_rule],
    },sort_keys=True).encode()).hexdigest()
    signature = {
        "characterLayoutPolicy": builder.character_layout+'-v1',
        "version": guide_version,
        "appearancePolicy": "source-backed-asset-style-v2",
        "userAppearanceRequest": brief if user_request is None else user_request,
        "appearanceContract": hashlib.sha256(json.dumps(appearance_contract, sort_keys=True, ensure_ascii=False).encode()).hexdigest(),
        **({"automaticWardrobe": automatic_wardrobe} if automatic_wardrobe else {}),
        "castingPolicy": "compatible-order-v1" if casting_scope else None,
        "castingScope": casting_scope,
        "castingOrder": casting_order,
        "castingExplicit": [a.get("sourceObjectIds") or a.get("sourceObjectId") for a in assets],
        "openingState": opening_state,
        "authoredEntranceCards": authored_entrances,
        "executionContract": execution_contract.get('sha256') if execution_contract else None,
        "mappingRequest": mapping_request,
        "model": builder.model,
        "imageModel": builder.image_model,
        "imageQuality": IMAGE_QUALITY,
        "brief": brief,
        "count": count,
        "inputFormat": input_format,
        "source": hashlib.sha256(Path(source).read_bytes()).hexdigest(),
        "assets": [
            (
                asset["id"],
                asset["role"],
                hashlib.sha256(Path(asset["path"]).read_bytes()).hexdigest(),
            )
            for asset in assets
        ],
        "sceneManifest": scene_manifest,
    }
    if selection != "uniform":
        signature["selection"] = selection
    profile_appearance = {asset['id']: {key: asset['characterProfile'][key] for key in ('appearance', 'age', 'gender')}
                          for asset in assets if asset.get('characterProfile')}
    if profile_appearance:
        signature['characterProfileAppearance'] = profile_appearance
    if not execution_contract:
        signature.pop('executionContract')
    if scenario_frames:
        signature["scenarioFrames"] = scenario_frames
    fingerprint = hashlib.sha256(
        json.dumps(signature, sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()
    log_asset_event('guide_inputs',job_id=job_id,originalAssetCount=len(assets),
                    assets=[{**row,'sha256':signature['assets'][i][2]}
                            for i,row in enumerate(asset_rows(assets))],fingerprint=fingerprint)
    manifest_path = directory / "manifest.json"
    bundle = (
        json.loads(manifest_path.read_text(encoding="utf-8")) if manifest_path.exists() else {}
    )
    if not bundle and not appearance_repairs and reuse_lookup:
        try:
            candidates = await asyncio.to_thread(reuse_lookup, fingerprint, reuse_policy)
            for candidate in candidates:
                bundle = await asyncio.to_thread(reuse_guide_bundle, candidate, directory, fingerprint, reuse_policy)
                if bundle:
                    break
        except (OSError, ValueError, TypeError, RuntimeError, sqlite3.Error):
            logging.getLogger('uvicorn.error').warning('[guide-cache] lookup unavailable; preparing normally')
    log_asset_event('cache',job_id=job_id,previousJobId=bundle.get('jobId'),
                    fingerprint=fingerprint,previousFingerprint=bundle.get('fingerprint'),
                    decision=('mismatch_rejected' if bundle.get('fingerprint')!=fingerprint else 'reused') if bundle else 'new',
                    reusedAssetParts=bool(bundle.get('assetParts')) and bundle.get('fingerprint')==fingerprint,
                    reusedMapping=bool(bundle.get('mapping')) and bundle.get('fingerprint')==fingerprint,
                    cachedAttemptCount=len(bundle.get('mappingAttempts',[])))
    if bundle and bundle.get("fingerprint") != fingerprint:
        raise GuideError(
            "저장된 공간 가이드 입력과 현재 요청이 다릅니다. 새 요청 ID를 사용하세요."
        )
    bundle = bundle or {
        'reusePolicySha256': reuse_policy,
        "version": guide_version,
        "fingerprint": fingerprint,
        "sourceType": "blender_native" if scene_manifest else "video_2d_analysis",
        "status": "mapping",
        "guides": [],
    }
    bundle['jobId']=job_id or bundle.get('jobId')
    bundle['imageModel'] = signature['imageModel']

    return bundle, signature, manifest_path


def save_guide_bundle(bundle, manifest_path, progress, *, replace=replace_guide_manifest):
    temporary = manifest_path.with_suffix('.tmp')
    temporary.write_text(json.dumps(bundle, ensure_ascii=False), encoding='utf-8')
    replace(temporary, manifest_path)
    if progress:
        progress(bundle)


def guide_implementation_digest():
    """Fingerprint the sources resolved by Python's package imports."""
    from . import (mapping_coordinates, spatial_guides, spatial_guide_frames,
                   spatial_guide_verification, spatial_guide_generation)
    from ..assets import (asset_analysis_contract, asset_mapping_inventory, character_direction,
                          character_profiles, asset_object_bindings)

    sources = (
        spatial_guides.__file__,
        spatial_guide_frames.__file__,
        spatial_guide_verification.__file__,
        __file__,
        spatial_guide_generation.__file__,
        character_direction.__file__,
        character_profiles.__file__,
        asset_object_bindings.__file__,
        asset_analysis_contract.__file__,
        asset_mapping_inventory.__file__,
        mapping_coordinates.__file__,
    )
    return hashlib.sha256(b''.join(Path(source).read_bytes() for source in sources)).hexdigest()
