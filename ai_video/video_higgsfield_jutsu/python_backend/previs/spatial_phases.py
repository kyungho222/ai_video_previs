"""Semantic input and phase records for the automatic spatial previs path."""
from copy import deepcopy
import json
import re

from .space_prototype.pipeline import digest


SEMANTIC_INSTRUCTIONS = """
Create one continuous 3D previs proposal in source card order. Reuse registered object IDs.
Describe settings and named openings first, then actor and prop relations, ordered actions and camera intent.
Retain all source actions, exact dialogue, explicit timing, appearance, camera targets and quote evidence.
Use one ordered beat per meaningful change; simultaneous compatible actions share a beat.
State explicit opening posture, gaze and initial ownership. An item being looked at is not held.
For an item used while held, acquire before using, and distinguish put-down, release and transfer.
Use supported most-specific actions. Keep actor, held object, destination and gaze target distinct.
Include verbatim evidence for explicit spatial relations, movement modes, camera angles and required events.
Provide door/window and connected area IDs. The same prop can be an environment item and interaction target.
Give camera framing, focus, movement and transition separately. A pan changes target; a track follows.
Use distinct source-linked beats for sequential events. Keep unsupported requirements with their literal quotes
and required subjects even when there is no matching action. Do not invent dialogue or evidence.
Use Python defaults by omitting unrequested numerical geometry, or using null for inferred fields.
"""


COMPACT_EVENT_INSTRUCTIONS = """
Use the original source card as the authority. Extracted events are hints: reuse an event ID
only when its card, actor and action agree with the source. Add missing source actions with a verbatim quote.
Give each registered object one identity. Use a candidate ID only for an essential object absent
from the registry, with a source-backed setting requirement; never rename an existing ID.
For sitting or leaning on furniture, put the registered support ID on the action itself,
including an opening pose. Use null for floor sitting and record support=floor.
An area is a location or travel destination; a prop is a physical action target; camera.focus
is the subject actually filmed. A gaze does not make its target the next camera subject.
Declare execution beats in beatsByCard, before eventStates. One camera shot can span several beats.
Give each sequential action its own beat even when the camera framing and movement stay the same.
Simultaneous actions may use one beat. If card_1 has three beats, its only indices are 0, 1, 2.
For indices 0, 1, 2, 3 the card array must contain four separate beat objects. Put the action
phase in each beat.intent. Then use those positions in the event rows. Copy the current camera on
consecutive phases when the camera should stay; do not merge them into a single shot summary.
Every event has eventId, sourceCard, sourceQuote, actor, action, actions, and endState.
Each ordinary event must have a nonempty actions array. For example, these two actors can walk
together at index 0: "actions":[{"subject":"person_1","action":"walk","target":"area_1","beatIndex":0},
{"subject":"person_2","action":"walk","target":"area_1","beatIndex":0}].
When an actor looks at a prop, use an executable look_forward action targeting the prop. The camera
has an independent target. A parent label like "look" or an intent alone produces no action.
Acquire, handover and put_down also put their local beatIndex inside actions[]. Use endState: []
for these custody events. A pickup at index 0 and a subsequent drink at index 1 need two declared beats.
Before closing JSON, verify the declared index and required action array for every event in every card.
Use continuity.endStates only for independent placement outside the event facts. Omit heldAfter.
Keep requirements for independent measurements or explicitly requested behavior the action contract
cannot represent. Preserve the exact source evidence and affected registered IDs.
For a requested view through a window, complete the chain: registered opening, exterior area,
environment features in that area, and a spatialDesign.shots entry for its reveal on the source card.
Put the return to the actor in that card's subsequent camera beat; a look out the window alone
does not request a landscape shot. Use exact source quotes for observed features and mark inferred
placements or features with empty evidence. Do not add an unrequested camera cut.
Return compact JSON through the closing brace. Python computes unspecified coordinates, movement
paths and camera values. Omit unused optional fields and empty optional arrays.
"""


