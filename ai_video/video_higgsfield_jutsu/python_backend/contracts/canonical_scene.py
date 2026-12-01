"""Provider-neutral scene normalization. No inference from the model identifier."""
from copy import deepcopy
import math
import re
from ai_video.video_higgsfield_jutsu.python_backend.previs.resources.scene_props import (
    CATALOG,
    scene_prop_parts,
)
from ai_video.video_higgsfield_jutsu.python_backend.contracts.scene_contract import (
    ACTIONS,
    KINDS,
    CAMERA,
    action_channel,
)

class CanonicalSceneError(ValueError):
    pass

_ACTIONS = {'walking':'walk', 'running':'run', 'speaking':'speak', 'talking':'speak',
            'sitting':'sit', 'crouching':'crouch', 'pointing':'point', 'waving':'wave'}
_KINDS = {'person':'human', 'object':'prop'}
_UNITS = {'m': 1, 'meter': 1, 'metre': 1, 'cm': .01, 'mm': .001}


_CAMERA_ALIASES = {'movement': {'static':'locked', 'fixed':'locked', 'tracking':'track',
                        'orbiting':'orbit', 'panning':'pan', 'push_in':'push'},
           'framing': {'close_up':'close', 'closeup':'close', 'medium_shot':'medium',
                       'wide_shot':'wide', 'full_shot':'full'},
           'transition': {'hard_cut':'cut', 'smooth':'continuous'}}

def camera_enum_value(field, value):
    if not isinstance(value,str):return value
    token=re.sub(r'[\s-]+','_',value.strip().casefold())
    after=_CAMERA_ALIASES.get(field,{}).get(token,token)
    allowed=CAMERA['properties'].get(field,{}).get('enum',[])
    return after if after in allowed else value


def normalize_schema_fields(value):
    if not isinstance(value, dict):
        raise CanonicalSceneError('장면 응답은 JSON 객체여야 합니다.')
    result = deepcopy(value)
    changes = []
    from ai_video.video_higgsfield_jutsu.python_backend.previs.planning.scene_direction import DIRECTION_SCHEMA
    def restore_paths(row, schema, path=''):
        if isinstance(row, list):
            for i, child in enumerate(row):
                restore_paths(child, schema.get('items', {}), f'{path}[{i}]')
        elif isinstance(row, dict):
            props = schema.get('properties', {})
            token=lambda word:re.sub(r'[_\s-]+','',word).casefold()
            for key in list(row):
                if key in props or '.' in key:continue
                matches=[name for name in props if token(name)==token(key)]
                if len(matches)!=1:continue
                target=matches[0]
                if target in row and row[target]!=row[key]:
                    raise CanonicalSceneError(f'{path}.{key}: 필드명 정규화 값 충돌')
                before=row.pop(key);row[target]=before
                changes.append({'path':path+'.'+key,'targetPath':path+'.'+target,'reason':'schema_field_spelling'})
            for key in list(row):
                if '.' not in key or key in props:
                    continue
                parts = key.split('.')
                spec = schema
                valid = True
                for part in parts:
                    if part not in spec.get('properties', {}):
                        valid = False
                        break
                    spec = spec['properties'][part]
                if not valid:
                    # A root field accidentally qualified with a known container.
                    if len(parts) == 2 and parts[0] in props and props[parts[0]].get('type') == 'object' and parts[-1] in props:
                        parts = [parts[-1]]
                    else:
                        continue
                node = row
                for part in parts[:-1]:
                    if part not in node:
                        node[part] = {}
                    if not isinstance(node[part], dict):
                        raise CanonicalSceneError(f'{path}.{key}: 중첩 필드 형식 충돌')
                    node = node[part]
                leaf = parts[-1]
                if leaf in node and node[leaf] != row[key]:
                    raise CanonicalSceneError(f'{path}.{key}: 중첩 필드 값 충돌')
                node[leaf] = row.pop(key)
                changes.append({'path':path+'.'+key, 'targetPath':path+'.'+'.'.join(parts),
                                'reason':'restore_schema_field_path'})
            for key, child in row.items():
                if key in props:
                    spec=props[key]
                    if isinstance(child,str) and 'enum' in spec:
                        matches=[v for v in spec['enum'] if isinstance(v,str) and token(v)==token(child)]
                        if len(matches)==1 and matches[0]!=child:
                            row[key]=matches[0]
                            changes.append({'path':path+'.'+key,'before':child,'after':row[key],'reason':'schema_enum_spelling'})
                    restore_paths(row[key], props[key], path+'.'+key if path else key)
    restore_paths(result, DIRECTION_SCHEMA)
    return result,changes


