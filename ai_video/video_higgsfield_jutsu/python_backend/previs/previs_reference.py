"""Reuse stored design data without a camera-analysis AI request."""
import json
import math
import hashlib
import re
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
    current = build_execution_contract(source, source_identity, include_visual_details=any(
        row.get('reason') in ('measured_presentation_detail', 'measured_closeup_expression_detail')
        for row in contract['deferred']))
    pan_reasons = {'pan_motion_unobserved', 'pan_target_unreached'}
    if current and not any(row.get('reason') in pan_reasons for row in contract['deferred']):
        # Already-pinned jobs can resume using their original issue ledger.
        # New jobs include the same measured warning with a scoped pan handoff.
        current['deferred'] = [row for row in current['deferred'] if row.get('reason') not in pan_reasons]
    if 'sceneDirection' in contract and (current or {}).get('sceneDirection') != contract['sceneDirection']:
        raise ValueError('확정한 원본 씬 설계가 변경됐습니다.')
    if not current or any(current[key] != contract[key] for key in
                          ('sourceIdentity', 'sourceRevision', 'execution', 'duration', 'samples', 'deferred', 'contactValidation')) or (
        'previsCorrections' in contract and current.get('previsCorrections') != contract['previsCorrections']
    ) or ('assetBindings' in contract and current.get('assetBindings') != contract['assetBindings']):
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


def execution_asset_bindings(subjects, cast, object_links=None):
    """Project cast links onto validated execution IDs without rebuilding samples."""
    ids = {subject['id'] for subject in subjects}
    bindings = []
    for character in cast:
        native_ids = list(character.get('source_object_ids') or [])
        linked = list(dict.fromkeys((object_links or {}).get(i, i) for i in native_ids))
        if any(i not in ids for i in linked):
            raise ValueError('캐릭터 연결에 실행 원본에 없는 객체 ID가 있습니다.')
        bindings.append({'characterId': character['character_id'], 'objectIds': linked,
                         'nativeObjectIds': native_ids,
                         'assetIds': list(dict.fromkeys(r['asset_id'] for r in character.get('asset_refs', []))),
                         'assetRefs': deepcopy(character.get('asset_refs', [])),
                         'status': 'linked' if linked else 'unresolved'})
    return bindings


def unreliable_mp4_reason(source):
    """Select only evidence that compromises the staging reference itself."""
    if (source.get('previsFallback') or {}).get('mode') == 'minimal':
        return 'minimal_scene'
    registry = (source.get('objectRegistry') or {}).get('objects') or []
    required_cast = {r['id'] for r in registry if r.get('required') and r.get('kind') == 'human'}
    subjects = (source.get('sceneDesign') or {}).get('subjects')
    if subjects is not None and required_cast - {r.get('id') for r in subjects if r.get('kind') == 'human'}:
        return 'required_cast_missing'
    quality = source.get('intentQuality') or {}
    measured = (quality.get('measurementAudit') or {}).get('checks') or []
    for row in measured:
        if row.get('status') != 'mismatch' or row.get('subject') not in required_cast:
            continue
        if row.get('kind') == 'collision_free' and row.get('target') in required_cast:
            return 'cast_collision'
        if row.get('kind') == 'root_execution' and (row.get('maximumPositionError') or 0) >= 0.5:
            return 'cast_path_mismatch'
    return None


def ensure_video_reference(source):
    source = source or {}
    from .rendering import RENDERABLE_SCENE_GATE_STATES

    status = (source.get('sceneRenderGate') or {}).get('status')
    if status == 'blocked_required_locomotion':
        raise ValueError('필수 이동을 구현하지 못한 프리비즈입니다. 이동 경로를 수정한 후 영상을 요청하세요.')
    if source.get('previsExecution') == 'spatial_v1' and status not in RENDERABLE_SCENE_GATE_STATES:
        raise ValueError('공통 공간 프리비즈의 통합 검증이 확인되지 않았습니다.')
    if (source.get('previsFallback') or {}).get('mode') == 'minimal' and status != 'ready_with_warnings':
        raise ValueError('설계 복구에 실패한 최소 프리비즈입니다. 프리비즈를 다시 생성한 후 영상을 요청하세요.')


def _previs_corrections(source, runtime, design, duration):
    """Select actionable measured findings and coalesce per-frame warnings by shot."""
    from ..resources.scene_motion import camera_transition, execution_shot_index

    ids = {row['id'] for row in design['subjects']}
    shots = design['scenes']
    projection_kinds = {'too_small', 'too_large', 'outside_frame', 'behind_camera'}
    groups = {}
    for row in runtime.get('projectionWarnings') or []:
        if not isinstance(row, dict):
            continue
        frame = row.get('frame')
        if type(frame) is not int or not 1 <= frame <= math.ceil(duration * 24):
            continue
        time = (frame - 1) / 24
        index = execution_shot_index(design, time)
        shot = shots[index]
        camera = shot['camera']
        subjects = tuple(sorted(set(row.get('focus') or camera['focus']) & ids))
        phase = row.get('phase')
        if phase not in ('transition', 'target'):
            _, blend = camera_transition(index, time - shot['start'], shot['end'] - shot['start'],
                                        camera.get('transition', 'continuous'))
            phase = 'transition' if blend < 1 else 'target'
        framing = row.get('framing') or camera['framing']
        for kind in row.get('issues', []):
            if subjects and kind in projection_kinds:
                groups.setdefault((index, kind, subjects, framing, phase), set()).add(frame)
    corrections = []
    for (_, kind, subjects, framing, phase), frames in groups.items():
        # One observed range per shot, target and condition keeps frame stacks out of the prompt.
        first, last = min(frames), max(frames)
        stop = last if first == last else last - 1
        corrections.append({'kind': kind, 'subjects': list(subjects), 'framing': framing, 'phase': phase,
                            'time': [(first - 1) / 24, min(duration, stop / 24)]})
    gate_kinds = {'face_direction', 'body_direction', 'hold_contact', 'character_contact', 'prop_interaction', 'prop_final_state',
                  'ownership_transfer', 'transfer_contact', 'subject_missing', 'prohibited_action_present'}
    for row in (source.get('sceneRenderGate') or {}).get('issues', []):
        kind = row.get('kind')
        if kind not in gate_kinds or row.get('status') == 'unverified':
            continue
        listed = row.get('subjects') or [row.get('subject') or row.get('owner')]
        subjects = sorted({ident for ident in listed if isinstance(ident, str) and ident in ids})
        start, end = row.get('start'), row.get('end')
        if not subjects or not (type(start) in (int, float) and type(end) in (int, float)
                                and 0 <= start < end <= duration):
            continue
        finding = {'kind': kind, 'subjects': subjects, 'time': [start, end]}
        if row.get('target') in ids:
            finding['target'] = row['target']
        if finding not in corrections:
            corrections.append(finding)
    return sorted(corrections, key=lambda row: (row['time'], row['kind'], row['subjects']))