def semantic_schema(wire, *, explicit_geometry):
    """Keep semantic fields while limiting geometry to source requests that contain measurements."""
    result = deepcopy(wire)
    subjects = result['properties']['subjects']['items']
    per_card = result['properties'].get('beatsByCard')
    beat_arrays = per_card['properties'].values() if per_card else (result['properties']['beats'],)
    if not explicit_geometry:
        for key in ('shape', 'size', 'sizeMode', 'position', 'yaw'):
            subjects['properties'].pop(key, None)
            if key in subjects['required']:
                subjects['required'].remove(key)
    for array in beat_arrays:
        beat = array['items']
        action = beat['properties']['actions']['items']
        camera = beat['properties']['camera']
        if not explicit_geometry:
            for node, fields in (
                (action, ('position', 'yaw', 'handPosition')),
                (camera, ('azimuth', 'end_azimuth', 'elevation', 'end_elevation')),
            ):
                for key in fields:
                    node['properties'].pop(key, None)
                    if key in node['required']:
                        node['required'].remove(key)
        for node, keys in ((beat, ('weight', 'seconds', 'purpose')), (action, ('role',)), (camera, ('scope',))):
            for key in keys:
                field = node['properties'][key]
                if isinstance(field['type'], str):
                    field['type'] = [field['type'], 'null']
                if 'enum' in field:
                    field['enum'].append(None)
    return result


def source_has_dimensions(source):
    return bool(re.search(r'[-+]?\d+(?:\.\d+)?\s*(?:mm\b|cm\b|m\b|°|도(?![가-힣])|미터|좌표)|'
                          r'\(\s*-?\d+(?:\.\d+)?\s*,\s*-?\d+', source, re.I))


def compact_event_response(schema, *, has_images=False):
    """Keep source actions and state facts, and make inferred defaults omissible."""
    fields = schema['properties']
    # Declare the card-local beat inventory before actions refer to its slots.
    core = ('subjects', 'spatialDesign', 'initialOwnership', 'beatsByCard', 'beats', 'eventStates')
    schema['properties'] = fields = dict(sorted(fields.items(), key=lambda item:
                                             core.index(item[0]) if item[0] in core else len(core)))
    if 'spatialDesign' in fields:
        spatial = fields['spatialDesign']
        spatial['required'] = ['areas', 'openings']
        for group, optional in {
            'areas': ('sourceQuote', 'imageId'),
            'openings': ('sourceQuote',),
            'environment': ('sourceQuote', 'imageId', 'objectId'),
        }.items():
            spec = spatial['properties'][group]['items']
            spec['required'] = [key for key in spec['required'] if key not in optional]
            if not has_images:
                spec['properties'].pop('imageId', None)
        spatial['properties']['shots']['maxItems'] = len(fields.get('beatsByCard', {}).get('properties', ())) or 12
    row = fields['eventStates']['items']
    action = row['properties']['actions']['items']
    for key in ('releasePosition', 'sourceItem', 'placementReference'):
        action['properties'].pop(key, None)
    action['required'] = ['action', 'beatIndex']
    action['properties']['beatIndex']['description'] = (
        'Index of an existing entry in beatsByCard for this event sourceCard, starting at 0. '
        'Add a beat before using a new index; ordered phases use increasing beat indices.'
    )
    row['required'] = [key for key in row['required'] if key not in ('target', 'recipient', 'startState')]
    row['properties']['endState'] = {key: value for key, value in row['properties']['endState'].items()
                                     if key != 'minItems'}
    subject = fields['subjects']['items']
    subject['required'] = ['id', 'kind', 'label']
    subject['properties']['propType'] = {
        'type': 'string', 'description': 'Existing execution function for a prop, such as food, cup or book; omit when unknown.'
    }
    groups = fields.get('beatsByCard')
    arrays = groups['properties'].values() if groups else (fields['beats'],)
    for array in arrays:
        beat = array['items']
        beat['required'] = [key for key in ('card', 'intent', 'camera') if key in beat['properties']]
        camera = beat['properties']['camera']
        camera['required'] = ['framing', 'movement']
        continuity = beat['properties']['continuity']
        continuity['required'] = ['mode']
        continuity['properties'].pop('heldAfter', None)
    essential = set(schema['required']) - {'flow', 'background', 'requirements', 'relations',
                                           'appearanceDefaults', 'description'}
    schema['required'] = [key for key in fields if key in essential]
    # A complex sequence can span multiple events rather than repeating one row.
    if groups:
        for array in groups['properties'].values():
            array['description'] = (
                'Execution slots for this source card; declare every referenced slot, including sequential actions '
                'under the same camera shot. The array position is the zero-based beatIndex.'
            )
            array['items']['properties']['intent']['description'] = (
                'This execution phase only. A different sequential phase requires a separate beat object.'
            )
    row['properties']['actions']['maxItems'] = 8
    from .semantic_prop_actions import add_event_fields
    add_event_fields(schema)


