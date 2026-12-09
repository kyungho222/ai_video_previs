"""The model-independent boundary between authored responses and executable scenes."""
from copy import deepcopy
import math
import re
from .canonical_scene import normalize_scene, CanonicalSceneError
from .scene_response_adapter import extract_scene_object
from .scene_direction import compile_direction
from .scene_contract import VECTOR, action_channel, validate_scene
from .contract_validation import contract_issues
from .scene_intent import prepare_authored_direction
from .scene_correction import correct_scene
from .scene_relations import (prepare_initial_contacts, reconcile_relations, derive_movement_limits, RelationError,
    prioritize_relations,prepare_initial_ownership,apply_initial_distances,recalculate_relative_execution,connect_legacy_gaze,
    normalize_relation_references)
from .scene_state import normalize_support_relations, resolve_scene_state, resolve_initial_states, validate_support_state, resolve_terrain_paths
from .object_union import merge_requested_props

CONVENTIONS = {'positionAxes':['x','y','z'], 'sizeAxes':['width','depth','height'],
               'positionUnits':'metres', 'humanPositionAnchor':'feet',
               'propPositionAnchor':'base', 'gestureTargetAnchor':'separate_from_root'}


def _nullable_defaults(value, schema, changes, path=''):
    if isinstance(value,dict):
        for key,spec in schema.get('properties',{}).items():
            child=path+'.'+key if path else key
            kind=spec.get('type')
            if key not in value and key in schema.get('required',[]) and isinstance(kind,list) and 'null' in kind:
                value[key]=None
                changes.append({'path':child,'after':None,'reason':'nullable_field_unspecified'})
            elif key in value:
                _nullable_defaults(value[key],spec,changes,child)
    elif isinstance(value,list) and isinstance(schema.get('items'),dict):
        for index,item in enumerate(value):
            _nullable_defaults(item,schema['items'],changes,f'{path}[{index}]')


def _named_axes(value):
    result, changes = deepcopy(value), []
    def convert(row, field, names, path):
        if not isinstance(row, dict) or not isinstance(row.get(field), dict):
            return
        source=row[field]
        if set(source) != set(names):
            raise CanonicalSceneError(path+'.'+field+': 명시적 좌표 축이 누락되거나 중복됐습니다.')
        row[field]=[source[key] for key in names]
        changes.append({'path':path+'.'+field,'before':deepcopy(source),'after':row[field][:],
                        'reason':'explicit_named_axes'})
    if isinstance(result,dict):
        for i,subject in enumerate(result.get('subjects',[]) if isinstance(result.get('subjects'),list) else []):
            convert(subject,'size',('width','depth','height'),f'subjects[{i}]')
            convert(subject,'position',('x','y','z'),f'subjects[{i}]')
        for i,beat in enumerate(result.get('beats',[]) if isinstance(result.get('beats'),list) else []):
            for j,action in enumerate(beat.get('actions',[]) if isinstance(beat,dict) and isinstance(beat.get('actions'),list) else []):
                convert(action,'position',('x','y','z'),f'beats[{i}].actions[{j}]')
    return result, changes


def _restore_opening_travel_support(direction, source):
    """Move later seat support into its sit action and retain a proven walking surface."""
    from .resources.scene_props import scene_environment_type, scene_prop_key
    from .scene_intent import source_scene_sections
    from .scene_execution_links import _mentions_entity
    from .scene_state import _support_contains
    from .scenario.contract import scene_directive

    sections = source_scene_sections(source)
    beats = direction.get('beats')
    subjects = direction.get('subjects')
    relations = direction.get('relations')
    if (len(sections) < 2 or not isinstance(beats, list) or len(beats) < 2
            or not isinstance(relations, list) or not isinstance(subjects, list)):
        return []
    actions_by_card = [(beat.get('card'), [action for action in beat['actions'] if isinstance(action, dict)])
                       for beat in beats if isinstance(beat, dict) and isinstance(beat.get('actions'), list)]
    objects = {row['id']: row for row in subjects
               if isinstance(row, dict) and isinstance(row.get('id'), str)}
    opening = [directive[1] for line in sections[0]['text'].splitlines()
               if (directive := scene_directive(re.sub(r'^\s*[-*]\s+', '', line)))
               and directive[0] == 'action']
    changes, actors = [], []
    for row in relations[:]:
        if (not isinstance(row, dict) or row.get('kind') != 'supported_by'
                or row.get('scope') != 'initial'):
            continue
        if not all(isinstance(row.get(key), str) for key in ('subject', 'target')):
            continue
        actor = objects.get(row['subject'], {})
        seat = objects.get(row['target'], {})
        evidence = row.get('evidence')
        origin = actor.get('position')
        if (actor.get('kind') != 'human' or scene_prop_key(seat.get('label')) not in
                ('chair', 'bench', 'sofa', 'bed', 'subway_seat')
                or (actor.get('initialState') or {}).get('posture') not in (None, 'standing')
                or contract_issues(origin, VECTOR) or not isinstance(evidence, str) or not evidence
                or any(evidence in line for line in opening)
                or not any(evidence in section['text'] for section in sections[1:])):
            continue
        if not any(card == 0 and any(action.get('subject') == actor['id']
                   and action.get('action') in ('walk', 'run') for action in actions)
                   for card, actions in actions_by_card):
            continue
        if not any(type(card) is int and card > 0 and any(action.get('subject') == actor['id']
                   and action.get('action') == 'sit' and action.get('target') == seat['id']
                   for action in actions) for card, actions in actions_by_card):
            continue
        candidates = [(obj, line) for obj in objects.values() for line in opening
                      if scene_environment_type(obj.get('label')) == 'floor'
                      and not contract_issues(obj.get('position'), VECTOR)
                      and not contract_issues(obj.get('size'), VECTOR)
                      and type(obj.get('yaw', 0)) in (int, float)
                      and _mentions_entity(line, obj) and _mentions_entity(line, actor)
                      and re.search(r'걷|걸어|달리|\b(?:walk|run)\w*\b', line, re.I)
                      and _support_contains(obj, origin)]
        floor_ids = {obj['id'] for obj, _ in candidates}
        if len(floor_ids) != 1:
            continue
        floor, quote = candidates[0]
        relations.remove(row)
        after = {'subject': actor['id'], 'target': floor['id'], 'kind': 'supported_by',
                 'scope': 'entire', 'referenceFrame': 'world', 'evidence': quote}
        if not any(isinstance(other, dict) and other.get('subject') == actor['id'] and other.get('target') == floor['id']
                   and other.get('kind') == 'supported_by' for other in relations):
            relations.append(after)
        actors.append((actor, floor, quote))
        changes.append({'path': 'relations', 'before': row, 'after': after,
                        'reason': 'later_seat_support_replaced_by_opening_travel_surface'})
    if len(actors) == 2 and actors[0][1]['id'] == actors[1][1]['id']:
        (first, floor, quote), (second, _, _) = actors
        from .resources.scene_motion import _scene_rotate_xy
        if re.search(r'나란히|side.by.side', quote, re.I) and not re.search(r'좌표|coordinates?', quote, re.I):
            yaw = first.get('yaw') or 0
            delta = _scene_rotate_xy([b - a for a, b in zip(first['position'], second['position'])], -yaw)
            if abs(delta[0]) < .25 and abs(delta[1]) > .35:
                center = [(a + b) / 2 for a, b in zip(first['position'], second['position'])]
                lateral = _scene_rotate_xy([max(.45, abs(delta[1]) / 2), 0, 0], yaw)
                locations = [[center[i] + sign * lateral[i] for i in range(3)] for sign in (-1, 1)]
                if all(_support_contains(floor, position) for position in locations):
                    for actor, position in zip((first, second), locations):
                        changes.append({'path': 'subjects', 'subject': actor['id'],
                                        'before': actor['position'], 'after': position,
                                        'reason': 'explicit_side_by_side_opening_formation'})
                        actor['position'] = position
    return changes