def build_execution_contract(source, source_identity, *, cast=(), object_links=None, include_visual_details=True):
    """Freeze executed data, never replace missing measurements with authored claims."""
    ensure_video_reference(source)
    design = (source or {}).get('sceneDesign')
    if not isinstance(design, dict) or not design.get('subjects') or not design.get('scenes'):
        return None  # Uploaded MP4s have no native IDs; do not manufacture them.
    source_job = source.get('id') or source.get('jobId')
    selected_job = (source_identity.get('source') or {}).get('jobId')
    if source_job and selected_job and source_job != selected_job:
        raise ValueError('선택한 프리비즈 MP4와 실행 정보의 작업 ID가 다릅니다.')
    design = deepcopy(design)
    # Older executions retain sourceBeat but not its original scenario card.
    # Recover provenance from the saved authored sequence without changing any
    # position, action, measured sample, or original archived execution.
    authored=(source.get('sceneDirection') or {}).get('beats',[])
    for row in [*design.get('scenes',[]),*design.get('tracks',[])]:
        index=row.get('sourceBeat')
        if ('sourceCard' not in row and type(index) is int and 0<=index<len(authored)
                and isinstance(authored[index],dict) and type(authored[index].get('card')) is int):
            row['sourceCard']=authored[index]['card']
    ids = [s.get('id') for s in design['subjects']]
    if any(not isinstance(i, str) or not i for i in ids) or len(ids) != len(set(ids)):
        raise ValueError('실행 객체 ID가 누락되거나 중복됐습니다.')
    duration = design['scenes'][-1]['end']
    if type(duration) not in (int, float) or not math.isfinite(duration) or duration <= 0:
        raise ValueError('실행 시간 범위가 올바르지 않습니다.')
    from ..scene.scene_contract import validate_scene, SceneValidationError
    legacy_release_issues=[]
    try:
        validate_scene(design, duration)
    except SceneValidationError as error:
        # This is an already executed reference, not a new render candidate.
        # Older validators accepted human action targets with a prop release
        # destination. Preserve that original evidence, mark its semantics as
        # unverified, and keep all other structural checks strict. Never recompile
        # the archived plan and pretend the corrected handover was rendered.
        kinds={s['id']:s.get('kind') for s in design['subjects']}
        checked=deepcopy(design)
        for issue in error.issues:
            path=issue.get('path','')
            import re
            match=re.fullmatch(r'tracks\[(\d+)\]\.releaseTarget',path)
            if not match:raise
            index=int(match[1]);track=design['tracks'][index]
            target,destination=track.get('target'),track.get('releaseTarget')
            if (track.get('ownership')!='release' or track.get('action') not in ('reach','hold')
                    or not isinstance(target,str) or kinds.get(target)!='human'
                    or target==track.get('subject') or kinds.get(track.get('subject'))!='human'
                    or not isinstance(destination,str) or kinds.get(destination)!='prop'):
                raise
            checked['tracks'][index]['releaseTarget']=None
            legacy_release_issues.append({'kind':'unresolved_execution_input','stage':'previs',
                'purpose':'structure','validationStatus':'unverified',
                'reason':'legacy_release_metadata_inconsistent',
                'detail':{'path':path,'original':deepcopy(track),
                    'message':issue['message'],'executionPreserved':True,
                    'instruction':'The archived handover metadata is inconsistent; do not treat it as verified transfer or placement.'}})
        validate_scene(checked,duration)
        import logging
        logging.getLogger(__name__).warning('[previs-reference] %s',
            _contract_json({'reason':'legacy_release_metadata_inconsistent',
                'sourceJobId':source_job or selected_job,'issues':legacy_release_issues}))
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
            from ..resources.scene_motion import execution_shot_index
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
    bindings = execution_asset_bindings(design['subjects'], cast, object_links)
    deferred = [deepcopy(r) for r in ((source or {}).get('intentQuality') or {}).get('requirements', [])
                if r.get('stage') == 'final' or r.get('status') not in ('implemented', 'matched', 'verified')]
    audit = (source.get('intentQuality') or {}).get('measurementAudit') or {}
    pending = {}
    for row in audit.get('issues', []):
        kind = row.get('kind')
        if kind in ('ownership_transfer','transfer_previous_owner','transfer_transition','transfer_contact',
                    'transfer_ownership_maintenance'):
            key = (row.get('owner'), row.get('subject'), 'hold', row.get('start'), row.get('end'))
            pending[key] = 'handover'
        elif kind in ('character_contact','hold_contact','prop_interaction','prop_final_state'):
            key = tuple(row.get(field) for field in ('subject','target','action','start','end'))
            pending.setdefault(key, 'contact' if kind in ('character_contact','hold_contact') else 'prop operation')
    for index, track in enumerate(design['tracks']):
        key = tuple(track.get(field) for field in ('subject','target','action','start','end'))
        if key in pending:
            deferred.append({'kind':'contact','subjects':[key[0]],'target':key[1],'track':index,
                             'stage':'previs','purpose':'structure','reason':'previs_measurement_unconfirmed',
                             'detail':pending[key],'validationStatus':'unverified'})
    deferred.extend(legacy_release_issues)
    # Also cover archived jobs that predate semantic finalization diagnostics.
    # This is source comparison only, not another AI interpretation stage.
    from ..scene.scene_adapter_completion import semantic_completion_handoff
    from ..scene.scene_intent import resolve_scene_membership
    scene_source=source.get('scenePrompt') or source.get('request') or ''
    direction,membership=resolve_scene_membership(source.get('sceneDirection') or {},scene_source)
    corrected = {row['beat']: row['after'] for row in membership
                 if row.get('reason') == 'source_section_membership'
                 and type(row.get('beat')) is int and type(row.get('after')) is int}
    for scene in design.get('scenes',[]):
        if scene.get('sourceBeat') in corrected:scene['sourceCard']=corrected[scene['sourceBeat']]
    represented={s.get('sourceCard') for s in design.get('scenes',[])}
    handoff = semantic_completion_handoff(direction, scene_source,
        observed_camera_cards=source.get('observedCameraCards', ()),
        measured_travel=(source.get('requiredLocomotion') or {}).get('runtime', ())) if source.get('sceneDirection') else []
    for item in handoff:
        deferred.append({'kind':'unresolved_execution_input','stage':'previs','purpose':'structure',
                         'validationStatus':'unverified',**deepcopy(item)})
    fallback=source.get('previsFallback') or {}
    if fallback.get('used') and fallback.get('mode') != 'recovered':
        deferred.append({'kind':'unresolved_execution_input','stage':'previs','purpose':'structure',
            'validationStatus':'unverified','reason':'previs_fallback',
            'completionTarget':fallback.get('delegatedIntent') or scene_source,
            'implementation':'The proxy is an incomplete skeleton. Reconstruct omitted requested action, relationships and camera intent in the final video.'})
    for row in (source.get('sceneRenderGate') or {}).get('placementDetails', []):
        deferred.append({'kind':'action', 'stage':'previs', 'purpose':'structure',
                         'reason':'released_prop_surface_detail', 'subjects':[row['subject']],
                         'target':row['target'], 'start':row['time'],
                         'detail':'Rest the released prop naturally on its support without mesh overlap.',
                         'completionTarget':'final_video_model'})
    visual_details = ()
    if include_visual_details:
        visual_details = source.get('previsVisualDelegations')
        if reviews := source.get('previsVisualReviews'):
            from .visual_delegation import classify_visual_details

            _, measured_details = classify_visual_details(source, reviews[-1].get('issues', ()))
            visual_details = [*(visual_details or ()), *(row for row in measured_details if row not in (visual_details or ()))]
    visual_details = visual_details or ()
    deferred.extend(deepcopy(visual_details))
    for issue in (source.get('sceneRenderGate') or {}).get('videoGripDetails', []):
        if not issue.get('subject') or not issue.get('target'):
            continue
        if issue.get('presentationWindow') and any(
            row['reason'] == 'measured_presentation_detail' and row.get('target') == issue['target']
            and row.get('subjects') == [issue['subject']] and row.get('time') == issue['presentationWindow']
            for row in visual_details
        ):
            continue
        entry = {'kind': 'action', 'stage': 'previs', 'purpose': 'structure',
                 'reason': 'passage_detail_delegated' if issue.get('passageDetail') else 'grip_detail_delegated',
                 'completionTarget': 'final_video_model',
                 'subjects': [issue['subject']], 'target': issue['target'],
                 'detail': issue.get('sourceQuote') or issue.get('action') or 'hold',
                 'validationStatus': 'unverified'}
        if issue.get('passageDetail'):
            entry.update(stage='final', time=issue['passageWindow'],
                         implementation='Perform the requested opening and natural hand contact before or during '
                                        'the measured crossing. Preserve the crossing direction and destination.')
        if (issue.get('handDetailDeferred') is True
                and all(isinstance(issue.get(key), (int, float)) for key in ('start', 'end'))
                and issue['start'] < issue['end']):
            entry.update(stage='final', time=[issue['start'], issue['end']],
                         implementation='Preserve the measured prop action, timing and final state. '
                                        'Animate natural finger placement and hand contact with the prop.')
        if issue.get('presentationWindow'):
            entry.update(stage='final', time=issue['presentationWindow'],
                         implementation='Keep the timed pickup and presentation. Animate natural finger contact with the prop.')
        if type(issue.get('sourceCard')) is int:
            entry['sourceCards'] = [issue['sourceCard']]
        if entry not in deferred:
            deferred.append(entry)
    for issue in (source.get('sceneRenderGate') or {}).get('issues', []):
        kind, path = issue.get('kind'), issue.get('path')
        for finding in [issue, *((issue.get('details') or {}).get('issues') or ())]:
            shot_index = finding.get('shot')
            if (finding.get('kind') not in ('pan_motion_unobserved', 'pan_target_unreached')
                    or type(shot_index) is not int or not 0 <= shot_index < len(design['scenes'])):
                continue
            shot = design['scenes'][shot_index]
            targets = shot['camera'].get('focus', ())
            following = design['scenes'][shot_index + 1] if shot_index + 1 < len(design['scenes']) else {}
            destination = shot['camera'].get('directionPolicy', {}).get('panTarget')
            if (not destination and following.get('sourceCard') == shot.get('sourceCard')
                    and following.get('camera', {}).get('transition') == 'continuous'):
                next_targets = following['camera'].get('focus', ())
                if len(next_targets) == 1 and next_targets[0] not in targets:
                    destination = next_targets[0]
            camera_handoff = {'kind': 'camera', 'stage': 'previs', 'purpose': 'structure',
                       'reason': finding['kind'], 'completionTarget': 'final_video_model',
                       'validationStatus': 'mismatch', 'sourceCard': shot.get('sourceCard'),
                       'time': [shot['start'], shot['end']], 'subjects': list(targets)}
            if destination:
                camera_handoff['target'] = destination
            if camera_handoff not in deferred:
                deferred.append(camera_handoff)
        if issue.get('category') == 'dialogue':
            category = 'dialogue'
        elif path == 'camera' or issue.get('category') == 'camera' or kind in ('face_direction', 'body_direction', 'framing'):
            category = 'camera'
        elif path == 'contacts' or kind in ('character_contact', 'hold_contact', 'prop_interaction', 'prop_final_state'):
            category = 'contact'
        elif path == 'supportValidation':
            category = 'staging'
        else:
            category = 'unresolved_execution_input'
        entry = {'kind': category, 'stage': 'previs', 'purpose': 'structure',
                 'validationStatus': issue.get('status', 'mismatch'),
                 'reason': 'previs_runtime_validation_failed', 'completionTarget': 'final_video_model'}
        if type(issue.get('sourceCard')) is int and issue['sourceCard'] >= 0:
            entry['sourceCards'] = [issue['sourceCard']]
        if category != 'dialogue' and isinstance(issue.get('sourceQuote'), str):
            entry['sourceQuote'] = issue['sourceQuote']
        if isinstance(issue.get('subject'), str):
            entry['subjects'] = [issue['subject']]
        if isinstance(issue.get('target'), str):
            entry['target'] = issue['target']
        start, end = issue.get('start'), issue.get('end')
        if type(start) in (int, float) and type(end) in (int, float) and 0 <= start < end <= duration:
            entry['time'] = [start, end]
        if entry not in deferred:
            deferred.append(entry)
    for warning in source.get('pythonValidationWarnings',[]):
        for item in warning.get('deferredActions',[]):
            deferred.append({'kind':'unresolved_execution_input','stage':'previs','purpose':'structure',
                'validationStatus':'unverified','reason':'python_validation_unmet',
                'path':item['path'],'originalAction':deepcopy(item['action']),
                'completionTarget':'Implement the original action using the user request and asset identities; the proxy used idle because actor/target binding was unresolved.'})
        ownership=warning.get('deferredOwnership')
        if ownership:
            ambiguous=any(issue.get('reason')=='ambiguous_repeated_prop_reference' and issue.get('path','').startswith('initialOwnership[')
                          for issue in warning.get('issues',[]))
            deferred.append({'kind':'unresolved_execution_input','stage':'previs','purpose':'structure',
                'validationStatus':'unverified','reason':'python_validation_unmet',
                'originalOwnership':deepcopy(ownership),
                'completionTarget':('Use the user request to place and handle repeated props; inferred initial ownership is unconfirmed.'
                    if ambiguous else 'Preserve the requested prop ownership; realize the grip naturally in the final video.')})
        for issue in warning.get('issues',[]):
            if issue.get('reason') == 'subject_delegated':
                deferred.append({'kind': 'unresolved_execution_input', 'stage': 'previs', 'purpose': 'structure',
                                 'validationStatus': 'unverified', 'reason': 'subject_delegated',
                                 'detail': issue['label'], 'completionTarget': 'final_video_model',
                                 'implementation': 'Use the user request to resolve this subject and its actions.'})
                for action in issue.get('relatedActions', []):
                    deferred.append({'kind': 'action', 'stage': 'previs', 'purpose': 'structure',
                                     'validationStatus': 'unverified', 'reason': 'subject_action_delegated',
                                     'detail': {**action, 'unverifiedSubject': issue['label'], 'unverifiedId': issue['objectId']},
                                     'sourceCards': [action['card']] if type(action.get('card')) is int else [],
                                     'completionTarget': 'final_video_model'})
                continue
            if issue.get('reason') in ('unverified_movement_destination', 'unverified_track_reference',
                                       'unverified_throw_trajectory', 'unverified_track_physics',
                                       'occupied_hand_action_deferred', 'overlapping_action_skipped'):
                original = issue['originalAction']
                kind = 'movement' if issue['reason'] == 'unverified_movement_destination' else 'action'
                frame_scope = ({'target': original['target'], 'time': [original['start'], original['end']]}
                               if issue['reason'] == 'occupied_hand_action_deferred' else {})
                deferred.append({'kind': kind, 'stage': 'previs', 'purpose': 'structure',
                                 'validationStatus': 'unverified', 'reason': issue['reason'],
                                 'subjects': [original['subject']], 'sourceCards': issue.get('sourceCards', []),
                                 'value': original['action'], 'originalAction': deepcopy(original), **frame_scope})
                continue
            deferred.append({'kind':'unresolved_execution_input','stage':'previs','purpose':'structure',
                'validationStatus':'unverified','reason':'python_validation_unmet',
                'detail':deepcopy(issue)})
    for issue in (source.get('sceneAdapter') or {}).get('unresolved',[]):
        if (issue.get('reason')=='source_scenes_unrepresented' and membership
                and issue.get('sourceCards') and set(issue['sourceCards'])<=represented):continue
        if issue.get('reason') in ('initial_facing_reference_unresolved','source_scenes_unrepresented',
                'source_name_and_explicit_role_missing','target_relative_movement_without_target'):
            if any(row.get('path')==issue.get('path') and row.get('reason')==issue.get('reason') for row in handoff):
                continue
            deferred.append({'kind':'unresolved_execution_input','stage':'previs','purpose':'structure',
                'validationStatus':'unverified','detail':deepcopy(issue),
                **{key:deepcopy(issue[key]) for key in ('sourceQuote','sourceCards','subjects','completionTarget','implementation') if key in issue}})
    contract = {'version': 1, 'sourceIdentity': deepcopy(source_identity), 'duration': duration,
                'sourceRevision': {k:source[k] for k in ('sceneId','version') if k in source},
                'conventions': {'world':'Blender XYZ; +Z up', 'screenBBox':'normalized xyxy; viewer top-left; unclamped',
                                'yaw':'degrees about +Z; local +Y is front', 'time':'source logical seconds'},
                'execution': design, 'samples': measured, 'initialState': initial, 'bindings': bindings,
                **({'assetBindings': deepcopy(source.get('previsAssetBindings', []))}
                   if source.get('previsAssetBindingVersion') else {}),
                'sampleCorrections':sample_corrections,
                'deferred': deferred, 'status': 'measured' if measured else 'unverified',
                'limitations': ['Projection is not proof of visibility or contact.',
                               'Joint/physical state is measured only where present; absent evidence is unknown.']}
    if source.get('spatialShotDesign'):
        contract['shotAuthority'] = 'resolved_spatial_shots'
    if travel := (source.get('requiredLocomotion') or {}).get('runtime'):
        contract['requiredLocomotion'] = deepcopy(travel)
    corrections = _previs_corrections(source, runtime, design, duration)
    if corrections:
        contract['previsCorrections'] = corrections
    contacts = deepcopy((runtime.get('screenComposition') or {}).get('contactValidation') or {})
    contract['contactValidation'] = contacts
    audited_tracks = {row['track'] for row in deferred if row.get('reason')=='previs_measurement_unconfirmed'}
    contract['deferred'].extend({'kind':'contact', **row, 'stage':'previs', 'purpose':'structure', 'reason':'previs_contact_not_confirmed'}
                                for row in contacts.get('checks',[]) if row.get('status') != 'observed'
                                and row.get('track') not in audited_tracks)
    if isinstance(source.get('sceneDirection'), dict) and authored:
        contract['sceneDirection'] = deepcopy(source['sceneDirection'])
    contract['sha256'] = hashlib.sha256(_contract_json(contract).encode()).hexdigest()
    return contract


