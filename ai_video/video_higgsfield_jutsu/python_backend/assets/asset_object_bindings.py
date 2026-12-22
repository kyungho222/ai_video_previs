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


def asset_key(asset, *, legacy=False):
    value = [asset.get('id') or asset.get('assetId'), asset.get('role'), asset.get('bbox')]
    if not legacy:
        digest = asset.get('sha256')
        if not digest and asset.get('path'):
            try:
                digest = hashlib.sha256(Path(asset['path']).read_bytes()).hexdigest()
            except OSError:
                pass
        value.extend(('content-v2', digest))
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def compatible_character_bindings(records, assets):
    """Keep explicit links and reject competing inferred character identities."""
    from .character_profiles import db_asset_id

    profiles = {asset_key(a): db_asset_id(a) for a in assets if a.get('role') == 'character'}
    by_target = {}
    for row in records:
        if row.get('role') == 'character':
            for target in row['sourceObjectIds']:
                by_target.setdefault(target, []).append(row)
    rejected = set()
    for rows in by_target.values():
        explicit = [r for r in rows if r.get('origin') == 'explicit']
        identities = {profiles[r['assetKey']] for r in rows if profiles.get(r['assetKey'])}
        same_entity = len({r['entityId'] for r in rows}) == 1 and len(identities) <= 1
        same_profile = len(identities) == 1 and all(profiles.get(r['assetKey']) for r in rows)
        if same_entity or same_profile:
            continue
        explicit_profiles = {profiles[r['assetKey']] for r in explicit if profiles.get(r['assetKey'])}
        rejected.update(r['assetKey'] for r in rows if r.get('origin') != 'explicit'
                        and profiles.get(r['assetKey']) not in explicit_profiles)
    return [r for r in records if r['assetKey'] not in rejected]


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
        legacy = {asset_key(asset, legacy=True): asset_key(asset) for asset in assets}
        with self.db() as db:
            rows = db.execute('SELECT asset_key,data FROM asset_object_bindings WHERE scope=?', (scope,)).fetchall()
        records = {key: json.loads(data) for key, data in rows if key in wanted}
        for key, data in rows:
            if key in legacy:
                row = json.loads(data)
                if row.get('origin') == 'explicit':
                    records[legacy[key]] = {**row, 'assetKey': legacy[key], 'stableAssetKey': key}
        return compatible_character_bindings(list(records.values()), assets)

    def save(self, scope, records):
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            for record in records:
                # Existing confirmed links survive AI responses; an explicit user link can replace them.
                sql = ('INSERT INTO asset_object_bindings VALUES(?,?,?) ON CONFLICT(scope,asset_key) '
                       + ('DO UPDATE SET data=excluded.data' if record.get('origin') == 'explicit' else
                          "DO UPDATE SET data=excluded.data WHERE json_extract(asset_object_bindings.data,'$.origin')='automatic_cast'" if record.get('origin') == 'automatic_cast' else 'DO NOTHING'))
                key = record.get('stableAssetKey', record['assetKey']) if record.get('origin') == 'explicit' else record['assetKey']
                db.execute(sql, (scope, key, json.dumps(record, ensure_ascii=False)))


def _compatible(asset, source_ids, manifest):
    known = {o.get('id'): o for o in (manifest or {}).get('objects', []) if isinstance(o, dict)}
    if not isinstance(source_ids, list) or len(source_ids) != 1 or not isinstance(source_ids[0], str) or source_ids[0] not in known:
        return False
    obj = known[source_ids[0]]
    if obj.get('type') in ('CAMERA', 'LIGHT') or obj.get('role') == 'camera':
        return False
    kind = obj.get('kind')
    if asset.get('role') == 'object' and asset.get('purpose') == 'wear':
        return kind == 'human'
    return not (kind and ((asset.get('role') == 'character' and kind == 'prop')
                         or (asset.get('role') == 'object' and kind in ('human','bird','quadruped'))))


SCENE_ASSET_USE = {
    'character': ('cast',),
    'object': ('prop', 'wear'),
    'background': ('environment',),
}