def _restore_first_tread(direction, source):
    from .resources.scene_motion import _scene_rotate_xy
    from .resources.scene_props import scene_prop_key, scene_terrain_height
    from .scene_execution_links import _is_clause_subject

    objects = {obj['id']: obj for obj in direction.get('subjects', []) if isinstance(obj, dict) and 'id' in obj}
    sole_actor = sum(obj.get('kind') == 'human' for obj in objects.values()) == 1
    relations = direction.get('relations') or []
    changes = []
    for beat in direction.get('beats') or []:
        if not isinstance(beat, dict):
            continue
        actions = beat.get('actions') or []
        for step in list(actions):
            if not isinstance(step, dict) or step.get('action') != 'step_up':
                continue
            actor, stair = (objects.get(step.get(field), {}) for field in ('subject', 'target'))
            if (actor.get('kind') != 'human' or stair.get('kind') != 'prop' or scene_prop_key(stair.get('label')) != 'stairs'
                    or any(obj.get('geometryLocked') or contract_issues(obj.get('position'), VECTOR) for obj in (actor, stair))
                    or contract_issues(stair.get('size'), VECTOR) or not all(value > 0 for value in stair['size'])
                    or any(r.get('kind') == 'supported_by' and r.get('subject') in (actor['id'], stair['id']) for r in relations)):
                continue
            evidence = next((clause.strip() for clause in re.split(r'[.!?;\n]', source)
                             if (sole_actor or _is_clause_subject(clause, actor))
                             and re.search(r'첫\s*(?:번째\s*)?(?:계단|단).{0,25}올라', clause)
                             and not re.search(r'않|금지|\d+(?:\.\d+)?\s*(?:m\b|cm\b|미터|센티)', clause)), None)
            if not evidence or re.search(r'\[\s*-?\d+[^\]]*,[^\]]*\]', source):
                continue
            origin, root = actor['position'], stair['position']
            yaw = stair.get('yaw') or 0
            local = _scene_rotate_xy([a-b for a,b in zip(origin, root)], -yaw)
            if local[1] >= -.5 * stair['size'][1] or abs(local[0]) >= .4 * stair['size'][0]:
                continue
            # Use the grounded first tread when the authored stairs are elevated
            # without a supporting object or source elevation.
            if root[2] > origin[2] and re.search(r'낮은\s*계단', source):
                stair['position'] = root = [*root[:2], origin[2]]
            offset = _scene_rotate_xy([local[0], -.4 * stair['size'][1], 0], yaw)
            x, y = root[0] + offset[0], root[1] + offset[1]
            destination = [x, y, scene_terrain_height(stair, x, y, origin[2])]
            slot = actions.index(step)
            previous = actions[slot - 1] if slot else None
            if (isinstance(previous, dict) and previous.get('action') == 'walk'
                    and previous.get('subject') == actor['id'] and previous.get('target') == stair['id']
                    and not (previous.get('motion') or {}).get('evidence')):
                actions.remove(previous)
            before = deepcopy(step)
            step.update(action='walk', position=destination, yaw=yaw,
                        motion={'reference': 'absolute', 'mode': 'stairs_up', 'distance': None, 'evidence': evidence})
            direction['relations'] = relations = [r for r in relations if not (
                r.get('subject') == actor['id'] and r.get('target') == stair['id']
                and r.get('kind') == 'in_front_of' and r.get('scope') in (None, 'initial')
                and re.search(r'(?:계단)\s*앞', str(r.get('evidence') or '')))]
            if re.search(r'멈추|정지', evidence) and actions[-1] is step:
                actions.append({'subject': actor['id'], 'action': 'idle', 'target': None, 'role': 'performer',
                                'position': destination[:], 'yaw': yaw})
            changes.append({'subject': actor['id'], 'target': stair['id'], 'before': before, 'after': deepcopy(step),
                            'sourceQuote': evidence, 'reason': 'source_first_tread_geometry'})
    return changes


def _order_door_crossing(direction, source):
    from .resources.scene_props import scene_prop_key
    from .scene_execution_links import _mentions_entity

    objects = {obj['id']: obj for obj in direction.get('subjects', []) if isinstance(obj, dict) and 'id' in obj}
    changes = []
    for beat in direction.get('beats') or []:
        if not isinstance(beat, dict):
            continue
        actions = beat.get('actions') or []
        if len(actions) != 2 or not all(isinstance(action, dict) for action in actions):
            continue
        opening, walk = actions
        door = objects.get(opening.get('target'), {})
        actor = objects.get(opening.get('subject'), {})
        if (opening.get('action') != 'open_door' or walk.get('action') != 'walk'
                or door.get('kind') != 'prop' or scene_prop_key(door.get('label')) != 'door'
                or actor.get('kind') != 'human' or walk.get('subject') != actor['id']
                or walk.get('target') is not None or walk.get('position') is not None):
            continue
        evidence = next((clause.strip() for clause in re.split(r'[.!?;\n]', source)
                         if _mentions_entity(clause, door) and re.search(r'열린\s*뒤.{0,45}통과', clause)
                         and not re.search(r'않|금지|\d+\s*초', clause)), None)
        if not evidence:
            continue
        walk.update(target=door['id'], motion={'reference':'target','mode':'slow','distance':None,'evidence':evidence})
        if re.search(r'닫힌\s*문', source) and door.get('doorInitialOpen') is None:
            door['doorInitialOpen'] = False
        idle = {'subject':actor['id'],'action':'idle','target':None,'role':'performer'}
        # The mixed phase compiler already sequences a gesture between root
        # states. Give the hinge operation a phase before the crossing starts.
        actions.insert(0, dict(idle))
        if re.search(r'멈추|정지', evidence):
            actions.append(dict(idle))
        changes.append({'subject':actor['id'],'target':door['id'],'sourceQuote':evidence,
                        'reason':'source_door_open_before_crossing'})
    return changes