def _measured_room_route(contract, event, window):
    stage = ((contract.get('execution') or {}).get('spatialContext') or {}).get('connectedStage')
    if not stage:
        return ''
    start, end = event['interval']
    if window:
        start, end = max(start, window[0]), min(end, window[1])
    points = [(frame['time'], obj['worldPosition']) for frame in contract.get('samples', ())
              if start - 1e-6 <= frame['time'] <= end + 1e-6 for obj in frame.get('subjects', ())
              if obj['id'] == event['subject'] and 'worldPosition' in obj]
    crossings = []
    for connection in stage['connections']:
        a, b = connection['aperture']
        axis = int(abs(a[1] - b[1]) < abs(a[0] - b[0]))
        side = 1 - axis
        if abs(a[axis] - b[axis]) > 1e-6:
            continue
        plane = a[axis]
        low, high = sorted([a[side], b[side]])
        origin, destination = connection['from'], connection['to']
        rect = stage['rooms'][origin]
        source_side = (rect[axis] + rect[axis + 2]) / 2 - plane
        for (t0, p0), (t1, p1) in zip(points, points[1:]):
            left, right = p0[axis] - plane, p1[axis] - plane
            if not (left < 0 <= right or right < 0 <= left):
                continue
            fraction = -left / (right - left)
            crossing_side = p0[side] + (p1[side] - p0[side]) * fraction
            if not low <= crossing_side <= high:
                continue
            pair = (origin, destination) if source_side * (right - left) < 0 else (destination, origin)
            crossings.append((t0 + (t1 - t0) * fraction, pair, axis, (low + high) / 2, 1 if right > left else -1))
    crossings.sort()
    if not crossings or any(a[1][1] != b[1][0] for a, b in zip(crossings, crossings[1:])):
        return ''
    names = [crossings[0][1][0], *(row[1][1] for row in crossings)]
    route = ' → '.join(name.replace('_', ' ') for name in names)
    instruction = f'Preserve the connected rooms and doorway order: {route}.'
    if len(crossings) > 1 and all(
            row[2] == crossings[0][2] and row[4] == crossings[0][4] and abs(row[3] - crossings[0][3]) < .2
            for row in crossings):
        instruction += ' The doorway centers share a straight axis; do not turn into a side doorway.'
    return instruction


