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


def hydrate_direction(direction, source=''):
    """Supply execution defaults via the same canonical adapter used for saved directions."""
    from ..layout.prop_layout import default_prop_spec
    from ..resources.scene_props import scene_prop_key

    result = deepcopy(direction)
    result.setdefault('background', [.12, .14, .18])
    subjects = result.get('subjects') or []
    humans = [row for row in subjects if row.get('kind') == 'human']
    human_indices = {row['id']: index for index, row in enumerate(humans)}
    prop_index = 0
    for row in subjects:
        if row.get('kind') == 'human':
            index = human_indices[row['id']]
            row.setdefault('shape', 'box')
            row.setdefault('size', [1., 1., 1.])
            row.setdefault('color', [[.31, .50, .73], [.68, .42, .30]][index % 2])
            row.setdefault('position', [(index - (len(humans) - 1) / 2) * .92, 0., 0.])
        else:
            key = scene_prop_key(row.get('label', ''))
            size, color = default_prop_spec(key)
            row.setdefault('shape', 'box')
            if 'size' not in row:
                row.update(size=size, sizeMode='dimensions')
            row.setdefault('color', color)
            row.setdefault('position', [((prop_index + 1) // 2) * (1 if prop_index % 2 else -1) * 1.35,
                                        1.35 + (prop_index // 5) * 1.25, 0.])
            prop_index += 1
        row.setdefault('yaw', None)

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
