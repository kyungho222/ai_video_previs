"""State transitions authored with the scene and audited before adaptation."""
from hashlib import sha256
import re

from ..scene.scene_execution_links import _mentions_entity
from ..scene.scene_intent import source_scene_sections
from ..scenario.sections import mask_dialogue

INSTRUCTIONS = (
    ' Return eventStates for every essential source action and state change, including acquisition and presentation. '
    'Treat sourceEventStates as Python hints. The original card controls actor, action and target. Ignore conflicting hints; reuse source-backed IDs. '
    'Every row needs the zero-based sourceCard, verbatim sourceQuote, registered actor and target or null, '
    'recipient or null, action, and explicit startState and endState facts. Use registered IDs for entity and '
    'relational values. Use null for no owner. Keep area, support, nearby object and camera targets distinct. Touch and adjustment preserve support, attachment and custody. Explicit acquisition, release or transfer changes custody. '
    'Do not put a later acquisition into initialOwnership. Separate a load-bearing support from a backrest. '
    'Use support=floor for floor seating and backrest=<registered object> for back orientation. '
    'For taking out and holding an object toward another subject, use action=present and model owner null to '
    'actor plus presentation toward the recipient. Preserve these conditions even when fine contact is deferred.'
)


def add_wire_schema(schema):
    def object_schema(fields):
        return {'type': 'object', 'properties': fields, 'required': list(fields), 'additionalProperties': False}
    string = {'type': 'string'}
    optional_id = {'type': ['string', 'null']}
    fact = object_schema({'entity': string, 'property': string, 'value': optional_id})
    states = {'type': 'array', 'items': fact, 'minItems': 1}
    row = object_schema({'eventId': string, 'sourceCard': {'type': 'integer'}, 'sourceQuote': string,
                         'actor': string, 'target': optional_id, 'recipient': optional_id,
                         'action': string, 'startState': states, 'endState': states})
    schema['properties']['eventStates'] = {'type': 'array', 'items': row}
    schema['required'].append('eventStates')


def use_event_owned_actions(schema):
    """Place executable source transitions next to their completion facts."""
    from copy import deepcopy
    fields = schema['properties']
    groups = fields.get('beatsByCard')
    arrays = list(groups['properties'].values()) if groups else [fields['beats']]
    actions = deepcopy(arrays[0]['items']['properties']['actions'])
    action = actions['items']
    action['properties']['beatIndex'] = {'type': 'integer', 'minimum': 0,
                                         'description': 'Local beat within the event sourceCard, starting at zero.'}
    action['required'].append('beatIndex')
    action['properties']['target']['description'] = (
        'Explicit registered ID for this action when it uses or observes a target. '
        'Choose by action type and source. Never inherit a different action target from the event. '
        'Null or omission is only for actions that do not need a target.'
    )
    row = fields['eventStates']['items']
    row['properties']['actions'] = {**actions, 'minItems': 1}
    row['required'].append('actions')
    for array in arrays:
        beat = array['items']
        del beat['properties']['actions']
        beat['required'].remove('actions')
    schema['properties'] = {'eventStates': fields['eventStates'], **fields}


AREA_TARGET_ACTIONS = frozenset(('walk', 'run', 'move', 'enter', 'exit', 'cross', 'pass_by', 'look', 'turn'))
CAMERA_TARGET_ACTIONS = frozenset(('look', 'turn', 'turn_body', 'wave', 'wave_both'))


