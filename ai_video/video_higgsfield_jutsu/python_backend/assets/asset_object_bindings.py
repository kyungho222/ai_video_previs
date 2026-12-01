"""Persist semantic identity links separately from measured per-frame geometry."""
from contextlib import contextmanager
from copy import deepcopy
import hashlib
import json
import math
from pathlib import Path
import sqlite3

from ai_video.video_higgsfield_jutsu.python_backend.assets.asset_mapping_inventory import (
    _sample_valid,
    attach_environment_references,
)


def asset_key(asset):
    value = [asset.get('id') or asset.get('assetId'), asset.get('role'), asset.get('bbox')]
    if asset.get('path'):
        try:value.append(hashlib.sha256(Path(asset['path']).read_bytes()).hexdigest())
        except OSError:pass  # Legacy metadata-only callers still use registered IDs.
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def binding_scope(source_hash, manifest):
    ids = sorted(o['id'] for o in (manifest or {}).get('objects', [])
                 if isinstance(o, dict) and isinstance(o.get('id'), str))
    return hashlib.sha256(json.dumps([source_hash, ids]).encode()).hexdigest()


class AssetObjectBindings:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.db() as db:
            db.execute('CREATE TABLE IF NOT EXISTS asset_object_bindings('
                       'scope TEXT,asset_key TEXT,data TEXT,PRIMARY KEY(scope,asset_key))')
            db.execute('CREATE TABLE IF NOT EXISTS source_asset_analysis('
                       'fingerprint TEXT PRIMARY KEY,data TEXT)')

    @contextmanager
    def db(self):
        db = sqlite3.connect(self.path, timeout=10)
        try:
            with db:
                yield db
        finally:
            db.close()

    def load(self, scope, assets):
        wanted = {asset_key(asset) for asset in assets}
        with self.db() as db:
            rows = db.execute('SELECT asset_key,data FROM asset_object_bindings WHERE scope=?', (scope,)).fetchall()
        return [json.loads(data) for key, data in rows if key in wanted]

    def save(self, scope, records):
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            for record in records:
                # Existing confirmed links survive AI responses; an explicit user link can replace them.
                sql = ('INSERT INTO asset_object_bindings VALUES(?,?,?) ON CONFLICT(scope,asset_key) '
                       + ('DO UPDATE SET data=excluded.data' if record.get('origin') == 'explicit' else 'DO NOTHING'))
                db.execute(sql, (scope, record['assetKey'], json.dumps(record, ensure_ascii=False)))

    def load_identity(self, fingerprint):
        with self.db() as db:
            row=db.execute('SELECT data FROM source_asset_analysis WHERE fingerprint=?',(fingerprint,)).fetchone()
        return json.loads(row[0]) if row else None

    def save_identity(self, fingerprint, value):
        # This cache cannot store/change role assignments or per-frame geometry.
        facts={k:deepcopy(value[k]) for k in ('policy','status','label','appearance','confidence') if k in value}
        with self.db() as db:
            db.execute('INSERT OR REPLACE INTO source_asset_analysis VALUES(?,?)',
                       (fingerprint,json.dumps(facts,ensure_ascii=False)))


def semantic_asset_bindings(plan, assets, object_ids):
    """Exact registered IDs only; appearance never establishes a role binding."""
    available={a.get('id') or a.get('assetId'):a for a in assets if isinstance(a,dict)}
    wanted={}
    issues=[]
    for obj in plan.get('objects',[]):
        for ref in obj.get('assetRefs') or []:
            if ref not in available:
                issues.append({'assetId':ref,'objectId':obj['id'],'status':'unknown_registered_asset'})
            else:wanted.setdefault(ref,[]).append(object_ids[obj['id']])
    result=[]
    known=set(object_ids.values())
    for key,asset in available.items():
        explicit=asset.get('sourceObjectId')
        if explicit in object_ids:explicit=object_ids[explicit]
        if explicit and explicit in known:
            result.append({'assetId':key,'sourceObjectId':explicit,'origin':'explicit','status':'confirmed'})
        elif len(set(wanted.get(key,[])))==1:
            # A model's exact ID suggestion still needs confirmation; it cannot
            # override a server-established link or become one via appearance.
            result.append({'assetId':key,'sourceObjectId':wanted[key][0],'origin':'semantic_candidate','status':'unconfirmed'})
        elif wanted.get(key):issues.append({'assetId':key,'status':'ambiguous_object_binding'})
    return {'records':result,'issues':issues,'authority':'registered_ids_and_explicit_links','executionConfirmed':False}


