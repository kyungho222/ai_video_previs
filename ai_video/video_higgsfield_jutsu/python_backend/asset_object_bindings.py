"""Persist semantic identity links separately from measured per-frame geometry."""
from contextlib import contextmanager
from copy import deepcopy
import hashlib
import json
import math
import re
from pathlib import Path
import sqlite3

from .asset_mapping_inventory import _sample_valid, attach_environment_references


def asset_key(asset):
    value = [asset.get('id') or asset.get('assetId'), asset.get('role'), asset.get('bbox')]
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


def _compatible(asset, source_ids, manifest):
    known = {o.get('id'): o for o in (manifest or {}).get('objects', []) if isinstance(o, dict)}
    if not isinstance(source_ids, list) or len(source_ids) != 1 or not isinstance(source_ids[0], str) or source_ids[0] not in known:
        return False
    obj = known[source_ids[0]]
    if obj.get('type') in ('CAMERA', 'LIGHT') or obj.get('role') == 'camera':
        return False
    kind = obj.get('kind')
    return not (kind and ((asset.get('role') == 'character' and kind == 'prop')
                         or (asset.get('role') == 'object' and kind in ('human','bird','quadruped'))))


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
    by_key = {r['assetKey']:r for r in records}
    changes = []
    for entity in result.get('entities', []):
        linked = [by_key.get(asset_key(assets[i-1])) for i in entity.get('assetIndices', [])
                  if type(i) is int and 1 <= i <= len(assets)]
        confirmed = {tuple(r['sourceObjectIds']) for r in linked if r}
        if len(confirmed) > 1:
            raise ValueError('하나의 매핑에 서로 다른 확정 객체 연결이 포함되었습니다: ' + str(entity.get('id')))
        if len(confirmed) == 1:
            ids = list(next(iter(confirmed)))
            if entity.get('sourceObjectIds') != ids:
                entity['sourceObjectIds'] = ids
                changes.append({'entityId':entity.get('id'), 'reason':'confirmed_asset_object_binding'})
        samples = frame_samples(entity.get('sourceObjectIds', []),frames,manifest)
        if samples:
            entity['frames'] = samples
            entity['frameSource'] = 'blender'
            changes.append({'entityId':entity.get('id'), 'reason':'actual_blender_frame_measurements'})
    return result, changes


def character_role_terms(text):
    """Explicit label vocabulary only; never infer a role from appearance or position."""
    from .object_union import PERSON_TYPES
    words={**PERSON_TYPES,'male':'male','female':'female','boy':'male','girl':'female',
           '남학생':'male student','여학생':'female student','남선생님':'male teacher',
           '여선생님':'female teacher','선생님':'teacher','교사':'teacher','학생':'student',
           'teacher':'teacher','student':'student'}
    text=re.sub(r'\d+\s*대\s*', '', str(text).casefold())
    text=re.sub(r'[_-]', ' ',text)
    pattern=r'(?<![a-z가-힣])('+ '|'.join(sorted(words,key=len,reverse=True))+r')(?![a-z가-힣])'
    return {part for m in re.finditer(pattern,text,re.I) for part in words[m[0].lower()].split()}


