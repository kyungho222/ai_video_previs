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


def _restore_driving_head_gestures(direction, source):
    from ..resources.scene_props import scene_prop_key
    from .scene_execution_links import _is_clause_subject
    from .scene_intent import source_scene_sections
    from ..scenario.contract import scene_directive

    objects = {row['id']: row for row in direction.get('subjects', [])}
    if not any(scene_prop_key(row.get('label')) == 'car' for row in objects.values()):
        return []
    sections = source_scene_sections(source)
    changes = []
    for beat in direction.get('beats', []):
        card = beat.get('card')
        if type(card) is not int or not 0 <= card < len(sections):
            continue
        directives = [scene_directive(line.strip().removeprefix('- ')) for line in sections[card]['text'].splitlines()]
        for action in beat.get('actions', []):
            actor = objects.get(action.get('subject'))
            target = objects.get(action.get('target'), {})
            if not actor or actor['kind'] != 'human' or action.get('action') != 'reach' or not re.search(
                    r'거울|\bmirror\b', target.get('label', ''), re.I):
                continue
            evidence = next((row[1] for row in directives if row and row[0] == 'action'
                             and _is_clause_subject(row[1], actor) and re.search(
                                 r'거울을?\s*보며\s*머리(?:카락)?을?\s*(?:매만진|매만지고|정리한|정리한다|쓸어)'
                                 r'|\b(?:adjust|fix|smooth)\w* (?:his|her|their) hair\b'
                                 r'|(?:선글라스|안경)를?\s*고쳐\s*쓰', row[1], re.I)
                             and not re.search(r'거울을?\s*(?:만지|잡)|\btouch\w*\s+the mirror\b',row[1],re.I)), None)
            if evidence:
                changes.append({'card': card, 'subject': actor['id'], 'before': action['target'],
                                'reason': 'source_self_grooming_not_mirror_contact', 'sourceQuote': evidence})
                action.update(action='touch_head', target=None, tracking=None, ownership=None,
                              handPosition=None, interactionTarget=None, releaseTarget=None)
    return changes


def complete_authored_execution_values(direction, *, source='', recover_invalid=False):
    """Resolve absent execution values and recognizable semantic aliases in Python."""
    changes = _restore_driving_head_gestures(direction, source)
    changes.extend(_restore_explicit_motion_links(direction, source))
    positions_inferred = inherit_action_positions(direction, source=source, recover_invalid=recover_invalid)
    changes.extend(positions_inferred)
    derived_positions = {row['path'] for row in positions_inferred
                         if row['reason'] == 'missing_destination_preserved_position'}
    subjects, beats = direction.get('subjects'), direction.get('beats')
    if not isinstance(subjects, list) or not isinstance(beats, list):
        return changes
    from ..resources.scene_motion import EXPRESSION_ACTIONS, face_camera_yaw
    from ..resources.scene_props import scene_prop_key
    from .scene_relations import object_reference_candidates
    from .scene_intent import source_quote_match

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
        beat_heading = headings.copy()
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
            choices = roots.get(actor, [])
            if (len(choices) == 1 and action_channel(action.get('action'), action.get('bodyPart')) == 'gesture'
                    and path + '.position' in derived_positions):
                action['position'] = deepcopy(choices[0]['position'])
                changes.append({'path': path + '.position', 'subject': actor,
                                'after': action['position'], 'reason': 'derived_gesture_shares_root_position'})
            if isinstance(actor, str) and actor in beat_heading and action.get('yaw') is None:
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
        actions.extend(overlays)
    return changes