def _compatible(asset, source_ids, manifest):
    known = {o.get('id'): o for o in (manifest or {}).get('objects', []) if isinstance(o, dict)}
    if not isinstance(source_ids, list) or len(source_ids) != 1 or not isinstance(source_ids[0], str) or source_ids[0] not in known:
        return False
    obj = known[source_ids[0]]
    if obj.get('type') in ('CAMERA', 'LIGHT') or obj.get('role') == 'camera':
        return False
    kind = obj.get('kind')
    return not (kind and ((asset.get('role') == 'character' and kind in ('prop','object','environment','background','setting'))
                         or (asset.get('role') in ('object','other') and kind in ('human','person','character','bird','quadruped'))))


def candidate_source_ids(asset, manifest):
    return [r['id'] for r in (manifest or {}).get('objects',[]) if isinstance(r,dict)
            and isinstance(r.get('id'),str) and _compatible(asset,[r['id']],manifest)]


def explicit_bindings(assets, manifest):
    records = []
    for asset in assets:
        source = asset.get('sourceObjectId')
        if source and _compatible(asset, [source], manifest):
            records.append({'assetKey':asset_key(asset), 'assetId':asset.get('id') or asset.get('assetId'),
                'role':asset.get('role'), 'entityId':'native_' + source,
                'sourceObjectIds':[source], 'label':asset.get('label') or asset.get('name') or source,
                'appearance':asset.get('appearance') or 'Use the registered asset image as the appearance authority.',
                'confidence':1.0, 'origin':'explicit'})
    return records


def capture_bindings(mapping, assets, manifest):
    """Only confirmed native links are reusable; no boxes, times, or visibility are stored."""
    records = []
    entities = mapping.get('entities', [])
    for index, asset in enumerate(assets, 1):
        if asset.get('role') in ('background','environment'):
            records.append({'assetKey':asset_key(asset), 'assetId':asset.get('id') or asset.get('assetId'),
                'role':asset['role'], 'entityId':'scene_environment', 'sourceObjectIds':[],
                'label':asset.get('label') or asset.get('name') or 'registered environment',
                'appearance':'Use the registered environment reference.', 'confidence':1., 'origin':'registered_environment'})
            continue
        matches = [e for e in entities if index in e.get('assetIndices', [])]
        if len(matches) != 1:
            continue
        entity = matches[0]
        confidence = entity.get('confidence')
        if (not _compatible(asset, entity.get('sourceObjectIds', []), manifest)
                or type(confidence) not in (float,int) or not math.isfinite(confidence) or not .65 <= confidence <= 1
                or any(not isinstance(entity.get(k), str) or not entity[k].strip() for k in ('id','label','appearance'))):
            continue
        records.append({'assetKey':asset_key(asset), 'assetId':asset.get('id') or asset.get('assetId'),
            'role':asset.get('role'), 'entityId':entity['id'],
            **{k:deepcopy(entity[k]) for k in ('sourceObjectIds','label','appearance','confidence')}, 'origin':'model'})
    return records


def layout_binding_assets(records, assets, geometry):
    """Restore identity using execution IDs, never a frame-local slot number."""
    result=deepcopy(assets);by_key={r['assetKey']:r for r in records}
    known={r.get('executionObjectId') for r in geometry}
    for original,asset in zip(assets,result):
        record=by_key.get(asset_key(original),{})
        object_id=asset.get('sourceObjectId') if asset.get('sourceObjectId') in known else record.get('executionObjectId')
        if object_id in known and object_id is not None:asset['confirmedExecutionObjectId']=object_id
    return result


def capture_layout_bindings(mapping, assets, geometry):
    by_key={r['key']:r for r in geometry};records=[];owners={}
    for entity in mapping.get('entities',[]):
        key=entity.get('layoutEntityKey')
        confidence=entity.get('confidence')
        if key not in by_key or type(confidence) not in (int,float) or not math.isfinite(confidence) or not .65<=confidence<=1:continue
        owners.setdefault(key,[]).append(entity)
    for key,entities in owners.items():
        if len(entities)!=1:continue
        entity=entities[0];fact=by_key[key]
        for i in entity.get('assetIndices',[]):
            asset=assets[i-1]
            if not (asset.get('id') or asset.get('assetId')):continue
            if asset.get('role')=='character' and fact.get('kind')!='human':continue
            records.append({'assetKey':asset_key(asset),'assetId':asset.get('id') or asset.get('assetId'),
                'role':asset.get('role'),'entityId':entity['id'],'executionObjectId':fact.get('executionObjectId'),
                'sourceObjectIds':deepcopy(entity.get('sourceObjectIds',[])),
                'label':entity.get('label',''),'appearance':entity.get('appearance',''),
                'confidence':entity['confidence'],'origin':'explicit' if asset.get('sourceObjectId')==fact.get('executionObjectId') else 'confirmed_layout_semantics'})
    return records