def apply_execution_geometry(mapping, contract, frames):
    """Link logical execution identities before image generation; never invent native IDs."""
    result=deepcopy(mapping)
    actors=[{'character_id':e['id'],'label':e.get('label',''),'source_object_ids':[],
             'analysis_confidence':e.get('confidence',0)} for e in result.get('entities',[])]
    linked,report=resolve_character_links(actors,contract['execution']['subjects'])
    by_id={a['character_id']:a['source_object_ids'] for a in linked}
    for entity in result.get('entities',[]):
        ids=by_id.get(entity['id'],[])
        if len(ids)!=1:continue
        entity['executionObjectIds']=ids[:]
        for sample in entity.get('frames',[]):
            frame=next((f for f in frames if f['index']==sample['index']),None)
            if not frame:continue
            rows=[r for r in contract.get('samples',[]) if abs(r['time']-frame['time'])<=1e-5]
            if len(rows)!=1:continue
            observed=next((o for o in rows[0].get('subjects',[]) if o['id']==ids[0]),None)
            if not observed:continue
            box=observed.get('bbox')
            # Projection determines geometry, not occlusion. Keep image visibility authority.
            if observed.get('rendered') is False:
                sample.update(visible=False,bbox=[0,0,0,0])
            elif (sample.get('visible') is False and observed.get('headVisible') is True
                    and observed.get('rendered') is True and observed.get('inFront') is True
                    and observed.get('intersectsFrame') is True
                    and observed.get('stateEvidence')=='python_execution_sampler'
                    and isinstance(box,list) and len(box)==4):
                # A measured head ray is positive visibility evidence, unlike a bbox projection.
                clipped=[min(1,max(0,v)) for v in box]
                if clipped[0]<clipped[2] and clipped[1]<clipped[3]:
                    change={'index':sample['index'],'objectId':ids[0],'before':deepcopy(sample),
                            'reason':'measured_unoccluded_head_overrides_hidden_estimate'}
                    sample.update(visible=True,bbox=clipped)
                    entity['frameSource']='measured_head_visibility_and_execution_projection'
                    next(r for r in report if r['characterId']==entity['id']).setdefault('visibilityCorrections',[]).append(change)
            elif sample.get('visible') and isinstance(box,list) and len(box)==4:
                clipped=[min(1,max(0,v)) for v in box]
                if clipped[0]<clipped[2] and clipped[1]<clipped[3]:
                    sample['bbox']=clipped
                    entity['frameSource']='confirmed_execution_projection_with_image_visibility'
    return result,report


def resolve_character_links(cast, subjects, object_links=None):
    """Complete unique explicit role links; never use image order or projected boxes."""
    from .object_union import _known_person
    categories=character_role_terms
    def key(text):return ' '.join(re.sub(r'[_-]',' ',str(text)).casefold().split())
    known={s['id']:s for s in subjects};result=deepcopy(cast);report=[];proposals={}
    for actor in result:
        ident=actor['character_id'];given=actor.get('source_object_ids',[])
        roots=list(dict.fromkeys((object_links or {}).get(i,i) for i in given))
        if given:
            if len(roots)==1 and roots[0] in known and known[roots[0]].get('kind') in ('human','bird','quadruped'):
                actor['source_object_ids']=roots;report.append({'characterId':ident,'status':'linked','objectIds':roots,'source':'existing_reference'})
            else:
                actor['source_object_ids']=[]
                report.append({'characterId':ident,'status':'unresolved','reason':'invalid_existing_reference','originalObjectIds':given})
            continue
        labels=[actor.get('label',''),*actor.get('aliases',[])]
        label=key(actor.get('label',''));text=' '.join(key(v) for v in labels)
        candidates=[s['id'] for s in subjects if s.get('kind') in ('human','bird','quadruped')
                    and any(key(v) and key(v) in (key(s['id']),key(s.get('label',''))) for v in labels)]
        reason='exact_role_label'
        confidence=actor.get('analysis_confidence',1)
        if not candidates and type(confidence) in (int,float) and math.isfinite(confidence) and confidence>=.65:
            role=categories(text);number=_known_person({'label':label})
            if role:
                candidates=[s['id'] for s in subjects if s.get('kind')=='human'
                    and role <= categories(key(s['id']+' '+s.get('label','')))
                    and (number is None or _known_person(s)==number)]
            reason='unique_explicit_person_role'
        proposals[ident]=(candidates,reason)
    occupied={i for r in report if r['status']=='linked' for i in r['objectIds']}
    duplicates={i for i in occupied if sum(i in r.get('objectIds',[]) for r in report)>1}
    for row in report:
        if duplicates.intersection(row.get('objectIds',[])):
            row.update(status='unresolved',reason='conflicting_existing_references')
            next(a for a in result if a['character_id']==row['characterId'])['source_object_ids']=[]
    for actor in result:
        ident=actor['character_id']
        if ident not in proposals:continue
        candidates,reason=proposals[ident]
        unique=len(candidates)==1 and candidates[0] not in occupied and sum(candidates[0] in p[0] for p in proposals.values())==1
        if unique:
            actor['source_object_ids']=candidates
            if not actor.get('label'):actor['label']=known[candidates[0]].get('label') or candidates[0]
        report.append({'characterId':ident,'status':'linked' if unique else 'unresolved',
                       'objectIds':candidates if unique else [],'candidates':candidates,'source':reason})
    return result,report
