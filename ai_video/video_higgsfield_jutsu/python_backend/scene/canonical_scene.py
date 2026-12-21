"""Provider-neutral scene normalization. No inference from the model identifier."""
from copy import deepcopy
import json
import math
import re
from ..resources.scene_props import CATALOG, scene_prop_parts
from .scene_contract import ACTIONS, HEAD_ACTIONS, KINDS, CAMERA, action_channel, validate_physical_sizes

class CanonicalSceneError(ValueError):
    pass

_ACTIONS = {'walking':'walk', 'running':'run', 'sprint':'run', 'jog':'run', 'leap':'jump', 'speaking':'speak', 'talking':'speak',
            'sitting':'sit', 'crouching':'crouch', 'standing_up':'stand_up', 'stand up':'stand_up',
            'open_book':'read_book', 'flip_page':'turn_page', 'typing':'type_keyboard',
            'answer_call':'answer_phone', 'press':'press_button', 'put_on_bag':'wear_bag', 'lower_arm':'lower_arms', 'lower_hand':'lower_arms', 'gesticulate':'gesture',
            'fold_arms':'cross_arms', 'hands_together':'clasp_hands', 'hands_in_pocket':'hands_in_pockets',
            'hand_on_chin':'rest_chin', 'hand_on_hip':'hands_on_hips', 'rise_from_seat':'stand_up', 'stand':'stand_up', 'nod_head':'nod', 'nodding':'nod', 'head_shake':'shake_head',
            'tilt_head':'head_tilt', 'lower_head':'head_down', 'raise_head':'head_up',
            'look_away':'avert_gaze', 'scan_room':'look_around', 'kneel_down':'kneel', 'kneeling':'kneel', 'prone':'lie_prone',
            'lying_face_down':'lie_prone', 'leaning':'lean', 'bend_over':'bend', 'pointing':'point', 'waving':'wave', 'bowing':'bow'}
_KINDS = {'person':'human', 'object':'prop'}
_UNITS = {'m': 1, 'meter': 1, 'metre': 1, 'cm': .01, 'mm': .001}


def _normalize_continuity_wrapper(beat, index, changes):
    from .scene_contract import CONTINUITY

    outer = beat.get('continuity')
    inner = outer.get('continuity') if isinstance(outer, dict) else None
    fields = CONTINUITY['properties']
    if not isinstance(inner, dict) or not inner or set(inner) - fields.keys():
        return
    before = deepcopy(outer)
    outer.pop('continuity')
    for field, value in inner.items():
        path = f'beats[{index}].continuity.{field}'
        if field in outer and outer[field] is not None and value is not None and outer[field] != value:
            changes.append({'path': path, 'before': [outer.pop(field), value],
                            'reason': 'continuity_field_conflict'})
        elif field not in outer or outer[field] is None:
            outer[field] = value
    changes.append({'path': f'beats[{index}].continuity', 'before': before,
                    'after': deepcopy(outer), 'reason': 'unwrap_continuity'})