def complete_authored_execution_values(direction, *, source='', recover_invalid=False):
    """Resolve absent execution values and recognizable semantic aliases in Python."""
    changes = _restore_opening_travel_support(direction, source)
    changes.extend(_restore_first_tread(direction, source))
    changes.extend(_order_door_crossing(direction, source))
    changes.extend(inherit_action_positions(direction, source=source, recover_invalid=recover_invalid))
    subjects, beats = direction.get('subjects'), direction.get('beats')
    if not isinstance(subjects, list) or not isinstance(beats, list):
        return changes
    from .resources.scene_motion import EXPRESSION_ACTIONS, face_camera_yaw
    from .resources.scene_props import scene_prop_key
    from .scene_relations import object_reference_candidates
    from .scene_intent import source_quote_match, source_scene_sections
    from .scene_execution_links import _is_clause_subject
    from .scenario.contract import scene_directive

    sections = source_scene_sections(source)

    objects = {row['id']: row for row in subjects if isinstance(row, dict) and isinstance(row.get('id'), str)}
    positions = {ident: row['position'] for ident, row in objects.items()
                 if not contract_issues(row.get('position'), VECTOR)}

    def heading_between(actor, target, fallback):
        if isinstance(actor, str) and actor in positions and isinstance(target, str) and target in positions:
            return face_camera_yaw(positions[actor], positions[target], fallback)
        return fallback

    for index, row in enumerate(subjects):
        if not isinstance(row, dict) or row.get('yaw') is not None:
            continue
        state = row.get('initialState') if isinstance(row.get('initialState'), dict) else {}
        ident = row.get('id')
        target = state.get('facingTarget')
        candidates = object_reference_candidates(subjects, target) if isinstance(target, str) else set()
        resolved = next(iter(candidates)) if len(candidates) == 1 and state.get('facingPart') != 'head' else None
        yaw = heading_between(ident, resolved, 0)
        row['yaw'] = yaw
        changes.append({'path': f'subjects[{index}].yaw', 'after': yaw,
                        'reason': 'initial_facing_heading' if resolved else 'initial_forward_axis'})
    headings = {ident: row['yaw'] for ident, row in objects.items()
                if type(row.get('yaw')) in (int, float) and math.isfinite(row['yaw'])}
    for index, beat in enumerate(beats):
        actions = beat.get('actions') if isinstance(beat, dict) else None
        if not isinstance(actions, list):
            continue
        card = beat.get('card', index)
        excerpt = (sections[card]['text'] if type(card) is int and 0 <= card < len(sections)
                   else source if not sections and len(beats) == 1 else '')
        for head in list(actions):
            if (not isinstance(head, dict) or head.get('action') != 'turn' or head.get('bodyPart') != 'head'
                    or not isinstance(head.get('subject'), str) or not isinstance(head.get('target'), str)
                    or objects.get(head['target'], {}).get('kind') != 'human'):
                continue
            actor = objects.get(head['subject'], {})
            listeners = [action for action in actions if isinstance(action, dict) and action.get('action') == 'listen'
                         and action.get('subject') == head['subject'] and action.get('target') == head['target']]
            evidence = next((clause.strip() for clause in re.split(r'[.!?;\n]', excerpt)
                             if re.search(r'(?:계속|지속적으로)\s*(?:응시|바라)|\bkeep(?:s)?\s+(?:looking|watching)\b', clause, re.I)
                             and not re.search(r'응시하지|바라보지|\bnot\s+(?:keep|look|watch)', clause, re.I)
                             and actor and _is_clause_subject(re.split(r'동안|\bwhile\b', clause, flags=re.I)[-1], actor)), None)
            if len(listeners) == 1 and evidence:
                head['tracking'] = 'continuous'
                actions.remove(listeners[0])
                changes.append({'path': f'beats[{index}].actions', 'subject': head['subject'], 'target': head['target'],
                                'sourceQuote': evidence, 'reason': 'redundant_listen_resolved_to_continuous_head_gaze'})
        beat_heading = headings.copy()
        positions_before_beat = positions.copy()
        roots = {}
        for slot, action in enumerate(actions):
            if not isinstance(action, dict):
                continue
            actor = action.get('subject')
            channel = action_channel(action.get('action'), action.get('bodyPart'))
            if not isinstance(actor, str) or actor not in headings or channel not in ('movement', 'posture'):
                continue
            if action.get('yaw') is None:
                yaw = headings[actor]
                if action.get('action') in ('turn', 'walk', 'run', 'fly', 'move'):
                    motion = action.get('motion') if isinstance(action.get('motion'), dict) else {}
                    if motion.get('mode') not in ('backward', 'sideways', 'retreat'):
                        yaw = heading_between(actor, action.get('target'), yaw)
                        position = action.get('position')
                        if (action.get('target') is None and actor in positions and
                                not contract_issues(position, VECTOR) and action.get('action') != 'turn'):
                            yaw = face_camera_yaw(positions[actor], position, yaw)
                action['yaw'] = yaw
                changes.append({'path': f'beats[{index}].actions[{slot}].yaw',
                                'subject': actor, 'after': yaw, 'reason': 'root_heading_resolved'})
            if type(action['yaw']) in (int, float) and math.isfinite(action['yaw']):
                headings[actor] = action['yaw']
                roots.setdefault(actor, []).append(action)
            if not contract_issues(action.get('position'), VECTOR):
                positions[actor] = action['position']
        expressions = {(a.get('subject'), a.get('action')) for a in actions if isinstance(a, dict)
                       and isinstance(a.get('subject'), str) and a.get('action') in EXPRESSION_ACTIONS}
        overlays = []
        intent_candidates = {action['intent'].strip() for action in actions if isinstance(action, dict)
                             and action.get('action') != 'speak' and isinstance(action.get('intent'), str)}
        if not beat.get('intent') and len(intent_candidates) == 1:
            intent = next(iter(intent_candidates))
            if source_quote_match(intent, source):
                beat['intent'] = intent
        for slot, action in enumerate(actions):
            if not isinstance(action, dict):
                continue
            actor = action.get('subject')
            path = f'beats[{index}].actions[{slot}]'
            interaction_target = action.get('interactionTarget')
            if (action.get('action') == 'turn_page' and isinstance(interaction_target, str)
                    and action.get('target') in (None, interaction_target)):
                prop = objects.get(interaction_target, {})
                if prop.get('kind') == 'prop' and scene_prop_key(prop.get('label')) in ('book', 'document'):
                    before = {key: action.get(key) for key in ('target', 'interactionTarget')}
                    action.update(target=interaction_target, interactionTarget=None)
                    changes.append({'path': path, 'before': before, 'after': {'target': interaction_target},
                                    'reason': 'single_prop_operation_target_resolved'})
            if isinstance(actor, str) and actor in beat_heading and action.get('yaw') is None:
                choices = roots.get(actor, [])
                yaw = choices[0]['yaw'] if len(choices) == 1 else beat_heading[actor]
                action['yaw'] = yaw
                changes.append({'path': path + '.yaw', 'subject': actor, 'after': yaw,
                                'reason': 'action_heading_inherited'})
            if 'intent' in action:
                intent = action.pop('intent')
                # Vocal text is bound from the original script by prepare_source_dialogue.
                changes.append({'path': path + '.intent', 'before': intent, 'subject': actor,
                                'sourceCards': [beat['card']] if type(beat.get('card')) is int else [],
                                'reason': 'action_intent_preserved_in_source_contract'})
            if 'expression' not in action:
                continue
            authored = action.pop('expression')
            expression = authored.strip().casefold() if isinstance(authored, str) else None
            can_overlay = (expression in EXPRESSION_ACTIONS and isinstance(actor, str)
                           and objects.get(actor, {}).get('kind') == 'human'
                           and action.get('yaw') is not None and not contract_issues(action.get('position'), VECTOR))
            if can_overlay and (actor, expression) not in expressions:
                expressions.add((actor, expression))
                overlays.append({'subject': actor, 'action': expression, 'target': None,
                                 'position': action['position'][:], 'yaw': action['yaw'], 'role': 'performer'})
            changes.append({'path': path + '.expression', 'before': authored, 'subject': actor,
                            'sourceCards': [beat['card']] if type(beat.get('card')) is int else [],
                            'reason': 'expression_channel_mapped' if can_overlay else 'expression_unresolved'})
        card = beat.get('card', index)
        if type(card) is int and 0 <= card < len(sections):
            points = [row for row in actions if isinstance(row, dict) and row.get('action') == 'point']
            for line in sections[card]['text'].splitlines():
                directive = scene_directive(re.sub(r'^\s*[-*]\s+', '', line))
                if not directive or directive[0] != 'action':
                    continue
                for clause in re.split(r'[.!?]', directive[1]):
                    named = [row for row in objects.values() if row.get('kind') == 'human'
                             and _is_clause_subject(clause, row)]
                    if (len(points) == 1 and len(named) == 1 and re.search(r'가리킨|가리키|\bpoints?\b', clause, re.I)
                            and not re.search(r'가리키지\s*않|\b(?:never|does not|do not)\s+point', clause, re.I)):
                        point, actor = points[0], named[0]['id']
                        if actor in positions and point.get('subject') != actor:
                            before = point.get('subject')
                            point.update(subject=actor, position=positions[actor][:], yaw=headings.get(actor, 0))
                            changes.append({'path': f'beats[{index}].actions', 'before': before, 'after': actor,
                                            'reason': 'pointing_actor_restored_from_source'})
                    if not re.search(r'끄덕|\bnods?\b', clause, re.I) or re.search(
                            r'끄덕(?:이|이지)?\s*(?:않|지\s*않)|\b(?:never|does not|do not)\s+nod', clause, re.I):
                        continue
                    actors = [row for row in objects.values() if row.get('kind') == 'human'
                              and _is_clause_subject(clause, row)]
                    if len(actors) == 1:
                        actor = actors[0]['id']
                        if actor in positions and not any(isinstance(a, dict) and a.get('subject') == actor and action_channel(
                                a.get('action'), a.get('bodyPart')) == 'gaze' for a in actions + overlays):
                            overlays.append({'subject': actor, 'action': 'nod', 'role': 'performer',
                                             'position': positions[actor][:], 'yaw': headings.get(actor, 0)})
                            changes.append({'path': f'beats[{index}].actions', 'subject': actor,
                                            'reason': 'source_nod_restored', 'sourceQuote': clause.strip()})
        actions.extend(overlays)
        for pair in actions:
            if not isinstance(pair, dict) or pair.get('action') != 'hold_hands':
                continue
            actor, partner = pair.get('subject'), pair.get('target')
            if not isinstance(actor, str) or not isinstance(partner, str) or actor not in positions or partner not in positions:
                continue
            points = [row for row in actions if isinstance(row, dict) and row.get('subject') == actor
                      and row.get('action') == 'point']
            if len(points) != 1 or pair.get('hand') or points[0].get('hand'):
                continue
            angle = math.radians(pair.get('yaw') or 0)
            lateral = sum((positions[partner][i] - positions[actor][i]) * axis
                          for i, axis in enumerate((math.cos(angle), math.sin(angle))))
            if abs(lateral) > .05:
                pair['hand'] = 'right' if lateral > 0 else 'left'
                points[0]['hand'] = 'left' if lateral > 0 else 'right'
                changes.append({'path': f'beats[{index}].actions', 'subject': actor,
                                'reason': 'inside_hand_contact_and_free_hand_point'})
        # Concurrent upper-body tracks share the compiled root endpoint.
        for actor, root_commands in roots.items():
            moving = [row for row in root_commands if row.get('action') in ('walk', 'run', 'move')]
            if len(moving) != 1:
                continue
            move = moving[0]
            for action in actions:
                if (action.get('subject') == actor and action is not move
                        and action_channel(action.get('action'), action.get('bodyPart')) in ('vocal', 'gesture', 'expression')
                        and (action.get('position') == positions_before_beat.get(actor)
                             or any(action.get('position') == row.get('position') for row in root_commands))):
                    action.update(position=move['position'][:], yaw=move['yaw'])
        for slot, action in enumerate(actions):
            if action.get('action') != 'reach' or action.get('hand') or not action.get('target'):
                continue
            next_grip = next((row for row in actions[slot + 1:] if row.get('subject') == action.get('subject')
                              and action_channel(row.get('action'), row.get('bodyPart')) == 'gesture'), None)
            if (next_grip and next_grip.get('action') == 'hold' and next_grip.get('target') == action['target']
                    and next_grip.get('hand') in ('left', 'right')):
                action['hand'] = next_grip['hand']
                changes.append({'path': f'beats[{index}].actions[{slot}].hand', 'after': action['hand'],
                                'reason': 'reach_inherits_following_grip_hand'})
    return changes