def frame_samples(source_ids, frames, manifest):
    if len(source_ids) != 1:
        return None
    samples = []
    for frame in frames:
        time = frame.get('time')
        matches = [f for f in (manifest or {}).get('frames', []) if type(time) in (float,int)
                   and type(f.get('time')) in (float,int) and abs(f['time']-time) < 1e-5]
        if len(matches) != 1:
            return None
        observations = [o for o in matches[0].get('subjects', []) if o.get('id') == source_ids[0]]
        if len(observations) != 1 or not _sample_valid(observations[0]):
            return None
        observation = observations[0]
        samples.append({'index':frame['index'], 'visible':observation['visible'],
                        'bbox':deepcopy(observation['bbox'])})
    return samples or None


def mapping_from_bindings(records, assets, frames, manifest):
    by_key = {r['assetKey']: r for r in records}
    result = {'cameraSummary':'Use the actual Blender layout camera for every frame.', 'entities':[]}
    report, by_object = [], {}
    for index, asset in enumerate(assets, 1):
        record = by_key.get(asset_key(asset))
        row = {'assetIndex':index, 'assetId':asset.get('id') or asset.get('assetId'),
               'linkStatus':'unresolved', 'spatialStatus':'missing_binding'}
        if asset.get('role') in ('background','environment'):
            row.update(linkStatus='linked', spatialStatus='environment_reference', source='registered_environment')
        elif record and _compatible(asset, record['sourceObjectIds'], manifest):
            row.update(linkStatus='linked', spatialStatus='missing_measurement',
                       sourceObjectIds=deepcopy(record['sourceObjectIds']), source=record['origin'])
            samples = frame_samples(record['sourceObjectIds'], frames, manifest)
            if samples:
                source = record['sourceObjectIds'][0]
                if source in by_object:
                    by_object[source]['assetIndices'].append(index)
                    if record['appearance'] not in by_object[source]['appearance']:
                        by_object[source]['appearance'] += '; ' + record['appearance']
                else:
                    entity = {k:deepcopy(record[k]) for k in ('label','appearance','sourceObjectIds','confidence')}
                    entity.update(id=record['entityId'], assetIndices=[index], frames=samples, frameSource='blender')
                    result['entities'].append(entity)
                    by_object[source] = entity
                row['spatialStatus'] = 'complete'
        report.append(row)
    return attach_environment_references(result, assets), report


def apply_confirmed_links(mapping, records, assets, frames, manifest):
    result = deepcopy(mapping)
    if not isinstance(result.get('entities'),list):return result,[]
    by_key = {r['assetKey']:r for r in records}
    changes = []
    separated=[]
    for entity in result.get('entities', []):
        groups={}
        for index in entity.get('assetIndices',[]):
            record=by_key.get(asset_key(assets[index-1])) if type(index) is int and 1<=index<=len(assets) else None
            key=tuple(record['sourceObjectIds']) if record else tuple(entity.get('sourceObjectIds') or [])
            groups.setdefault(key,[]).append(index)
        if len(groups)>1:
            for ordinal,(source_ids,indices) in enumerate(groups.items(),1):
                row=deepcopy(entity);row.update(id=str(entity.get('id'))+'_binding_'+str(ordinal),
                    assetIndices=indices,sourceObjectIds=list(source_ids))
                separated.append(row)
            changes.append({'entityId':entity.get('id'),'reason':'split_conflicting_confirmed_bindings'})
        else:separated.append(entity)
    result['entities']=separated
    for entity in result.get('entities', []):
        linked = [by_key.get(asset_key(assets[i-1])) for i in entity.get('assetIndices', [])
                  if type(i) is int and 1 <= i <= len(assets)]
        confirmed = {tuple(r['sourceObjectIds']) for r in linked if r}
        if len(confirmed) > 1:
            raise ValueError('하나의 매핑에 서로 다른 확정 객체 연결이 포함되었습니다: ' + str(entity.get('id')))
        if len(confirmed) == 1:
            ids = list(next(iter(confirmed)))
            entity_ids={r.get('entityId') for r in linked if r and r.get('entityId')}
            if len(entity_ids)==1 and entity.get('id') not in entity_ids:
                before=entity.get('id');entity['id']=next(iter(entity_ids))
                changes.append({'entityId':entity['id'],'before':before,'reason':'confirmed_entity_id_restored'})
            if entity.get('sourceObjectIds') != ids:
                entity['sourceObjectIds'] = ids
                changes.append({'entityId':entity.get('id'), 'reason':'confirmed_asset_object_binding'})
        samples = frame_samples(entity.get('sourceObjectIds', []),frames,manifest)
        if samples:
            entity['frames'] = samples
            entity['frameSource'] = 'blender'
            changes.append({'entityId':entity.get('id'), 'reason':'actual_blender_frame_measurements'})
    return result, changes