def _restore_explicit_motion_links(direction, source):
    """Restore source-confirmed controlled rebounds and pursuit on authored actors."""
    from .scene_execution_links import _is_clause_subject, _mentions_entity
    from .scene_intent import source_scene_sections
    from ..resources.scene_props import scene_prop_key
    from ..scenario.contract import scene_directive

    subjects = direction.get('subjects')
    beats = direction.get('beats')
    if not isinstance(subjects, list) or not isinstance(beats, list):
        return []
    objects = {row['id']: row for row in subjects if isinstance(row, dict)
               and isinstance(row.get('id'), str) and isinstance(row.get('label'), str)}
    ownership = {row.get('prop'): row.get('owner') for row in direction.get('initialOwnership') or []
                 if isinstance(row, dict) and isinstance(row.get('prop'), str)}
    sections = source_scene_sections(source)
    changes = []
    if re.search(r'농구|\bbasketball\b',source,re.I) and not re.search(r'축구|핸드볼|\b(?:soccer|handball)\b',source,re.I):
        goals = [row for row in objects.values() if row.get('kind')=='prop' and scene_prop_key(row['label'])=='goal']
        if len(goals) == 1:
            goal = goals[0]
            changes.append({'subject':goal['id'], 'before':goal['label'], 'after':'농구 골대',
                            'reason':'source_specializes_registered_goal'})
            goal['label'] = '농구 골대'
            from .scene_relations import source_has_coordinates
            if not source_has_coordinates(source, goal.get('size'), source):
                goal.update(size=[1.8, 1.25, 3.8],sizeMode='dimensions')
    for index, beat in enumerate(beats):
        if not isinstance(beat, dict) or not isinstance(beat.get('actions'), list):
            continue
        card = beat.get('card')
        if type(card) is not int or not 0 <= card < len(sections):
            continue
        lines = [scene_directive(line.strip().removeprefix('- ')) for line in sections[card]['text'].splitlines()]
        clauses = [clause.strip() for row in lines if row and row[0]=='action'
                   for clause in re.split(r'(?<=[.!?。])\s+', row[1])]
        actions = beat['actions']
        follows = {}
        for slot, action in enumerate(actions):
            if not isinstance(action, dict):
                continue
            ident, target = action.get('subject'), action.get('target')
            if not isinstance(ident, str) or not isinstance(target, str) or ident == target:
                continue
            actor, partner = objects.get(ident), objects.get(target)
            if not actor or not partner:
                continue
            path = f'beats[{index}].actions[{slot}]'
            if (action.get('action') == 'move' and not action.get('motion') and index == 0
                    and ownership.get(ident) == target and scene_prop_key(actor['label']) == 'ball'
                    and partner.get('kind') == 'human'):
                quote = next((q for q in clauses if re.search(r'드리블|\bdribbl(?:e|es|ing)\b',q,re.I)
                              and not re.search(r'드리블.{0,12}(?:않|금지)|\b(?:not|never)\s+dribbl',q,re.I)
                              and _is_clause_subject(q, partner) and _mentions_entity(q, actor)), None)
                if quote:
                    action['motion'] = {'reference':'target', 'mode':'dribble', 'distance':None, 'evidence':quote}
                    changes.append({'path':path, 'reason':'source_owned_prop_rebound'})
            if actor.get('kind') != 'human' or partner.get('kind') != 'human':
                continue
            quote = next((q for q in clauses if re.search(r'따라붙|뒤를?\s*따라|\bfollows?\b',q,re.I)
                          and not re.search(r'따라.{0,10}(?:않|금지)|\b(?:not|never)\s+follow',q,re.I)
                          and _is_clause_subject(q, actor) and _mentions_entity(q, partner)), None)
            if quote:
                follows.setdefault(ident, {})[target] = quote
        for ident, targets in follows.items():
            if len(targets) != 1 or any(isinstance(row,dict) and row.get('subject') == ident
                    and action_channel(row.get('action'),row.get('bodyPart')) in ('movement','posture') for row in actions):
                continue
            target, quote = next(iter(targets.items()))
            actions.append({'subject':ident, 'action':'walk', 'target':target, 'role':'performer',
                            'motion':{'reference':'target', 'mode':'follow', 'distance':None, 'evidence':quote}})
            changes.append({'path':f'beats[{index}].actions', 'subject':ident,
                            'after':target, 'reason':'source_pursuit_restored'})
    return changes