def repair_source_event_targets(direction, area_ids, source):
    """Resolve semantic targets without assigning a new support or shooting subject."""
    import re
    from ..scene.scene_intent import source_quote_match

    from ..resources.scene_props import scene_prop_key
    from ..scene.scene_ownership import source_pickup_use

    cards = source_scene_sections(source) or [{'text': source}]
    objects = {row['id']: row for row in direction.get('subjects', ())
               if isinstance(row, dict) and isinstance(row.get('id'), str)}
    changes = []
    late_acquisitions = set()
    camera_body_turn = re.compile(
        r'(?:카메라|렌즈)(?:를|을)?\s*(?:쪽으로|향해|향하여)\s*(?:몸(?:을)?|상체(?:를)?)\s*돌'
        r'|\bturn\w*\s+(?:(?:his|her|their|the)\s+)?(?:body\s+)?'
        r'(?:toward(?:s)?|to face)\s+(?:the\s+)?camera\b', re.I)
    for event in direction.get('eventStates') or ():
        if not isinstance(event, dict):
            continue
        card, target, proof = (event.get(key) for key in ('sourceCard', 'target', 'sourceQuote'))
        if (type(card) is not int or not 0 <= card < len(cards)
                or not source_quote_match(proof, mask_dialogue(cards[card]['text']))):
            continue
        obj = objects.get(target)
        if obj and card > 0 and source_pickup_use(obj, proof, use=event.get('action')):
            late_acquisitions.add((event.get('actor'), target))
        target_is_view = (target == 'camera' or obj and
                          (obj.get('kind') == 'human' or scene_prop_key(obj) not in ('book', 'menu')))
        target_in_quote = (obj and _mentions_entity(proof, obj)
                           or obj and scene_prop_key(obj) == 'window' and re.search(r'창밖|창\s*너머', proof)
                           or target == 'camera' and re.search(r'카메라|\bcamera\b', proof, re.I))
        if (target_is_view and target_in_quote and event.get('action') in ('look', 'gaze', 'turn_head', 'look_at', 'turn')
                and not re.search(_OPERATION_TARGET_EVIDENCE['turn_page'], proof, re.I)
                and re.search(r'바라보|바라본|응시|시선을\s*(?:옮|돌|향)|'
                              r'\b(?:look\w* (?:at|toward|out)|gaze\w* (?:at|toward|out))\b', proof, re.I)
                and not re.search(r'않|말고|금지|\b(?:not|never|without)\b', proof, re.I)):
            for action in event.get('actions') or ():
                if (isinstance(action, dict) and action.get('action') == 'turn_page'
                        and action.get('target', target) == target
                        and action.get('subject') in (None, event.get('actor'))):
                    action.update(action='turn', target=target, bodyPart='head', tracking='continuous')
                    event['action'] = 'look'
                    changes.append({'eventId': event.get('eventId'), 'before': 'turn_page', 'after': 'turn',
                                    'reason': 'source_gaze_not_page_turn', 'target': target, 'sourceQuote': proof})
        if event.get('action') == 'sit' and isinstance(target, str):
            floor_alias = (any(target == f'{area}_floor' for area in area_ids)
                           and re.search(r'바닥|지면|\b(?:floor|ground)\b', proof, re.I))
            if target in area_ids or floor_alias:
                event['target'] = None
                for action in event.get('actions') or ():
                    if isinstance(action, dict) and action.get('action') == 'sit' and action.get('target') == target:
                        action['target'] = None
                changes.append({'eventId': event.get('eventId'), 'before': target, 'after': None,
                                'reason': 'location_is_not_posture_support', 'sourceQuote': proof})
        if event.get('action') in ('turn', 'turn_body') and camera_body_turn.search(proof):
            for action in event.get('actions') or ():
                if (isinstance(action, dict) and action.get('action') in ('turn', 'turn_page')
                        and action.get('target') in (None, 'camera')
                        and action.get('subject') in (None, event.get('actor'))):
                    before = action['action']
                    if before == 'turn' and action.get('target') == 'camera' and target == 'camera':
                        continue
                    action.update(action='turn', target='camera')
                    event['target'] = 'camera'
                    changes.append({'eventId': event.get('eventId'), 'before': before, 'after': 'turn',
                                    'reason': 'source_body_turn_to_camera', 'sourceQuote': proof})
    if late_acquisitions and isinstance(direction.get('initialOwnership'), list):
        opening = mask_dialogue(cards[0]['text'])
        retained = []
        for row in direction['initialOwnership']:
            pair = (row.get('owner'), row.get('prop')) if isinstance(row, dict) else (None, None)
            proof = row.get('evidence') if isinstance(row, dict) else None
            if (pair in late_acquisitions and proof and not source_quote_match(proof, opening)
                    and source_pickup_use(objects[pair[1]], proof, require_use=False)
                    and any(source_quote_match(proof, mask_dialogue(card['text'])) for card in cards[1:])):
                changes.append({'reason': 'explicit_later_pickup_not_initial_ownership',
                                'subject': pair[0], 'target': pair[1], 'sourceQuote': proof})
            else:
                retained.append(row)
        direction['initialOwnership'] = retained
    return changes


def remove_foreign_card_beats(direction, source):
    """Remove only empty copies with literal evidence in their actual card."""
    from ..scene.scene_intent import source_quote_match

    cards = source_scene_sections(source)
    beats = direction.get('beats') or []
    quotes = [(beat.get('continuity') or {}).get('sourceQuote') for beat in beats]
    valid = {quote for beat, quote in zip(beats, quotes) if isinstance(quote, str)
             and type(beat.get('card')) is int and 0 <= beat['card'] < len(cards)
             and source_quote_match(quote, cards[beat['card']]['text'])}
    verified_cards = {beat['card'] for beat, quote in zip(beats, quotes)
                      if type(beat.get('card')) is int and 0 <= beat['card'] < len(cards)
                      and (beat.get('actions') or isinstance(quote, str) and source_quote_match(quote, cards[beat['card']]['text']))}
    changes, retained = [], []
    for beat, quote in zip(beats, quotes):
        card = beat.get('card')
        if (isinstance(quote, str) and quote in valid and type(card) is int and card in verified_cards
                and not beat.get('actions') and not source_quote_match(quote, cards[card]['text'])):
            changes.append({'reason': 'duplicate_foreign_card_beat', 'sourceCard': card, 'sourceQuote': quote})
        else:
            retained.append(beat)
    direction['beats'] = retained
    return changes


# Use execution capabilities to filter object kinds. These source patterns
# authorize conservative recovery of a missing operation target.
_OPERATION_TARGET_EVIDENCE = {
    'turn_page': r'(?:책장|페이지|쪽)\s*(?:을|를|이|가)?[^.!?\n]{0,18}넘|\b(?:turn|flip)\w*[^.!?\n]{0,20}\bpages?\b',
    'close_book': r'(?:책|책자|메뉴판)(?:을|를)?\s*(?:덮|닫)|\bclos\w*[^.!?\n]{0,20}\b(?:book|menu)\b',
    'drink': r'마시|마신|\b(?:drink\w*|sip\w*)\b',
    'pour': r'따르|따른|붓|\bpour\w*\b',
    'eat': r'먹|한입|\b(?:eat\w*|bite\w*)\b',
    'open_door': r'열|\bopen\w*\b',
    'close_door': r'닫|\bclos\w*\b',
    'open_drawer': r'열|\bopen\w*\b',
    'close_drawer': r'닫|\bclos\w*\b',
}


def _missing_operation_targets(verb, quote, objects, kinds):
    from ..resources.scene_props import CATALOG, scene_prop_key

    pattern = _OPERATION_TARGET_EVIDENCE.get(verb)
    if not pattern:
        return []
    compatible = []
    for row in objects.values():
        if row.get('kind') != 'prop' or row.get('geometryRole') == 'region':
            continue
        key = scene_prop_key(row)
        role = row.get('role')
        if not key and 'propType' not in row and isinstance(role, str) and role in CATALOG:
            key = role
        if key in kinds:
            compatible.append((row, key))
    candidates = set()
    for clause in re.split(r'[.!?。\n]', quote):
        if (not re.search(pattern, clause, re.I)
                or re.search(r'않|말고|금지|\b(?:not|never|without)\b', clause, re.I)):
            continue
        # An exact object name is stronger than a generic catalog alias.
        exact = []
        for row, key in compatible:
            label = row.get('label') or ''
            aliases = {name.casefold() for name in CATALOG[key][0]}
            if (re.search(r'(?<![\w-])' + re.escape(row['id']) + r'(?![\w-])', clause)
                    or label and label.casefold() not in aliases and re.search(
                        r'(?<![\w-])' + re.escape(label) + r'(?![A-Za-z0-9_-])', clause, re.I)):
                exact.append(row['id'])
        if exact:
            candidates.update(exact)
        elif verb == 'turn_page':
            # "Turns a page" identifies the class, without naming a title.
            candidates.update(row['id'] for row, _ in compatible)
        else:
            candidates.update(row['id'] for row, _ in compatible if _mentions_entity(clause, row))
    return sorted(candidates)


