"""Check represented, source-backed actions without rewriting the authored design."""
import re

from ..resources.scene_props import scene_prop_key
from ..scenario.sections import mask_dialogue
from ..scene.scene_contract import ACTIONS
from ..scene.scene_execution_links import _mentions_entity
from ..scene.scene_intent import source_quote_match, source_scene_sections

_OPERATIONS = {
    'eat': (r'베어\s*물|(?:을|를)\s*먹(?:는다|으며|고|기)|\b(?:bite|eat)\w*\b', ('food', 'fork', 'spoon')),
    'drink': (r'마(?:신다|시며|시고|시기)|\b(?:drink|sip)\w*\b', ('cup', 'drink', 'bottle')),
    'turn_page': (r'(?:책장|페이지|쪽)(?:을|를)?\s*(?:한\s*장\s*)?넘|\b(?:turn|flip)\w*\s+(?:a\s+|the\s+)?page', ('book', 'document')),
    'handover': (r'건네|건넨|전달(?:하|한|해)|내밀[^.!?]{0,40}받아\s*(?:들|든|받)|\bhand\w*\s+over\b', ()),
}
_RULES = {action: (re.compile(pattern, re.I), kinds) for action, (pattern, kinds) in _OPERATIONS.items()}


def _card_actions(design):
    groups = design.get('beatsByCard')
    if not isinstance(groups, dict):
        return
    for event in design.get('eventStates') or ():
        if not isinstance(event, dict) or type(event.get('sourceCard')) is not int:
            continue
        card = event['sourceCard']
        beats = groups.get(f'card_{card}')
        if not isinstance(beats, list):
            continue
        actions = [step for step in (event.get('actions') or ())
                   if isinstance(step, dict) and type(step.get('beatIndex')) is int
                   and 0 <= step['beatIndex'] < len(beats)]
        yield card, event, actions


def _declared_action(step):
    verb = step.get('action')
    if verb == 'hold' and step.get('ownership') == 'transfer':
        return 'handover'
    return verb


def _quote_covers_operation(text, quote, start, end):
    if not isinstance(quote, str) or not quote.strip():
        return False
    literal = r'\s+'.join(re.escape(word) for word in quote.split())
    return any(match.start() <= start and match.end() >= end
               for match in re.finditer(literal, text))


def executable_semantic_issues(source, design):
    """Identify a missing executable step even when the summary or beat says it exists."""
    if not isinstance(design.get('beatsByCard'), dict):
        return []
    objects = [row for row in (design.get('subjects') or ())
               if isinstance(row, dict) and isinstance(row.get('id'), str)]
    by_id = {row['id']: row for row in objects}
    actors = [row for row in objects if row.get('kind') == 'human']
    named_actors = [row for row in actors if isinstance(row.get('label'), str)]
    grouped = {}
    issues = []
    for card, event, actions in _card_actions(design):
        summary = event.get('action')
        raw_actions = [step for step in event.get('actions') or () if isinstance(step, dict)]
        simple = len(raw_actions) == 1 and isinstance(summary, str) and summary in ACTIONS
        scoped = isinstance(summary, str) and summary in _RULES
        if (simple or scoped) and not any(step.get('action') == summary or _declared_action(step) == summary
                                          for step in raw_actions):
            issues.append({'category': 'actions', 'kind': 'summary_action_not_executable',
                           'action': summary, 'sourceCard': card, 'eventId': event.get('eventId'),
                           'sourceQuote': event.get('sourceQuote')})
        grouped.setdefault(card, []).extend((event, step) for step in actions)
    cards = source_scene_sections(source) or [{'text': source}]
    for index, card in enumerate(cards):
        text = re.split(r'(?im)^\s*(?:씬|장면)\s*연출\s*[:：]', mask_dialogue(card['text']), maxsplit=1)[0]
        for span in re.finditer(r'[^.!?。;\r\n]+', text):
            clause = span[0].strip()
            if re.search(r'않|금지|시늉|하는\s*척|\b(?:not|never|pretends?)\b', clause, re.I):
                continue
            for verb, (pattern, kinds) in _RULES.items():
                operation = pattern.search(clause)
                if not operation:
                    continue
                offset = span.start() + span[0].find(clause)
                start, end = offset + operation.start(), offset + operation.end()
                # Only use literal, identified subjects/objects as hard references.
                found_actors = {row['id'] for row in named_actors if _mentions_entity(clause, row)}
                if not found_actors and len(actors) == 1:
                    found_actors = {actors[0]['id']}
                # A named donor and recipient in a handover clause are both present.
                named_targets = {row['id'] for row in objects if row.get('kind') == 'prop'
                                 and isinstance(row.get('label'), str) and _mentions_entity(clause, row)
                                 and (not kinds or scene_prop_key(row) in kinds)}
                possible = []
                for event, step in grouped.get(index, ()):
                    if _declared_action(step) != verb:
                        continue
                    actor = step.get('subject') or event.get('actor')
                    target = step.get('target')
                    if (not isinstance(actor, str) or by_id.get(actor, {}).get('kind') != 'human'
                            or found_actors and actor not in found_actors
                            or not isinstance(target, str) or by_id.get(target, {}).get('kind') != 'prop'
                            or named_targets and target not in named_targets):
                        continue
                    if verb == 'handover' and step.get('action') == 'handover':
                        receiver = step.get('recipient')
                        if (not isinstance(receiver, str) or receiver == actor
                                or by_id.get(receiver, {}).get('kind') != 'human'):
                            continue
                    possible.append((event, step))
                # Operation target type is evaluated independently by the normal raw audit.
                # Keep an explicit matching clause distinct when the same action is requested twice.
                matching_evidence = [
                    item for item in possible if isinstance(item[0].get('sourceQuote'), str)
                    and (source_quote_match(item[0]['sourceQuote'].strip(' .!?。;\r\n'), clause)
                         or source_quote_match(clause, item[0]['sourceQuote'])
                         or _quote_covers_operation(text, item[0]['sourceQuote'], start, end))
                ]
                if not matching_evidence:
                    issues.append({'category': 'actions', 'kind': 'source_action_missing_in_array',
                                   'action': verb, 'sourceCard': index, 'sourceQuote': clause.strip()})
                    continue
                if verb in ('eat', 'drink'):
                    prefix = text[:start]
                    explicit_pickup = re.search(r'꺼내|꺼낸|집어\s*들|\bpick\w*\s+up\b', prefix, re.I)
                    if explicit_pickup:
                        ordered = any((step.get('subject') or event.get('actor')) ==
                                      (pickup.get('subject') or owner.get('actor'))
                                      and pickup.get('target') == step.get('target')
                                      and pickup['beatIndex'] < step['beatIndex']
                                      for event, step in matching_evidence for owner, pickup in grouped.get(index, ())
                                      if pickup.get('action') == 'acquire' or
                                      pickup.get('action') == 'hold' and pickup.get('ownership') in (None, 'keep'))
                        if not ordered:
                            issues.append({'category': 'sequence', 'kind': 'source_pickup_before_use_missing',
                                           'action': verb, 'sourceCard': index, 'sourceQuote': clause.strip()})
    return issues