def _supported_walk_endpoint(origin, yaw, distance, support):
    from .scene_state import _support_contains, support_top

    angle = math.radians(yaw)
    axis = (-math.sin(angle), math.cos(angle))
    def endpoint(length):
        return [origin[0] + axis[0] * length, origin[1] + axis[1] * length, support_top(support)]

    if not _support_contains(support, origin):
        return None
    if _support_contains(support, endpoint(distance)):
        return endpoint(distance)
    low, high = 0., distance
    for _ in range(18):
        step = (low + high) / 2
        if _support_contains(support, endpoint(step)):
            low = step
        else:
            high = step
    return endpoint(low) if low >= .1 else None


def inherit_action_positions(direction, *, source='', recover_invalid=False):
    """Supply root coordinates before relationship code reads action positions."""
    subjects = direction.get('subjects')
    beats = direction.get('beats')
    if not isinstance(subjects, list) or not isinstance(beats, list):
        return []
    positions = {row['id']: row['position'] for row in subjects
                 if isinstance(row, dict) and isinstance(row.get('id'), str)
                 and not contract_issues(row.get('position'), VECTOR)}
    from .resources.scene_props import scene_environment_type
    from .scene_intent import source_scene_sections

    objects = {row['id']: row for row in subjects
               if isinstance(row, dict) and isinstance(row.get('id'), str) and row['id'] in positions}
    sections = source_scene_sections(source)
    supports = {}
    for relation in direction.get('relations') or []:
        if not isinstance(relation, dict) or relation.get('kind') != 'supported_by':
            continue
        target = relation.get('target')
        actor = relation.get('subject')
        if isinstance(target, str) and target in objects and isinstance(actor, str):
            supports.setdefault(actor, set()).add(target)
    travel_actions = {'walk', 'run', 'move', 'fly'}
    changes = []
    for index, beat in enumerate(beats):
        actions = beat.get('actions') if isinstance(beat, dict) else None
        if not isinstance(actions, list):
            continue
        beat_start = positions.copy()
        for slot, action in enumerate(actions):
            actor = action.get('subject') if isinstance(action, dict) else None
            if not isinstance(actor, str) or actor not in beat_start:
                continue
            name = action.get('action')
            channel = action_channel(name, action.get('bodyPart'))
            motion = action.get('motion') if isinstance(action.get('motion'), dict) else {}
            position = action.get('position')
            missing = position is None or recover_invalid and bool(contract_issues(position, VECTOR))
            if not missing:
                if (channel in ('movement', 'posture') and motion.get('reference') != 'target'
                        and not contract_issues(position, VECTOR)):
                    positions[actor] = position
                continue
            target = action.get('target')
            registered_target = isinstance(target, str) and target in beat_start and target != actor
            distance = motion.get('distance')
            directed_motion = (motion.get('mode') in ('backward', 'sideways', 'stairs_up', 'stairs_down', 'ramp')
                               and type(distance) in (int, float) and distance > 0)
            can_resolve = (registered_target and motion.get('reference') != 'absolute') or directed_motion
            if name in ('walk', 'run') and registered_target and not motion:
                action['motion'] = {'reference': 'target', 'mode': 'approach', 'distance': None, 'evidence': None}
            fallback = positions[actor] if channel in ('movement', 'posture') else beat_start[actor]
            path = f'beats[{index}].actions[{slot}]'
            if (name in ('walk', 'run') and target is None and motion.get('reference') == 'target'
                    and motion.get('mode') in (None, 'linear', 'slow') and objects[actor].get('kind') == 'human'
                    and type(distance) in (int, float) and math.isfinite(distance) and distance > 0):
                card = beat.get('card', index)
                local = sections[card]['text'] if type(card) is int and 0 <= card < len(sections) else ''
                support_ids = supports.get(actor, set())
                if len(support_ids) == 1:
                    support = objects[next(iter(support_ids))]
                    yaw = action.get('yaw')
                    if yaw is None:
                        yaw = objects[actor].get('yaw')
                    if (scene_environment_type(support.get('label')) == 'floor'
                            and not contract_issues(support.get('size'), VECTOR)
                            and type(yaw) in (int, float) and math.isfinite(yaw)
                            and re.search(r'걷|걸어|달리|\b(?:walk|run)\w*\b', local, re.I)
                            and not re.search(r'걷지\s*않|걸어가지\s*않|\b(?:never|do not)\s+(?:walk|run)', local, re.I)):
                        position = _supported_walk_endpoint(fallback, yaw, distance, support)
                        if position is not None:
                            action.update(position=position, motion={**motion, 'reference': 'absolute'})
                            positions[actor] = position
                            changes.append({'path': path, 'reason': 'bounded_forward_motion_on_support',
                                            'subject': actor, 'target': support['id'], 'after': position[:]})
                            continue
            if isinstance(name, str) and name in travel_actions and not can_resolve:
                original = deepcopy(action)
                replacement = {key: action[key] for key in ('subject', 'yaw', 'role') if key in action}
                action.clear()
                action.update(replacement, action='idle', target=None, position=fallback[:])
                changes.append({'path': path, 'reason': 'unverified_movement_destination',
                                'sourceCards': [beat['card']] if type(beat.get('card')) is int else [],
                                'originalAction': original, 'status': 'deferred'})
            else:
                action['position'] = fallback[:]
                changes.append({'path': path + '.position', 'before': position, 'after': fallback[:],
                                'reason': 'missing_destination_preserved_position'})
        final_roots = {action['subject']: action for action in actions if isinstance(action, dict)
                       and isinstance(action.get('subject'), str) and action['subject'] in positions
                       and action_channel(action.get('action'), action.get('bodyPart')) in ('movement', 'posture')}
        seats = {}
        for actor, action in final_roots.items():
            target = action.get('target')
            if action.get('action') == 'sit' and isinstance(target, str) and target in objects:
                seats.setdefault(target, set()).add(actor)
        from .resources.scene_props import scene_prop_key, scene_support_bounds
        for target, actors in seats.items():
            seat = objects[target]
            if (scene_prop_key(seat.get('label')) not in ('chair', 'bench', 'sofa', 'bed', 'subway_seat')
                    or contract_issues(seat.get('size'), VECTOR)):
                continue
            angle = math.radians(seat.get('yaw') or 0)
            axis = (math.cos(angle), math.sin(angle))
            ordered = sorted(actors, key=lambda actor: (sum(positions[actor][i] * axis[i] for i in range(2)), actor))
            low, high = scene_support_bounds(seat)
            for rank, actor in enumerate(ordered):
                fraction = (rank + .5) / len(ordered)
                offset = (low[0] + (high[0] - low[0]) * fraction) * seat['size'][0]
                positions[actor] = [seat['position'][i] + axis[i] * offset for i in range(2)] + [positions[actor][2]]
    return changes