def resolve_scene_asset_bindings(assets, subjects, *, saved=(), proposals=(), request='', match_labels=True,
                                 auto_assign_cast=False, role_order=()):
    """Validate selected reference usage while keeping each execution instance independent."""
    by_asset = {asset['id']: asset for asset in assets if asset.get('id') and asset.get('role') in SCENE_ASSET_USE}
    by_object = {row['id']: row for row in subjects}
    priority = {ident: index for index, ident in enumerate(dict.fromkeys([*role_order, *by_object]))}
    confirmed, issues = {}, []
    cast_assets, cast_objects = set(), set()
    declared_targets = {}
    for asset_id, asset in by_asset.items():
        if target := asset.get('sourceObjectId'):
            declared_targets[asset_id] = (target,)
        elif asset['role'] == 'object' and isinstance(asset.get('sourceObjectIds'), (list, tuple)):
            declared_targets[asset_id] = asset['sourceObjectIds']
    explicit_assets = declared_targets.keys()

    def candidate(row, origin):
        if not isinstance(row, dict):
            issues.append({'origin': origin, 'reason': 'invalid_binding'})
            return None
        asset_id, object_id = row.get('assetId'), row.get('objectId')
        if not isinstance(asset_id, str) or (object_id is not None and not isinstance(object_id, str)):
            issues.append({'origin': origin, 'reason': 'invalid_binding_ids'})
            return None
        asset = by_asset.get(asset_id)
        if asset is None:
            if origin != 'saved':
                issues.append({'assetId': asset_id, 'origin': origin, 'reason': 'asset_not_selected'})
            return None
        uses = SCENE_ASSET_USE[asset['role']]
        purpose = row.get('purpose') or asset.get('purpose') or uses[0]
        subject = by_object.get(object_id, {})
        kind = subject.get('kind')
        compatible = (kind in ('human', 'bird', 'quadruped') if purpose == 'cast' else
                      object_id is None or kind == 'prop' if purpose == 'environment' else
                      kind in ('human', 'prop') if purpose == 'wear' else kind == 'prop')
        if purpose not in uses or not compatible:
            issues.append({'assetId': asset_id, 'objectId': object_id, 'origin': origin, 'reason': 'invalid_target_or_purpose'})
            return None
        evidence = row.get('evidence', '')
        if origin == 'design' and (not isinstance(evidence, str) or not evidence.strip() or evidence not in request):
            issues.append({'assetId': asset_id, 'objectId': object_id, 'origin': origin, 'reason': 'missing_source_evidence'})
            return None
        return {'assetId': asset_id, 'objectId': object_id, 'purpose': purpose}

    def record(row):
        asset_id, object_id = row['assetId'], row['objectId']
        key = object_id, asset_id
        if key in confirmed:
            return
        if row['purpose'] == 'cast':
            if asset_id in cast_assets or object_id in cast_objects:
                issues.append({**row, 'reason': 'duplicate_cast_binding'})
                return
            cast_assets.add(asset_id)
            cast_objects.add(object_id)
        confirmed[key] = row

    for asset_id, targets in declared_targets.items():
        for target in targets:
            if row := candidate({'assetId': asset_id, 'objectId': target}, 'explicit'):
                record(row)
    explicit_objects = {row['objectId'] for row in confirmed.values() if row['purpose'] != 'wear'}
    saved_cast = []
    for row in saved:
        if (row := candidate(row, 'saved')) and row['assetId'] not in explicit_assets and (
                row['objectId'] not in explicit_objects or row['purpose'] == 'wear'):
            if row['purpose'] == 'cast':
                saved_cast.append(row)
            else:
                record(row)
    for row in sorted(saved_cast, key=lambda row: priority[row['objectId']]):
        record(row)

    if match_labels:
        from ..resources.scene_props import CATALOG

        catalog_roles = {alias.casefold(): role for role, (aliases, _) in CATALOG.items() for alias in aliases}

        def label_roles(names, *, words):
            tokens = set(names)
            if words:
                # Descriptive labels can end in a catalog name, e.g. a branded mug.
                for name in names:
                    # Asset labels may end with an inventory sequence number.
                    # Remove it only for catalog matching, never for exact name matches.
                    without_sequence = re.sub(r'[\s_-]*[0-9]+$', '', name)
                    tokens.add(without_sequence)
                    parts = re.findall(r'[^\W_]+', without_sequence)
                    if parts and parts[-1] in catalog_roles:
                        tokens.update(parts)
            return {catalog_roles[token] for token in tokens if token in catalog_roles}

        def matches_label(subject, labels, mode):
            names = {name.casefold().strip() for name in (subject['id'], subject.get('label') or '')}
            if mode == 'exact':
                return bool(names & labels)
            roles = label_roles(labels, words=mode == 'words')
            return len(roles) == 1 and roles == label_roles(names, words=mode == 'words')

        claimed_assets = explicit_assets | {row['assetId'] for row in confirmed.values()}
        claimed_objects = {row['objectId'] for row in confirmed.values()}
        for mode in ('exact', 'catalog', 'words'):
            candidates = {}
            for asset_id, asset in by_asset.items():
                if asset_id in claimed_assets or asset['role'] != 'object' or asset.get('purpose') == 'wear':
                    continue
                filename = Path(asset['name']).stem if isinstance(asset.get('name'), str) else ''
                labels = {name.casefold().strip()
                          for name in [asset.get('label') or filename, *(asset.get('aliases') or ())]
                          if isinstance(name, str) and name.strip()}
                matches = [subject['id'] for subject in subjects if subject.get('kind') == 'prop'
                           and matches_label(subject, labels, mode)]
                if len(matches) == 1 and matches[0] not in claimed_objects:
                    candidates.setdefault(matches[0], []).append(asset_id)
            for object_id, asset_ids in candidates.items():
                if len(asset_ids) == 1:
                    record({'assetId': asset_ids[0], 'objectId': object_id, 'purpose': 'prop'})
                else:
                    reason = 'ambiguous_exact_asset_labels' if mode == 'exact' else 'ambiguous_catalog_asset_labels'
                    issues.append({'objectId': object_id, 'reason': reason})
                claimed_assets.update(asset_ids)
                claimed_objects.add(object_id)

    occupied = {row['objectId'] for row in confirmed.values() if row['purpose'] != 'wear'}
    placed_assets = {row['assetId'] for row in confirmed.values() if row['purpose'] == 'prop'}
    options = {}
    for proposal in proposals:
        if row := candidate(proposal, 'design'):
            if row['assetId'] in explicit_assets or row['purpose'] == 'wear' and row['assetId'] in placed_assets:
                continue
            if row['purpose'] == 'wear':
                record(row)
            elif row['objectId'] not in occupied:
                options.setdefault(row['objectId'], {})[(row['assetId'], row['purpose'])] = row
    for object_id in sorted(options, key=lambda ident: priority.get(ident, len(priority))):
        rows = options[object_id]
        if len(rows) == 1:
            record(next(iter(rows.values())))
        else:
            issues.append({'objectId': object_id, 'reason': 'ambiguous_asset_candidates'})

    if auto_assign_cast:
        from .character_direction import previs_character_cast

        unused = [asset for ident, asset in by_asset.items()
                  if asset['role'] == 'character' and ident not in cast_assets and ident not in explicit_assets]
        available = [by_object[ident] for ident in priority if ident in by_object
                     and all(ident != row['objectId'] or row['purpose'] == 'wear' for row in confirmed.values())]
        if unused and available:
            automatic, _ = previs_character_cast(unused, available, request)
            for row in automatic:
                record({**row, 'purpose': 'cast'})

    return list(confirmed.values()), issues


