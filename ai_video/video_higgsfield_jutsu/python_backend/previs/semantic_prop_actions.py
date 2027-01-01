"""Compile three authored custody transitions into the existing scene contract."""
from collections import Counter
import re

_CLOSE_BOOK = re.compile(r'(?:책|책자|공책|노트|앨범)(?:을|를)\s*덮|\bclos\w*\s+(?:the\s+)?(?:book|notebook|album)\b', re.I)
_PLACE_PROP = re.compile(r'내려\s*놓|올려\s*놓|\b(?:put\w*|set\w*|plac\w*)\s+.{0,36}\b(?:down|on|onto)\b', re.I)


_LIMB_LOWERING = re.compile(r'(?:손|팔)(?:을|를)\s*(?:(?:잠시|천천히|가볍게)\s*)?(?:내리|내린|내려\s*놓|낮추|낮춘)', re.I)


def lowers_hand_without_placement(quote):
    if not isinstance(quote, str):
        return False
    match = _LIMB_LOWERING.search(quote)
    # A subsequent explicit placement is a distinct part of a compound event.
    return bool(match and not _PLACE_PROP.search(quote[match.end():])
                and not _PLACE_PROP.search(quote[:match.start()]))

from ..resources.scene_interaction import _OPERATION_KINDS
from ..resources.scene_props import scene_prop_key, scene_support_is_planar
from ..scene.scene_intent import source_quote_match, source_scene_sections

VERBS = ('acquire', 'handover', 'put_down')
HANDS = ('right', 'left')
INSTRUCTIONS = """
All executable actions share one location: eventStates[].actions[]. Use action and beatIndex inside
each entry, including acquire, handover, and put_down. Keep sourceCard and sourceQuote on the event.
Use at most one custody action per event. Ordinary actions in that event still use their own declared beats.
The event actor is the person performing it, as for ordinary B
actions; omit action.subject when it is the same person. Set target to the handled prop ID.
An item already held at the start belongs in initialOwnership. Do not add an acquisition to a walking
event. A cup must be acquired in a declared beat before the separate drinking beat.
For acquire provide hand (the specified side, or null). For handover use the giver as actor and
set recipient to the receiver ID. For put_down set support to the receiving surface ID.
Use endState: [] on a custody event. The giver releasing the prop is part of handover.
Example actions in separate events on one card with two declared beats:
"actions":[{"action":"acquire","subject":"person_1","target":"prop_1","hand":null,"beatIndex":0}]
"actions":[{"action":"handover","subject":"person_1","target":"prop_1","recipient":"person_2","beatIndex":1}]
Closing a book uses close_book with the book as target. Use put_down only when the source says
the actor places a held object on a surface. Keep the pickup before use and the closing before
the subsequent gaze on distinct declared beats when the source specifies that order.
Record unsupported mechanisms as requirements with their exact evidence.
"""


def add_event_fields(schema):
    actions = schema['properties']['eventStates']['items']['properties']['actions']
    fields = actions['items']['properties']
    fields['action']['enum'] = [*fields['action']['enum'], *VERBS]
    fields['recipient'] = {'type': 'string', 'description': 'Registered receiving person for handover.'}
    fields['support'] = {'type': 'string', 'description': 'Registered receiving surface for put_down.'}


def custody_step(row):
    """Find the single authored custody entry and reject mixed or conflicting declarations."""
    steps = row.get('actions')
    props = [step for step in steps if isinstance(step, dict) and step.get('action') in VERBS] if isinstance(steps, list) else []
    parent = row.get('action')
    if not props and parent not in VERBS:
        return None, None
    if len(props) != 1 or parent in VERBS and parent != props[0]['action']:
        return None, 'invalid_custody_action_array'
    step = props[0]
    step = {**step, 'subject': step.get('subject', row.get('actor'))}
    if (row.get('beatIndex') is not None or row.get('startState') or row.get('endState')):
        return None, 'conflicting_manual_transition'
    for parent_key, step_key in (('actor', 'subject'), ('target', 'target'), ('recipient', 'recipient')):
        if row.get(parent_key) is not None and row[parent_key] != step.get(step_key):
            return None, 'conflicting_custody_reference'
    return step, None