def attach_event_actions(direction, *, source=None, registry=None, adjustments=None, strict_prop_events=False):
    """Project event actions; resolve missing operation targets only with unique evidence."""
    by_card = {}
    for beat in direction.get('beats', []):
        if isinstance(beat, dict) and type(beat.get('card', 0)) is int:
            beat.setdefault('actions', [])
            by_card.setdefault(beat.get('card', 0), []).append(beat)
    from ..scene.scene_intent import source_quote_match

    from ..resources.scene_interaction import _OPERATION_KINDS

    cards = (source_scene_sections(source) or [{'text': source}]) if source else []
    objects = {row['id']: row for row in (registry or {}).get('objects', ())}
    scene_objects = {row['id']: row for row in direction.get('subjects', ())
                     if isinstance(row, dict) and isinstance(row.get('id'), str) and row.get('label')}
    if registry is None:
        objects = scene_objects
    from .semantic_prop_actions import VERBS

    issues = []
    for event in direction.get('eventStates') or []:
        if not isinstance(event, dict):
            continue
        ident, card = event.get('eventId'), event.get('sourceCard')
        if cards and (type(card) is not int or not 0 <= card < len(cards)
                      or not source_quote_match(event.get('sourceQuote'), mask_dialogue(cards[card]['text']))):
            issues.append({'eventId': ident, 'reason': 'event_source_or_card_mismatch'})
            continue
        actions = event.get('actions')
        if not isinstance(actions, list) or not actions:
            issues.append({'eventId': ident, 'reason': 'missing_event_actions'})
            continue
        for action in actions:
            slot = action.get('beatIndex') if isinstance(action, dict) else None
            subject = (action.get('subject') or event.get('actor')) if isinstance(action, dict) else None
            if (not strict_prop_events
                    and cards and type(slot) is int and slot > 0 and len(by_card.get(card, ())) == 1
                    and subject == event.get('actor')):
                issues.append({'eventId': ident, 'reason': 'unambiguous_local_beat_recovered',
                               'sourceCard': card, 'before': slot, 'after': 0})
                slot = 0
            if (not isinstance(ident, str) or not ident or type(card) is not int or type(slot) is not int
                    or not 0 <= slot < len(by_card.get(card, [])) or not isinstance(action.get('action'), str)
                    or not isinstance(subject, str)):
                issues.append({'eventId': ident, 'reason': 'invalid_event_action_or_beat'})
                continue
            beat = by_card[card][slot]
            projected = {**{key: value for key, value in action.items() if key != 'beatIndex'}, 'subject': subject}
            verb = projected['action']
            if verb in VERBS:
                issues.append({'eventId': ident, 'reason': 'uncompiled_custody_action', 'action': verb})
                continue
            kinds = _OPERATION_KINDS.get(verb)
            if cards and kinds and not projected.get('target'):
                if strict_prop_events:
                    issues.append({'eventId': ident, 'reason': 'operation_target_missing', 'action': verb})
                    continue
                candidates = _missing_operation_targets(verb, event['sourceQuote'], objects, kinds)
                detail = {'eventId': ident, 'sourceCard': card, 'action': verb,
                          'subject': subject, 'sourceQuote': event['sourceQuote']}
                if len(candidates) != 1 or candidates[0] not in scene_objects:
                    issues.append({**detail, 'reason': 'operation_target_unresolved', 'candidates': candidates})
                    continue
                projected['target'] = candidates[0]
                action['target'] = candidates[0]
                if adjustments is not None:
                    adjustments.append({**detail, 'reason': 'source_operation_target_recovered',
                                        'target': candidates[0]})
            elif not strict_prop_events and 'target' not in projected and event.get('target') is not None:
                projected['target'] = event['target']
            if not isinstance(beat.get('actions'), list):
                beat['actions'] = []
            existing = beat['actions']
            match = next((item for item in existing if isinstance(item, dict)
                          and {k: v for k, v in item.items() if k != 'eventIds'} == projected), None)
            if match is None:
                existing.append({**projected, 'eventIds': [ident]})
            elif ident not in match.setdefault('eventIds', []):
                match['eventIds'].append(ident)
    for card, beats in by_card.items():
        for index, beat in enumerate(beats):
            if beat.get('purpose') == 'performance' and not beat.get('actions'):
                issues.append({'sourceCard': card, 'beatIndex': index,
                               'reason': 'performance_beat_without_execution', 'intent': beat.get('intent')})
    return issues