def _restore_named_prop_operations(direction, source):
    """Bind explicit one-prop operations to their actor and a proven prop ID."""
    from .scene_intent import source_scene_sections
    from .scene_execution_links import _is_clause_subject
    from .resources.scene_props import scene_prop_key
    from .scenario.contract import scene_directive
    from .object_union import _mentions

    sections = source_scene_sections(source)
    beats = direction.get('beats', [])
    objects = {obj['id']: obj for obj in direction.get('subjects', [])}
    people = [obj for obj in objects.values() if obj.get('kind') == 'human']
    # The operation grammar is based on object affordances, independent of place.
    operations = {
        'turn_page': (r'\b(?:turn|flip)(?:s|ed|ping|ing)?\s+(?:a\s+|the\s+)?pages?\b|(?:책장|페이지|쪽|자료|서류|문서)(?:을|를)\s*(?:한\s*장\s*)?넘(?:기|겨|긴)', {'book', 'document'}),
    }
    changes = []
    for index, beat in enumerate(beats):
        card = beat.get('card')
        if sections and (type(card) is not int or not 0 <= card < len(sections)):
            continue
        excerpt = sections[card]['text'] if sections else source if len(beats) == 1 else ''
        actions = beat.get('actions', [])
        for line in excerpt.splitlines():
            directive = scene_directive(re.sub(r'^[-*+]\s+', '', line.strip()))
            if (directive and directive[0] != 'action') or re.search(r'["“”]', line):
                continue
            for clause in re.split(r'[.!?;]', line):
                if re.search(r'않|금지|말아|\b(?:never|not|without)\b', clause, re.I):
                    continue
                for operation, (pattern, roles) in operations.items():
                    match = re.search(pattern, clause, re.I)
                    if not match:
                        continue
                    actors = [actor for actor in people if _is_clause_subject(clause[:match.start()], actor)]
                    if len(actors) != 1:
                        continue
                    actor = actors[0]
                    action_rows = [a for a in actions if a.get('subject') == actor['id']]
                    candidates = {o['id'] for o in objects.values() if o['kind'] == 'prop' and scene_prop_key(o.get('label')) in roles}
                    named = {role for role, _ in _mentions(match[0], include_unmodeled=True)} & roles
                    if named:
                        candidates = {i for i in candidates if scene_prop_key(objects[i]['label']) in named}
                    valid = [a for a in action_rows if a.get('action') == operation and a.get('target') in candidates
                             and a.get('interactionTarget') in (None, a.get('target'))]
                    if valid:
                        continue
                    relevant = [a for a in action_rows if a.get('action') in (operation, 'hold', 'turn')
                                and a.get('ownership') in (None, 'keep') and not a.get('releaseTarget')
                                and (a.get('target') in candidates or a.get('interactionTarget') in candidates)]
                    targets = {a[key] for a in relevant for key in ('target', 'interactionTarget') if a.get(key) in candidates}
                    held = {r['prop'] for r in direction.get('initialOwnership') or []
                            if r.get('owner') == actor['id'] and r.get('prop') in candidates}
                    choices = targets or held or candidates
                    if len(choices) != 1 or len(relevant) > 1:
                        continue
                    target = next(iter(choices))
                    if relevant:
                        action = relevant[0]
                        # Preserve turns with independent evidence of physical orientation.
                        if action.get('action') == 'turn' and re.search(r'몸을|고개를|방향을|\bturns?\s+(?:towards?|to face)\b', clause, re.I):
                            continue
                    else:
                        action = {'subject': actor['id'], 'position': actor.get('position'), 'yaw': actor.get('yaw'),
                                  'role': 'performer'}
                        actions.append(action)
                    for key in ('bodyPart', 'tracking'):
                        action.pop(key, None)
                    action.update(action=operation, target=target, interactionTarget=None, ownership=None,
                                  releaseTarget=None, motion=None)
                    changes.append({'beat': index, 'subject': actor['id'], 'target': target,
                                    'sourceQuote': clause.strip(), 'reason': 'source_single_prop_operation_restored'})
    return changes


def adapt_scene_response(response, *, request, duration, titles=()):
    raw=deepcopy(extract_scene_object(response))
    changes, normalized_changes, adjustments = [], [], []
    normalized = direction = None
    try:
        named, changes=_named_axes(raw)
        from .scene_direction import DIRECTION_SCHEMA
        _nullable_defaults(named,DIRECTION_SCHEMA,changes)
        normalized, normalized_changes=normalize_scene(named,request=request)
        conflicts = [change for change in normalized_changes if change['reason'] == 'continuity_field_conflict']
        if conflicts:
            from .scene_contract import SceneValidationError
            raise SceneValidationError([
                {'path': change['path'], 'message': 'continuity field conflict', 'alternatives': change['before']}
                for change in conflicts
            ])
        direction, adjustments=prepare_authored_direction(normalized, request, duration=duration)
        changes.extend(_restore_named_prop_operations(direction, request))
        changes.extend(complete_authored_execution_values(direction, source=request))
        from .scene_relations import repair_authored_destinations
        direction,destination_changes=repair_authored_destinations(direction,request)
        adjustments.extend(destination_changes)
        execution=compile_direction(direction,duration,titles,adjustments=adjustments,source=request)
    except (ValueError,TypeError,KeyError,AttributeError) as error:
        error.scene_adapter_trace = {'version':1, 'raw':raw, 'normalized':normalized,
                                     'direction':direction,'changes':changes+normalized_changes,
                                     'adjustments':adjustments}
        raise
    return {'version':1, 'raw':raw, 'normalized':normalized, 'direction':direction,
            'execution':execution, 'changes':changes+normalized_changes,
            'adjustments':adjustments, 'conventions':deepcopy(CONVENTIONS)}