def _detach_locomotion_prop_refs(design, request, changes):
    """Keep the movement; move a proven grip to the independent arm channel."""
    from .object_union import build_object_registry
    from .scene_execution_links import _is_clause_subject
    from .scene_intent import source_scene_sections
    from .scene_relations import _source_prop_manipulation

    subjects = {row['id']: row for row in design['subjects'] if isinstance(row.get('id'), str)}
    registered = None
    orphaned = set()
    for beat_index, beat in enumerate(design['beats']):
        actions = beat['actions']
        for index, track in enumerate(actions[:]):
            target = track.get('interactionTarget')
            if track.get('action') not in ('walk', 'run', 'move') or not isinstance(target, str):
                continue
            if registered is None:
                registered = {row['id'] for row in build_object_registry(request)['objects'] if row.get('required')}
                sections = source_scene_sections(request)
            actor, prop = subjects.get(track.get('subject')), subjects.get(target)
            card = beat.get('card')
            text = sections[card]['text'] if type(card) is int and 0 <= card < len(sections) else request if not sections else ''
            hand, ownership = track.get('hand'), track.get('ownership')
            original = deepcopy(track)
            track['interactionTarget'] = None
            if ownership == 'keep':
                track.update(hand=None, ownership=None)
            matching = [row for row in actions if row.get('subject') == track.get('subject')
                        and row.get('action') == 'hold' and row.get('target') == target]
            carrying_evidence = [
                clause.strip() for clause in re.split(r'[.!?\n;]', text)
                if actor and prop and _is_clause_subject(clause, actor)
                and _source_prop_manipulation(clause, prop, handheld=True)
                and not re.search(r'않|금지|\b(?:not|never|without)\b', clause, re.I)
            ]
            hands = {'left' if match.casefold() in ('왼손', 'left hand') else 'right'
                     for clause in carrying_evidence
                     for match in re.findall(r'왼손|오른손|\b(?:left|right) hand\b', clause, re.I)}
            if len(hands) == 1:
                hand = next(iter(hands))
            can_hold = (
                ownership == 'keep' and hand in ('left', 'right') and target in registered
                and actor and actor['kind'] == 'human' and prop and prop['kind'] == 'prop'
                and carrying_evidence and len(hands) <= 1
                and (any(row.get('hand') in (None, hand) for row in matching)
                     or not any(row.get('subject') == track.get('subject')
                         and action_channel(row.get('action'), row.get('bodyPart')) == 'gesture'
                         for row in actions))
            )
            if can_hold and not matching:
                actions.append({**track, 'action': 'hold', 'target': target, 'hand': hand,
                                'ownership': 'keep', 'motion': None})
            if not can_hold and target not in registered and re.fullmatch(r'candidate_\d+', target):
                orphaned.add(target)
            changes.append({'path': f'beats[{beat_index}].actions[{index}].interactionTarget',
                            'before': target, 'after': None, 'sourceCards': [card] if type(card) is int else [],
                            'originalAction': original,
                            'reason': 'locomotion_prop_as_hold' if can_hold else 'unverified_locomotion_prop'})
    if orphaned:
        referenced = json.dumps({key: value for key, value in design.items() if key != 'subjects'}, ensure_ascii=False)
        design['subjects'] = [row for row in design['subjects']
                              if row.get('id') not in orphaned or json.dumps(row['id']) in referenced]