def audit_action_event_ids(direction, expected, authored):
    """Check explicit model links independently of the state-fact audit."""
    events = {row['eventId']: row for row in authored}
    events.update((row['eventId'], row) for row in expected)
    links = {}
    issues = []
    beat_slots = {}
    action_slots = {}
    for beat in direction.get('beats', ()):
        card = beat.get('card')
        slot = beat_slots.get(card, 0)
        beat_slots[card] = slot + 1
        action_slots.update((id(action), slot) for action in beat.get('actions', ()))
    for index, (card, action) in enumerate(direction_actions(direction)):
        ids = action.get('eventIds', [])
        if not isinstance(ids, list) or any(not isinstance(ident, str) for ident in ids):
            issues.append({'actionIndex': index, 'reason': 'invalid_event_ids'})
            continue
        for ident in dict.fromkeys(ids):
            event = events.get(ident)
            declared_step = event and any(
                isinstance(step, dict) and step.get('beatIndex') == action_slots.get(id(action))
                and step.get('action') == action.get('action')
                and (step.get('subject') or event['actor']) == action.get('subject')
                and step.get('target', event.get('target')) == action.get('target')
                for step in event.get('actions') or ()
            )
            parent_match = event and event['actor'] == action.get('subject') and (
                action.get('action') in (event.get('acceptableActions') or [event['action']])
                and (event.get('target') is None or event['target'] == action.get('target')))
            if (event is None or event['sourceCard'] != card or not (declared_step or parent_match)
                    or action.get('recipient') and action['recipient'] != event.get('recipient')):
                issues.append({'eventId': ident, 'actionIndex': index, 'reason': 'invalid_action_event_link'})
                continue
            links.setdefault(ident, []).append(index)
    issues.extend({'eventId': ident, 'reason': 'explicit_action_event_link_missing'}
                  for ident in events if ident not in links)
    return {'links': links, 'issues': issues,
            'sourceAdditions': [row['eventId'] for row in authored
                                if row['eventId'] in links and not any(e['eventId'] == row['eventId'] for e in expected)]}


def source_expectations(source, registry, events):
    from .portable_presentation import reveal_clauses
    from .spatial_integration import source_backrests
    from ..scene.scene_intent import _source_camera_focus

    people = [s for s in registry if s.get('kind') == 'human']
    props = [s for s in registry if s.get('kind') == 'prop']
    rows = [dict(eventId=r['eventId'], sourceCard=r['sourceCard'], sourceQuote=r['sourceQuote'],
                 actor=r['subject'], target=r.get('target'), action=r['action'], acceptableActions=r.get('acceptableActions'),
                 **{key: r[key] for key in ('passageDirection', 'camera', 'returnToOrigin') if key in r})
            for r in events]
    sections = source_scene_sections(source) or [{'text': source}]
    for row in rows:
        if row['action'] == 'sit':
            backrests = source_backrests(registry, row['sourceQuote'])
            if len(backrests) == 1:
                row.update(target=backrests[0]['id'], floorBackrest=True,
                           requiredEnd={'support': 'floor', 'backrest': backrests[0]['id']})
    for card, section in enumerate(sections):
        for clause, match in reveal_clauses(mask_dialogue(section['text'])):
            item = match['item'] or match['english_item']
            targets = [s['id'] for s in props if _mentions_entity(item, s)]
            if len(targets) != 1:
                continue
            excerpt = clause.strip()
            ident = sha256(repr((card, excerpt, targets[0])).encode()).hexdigest()[:16]
            actors = [s['id'] for s in people if _mentions_entity(clause[:match.start()], s)]
            viewers = _source_camera_focus(match['offer'] or match['english_offer'], section['text'], people)
            rows.append(dict(eventId=f'state_{ident}', sourceCard=card, sourceQuote=excerpt,
                             actor=actors[0] if len(actors) == 1 else None, target=targets[0], action='present',
                             recipient=viewers[0] if len(viewers) == 1 else None,
                             requiredStart={'owner': None}, requiredEnd={'owner': 'actor', 'presentation': 'recipient'}))
    return rows


def bind_events(events, actions, initial=()):
    """Consume distinct implementing actions in execution order and carry their state forward."""
    from .semantic_prop_actions import VERBS
    claimed = set()
    ordered = []
    issues = []
    bindings = {}
    facts = {(link.get('prop'), 'owner'): link.get('owner') for link in initial}
    for event in events:
        ident = event['eventId']
        for index, (card, action) in enumerate(actions):
            if index in claimed or card != event['sourceCard']:
                continue
            if 'eventIds' in action and ident not in (action.get('eventIds') or ()):
                continue
            if event.get('action') in VERBS:
                ownership = {'acquire': 'keep', 'handover': 'transfer', 'put_down': 'release'}[event['action']]
                steps = [step for step in event.get('actions') or ()
                         if step.get('action') == 'hold' and step.get('ownership') == ownership
                         and step.get('target') == event.get('target')]
                if not any(all(action.get(key) == step.get(key) for key in
                               ('subject', 'action', 'target', 'hand', 'ownership', 'releaseTarget'))
                           for step in steps):
                    continue
            elif event.get('actions'):
                if not any(action.get('subject') == (step.get('subject') or event['actor'])
                           and action.get('action') == step.get('action')
                           and action.get('target') == step.get('target')
                           for step in event['actions'] if isinstance(step, dict)):
                    continue
            elif (action.get('subject') != event['actor']
                    or action.get('action') not in (event.get('acceptableActions') or [event['action']])
                    or event.get('target') is not None and action.get('target') != event['target']):
                continue
            if action.get('recipient') and action['recipient'] != event.get('recipient'):
                continue
            claimed.add(index)
            bindings[ident] = index
            ordered.append((index, event))
            break
        else:
            issues.append({'eventId': ident, 'reason': 'implementing_action_missing'})
    for _, event in sorted(ordered, key=lambda item: item[0]):
        for fact in event.get('startState') or ():
            key = (fact['entity'], fact['property'].strip().lower())
            if key in facts and facts[key] != fact['value']:
                issues.append({'eventId': event['eventId'], 'reason': 'preceding_state_conflict'})
                break
        else:
            for fact in event.get('endState') or ():
                facts[(fact['entity'], fact['property'].strip().lower())] = fact['value']
    return bindings, issues