def retain_spatial_context(design, relations, *, diagnostics=None):
    result=deepcopy(design)
    relations,report=normalize_relation_references(result,relations)
    if diagnostics is not None:diagnostics.append(report)
    if report['issues']:
        import logging,json
        logging.getLogger('uvicorn.error').warning('[previs-reference] %s',json.dumps(report,ensure_ascii=False))
    result['spatialContext']={'relations':[
        {'subject':r['subject'],'target':r['target'],'kind':r.get('kind','unsupported'),
         'scope':r.get('scope','entire'),'referenceFrame':r.get('referenceFrame','world')} for r in relations if isinstance(r,dict)
        and isinstance(r.get('subject'),str) and isinstance(r.get('target'),str)
        and isinstance(r.get('kind','unsupported'),str) and isinstance(r.get('scope','entire'),str)]}
    return result


def _place_seated_grip_props(execution, sections):
    """Put a source-described nearby prop beside its seat before reaching."""
    from .resources.scene_motion import _scene_rotate_xy
    from .resources.scene_props import scene_support_bounds, scene_support_is_planar
    from .scene_state import support_top
    from .scene_execution_links import _mentions_entity
    from .scenario.contract import scene_directive

    objects = {row['id']: row for row in execution['subjects']}
    tracks = execution['tracks']
    placed = {row.get('prop') for row in execution.get('initialOwnership', [])}
    links = execution.get('spatialContext', {}).get('relations', [])
    placed.update(row['subject'] for row in links if row['kind'] in ('attached_to', 'inside'))
    changes = []
    for hold in tracks:
        prop = objects.get(hold.get('target'))
        card = hold.get('sourceCard')
        if (hold['action'] != 'hold' or hold.get('ownership') not in (None, 'keep')
                or not prop or prop['kind'] != 'prop' or prop['id'] in placed or prop.get('geometryLocked')
                or any(row['subject'] == prop['id'] for row in tracks)
                or type(card) is not int or not 0 <= card < len(sections)):
            continue
        lines = [directive[1] for line in sections[card]['text'].splitlines()
                 if (directive := scene_directive(re.sub(r'^\s*[-*]\s+', '', line)))
                 and directive[0] == 'action']
        local = [line for line in lines if _mentions_entity(line, prop)]
        if (not any(re.search(r'옆에\s*(?:놓|둔|있는)|\b(?:beside|next to)\b', line, re.I) for line in local)
                or any(re.search(r'바닥|테이블|탁자|선반|좌표|\bfloor\b|\btable\b|\bshelf\b', line, re.I) for line in local)):
            continue
        seats = [row for row in tracks if row['subject'] == hold['subject'] and row['action'] == 'sit'
                 and row.get('sourceCard') == card and row['start'] <= hold['start']]
        if len(seats) != 1:
            continue
        pose = seats[0]
        seat = objects.get(pose.get('target'))
        if not seat or not scene_support_is_planar(seat):
            continue
        if any(row['subject'] == prop['id'] and row['kind'] == 'supported_by' and row['target'] != seat['id']
               for row in links):
            continue
        low, high = scene_support_bounds(seat)
        side = -1 if hold.get('hand') == 'left' else 1
        offset = _scene_rotate_xy([side * .34, .14, 0.], pose['yaw'])
        desired = [pose['position'][i] + offset[i] - seat['position'][i] for i in range(3)]
        local_pos = _scene_rotate_xy(desired, -seat['yaw'])
        for axis in range(2):
            margin = prop['size'][axis] / 2
            minimum = low[axis] * seat['size'][axis] + margin
            # Keep the centre well on the seat while allowing a small front
            # overhang. Reserving a full footprint at both edges can put
            # shallow seats' props into their rear backrest.
            front_margin = min(margin, .05) if axis == 1 else margin
            maximum = high[axis] * seat['size'][axis] - front_margin
            if minimum > maximum:
                break
            local_pos[axis] = min(max(local_pos[axis], minimum), maximum)
        else:
            world = _scene_rotate_xy(local_pos, seat['yaw'])
            before = prop['position'][:]
            prop.update(position=[seat['position'][0] + world[0], seat['position'][1] + world[1],
                                  support_top(seat) + .01], yaw=seat['yaw'])
            placed.add(prop['id'])
            changes.append({'subject': prop['id'], 'target': seat['id'], 'before': before,
                            'after': prop['position'][:], 'reason': 'nearby_prop_on_reachable_seat_surface'})
    return changes


def _place_stationary_work_surface_operator(execution, supports, relations, request):
    from .resources.scene_motion import _scene_rotate_xy, face_camera_yaw
    from .resources.scene_props import scene_prop_key
    from .scene_contract import action_channel

    if re.search(r'\[\s*-?\d+[^\]]*,[^\]]*\]|\d+(?:\.\d+)?\s*(?:m\b|cm\b|미터|센티)', request):
        return []
    objects = {obj['id']: obj for obj in execution['subjects']}
    parents = {r['subject']: r['target'] for r in supports if r['kind'] == 'supported_by'}
    changes = []
    for actor in objects.values():
        ident = actor['id']
        if actor['kind'] != 'human' or actor.get('geometryLocked') or (actor.get('initialState') or {}).get('posture') not in (None, 'standing'):
            continue
        tracks = [track for track in execution['tracks'] if track['subject'] == ident]
        if any(action_channel(t['action'], t.get('bodyPart')) in ('movement', 'posture') and t['action'] != 'idle' for t in tracks):
            continue
        writing = [t for t in tracks if t['action'] == 'write' and t.get('interactionTarget')
                   and parents.get(t.get('interactionTarget')) == parents.get(t.get('target'))]
        if len(writing) != 1:
            continue
        operation = writing[0]
        tool, surface = operation['target'], parents.get(operation['target'])
        table = objects.get(surface)
        if (not table or scene_prop_key(table.get('label')) != 'table'
                or not any(t.get('target') == tool and t.get('releaseTarget') == surface and t.get('ownership') == 'release' for t in tracks)
                or not any(r.get('subject') == ident and r.get('target') == surface and r.get('kind') == 'in_front_of'
                           and r.get('evidence') and r['evidence'] in request
                           for r in relations)):
            continue
        root = actor['position']
        yaw = table['yaw']
        local = _scene_rotate_xy([a-b for a,b in zip(root,table['position'])], -yaw)
        normal = max((0,1), key=lambda axis: abs(local[axis])/table['size'][axis])
        edge = table['size'][normal]/2
        if abs(local[normal]) < edge or abs(local[normal]) > edge + .9:
            continue
        margin = .20 * actor['size'][1]
        if abs(local[normal]) <= edge + margin:
            continue
        local[normal] = math.copysign(edge + margin, local[normal])
        offset = _scene_rotate_xy(local, yaw)
        position = [table['position'][0]+offset[0], table['position'][1]+offset[1], root[2]]
        heading = face_camera_yaw(position, objects[operation['interactionTarget']]['position'], actor['yaw'])
        before = {'position': root, 'yaw': actor['yaw']}
        actor.update(position=position, yaw=heading)
        pen = objects[tool]
        if not pen.get('geometryLocked') and scene_prop_key(pen.get('label')) == 'pen':
            pen_local = _scene_rotate_xy([a-b for a,b in zip(pen['position'],table['position'])], -yaw)
            normal_position = math.copysign(max(0., edge - .11), local[normal])
            if abs(pen_local[normal] - local[normal]) > abs(normal_position - local[normal]):
                old_pen = pen['position']
                pen_local[normal] = normal_position
                pen_offset = _scene_rotate_xy(pen_local, yaw)
                pen['position'] = [table['position'][0]+pen_offset[0],table['position'][1]+pen_offset[1],old_pen[2]]
                changes.append({'subject':tool,'target':surface,'before':old_pen,'after':pen['position'],
                                'reason':'work_tool_position_within_reach'})
        for track in tracks:
            if track['action'] == 'idle' or action_channel(track['action'], track.get('bodyPart')) in ('gesture', 'vocal', 'gaze'):
                track.update(position=[*position[:2], track['position'][2]], yaw=heading)
        grip = [t for t in tracks if t.get('target') == tool and t['action'] in ('reach','hold','write')]
        if grip and table['size'][2] < .95 * actor['size'][2]:
            start, end = min(t['start'] for t in grip), max(t['end'] for t in grip)
            posture = {'subject':ident,'channel':'posture','action':'bend','target':None,
                       'start':start,'end':end,'position':position[:],'yaw':heading}
            execution['tracks'].append(posture)
            scene_end = max(shot['end'] for shot in execution['scenes'])
            if scene_end - end >= 1/24:
                execution['tracks'].append({**posture,'action':'stand_up','start':end,'end':scene_end})
            execution['tracks'].sort(key=lambda t: t['start'])
        changes.append({'subject': ident, 'target': surface, 'before': before,
                        'after': {'position': position, 'yaw': heading}, 'reason': 'stationary_work_surface_contact_rebased'})
    return changes