def _source_movement_target(action, objects, source):
    from .scene_execution_links import _is_clause_subject, _mentions_entity
    from .scene_intent import source_quote_match

    actor = objects.get(action.get('subject'))
    quote = (action.get('motion') or {}).get('evidence')
    if not actor or not source_quote_match(quote, source):
        return None
    if not _is_clause_subject(quote, actor):
        from .scene_execution_audit import _SOURCE_ACTOR
        from .scene_relations import object_reference_candidates
        references = [ids for mention in _SOURCE_ACTOR.finditer(quote)
                      if (ids := object_reference_candidates(list(objects.values()), mention[1], kind='human'))]
        if not references or references[0] != {actor['id']}:
            return None
    if re.search(r'금지|않|\b(?:not|never)\b', quote, re.I):
        return None
    approach = r'다가|이동|걸어|걷|달려|달리|달린|뛰|뛴|질주|향하|돌파|날아'
    destination = re.search(
        r'([^,.;\n]+?)\s*(?:쪽으?로|에게(?:로)?|앞으?로|방향으로|까지|(?:으)?로|(?:을|를)\s*향해)\s*'
        r'[^,.;\n]{0,35}(?:'+approach+r')', quote)
    if not destination:
        destination = re.search(r'\b(?:approach(?:es)?|(?:walks?|moves?|runs?|flies)\s+towards?)\s+([^,.;\n]+)', quote, re.I)
    if not destination:
        return None
    # Coordinated clauses may mention a held object before the actual destination.
    phrase = re.split(r'(?<=하며)\s+|(?<=하고)\s+|(?<=면서)\s+|(?<=들고)\s+|(?<=든 채)\s+|(?<=쥔 채)\s+|\b(?:while|and)\b', destination[1])[-1]
    candidates = [ident for ident, row in objects.items() if ident != actor['id']
                  and _mentions_entity(phrase, row)]
    return candidates[0] if len(candidates) == 1 else None


def _explicit_fast_travel(quote, source):
    from .scene_intent import source_quote_match
    from .scene_execution_audit import describes_running

    return (source_quote_match(quote, source)
            and (describes_running(quote) or
                 bool(re.search(r'빠르게\s*돌파', quote) and not re.search(r'않|금지', quote))))


