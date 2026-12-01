"""Source-only character appearance, independent of scene roles and layout pixels."""
from copy import deepcopy
import hashlib
import json
import math
import sqlite3
from pathlib import Path

import httpx

from ai_video.video_higgsfield_jutsu.python_backend.shared.video_errors import VideoError
from ai_video.video_higgsfield_jutsu.python_backend.assets.asset_diagnostics import log_asset_event

IDENTITY_POLICY = 'source-character-identity-v1'


def _ready_identity(value):
    return (isinstance(value,dict) and value.get('policy')==IDENTITY_POLICY and value.get('status')=='ready'
        and type(value.get('confidence')) in (int,float) and math.isfinite(value['confidence']) and .8<=value['confidence']<=1
        and isinstance(value.get('label'),str) and 0<len(value['label'])<=100
        and isinstance(value.get('appearance'),str) and 0<len(value['appearance'])<=600)


async def ensure_source_identities(analyze, assets, bundle, save, check_owner=None, *, identity_store=None):
    """One bounded source-only pass for uncached characters; no automatic retries."""
    stored = bundle.setdefault('sourceAssetIdentities', {})
    pending = []
    fingerprints={};aliases=[]
    for index, asset in enumerate(assets, 1):
        if asset.get('role') != 'character':
            continue
        key = f'asset_{index}'
        try:
            digest = hashlib.sha256(Path(asset['path']).read_bytes()).hexdigest()
        except (OSError, KeyError) as exc:
            stored[key] = dict(status='unresolved', policy=IDENTITY_POLICY, error=str(exc))
            continue
        fingerprint = hashlib.sha256(json.dumps([IDENTITY_POLICY, digest, asset.get('bbox')], sort_keys=True).encode()).hexdigest()
        facts=dict(policy=IDENTITY_POLICY,fingerprint=fingerprint,assetId=asset.get('id') or asset.get('assetId'),sourceSha256=digest)
        previous = stored.get(key, {})
        legacy_fingerprint=hashlib.sha256(json.dumps([IDENTITY_POLICY,digest,asset.get('id'),
            asset.get('label'),asset.get('bbox')],sort_keys=True).encode()).hexdigest()
        if previous.get('fingerprint') in (fingerprint,legacy_fingerprint):
            previous.update(facts)
            if identity_store and _ready_identity(previous):
                try:identity_store.save_identity(fingerprint,previous)
                except (OSError,ValueError,sqlite3.Error):previous['cacheStatus']='write_unavailable'
            continue
        if identity_store:
            try:cached=identity_store.load_identity(fingerprint)
            except (OSError,ValueError,sqlite3.Error):cached=None
            if _ready_identity(cached):
                stored[key]={**cached,**facts,'cacheStatus':'reused','authority':'appearance_reference_only'}
                continue
        if fingerprint in fingerprints:
            aliases.append((key,fingerprints[fingerprint],facts))
            continue
        fingerprints[fingerprint]=key
        pending.append((key,asset,facts))
    for offset in range(0, len(pending), 4):
        batch = pending[offset:offset+4]
        properties = {key: {'type':'object', 'properties': {
            'label': {'type':'string'}, 'appearance': {'type':'string'}, 'confidence': {'type':'number'}},
            'required':['label','appearance','confidence'], 'additionalProperties':False} for key, _, _ in batch}
        schema = {'type':'object', 'properties':properties, 'required':list(properties), 'additionalProperties':False}
        prompt = (
            'Describe ONLY the character in each original reference image. No scene layouts or role assignments are supplied. '
            'Output each Python-owned asset key for its image, never swap image identities. '
            'A sheet may show headless front/back clothing and a face portrait: these are views of ONE character. '
            'Use the face portrait for face/hair and the clothing views for outfit, colors and accessories. '
            'Give a short visual label and concise appearance (max 600 characters). Do not invent names, roles, '
            'speaker order, nationality or unseen details. If identity/panels are unclear, use a neutral label and confidence below 0.8. '
            'Image order: ' + json.dumps([{'imageNumber':i, 'assetKey':key} for i, (key, _, _) in enumerate(batch, 1)])
        )
        if check_owner:
            check_owner()
        raw = None
        error = None
        try:
            raw = await analyze('source_character_identity', schema, prompt, [a['path'] for _, a, _ in batch])
        except (VideoError, httpx.HTTPError, OSError, ValueError, TypeError) as exc:
            error = f'{type(exc).__name__}: {exc}'
        if check_owner:
            check_owner()
        issues = []
        for key, _, facts in batch:
            candidate = raw.get(key) if isinstance(raw, dict) else None
            valid = isinstance(candidate, dict)
            confidence = candidate.get('confidence') if valid else None
            valid = (valid and type(confidence) in (int, float) and math.isfinite(confidence) and .8 <= confidence <= 1
                     and all(isinstance(candidate.get(f), str) and candidate[f].strip() for f in ('label','appearance'))
                     and len(candidate['label']) <= 100 and len(candidate['appearance']) <= 600)
            if valid:
                stored[key] = {**facts, 'status':'ready','authority':'appearance_reference_only',
                    **{f:candidate[f] for f in ('label','appearance','confidence')}}
                if identity_store:
                    try:identity_store.save_identity(facts['fingerprint'],stored[key])
                    except (OSError,ValueError,sqlite3.Error):stored[key]['cacheStatus']='write_unavailable'
            else:
                reason = error or 'missing_or_uncertain_source_identity'
                stored[key] = {**facts, 'status':'unresolved', 'error':reason}
                issues.append(dict(assetKey=key, reason=reason))
        record = dict(assetKeys=list(properties), rawCandidate=deepcopy(raw), issues=issues, error=error)
        bundle.setdefault('sourceAssetIdentityAttempts', []).append(record)
        log_asset_event('source_identity', job_id=bundle.get('jobId'), **record)
        save()
    for key,original,facts in aliases:
        if original in stored:stored[key]={**deepcopy(stored[original]),**facts,'cacheStatus':'reused_same_request'}
    save()
    return stored