def remove_duplicate_event_actions(direction):
    """Preserve distinct beat, actor, target, motion and custody transitions."""
    removed = 0
    for row in direction.get('eventStates') or ():
        if not isinstance(row, dict) or not isinstance(row.get('actions'), list):
            continue
        actions = row['actions']
        signatures = set()
        unique = []
        for action in actions:
            key = json.dumps(action, sort_keys=True, ensure_ascii=False)
            if key not in signatures:
                signatures.add(key)
                unique.append(action)
        removed += len(actions) - len(unique)
        row['actions'] = unique
    return removed


def event_slot_issues(direction):
    """Check B event form and card-local references without changing the model response."""
    from .semantic_prop_actions import custody_step

    groups = direction.get('beatsByCard')
    if not isinstance(groups, dict):
        return []
    rows = direction.get('eventStates')
    if not isinstance(rows, list) or not rows:
        return [{'path': 'eventStates', 'reason': 'missing_event_inventory'}]
    issues = []
    for index, row in enumerate(rows):
        path = f'eventStates[{index}]'
        if not isinstance(row, dict):
            issues.append({'path': path, 'reason': 'invalid_event'})
            continue
        card = row.get('sourceCard')
        slots = groups.get(f'card_{card}')
        if type(card) is not int or not isinstance(slots, list) or not slots:
            issues.append({'path': path + '.sourceCard', 'reason': 'undeclared_event_card', 'card': card})
            continue
        _, custody_error = custody_step(row)
        if custody_error:
            issues.append({'path': path + '.actions', 'reason': custody_error, 'action': row.get('action')})
        actions = row.get('actions')
        if not isinstance(actions, list) or not actions:
            if not custody_error:
                issues.append({'path': path + '.actions', 'reason': 'missing_ordinary_actions', 'action': row.get('action')})
            continue
        entries = [(f'{path}.actions[{i}]', action) for i, action in enumerate(actions)]
        for location, action in entries:
            slot = action.get('beatIndex') if isinstance(action, dict) else None
            if type(slot) is not int or not 0 <= slot < len(slots):
                if not isinstance(action, dict) or 'beatIndex' not in action:
                    reason = 'missing_local_beat'
                elif type(slot) is not int:
                    reason = 'invalid_local_beat_type'
                else:
                    reason = 'undeclared_local_beat'
                issues.append({'path': location + '.beatIndex', 'reason': reason,
                               'card': card, 'slot': slot, 'declaredBeats': len(slots)})
    return issues


def _record_event_slot_issues(value, job, emit):
    issues = event_slot_issues(value)
    job['initialEventContractIssues'] = issues
    if issues:
        emit('log', f'[previs-design] 최초 사건 계약 불일치 {len(issues)}건')
    return issues