def inherit_action_positions(direction, *, source='', recover_invalid=False):
    """Supply root coordinates before relationship code reads action positions."""
    subjects = direction.get('subjects')
    beats = direction.get('beats')
    if not isinstance(subjects, list) or not isinstance(beats, list):
        return []
    positions = {row['id']: row['position'] for row in subjects
                 if isinstance(row, dict) and isinstance(row.get('id'), str)
                 and not contract_issues(row.get('position'), VECTOR)}
    objects = {row['id']: row for row in subjects if isinstance(row, dict) and isinstance(row.get('id'), str) and row['id'] in positions}
    travel_actions = {'walk', 'run', 'move', 'fly'}
    from ..resources.scene_motion import _scene_rotate_xy
    from .scene_execution_audit import source_locomotion_events
    from .scene_intent import source_scene_sections

    travel_events = list(source_locomotion_events(source, subjects))
    cards = source_scene_sections(source)
    headings = {ident: row.get('yaw') for ident, row in objects.items()}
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
            yaw = action.get('yaw')
            if channel in ('movement', 'posture') and type(yaw) in (int, float) and math.isfinite(yaw):
                headings[actor] = yaw
            path = f'beats[{index}].actions[{slot}]'
            source_travel = None
            if name in ('walk', 'run', 'move'):
                evidence = [row for row in travel_events if row['subject'] == actor
                            and row['sourceCard'] == beat.get('card', 0)]
                if len(evidence) == 1:
                    row = source_travel = evidence[0]
                    anchored = row.get('target')
                    if action.get('target') == actor:
                        # An actor cannot be the spatial reference of its own travel.
                        action['target'] = None
                        changes.append({'path': path + '.target', 'after': None,
                                        'reason': 'source_locomotion_self_target_removed',
                                        'eventId': row['eventId']})
                    can_bind = anchored in beat_start and action.get('target') in (None, anchored)
                    stationary = (isinstance(position, list) and len(position) == 3
                                  and position[:2] == beat_start[actor][:2])
                    if can_bind and (position is None or stationary):
                        action.update(target=anchored, position=None, action=row['action'],
                                      motion={'reference': 'target',
                                              'mode': 'path_follow' if row.get('sideReference') else 'approach',
                                              'distance': None, 'evidence': row['sourceQuote']})
                        name, motion, position = action['action'], action['motion'], None
                        changes.append({'path': path, 'reason': 'source_locomotion_anchor', 'eventId': row['eventId']})
                    elif can_bind and action.get('target') is None:
                        action['target'] = anchored
                        changes.append({'path': path + '.target', 'reason': 'source_locomotion_target',
                                        'eventId': row['eventId'], 'after': anchored})
                    elif name in ('walk', 'move') and row['action'] == 'run' and (
                            anchored is None or action.get('target') == anchored):
                        action['action'] = name = 'run'
                        changes.append({'path': path, 'reason': 'source_fast_travel', 'eventId': row['eventId']})
            if (isinstance(name, str) and name in travel_actions and action.get('target') is None
                    and motion.get('reference') == 'target'):
                target = _source_movement_target(action, objects, source)
                if target:
                    action['target'] = target
                    changes.append({'path': path + '.target', 'after': target,
                                    'reason': 'source_movement_target_resolved'})
            missing = position is None or recover_invalid and bool(contract_issues(position, VECTOR))
            stationary = (not contract_issues(position, VECTOR)
                          and math.dist(position[:2], positions[actor][:2]) < 1e-6)
            restore_open_travel = (
                source_travel and name in ('walk', 'run') and objects[actor]['kind'] == 'human'
                and not source_travel.get('target') and action.get('target') is None
                and not action.get('interactionTarget') and motion.get('reference') == 'absolute'
                and motion.get('mode') in (None, 'linear', 'path_follow')
                and type(motion.get('distance')) in (int, float) and math.isfinite(motion['distance'])
                and motion['distance'] > 0
                and not re.search(r'좌표|\bcoordinates?\b', source_travel['sourceQuote'], re.I)
                and (missing or stationary)
            )
            if not missing and not restore_open_travel:
                if (channel in ('movement', 'posture') and motion.get('reference') != 'target'
                        and not contract_issues(position, VECTOR)):
                    positions[actor] = position
                continue
            target = action.get('target')
            registered_target = isinstance(target, str) and target in beat_start and target != actor
            distance = motion.get('distance')
            if restore_open_travel:
                # A requested traversal can have a heading and extent without a
                # named endpoint. Preserve that motion before deriving idle.
                heading = headings[actor]
                if type(heading) not in (int, float) or not math.isfinite(heading):
                    heading = 0.
                card = beat.get('card', 0)
                interval = cards[card].get('range') if type(card) is int and 0 <= card < len(cards) else None
                seconds = beat.get('seconds')
                if type(seconds) not in (int, float) or not math.isfinite(seconds) or seconds <= 0:
                    seconds = interval[1] - interval[0] if interval else None
                if seconds:
                    distance = min(distance, seconds * (3.2 if name == 'run' else 1.4))
                origin = positions[actor]
                offset = _scene_rotate_xy([0., distance, 0.], heading)
                destination = [start + delta for start, delta in zip(origin, offset)]
                if not contract_issues(destination, VECTOR):
                    action.update(position=destination, yaw=heading,
                                  motion={**motion, 'mode': 'linear', 'distance': distance,
                                          'evidence': source_travel['sourceQuote']})
                    positions[actor] = destination
                    changes.append({'path': path + '.position', 'after': destination,
                                    'reason': 'source_locomotion_endpoint_from_heading',
                                    'eventId': source_travel['eventId']})
                    continue
                if not missing:
                    positions[actor] = position
                    continue
            directed_motion = (motion.get('mode') in ('backward', 'sideways', 'stairs_up', 'stairs_down', 'ramp')
                               and type(distance) in (int, float) and distance > 0)
            from ..resources.scene_motion import OBJECT_FLIGHT_MODES
            if (registered_target and objects[actor]['kind'] == 'prop' and name in ('move', 'fly')
                    and motion.get('mode') in OBJECT_FLIGHT_MODES and motion.get('reference') == 'absolute'):
                # No world endpoint was supplied. Keep the authored, distinct
                # target so the object trajectory compiler can resolve it.
                action['motion'] = motion = {**motion, 'reference': 'target', 'distance': None}
                changes.append({'path': path + '.motion.reference', 'after': 'target',
                                'reason': 'object_endpoint_from_registered_target'})
            if (registered_target and name == 'walk' and motion.get('reference') == 'target'
                    and _explicit_fast_travel(motion.get('evidence'), source)):
                action['action'] = name = 'run'
                action['motion'] = motion = {**motion, 'mode': 'approach'}
                changes.append({'path': path + '.action', 'after': 'run', 'reason': 'source_fast_travel'})
            can_resolve = (registered_target and motion.get('reference') != 'absolute') or directed_motion
            if name in ('walk', 'run') and registered_target and not motion:
                action['motion'] = {'reference': 'target', 'mode': 'approach', 'distance': None, 'evidence': None}
            fallback = positions[actor] if channel in ('movement', 'posture') else beat_start[actor]
            # Keep the authored travel slot for the spatial path solver. An
            # inherited root is a placeholder and does not prove displacement.
            if (source_travel and name == source_travel['action'] and name in ('walk', 'run')
                    and objects[actor]['kind'] == 'human' and not source_travel.get('target')
                    and target is None and not action.get('interactionTarget')
                    and not motion and missing
                    and not re.search(r'좌표|\bcoordinates?\b', source_travel['sourceQuote'], re.I)):
                action['position'] = fallback[:]
                changes.append({'path': path + '.position', 'after': action['position'],
                                'reason': 'source_locomotion_reserved_for_spatial_solver',
                                'eventId': source_travel['eventId']})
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
    return changes