def required_locomotion_direction(contract, duration, window=None, *, clip_local=False):
    """Emit one timed obligation per verified travel event; clip without restarting it."""
    if not contract or not contract.get('requiredLocomotion'):
        return ''
    scale = duration / contract['duration']
    lines = []
    for event in contract['requiredLocomotion']:
        if event.get('trajectoryStatus') != 'verified':
            continue
        start, end = (value * scale for value in event['interval'])
        if window and (start >= window[1] or end <= window[0]):
            continue
        phase = f"During the assigned {event['action']}, {event['subject']} visibly travels along the route"
        if window:
            if start < window[0]:
                phase = f"Continue {event['subject']}'s already-started {event['action']} from the opening position"
            start, end = max(start, window[0]), min(end, window[1])
            if clip_local:
                start, end = start - window[0], end - window[0]
        clock = 'clip time' if window and clip_local else 'global time'
        line = f"{start:.3f}–{end:.3f}s ({clock}): {phase}. Direction: {event['sourceQuote']}"
        topology = _measured_room_route(contract, event, [time / scale for time in window] if window else None)
        separator = ' ' if line.endswith(('.', '!', '?', '。')) else '. '
        lines.append(f'{line}{separator}{topology}' if topology else line)
    return '\n'.join(lines)


def continuous_shot_groups(contract, output_duration, *, source=None):
    """Group proven identical locked views; action beats never imply camera cuts.

    Keep every source scene/index inside the group for traceability. Missing
    measurements, changed camera intent, cuts and time/location changes split it.
    """
    scenes=contract['execution'].get('scenes',[])
    seconds=lambda t:round(t*output_duration/contract['duration'],6)
    groups=[];previous_camera=None
    def same_camera(a,b):
        try:
            return (all(type(v) in (int,float) and math.isfinite(v)
                        for c in (a,b) for key in ('position','rotation') for v in c[key])
                and len(a['position'])==len(b['position'])==3
                and len(a['rotation'])==len(b['rotation'])==3
                and math.dist(a['position'],b['position'])<=.02
                and all(abs((x-y+math.pi)%(2*math.pi)-math.pi)<=.01 for x,y in zip(a['rotation'],b['rotation']))
                and abs(a['lens']-b['lens'])<=.05)
        except (KeyError,TypeError,ValueError):return False
    from ..scene.scene_intent import source_camera_transition
    for index,scene in enumerate(scenes):
        setup=scene.get('camera',{})
        measured=[r.get('camera',{}) for r in contract.get('samples',[]) if r.get('shot')==index]
        stable=(setup.get('movement')=='locked' and len(measured)>=2
                and all(same_camera(measured[0],c) for c in measured[1:]))
        previous=scenes[index-1] if index else None
        requested=source_camera_transition(source,scene.get('sourceCard')) if source else None
        if (source and previous and type(scene.get('sourceCard')) is int
                and previous.get('sourceCard') == scene['sourceCard']):
            # Card text only describes its entry. The compiled phase owns
            # transitions inside the card, including an explicitly timed cut.
            requested = setup.get('transition', 'continuous')
        same_setup=bool(previous and
            {k:v for k,v in previous.get('camera',{}).items() if k!='transition'}==
            {k:v for k,v in setup.items() if k!='transition'})
        join=bool(groups and stable and previous_camera and same_setup
            and abs(previous['end']-scene['start'])<=1e-6
            and scene.get('continuity',{}).get('mode','continue')=='continue'
            and setup.get('transition','continuous')=='continuous'
            and same_camera(previous_camera,measured[0]))
        requested_join=bool(groups and requested=='continuous' and previous
            and setup.get('transition','continuous')!='cut'
            and abs(previous['end']-scene['start'])<=1e-6
            and scene.get('continuity',{}).get('mode','continue')=='continue')
        if requested_join:
            join=True
            groups[-1]['requestedContinuous']=True
        elif requested=='cut':join=False
        if join:
            groups[-1]['scenes'].append(index)
            groups[-1]['time'][1]=seconds(scene['end'])
        else:groups.append({'scenes':[index],'time':[seconds(scene['start']),seconds(scene['end'])]})
        previous_camera=measured[-1] if stable else None
    return groups


def scene_flow_direction(contract, output_duration):
    design=contract['execution']
    if not design.get('flow') and not any(s.get('continuity') for s in design['scenes']):return None
    from ..scene.scene_state import validate_scene_flow_measurements
    review=validate_scene_flow_measurements(design,{'screenComposition':{'samples':contract['samples']}})
    seconds=lambda time:round(time*output_duration/contract['duration'],6)
    return {'context':deepcopy(design.get('flow',{})),
        'rule':'Each scene extends the preceding situation. A camera cut alone never resets people, space, ownership or appearance. Explicit time/location changes are scoped exceptions; unverified goals are intent, not executed evidence.',
        'scenes':[{'time':[seconds(s['start']),seconds(s['end'])],
            'mode':s.get('continuity',{}).get('mode','continue'),
            'outcome':s.get('continuity',{}).get('outcome',s.get('description','')),
            'conditions':[{'object':g['subject'],'target':g.get('target'),'intent':g['sourceQuote'],
                'implementation':next((c['status'] for c in review['checks']
                    if c['scene']==i and c['subject']==g['subject']),'unverified')}
                for g in s.get('continuity',{}).get('endStates',[])]}
            for i,s in enumerate(design['scenes'])],
        'measurementStatus':review['status'], 'issues':deepcopy(review['issues'])}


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
    flow=scene_flow_direction(contract,output_duration)
    if flow:data['sceneFlow']=flow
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


def measured_prop_holds(contract, output_duration):
    """Project measured ownership runs; missing samples never establish ownership."""
    design=contract['execution'];duration=contract['duration'];scale=output_duration/duration
    props={s['id'] for s in design['subjects'] if s['kind']=='prop'}
    rows=sorted(contract.get('samples',[]),key=lambda r:r['time']);result=[]
    for prop in sorted(props):
        active=None
        for row in rows:
            obj=next((o for o in row.get('subjects',[]) if o['id']==prop),{})
            owners=obj.get('ownership');owner=owners[0] if isinstance(owners,list) and len(owners)==1 else None
            hand=None
            if owner:
                tracks=[t for t in design.get('tracks',[]) if t['subject']==owner and t.get('target')==prop
                        and t['start']<=row['time'] and t.get('ownership') in ('keep','transfer') and t.get('hand')]
                latest=max(tracks,key=lambda t:t['start']) if tracks else None
                initial=next((i for i in design.get('initialOwnership',[]) if i['prop']==prop and i['owner']==owner),{})
                hand=latest['hand'] if latest else initial.get('hand')
            key=(owner,hand)
            if active and key!=(active['owner'],active.get('hand')):
                active['time'][1]=round(row['time']*scale,6);active=None
            if owner and active is None:
                active={'prop':prop,'owner':owner,**({'hand':hand} if hand else {}),
                        'time':[round(row['time']*scale,6),round(row['time']*scale,6)]}
                result.append(active)
            if active:active['time'][1]=round(row['time']*scale,6)
        if active and rows and duration-rows[-1]['time']<=.125:
            active['time'][1]=round(output_duration,6)
    return [r for r in result if r['time'][1]>r['time'][0]]