def explicit_bindings(assets, manifest):
    records = []
    for asset in assets:
        sources = asset.get('sourceObjectIds') or ([asset['sourceObjectId']] if asset.get('sourceObjectId') else [])
        if sources and all(_compatible(asset, [source], manifest) for source in sources):
            source = sources[0]
            records.append({'assetKey':asset_key(asset), 'assetId':asset.get('id') or asset.get('assetId'),
                'stableAssetKey':asset_key(asset, legacy=True),
                'role':asset.get('role'), 'entityId':'native_' + source,
                'sourceObjectIds':list(dict.fromkeys(sources)), 'label':asset.get('label') or asset.get('name') or source,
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
                or type(confidence) not in (float,int) or not math.isfinite(confidence) or not 0 <= confidence <= 1
                or any(not isinstance(entity.get(k), str) or not entity[k].strip() for k in ('id','label','appearance'))):
            continue
        records.append({'assetKey':asset_key(asset), 'assetId':asset.get('id') or asset.get('assetId'),
            'role':asset.get('role'), 'entityId':entity['id'],
            **{k:deepcopy(entity[k]) for k in ('sourceObjectIds','label','appearance','confidence')}, 'origin':'model'})
    return [r for r in compatible_character_bindings(records, assets) if r['confidence'] >= .65]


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
    by_key = {r['assetKey']: r for r in compatible_character_bindings(records, assets)}
    result = {'cameraSummary':'Use the actual Blender layout camera for every frame.', 'entities':[]}
    report, by_object = [], {}
    for index, asset in enumerate(assets, 1):
        record = by_key.get(asset_key(asset))
        row = {'assetIndex':index, 'assetId':asset.get('id') or asset.get('assetId'),
               'linkStatus':'unresolved', 'spatialStatus':'missing_binding'}
        if asset.get('role') in ('background','environment'):
            row.update(linkStatus='linked', spatialStatus='environment_reference', source='registered_environment')
        elif record and record['sourceObjectIds'] and all(
                _compatible(asset, [source], manifest) for source in record['sourceObjectIds']):
            targets = record['sourceObjectIds']
            row.update(linkStatus='linked', spatialStatus='missing_measurement',
                       sourceObjectIds=deepcopy(targets), source=record['origin'])
            completed = 0
            for source in targets:
                samples = frame_samples([source], frames, manifest)
                if not samples:
                    continue
                if source in by_object:
                    by_object[source]['assetIndices'].append(index)
                    if record['appearance'] not in by_object[source]['appearance']:
                        by_object[source]['appearance'] += '; ' + record['appearance']
                else:
                    entity = {k:deepcopy(record[k]) for k in ('label','appearance','confidence')}
                    entity_id = record['entityId'] if len(targets) == 1 else 'native_' + source
                    entity.update(id=entity_id, sourceObjectIds=[source], assetIndices=[index],
                                  frames=samples, frameSource='blender')
                    result['entities'].append(entity)
                    by_object[source] = entity
                completed += 1
            if completed == len(targets):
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
        confirmed = [set(r['sourceObjectIds']) for r in linked if r]
        if confirmed:
            allowed = set.intersection(*confirmed)
            if not allowed:
                raise ValueError('하나의 매핑에 서로 다른 확정 객체 연결이 포함되었습니다: ' + str(entity.get('id')))
            current = entity.get('sourceObjectIds', [])
            if len(allowed) == 1:
                ids = list(allowed)
            elif len(current) == 1 and current[0] in allowed:
                ids = current
            else:
                raise ValueError('공유 에셋 참조에 개별 실행 객체 ID가 필요합니다: ' + str(entity.get('id')))
            if current != ids:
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
    from ..scene.object_union import PERSON_TYPES
    words={**PERSON_TYPES,'male':'male','female':'female','boy':'male','girl':'female',
           '남주인공':'male','여주인공':'female','남자주인공':'male','여자주인공':'female',
           '남학생':'male student','여학생':'female student','남선생님':'male teacher',
           '여선생님':'female teacher','선생님':'teacher','교사':'teacher','학생':'student',
           'teacher':'teacher','student':'student'}
    text=re.sub(r'\d+\s*대\s*', '', str(text).casefold())
    text=re.sub(r'[_-]', ' ',text)
    pattern=(r'(?<![a-z가-힣])('+ '|'.join(sorted(words,key=len,reverse=True))+
             r')(?=$|[^a-z가-힣]|(?:이다|입니다|이며|이고|이|가|은|는|을|를|에게|께|과|와|의|도|만|들)(?:$|[^a-z가-힣]))')
    return {part for m in re.finditer(pattern,text,re.I) for part in words[m[0].lower()].split()}


def character_gender(text):
    roles = character_role_terms(text) & {'male', 'female'}
    return next(iter(roles)) if len(roles) == 1 else None


def registered_character_gender(asset, *, panel=False, panel_label=None):
    if panel:
        return character_gender(panel_label)
    return (character_gender((asset.get('characterProfile') or {}).get('gender'))
            or character_gender(asset.get('label')))


def _subject_gender(subject):
    return character_gender(subject['id'] + ' ' + (subject.get('label') or ''))


def source_identity_subjects(subjects, request):
    """Complete role labels only from a uniquely named source declaration."""
    rows=deepcopy(subjects);changes=[];names={}
    for subject in rows:
        if subject.get('kind')!='human':continue
        for name in re.split(r'[\s/·,():：]+',subject.get('label','')):
            if len(name)>=2 and not character_role_terms(name):names.setdefault(name,set()).add(subject['id'])
    for subject in rows:
        if subject.get('kind')!='human':continue
        matches=[]
        for name,owners in names.items():
            if owners!={subject['id']}:continue
            pattern=r'(?<![A-Za-z가-힣])'+re.escape(name)+r'(?:은|는|이|가)\s*([^,.!\n]+)'
            for match in re.finditer(pattern,str(request or '')):
                clause=re.split(r'이며|이고|;|；',match[1],maxsplit=1)[0]
                roles=character_role_terms(clause)
                if roles:matches.append((match.start(),roles,match[0][:match.start(1)-match.start()+len(clause)]))
        if not matches:continue
        _,roles,evidence=max(matches,key=lambda m:m[0])
        if any(len(roles & axis)>1 for axis in ({'male','female'},{'teacher','student'})):continue
        previous=character_role_terms(subject['label'])
        if any(previous & axis and roles & axis and previous & axis != roles & axis
               for axis in ({'male','female'},{'teacher','student'})):continue
        missing=roles-previous
        if missing:
            before=subject['label'];subject['label']+=' / '+' '.join(sorted(missing))
            changes.append({'subject':subject['id'],'before':before,'after':subject['label'],
                            'reason':'source_declared_identity_role','sourceQuote':evidence})
    return rows,changes


def apply_execution_geometry(mapping, contract, frames, *, assets=(), request=''):
    """Link logical execution identities before image generation; never invent native IDs."""
    result=deepcopy(mapping)
    actors=[{'character_id':e['id'],'label':e.get('label',''),'source_object_ids':e.get('executionObjectIds',[]),
             'analysis_confidence':e.get('confidence',0)} for e in result.get('entities',[])]
    for actor,entity in zip(actors,result.get('entities',[])):
        registered=[assets[i-1] for i in entity.get('assetIndices',[])
                    if type(i) is int and 0<i<=len(assets) and assets[i-1].get('role')=='character']
        # Original per-person registration facts, never another image's identity or AI appearance.
        registered=[a for a in registered if a.get('characterLayout','single')=='single']
        actor['identity_description']='\n'.join(str(a.get(k) or '') for a in registered for k in ('label','appearance'))
    linked,report=resolve_character_links(actors,contract['execution']['subjects'],request=request)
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
            absent=(observed.get('rendered') is False or observed.get('inFront') is False or
                    observed.get('intersectsFrame') is False)
            if absent:
                if sample.get('visible') is not False or sample.get('bbox')!=[0,0,0,0]:
                    change={'index':sample['index'],'objectId':ids[0],'before':deepcopy(sample),
                            'reason':'measured_execution_out_of_frame_or_not_rendered',
                            'evidence':{k:observed.get(k) for k in ('rendered','inFront','intersectsFrame')}}
                    next(r for r in report if r['characterId']==entity['id']).setdefault('visibilityCorrections',[]).append(change)
                sample.update(visible=False,bbox=[0,0,0,0])
                entity['frameSource']='confirmed_execution_absence'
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
                    old_box = sample['bbox']
                    pixel = [1 / (frame.get(key) or 1000) for key in ('width', 'height')] * 2
                    if any(abs(old - new) > tolerance for old, new, tolerance in zip(old_box, clipped, pixel)):
                        change = {'index': sample['index'], 'objectId': ids[0],
                                  'beforeBBox': old_box[:], 'afterBBox': clipped[:],
                                  'reason': 'measured_execution_bounds_changed'}
                        next(r for r in report if r['characterId'] == entity['id']).setdefault(
                            'geometryCorrections', []).append(change)
                    sample['bbox']=clipped
                    entity['frameSource']='confirmed_execution_projection_with_image_visibility'
    return result,report


def bilingual_person_names(label):
    """Read explicitly paired Korean and romanized names from an identity label."""
    base = label.partition(' / ')[0].strip() if isinstance(label, str) else ''
    match = re.fullmatch(r'([^()（）]+?)\s*(?:\(([^()]+)\)|（([^（）]+)）)', base)
    if not match:
        return ()
    first, second = match[1].strip(), (match[2] or match[3]).strip()
    korean = r'[가-힣]{2,}(?:\s+[가-힣]+)*'
    latin = r"[A-Za-z]{2,}(?:[ '\-][A-Za-z]+)*"
    if (re.fullmatch(korean, first) and re.fullmatch(latin, second)
            or re.fullmatch(latin, first) and re.fullmatch(korean, second)):
        if not (character_role_terms(first) or character_role_terms(second)):
            return first, second
    return ()


def resolve_character_links(cast, subjects, object_links=None, *, request='', auto_assign=False, role_order=None, exact_only=False):
    """Resolve existing role links; optionally cast remaining compatible registrations."""
    from ..scene.object_union import _known_person
    identity_changes = []
    if any(not actor.get('source_object_ids') for actor in cast):
        subjects, identity_changes = source_identity_subjects(subjects, request)
    categories=character_role_terms
    def key(text):return ' '.join(re.sub(r'[_-]',' ',str(text)).casefold().split())
    known={s['id']:s for s in subjects};result=deepcopy(cast);report=[];proposals={}
    person_aliases = {s['id']: bilingual_person_names(s.get('label')) for s in subjects if s.get('kind') == 'human'}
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
        if not candidates:
            actor_names = {key(name) for value in labels for name in (value, *bilingual_person_names(value)) if name}
            candidates = [object_id for object_id, names in person_aliases.items()
                          if actor_names.intersection(key(name) for name in names)]
            if candidates:
                reason = 'bilingual_person_alias'
        confidence=actor.get('analysis_confidence',1)
        if not exact_only and not candidates and type(confidence) in (int,float) and math.isfinite(confidence) and confidence>=.65:
            role=categories(text);number=_known_person({'label':label})
            declared=categories(key(actor.get('identity_description','')))
            if role and role<=declared:
                role=declared
            if role:
                candidates=[s['id'] for s in subjects if s.get('kind')=='human'
                    and role <= categories(key(s['id']+' '+s.get('label','')))
                    and (number is None or _known_person(s)==number)]
            reason='unique_explicit_person_role'
            if declared and role==declared:
                reason='unique_registered_person_role'
            if role and not candidates:
                # Missing role detail is unknown, not contrary evidence. Require
                # a shared explicit trait and reject contradictions on known axes.
                # Full role matches above always take precedence over this fallback.
                axes=({'male','female'}, {'student','teacher'})
                def compatible(subject):
                    other=categories(key(subject['id']+' '+subject.get('label','')))
                    return (bool(role & other) and not any(
                        role & axis and other & axis and role & axis != other & axis for axis in axes))
                candidates=[s['id'] for s in subjects if s.get('kind')=='human' and compatible(s)
                    and (number is None or _known_person(s)==number)]
                if candidates: reason='compatible_explicit_role_missing_detail'
        registered_gender = actor.get('registered_gender')
        if registered_gender:
            candidates = [target for target in candidates
                          if _subject_gender(known[target]) in (None, registered_gender)]
        proposals[ident]=(candidates,reason)
    occupied={i for r in report if r['status']=='linked' for i in r['objectIds']}
    duplicates={i for i in occupied if sum(i in r.get('objectIds',[]) for r in report)>1}
    for row in report:
        if duplicates.intersection(row.get('objectIds',[])):
            row.update(status='unresolved',reason='conflicting_existing_references')
            next(a for a in result if a['character_id']==row['characterId'])['source_object_ids']=[]
    # A uniquely identified role reserves its slot before resolving remaining candidates.
    # Two singletons competing for the same slot remain unresolved; no order-based assignment.
    assignments={}
    while True:
        available={ident:[i for i in values[0] if i not in occupied] for ident,values in proposals.items()
                   if ident not in assignments and (values[1] != 'bilingual_person_alias' or len(values[0]) == 1)}
        singles={ident:ids[0] for ident,ids in available.items() if len(ids)==1}
        safe={ident:target for ident,target in singles.items() if list(singles.values()).count(target)==1}
        if not safe:break
        assignments.update(safe);occupied.update(safe.values())
    for actor in result:
        ident=actor['character_id']
        if ident not in proposals:continue
        candidates,reason=proposals[ident]
        unique=ident in assignments
        if unique:
            actor['source_object_ids']=[assignments[ident]]
            if not actor.get('label'):actor['label']=known[assignments[ident]].get('label') or assignments[ident]
        report.append({'characterId':ident,'status':'linked' if unique else 'unresolved',
                       'objectIds':[assignments[ident]] if unique else [],'candidates':candidates,'source':reason})
    if auto_assign:
        _assign_unclaimed_cast(result, subjects, report, role_order)
    for actor in result:
        for object_id in actor.get('source_object_ids',[]):
            subject=known.get(object_id,{})
            label=subject.get('label','')
            # Source-language labels preserve named dialogue ownership after
            # role matching. Ambiguous aliases remain sets in the vocal resolver.
            # Scene labels can pair a registry role with a multiword source name.
            # Keep both complete phrases so the original dialogue speaker can match.
            names = [label, *person_aliases.get(object_id, ()),
                     *re.split(r'\s*[–—]\s*|[ \t]+-[ \t]+', label),
                     *re.split(r'[\s/·,():：]+', label)]
            if numbered := _known_person(subject):
                gender, index = numbered
                names.append(f'{"여성" if gender == "female" else "남성"}{index}')
            actor['aliases']=list(dict.fromkeys([*actor.get('aliases',[]),
                *[name for name in names if isinstance(name,str) and len(name.strip())>=2]]))
    for row in report:
        evidence=[c for c in identity_changes if c['subject'] in row.get('objectIds',[])]
        if evidence:row['identityRecovery']=evidence
    return result,report


def casting_role_order(subjects, samples=()):
    """First measured appearance, then declared object order; never screen left/right."""
    first = {}
    for sample in samples:
        time = sample.get('time')
        if type(time) not in (int, float) or not math.isfinite(time):
            continue
        for row in sample.get('subjects', []):
            if (row.get('visible') is True or (row.get('rendered') is True
                    and row.get('inFront') is True and row.get('intersectsFrame') is True)):
                first[row['id']] = min(time, first.get(row['id'], time))
    return [s['id'] for _, s in sorted(enumerate(subjects),
        key=lambda item: (first.get(item[1]['id'], float('inf')), item[0])) if s.get('kind') in ('human', 'bird', 'quadruped')]


def _assign_unclaimed_cast(cast, subjects, report, role_order):
    """Intent assignment, not recognition: stable maximum compatible one-to-one casting."""
    by_id = {s['id']: s for s in subjects}
    order = list(dict.fromkeys([*(role_order or []), *by_id]))
    occupied = {i for row in report if row['status'] == 'linked' for i in row['objectIds']}
    occupied.update(i for row in report if row.get('reason') == 'conflicting_existing_references'
                    for i in row.get('objectIds', []))
    candidates, actors = {}, []
    for actor in cast:
        row = next(r for r in report if r['characterId'] == actor['character_id'])
        if (row['status'] == 'linked' or actor.get('casting_eligible') is False
                or row.get('reason') in ('invalid_existing_reference', 'conflicting_existing_references')
                or (row.get('source') in ('exact_role_label', 'bilingual_person_alias') and row.get('candidates'))):
            continue
        terms = set(actor.get('casting_roles') or character_role_terms(
            actor.get('label', '') + ' ' + actor.get('identity_description', '')))
        kind = actor.get('casting_kind') or ('human' if terms & {'male', 'female', 'student', 'teacher'} else None)
        # Unknown registration type never becomes an invented human/animal identity.
        if kind != 'human' or len(terms & {'male', 'female'}) > 1:
            continue
        gender = actor.get('registered_gender') or next(iter(terms & {'male', 'female'}), None)
        available = []
        for ident in order:
            subject = by_id.get(ident)
            if not subject or ident in occupied or subject.get('kind') != kind:
                continue
            other = _subject_gender(subject)
            if gender and other and gender != other:
                continue
            available.append(ident)
        actors.append(actor)
        if gender:
            available.sort(key=lambda ident: _subject_gender(by_id[ident]) != gender)
        candidates[actor['character_id']] = available

    def maximum(pool, allowed):
        owner = {}
        def visit(ident, seen):
            for target in candidates[ident]:
                if target not in allowed or target in seen:
                    continue
                seen.add(target)
                if target not in owner or visit(owner[target], seen):
                    owner[target] = ident
                    return True
            return False
        for actor in pool:
            visit(actor['character_id'], set())
        return len(owner)

    free = set(order) - occupied
    needed = maximum(actors, free)
    for index, actor in enumerate(actors):
        ident = actor['character_id']
        row = next(r for r in report if r['characterId'] == ident)
        for target in candidates[ident]:
            if target in free and 1 + maximum(actors[index+1:], free - {target}) >= needed:
                actor['source_object_ids'] = [target]
                actor['casting_source'] = 'automatic_compatible_order'
                actor['aliases'] = list(dict.fromkeys([*actor.get('aliases', []), target, by_id[target].get('label', target)]))
                row.update(status='linked', objectIds=[target], source='automatic_compatible_order',
                           identityVerified=False, assignmentKind='casting_intent', candidates=candidates[ident])
                free.remove(target)
                needed -= 1
                break


def apply_automatic_casting(mapping, assets, design, *, store=None, scope=None, role_order=None,
                            object_links=None, confirmed_bindings=(), request=''):
    """Persist casting intent in the existing binding table; visibility remains separate."""
    result = deepcopy(mapping)
    subjects = design.get('subjects', [])
    known = {s['id']: s for s in subjects}
    links = object_links or {}
    logical = lambda values: list(dict.fromkeys(links.get(i, i) for i in values))
    namespace = 'casting:' + hashlib.sha256(str(scope).encode()).hexdigest() if scope else None
    saved = {r['assetKey']: r for r in store.load(namespace, assets)} if store and namespace else {}
    confirmed = {r['assetKey']: r for r in confirmed_bindings if r.get('origin') == 'explicit'
                 or (r.get('observationVersion') == 2 and r.get('appearanceStatus') == 'verified')}
    explicit_targets = {links.get(a['sourceObjectId'], a['sourceObjectId']) for a in assets if a.get('sourceObjectId')}
    explicit_targets.update(links.get(i, i) for r in confirmed.values() for i in r.get('sourceObjectIds', []))
    explicit_targets.update(links.get(i, i) for r in saved.values() if r.get('origin') == 'explicit'
                            for i in r.get('sourceObjectIds', ()))
    explicit_sources = {'registered_explicit', 'confirmed_explicit', 'saved_explicit'}
    actors, entity_assets, basis = [], {}, {}
    for entity in result.get('entities', []):
        indices = entity.get('assetIndices', [])
        if not indices or not all(type(i) is int and 0 < i <= len(assets) and assets[i-1].get('role') == 'character' for i in indices):
            continue
        registered = [assets[i-1] for i in indices]
        explicit = logical([a['sourceObjectId'] for a in registered if a.get('sourceObjectId')])
        confirmed_rows = [confirmed[asset_key(a)] for a in registered if asset_key(a) in confirmed]
        stored_rows = [saved[asset_key(a)] for a in registered if asset_key(a) in saved]
        source = 'model_reference'
        given = logical(entity.get('executionObjectIds') or entity.get('sourceObjectIds') or [])
        if explicit:
            given, source = explicit, 'registered_explicit'
        elif confirmed_rows:
            given = logical([i for r in confirmed_rows for i in r.get('sourceObjectIds', [])])
            source = 'confirmed_explicit' if any(r.get('origin') == 'explicit' for r in confirmed_rows) else 'confirmed_reference'
        elif stored_rows:
            ids = logical([i for r in stored_rows for i in r.get('sourceObjectIds', [])])
            user_link = any(r.get('origin') == 'explicit' for r in stored_rows)
            if user_link or (len(ids) == 1 and ids[0] in known and ids[0] not in explicit_targets):
                given, source = ids, 'saved_explicit' if user_link else 'saved_casting_assignment'
            else:
                given = []
        if source == 'model_reference' and (any(i not in known for i in given) or any(i in explicit_targets for i in given)):
            given = []
        label = ' '.join(dict.fromkeys(a.get('label') or '' for a in registered)).strip() or entity.get('label', '')
        description = ' '.join(str(a.get('appearance') or '') for a in registered)
        registered_genders = {gender for asset in registered if (gender := registered_character_gender(asset))}
        gender = next(iter(registered_genders)) if len(registered_genders) == 1 else None
        roles = character_role_terms(re.sub(r'\d+\s*대\s*(?:초(?:반)?|중(?:반)?|후(?:반)?)?\s*', '', label + ' ' + description))
        if gender:
            roles = (roles - {'male', 'female'}) | {gender}
        rejected = bool(gender and source not in explicit_sources and any(
            target in known and _subject_gender(known[target]) not in (None, gender) for target in given))
        if rejected:
            # Discard generated and cached role hints together so later geometry
            # lookup cannot revive the same incompatible assignment.
            given, source = [], 'incompatible_cast_reassigned'
            entity['sourceObjectIds'] = []
            entity.pop('executionObjectIds', None)
        actor = {'character_id': entity['id'], 'label': label, 'source_object_ids': given,
                 'aliases': [] if rejected else [entity.get('label', '')],
                 'identity_description': description, 'appearance_authority': 'registered_asset',
                 'registered_gender': gender, 'casting_roles': sorted(roles),
                 'analysis_confidence': entity.get('confidence', 0)}
        actors.append(actor)
        entity_assets[entity['id']] = registered
        basis[entity['id']] = source
    # Conflicting *unconfirmed* model proposals do not reserve all the casting slots.
    proposed = [tuple(a['source_object_ids']) for a in actors]
    for actor in actors:
        ids = tuple(actor['source_object_ids'])
        if basis[actor['character_id']] == 'model_reference' and ids and proposed.count(ids) > 1:
            actor['source_object_ids'] = []
    actors.sort(key=lambda actor: min((a.get('sourceIndex') if type(a.get('sourceIndex')) is int else assets.index(a)+1)
                                    for a in entity_assets[actor['character_id']]))
    kwargs = {'auto_assign': True, 'role_order': role_order}
    resolved, report = resolve_character_links(actors, subjects, links, request=request, **kwargs)
    by_actor = {a['character_id']: a for a in resolved}
    records = []
    for entity in result.get('entities', []):
        actor = by_actor.get(entity['id'])
        if not actor:
            continue
        if len(actor.get('source_object_ids', [])) != 1:
            entity.pop('executionObjectIds', None)
            continue
        ids = actor['source_object_ids']
        row = next(r for r in report if r['characterId'] == entity['id'])
        if basis[entity['id']] in ('saved_casting_assignment', 'incompatible_cast_reassigned'):
            row['source'] = basis[entity['id']]
        entity['executionObjectIds'] = ids[:]
        entity['appearanceAuthority'] = 'registered_asset'
        entity['castingAssignment'] = {'source': row['source'], 'kind': 'casting_intent', 'identityVerified': False}
        for asset in entity_assets[entity['id']]:
            records.append({'assetKey': asset_key(asset), 'assetId': asset.get('id') or asset.get('assetId'),
                'stableAssetKey': asset_key(asset, legacy=True),
                'role': 'character', 'entityId': entity['id'], 'sourceObjectIds': ids[:],
                'origin': 'explicit' if basis[entity['id']] in explicit_sources else 'automatic_cast',
                'assignmentSource': row['source'], 'appearanceStatus': 'unverified'})
    if store and namespace and records:
        store.save(namespace, records)
    return result, report