def _restore_named_prop_operations(direction, source):
    """Bind explicit one-prop operations to their actor and a proven prop ID."""
    from .scene_intent import source_scene_sections
    from .scene_execution_links import _is_clause_subject
    from ..resources.scene_props import scene_prop_key
    from ..scenario.contract import scene_directive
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
    context = result.setdefault('spatialContext', {})
    context['relations'] = [
        {'subject':r['subject'],'target':r['target'],'kind':r.get('kind','unsupported'),
         'scope':r.get('scope','entire'),'referenceFrame':r.get('referenceFrame','world')} for r in relations if isinstance(r,dict)
        and isinstance(r.get('subject'),str) and isinstance(r.get('target'),str)
        and isinstance(r.get('kind','unsupported'),str) and isinstance(r.get('scope','entire'),str)]
    return result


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
    from ..resources.scene_props import CATALOG,scene_prop_parts,scene_prop_key,scene_environment_type
    registered_types = {
        row['id']: row['role'] for row in (object_registry or {}).get('objects', ())
        if row.get('kind') == 'prop' and row.get('required')
        and isinstance(row.get('role'), str) and row['role'] in CATALOG
    }
    for subject in execution['subjects']:
        role = registered_types.get(subject['id'])
        if (role and subject['kind'] == 'prop' and subject.get('geometryRole') != 'region'
                and 'propType' not in subject and scene_prop_key(subject) is None):
            subject['propType'] = role
    sections=source_scene_sections(effective_request)
    initial=sections[0]['text'] if sections else effective_request
    people=[s for s in execution['subjects'] if s['kind']=='human']
    relations,reference_report=normalize_relation_references(execution,relations)
    from ..layout.initial_seating import SEATING_RELATIONS, resolve_initial_seating
    execution, relations, initial_seating = resolve_initial_seating(execution, relations, initial, effective_request)
    office_layout = meeting_layout = cafe_layout = kitchen_layout = store_layout = {'issues': []}
    park_layout = intersection_layout = event_layout = subway_layout = space_layout = {'issues': []}
    backpack_motion = None
    if authored_direction and any(row.get('kind') == 'supported_by' for row in relations):
        from ..layout.meeting_layout import prepare_meeting_layout
        required_chairs = [row for row in (object_registry or {}).get('objects', []) if row.get('required')
                           and row.get('kind') == 'prop' and row.get('role') == 'chair' and row.get('source') == 'prompt']
        execution, relations, meeting_layout = prepare_meeting_layout(
            execution, relations, effective_request, authored_seating_only=True,
            registered_chair=required_chairs[0] if len(required_chairs) == 1 else None)
    if not authored_direction:
        from ..layout.office_layout import prepare_office_layout
        generated_objects = {row['id'] for row in objects['added']}
        execution, relations, office_layout = prepare_office_layout(
            execution, relations, effective_request, generated_objects)
        from ..layout.meeting_layout import prepare_meeting_layout
        execution, relations, meeting_layout = prepare_meeting_layout(
            execution, relations, effective_request, generated_objects, allow_camera_split=allow_camera_split)
        from ..layout.cafe_layout import prepare_cafe_layout
        execution, relations, cafe_layout = prepare_cafe_layout(execution, relations, effective_request, generated_objects)
        from ..layout.kitchen_layout import prepare_kitchen_layout
        execution, relations, kitchen_layout = prepare_kitchen_layout(execution, relations, effective_request, generated_objects)
        from ..layout.store_layout import prepare_store_layout
        execution, relations, store_layout = prepare_store_layout(execution, relations, effective_request, generated_objects)
        from ..layout.park_layout import prepare_park_layout
        execution, relations, park_layout = prepare_park_layout(execution, relations, effective_request, generated_objects)
        from ..layout.intersection_layout import prepare_intersection_layout
        execution, relations, intersection_layout = prepare_intersection_layout(
            execution, relations, effective_request, generated_objects)
        from ..layout.event_layout import prepare_event_layout
        execution, relations, event_layout = prepare_event_layout(execution, relations, effective_request, generated_objects)
        from ..layout.subway_layout import prepare_subway_layout
        execution, relations, subway_layout = prepare_subway_layout(execution, relations, effective_request, generated_objects)
        from ..layout.space_layout import prepare_space_layout
        execution, relations, space_layout = prepare_space_layout(
            execution, relations, effective_request, generated_objects)
        from ..layout.backpack_motion import prepare_timed_backpack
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
    correction['initialSeating']=initial_seating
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
    spatial=[s for s in spatial if s.get('kind') not in
             ('inside','attached_to','moves_with','rides_with', *SEATING_RELATIONS)]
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
    from .scene_relations import separate_static_lean_pairs
    execution, lean_spacing = separate_static_lean_pairs(
        execution, effective_request, limits=placement_limits, distances=provenance['distances'],
        supports=usable_supports)
    distance_changes.extend(lean_spacing)
    execution,dependencies=recalculate_relative_execution(execution,effective_request)
    from .scene_state import resolve_scene_flow
    execution,flow_resolution=resolve_scene_flow(execution,source=effective_request)
    from .scene_relations import restore_source_gaze
    execution, arrival_gaze = restore_source_gaze(execution, effective_request)
    gaze_changes.extend(arrival_gaze)
    relation_quality.update(provenance=provenance,relativeExecution=dependencies,
                           distanceCorrections=distance_changes,initialOwnership=ownership,gazeRecovery=gaze_changes)
    if provenance['distances']:
        execution['executionConstraints']={'distances':[{k:r[k] for k in ('subject','target','distance')} for r in provenance['distances']]}
    from .scene_correction import source_requests_elevation
    floor_seat_fallback = {row['relation']['subject'] for row in contacts['changes']
                           if row['reason']=='between_is_not_support_contact'
                           and row['relation']['subject'] not in attached}
    state_options={'source_sections':sections,'limits':placement_limits,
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
    support_warnings=deepcopy(state['warnings'])+unresolved
    execution, initial=resolve_initial_states(execution)
    from .scene_execution_links import refresh_execution_links
    execution,refreshed_links=refresh_execution_links(execution)
    from .scene_execution_links import enforce_motion_clearance
    execution,clearance=enforce_motion_clearance(execution,effective_request)
    execution,late_background=prevent_background_intrusions(execution, relations, request=effective_request)
    terrain=resolve_terrain_paths(execution)
    state['terrain']=terrain
    from ..layout.compound_layout import prepare_compound_layout
    execution, compound_layout = prepare_compound_layout(execution, effective_request)
    from ..layout.initial_seating import place_seated_pickups
    correction['seatedPickups'] = place_seated_pickups(execution, effective_request)
    correction['compoundLayout'] = compound_layout
    state['warnings'].extend(compound_layout['issues'])
    state['warnings'].extend(terrain['warnings'])
    correction['backgroundPlacementAfterMotion']=late_background
    state['warnings'].extend(late_background['warnings'])
    state['warnings'].extend(initial_seating['issues'])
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
