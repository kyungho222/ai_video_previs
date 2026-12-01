"""Python-owned asset facts and model-independent per-asset analysis slots."""
from copy import deepcopy
from pathlib import Path
import math
import re

from PIL import Image, ImageOps

from ai_video.video_higgsfield_jutsu.python_backend.assets.asset_mapping_inventory import build_asset_inventory


def mapping_scene_context(source, *, scene_manifest=None):
    """Mapping consumes registered object facts, not audio/emotional screenplay prose.

    Without native facts retain context explicitly; image-only uploads must not
    pretend that their semantics were recovered from nonexistent Blender data.
    """
    objects=[{k:deepcopy(row[k]) for k in ('id','name','label','role','kind','assetId','assetRefs','parentId') if k in row}
             for row in (scene_manifest or {}).get('objects',[]) if isinstance(row,dict)
             and row.get('type') not in ('CAMERA','LIGHT')]
    return {'sourcePolicy':'registered_assets_and_measured_layout','objects':objects,
            **({'unresolvedContext':source} if not objects else {})}


def mapping_link_candidates(assets, geometry):
    result={}
    for i,asset in enumerate(assets,1):
        role=asset.get('role')
        kinds={'human'} if role=='character' else {'prop','bird','quadruped'} if role in ('object','other') else set()
        allowed=[row for row in geometry if row.get('kind') in kinds]
        confirmed=asset.get('confirmedExecutionObjectId') or asset.get('sourceObjectId')
        result[f'asset_{i}']={'role':role,'allowedKeys':[r['key'] for r in allowed],
            'confirmedKeys':[r['key'] for r in allowed if r.get('executionObjectId')==confirmed],
            'identityAuthority':'confirmed_object_link' if confirmed else 'semantic_analysis_required'}
    return result


def build_asset_analysis_contract(assets, frames, sheet_refs=(), layout_count=0):
    inventory = build_asset_inventory(assets)
    refs = {ref['assetIndex']: ref for ref in sheet_refs or ()}
    result = {}
    for item, asset in zip(inventory, assets):
        index = item['index']
        row = {key: deepcopy(item[key]) for key in
               ('assetId', 'inventoryId', 'sourceIndex', 'sourceCrop', 'registrationStatus')}
        row.update(assetIndex=index, declaredRole=asset.get('role'),
                   suppliedLabel=asset.get('label', ''),
                   fileName=Path(str(asset.get('name') or asset.get('path', ''))).name,
                   requiredFrameIndices=[frame['index'] for frame in frames],
                   declaredSourceObjectId=asset.get('sourceObjectId'),
                   requiredAnalysis=['id', 'label', 'appearance', 'sourceObjectIds', 'confidence', 'frames'])
        size = None
        try:
            with Image.open(asset['path']) as source:
                row['imageFormat'] = source.format
                size = list(ImageOps.exif_transpose(source).size)
        except (KeyError, OSError, ValueError):
            # Missing measurements never become guessed identity or pixel facts.
            if all(type(asset.get(k)) is int and asset[k] > 0 for k in ('width', 'height')):
                size = [asset['width'], asset['height']]
        if size:
            row.update(pixelSize=size, aspectRatio=round(size[0]/size[1], 6),
                       orientation='landscape' if size[0] > size[1] else 'portrait' if size[1] > size[0] else 'square')
        ref = refs.get(index)
        row['referenceImageNumber'] = layout_count + (ref['sheetIndex'] if ref else index)
        if ref:
            row.update(referenceRegion=deepcopy(ref['bbox']),
                       referenceRegionConvention='normalized_xyxy',
                       renderedSize=deepcopy(ref.get('renderedSize')))
        result['asset_' + str(index)] = row
    return result


def asset_mapping_schema(mapping_schema, indices, *, identity_indices=()):
    entity = deepcopy(mapping_schema['properties']['entities']['items'])
    entity['properties'].pop('assetIndices')
    entity['required'].remove('assetIndices')
    properties = {'asset_' + str(i): deepcopy(entity) for i in indices}
    for index in identity_indices:
        slot = properties.get('asset_' + str(index))
        if slot:
            for field in ('label', 'appearance'):
                slot['properties'].pop(field, None)
                if field in slot['required']:slot['required'].remove(field)
    return {'type': 'object', 'properties': {
        'cameraSummary': deepcopy(mapping_schema['properties']['cameraSummary']),
        'assetMappings': {'type': 'object', 'properties': properties,
                          'required': list(properties), 'additionalProperties': False}},
        'required': ['cameraSummary', 'assetMappings'], 'additionalProperties': False}