def apply_source_identities(value, identities):
    """Hydrate Python-owned appearance; spatial responses cannot redefine it."""
    result = deepcopy(value)
    report = {'source':IDENTITY_POLICY, 'adjustments':[], 'issues':[]}
    if not identities or not isinstance(result, dict):
        return result, report
    for entity in result.get('entities', []):
        if not isinstance(entity, dict):
            continue
        indices = entity.get('assetIndices', [])
        rows = [(index, identities[f'asset_{index}']) for index in indices if f'asset_{index}' in identities]
        if not rows:
            continue
        entity['identitySource'] = IDENTITY_POLICY
        # Some providers put the stable entity key inside every frame. Promote
        # only a single consistent explicit value, never choose between keys.
        frame_keys = {frame.get('layoutEntityKey') for frame in entity.get('frames', [])
                      if isinstance(frame, dict) and isinstance(frame.get('layoutEntityKey'), str)}
        if 'layoutEntityKey' not in entity and len(frame_keys) == 1:
            entity['layoutEntityKey'] = next(iter(frame_keys))
            report['adjustments'].append(dict(reason='layout_key_field_normalization',entityId=entity.get('id'),
                                             after=entity['layoutEntityKey']))
        # Several references can share identity only when their source facts agree.
        ready = len(rows) == len(indices) and all(row.get('status') == 'ready' for _, row in rows)
        descriptions = {(row.get('label'), row.get('appearance')) for _, row in rows} if ready else set()
        if ready and len(descriptions) == 1:
            label, appearance = next(iter(descriptions))
            entity['sourceIdentityStatus'] = 'ready'
        else:
            entity['sourceIdentityStatus'] = 'unresolved'
            suffix = ', '.join(str(i) for i, _ in rows)
            label = f'character asset {suffix}'
            appearance = f'Use the original registered character reference for asset {suffix}; its appearance is not confirmed by text.'
            report['issues'].append(dict(reason='source_identity_unresolved', entityId=entity.get('id'), assetIndices=indices))
        before = {field:entity.get(field) for field in ('label','appearance')}
        entity.update(label=label, appearance=appearance)
        if before != {'label':label, 'appearance':appearance}:
            report['adjustments'].append(dict(reason='source_asset_identity_authority', entityId=entity.get('id'),
                                             assetIndices=indices, before=before, after=dict(label=label, appearance=appearance)))
    return result, report
