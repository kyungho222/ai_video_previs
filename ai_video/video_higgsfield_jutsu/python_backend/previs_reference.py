"""Reuse stored design data without a camera-analysis AI request."""
import json
import math
import hashlib
from copy import deepcopy


def _contract_json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)


_TABLE_KEYS = {'@columns', '@rows', '@dict', '@missing', '@schemas', '@data', '@row', '@list'}


def _pack_execution_data(value):
    """Lossless JSON row tables: preserve samples, strings, precision and absence."""
    if isinstance(value, dict):
        items = {key:_pack_execution_data(item) for key,item in value.items()}
        return {'@dict':list(items.items())} if _TABLE_KEYS.intersection(value) else items
    if not isinstance(value, list):
        return value
    packed = [_pack_execution_data(item) for item in value]
    if len(value) < 2 or not all(isinstance(item,dict) and not _TABLE_KEYS.intersection(item) for item in value):
        return packed
    fields = sorted({key for item in value for key in item})
    table = {'@columns':fields, '@rows':[
        [item[key] if key in item else {'@missing':True} for key in fields] for item in packed]}
    return table if len(_contract_json(table)) < len(_contract_json(packed)) else packed


def _pack_execution_records(value):
    """Share repeated dictionary schemas even across singleton object lists."""
    from collections import Counter
    counts = Counter()
    def count(item):
        if isinstance(item, dict):
            if not _TABLE_KEYS.intersection(item):
                counts[tuple(sorted(item))] += 1
            for child in item.values():
                count(child)
        elif isinstance(item, list):
            for child in item:
                count(child)
    count(value)
    schemas = [list(keys) for keys,n in sorted(counts.items())
               if n>1 and (n-1)*len(_contract_json(list(keys))) > n*12+20]
    indices = {tuple(keys):i for i,keys in enumerate(schemas)}
    def pack(item):
        if isinstance(item,list):
            children = [pack(child) for child in item]
            return {'@list':children} if item and item[0]=='@' else children
        if not isinstance(item,dict):
            return item
        if _TABLE_KEYS.intersection(item):
            return {'@dict':[[key,pack(child)] for key,child in item.items()]}
        keys = tuple(sorted(item))
        if keys in indices:
            return ['@',indices[keys],*[pack(item[key]) for key in keys]]
        return {key:pack(child) for key,child in item.items()}
    return {'@schemas':schemas,'@data':pack(value)}


def _unpack_execution_data(value, _schemas=()):
    """Verify the model-facing representation against its original Python facts."""
    if isinstance(value, list):
        if len(value)>=2 and value[0]=='@' and type(value[1]) is int and _schemas:
            return {key:_unpack_execution_data(item,_schemas) for key,item in zip(_schemas[value[1]],value[2:])}
        return [_unpack_execution_data(item, _schemas) for item in value]
    if not isinstance(value, dict):
        return value
    if set(value)=={'@dict'}:
        return {key:_unpack_execution_data(item, _schemas) for key,item in value['@dict']}
    if set(value)=={'@list'}:
        return [_unpack_execution_data(item,_schemas) for item in value['@list']]
    if set(value)=={'@schemas','@data'}:
        return _unpack_execution_data(value['@data'], value['@schemas'])
    if set(value)=={'@row'}:
        index, values = value['@row']
        return {key:_unpack_execution_data(item,_schemas) for key,item in zip(_schemas[index],values)}
    if set(value)=={'@columns','@rows'}:
        return [{key:_unpack_execution_data(item,_schemas) for key,item in zip(value['@columns'],row)
                 if item != {'@missing':True}} for row in value['@rows']]
    return {key:_unpack_execution_data(item,_schemas) for key,item in value.items()}


def verify_execution_contract(contract):
    """Reject mutation, non-finite numbers and forged/missing pins before submission."""
    if not isinstance(contract, dict) or contract.get('version') != 1:
        raise ValueError('프리비즈 실행 기준 버전이 올바르지 않습니다.')
    body = {key: value for key, value in contract.items() if key != 'sha256'}
    digest = hashlib.sha256(_contract_json(body).encode()).hexdigest()
    if digest != contract.get('sha256'):
        raise ValueError('확정된 프리비즈 실행 정보가 변경됐습니다. 새 요청으로 생성하세요.')
    return contract