def restore_unambiguous_postures(events, direction):
    """Fill an empty posture channel only when the source fixes the actor, action and beat."""
    from ..scene.scene_contract import action_channel
    changes = []
    for event in events:
        options = event.get('acceptableActions') or [event['action']]
        if len(options) != 1 or action_channel(options[0]) != 'posture' or event.get('target'):
            continue
        beats = [beat for beat in direction.get('beats', ()) if beat.get('card') == event['sourceCard']]
        if len(beats) != 1:
            continue
        actions = beats[0].get('actions')
        if not isinstance(actions, list) or not event.get('actor'):
            continue
        if any(row.get('subject') == event['actor'] and action_channel(row.get('action')) == 'posture'
               for row in actions):
            continue
        if any(event['eventId'] in (row.get('eventIds') or ()) for _, row in direction_actions(direction)):
            continue  # A conflicting semantic ID must not be attached to a second action.
        actions.append(dict(subject=event['actor'], action=options[0], target=None, role='performer', yaw=None, eventIds=[event['eventId']]))
        changes.append(dict(eventId=event['eventId'], action=options[0], sourceCard=event['sourceCard']))
    return changes


def direction_actions(direction):
    return [(beat.get('card', index), action)
            for index, beat in enumerate(direction.get('beats') or ()) if isinstance(beat, dict)
            for action in beat.get('actions') or () if isinstance(action, dict)]


def assess_states(authored, expected, direction, source, registry, *, area_ids=(), sparse=False):
    from ..scene.scene_intent import source_quote_match

    cards = source_scene_sections(source) or [{'text': source}]
    objects = {row['id']: row for row in registry}
    by_id = {row['eventId']: row for row in expected}
    issues, accepted = [], []
    seen = set()
    represented = set()
    for row in authored if isinstance(authored, list) else ():
        if not isinstance(row, dict):
            continue
        ident = row.get('eventId')
        card, actor, target, recipient = (row.get(k) for k in ('sourceCard', 'actor', 'target', 'recipient'))
        required = by_id.get(ident) if isinstance(ident, str) else None
        if required:
            represented.add(ident)
        reason = None
        if not isinstance(ident, str) or not ident or ident in seen:
            reason = 'invalid_or_duplicate_event_id'
        elif type(card) is not int or not 0 <= card < len(cards) or not source_quote_match(row.get('sourceQuote'), cards[card]['text']):
            reason = 'event_source_or_card_mismatch'
        elif not isinstance(row.get('action'), str) or not row['action'].strip() or any(
            value is not None and (not isinstance(value, str) or value not in objects)
            for value in (actor, recipient)
        ) or actor is None or (target is not None and (
            not isinstance(target, str) or target not in objects
            and not (target in area_ids and row['action'] in AREA_TARGET_ACTIONS)
            and not (target == 'camera' and row['action'] in CAMERA_TARGET_ACTIONS)
        )):
            reason = 'event_entity_or_action_missing'
        elif required and any(required.get(k) is not None and required[k] != row.get(k)
                              for k in ('actor', 'target', 'recipient', 'sourceCard')):
            reason = 'required_event_binding_mismatch'
        elif required and row['action'] not in [required['action'], *(required.get('acceptableActions') or ())]:
            reason = 'required_event_binding_mismatch'
        elif required and not (source_quote_match(row['sourceQuote'], required['sourceQuote'])
                               or source_quote_match(required['sourceQuote'], row['sourceQuote'])):
            reason = 'required_event_evidence_mismatch'
        inherited_start = []
        if not reason and sparse and 'startState' not in row and required and required['action'] == 'present':
            inherited_start = [{'entity': target, 'property': 'owner', 'value': None}]
        fact_sets = {}
        if not reason:
            for phase in ('startState', 'endState'):
                facts = row.get(phase, inherited_start if sparse and phase == 'startState' else None)
                if not isinstance(facts, list) or not sparse and not facts:
                    reason = 'missing_state'
                    break
                fact_map = {}
                for fact in facts:
                    if not isinstance(fact, dict) or not isinstance(fact.get('entity'), str) or fact['entity'] not in objects \
                            or not isinstance(fact.get('property'), str) or not fact['property'].strip() \
                            or 'value' not in fact or (fact['value'] is not None and not isinstance(fact['value'], str)):
                        reason = 'invalid_state_fact'
                        break
                    key = (fact['entity'], fact['property'].strip().lower())
                    if key in fact_map and fact_map[key] != fact['value']:
                        reason = 'conflicting_state_facts'
                        break
                    fact_map[key] = fact['value']
                if reason:
                    break
                fact_sets[phase] = fact_map
        if reason:
            issues.append({'eventId': ident, 'reason': reason})
            continue
        seen.add(ident)
        start, end = fact_sets['startState'], fact_sets['endState']
        if required and required.get('floorBackrest') and (
                end.get((actor, 'support')) != 'floor' or end.get((actor, 'backrest')) != target):
            issues.append({'eventId': ident, 'reason': 'floor_support_or_backrest_missing'})
        elif required and required['action'] == 'present' and (
                (target, 'owner') not in start or start[(target, 'owner')] is not None
                or end.get((target, 'owner')) != actor
                or (target, 'presentation') not in end or not end[(target, 'presentation')]
                or recipient is not None and end[(target, 'presentation')] != recipient):
            issues.append({'eventId': ident, 'reason': 'acquisition_or_presentation_state_missing'})
        else:
            accepted.append({'startState': inherited_start, **row, 'acceptableActions': (required or {}).get('acceptableActions')})
    bindings, binding_issues = bind_events(accepted, direction_actions(direction), direction.get('initialOwnership') or ())
    issues.extend(binding_issues)
    if sparse:
        for requirement in expected:
            if requirement['eventId'] in represented:
                continue
            for authored_event in accepted:
                if authored_event['eventId'] not in bindings or authored_event['sourceCard'] != requirement['sourceCard']:
                    continue
                proof = authored_event['sourceQuote']
                if not (source_quote_match(requirement['sourceQuote'], proof)
                        or source_quote_match(proof, requirement['sourceQuote'])):
                    continue
                matches = [step for step in authored_event.get('actions') or ()
                           if (step.get('subject') or authored_event.get('actor')) == requirement['actor']
                           and step.get('action') in (requirement.get('acceptableActions') or [requirement['action']])
                           and (requirement.get('target') is None or step.get('target') == requirement['target'])]
                if matches:
                    represented.add(requirement['eventId'])
                    break
    issues.extend({'eventId': row['eventId'], 'reason': 'required_event_state_missing'}
                  for row in expected if row['eventId'] not in represented)
    return {'status': 'issues_found' if issues else 'verified' if accepted else 'no_events', 'bindings': bindings, 'expected': expected,
            'authored': authored if isinstance(authored, list) else [], 'accepted': accepted, 'issues': issues}