def prepare_scene_execution(design, *, relations, request, limits=None, revision_request=None,
                            allow_camera_split=True, authored_direction=False, object_registry=None):
    # The AI returns a complete revised scene. Do not resurrect its removals
    # from historical nouns or reapply superseded source constraints.
    effective_request=request if revision_request is None else revision_request
    if authored_direction:
        execution, objects = deepcopy(design), {'added': [], 'skipped': []}
    else:
        execution, objects = merge_requested_props(effective_request, design)
    # Source-backed ground supports reuse the existing resolver, authored or recovered.
    from .scene_intent import source_scene_sections
    from .scene_state import _support_contains
    import re
    from .resources.scene_props import CATALOG,scene_prop_parts,scene_prop_key,scene_environment_type
    sections=source_scene_sections(effective_request)
    initial=sections[0]['text'] if sections else effective_request
    people=[s for s in execution['subjects'] if s['kind']=='human']
    relations,reference_report=normalize_relation_references(execution,relations)
    office_layout = meeting_layout = cafe_layout = kitchen_layout = store_layout = {'issues': []}
    park_layout = intersection_layout = event_layout = subway_layout = space_layout = {'issues': []}
    backpack_motion = None
    if authored_direction:
        from .meeting_layout import OPPOSITE_AT_TABLE, prepare_meeting_layout
        required_chairs = [row for row in (object_registry or {}).get('objects', []) if row.get('required')
                           and row.get('kind') == 'prop' and row.get('role') == 'chair' and row.get('source') == 'prompt']
        registered_chair = required_chairs[0] if len(required_chairs) == 1 else None
        if any(row.get('kind') == 'supported_by' for row in relations) or (
                registered_chair and OPPOSITE_AT_TABLE.search(initial)):
            execution, relations, meeting_layout = prepare_meeting_layout(
                execution, relations, effective_request, authored_seating_only=True,
                registered_chair=registered_chair)
    if not authored_direction:
        from .office_layout import prepare_office_layout
        generated_objects = {row['id'] for row in objects['added']}
        execution, relations, office_layout = prepare_office_layout(
            execution, relations, effective_request, generated_objects)
        from .meeting_layout import prepare_meeting_layout
        execution, relations, meeting_layout = prepare_meeting_layout(
            execution, relations, effective_request, generated_objects, allow_camera_split=allow_camera_split)
        from .cafe_layout import prepare_cafe_layout
        execution, relations, cafe_layout = prepare_cafe_layout(execution, relations, effective_request, generated_objects)
        from .kitchen_layout import prepare_kitchen_layout
        execution, relations, kitchen_layout = prepare_kitchen_layout(execution, relations, effective_request, generated_objects)
        from .store_layout import prepare_store_layout
        execution, relations, store_layout = prepare_store_layout(execution, relations, effective_request, generated_objects)
        from .park_layout import prepare_park_layout
        execution, relations, park_layout = prepare_park_layout(execution, relations, effective_request, generated_objects)
        from .intersection_layout import prepare_intersection_layout
        execution, relations, intersection_layout = prepare_intersection_layout(
            execution, relations, effective_request, generated_objects)
        from .event_layout import prepare_event_layout
        execution, relations, event_layout = prepare_event_layout(execution, relations, effective_request, generated_objects)
        from .subway_layout import prepare_subway_layout
        execution, relations, subway_layout = prepare_subway_layout(execution, relations, effective_request, generated_objects)
        from .space_layout import prepare_space_layout
        execution, relations, space_layout = prepare_space_layout(
            execution, relations, effective_request, generated_objects)
        from .backpack_motion import prepare_timed_backpack
        execution, backpack_motion = prepare_timed_backpack(execution, effective_request)
    people=[s for s in execution['subjects'] if s['kind']=='human']
    for support in execution['subjects']:
        if scene_environment_type(support.get('label')) not in ('stage','floor','road','terrain'):continue
        key=scene_prop_key(support.get('label'));aliases=CATALOG[key][0] if key else (support.get('label',''),)
        quotes=[line.strip() for line in initial.splitlines()
                if any(re.search(re.escape(alias)+r'\s*(?:중앙|위|바닥)?\s*(?:에서|에|위)',line,re.I) or
                       re.search(re.escape(alias)+r'\s*중앙\s*[,，]',line,re.I) or
                       re.search(r'\bon\s+(?:the\s+)?'+re.escape(alias)+r'\b',line,re.I) for alias in aliases if alias)
                and re.search(r'서\s*있|서서|앉|\bstand(?:s|ing)?\b|\bsit(?:s|ting)?\b',line,re.I)]
        for actor in people:
            collective=next((q for q in quotes if len(people)==1 or re.search(r'모두|all\b',q,re.I) or
                (len(people)==2 and re.search(r'두\s*사람|두\s*명|남녀|both\b',q,re.I))),None)
            if not collective or not 0<=actor['position'][2]<=.06 or not _support_contains(support,actor['position']):continue
            if any(r.get('subject')==actor['id'] and r.get('kind') in ('supported_by','inside','attached_to','rides_with','moves_with') for r in relations):continue
            relations.append({'subject':actor['id'],'target':support['id'],'kind':'supported_by','scope':'entire',
                              'referenceFrame':'world','evidence':collective})
    execution,gaze_changes=connect_legacy_gaze(execution,effective_request)
    execution,relations,ownership=prepare_initial_ownership(execution,relations,effective_request)
    initial_supports,other_relations,initial_support_changes=normalize_support_relations(execution,relations,effective_request)
    relations=[*other_relations,*initial_supports]
    relations,provenance=prioritize_relations(execution,relations,effective_request)
    from .scene_execution_links import prepare_execution_links
    execution,link_report=prepare_execution_links(execution,relations=relations,request=effective_request,
        duration=max(s['end'] for s in execution['scenes']), authored_direction=authored_direction)
    execution=retain_spatial_context(execution,relations)
    if objects['skipped']:
        raise RelationError('필수 객체 수가 씬 한도를 초과합니다: '+str(objects['skipped']))
    before=deepcopy(execution)
    correction={}
    correction['relationReferences']=reference_report
    correction['officeLayout']=office_layout
    correction['meetingLayout']=meeting_layout
    correction['cafeLayout']=cafe_layout
    correction['kitchenLayout']=kitchen_layout
    correction['storeLayout']=store_layout
    correction['parkLayout']=park_layout
    correction['intersectionLayout']=intersection_layout
    correction['eventLayout']=event_layout
    correction['subwayLayout']=subway_layout
    if backpack_motion:
        correction['backpackMotion']=backpack_motion
    correction['spaceLayout']=space_layout
    from .scene_background import prevent_background_intrusions
    execution, relations, contacts=prepare_initial_contacts(execution,relations,effective_request)
    execution=retain_spatial_context(execution,relations)
    correction['initialContact']=contacts
    supports, spatial, support_changes=normalize_support_relations(execution,relations,effective_request)
    duration=max(s['end'] for s in execution['scenes'])
    attached={a['subject'] for a in execution.get('executionLinks',{}).get('attachments',[])
              if a['start']<=0 and a['end']>=duration}
    supports=[s for s in supports if s['subject'] not in attached]
    spatial=[s for s in spatial if s.get('kind') not in ('inside','attached_to','moves_with','rides_with')]
    execution['spatialContext']['relations']=[s for s in execution['spatialContext']['relations'] if not(s['subject'] in attached and s['kind']=='supported_by')]
    correction['executionLinks']=link_report
    from .scene_state import validated_support_relations
    usable_supports,support_issues=validated_support_relations(execution,supports,{row['id'] for row in objects['added']})
    unresolved=[*deepcopy(reference_report['issues']),*support_issues]
    relations=[row for row in relations if row['kind']!='supported_by']+usable_supports
    execution=retain_spatial_context(execution,relations)
    execution, grounded=correct_scene(execution,request=effective_request)
    correction.update(grounded)
    execution, background_placement=prevent_background_intrusions(execution, relations, request=effective_request)
    correction['backgroundPlacement']=background_placement
    placement_limits=derive_movement_limits(effective_request,execution) if limits is None else limits
    execution, relation_quality=reconcile_relations(execution,spatial,limits=placement_limits)
    relation_quality['referenceValidation']=reference_report
    if reference_report['issues']:
        import logging,json
        logging.getLogger('uvicorn.error').warning('[previs-reference] %s',json.dumps(reference_report,ensure_ascii=False))
        relation_quality.update(status='unresolved_references',passed=False)
    execution,distance_changes=apply_initial_distances(execution,provenance['distances'],placement_limits,
        seat_spacing=provenance['seatSpacing'],supports=usable_supports)
    if provenance['distances']:
        execution['executionConstraints']={'distances':[{k:r[k] for k in ('subject','target','distance')} for r in provenance['distances']]}
    execution,dependencies=recalculate_relative_execution(execution,effective_request)
    from .scene_state import resolve_scene_flow
    execution,flow_resolution=resolve_scene_flow(execution,source=effective_request)
    relation_quality.update(provenance=provenance,relativeExecution=dependencies,
                           distanceCorrections=distance_changes,initialOwnership=ownership,gazeRecovery=gaze_changes)
    if provenance['distances']:
        execution['executionConstraints']={'distances':[{k:r[k] for k in ('subject','target','distance')} for r in provenance['distances']]}
    repaired_seats={row['subject']:row['target'] for row in distance_changes
                    if row['reason']=='overlapping_roots_to_seat_ends'}
    from .scene_correction import source_requests_elevation
    floor_seat_fallback = {row['relation']['subject'] for row in contacts['changes']
                           if row['reason']=='between_is_not_support_contact'
                           and row['relation']['subject'] not in attached}
    state_options={'repaired_seats':repaired_seats,'source_sections':sections,'limits':placement_limits,
                   'floor_seat_fallback':floor_seat_fallback if not source_requests_elevation(initial) else ()}
    execution, state=resolve_scene_state(execution,usable_supports,**state_options)
    # Geometry corrected from an actual pose can alter a support's top. Resolve
    # its dependents again before facing and before camera key generation.
    execution,post_state_geometry=correct_scene(execution,request=effective_request)
    if post_state_geometry['changes']:
        correction['changes'].extend(post_state_geometry['changes'])
        first_state_changes=state['changes']
        execution,state=resolve_scene_state(execution,usable_supports,**state_options)
        state['changes']=[*first_state_changes,*[row for row in state['changes'] if row not in first_state_changes]]
    correction['seatedGripPlacement'] = _place_seated_grip_props(execution, sections)
    correction['stationaryWorkSurface'] = _place_stationary_work_surface_operator(execution, usable_supports, relations, effective_request)
    support_warnings=deepcopy(state['warnings'])+unresolved
    execution, initial=resolve_initial_states(execution)
    from .scene_execution_links import refresh_execution_links
    execution,refreshed_links=refresh_execution_links(execution)
    from .scene_execution_links import enforce_motion_clearance
    execution,clearance=enforce_motion_clearance(execution,effective_request)
    execution,late_background=prevent_background_intrusions(execution, relations, request=effective_request)
    terrain=resolve_terrain_paths(execution)
    state['terrain']=terrain
    from .compound_layout import prepare_compound_layout
    execution, compound_layout = prepare_compound_layout(execution)
    correction['compoundLayout'] = compound_layout
    state['warnings'].extend(compound_layout['issues'])
    state['warnings'].extend(terrain['warnings'])
    correction['backgroundPlacementAfterMotion']=late_background
    state['warnings'].extend(late_background['warnings'])
    state['warnings'].extend(meeting_layout['issues'])
    state['warnings'].extend(cafe_layout['issues'])
    state['warnings'].extend(kitchen_layout['issues'])
    state['warnings'].extend(store_layout['issues'])
    state['warnings'].extend(park_layout['issues'])
    state['warnings'].extend(intersection_layout['issues'])
    state['warnings'].extend(event_layout['issues'])
    state['warnings'].extend(subway_layout['issues'])
    state['warnings'].extend(space_layout['issues'])
    correction['motionClearance']=clearance
    state['warnings'].extend(clearance['issues'])
    state['linkRecalculation']=refreshed_links
    state['flowResolution']=flow_resolution
    state['warnings'].extend(flow_resolution['issues'])
    state['initialStates']=initial
    state['relationNormalization']=[*initial_support_changes,*support_changes]
    state['warnings'].extend(unresolved + initial['warnings']+ownership['warnings']+dependencies['warnings']+link_report['issues'])
    state['unresolvedSupports']=[deepcopy(r) for r in supports if r not in usable_supports]
    state['supportValidation']=validate_support_state(execution,usable_supports)
    state['supportValidation']['issues'].extend(w for w in support_warnings if w not in state['supportValidation']['issues'])
    state['supportValidation']['passed']=not state['supportValidation']['issues']
    if support_warnings and not state['supportValidation']['checks']:
        state['supportValidation']['status']='unverified'
    state['warnings'].extend(w for w in state['supportValidation']['issues'] if w not in state['warnings'])
    return {'version':1,'execution':execution,'beforeCorrection':before,'objects':objects,
            'correction':correction,'relationQuality':relation_quality,'sceneState':state,
            'unresolved':deepcopy(state['warnings']),
            'conventions':deepcopy(CONVENTIONS)}