def verify_execution_source(contract, source, source_identity):
    verify_execution_contract(contract)
    current = build_execution_contract(source, source_identity)
    if not current or any(current[key] != contract[key] for key in
                          ('sourceIdentity', 'sourceRevision', 'execution', 'duration', 'samples', 'deferred', 'contactValidation')):
        raise ValueError('선택한 프리비즈의 실행 데이터가 확정 이후 변경됐습니다.')
    return contract


def derive_execution_object_links(object_ids, manifest):
    """Resolve exported mesh IDs only through explicit parent IDs, never names/order."""
    known = set(object_ids)
    parents = {obj['id']:obj.get('parentId') for obj in (manifest or {}).get('objects', []) if isinstance(obj,dict) and isinstance(obj.get('id'),str)}
    result = {ident:ident for ident in known}
    for ident in parents:
        node, seen = ident, set()
        while node not in known and node in parents and node not in seen:
            seen.add(node)
            node = parents[node]
        if node in known:
            result[ident] = node
    return result


def build_execution_contract(source, source_identity, *, cast=(), object_links=None):
    """Freeze executed data, never replace missing measurements with authored claims."""
    design = (source or {}).get('sceneDesign')
    if not isinstance(design, dict) or not design.get('subjects') or not design.get('scenes'):
        return None  # Uploaded MP4s have no native IDs; do not manufacture them.
    source_job = source.get('id') or source.get('jobId')
    selected_job = (source_identity.get('source') or {}).get('jobId')
    if source_job and selected_job and source_job != selected_job:
        raise ValueError('선택한 프리비즈 MP4와 실행 정보의 작업 ID가 다릅니다.')
    design = deepcopy(design)
    ids = [s.get('id') for s in design['subjects']]
    if any(not isinstance(i, str) or not i for i in ids) or len(ids) != len(set(ids)):
        raise ValueError('실행 객체 ID가 누락되거나 중복됐습니다.')
    duration = design['scenes'][-1]['end']
    if type(duration) not in (int, float) or not math.isfinite(duration) or duration <= 0:
        raise ValueError('실행 시간 범위가 올바르지 않습니다.')
    from .scene_contract import validate_scene
    validate_scene(design, duration)
    runtime = ((source or {}).get('serverSceneCorrection') or {}).get('runtime') or {}
    composition = runtime.get('screenComposition') or {}
    measured = deepcopy(composition.get('samples', []))
    sample_corrections = []
    previous = -1
    initial = {}
    def vector(value, size):
        return isinstance(value, list) and len(value) == size and all(type(v) in (int, float) and math.isfinite(v) for v in value)
    for row in measured:
        time = row.get('time')
        if (type(time) not in (int, float) or not math.isfinite(time) or
                not 0 <= time < duration or time < previous or
                type(row.get('shot')) is not int or not 0 <= row['shot'] < len(design['scenes'])):
            raise ValueError('실행 표본의 시간·장면 순서가 올바르지 않습니다.')
        shot = design['scenes'][row['shot']]
        # Exported sample times are rounded to six decimals; retain their values unchanged.
        if not shot['start']-1e-6 <= time < shot['end']+1e-6:
            from .resources.scene_motion import execution_shot_index
            frame = row.get('frame')
            actual_time = (frame-1)/24 if type(frame) is int and frame >= 1 else None
            actual_shot = execution_shot_index(design, actual_time) if actual_time is not None else None
            # Legacy capture labelled the floored start frame as the next shot.
            # Repair only this proven adjacent boundary case, never arbitrary IDs/times.
            if (composition.get('source') == 'evaluated_blender_geometry'
                    and actual_shot == row['shot']-1
                    and abs(time-actual_time) <= 1e-6
                    and frame == int(shot['start']*24)+1
                    and 0 < shot['start']-actual_time < 1/24+1e-6
                    and abs(design['scenes'][actual_shot]['end']-shot['start']) <= 1e-6):
                sample_corrections.append({'kind':'legacy_boundary_shot', 'frame':frame,
                    'time':time, 'originalShot':row['shot'], 'correctedShot':actual_shot,
                    'declaredRange':[shot['start'],shot['end']], 'evidence':'24fps_frame_time'})
                row['shot'] = actual_shot
            else:
                raise ValueError('실행 표본이 해당 장면의 시간 범위를 벗어났습니다. ' +
                    _contract_json({'time':time,'frame':frame,'shot':row['shot'],
                                    'allowedRange':[shot['start'],shot['end']]}))
        previous = time
        camera = row.get('camera') or {}
        if (not vector(camera.get('position'), 3) or not vector(camera.get('rotation'), 3)
                or type(camera.get('lens')) not in (int, float) or not math.isfinite(camera['lens']) or camera['lens'] <= 0):
            raise ValueError('실행 카메라 좌표·회전·렌즈 측정값이 올바르지 않습니다.')
        seen = set()
        for obj in row.get('subjects', []):
            ident = obj.get('id')
            if ident not in ids or ident in seen:
                raise ValueError('실행 표본에 원본에 없는 객체 ID 또는 중복 ID가 있습니다.')
            seen.add(ident)
            box = obj.get('bbox')
            if box is not None and (not vector(box, 4) or not box[0] < box[2] or not box[1] < box[3]):
                raise ValueError('실행 bbox는 비어 있지 않은 normalized xyxy 좌표여야 합니다.')
            if 'worldPosition' in obj and not vector(obj['worldPosition'], 3):
                raise ValueError('실행 객체의 실제 위치는 유한한 XYZ 좌표여야 합니다.')
            if 'worldYaw' in obj and (type(obj['worldYaw']) not in (int, float) or not math.isfinite(obj['worldYaw'])):
                raise ValueError('실행 객체의 실제 방향은 유한한 각도여야 합니다.')
            obj['projectionPresence'] = ('hidden' if obj.get('rendered') is False else
                'in_frame' if obj.get('inFront') is True and box is not None and obj.get('intersectsFrame') is True else
                'offscreen' if obj.get('inFront') is True and box is not None and obj.get('intersectsFrame') is False else 'unknown')
            if time <= 1e-6:
                initial.setdefault(ident, deepcopy(obj))
    bindings = []
    for character in cast:
        native_ids = character.get('source_object_ids') or []
        linked = list(dict.fromkeys((object_links or {}).get(i, i) for i in native_ids))
        if any(i not in ids for i in linked):
            raise ValueError('캐릭터 연결에 실행 원본에 없는 객체 ID가 있습니다.')
        bindings.append({'characterId': character['character_id'], 'objectIds': linked,
                         'nativeObjectIds': native_ids,
                         'assetIds': list(dict.fromkeys(r['asset_id'] for r in character.get('asset_refs', []))),
                         'assetRefs': deepcopy(character.get('asset_refs', [])),
                         'status': 'linked' if linked else 'unresolved'})
    deferred = [deepcopy(r) for r in ((source or {}).get('intentQuality') or {}).get('requirements', [])
                if r.get('stage') == 'final' or r.get('status') not in ('implemented', 'matched', 'verified')]
    contract = {'version': 1, 'sourceIdentity': deepcopy(source_identity), 'duration': duration,
                'sourceRevision': {k:source[k] for k in ('sceneId','version') if k in source},
                'conventions': {'world':'Blender XYZ; +Z up', 'screenBBox':'normalized xyxy; viewer top-left; unclamped',
                                'yaw':'degrees about +Z; local +Y is front', 'time':'source logical seconds'},
                'execution': design, 'samples': measured, 'initialState': initial, 'bindings': bindings,
                'sampleCorrections':sample_corrections,
                'deferred': deferred, 'status': 'measured' if measured else 'unverified',
                'limitations': ['Projection is not proof of visibility or contact.',
                               'Joint/physical state is measured only where present; absent evidence is unknown.']}
    contacts = deepcopy((runtime.get('screenComposition') or {}).get('contactValidation') or {})
    contract['contactValidation'] = contacts
    contract['deferred'].extend({'kind':'contact', **row, 'stage':'previs', 'purpose':'structure', 'reason':'previs_contact_not_confirmed'}
                                for row in contacts.get('checks',[]) if row.get('status') != 'observed')
    contract['sha256'] = hashlib.sha256(_contract_json(contract).encode()).hexdigest()
    return contract