def normalize_asset_mapping(value, indices):
    """Assign Python indices; retain incomplete responses for missing-only repair."""
    if not isinstance(value, dict) or 'assetMappings' not in value:
        return deepcopy(value)  # Compatibility with earlier model response shapes.
    slots = value['assetMappings']
    if not isinstance(slots, dict):
        raise ValueError('assetMappings must contain the required per-asset analysis objects')
    allowed = {'asset_' + str(i): i for i in indices}
    # Recover explicit per-asset slots at any slot nesting depth. Never infer
    # identity from names, proximity or arbitrary fields inside frame evidence.
    adjustments = []
    flattened = {}
    def collect(key, entry, path):
        if key not in allowed:
            raise ValueError('Unexpected asset analysis keys: ' + key)
        if not isinstance(entry, dict):
            raise ValueError('Missing actual asset analysis: ' + key)
        clean = deepcopy(entry)
        children = []
        for field in list(clean):
            if re.fullmatch(r'asset_\d+', field):
                children.append((field, clean.pop(field), path + '.' + field))
        if 'assetMappings' in clean:
            wrapped = clean.pop('assetMappings')
            if not isinstance(wrapped, dict):
                raise ValueError('assetMappings must contain per-asset objects')
            children.extend((k, v, path + '.assetMappings.' + k) for k, v in wrapped.items())
        if key in flattened and flattened[key] != clean:
            raise ValueError('Conflicting nested asset analysis: ' + key)
        flattened[key] = clean
        if path != 'assetMappings.' + key:
            adjustments.append(dict(sourcePath=path, targetPath='assetMappings.' + key,
                                    reason='explicit_asset_slot_relocated'))
        for child, value, child_path in children:
            collect(child, value, child_path)
    for key, entry in slots.items():
        collect(key, entry, 'assetMappings.' + key)
    slots = flattened
    unexpected = sorted(set(slots) - set(allowed))
    if unexpected:
        raise ValueError('Unexpected asset analysis keys: ' + ', '.join(unexpected))
    entities, by_id = [], {}
    for key, index in allowed.items():
        if key not in slots:
            continue  # Not an offscreen observation; coverage validation reports this omission.
        entry = deepcopy(slots[key])
        if not isinstance(entry, dict):
            raise ValueError('Missing actual asset analysis: ' + key)
        if 'assetIndices' in entry:
            raise ValueError('assetIndices is owned by Python, not by asset analysis: ' + key)
        entry['assetIndices'] = [index]
        for frame in entry.get('frames',[]):
            if isinstance(frame,dict) and frame.get('visible') is False and 'bbox' not in frame:
                frame['bbox']=[0,0,0,0]
                adjustments.append({'sourcePath':key+'.frames','reason':'observed_hidden_zero_box'})
        identifier = entry.get('id')
        previous = by_id.get(identifier) if isinstance(identifier, str) and identifier else None
        if previous is not None:
            # Same-identity views may share an entity only with matching spatial evidence.
            if any(previous.get(k) != entry.get(k) for k in ('frames', 'sourceObjectIds', 'layoutEntityKey')):
                raise ValueError('Conflicting observations for shared asset entity: ' + identifier)
            previous['assetIndices'].append(index)
            for field in ('label', 'appearance'):
                if previous.get(field) != entry.get(field):
                    if not isinstance(previous.get(field), str) or not isinstance(entry.get(field), str):
                        raise ValueError('Invalid analysis for shared asset entity: ' + identifier)
                    previous[field] += '; ' + entry[field]
            confidence = entry.get('confidence')
            if any(type(c) not in (int, float) or not math.isfinite(c) or not 0 <= c <= 1
                   for c in (confidence, previous.get('confidence'))):
                raise ValueError('Invalid confidence for shared asset entity: ' + identifier)
            previous['confidence'] = min(previous['confidence'], confidence)
        else:
            entities.append(entry)
            if isinstance(identifier, str) and identifier:
                by_id[identifier] = entry
    result = {k: deepcopy(v) for k, v in value.items() if k not in ('assetMappings', 'entities')}
    if 'entities' in value and value['entities'] != entities:
        raise ValueError('Conflicting assetMappings and entities response lists')
    result['entities'] = entities
    if adjustments:
        result['normalization'] = {'adjustments': adjustments, 'additionalAiCalls': 0}
    return result