SCENE_PLAN_POLICY = (
    'Scene plan: follow the authored scenario, event order, concurrent reactions and persistent states. '
    'Use previs for camera and movement detail. Explicit user direction overrides conflicting proxy detail. '
    'All plan entries are non-spoken.'
)

_PLAN_SPEECH = re.compile(
    r'\b(?:speaks?|'
    r'(?:finishes?|starts?|continues?)\s+(?:speaking|talking)|'
    r'conversations?\s+(?:continues?|begins?|resumes?)|'
    r'(?:responds?|replies?)\s+to\b|agrees?\s+to\s+(?:go|join)\b|'
    r'(?:says?|asks?|whispers?|tells?)\b|answers?\s+(?:a question|the question|aloud)\b)|'
    r'(?:말을\s*(?:한다|이어간다|마친다)|말한다|발화한다|대답한다|속삭인다|읊조린다|대화가\s*이어진다)',
    re.I,
)
_PLAN_CLAUSE = re.compile(r'\s+(?:and|while|then|as|before|after|with)\s+|[,;]\s*|(?<=[며고])\s+(?=[가-힣])', re.I)
_PLAN_NONVERBAL = re.compile(r'\b(?:nonverbal|wordless|silently|without (?:speaking|words))\b|말없이|무언으로', re.I)


def visual_plan_text(value):
    """Project legacy prose clauses. New designs supply observable acting in these fields."""
    from ..scenario.sections import mask_dialogue

    text = mask_dialogue(value).strip()
    if not _PLAN_SPEECH.search(text):
        return text
    visual = []
    for sentence in re.split(r'(?<=[.!?。])\s+(?=\D)', text):
        if not _PLAN_SPEECH.search(sentence):
            visual.append(sentence)
            continue
        actor = ''
        for clause in _PLAN_CLAUSE.split(sentence):
            if speech := _PLAN_SPEECH.search(clause):
                if not _PLAN_NONVERBAL.search(clause):
                    actor = clause[:speech.start()].strip() if speech.start() else ''
                    continue
            if clause.strip():
                # A leading participle can inherit the actor from a removed clause.
                if actor and re.match(r'^[a-z]+(?:ing|s)\b', clause):
                    clause = f'{actor}: {clause}'
                visual.append(clause.strip())
    return '; '.join(visual)


def shared_scene_direction(contract, duration, start=0, end=None, *, local=False, visual_speech=False):
    """Render the pinned design in scene order. Measurements never gate authored intent."""
    if not contract or not contract.get('duration'):
        return ''
    design = contract['execution']
    beats = (contract.get('sceneDirection') or {}).get('beats', [])
    end = duration if end is None else end
    scale = duration / contract['duration']
    from ..scenario.sections import mask_dialogue
    authored_pan_cards = {issue.get('sourceCard') for issue in contract.get('deferred', ())
                          if type(issue.get('sourceCard')) is int and issue.get('reason') in (
                              'pan_motion_unobserved', 'pan_target_unreached')}
    lines = []
    from ..scene.scene_passage import passage_instruction
    has_passage = any(track.get('passage') for track in design.get('tracks', ()))
    def interval(left, right):
        offset = start if local else 0
        return f'{left-offset:g}–{right-offset:g}s'
    def fields(row, keys):
        return ' '.join(f'{key}={json.dumps(row[key], ensure_ascii=False, separators=(",", ":"))}'
                        for key in keys if row.get(key) not in (None, '', [], {}))
    for index, shot in enumerate(design.get('scenes', ())):
        left = max(start, shot['start'] * scale)
        right = min(end, shot['end'] * scale)
        if right <= left:
            continue
        beat_id = shot.get('sourceBeat')
        beat = beats[beat_id] if type(beat_id) is int and 0 <= beat_id < len(beats) else {}
        card = shot.get('sourceCard')
        if type(card) is not int:
            card = beat.get('card', index)
        camera = fields(shot.get('camera') or {}, ('focus', 'framing', 'movement', 'transition',
                        'azimuth', 'end_azimuth', 'elevation', 'directionPolicy'))
        prefix = f'Scene plan {card+1}, {interval(left, right)}'
        if index == 0 and start == 0 and has_passage:
            context = ' '.join(visual_plan_text((design.get('flow') or {}).get('initialContext') or '').split())
            if context:
                lines.append(f'{prefix} opening {context}')
        if left == shot['start'] * scale:
            value = beat.get('intent') or shot.get('description') or ''
            intent = visual_plan_text(value) if visual_speech else mask_dialogue(value).strip()
            if intent:
                lines.append(f'{prefix} intent {intent}')
        if camera and card not in authored_pan_cards:
            lines.append(f'{prefix} camera {camera}')
        continuity = (beat.get('continuity') or shot.get('continuity') or {})
        if visual_speech and _PLAN_SPEECH.search(continuity.get('outcome') or ''):
            continuity = {**continuity, 'outcome': visual_plan_text(continuity['outcome'])}
        if state := fields(continuity, ('mode', 'endStates', 'outcome')):
            lines.append(f'{prefix} continuity {state}')
        for track in design.get('tracks', ()):
            a, z = max(left, track['start']*scale), min(right, track['end']*scale)
            if z <= a or track.get('channel') == 'vocal' or track['action'] == 'speak':
                continue
            action = (track.get('motion') or {}).get('mode')
            if action == 'pass_by':
                verb = 'passes beside and beyond'
            elif track['action'] in ('wave', 'wave_both'):
                hands = 'both hands' if track['action'] == 'wave_both' else (
                    f"the {track['hand']} hand" if track.get('hand') in ('left', 'right') else 'a hand')
                verb = f'waves {hands} side to side' + (' at' if track.get('target') else '')
            else:
                verb = ' '.join(dict.fromkeys(filter(None, (track['action'], action))))
            target = track.get('target') or ''
            detail = fields(track, ('hand', 'bodyPart', 'ownership', 'releaseTarget', 'gazeTarget',
                                    'facingTarget', 'headAngle', 'bowAngle'))
            if passage := track.get('passage'):
                detail = f'{detail} {passage_instruction(passage)}'.strip()
            ongoing = 'continue ' if track['start']*scale < left else ''
            lines.append(f"Scene plan {card+1}, {interval(a,z)} {track['subject']} {ongoing}{verb} {target} {detail}".rstrip())
        # Authored actions without an execution track still belong to the design.
        for action in beat.get('actions', ()):
            if action.get('action') == 'speak' or not action.get('action'):
                continue
            if not any(t.get('sourceBeat') == beat_id and all(t.get(k) == action.get(k)
                       for k in ('subject', 'action', 'target')) for t in design.get('tracks', ())):
                lines.append(f"{prefix} intended " + fields(action, ('subject','action','target','hand','bodyPart','ownership','releaseTarget')))
    if not lines:
        return ''
    return '\n'.join([SCENE_PLAN_POLICY, *dict.fromkeys(lines)])