def execution_contract_prompt(contract, output_duration, *, compact=True, record_tables=True):
    """Deterministic compact projection; fixed core facts never pass through AI rewriting."""
    verify_execution_contract(contract)
    if type(output_duration) not in (int, float) or not math.isfinite(output_duration) or output_duration <= 0:
        raise ValueError('최종 영상 길이가 올바르지 않습니다.')
    scale = output_duration / contract['duration']
    def seconds(t): return round(t * scale, 6)
    design = contract['execution']
    actors = []
    for subject in design['subjects']:
        measured = contract['initialState'].get(subject['id'], {})
        actors.append({'id': subject['id'], 'kind': subject['kind'], 'label': subject['label'],
                       'rootScale':subject['size'],
                       'initial': {k: measured[k] for k in ('worldPosition', 'worldYaw', 'worldBounds', 'state', 'bbox', 'rendered', 'projectionPresence') if k in measured},
                       **({'unmeasuredInitial': {k: subject[k] for k in ('position', 'yaw')}}
                          if 'worldPosition' not in measured or 'worldYaw' not in measured else {})})
    shots = [{'t': [seconds(s['start']), seconds(s['end'])], 'camera': s['camera']} for s in design['scenes']]
    actions = [{**{k: t[k] for k in ('subject', 'action', 'position', 'yaw', 'target', 'channel') if k in t},
                't': [seconds(t['start']), seconds(t['end'])]} for t in design.get('tracks', [])]
    for action in actions:
        if action.get('channel') in ('gesture', 'vocal'):
            action.pop('position', None)
            action.pop('yaw', None)
            action['rootMotion'] = False
        elif 'position' in action:
            end_time = action['t'][1] / scale
            frames = [row for row in contract['samples'] if abs(row['time']-end_time) <= 1/24+1e-6]
            endpoints = [(abs(row['time']-end_time), obj) for row in frames for obj in row.get('subjects', [])
                         if obj['id']==action['subject'] and 'worldPosition' in obj]
            if endpoints:
                obj = min(endpoints, key=lambda item:item[0])[1]
                action['position'] = obj['worldPosition']
                if 'worldYaw' in obj:
                    action['yaw'] = obj['worldYaw']
                action['endpointEvidence'] = 'evaluated_blender_geometry'
            else:
                action['endpointEvidence'] = 'unmeasured_execution_intent'
    samples = []
    previous_camera, previous_objects = None, {}
    for row in contract['samples']:
        value = {'t': seconds(row['time']), 'shot': row['shot'], 'objects': []}
        if row['camera'] != previous_camera:
            value['camera'] = row['camera']
            previous_camera = row['camera']
        for obj in row.get('subjects', []):
            current = {k: obj[k] for k in ('bbox', 'inFront', 'intersectsFrame', 'rendered',
                                          'worldPosition', 'worldYaw', 'worldBounds', 'contacts', 'ownership', 'projectionPresence') if k in obj}
            if 'state' in obj:
                current['state'] = {k:v for k,v in obj['state'].items() if k != 'phase'}
            before = previous_objects.get(obj['id'], {})
            changes = {k:v for k,v in current.items() if k not in before or before[k] != v}
            if changes:
                value['objects'].append({'id':obj['id'], **changes})
            previous_objects[obj['id']] = current
        samples.append(value)
    details = [r for r in contract['deferred'] if r.get('stage')=='final' or r.get('purpose')=='presentation']
    unresolved = [r for r in contract['deferred'] if r not in details]
    data = {'sha256': contract['sha256'], 'seconds': output_duration, 'objects': actors, 'shots': shots,
            'objectCountInScene':len(design['subjects']),
            'humanCountInScene':sum(s['kind']=='human' for s in design['subjects']),
            'sourceRevision': contract['sourceRevision'],
            'conventions': {**contract['conventions'], 'time':'output seconds; already scaled once'},
            'actions': actions, 'measuredSamples': samples, 'assetBindings': contract['bindings'],
            'deferredDetails': details, 'unresolvedCoreRequirements': unresolved,
            'sampleEncoding': 'delta; omitted fields retain previous measured values'}
    header = ('CONFIRMED PREVIS EXECUTION — do not redesign\n'
            'Keep IDs, cast, measured opening visibility/pose, relative staging, travel, action order, '
            'contacts and camera targets/framing/motion/cut times. Measured samples override authored '
            'coordinates, including for locked cameras and solo shots. Projection is not occlusion proof. '
            'Between samples preserve the recorded paths and state; never mirror, swap actors or reset props. '
            'objects.id is the execution object ID; scene counts include offscreen/hidden objects, not opening-frame visibility. '
            'assetBindings maps characterId and assetRefs to those objectIds. '
            'nativeObjectIds are mesh provenance, not additional actors. rootScale is a proxy scale, not final anatomy. '
            'Only explicit user changes may override the affected facts. Improve appearance, joints, fingers, '
            'Repeated original scene prose is context, not a new structural revision. '
            'expression, lighting and audio; deferredDetails are unconfirmed/final-only intent, not evidence '
            'that the previs implemented them. Never render IDs, coordinates or JSON as on-screen text. '
            'unresolvedCoreRequirements retain unfulfilled user intent for review; do not treat them as '
            'permission to replace confirmed structure. Structural changes need an explicit user revision. '
            'This is generative guidance, not a hard provider controller.\n')
    body = _contract_json(data)
    # Small prompts retain their existing readable representation. Larger ones
    # use reversible tables, never truncation, resampling or numeric rounding.
    if compact and len(body) >= 12000:
        packed = _pack_execution_data(data)
        if record_tables:
            records = _pack_execution_records(data)
            if len(_contract_json(records))+150 < len(_contract_json(packed)):
                packed = records
        if _contract_json(_unpack_execution_data(packed)) != body:
            raise ValueError('확정 연출 표 직렬화의 원본 복원 검증에 실패했습니다.')
        table_rule = ('TABLE ENCODING: @columns are exact field names; each @rows entry is one ordered record. '
                      'Nested tables use the same rule. {"@missing":true} means an absent field, not null. '
                      '@dict escapes literal reserved keys as [key,value] pairs. Expand these tables before '
                      'interpreting direction; all IDs, values and timestamps are unchanged.\n')
        if set(packed)=={'@schemas','@data'}:
            table_rule = ('RECORD ENCODING: @schemas lists ordered field names; ["@",i,value1,value2,...] is a record '
                          'using @schemas[i]. @data is the scene. Expand nested records with the same schemas. '
                          '@dict escapes literal reserved keys as [key,value] pairs; @list escapes a literal array. All records, IDs, exact values '
                          'and timestamps are preserved; expand before interpreting direction.\n')
        packed_body = _contract_json(packed)
        if len(table_rule)+len(packed_body) < len(body):
            return header + table_rule + packed_body
    return header + body