def reconcile_states(audit, direction):
    """Restore source-proven facts while retaining the raw design findings."""
    from copy import deepcopy

    from ..scene.scene_intent import source_quote_match

    expected = {row['eventId']: row for row in audit['expected']}
    resolved = {row['eventId']: row for row in audit['accepted']}
    corrections = []
    authored = {row['eventId']: row for row in audit['authored']
                if isinstance(row, dict) and isinstance(row.get('eventId'), str)}
    for finding in audit['issues']:
        ident, reason = finding['eventId'], finding['reason']
        source = expected.get(ident) if isinstance(ident, str) else None
        row = authored.get(ident) if isinstance(ident, str) else None
        if not source or not row:
            continue
        if reason == 'floor_support_or_backrest_missing':
            facts = [{'entity': row['actor'], 'property': 'support', 'value': 'floor'},
                     {'entity': row['actor'], 'property': 'backrest', 'value': row['target']}]
            retained = [fact for fact in row['endState'] if (fact['entity'], fact['property'].lower()) not in
                        {(fact['entity'], fact['property']) for fact in facts}]
            resolved[ident] = {**deepcopy(row), 'endState': retained + facts}
            corrections.append({'eventId': ident, 'reason': reason, 'evidence': source['sourceQuote']})
        elif reason == 'acquisition_or_presentation_state_missing' and row.get('recipient'):
            prop, actor, recipient = row['target'], row['actor'], row['recipient']
            if recipient == actor:
                continue
            if source.get('recipient') and recipient != source['recipient']:
                continue
            resolved[ident] = {**deepcopy(row),
                               'startState': [{'entity': prop, 'property': 'owner', 'value': None}],
                               'endState': [{'entity': prop, 'property': 'owner', 'value': actor},
                                            {'entity': prop, 'property': 'presentation', 'value': recipient}]}
            corrections.append({'eventId': ident, 'reason': reason, 'evidence': source['sourceQuote']})
    invalid_initial = []
    for row in resolved.values():
        if row['action'] != 'present' or row['eventId'] not in expected:
            continue
        prop = row['target']
        if any(isinstance(beat, dict) and type(beat.get('card')) is int and beat['card'] < row['sourceCard']
               and any(isinstance(action, dict) and prop in (action.get('subject'), action.get('target'))
                       for action in beat.get('actions') or ()) for beat in direction.get('beats') or ()):
            continue
        for link in direction.get('initialOwnership') or ():
            if link.get('prop') == prop and source_quote_match(link.get('evidence'), row['sourceQuote']):
                invalid_initial.append(link)
                corrections.append({'eventId': row['eventId'], 'reason': 'initial_ownership_conflicts_with_event_start',
                                    'evidence': link['evidence']})
                if not any(issue['eventId'] == row['eventId'] and
                           issue['reason'] == 'initial_ownership_conflicts_with_event_start' for issue in audit['issues']):
                    audit['issues'].append({'eventId': row['eventId'],
                                            'reason': 'initial_ownership_conflicts_with_event_start',
                                            'target': prop, 'initialOwner': link.get('owner'), 'startOwner': None})
    if invalid_initial:
        direction['initialOwnership'] = [link for link in direction['initialOwnership'] if link not in invalid_initial]
    audit['resolved'] = list(resolved.values())
    audit['corrections'] = corrections
    fixed = {(row['eventId'], row['reason']) for row in corrections}
    audit['remainingIssues'] = [row for row in audit['issues']
                                if not isinstance(row['eventId'], str) or (row['eventId'], row['reason']) not in fixed]
    bindings, problems = bind_events(audit['resolved'], direction_actions(direction), direction.get('initialOwnership') or ())
    audit['bindings'] = bindings
    audit['remainingIssues'] = [r for r in audit['remainingIssues']
                                if r['reason'] not in ('implementing_action_missing', 'preceding_state_conflict')] + problems
    audit['status'] = 'issues_found' if audit['remainingIssues'] else 'corrected' if corrections else audit['status']