def normalize_scene(value, *, request=None):
    result,changes=normalize_schema_fields(value)
    for index, relation in enumerate(result.get('relations', []) if isinstance(result.get('relations'), list) else []):
        if isinstance(relation, dict) and 'referenceFrame' not in relation:
            relation['referenceFrame'] = 'screen'
            changes.append({'path':f'relations[{index}].referenceFrame', 'after':'screen',
                            'reason':'default_initial_camera_reference'})
    def color(row, key, path):
        rgb = row.get(key)
        if isinstance(rgb, list) and all(type(n) in (int, float) and math.isfinite(n) for n in rgb):
            if len(rgb) == 1 and 0 <= rgb[0] <= 1:
                row[key] = rgb * 3
                changes.append({'path':path, 'before':rgb, 'after':row[key], 'reason':'grayscale_to_rgb'})
                rgb = row[key]
            elif len(rgb) == 4:
                unit = all(0 <= n <= 1 for n in rgb) and rgb[3] == 1
                byte = all(n == int(n) and 0 <= n <= 255 for n in rgb) and rgb[3] == 255
                if unit or byte:
                    row[key] = rgb[:3]
                    changes.append({'path':path, 'before':rgb, 'after':row[key], 'reason':'opaque_rgba_to_rgb'})
                    rgb = row[key]
        if (isinstance(rgb, list) and len(rgb) == 3
                and all(type(n) in (int, float) and math.isfinite(n) and n == int(n) and 0 <= n <= 255 for n in rgb)
                and any(n > 1 for n in rgb)):
            row[key] = [n / 255 for n in rgb]
            changes.append({'path':path, 'before':rgb, 'after':row[key], 'reason':'rgb_byte_to_unit'})
    color(result, 'background', 'background')
    units = result.pop('units', None)
    if units is not None and (not isinstance(units, dict) or set(units) - {'position','size'}):
        raise CanonicalSceneError('지원하지 않는 단위 정보입니다.')
    units = units or {}
    def unit_scale(unit, path):
        if not isinstance(unit, str) or unit.lower() not in _UNITS:
            raise CanonicalSceneError(f'{path}: 지원하지 않는 길이 단위입니다.')
        return _UNITS[unit.lower()]
    scale = unit_scale(units['position'],'units.position') if 'position' in units else 1
    if 'position' in units:
        changes.append({'path':'units.position','before':units['position'],'after':'m','reason':'explicit_unit_conversion'})
    if 'size' in units:
        unit_scale(units['size'],'units.size')
    def size(row, path):
        # No magnitude heuristics: omitted declarations preserve the existing proxy scale contract.
        local_unit = row.pop('sizeUnit', None)
        mode = row.pop('sizeMode', None)
        unit = local_unit if local_unit is not None else units.get('size')
        if mode is not None and mode not in ('dimensions','scale'):
            raise CanonicalSceneError(f'{path}.sizeMode: dimensions 또는 scale이 필요합니다.')
        if mode == 'scale' and unit is not None:
            raise CanonicalSceneError(f'{path}.size: 배율과 길이 단위가 충돌합니다.')
        if mode == 'scale' or mode is None and unit is None:
            return
        before = row.get('size')
        if (not isinstance(before,list) or len(before)!=3 or
                any(type(n) not in (int,float) or not math.isfinite(n) or n<=0 for n in before)):
            raise CanonicalSceneError(f'{path}.size: 양의 유한한 3차원 크기가 필요합니다.')
        dimensions = [n * unit_scale(unit or 'm',path+'.sizeUnit') for n in before]
        if row.get('kind') in ('human','quadruped','bird'):
            reference_height = 1.94 if row['kind']=='human' else 1.0
            row['size'] = [dimensions[2]/reference_height]*3
            reason = 'explicit_dimensions_to_proxy_scale'
        else:
            row['size'] = dimensions
            reason = 'explicit_size_unit_conversion'
        changes.append({'path':path+'.size','before':before,'after':row['size'][:],
                        'sourceUnit':unit or 'm','sourceMode':mode or 'dimensions','reason':reason})
    def position(row, path):
        if not isinstance(row, dict) or 'position' not in row:
            return
        vector = row['position']
        if not isinstance(vector, list) or len(vector) != 3 or any(type(n) not in (int,float) or not math.isfinite(n) for n in vector):
            raise CanonicalSceneError(f'{path}.position: 유한한 3차원 좌표가 필요합니다.')
        if scale != 1:
            row['position'] = [n * scale for n in vector]
            changes.append({'path':path+'.position', 'before':vector, 'after':row['position'], 'reason':'explicit_unit_conversion'})
        if row['position'][2] < 0:
            before = row['position'][:]
            row['position'] = [*before[:2], 0]
            changes.append({'path':path+'.position', 'before':before, 'after':row['position'][:],
                            'reason':'ground_root_position'})
    subjects = result.get('subjects', [])
    if not isinstance(subjects, list):
        raise CanonicalSceneError('subjects는 배열이어야 합니다.')
    for index, item in enumerate(subjects):
        if not isinstance(item, dict):
            raise CanonicalSceneError('객체 항목은 JSON 객체여야 합니다.')
        position(item, f'subjects[{index}]')
        color(item, 'color', f'subjects[{index}].color')
        kind = item.get('kind')
        if isinstance(kind, str):
            normalized = _KINDS.get(kind.casefold(),kind.casefold())
            if normalized not in KINDS:
                raise CanonicalSceneError(f'subjects[{index}].kind: 지원하지 않는 객체 유형 {kind}')
            if normalized != kind:
                item['kind'] = normalized
                changes.append({'path':f'subjects[{index}].kind','before':kind,'after':normalized,'reason':'object_type_alias'})
        size(item, f'subjects[{index}]')
    beats = result.get('beats', [])
    if not isinstance(beats, list):
        raise CanonicalSceneError('beats는 배열이어야 합니다.')
    for index, beat in enumerate(beats):
        if not isinstance(beat, dict):
            raise CanonicalSceneError('연출 구간은 JSON 객체여야 합니다.')
        camera = beat.get('camera')
        if isinstance(camera, dict):
            for key, spec in CAMERA['properties'].items():
                before = camera.get(key)
                if isinstance(before, str) and 'enum' in spec:
                    token = re.sub(r'[\s-]+', '_', before.strip().casefold())
                    after = _CAMERA_ALIASES.get(key, {}).get(token, token)
                    if after in spec['enum'] and after != before:
                        camera[key] = after
                        changes.append({'path':f'beats[{index}].camera.{key}', 'before':before,
                                        'after':after, 'allowedValues':spec['enum'][:], 'reason':'camera_alias'})
        actions = beat.get('actions', [])
        if not isinstance(actions, list):
            raise CanonicalSceneError(f'beats[{index}].actions는 배열이어야 합니다.')
        for action_index, action in enumerate(actions):
            if not isinstance(action, dict):
                raise CanonicalSceneError('동작 항목은 JSON 객체여야 합니다.')
            path = f'beats[{index}].actions[{action_index}]'
            target = action.get('target')
            if isinstance(target, dict):
                target_type, target_id = target.get('type'), target.get('id')
                if target_type == 'camera' and target_id in (None, 'camera', 'active_camera', 'CAM_main'):
                    action['target'] = 'camera'
                    changes.append({'path':path+'.target', 'before':target, 'after':'camera', 'reason':'explicit_camera_reference'})
                elif target_type == 'object' and isinstance(target_id, str) and any(item.get('id') == target_id for item in subjects):
                    action['target'] = target_id
                    changes.append({'path':path+'.target', 'before':target, 'after':target_id, 'reason':'explicit_object_reference'})
                else:
                    raise CanonicalSceneError(f'{path}.target: 지원하지 않는 참조 {target_id}')
            position(action,path)
            name = action.get('action')
            if isinstance(name, str):
                normalized = _ACTIONS.get(name.casefold(),name.casefold())
                if normalized not in ACTIONS:
                    raise CanonicalSceneError(f'{path}.action: 지원하지 않는 동작 {name}')
                if normalized != name:
                    action['action'] = normalized
                    changes.append({'path':path+'.action','before':name,'after':normalized,'reason':'action_alias'})
    # Unit conversion precedes inheritance so copied coordinates are not scaled twice.
    from ai_video.video_higgsfield_jutsu.python_backend.previs.planning.scene_state import inherit_direction_state
    result, inherited = inherit_direction_state(result)
    changes.extend(inherited)
    beats=result.get('beats',[])
    from ai_video.video_higgsfield_jutsu.python_backend.previs.planning.scene_state import verified_scene_change
    persistent_roots={s.get('id'):{k:deepcopy(s[k]) for k in ('position','yaw') if k in s} for s in result['subjects']}
    for index, beat in enumerate(beats):
        actions = beat.get('actions', [])
        if request and verified_scene_change(beat.get('sceneId'),beat.get('sceneChangeEvidence'),request):
            for action in actions:
                if action.get('subject') in persistent_roots:
                    persistent_roots[action['subject']].update({k:deepcopy(action[k]) for k in ('position','yaw') if k in action})
            changes.append({'path':f'beats[{index}]','reason':'verified_scene_boundary_root_state'})
        roots = {}
        for action in actions:
            if action_channel(action.get('action')) in ('movement', 'posture'):
                roots.setdefault(action.get('subject'), []).append(action)
        for action_index, action in enumerate(actions):
            candidates = roots.get(action.get('subject'), [])
            if action_channel(action.get('action')) not in ('gesture', 'vocal') or len(candidates)>1:
                continue
            root = candidates[0] if candidates else persistent_roots.get(action.get('subject'),{})
            if not isinstance(root.get('position'), list) or type(root.get('yaw')) not in (int, float):
                continue
            if action.get('position') != root['position'] or action.get('yaw') != root['yaw']:
                before = {'position':deepcopy(action.get('position')), 'yaw':action.get('yaw')}
                action['position'], action['yaw'] = root['position'][:], root['yaw']
                changes.append({'path':f'beats[{index}].actions[{action_index}]',
                                'before':before,'after':{'position':action['position'][:],'yaw':action['yaw']},
                                'reason':'overlay_inherits_root_channel'})
        from ai_video.video_higgsfield_jutsu.python_backend.previs.planning.scene_direction import sequential_root_actors
        sequential = sequential_root_actors(beat)
        for ident, values in roots.items():
            if len(values)==1 or ident in sequential:
                persistent_roots[ident]={k:deepcopy(values[-1][k]) for k in ('position','yaw') if k in values[-1]}
    for index, beat in enumerate(beats):
        if beat.get('purpose') == 'wait' or beat.get('timingEvidence'):
            continue
        actions = beat.get('actions', [])
        kept = []
        for action_index, action in enumerate(actions):
            redundant = (action.get('action') == 'idle' and action.get('role') != 'speaker'
                and action.get('target') is None and any(
                    other is not action and other.get('subject') == action.get('subject')
                    and other.get('action') != 'idle'
                    and action_channel(other.get('action')) in ('movement', 'posture')
                    and other.get('position') == action.get('position')
                    and other.get('yaw') == action.get('yaw')
                    for other in actions))
            if redundant:
                changes.append({'path':f'beats[{index}].actions[{action_index}]', 'before':deepcopy(action),
                                'after':None, 'reason':'redundant_idle_with_root_action'})
            else:
                kept.append(action)
        beat['actions'] = kept
    # Identical normalized channel commands do not represent a second action.
    # Different targets, poses, timing or evidence remain distinct for validation.
    for index, beat in enumerate(beats):
        kept = []
        for action_index, action in enumerate(beat.get('actions', [])):
            if action in kept:
                changes.append({'path':f'beats[{index}].actions[{action_index}]',
                                'before':deepcopy(action), 'after':None, 'reason':'duplicate_action'})
            else:
                kept.append(action)
        beat['actions'] = kept
    # Resolve a missing sit target only when the beat explicitly mentions a seat
    # and the authored scene has exactly one compatible named seat.
    for index, beat in enumerate(beats):
        intent = beat.get('intent', '')
        if not isinstance(intent, str) or not re.search(r'앉|sits?|sitting', intent, re.I):
            continue
        candidates = []
        for seat in subjects:
            if seat.get('kind') != 'prop' or not isinstance(seat.get('id'), str):
                continue
            parts = scene_prop_parts(seat.get('label'))
            for key in ('chair', 'bench', 'sofa', 'bed'):
                aliases, geometry = CATALOG[key]
                if parts == geometry and any(re.search(re.escape(alias), intent, re.I) for alias in aliases):
                    candidates.append(seat['id'])
                    break
        if len(candidates) == 1:
            for action_index, action in enumerate(beat.get('actions', [])):
                if isinstance(action, dict) and action.get('action') == 'sit' and action.get('target') is None:
                    action['target'] = candidates[0]
                    changes.append({'path':f'beats[{index}].actions[{action_index}].target',
                                    'before':None, 'after':candidates[0], 'reason':'unique_explicit_seat_reference'})
    return result, changes