def select_video_direction(contract, output_duration, *, video_reference=True):
    """Project internal measurements into event-level model direction, not a dump.

    The original contract remains the verification source. Sample indices and
    numerical tests are diagnostics only; model-facing data contains no raw rig
    transforms, bounds, lenses, hashes or mesh provenance.
    """
    verify_execution_contract(contract)
    if type(output_duration) not in (int,float) or not math.isfinite(output_duration) or output_duration<=0:
        raise ValueError('최종 영상 길이가 올바르지 않습니다.')
    design, samples = contract['execution'], contract['samples']
    scale = output_duration/contract['duration']
    def seconds(value): return round(value*scale,6)
    selected, changes, conflicts = set(), [], []
    from ..resources.scene_props import scene_environment_type
    active={t['subject'] for t in design.get('tracks',[])} | {
        ident for shot in design['scenes'] for ident in shot['camera']['focus']}
    passive_environment={s['id'] for s in design['subjects'] if s['kind']=='prop'
        and s['id'] not in active and scene_environment_type(s.get('label')) is not None}
    def nearest(time):
        if not samples: return None
        index=min(range(len(samples)),key=lambda i:abs(samples[i]['time']-time))
        selected.add(index)
        return index
    def object_at(index, ident):
        return next((o for o in samples[index].get('subjects',[]) if o['id']==ident),{}) if index is not None else {}
    def pose(row, obj):
        value={}
        presence=obj.get('projectionPresence','unknown')
        value['presence']=presence
        box=obj.get('bbox')
        if box and presence=='in_frame':
            x,y=(box[0]+box[2])/2,(box[1]+box[3])/2
            value['screen']=('left' if x<.33 else 'right' if x>.67 else 'center') + '/' + ('upper' if y<.33 else 'lower' if y>.67 else 'middle')
        for key in ('posture','gazeTarget','tracking'):
            if key in obj.get('state',{}):value[key]=obj['state'][key]
        if 'ownership' in obj:value['ownership']=deepcopy(obj['ownership'])
        if 'contacts' in obj:
            value['contact']=[{'target':c.get('target'),'state':'near' if c.get('distance',math.inf)<=.08 else 'separated'} for c in obj['contacts']]
        ongoing=[]
        for channel,action_key,target_key in (('movement','action','target'),('gesture','gesture_action','gesture_target'),('vocal','vocal_action','target')):
            action=obj.get('state',{}).get(action_key)
            target=obj.get('state',{}).get(target_key)
            if not action or action in ('idle','sit','crouch','lie_down','lie_prone','kneel','lean','bend'):continue
            represented=any(t['subject']==obj['id'] and t['action']==action and t.get('target')==target
                and t['start']<=row['time']<t['end'] for t in design.get('tracks',[]))
            if not represented:ongoing.append({'action':action,'target':target,'channel':channel})
        if ongoing:value['ongoing']=ongoing
        if 'worldYaw' in obj and 'worldPosition' in obj:
            delta=[a-b for a,b in zip(row['camera']['position'],obj['worldPosition'])]
            length=math.hypot(*delta[:2]);angle=math.radians(obj['worldYaw'])
            if length>1e-6:
                dot=(-math.sin(angle)*delta[0]+math.cos(angle)*delta[1])/length
                side=math.cos(angle)*delta[0]+math.sin(angle)*delta[1]
                value['facingCamera']='front' if dot>.7 else 'back' if dot<-.7 else 'right profile' if side>0 else 'left profile'
        return value
    def travel(a,b,row,forward=None):
        if not a or not b:return 'unmeasured'
        delta=[b[i]-a[i] for i in range(3)]
        if math.sqrt(sum(v*v for v in delta))<1e-4:return 'stationary'
        if forward is None:forward=[a[i]-row['camera']['position'][i] for i in range(2)]
        length=math.hypot(*forward)
        if length<1e-6:return 'follow source path'
        forward=[v/length for v in forward]
        lateral=delta[0]*forward[1]-delta[1]*forward[0]
        depth=delta[0]*forward[0]+delta[1]*forward[1]
        if abs(delta[2])>max(abs(lateral),abs(depth)):return 'upward' if delta[2]>0 else 'downward'
        return ('screen-right' if lateral>0 else 'screen-left') if abs(lateral)>=abs(depth) else ('away from camera' if depth>0 else 'toward camera')
    first=0 if samples and samples[0]['time']<=1e-6 else None
    if first is not None:selected.add(first)
    opening=[]
    for subject in design['subjects']:
        obj=object_at(first,subject['id'])
        opening.append({'id':subject['id'],'kind':subject['kind'],'label':subject['label'],
            **(pose(samples[first],obj) if obj else {}),'evidence':'measured' if obj else 'unmeasured'})
    layout={}
    if first is not None:
        visible=[o for o in samples[first]['subjects'] if o.get('projectionPresence')=='in_frame' and o.get('bbox')]
        groups=[];last_x=None
        for obj in sorted(visible,key=lambda o:(o['bbox'][0]+o['bbox'][2])/2):
            x=(obj['bbox'][0]+obj['bbox'][2])/2
            if last_x is None or x-last_x>.05:groups.append([])
            groups[-1].append(obj['id']);last_x=x
        if len(visible)>1:
            layout['leftToRight']=groups
            camera_position=samples[first]['camera']['position']
            positioned=[o for o in visible if o.get('worldPosition')]
            layout['nearToFar']=[o['id'] for o in sorted(positioned,key=lambda o:sum((a-b)**2 for a,b in zip(o['worldPosition'],camera_position)))]
            layout['evidence']='projected placement and measured depth; not proof of occlusion'
    actions=[]
    for index,track in enumerate(design.get('tracks',[])):
        start,end=nearest(track['start']),nearest(track['end'])
        action={'object':track['subject'],'action':track['action'],'time':[seconds(track['start']),seconds(track['end'])]}
        if track.get('target'):action['target']=track['target']
        if track.get('channel'):action['channel']=track['channel']
        for key in ('hand','bodyPart','tracking','ownership','releaseTarget'):
            if track.get(key) is not None:action[key]=deepcopy(track[key])
        if (track.get('motion') or {}).get('mode') == 'pass_by':
            action['motionMode'] = 'pass_by'
        witnessed=[]
        for row in samples:
            if not track['start']<=row['time']<track['end']:continue
            state=next((o.get('state',{}) for o in row['subjects'] if o['id']==track['subject']),{})
            if track['action'] in {state.get('action'),state.get('gesture_action'),state.get('vocal_action'),state.get('posture')}:
                witnessed.append(row['time'])
        action['evidence']='sampled' if witnessed else 'intent_only'
        # Independent gesture/vocal channels never acquire root travel.
        if track.get('channel') not in ('gesture','vocal','posture') and start is not None and end is not None:
            a,b=object_at(start,track['subject']),object_at(end,track['subject'])
            direction=travel(a.get('worldPosition'),b.get('worldPosition'),samples[start])
            if direction=='stationary' and a.get('worldPosition'):
                intermediate=[o.get('worldPosition') for r in samples if track['start']<=r['time']<=track['end']
                              for o in r['subjects'] if o['id']==track['subject'] and o.get('worldPosition')]
                if any(math.dist(a['worldPosition'],p)>1e-4 for p in intermediate):
                    direction='returns to start along measured path'
            action['travel']=direction
            if direction=='stationary' and track['action'] in ('walk','run','move','fly'):
                conflicts.append({'kind':'action_intent_execution_conflict','object':track['subject'],
                    'time':action['time'],'intent':track['action'],'execution':'stationary between measured endpoints'})
            if not video_reference and b and direction!='stationary':action['destination']=pose(samples[end],b)
        actions.append(action)
    previous, moving, headings, facing_yaws = {}, {}, {}, {}
    for index,row in enumerate(samples):
        for obj in row.get('subjects',[]):
            ident=obj['id'];state={}
            for key in ('posture','gazeTarget','tracking'):
                if key in obj.get('state',{}):state[key]=deepcopy(obj['state'][key])
            if 'ownership' in obj:state['ownership']=deepcopy(obj['ownership'])
            if 'rendered' in obj:state['rendered']=obj['rendered']
            if 'projectionPresence' in obj and ident not in passive_environment:state['presence']=obj['projectionPresence']
            if 'contacts' in obj:
                state['contact']=[{'target':c.get('target'),'state':'near' if c.get('distance',math.inf)<=.08 else 'separated'} for c in obj['contacts']]
            before=previous.get(ident)
            if before:
                old_state=before['state']
                changed={k:v for k,v in state.items() if k not in old_state or old_state[k]!=v}
                if 'contact' in old_state and 'contact' not in state:
                    actual=obj.get('state',{})
                    if actual and (actual.get('gesture_action') or actual.get('action')) not in ('hold','handshake'):
                        changed['contact']=[]
                if changed:
                    selected.add(index);changes.append({'time':seconds(row['time']),'object':ident,'kind':'state_change','state':changed})
                a,b=before['object'].get('worldPosition'),obj.get('worldPosition')
                if a and b:
                    delta=[b[i]-a[i] for i in range(3)];length=math.sqrt(sum(v*v for v in delta))
                    active=length>1e-4
                    if ident in moving and moving[ident]!=active:
                        selected.add(index);changes.append({'time':seconds(row['time']),'object':ident,
                            'kind':'travel_start' if active else 'travel_stop'})
                    if active:
                        heading=[v/length for v in delta];prior=headings.get(ident)
                        if prior and sum(x*y for x,y in zip(prior,heading))<math.cos(math.radians(30)):
                            selected.add(index);changes.append({'time':seconds(row['time']),'object':ident,
                                'kind':'travel_direction_change','direction':travel(a,b,row)})
                            headings[ident]=heading
                        elif prior is None:headings[ident]=heading
                    moving[ident]=active
                if 'worldYaw' in obj:
                    initial=facing_yaws.setdefault(ident,obj['worldYaw'])
                    if abs((obj['worldYaw']-initial+180)%360-180)>=30:
                        selected.add(index);changes.append({'time':seconds(row['time']),'object':ident,
                            'kind':'facing_change','state':{'facingCamera':pose(row,obj).get('facingCamera','unknown')},
                            'turn':'counterclockwise' if (obj['worldYaw']-initial+180)%360-180>0 else 'clockwise'})
                        facing_yaws[ident]=obj['worldYaw']
            elif index>0:
                selected.add(index);changes.append({'time':seconds(row['time']),'object':ident,
                    'kind':'object_state_observed','state':pose(row,obj)})
            previous[ident]={'state':state,'object':obj}
    camera=[]
    for index,shot in enumerate(design['scenes']):
        rows=[(i,r) for i,r in enumerate(samples) if r['shot']==index]
        if rows:selected.update((rows[0][0],rows[-1][0]))
        setup=shot['camera']
        item={'time':[seconds(shot['start']),seconds(shot['end'])],
              'targets':setup['focus'],'framing':setup['framing'],'movement':setup['movement'],
              'transition':setup.get('transition','continuous')}
        if rows:
            a=rows[0][1]['camera']
            translated=any(any(abs(x-y)>.01 for x,y in zip(a['position'],r['camera']['position'])) for _,r in rows)
            rotated=any(any(abs(x-y)>.01 for x,y in zip(a['rotation'],r['camera']['rotation'])) for _,r in rows)
            item['measuredMotion']='moving' if translated or rotated else 'stationary in measured samples'
            path_changes=[];heading=None
            for (before_i,before),(after_i,after) in zip(rows,rows[1:]):
                delta=[b-a for a,b in zip(before['camera']['position'],after['camera']['position'])]
                length=math.sqrt(sum(v*v for v in delta))
                if length>1e-4:
                    current=[v/length for v in delta]
                    target=next((o for o in before['subjects'] if o['id'] in setup['focus'] and o.get('worldPosition')),None)
                    if target:
                        forward=[target['worldPosition'][i]-before['camera']['position'][i] for i in range(2)]
                    else:
                        rx,ry,rz=before['camera']['rotation']
                        forward=[-math.cos(rz)*math.sin(ry)*math.cos(rx)-math.sin(rz)*math.sin(rx),
                                 -math.sin(rz)*math.sin(ry)*math.cos(rx)+math.cos(rz)*math.sin(rx)]
                    direction=travel(before['camera']['position'],after['camera']['position'],before,forward=forward)
                    direction={'away from camera':'toward subjects','toward camera':'away from subjects'}.get(direction,direction)
                    item.setdefault('travel',direction)
                    if heading and sum(a*b for a,b in zip(heading,current))<math.cos(math.radians(30)):
                        selected.add(after_i)
                        path_changes.append({'time':seconds(after['time']),'travel':direction,
                            'view':'preserve source camera path bend'})
                        heading=current
                    elif heading is None:heading=current
            if path_changes:item['pathChanges']=path_changes
            target=setup['focus'][0] if setup['focus'] else None
            azimuths=[];views=[]
            for sample_index,row in rows:
                obj=next((o for o in row['subjects'] if o['id']==target and o.get('worldPosition')),None)
                if not obj:continue
                delta=[a-b for a,b in zip(row['camera']['position'],obj['worldPosition'])]
                azimuths.append(math.atan2(delta[1],delta[0]))
                view=pose(row,obj).get('facingCamera','unknown')
                rx,ry,_=row['camera']['rotation']
                forward_z=-math.cos(ry)*math.cos(rx)
                elevation='high angle' if forward_z<-.42 else 'low angle' if forward_z>.26 else 'eye level'
                if not views or views[-1]['view']!=view or views[-1]['elevation']!=elevation:
                    selected.add(sample_index)
                    views.append({'time':seconds(row['time']),'view':view,'elevation':elevation})
            speeds=[]
            for (_,a),(_,b) in zip(rows,rows[1:]):
                dt=b['time']-a['time']
                if dt>1e-6:speeds.append(math.sqrt(sum((x-y)**2 for x,y in zip(a['camera']['position'],b['camera']['position'])))/dt)
            if len(speeds)>=3 and max(speeds)>1e-4:
                part=max(1,len(speeds)//3);start_speed=sum(speeds[:part])/part;end_speed=sum(speeds[-part:])/part
                item['pace']='accelerates' if end_speed>max(start_speed*1.5,1e-4) else 'decelerates' if start_speed>max(end_speed*1.5,1e-4) else 'approximately steady'
            sweep=sum((b-a+math.pi)%(2*math.pi)-math.pi for a,b in zip(azimuths,azimuths[1:]))
            if translated and abs(sweep)>math.radians(15):
                item['viewpointSweep']={'direction':'counterclockwise' if sweep>0 else 'clockwise',
                    'convention':'viewed from above the subjects',
                    'extent':'full orbit' if abs(sweep)>=math.radians(300) else 'half orbit' if abs(sweep)>=math.radians(150) else 'partial arc'}
            if views:item['views']=views
            if setup.get('end_azimuth')!=setup.get('azimuth') and 'viewpointSweep' not in item:
                item['unverifiedIntent']='planned view change; measured sweep direction is not confirmed'
            settling_only=False
            if setup['movement']=='locked' and index and setup.get('transition','continuous')!='cut':
                settle=shot['start']+min(.9,(shot['end']-shot['start'])*.5)
                steady=[r['camera'] for _,r in rows if r['time']>=settle-1e-6]
                if len(steady)>=2:
                    settling_only=all(math.dist(steady[0]['position'],c['position'])<=.02
                        and all(abs(a-b)<=.01 for a,b in zip(steady[0]['rotation'],c['rotation'])) for c in steady[1:])
                if settling_only and (translated or rotated):
                    item.update(measuredMotion='continuous transition then stationary',settlesAfter=seconds(settle))
            if setup['movement']=='locked' and (translated or rotated) and not settling_only:
                conflicts.append({'kind':'camera_intent_execution_conflict','time':item['time'],
                    'intent':'locked','execution':'camera moved; retain actual reference and require review'})
        else:item['evidence']='unmeasured'
        camera.append(item)
    def requirement(row):
        value={k:deepcopy(row[k]) for k in ('kind','value','subjects','target') if row.get(k) is not None}
        if row.get('subject') and not value.get('subjects'):value['subjects']=[row['subject']]
        interval = row.get('time')
        if (row.get('reason') in ('previs_runtime_validation_failed', 'passage_detail_delegated', 'grip_detail_delegated',
                                  'measured_presentation_detail', 'measured_closeup_expression_detail') and isinstance(interval, list)
                and len(interval) == 2 and all(type(t) in (int,float) for t in interval)
                and 0 <= interval[0] < interval[1] <= contract['duration']):
            value['time'] = [seconds(t) for t in interval]
        track=row.get('track')
        if type(track) is int and 0<=track<len(design.get('tracks',[])):
            action=design['tracks'][track]
            value.update(action=action['action'],time=[seconds(action['start']),seconds(action['end'])])
        quote=row.get('sourceQuote')
        if quote and (not row.get('value') or row.get('kind')=='action'):
            value['detail']=quote
        value['implementation']=row.get('implementation',row.get('validationStatus',row.get('status','unverified')))
        for key in ('sourceCards','completionTarget','reason'):
            if row.get(key) is not None:value[key]=deepcopy(row[key])
        if row.get('detail') and 'detail' not in value:value['detail']=deepcopy(row['detail'])
        if row.get('stage')!='final' and value['implementation'] not in ('implemented','matched','verified'):
            value.setdefault('completionTarget','final_video_model')
        return value
    delegated,unresolved=[],[]
    for row in contract.get('deferred',[]):
        # Final presentation must be explicitly scoped, never inferred from a core failure.
        (delegated if row.get('stage')=='final' else unresolved).append(requirement(row))
    ownership=[]
    for link in design.get('initialOwnership',[]):
        measured=object_at(first,link['prop'])
        observed=measured.get('ownership')==[link['owner']]
        ownership.append({**deepcopy(link),'evidence':'measured initial owner' if observed else 'unverified initial ownership intent'})
        if measured and not observed:
            conflicts.append({'kind':'initial_ownership_intent_execution_conflict','object':link['prop'],
                'intent':link['owner'],'observed':deepcopy(measured.get('ownership'))})
    unresolved += conflicts
    root_continuity=[]
    for subject in design['subjects']:
        if subject['kind']!='human':continue
        previous_position=None
        for shot in design['scenes']:
            rows=[(i,r,object_at(i,subject['id'])) for i,r in enumerate(samples)
                  if shot['start']<=r['time']<shot['end']]
            positions=[o.get('worldPosition') for _,_,o in rows if o.get('worldPosition')]
            if (len(positions)<2 or len(positions)!=len(rows) or
                    any(math.dist(positions[0],point)>.02 for point in positions[1:])):continue
            a,b=seconds(shot['start']),seconds(shot['end'])
            if (previous_position is not None and math.dist(previous_position,positions[0])<=.02
                    and root_continuity and root_continuity[-1]['object']==subject['id'] and root_continuity[-1]['time'][1]==a):
                root_continuity[-1]['time'][1]=b
            else:root_continuity.append({'object':subject['id'],'time':[a,b],'state':'stationary',
                'anchor':'world (camera-independent)',
                'evidence':'sampled'})
            previous_position=positions[-1]
    supports=[{'object':r['subject'],'support':r['target'],'kind':'supported_by',
               'evidence':'execution support relation'} for r in design.get('spatialContext',{}).get('relations',[])
              if r.get('kind')=='supported_by']
    # Coarse left/center/right buckets cannot distinguish two people in the
    # same bucket. Retain their measured relative order as continuous intervals.
    relative_staging=[]
    people=[s['id'] for s in design['subjects'] if s['kind']=='human']
    for a_index,a in enumerate(people):
        for b in people[a_index+1:]:
            current=None;start=None
            for index,row in enumerate(samples):
                first_obj,second_obj=object_at(index,a),object_at(index,b)
                boxes=[o.get('bbox') for o in (first_obj,second_obj)]
                order=None
                if (all(o.get('projectionPresence')=='in_frame' for o in (first_obj,second_obj))
                        and all(isinstance(box,list) and len(box)==4 for box in boxes)):
                    delta=(boxes[1][0]+boxes[1][2]-boxes[0][0]-boxes[0][2])/2
                    if abs(delta)>=.02:order=(a,b) if delta>0 else (b,a)
                if order!=current:
                    if current and row['time']>start:
                        relative_staging.append({'time':[seconds(start),seconds(row['time'])],
                            'left':current[0],'right':current[1],
                            'reference':'evaluated camera projection','evidence':'sampled'})
                    current,start=order,row['time']
            if current and contract['duration']>start:
                relative_staging.append({'time':[seconds(start),output_duration],
                    'left':current[0],'right':current[1],
                    'reference':'evaluated camera projection','evidence':'sampled'})
    data={'opening':opening,'openingLayout':layout,'actions':actions,'camera':camera,'changes':changes,
        'rootContinuity':root_continuity,'supportRelations':supports,
        **({'relativeStaging':relative_staging} if relative_staging else {}),
        **({'ownership':ownership} if ownership else {}),
        'continuity':'States persist until an explicit change. Preserve simultaneous channels, action order, prop ownership and contact/release; source video governs continuous paths and actual visibility.' if video_reference else
                     'States persist between listed events. Preserve action order, simultaneous channels, relative staging and prop ownership/contact transitions.',
        'delegatedDetails':delegated,'unresolvedCore':unresolved}
    flow=scene_flow_direction(contract,output_duration)
    if flow:
        data['sceneFlow']=flow
        for failure in flow['issues']:
            data['unresolvedCore'].append({'kind':'scene_flow_endpoint_unconfirmed',**deepcopy(failure)})
    for item in data['unresolvedCore']:
        item.setdefault('completionTarget','final_video_model')
    from collections import Counter
    expected=Counter((t['subject'],t['action'],seconds(t['start']),seconds(t['end']),t.get('target'),t.get('channel')) for t in design.get('tracks',[]))
    actual=Counter((t['object'],t['action'],*t['time'],t.get('target'),t.get('channel')) for t in actions)
    errors=[]
    if expected!=actual:errors.append('action_subject_target_time_channel_mismatch')
    if [o['id'] for o in opening]!=[s['id'] for s in design['subjects']]:errors.append('opening_object_coverage_mismatch')
    if len(camera)!=len(design['scenes']):errors.append('camera_shot_coverage_mismatch')
    coverage={'status':'preserved' if not errors else 'incomplete','errors':errors,'actions':list(range(len(actions))),
        'cameraShots':list(range(len(camera))),'openingObjects':[s['id'] for s in design['subjects']],
        'stateChanges':len(changes), 'meaning':'input event representation preserved; not proof of final video compliance'}
    return {'data':data,'coverage':coverage,'diagnostics':{
        'originalContractCharacters':len(_contract_json(contract)),
        'originalContractBytes':len(_contract_json(contract).encode('utf-8')),'totalSamples':len(samples),
        'selectedSamples':len(selected),'selectedSampleIndices':sorted(selected),'stateChanges':len(changes),
        'selectedActions':len(actions),'selectedCameraShots':len(camera),
        'cameraViewChanges':sum(max(0,len(c.get('views',[]))-1) for c in camera),
        'evidenceStatus':'measured_samples' if first is not None else 'unverified',
        'conflicts':conflicts,
        'excludedInternalData':[
            {'fields':['sha256','sourceRevision','nativeObjectIds'],'reason':'internal integrity/provenance only'},
            {'fields':['worldPosition','worldYaw','worldBounds','lens','rotation'],'reason':'no supported hard geometry control; converted to direction/state descriptors'},
            {'fields':['repeated measured samples'],'reason':'retain critical transitions and continuous reference paths'}]}}


def _opening_source_context(text):
    """Keep literal opening/global constraints; never guess an unstructured setting."""
    import re
    from ..scene.scene_intent import source_scene_sections
    text = str(text or '')
    sections = source_scene_sections(text)
    if not sections:
        return {'scope':'unclassified', 'sourceConstraints':text,
                'instruction':'Extract setting constraints only; measured opening controls action, pose and time. Do not perform later events.'}
    first = sections[0]['text']
    start = text.find(first)
    common = []
    # Only explicit globally scoped blocks escape their numbered scene.
    pattern = r'(?im)^\s*(?:#{1,6}\s*)?(?:공통(?:\s*연출)?(?:\s*조건)?|전체(?:\s*연출)?\s*조건|global(?:\s+conditions)?|common(?:\s+direction|\s+conditions)?)\s*[:：]?\s*$'
    for section in sections:
        match = re.search(pattern, section['text'])
        if match:
            common.append(section['text'][match.start():])
            if section is sections[0]:first=first[:match.start()]
    return {'scope':'opening_and_explicit_common', 'sourcePrefix':text[:max(0,start)],
            'openingScene':first, 'commonConstraints':common,
            'instruction':'Preserve stated location, time, spacing and support constraints. Scene action prose is context only; actual first-frame state is authoritative.'}


def opening_contract_prompt(contract, *, source_text=None):
    if not contract:
        return ''
    verify_execution_contract(contract)
    first = next((r for r in contract['samples'] if r['time'] <= 1e-6), None)
    opening=select_video_direction(contract,contract['duration'],video_reference=False)['data']['opening']
    return ('CONFIRMED OPENING ONLY: retain the source first-frame targets, pose, placement, '
            'framing and observed occlusion. Do not expose offscreen objects or borrow a later shot. '
            'Keep each supported subject ON its named support, never on the foreground floor in front of it. '
            'Projection alone does not prove visibility. openingSubjects gives Python-computed facing and ownership: '
            'retain back/profile views rather than turning faces toward the camera. No later acquisition, extra held '
            'props or duplicated actors may appear at time zero.\n' + _contract_json({
                'openingSubjects':opening,
                'settingContextOnly': _opening_source_context(source_text if source_text is not None else contract['execution']['description']),
                'cameraIntent': contract['execution']['scenes'][0]['camera'],
                'measuredOpening': first, 'initialState': contract['initialState'],
                'supportRelations':[r for r in contract['execution'].get('spatialContext',{}).get('relations',[])
                                    if r.get('kind')=='supported_by']}))


def valid_result_bbox(box, visible):
    """Result observations use clipped, normalized xyxy coordinates."""
    return (type(visible) is bool and isinstance(box, list) and len(box) == 4
            and all(type(value) in (int, float) and 0 <= value <= 1 for value in box)
            and (box[0] < box[2] and box[1] < box[3] if visible else not any(box)))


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
                    type(obj.get('confidence')) not in (int, float) or not 0 <= obj['confidence'] <= 1 or
                    not valid_result_bbox(box, obj.get('visible'))):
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