def extract_compact_event_response(response, schema, job, emit):
    """Only retain length-limited responses that already contain a complete valid contract."""
    from ..scene.contract_validation import contract_issues
    from ..scene.scene_response_adapter import extract_scene_object

    if (response.get('status') != 'incomplete'
            or (response.get('incomplete_details') or {}).get('reason') not in ('length', 'max_output_tokens')):
        value = extract_scene_object(response)
        _record_event_slot_issues(value, job, emit)
        if removed := remove_duplicate_event_actions(value):
            job['duplicatePrevisActionsRemoved'] = removed
        return value
    raw = response.get('output_text') or ''
    # Strip only JSON whitespace at the end, preserving quoted values verbatim.
    prefix = raw.rstrip(' \t\r\n')
    diagnostics = {'reason': 'output_limit', 'characters': len(raw),
                   'trailingWhitespaceCharacters': len(raw) - len(prefix)}
    job['spatialDesignOutputLimit'] = diagnostics
    if not raw:
        parsed = extract_scene_object({**response, 'status': 'completed'})
    else:
        try:
            parsed = json.loads(prefix)
        except json.JSONDecodeError:
            if len(prefix) == len(raw):
                raise
            # A single closing brace is safe only when the resulting contract validates.
            parsed = json.loads(prefix + '}')
            diagnostics['closedRoot'] = True
    if not isinstance(parsed, dict):
        raise ValueError('모델 장면 응답은 JSON 객체여야 합니다.')
    if removed := remove_duplicate_event_actions(parsed):
        job['duplicatePrevisActionsRemoved'] = removed
    if issues := contract_issues(parsed, schema) + _record_event_slot_issues(parsed, job, emit):
        diagnostics['invalidFields'] = [row['path'] for row in issues[:12]]
        raise ValueError('출력 한도에 도달한 프리비즈 응답에 유효한 실행 계약이 없습니다.')
    diagnostics['recovered'] = True
    emit('log', '[previs-design] 출력 한도 응답의 완전한 설계 계약 복구 · 추가 호출 없음')
    return parsed