def restore_event_continuity(direction, audit, source):
    """Project bound event goals into the existing per-beat verification contract."""
    from ..scene.scene_contract import action_channel
    from ..scene.scene_intent import non_owning_hand_action, source_quote_match
    from ..scene.scene_relations import source_has_coordinates
    from .posture_support import _valid_target

    cards = source_scene_sections(source) or [{'text': source}]
    beats = direction.get('beats') or []
    objects = {row['id']: row for row in direction.get('subjects', ())}
    events = {row['eventId']: row for row in audit.get('resolved', ())}
    blocked = {row['eventId'] for row in audit.get('remainingIssues', ())
               if row.get('reason') == 'preceding_state_conflict'}
    actions = [(index, action) for index, beat in enumerate(beats)
               for action in beat.get('actions') or () if isinstance(action, dict)]
    finishing = {}
    for ident, index in audit.get('bindings', {}).items():
        if ident in blocked or ident not in events or not 0 <= index < len(actions):
            continue
        event = events[ident]
        quote, card = event['sourceQuote'], event['sourceCard']
        if (not isinstance(quote, str) or type(card) is not int or not 0 <= card < len(cards)
                or quote not in source or not source_quote_match(quote, mask_dialogue(cards[card]['text']))):
            continue
        beat, bound_action = actions[index]
        event_actions = [(slot, action) for slot, action in actions
                         if beats[slot].get('card') == card and ident in (action.get('eventIds') or ())]
        last = max((slot for slot, _ in event_actions), default=beat)
        finishing.setdefault(last, []).append((event, bound_action, event_actions))

    custody = {}
    for link in direction.get('initialOwnership') or ():
        quote = link.get('evidence')
        owner, prop = link.get('owner'), link.get('prop')
        if (isinstance(quote, str) and quote.strip() and quote in cards[0]['text']
                and owner in objects and prop in objects and objects[prop]['kind'] == 'prop'
                and not non_owning_hand_action(quote)):
            custody[prop] = {'owner': owner, 'prop': prop, 'sourceQuote': quote}

    changes = []
    for slot, beat in enumerate(beats):
        continuity = beat.get('continuity') or {}
        if continuity.get('mode', 'continue') != 'continue':
            custody.clear()
        last_root = {}
        last_hold = {}
        for action in beat.get('actions') or ():
            if not isinstance(action, dict):
                continue
            subject, target = action.get('subject'), action.get('target')
            if isinstance(subject, str) and action_channel(action.get('action'), action.get('bodyPart')) in ('movement', 'posture'):
                last_root[subject] = action
            if action.get('action') == 'hold' and isinstance(target, str):
                last_hold[target] = action
                if action.get('ownership') in ('release', 'transfer'):
                    custody.pop(target, None)
        endpoints = []
        for event, bound, linked in finishing.get(slot, ()):
            actor, quote = event['actor'], event['sourceQuote']
            end = {(fact['entity'], fact['property'].strip().lower()): fact['value']
                   for fact in event['endState']}
            event_actions = [action for _, action in linked] or [bound]
            if not non_owning_hand_action(quote):
                for (prop, prop_field), owner in end.items():
                    if (prop_field != 'owner' or prop not in objects or objects[prop]['kind'] != 'prop'
                            or owner not in objects and owner is not None):
                        continue
                    holds = [action for action in event_actions if action.get('action') == 'hold'
                             and action.get('target') == prop]
                    if not holds or (prop in last_hold and last_hold[prop] is not holds[-1]):
                        continue
                    final_hold = holds[-1]
                    if owner is None:
                        if final_hold.get('ownership') == 'release':
                            custody.pop(prop, None)
                    elif final_hold.get('subject') == owner and final_hold.get('ownership') != 'release':
                        custody[prop] = {'owner': owner, 'prop': prop, 'sourceQuote': quote}
            if continuity.get('mode', 'continue') != 'continue' or last_root.get(actor) is not bound:
                continue
            position = bound.get('position')
            support = end.get((actor, 'support'))
            endpoint = {'subject': actor, 'position': None, 'target': None, 'offset': None, 'sourceQuote': quote}
            if (bound.get('action') in ('walk', 'run', 'move', 'fly')
                    and isinstance(position, list) and source_has_coordinates(quote, position, source)):
                endpoint['position'] = position[:]
            elif (bound.get('action') == 'sit' and support and support == bound.get('target')
                  and _valid_target(objects, actor, support, 'sit', False)
                  and _mentions_entity(quote, objects[support])):
                endpoint['target'] = support
            else:
                continue
            endpoints.append(endpoint)

        if not endpoints and not custody:
            continue
        if not isinstance(beat.get('continuity'), dict):
            beat['continuity'] = {}
        continuity = beat['continuity']
        continuity.setdefault('mode', 'continue')
        continuity.setdefault('sourceQuote', None)
        continuity.setdefault('outcome', beat.get('intent') or '')
        existing_ends = continuity.setdefault('endStates', [])
        existing_held = continuity.setdefault('heldAfter', [])
        for key, field, rows, existing in (
            ('endStates', 'subject', endpoints, existing_ends),
            ('heldAfter', 'prop', custody.values(), existing_held),
        ):
            occupied = {row.get(field) for row in existing if isinstance(row, dict)}
            for row in rows:
                if row[field] in occupied:
                    continue
                existing.append(row.copy())
                occupied.add(row[field])
                changes.append({'beat': slot, 'field': key, field: row[field], 'sourceQuote': row['sourceQuote']})
    return changes