def _custody(actions, owners):
    """Track preceding authored ownership without filling gaps or fixing conflicting legacy actions."""
    for action in actions:
        prop, actor = action.get('target'), action.get('subject')
        if not isinstance(prop, str) or not isinstance(actor, str):
            continue
        ownership = action.get('ownership')
        current = owners.get(prop)
        if ownership == 'release' and current and current[0] == actor:
            owners.pop(prop)
        elif action['action'] == 'hold' and ownership == 'transfer' and current:
            owners[prop] = (actor, action.get('hand') or 'right')
        elif action['action'] == 'hold' and ownership in (None, 'keep') and not current:
            owners[prop] = (actor, action.get('hand') or 'right')


def compile_prop_events(direction, source):
    """Mutate only recognized high-level event rows and report uncompiled proposals."""
    events = direction.get('eventStates') or []
    objects = {row['id']: row for row in direction.get('subjects', []) if isinstance(row.get('id'), str)}
    beats = Counter(row.get('card', 0) for row in direction.get('beats', ()))
    cards = source_scene_sections(source) or [{'text': source}]
    owners = {}
    for item in direction.get('initialOwnership') or ():
        prop, actor = item.get('prop'), item.get('owner')
        hand = item.get('hand')
        if isinstance(prop, str) and isinstance(actor, str) and hand in HANDS:
            if prop in owners:
                owners[prop] = (None, None)
            else:
                owners[prop] = (actor, hand)
    ids = Counter(row.get('eventId') for row in events if isinstance(row, dict) and isinstance(row.get('eventId'), str))
    timeline = {}
    authored_positions = {}
    authored_steps = {}
    issues = []

    def report(row, reason, **detail):
        context = {key: row.get(key) for key in ('eventId', 'sourceCard', 'action', 'actor', 'target',
                                                 'recipient', 'hand', 'support', 'beatIndex', 'sourceQuote')}
        authored = authored_steps.get(id(row))
        if authored is not None:
            context.update(actor=authored.get('subject'))
            context.update({key: authored.get(key) for key in ('action', 'target', 'recipient', 'hand', 'support', 'beatIndex')})
        issues.append({**context, 'reason': reason, **detail})

    for row in events:
        if not isinstance(row, dict):
            continue
        authored, malformed = custody_step(row)
        if malformed or authored is not None:
            if authored is not None:
                authored_steps[id(row)] = authored
                authored_positions[id(row)] = next(i for i, step in enumerate(row['actions'])
                                                    if isinstance(step, dict) and step.get('action') in VERBS)
            row['actions'] = [step for step in row.get('actions') or ()
                              if isinstance(step, dict) and step.get('action') not in VERBS]
            if malformed:
                report(row, malformed)
        if authored is not None:
            card, ident = row.get('sourceCard'), row.get('eventId')
            slot = authored.get('beatIndex')
            if not isinstance(ident, str) or not ident or ids[ident] != 1:
                report(row, 'invalid_or_duplicate_event_id', beatIndex=slot)
            elif type(card) is not int or not 0 <= card < len(cards) or type(slot) is not int or not 0 <= slot < beats[card]:
                report(row, 'invalid_local_beat', beatIndex=slot)
            elif not isinstance(row.get('sourceQuote'), str) or not source_quote_match(row['sourceQuote'], cards[card]['text']):
                report(row, 'invalid_source_evidence', beatIndex=slot)
            else:
                timeline.setdefault((card, slot), []).append((row, authored))
        if row.get('action') in ('open_lid', 'close_lid'):
            report(row, 'unsupported_object_mechanism')
            row['actions'] = []
        else:
            for step in row.get('actions') or ():
                if not isinstance(step, dict) or not isinstance(step.get('action'), str):
                    continue
                card, slot = row.get('sourceCard'), step.get('beatIndex')
                if type(card) is int and type(slot) is int and 0 <= slot < beats[card]:
                    step = {**step, 'subject': step.get('subject') or row.get('actor')}
                    target = step.get('target')
                    obj = objects.get(target) if isinstance(target, str) else None
                    key = scene_prop_key(obj.get('label', '')) if obj else None
                    fixtures = ('open_door', 'close_door', 'open_drawer', 'close_drawer', 'open_slide', 'close_slide')
                    if obj and step['action'] in fixtures and key not in _OPERATION_KINDS[step['action']]:
                        report(row, 'unsupported_object_mechanism', executionAction=step['action'])
                        row['actions'] = [action for action in row['actions']
                                          if not (action.get('action') == step['action'] and action.get('target') == step.get('target'))]
                        continue
                    timeline.setdefault((card, slot), []).append((row, step))

    def kind(ident):
        return objects.get(ident, {}).get('kind') if isinstance(ident, str) else None

    for (_, slot), entries in sorted(timeline.items()):
        targets = Counter(step['target'] for _, step in entries if isinstance(step.get('target'), str))
        pending = []
        for row, step in entries:
            if step['action'] not in VERBS:
                pending.append(step)
                continue
            verb, actor, prop = (step.get(key) for key in ('action', 'subject', 'target'))
            recipient, support = step.get('recipient'), step.get('support')
            if kind(actor) != 'human' or kind(prop) != 'prop':
                report(row, 'invalid_actor_or_prop')
                continue
            if targets[prop] != 1:
                report(row, 'ambiguous_order_in_beat')
                continue
            if verb == 'put_down' and lowers_hand_without_placement(row['sourceQuote']):
                report(row, 'hand_lowering_is_not_placement')
                continue
            if verb == 'put_down' and _CLOSE_BOOK.search(row['sourceQuote']) and not _PLACE_PROP.search(row['sourceQuote']):
                report(row, 'book_close_is_not_placement')
                continue
            current = owners.get(prop)
            if verb == 'acquire':
                stated = {side for side, pattern in (
                    ('left', r'왼(?:쪽\s*)?손|\bleft\s+hand\b'),
                    ('right', r'오른(?:쪽\s*)?손|\bright\s+hand\b'),
                ) if re.search(pattern, row['sourceQuote'], re.I)}
                if len(stated) > 1 or stated and step.get('hand') not in stated:
                    report(row, 'authored_hand_mismatch')
                    continue
                if current or 'hand' not in step or step['hand'] not in (*HANDS, None):
                    report(row, 'invalid_acquisition_hand_or_owner')
                    continue
                performer, ownership = actor, 'keep'
            elif verb == 'handover':
                if not current or current[0] != actor or kind(recipient) != 'human' or recipient == actor:
                    report(row, 'invalid_donor_or_recipient')
                    continue
                performer, ownership = recipient, 'transfer'
            else:
                if not current or current[0] != actor or kind(support) != 'prop' or support == prop:
                    report(row, 'invalid_holder_or_support')
                    continue
                surface = objects[support]
                if not scene_support_is_planar({**surface, 'shape': surface.get('shape', 'box')}):
                    report(row, 'nonplanar_release_support')
                    continue
                performer, ownership = actor, 'release'
            occupied = {side for owner, side in owners.values() if owner == performer}
            occupied.update(action['hand'] for action in pending
                            if action.get('subject') == performer and action.get('hand') in HANDS)
            explicit = step.get('hand') if verb == 'acquire' else None
            hand = current[1] if ownership == 'release' else explicit or next(
                (side for side in HANDS if side not in occupied), None)
            if hand not in HANDS or ownership != 'release' and hand in occupied:
                report(row, 'hand_unavailable')
                continue
            step = {'subject': performer, 'action': 'hold', 'target': prop, 'hand': hand,
                    'ownership': ownership, 'beatIndex': slot}
            if ownership == 'release':
                step['releaseTarget'] = support
            row.update(action=verb, actor=actor, target=prop)
            row['actions'].insert(authored_positions[id(row)], step)
            if verb == 'handover':
                row['recipient'] = recipient
            row['startState'] = [{'entity': prop, 'property': 'owner', 'value': current[0] if current else None}]
            row['endState'] = [{'entity': prop, 'property': 'owner', 'value': None if ownership == 'release' else performer}]
            if ownership == 'release':
                row['endState'].append({'entity': prop, 'property': 'support', 'value': support})
            pending.append(step)
        _custody(pending, owners)
    return issues