def opening_contract_prompt(contract):
    if not contract:
        return ''
    verify_execution_contract(contract)
    first = next((r for r in contract['samples'] if r['time'] <= 1e-6), None)
    return ('CONFIRMED OPENING ONLY: retain the source first-frame targets, pose, placement, '
            'framing and observed occlusion. Do not expose offscreen objects or borrow a later shot. '
            'Projection alone does not prove visibility.\n' + _contract_json({
                'settingContextOnly': contract['execution']['description'],
                'cameraIntent': contract['execution']['scenes'][0]['camera'],
                'measuredOpening': first, 'initialState': contract['initialState']}))


def compare_execution_observations(contract, observations, *, output_duration, sampled_times):
    """Compare source-linked visual observations; never turn empty coverage into success."""
    if not contract:
        return {'status': 'unverified', 'issues': [], 'checked': 0, 'reason': 'native_execution_unavailable'}
    verify_execution_contract(contract)
    if type(output_duration) not in (int, float) or not math.isfinite(output_duration) or output_duration <= 0:
        raise ValueError('검증 영상 길이가 올바르지 않습니다.')
    issues, checked, unknown = [], 0, []
    frames_checked, shots_checked = set(), set()
    ids = {s['id'] for s in contract['execution']['subjects']}
    for row in observations:
        if not isinstance(row, dict):
            unknown.append({'reason': 'invalid_observation_shape'})
            continue
        time = row.get('time')
        if (type(time) not in (int, float) or not math.isfinite(time) or
                not any(abs(time - t) <= .02 for t in sampled_times)):
            unknown.append({'reason': 'observation_not_a_supplied_frame'})
            continue
        source_time = time * contract['duration'] / output_duration
        frames = contract['samples']
        if not frames:
            unknown.append({'reason': 'no_measured_source_frame', 'time': time})
            continue
        sample = min(frames, key=lambda s: abs(s['time'] - source_time))
        if abs(sample['time'] - source_time) > .125:
            unknown.append({'reason': 'no_time_aligned_source_measurement', 'time': time})
            continue
        shot = contract['execution']['scenes'][sample['shot']]
        expected = {o['id']: o for o in sample['subjects']}
        if (any(row.get(k) is not None and row.get(k) not in ('close','medium','full','wide','unknown')
                for k in ('framing','sourceFraming')) or not isinstance(row.get('objects',[]),list)):
            unknown.append({'reason':'invalid_observation_fields', 'time':time})
            continue
        actual, invalid = {}, False
        for obj in row.get('objects', []):
            if not isinstance(obj, dict):
                invalid = True
                break
            box = obj.get('bbox')
            if (not isinstance(obj.get('id'),str) or obj.get('id') not in ids or obj.get('id') in actual or
                    type(obj.get('visible')) is not bool or
                    type(obj.get('confidence')) not in (int, float) or not 0 <= obj['confidence'] <= 1 or
                    not isinstance(box, list) or len(box) != 4 or
                    any(type(x) not in (int, float) or not math.isfinite(x) for x in box) or
                    (obj.get('visible') and not (box[0] < box[2] and box[1] < box[3])) or
                    (obj.get('visible') is False and any(v != 0 for v in box))):
                invalid = True
                break
            actual[obj['id']] = obj
        if invalid:
            unknown.append({'reason': 'invalid_object_observation', 'time': time})
            continue
        certain = {i: o for i, o in actual.items() if o.get('visible') is True and o['confidence'] >= .8}
        if not certain:
            unknown.append({'reason': 'identity_or_visibility_uncertain', 'time': time})
            continue
        for ident in certain:
            source_obj = expected.get(ident, {})
            if source_obj.get('projectionPresence') in ('hidden','offscreen'):
                checked += 1
                issues.append({'kind': 'unexpected_exposure', 'time': time, 'object': ident})
            elif source_obj.get('projectionPresence') in (None,'unknown'):
                unknown.append({'reason':'source_projection_presence_unknown','time':time,'object':ident})
        # Compare the paired source image, not a framing label that the renderer may have missed.
        source_framing = row.get('sourceFraming')
        framing_known = source_framing not in (None, 'unknown') and row.get('framing') not in (None, 'unknown')
        if framing_known:
            checked += 1
            if row['framing'] != source_framing:
                issues.append({'kind': 'camera_framing', 'time': time, 'expected': source_framing, 'actual': row['framing']})
        targets = row.get('targetIds')
        source_targets = row.get('sourceTargetIds')
        targets_known = (isinstance(targets, list) and targets and all(isinstance(i,str) and i in certain for i in targets)
                         and isinstance(source_targets, list) and source_targets and all(isinstance(i,str) and i in ids for i in source_targets))
        if targets_known:
            checked += 1
            if set(targets) != set(source_targets):
                issues.append({'kind': 'camera_target', 'time': time, 'expected': source_targets, 'actual': targets})
        if framing_known and targets_known:
            frames_checked.add(time)
            shots_checked.add(sample['shot'])
        else:
            unknown.append({'reason':'paired_camera_observation_incomplete', 'time':time})
        ordered = sorted(i for i in certain if expected.get(i, {}).get('bbox'))
        for index, a in enumerate(ordered):
            for b in ordered[index+1:]:
                ea, eb = expected[a]['bbox'], expected[b]['bbox']
                aa, ab = certain[a]['bbox'], certain[b]['bbox']
                before = (eb[0] + eb[2] - ea[0] - ea[2]) / 2
                after = (ab[0] + ab[2] - aa[0] - aa[2]) / 2
                reversed_x = abs(before) > .06 and abs(after) > .06 and before * after < 0
                if abs(before) > .06 and abs(after) > .06:
                    checked += 1
                    if reversed_x:
                        issues.append({'kind': 'relative_order', 'time': time, 'objects': [a, b]})
                expected_y = (eb[1]+eb[3]-ea[1]-ea[3])/2
                actual_y = (ab[1]+ab[3]-aa[1]-aa[3])/2
                norm_before, norm_after = math.hypot(before,expected_y), math.hypot(after,actual_y)
                if not reversed_x and norm_before > .15 and norm_after > .15:
                    checked += 1
                    if (before*after+expected_y*actual_y)/(norm_before*norm_after) < .5:
                        issues.append({'kind':'relative_layout', 'time':time, 'objects':[a,b]})
        for ident, obj in certain.items():
            wanted = [t for t in contract['execution'].get('tracks', [])
                      if t['subject'] == ident and t['start']+.15 <= source_time < t['end']-.15]
            if obj.get('action') not in (None, 'unknown') and wanted:
                checked += 1
                if obj['action'] not in {t['action'] for t in wanted}:
                    issues.append({'kind': 'action_order', 'time': time, 'object': ident,
                                   'expected': [t['action'] for t in wanted], 'actual': obj['action']})
    covered = (checked > 0 and not unknown and len(shots_checked)==len(contract['execution']['scenes'])
               and len(frames_checked)>=min(8,len(sampled_times)))
    missing_shots = sorted(set(range(len(contract['execution']['scenes'])))-shots_checked)
    reasons = []
    if not observations:
        reasons.append('observations_missing')
    if checked == 0:
        reasons.append('no_comparable_execution_evidence')
    if unknown:
        reasons.append('observation_evidence_incomplete')
    if missing_shots:
        reasons.append('shot_coverage_incomplete')
    if len(frames_checked) < min(8,len(sampled_times)):
        reasons.append('frame_coverage_incomplete')
    # A positive result is scoped to supplied samples, never to every frame or calibrated 3D.
    return {'status': 'violated' if issues else 'matched_samples' if covered else 'unverified', 'issues': issues, 'checked': checked,
            'unknown': unknown, 'sampledMatches': checked - len(issues), 'contractSha256': contract['sha256'],
            'incompleteReasons':reasons,
            'coverageDetails':{'requiredFrames':min(8,len(sampled_times)), 'comparedFrames':len(frames_checked),
                'requiredShots':len(contract['execution']['scenes']), 'coveredShots':len(shots_checked), 'missingShots':missing_shots},
            'coveredShots':sorted(shots_checked), 'comparedFrames':sorted(frames_checked),
            'observationSource':'existing_visual_review_estimates; not_calibrated_result_geometry',
            'coverage': 'sampled_frames_only', 'unverified': ['unsampled_identity', 'exact_paths', 'precise_contact', 'audio_lip_sync']}