def normalize_scene(value, *, request=''):
    if not isinstance(value, dict):
        raise CanonicalSceneError('장면 응답은 JSON 객체여야 합니다.')
    result = deepcopy(value)
    changes = []
    from .scene_direction import DIRECTION_SCHEMA
    def restore_paths(row, schema, path=''):
        if isinstance(row, list):
            for i, child in enumerate(row):
                restore_paths(child, schema.get('items', {}), f'{path}[{i}]')
        elif isinstance(row, dict):
            props = schema.get('properties', {})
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
                    restore_paths(child, props[key], path+'.'+key if path else key)
    restore_paths(result, DIRECTION_SCHEMA)
    from .scene_intent import restore_camera_gaze_relations
    changes.extend(restore_camera_gaze_relations(result, request))
    relation_objects={s.get('id'):s for s in result.get('subjects',[]) if isinstance(s,dict)}
    for index, relation in enumerate(result.get('relations', []) if isinstance(result.get('relations'), list) else []):
        if isinstance(relation,dict):
            original=relation.get('kind')
            alias=original.strip().casefold().replace(' ','_') if isinstance(original,str) else None
            actor=relation_objects.get(relation.get('subject'),{})
            support=relation_objects.get(relation.get('target'),{})
            if (alias in ('sitting','sitting_on','seated_on','on','on_top_of')
                    and actor.get('kind') in ('human','person','prop','object')
                    and support.get('kind') in ('prop','object') and actor is not support
                    and (alias not in ('sitting','sitting_on','seated_on') or actor.get('kind') in ('human','person'))):
                relation['kind']='supported_by'
                changes.append({'path':f'relations[{index}].kind','before':original,'after':'supported_by',
                                'reason':'support_relation_alias'})
        if isinstance(relation,dict) and relation.get('scope') in (None,'all'):
            before=relation.get('scope');relation['scope']='entire' if before=='all' else 'initial'
            changes.append({'path':f'relations[{index}].scope','before':before,'after':relation['scope'],
                            'reason':'relation_scope_default_or_alias'})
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
    if units is not None:
        if not isinstance(units, dict) or set(units) - {'position'}:
            raise CanonicalSceneError('지원하지 않는 좌표 단위 정보입니다.')
        unit = units.get('position')
        if not isinstance(unit, str) or unit.lower() not in _UNITS:
            raise CanonicalSceneError('지원하지 않는 좌표 단위입니다.')
        scale = _UNITS[unit.lower()]
        changes.append({'path':'units.position', 'before':unit, 'after':'m', 'reason':'explicit_unit_conversion'})
    else:
        scale = 1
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
    from ..layout.initial_seating import SEATING_RELATIONS
    from ..resources.scene_props import scene_prop_key
    from .scene_intent import source_scene_sections
    if any(isinstance(row, dict) and row.get('position') is None for row in subjects):
        sections = source_scene_sections(request)
        opening = sections[0]['text'] if sections else request or ''
        objects = {row['id']: row for row in subjects
                   if isinstance(row, dict) and isinstance(row.get('id'), str)}
        # Seed relation-owned roots before numeric normalization. Shared layout assigns
        # distinct seat positions before any scene state or camera is evaluated.
        for relation in result.get('relations') or ():
            if not isinstance(relation, dict):
                continue
            kind = relation.get('kind')
            subject, target = (relation.get(key) for key in ('subject', 'target'))
            if (not isinstance(kind, str) or kind not in SEATING_RELATIONS
                    or not isinstance(subject, str) or not isinstance(target, str)):
                continue
            actor, anchor = objects.get(subject, {}), objects.get(target, {})
            if (actor.get('kind') == 'human' and actor.get('position') is None
                    and anchor.get('kind') == 'prop' and scene_prop_key(anchor.get('label')) in SEATING_RELATIONS[kind]
                    and relation.get('scope') == 'initial' and relation.get('referenceFrame') == 'object'
                    and isinstance(relation.get('evidence'), str) and relation['evidence'].strip()
                    and relation['evidence'] in opening and isinstance(anchor.get('position'), list)
                    and len(anchor['position']) == 3
                    and all(type(n) in (int, float) and math.isfinite(n) for n in anchor['position'])):
                actor['position'] = anchor['position'][:]
                changes.append({'subject': subject, 'target': target, 'field': 'position',
                                'reason': 'initial_seating_anchor_seed'})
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
    from ..layout.prop_layout import recover_environment_dimensions
    changes.extend(recover_environment_dimensions(subjects, request))
    validate_physical_sizes(subjects)
    from .scene_relations import normalize_initial_ownership
    result, ownership_changes=normalize_initial_ownership(result,request)
    changes.extend(ownership_changes)
    beats = result.get('beats', [])
    if not isinstance(beats, list):
        raise CanonicalSceneError('beats는 배열이어야 합니다.')
    for index, beat in enumerate(beats):
        if not isinstance(beat, dict):
            raise CanonicalSceneError('연출 구간은 JSON 객체여야 합니다.')
        _normalize_continuity_wrapper(beat, index, changes)
        continuity = beat.get('continuity')
        if isinstance(continuity, dict) and 'continuity' in continuity:
            alias = continuity['continuity']
            if alias in ('continue', 'cut', 'reset') and continuity.get('mode', alias) == alias:
                continuity.setdefault('mode', alias)
                continuity.pop('continuity')
                changes.append({'path': f'beats[{index}].continuity.continuity',
                                'before': alias, 'reason': 'equivalent_continuity_mode'})
        camera = beat.get('camera')
        if isinstance(camera, dict):
            if 'timingEvidence' in camera and camera['timingEvidence'] is None:
                camera.pop('timingEvidence')
                changes.append({'path':f'beats[{index}].camera.timingEvidence','before':None,
                                'reason':'empty_misnested_timing_evidence'})
            aliases = {'movement': {'static':'locked', 'fixed':'locked', 'tracking':'track',
                                    'orbiting':'orbit', 'panning':'pan', 'push_in':'push',
                                    'pull_back':'pull', 'dolly_out':'pull'},
                       'framing': {'close_up':'close', 'closeup':'close', 'medium_shot':'medium',
                                   'wide_shot':'wide', 'full_shot':'full'},
                       'transition': {'hard_cut':'cut', 'smooth':'continuous'}}
            for key, spec in CAMERA['properties'].items():
                before = camera.get(key)
                if isinstance(before, str) and 'enum' in spec:
                    token = re.sub(r'[\s-]+', '_', before.strip().casefold())
                    after = aliases.get(key, {}).get(token, token)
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
            if action.get('position') is not None:
                position(action,path)
            name = action.get('action')
            if isinstance(name, str):
                normalized = _ACTIONS.get(name.casefold(),name.casefold())
                motion=action.get('motion')
                if (normalized in ('walk', 'run', 'move', 'approach') and action.get('target') in (None, 'camera')
                        and isinstance(motion, dict) and motion.get('reference') == 'target'):
                    from .scene_execution_links import _mentions_entity
                    quote = motion.get('evidence')
                    if isinstance(quote, str) and quote.strip() and quote in request:
                        tail = re.split(r'\s+카메라를?\s|[.!?;]|\band\b', quote, maxsplit=1, flags=re.I)[0]
                        candidates = [item['id'] for item in subjects if item.get('id') != action.get('subject')
                                      and _mentions_entity(tail, item)]
                        if len(candidates) == 1 and not re.search(r'카메라|\bcamera\b', tail, re.I):
                            before = action.get('target')
                            action['target'] = candidates[0]
                            changes.append({'path': path + '.target', 'before': before, 'after': candidates[0],
                                            'reason': 'motion_target_from_source_evidence', 'sourceQuote': quote})
                if normalized == 'approach' and (
                    any(row.get('id') == action.get('subject') and row.get('kind') == 'human' for row in subjects)
                    and any(row.get('id') == action.get('target') != action.get('subject') for row in subjects)
                    and (motion is None or isinstance(motion, dict) and motion.get('reference') in (None, 'target'))
                ):
                    before = deepcopy(motion)
                    normalized = 'walk'
                    motion = {'distance': None, 'evidence': None, 'mode': 'approach',
                              **(motion or {}), 'reference': 'target'}
                    if motion['mode'] is None:
                        motion['mode'] = 'approach'
                    if not motion['evidence']:
                        from .scene_intent import source_scene_sections
                        sections = source_scene_sections(request)
                        card = beat.get('card')
                        local = sections[card]['text'] if type(card) is int and 0<=card<len(sections) else ''
                        quote = re.search(r'거리(?:가|를)\s*좁(?:혀지(?:며|고|는|면서)|혀진다|히(?:며|고|면서)|힌다)', local)
                        if quote:
                            motion['evidence'] = quote[0]
                            if not re.search(r'\d+(?:\.\d+)?\s*(?:미터|m\b)|한\s*걸음',local,re.I):
                                motion['distance'] = None
                    action['motion'] = motion
                    changes.append({'path':path+'.motion','before':before,'after':deepcopy(motion),
                                    'reason':'registered_target_approach'})
                if (normalized=='move' and isinstance(motion,dict)
                        and motion.get('mode') in ('slow','backward','sideways','detour','pass_by','stairs_up','stairs_down','ramp')
                        and any(row.get('id')==action.get('subject') and row.get('kind')=='human' for row in subjects)):
                    normalized='walk'
                if isinstance(motion, dict) and motion.get('mode') == 'pass_by':
                    action['motion'] = {**motion, 'reference': 'target', 'distance': None}
                if normalized not in ACTIONS:
                    raise CanonicalSceneError(f'{path}.action: 지원하지 않는 동작 {name}')
                if normalized in HEAD_ACTIONS and action.get('bodyPart') not in (None,'head'):
                    changes.append({'path':path+'.bodyPart','before':action['bodyPart'],'after':'head',
                                    'reason':'head_only_action'})
                    action['bodyPart']='head'
                if normalized != name:
                    action['action'] = normalized
                    changes.append({'path':path+'.action','before':name,'after':normalized,'reason':'action_alias'})
    if 'beats' in result and 'subjects' in result:
        _detach_locomotion_prop_refs(result, request, changes)
    for index, beat in enumerate(beats):
        actions = beat.get('actions', [])
        roots = {}
        for action in actions:
            if action_channel(action.get('action'),action.get('bodyPart')) in ('movement', 'posture'):
                roots.setdefault(action.get('subject'), []).append(action)
        for action_index, action in enumerate(actions):
            candidates = roots.get(action.get('subject'), [])
            if action_channel(action.get('action'),action.get('bodyPart')) not in ('gesture', 'vocal', 'expression') or len(candidates) != 1:
                continue
            root = candidates[0]
            if not isinstance(root.get('position'), list) or type(root.get('yaw')) not in (int, float):
                continue
            if action.get('position') != root['position'] or action.get('yaw') != root['yaw']:
                before = {'position':deepcopy(action.get('position')), 'yaw':action.get('yaw')}
                action['position'], action['yaw'] = root['position'][:], root['yaw']
                changes.append({'path':f'beats[{index}].actions[{action_index}]',
                                'before':before,'after':{'position':action['position'][:],'yaw':action['yaw']},
                                'reason':'overlay_inherits_root_channel'})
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
                    and action_channel(other.get('action'),other.get('bodyPart')) in ('movement', 'posture')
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