def record_execution_states(job, plan, holds, runtime):
    """Use evaluated scene samples to link accepted state designs with execution."""
    from math import cos, radians, sin

    audit = job.get('eventStateDesign')
    if not audit:
        return
    tracks = sorted(plan.get('tracks') or (), key=lambda track: track.get('start', 0))
    bindings, problems = bind_events(audit.get('resolved', audit['accepted']),
                                     [(t.get('sourceCard'), t) for t in tracks], plan.get('initialOwnership') or ())
    audit['finalTrackBindings'] = {'bindings': bindings, 'issues': problems}
    object_map = {row['id']: row for row in plan['subjects']}
    samples = [(row['time'], {s['id']: s for s in row['subjects']})
               for row in runtime.get('screenComposition', {}).get('samples', ())]
    accepted = {row['eventId']: row for row in audit['accepted']}
    links = []
    for expected in audit['expected']:
        ident = expected['eventId']
        authored = accepted.get(ident)
        card = expected['sourceCard']
        if expected['action'] == 'present':
            proxy = next((row for row in holds if row.get('purpose') == 'portable_presentation'
                          and row.get('eventId') == ident
                          and (not expected.get('actor') or row.get('owner') == expected['actor'])
                          and (not expected.get('recipient') or row.get('viewer') == expected['recipient'])
                          and row['sourceCard'] == card and row['prop'] == expected['target']), None)
            if not proxy:
                links.append({'eventId': ident, 'execution': 'missing', 'measurement': 'unverified'})
                continue
            owner, prop = proxy['owner'], proxy['prop']
            relevant = [(time, values) for time, values in samples if proxy['opening'] <= time < proxy['end']
                        and owner in values and prop in values]
            before = [time for time, values in relevant if time < proxy['time']
                      and owner not in values[prop].get('ownership', ())]
            after = [(time, values) for time, values in relevant if time >= proxy['time']
                     and owner in values[prop].get('ownership', ())]
            extended = []
            for time, values in after:
                actor_xyz, prop_xyz = values[owner]['worldPosition'], values[prop]['worldPosition']
                viewer = values.get(proxy.get('viewer'))
                if viewer:
                    direction = [a-b for a,b in zip(viewer['worldPosition'][:2], actor_xyz[:2])]
                else:
                    yaw = radians(values[owner]['worldYaw'])
                    direction = [-sin(yaw), cos(yaw)]
                length = sum(v*v for v in direction) ** .5
                if length and sum((b-a)*d for a,b,d in zip(actor_xyz, prop_xyz, direction))/length > .3:
                    extended.append(time)
            links.append({'eventId': ident, 'execution': 'represented', 'proxy': proxy['purpose'],
                          'designBinding': proxy.get('eventId') == ident,
                          'authoredBinding': bool(authored and proxy.get('eventId') == ident), 'acquireAt': proxy['time'],
                          'measurement': 'verified' if before and extended else 'unverified',
                          'unownedSamples': before, 'ownedSamples': [time for time, _ in after],
                          'extendedSamples': extended})
        elif expected.get('floorBackrest'):
            actor, target = expected['actor'], expected['target']
            track = next((row for row in plan['tracks'] if row.get('sourceCard') == card
                          and row['action'] == 'sit' and row['subject'] == actor
                          and row.get('interactionTarget') == target and not row.get('target')), None)
            confirmed = []
            if track:
                for time, objects in samples:
                    state = objects.get(actor, {})
                    if not (track['start'] < time < track['end'] and state.get('postureContact')
                            and state.get('state', {}).get('action') == 'sit'):
                        continue
                    wall = object_map[target]['position']
                    yaw = radians(state['worldYaw'])
                    x, y = state['worldPosition'][:2]
                    if abs(state['postureContact'][2] - state['worldPosition'][2]) < .05 \
                            and (wall[0]-x) * -sin(yaw) + (wall[1]-y) * cos(yaw) < 0:
                        confirmed.append(time)
            links.append({'eventId': ident, 'execution': 'represented' if track else 'missing',
                          'designBinding': bool(track and any(row['eventId'] == ident for row in audit.get('resolved', ()))),
                          'authoredBinding': bool(authored and track),
                          'measurement': 'verified' if confirmed else 'unverified', 'floorBackrestSamples': confirmed})
    audit['execution'] = links


def reconcile_measured_possession(coverage, audit, holds):
    """Recognize measured ownership at the end of a presentation's source card."""
    verified = {row['eventId'] for row in audit.get('execution', ())
                for hold in holds if hold.get('eventId') == row['eventId']
                and row['measurement'] == 'verified'
                and max(row.get('ownedSamples') or [-1]) >= hold['end'] - .1}
    bindings = {(hold['sourceCard'], hold['owner'], hold['prop']): hold['eventId']
                for hold in holds if hold.get('eventId') in verified}
    issues = coverage.get('issues', ())
    remaining, resolved = [], []
    for row in issues:
        ident = bindings.get((row.get('sourceCard'), row.get('subject'), row.get('target')))
        if ident and row.get('kind') == 'source_possession_missing':
            resolved.append({**row, 'eventId': ident, 'evidence': 'measured_end_ownership'})
        else:
            remaining.append(row)
    if resolved:
        coverage.update(issues=remaining, status='issues_found' if remaining else 'no_gaps_detected',
                        measuredResolutions=resolved)

def apply_measured_oral_custody(plan, runtime, validation, source):
    """Keep scene-end custody aligned with the sampled owner of an oral grip."""
    from math import ceil
    from ..scene.scene_execution_links import _is_clause_subject

    reports = (validation.get('contacts') or {}).get('checks', ())
    verified = {(row['subject'], row['target']): row['contactAt']
                for row in reports if row.get('kind') == 'oral_pickup'
                and row.get('status') == 'observed' and row.get('contactAt') is not None}
    if not verified:
        return []
    cues = [row for row in plan.get('executionLinks', {}).get('requirements', ())
            if row['kind'] == 'oral_pickup' and (row['subject'],row['target']) in verified]
    subjects = {row['id']: row for row in plan['subjects']}
    samples = (runtime.get('screenComposition') or {}).get('samples', ())
    by_frame = {row['frame']:row for row in samples}
    changes = []
    for index, shot in enumerate(plan['scenes']):
        # Use the last rendered frame inside this interval, not the first
        # frame of the next shot, even for non-frame-aligned boundaries.
        endpoint = ceil(shot['end'] * 24 - 1e-9)
        sample = by_frame.get(endpoint)
        if sample is None or sample['time'] < shot['start']:
            continue
        observed = {item['id']: item.get('ownership') for item in sample['subjects']}
        for cue in cues:
            owner, prop = cue['subject'], cue['target']
            acquired = verified[(owner, prop)]
            if not acquired <= sample['time'] < cue['end'] or observed.get(prop) != [owner]:
                continue
            goals = shot.setdefault('continuity', {}).setdefault('heldAfter', [])
            former = [goal for goal in goals if goal['prop'] == prop]
            authored_conflict = any(goal['owner'] != owner and goal.get('sourceQuote')
                                    and goal['sourceQuote'] in source and goal['owner'] in subjects
                                    and _is_clause_subject(goal['sourceQuote'], subjects[goal['owner']])
                                    for goal in former)
            changes.append({'shot':index,'sourceCard':shot.get('sourceCard'),'time':sample['time'],
                            'owner':owner,'prop':prop,'evidence':'measured_muzzle_contact',
                            'contactAt':acquired,'authoredConflict':authored_conflict,'previous':former})
            if authored_conflict:
                continue
            quote = next((goal['sourceQuote'] for goal in former if goal.get('sourceQuote')
                          and goal['sourceQuote'] in source and _is_clause_subject(goal['sourceQuote'], subjects[owner])), '')
            shot['continuity']['heldAfter'] = [goal for goal in goals if goal['prop'] != prop]
            shot['continuity']['heldAfter'].append({'owner':owner,'prop':prop,'sourceQuote':quote})
    return changes