def _rendered_samples(runtime, shot, index):
    composition = runtime.get('screenComposition', {}) if isinstance(runtime, dict) else {}
    rows = composition.get('samples', []) if isinstance(composition, dict) else []
    def finite_vector(value, count):
        return isinstance(value,list) and len(value)==count and all(type(v) in (int,float) and math.isfinite(v) for v in value)
    valid = []
    for row in rows if isinstance(rows,list) else []:
        if (not isinstance(row,dict) or row.get('shot') != index
                or type(row.get('time')) not in (int,float) or not math.isfinite(row['time'])
                or not shot['start']-1e-6 <= row['time'] < shot['end']+1e-6
                or not isinstance(row.get('camera'),dict)
                or not finite_vector(row['camera'].get('position'),3)):
            continue
        objects = []
        for obj in row.get('subjects', []) if isinstance(row.get('subjects'),list) else []:
            if not isinstance(obj,dict) or not isinstance(obj.get('id'),str):
                continue
            objects.append({'id':obj['id'], 'center':obj.get('center') if finite_vector(obj.get('center'),2) else None,
                            'inFrame':obj.get('intersectsFrame') if type(obj.get('intersectsFrame')) is bool else None,
                            'inFront':obj.get('inFront') if type(obj.get('inFront')) is bool else None})
        if objects:
            valid.append({'time':row['time'],'camera':row['camera'],'objects':objects})
    valid.sort(key=lambda row:row['time'])
    return [valid[i] for i in sorted({0,len(valid)//2,len(valid)-1})] if valid else []


def screen_order_changes(runtime):
    """Report measured changes, not whether a requested camera orbit is wrong."""
    rows = (runtime.get('screenComposition') or {}).get('samples', []) if isinstance(runtime,dict) else []
    result, previous = [], {}
    for row in rows:
        objects = [o for o in row.get('subjects', []) if o.get('inFront') is True and o.get('intersectsFrame') is True
                   and isinstance(o.get('center'),list)]
        objects.sort(key=lambda obj:obj['id'])
        for i,a in enumerate(objects):
            for b in objects[i+1:]:
                delta = b['center'][0]-a['center'][0]
                if abs(delta)<.03:
                    continue
                key=(a['id'],b['id']); sign=1 if delta>0 else -1
                if key in previous and previous[key][0]!=sign:
                    result.append({'subjects':list(key), 'beforeTime':previous[key][1], 'time':row['time'],
                                   'reason':'measured_screen_order_changed', 'intentStatus':'not_judged'})
                previous[key]=(sign,row['time'])
    return result

def native_timeline(design, duration, *, runtime=None):
    """Reuse stored design intent; never claim unmeasured contact/camera metrics."""
    from .previs_timeline import validate_timeline
    if not isinstance(design, dict) or not all(design.get(k) for k in ('subjects', 'scenes')):
        return None
    def packed(value):
        return json.dumps(value, ensure_ascii=False, separators=(',', ':'))
    try:
        entities = [packed({k: subject[k] for k in ('id','label','kind','position','yaw')})
                    for subject in design['subjects']]
        segments = []
        measured_count = 0
        for index, scene in enumerate(design['scenes']):
            camera = scene['camera']
            tracks = [{k:t[k] for k in ('subject','action','start','end','position','yaw','target')}
                      for t in design.get('tracks', [])
                      if t['start'] < scene['end'] and t['end'] > scene['start']]
            for track, original in zip(tracks, [t for t in design.get('tracks', [])
                      if t['start'] < scene['end'] and t['end'] > scene['start']]):
                if original.get('channel') in ('gesture','vocal'):
                    track.pop('position',None)
                    track.pop('yaw',None)
                    track['rootMotion'] = False
            segments.append({'start':scene['start'], 'end':scene['end'],
                'movement':packed(camera), 'speed':'Follow source timing; connect velocity smoothly.',
                'framing':camera['framing'], 'target':packed(camera['focus']),
                'endState':'end_azimuth='+str(camera['end_azimuth'])+'; framing='+camera['framing'],
                'staging':packed(tracks) if tracks else 'Hold recorded root positions.',
                'events':scene['description'], 'transition':camera.get('transition', 'continuous'),
                'startPhysicalState':'Recorded root state; unrecorded contact state is unknown.',
                'endPhysicalState':'Recorded root endpoint; unrecorded contact state is unknown.'})
            measured = _rendered_samples(runtime,scene,index)
            if measured:
                measured_count += 1
                segment=segments[-1]
                segment['movement']=packed({'rendered_camera':[{'time':r['time'], **r['camera']} for r in measured],
                                            'motionType':camera['movement']})
                screen_states=[]
                for row in measured:
                    objects={obj['id']:obj for obj in row['objects']}
                    points=[]
                    for track in tracks:
                        a,b=objects.get(track['subject']),objects.get(track.get('target'))
                        if (track['action']=='point' and track['start'] <= row['time'] <= track['end']
                                and a and b and a['inFront'] is True and b['inFront'] is True
                                and a['center'] and b['center']):
                            delta=b['center'][0]-a['center'][0]
                            points.append({'subject':track['subject'],'target':track['target'],
                                           'direction':'screen_right' if delta>.03 else 'screen_left' if delta<-.03 else 'screen_center'})
                    screen_states.append({'time':row['time'],'objects':row['objects'],'pointing':points})
                segment['staging']=packed({'actions':tracks,'viewer_screen':screen_states,
                    'coordinates':'x=0 screen-left, x=1 screen-right, y=0 top; not actor-left/right; occlusion unknown'})
                segment['endState']='Rendered viewer_screen end state: '+packed(screen_states[-1]['objects'])
                segment['transition']='cut' if camera.get('transition')=='cut' else 'continuous; follow measured camera samples'
        value = {'summary':design['description'], 'entities':entities,
                 'uncertainties':(['Screen layout and camera measured from final Blender geometry; occlusion not inferred.'
                                   + (' Some segments lack measurements and retain design intent.' if measured_count<len(segments) else '')]
                                  if measured_count else ['Stored design intent; actual rendered framing adjustments are not remeasured.']),
                 'segments':segments, 'criticalMoments':[]}
        validate_timeline(value,duration)
        return value
    except (KeyError, TypeError, ValueError):
        return None



def scene_brief_for_frame(index, opening_state, current_brief):
    """Opening context is authoritative only for frame zero, never later locations."""
    return opening_state if index == 0 and opening_state else current_brief
