"""Read-only checks on the response before scene adaptation or repair."""

from collections import Counter
import re

from ..resources.scene_interaction import _OPERATION_KINDS
from ..resources.scene_props import CATALOG, scene_prop_key
from ..scene.scene_response_adapter import extract_scene_object
from .posture_support import SEATS
from .spatial_coverage import assess_coverage, source_coverage
from .semantic_prop_actions import custody_step


def audit_initial_design(response, registry, source, *, model, origin, card_count):
    report = {'origin': origin, 'model': response.get('model') or model,
              'responseId': response.get('id'), 'providerStatus': response.get('status'),
              'usage': response.get('usage')}
    try:
        design = extract_scene_object(response)
    except (ValueError, TypeError, AttributeError):
        return {**report, 'status': 'unavailable', 'reason': 'incomplete_or_invalid_response'}

    issues = []
    def issue(category, kind, **context):
        issues.append({'category': category, 'kind': kind, **context})

    def rows(value, key):
        items = value.get(key)
        return [row for row in items if isinstance(row, dict)] if isinstance(items, list) else []

    objects = {row['id']: row for row in rows(design, 'subjects') if isinstance(row.get('id'), str)}
    counts = Counter(row['id'] for row in rows(design, 'subjects') if isinstance(row.get('id'), str))
    for ident in sorted(row['id'] for row in registry['objects'] if row.get('required') and row['id'] not in objects):
        issue('objects', 'required_object_missing', objectId=ident)
    roles = {row['id']: row.get('role') for row in registry['objects']}
    for ident, row in objects.items():
        if 'propType' not in row:
            continue
        expressed, registered = row['propType'], roles.get(ident)
        if row.get('kind') != 'prop' or not isinstance(expressed, str) or expressed not in CATALOG:
            issue('objects', 'invalid_functional_prop_type', objectId=ident, propType=expressed)
        elif isinstance(registered, str) and registered in CATALOG and expressed != registered:
            issue('objects', 'functional_type_conflicts_with_registry', objectId=ident, propType=expressed, registered=registered)
    for ident, count in counts.items():
        if count > 1:
            issue('objects', 'object_id_repeated', objectId=ident, count=count)
    spaces = design.get('spatialDesign')
    areas = {row['id'] for row in rows(spaces, 'areas') if isinstance(row.get('id'), str)} if isinstance(spaces, dict) else set()
    groups = design.get('beatsByCard')
    if not isinstance(groups, dict):
        return {**report, 'status': 'unavailable', 'reason': 'card_groups_missing', 'issues': issues}

    cards = {card: rows(groups, f'card_{card}') for card in range(card_count)}
    flat = [{**beat, 'card': card} for card, beats in cards.items() for beat in beats]
    for card, beats in cards.items():
        if not beats:
            issue('sequence', 'card_has_no_beats', sourceCard=card)
        for index, beat in enumerate(beats):
            camera = beat.get('camera')
            focus = camera.get('focus') if isinstance(camera, dict) else None
            if isinstance(focus, list):
                for ident in focus:
                    if not isinstance(ident, str) or ident not in objects:
                        issue('camera', 'camera_focus_not_registered', sourceCard=card, beatIndex=index, target=ident)

    supports = {row['subject'] for row in rows(design, 'relations')
                if isinstance(row.get('subject'), str) and isinstance(row.get('target'), str)
                and row['target'] in objects and scene_prop_key(objects[row['target']]) in SEATS
                and row.get('kind') in ('supported_by', 'seated_on') and row.get('scope') in ('initial', 'entire')}
    events = rows(design, 'eventStates')
    if not events:
        issue('actions', 'event_inventory_empty')
    for event in events:
        card = event.get('sourceCard')
        context = {'sourceCard': card, 'eventId': event.get('eventId')}
        if type(card) is not int or card not in cards:
            issue('sequence', 'event_card_not_declared', **context)
            continue
        actions = rows(event, 'actions')
        custody, custody_error = custody_step(event)
        if custody_error:
            issue('actions', custody_error, **context)
        if custody:
            def has_kind(ident, kind):
                return isinstance(ident, str) and objects.get(ident, {}).get('kind') == kind

            verb = custody['action']
            actor, target = custody.get('subject'), custody.get('target')
            if not has_kind(actor, 'human') or not has_kind(target, 'prop'):
                issue('actions', 'custody_actor_or_prop_unbound', **context)
            if verb == 'handover' and (not has_kind(custody.get('recipient'), 'human')
                                       or custody['recipient'] == actor):
                issue('actions', 'custody_recipient_unbound', **context)
            if verb == 'put_down' and (not has_kind(custody.get('support'), 'prop') or custody['support'] == target):
                issue('actions', 'custody_support_unbound', **context)
            if verb == 'acquire' and ('hand' not in custody or custody['hand'] not in ('left', 'right', None)):
                issue('actions', 'custody_hand_unbound', **context)
        elif not actions and not custody_error:
            issue('actions', 'event_actions_missing', **context)
        quote = event.get('sourceQuote') or ''
        if not isinstance(quote, str):
            quote = ''
        phase_slots = {row['action']: row['beatIndex'] for row in actions
                       if isinstance(row.get('action'), str) and type(row.get('beatIndex')) is int}
        if (re.search(r'덮[^.!?\n]{0,48}(?:바라보|바라본|응시)|'
                      r'clos\w*[^.!?\n]{0,48}(?:look|gaze)', quote, re.I)
                and 'close_book' in phase_slots):
            gaze_slots = [phase_slots[verb] for verb in ('turn', 'look_forward', 'look_around') if verb in phase_slots]
            if gaze_slots and phase_slots['close_book'] >= min(gaze_slots):
                issue('sequence', 'source_action_order_overlaps', **context)
        for action in actions:
            slot, verb, target = (action.get(key) for key in ('beatIndex', 'action', 'target'))
            detail = {**context, 'beatIndex': slot, 'action': verb}
            if type(slot) is not int or not 0 <= slot < len(cards[card]):
                issue('sequence', 'action_beat_not_declared', **detail)
            actor = action.get('subject') or event.get('actor')
            if not isinstance(actor, str) or actor not in objects:
                issue('actions', 'action_actor_not_registered', **detail)
            kinds = _OPERATION_KINDS.get(verb) if isinstance(verb, str) else None
            if (verb == 'sit' and not target and isinstance(actor, str) and actor not in supports
                    and any(scene_prop_key(row) in SEATS for row in objects.values())
                    and re.search(r'자리(?:에|에선)|의자|소파|벤치|\b(?:seat|chair|sofa|bench)\b', quote, re.I)
                    and not re.search(r'바닥|지면|\b(?:floor|ground)\b', quote, re.I)):
                issue('actions', 'seat_support_unbound', **detail)
            if kinds and not target:
                issue('actions', 'operation_target_missing', **detail)
            elif target is not None:
                if not isinstance(target, str) or target not in objects and target not in areas and target != 'camera':
                    issue('actions', 'action_target_not_registered', target=target, **detail)
                elif kinds and (target not in objects or scene_prop_key(objects[target]) not in kinds):
                    issue('actions', 'operation_target_type_mismatch', target=target, **detail)
    from .event_semantics import executable_semantic_issues
    issues.extend(executable_semantic_issues(source, design))

    if isinstance(spaces, dict):
        try:
            for check in assess_coverage(spaces, source_coverage(source), direction={'beats': flat}):
                if check['status'] == 'missing':
                    issue('camera' if check['kind'] == 'camera' else 'space', 'source_coverage_missing',
                          sourceCard=check['card'], requirement=check['kind'], value=check['value'], quote=check['quote'])
        except (KeyError, TypeError, AttributeError):
            issue('space', 'spatial_proposal_not_checkable')
    elif source_coverage(source):
        issue('space', 'spatial_proposal_missing')

    categories = ('objects', 'space', 'actions', 'sequence', 'camera')
    return {**report, 'status': 'issues_found' if issues else 'no_issues_detected',
            'checkedObjects': len(objects), 'checkedBeats': len(flat),
            'findingsByCategory': {name: sum(row['category'] == name for row in issues) for name in categories},
            'issues': issues}