def hydrate_direction(direction, source=''):
    """Supply execution defaults via the same canonical adapter used for saved directions."""
    from ..layout.prop_layout import inferred_prop_spec

    result = deepcopy(direction)
    result.setdefault('description', next((beat['intent'] for beat in result.get('beats', ())
                                           if beat.get('intent')), ''))
    result.setdefault('background', [.12, .14, .18])
    subjects = result.get('subjects') or []
    humans = [row for row in subjects if row.get('kind') == 'human']
    human_indices = {row['id']: index for index, row in enumerate(humans)}
    prop_index = 0
    inferred_positions = {row['id'] for row in subjects if 'position' not in row}
    for row in subjects:
        if row.get('kind') == 'human':
            index = human_indices[row['id']]
            row.setdefault('shape', 'box')
            row.setdefault('size', [1., 1., 1.])
            row.setdefault('color', [[.31, .50, .73], [.68, .42, .30]][index % 2])
            row.setdefault('position', [(index - (len(humans) - 1) / 2) * .92, 0., 0.])
        else:
            size, color = inferred_prop_spec(row, source)
            row.setdefault('shape', 'box')
            if 'size' not in row:
                row.update(size=size, sizeMode='dimensions')
            row.setdefault('color', color)
            row.setdefault('position', [((prop_index + 1) // 2) * (1 if prop_index % 2 else -1) * 1.35,
                                        1.35 + (prop_index // 5) * 1.25, 0.])
            prop_index += 1
        row.setdefault('yaw', None)

    from ..scene.scene_relations import source_support_placements
    placements = source_support_placements(result, source) if subjects else ()
    for card, relation in placements:
        if card != 0:
            continue
        relations = result.setdefault('relations', [])
        if not any(row.get('kind') == 'supported_by' and row.get('subject') == relation['subject']
                   for row in relations):
            relations.append(relation)

    from ..layout.prop_layout import place_opening_interactions
    if subjects:
        place_opening_interactions(result, source, inferred_positions)

    from ..scene.scene_execution_audit import source_locomotion_events
    from ..scene.scene_execution_links import _is_clause_subject, _mentions_entity
    from ..scene.scene_intent import source_scene_sections

    cards = source_scene_sections(source)
    actors = {row['id']: row for row in humans}

    events = list(source_locomotion_events(source, subjects))
    path_types = {'walkway', 'path', 'road', 'bridge', 'sidewalk', 'trail'}
    for beat in result.get('beats') or []:
        if beat.get('purpose') is None:
            beat['purpose'] = 'performance'
        if beat.get('weight') is None:
            beat['weight'] = 1.
        beat.setdefault('seconds', None)
        for action in beat.get('actions') or []:
            if action.get('role') is None:
                action['role'] = 'speaker' if action.get('action') in ('speak', 'sing') else 'performer'
            action.setdefault('yaw', None)
            action.setdefault('target', None)
            motion = action.get('motion') or {}
            if (action.get('action') in ('walk', 'run') and not action.get('target')
                    and action.get('position') is None):
                matching = [row for row in events if row['sourceCard'] == beat.get('card')
                            and row['subject'] == action['subject'] and row['action'] == action['action']]
                paths = {(row['id'], event['sourceQuote']) for event in matching for row in subjects
                         if row.get('kind') == 'prop' and scene_prop_key(row.get('label', '')) in path_types
                         and _mentions_entity(event['sourceQuote'], row)}
                card = beat.get('card')
                actor = actors.get(action['subject'])
                if not paths and actor and type(card) is int and 0 <= card < len(cards):
                    for clause in re.split(r'[.!?\n]+', cards[card]['text']):
                        if not re.search(r'(?:따라|along|경로|산책)', clause, re.I) or not _is_clause_subject(clause, actor):
                            continue
                        matches = [row for row in subjects if row.get('kind') == 'prop'
                                   and scene_prop_key(row.get('label', '')) in path_types and _mentions_entity(clause, row)]
                        if len(matches) == 1:
                            paths.add((matches[0]['id'], clause.strip()))
                if len({item[0] for item in paths}) == 1:
                    target, evidence = min(paths, key=lambda item: (len(item[1]), item[1]))
                    action.update(target=target, motion={'distance': None, **motion, 'reference': 'target',
                                                         'mode': 'path_follow', 'evidence': evidence})
        authored_cameras = [row['camera'] for row in beat.get('actions', ()) if isinstance(row.get('camera'), dict)]
        if authored_cameras and all(camera == authored_cameras[0] for camera in authored_cameras):
            if beat.get('camera') is None or beat.get('camera') == authored_cameras[0]:
                beat['camera'] = deepcopy(authored_cameras[0])
                for row in beat.get('actions', ()):
                    if row.get('camera') == authored_cameras[0]:
                        row.pop('camera')
        camera = beat.get('camera')
        if isinstance(camera, dict) and camera.get('scope') is None:
            camera['scope'] = 'performers'
    return result


def request_components(payload, body, images):
    """Text portions may be estimated separately; provider usage remains authoritative."""
    from ai_video.model_gateway.protocol import json_value_contract

    schema = body['text']['format']['schema']
    text = {
        'instructions': body['instructions'],
        'source': str(payload.get('request') or ''),
        'sourceCards': json.dumps(payload.get('sourceCards', ()), ensure_ascii=False, separators=(',', ':')),
        'objects': json.dumps({key: payload[key] for key in ('objectRegistry', 'assetMapping') if key in payload},
                              ensure_ascii=False, separators=(',', ':')),
        'schema': json.dumps(schema, ensure_ascii=False, separators=(',', ':')),
        'gatewayTextContractForJsonObjectRoutes': json_value_contract(schema, compact_previs=True),
        'other': json.dumps({key: value for key, value in payload.items()
                             if key not in ('request', 'sourceCards', 'objectRegistry', 'assetMapping')},
                            ensure_ascii=False, separators=(',', ':')),
    }
    counts = {name: {'characters': len(value), 'utf8Bytes': len(value.encode())} for name, value in text.items()}
    return {'components': counts, 'imageCount': sum(row.get('type') == 'input_image' for row in images),
            'perComponentTokensAvailable': False}


def record_requirements(job, source, objects):
    from ..scene.scene_execution_audit import source_required_events
    from ..scene.scene_intent import source_scene_sections
    from .spatial_coverage import source_coverage

    cards = source_scene_sections(source)
    rows = [{'id': f'card:{index}', 'category': 'card', 'sourceCard': index, 'source': card['text']}
            for index, card in enumerate(cards)]
    for category, items in (('space', source_coverage(source)), ('event', source_required_events(source, objects))):
        for index, item in enumerate(items):
            rows.append({**item, 'id': f'{category}:{item.get("eventId") or item.get("id") or index}',
                         'category': category})
    job.setdefault('spatialPipeline', {})['requirements'] = rows


def record_proposal(job, proposal):
    pipeline = job.setdefault('spatialPipeline', {})
    pipeline['semanticProposal'] = {'status': 'proposed', 'fingerprint': digest(proposal),
                                    'dependsOn': [row['id'] for row in pipeline.get('requirements', ())]}


def record_execution(job, design, *, space_issues=(), behavior_issues=(), camera_issues=()):
    """Keep the last confirmed version if a later proposal is blocked."""
    pipeline = job.setdefault('spatialPipeline', {})
    geometry = (design.get('spatialContext') or {}).get('setGeometry') or {}
    objects = {'object:' + row['id']: row for row in [*geometry.get('environment', ()), *design['subjects']]}
    areas = {'space:' + row['id']: row for row in geometry.get('areas', ())}
    layout = {**areas, **objects, 'space:geometry': {k: v for k, v in geometry.items() if k != 'camera'}}
    rows = {'space': layout, 'behavior': {}, 'camera': {}}
    dependencies = {}
    requirements = pipeline.get('requirements', ())
    for ident in layout:
        dependencies[ident] = [row['id'] for row in requirements if row['category'] == 'space']
    previous_state = {}
    state_windows = []
    occurrences = {}
    for row in sorted(design['tracks'], key=lambda item: (item['start'], item['end'])):
        slot = (row.get('sourceBeat', row.get('sourceCard', 'timeline')), row['subject'], row.get('channel', row['action']))
        ordinal = occurrences.get(slot, 0)
        occurrences[slot] = ordinal + 1
        ident = 'action:' + ':'.join(map(str, (*slot, ordinal)))
        rows['behavior'][ident] = row
        refs = [row.get(key) for key in ('subject', 'target', 'interactionTarget', 'releaseTarget')]
        deps = [f'object:{ref}' for ref in refs if f'object:{ref}' in objects]
        deps.extend(previous_state[ref] for ref in refs if ref in previous_state
                    and rows['behavior'][previous_state[ref]]['end'] <= row['start'])
        if row['action'] in ('walk', 'run', 'move', 'sit', 'stand', 'look', 'turn'):
            deps.append('space:geometry')
        deps.extend(req['id'] for req in requirements if req.get('sourceCard') == row.get('sourceCard'))
        dependencies[ident] = list(dict.fromkeys(deps))
        state = f'state:{ident[7:]}'
        rows['behavior'][state] = {key: row[key] for key in ('subject', 'action', 'target', 'position', 'yaw',
                                                           'ownership', 'hand', 'end') if key in row}
        dependencies[state] = [ident]
        previous_state[row['subject']] = state
        state_windows.append((ident, row))
    shot_slots = {}
    for index, shot in enumerate(design['scenes']):
        card = shot.get('sourceCard', index)
        ordinal = shot_slots.get(card, 0)
        shot_slots[card] = ordinal + 1
        ident = f'camera:{card}:{ordinal}'
        rows['camera'][ident] = shot
        focus = set(shot['camera'].get('focus', ()))
        deps = ['space:geometry', *(f'object:{ref}' for ref in sorted(focus) if f'object:{ref}' in objects)]
        for actor in sorted(focus):
            tracks = [(key, track) for key, track in state_windows if track['subject'] == actor]
            deps.extend(key for key, track in tracks if track['start'] < shot['end'] and track['end'] > shot['start'])
            predecessors = [(key, track) for key, track in tracks if track['end'] <= shot['start']]
            if predecessors:
                deps.append('state:' + max(predecessors, key=lambda item: item[1]['end'])[0][7:])
        deps.extend(req['id'] for req in requirements if req.get('sourceCard') == card)
        dependencies[ident] = list(dict.fromkeys(deps))

    staged = pipeline.setdefault('stages', {})
    blocked = None
    for stage, issues in (('space', space_issues), ('behavior', behavior_issues), ('camera', camera_issues)):
        previous = staged.get(stage, {}).get('confirmed', {})
        status = 'waiting' if blocked else 'blocked' if issues else 'compiled'
        if issues and blocked is None:
            blocked = stage
        proposed = {key: {'fingerprint': digest(value), 'dependsOn': dependencies.get(key, [])}
                    for key, value in rows[stage].items()}
        changes = sorted(key for key in previous.keys() | proposed.keys() if previous.get(key) != proposed.get(key))
        staged[stage] = {'status': status, 'issues': deepcopy(list(issues)), 'proposed': proposed,
                         'confirmed': proposed if status == 'compiled' else previous, 'changed': changes}
