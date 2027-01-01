"""Read-only scores for a saved model response and optional execution evidence."""
import json
import re
from collections import Counter

from .event_trace import design_source_events, execution_revision
from .semantic_prop_actions import _CLOSE_BOOK, _PLACE_PROP, lowers_hand_without_placement
from ..resources.scene_interaction import _OPERATION_KINDS
from ..resources.scene_props import scene_prop_key
from ..scenario.sections import mask_dialogue
from ..scene.scene_execution_links import _mentions_entity
from ..scene.scene_intent import source_scene_sections

_GAZE = ('look', 'look_forward', 'look_around', 'look_at')
_HEAD_TURN = ('turn_head', 'turn')
_CUSTODY = ('acquire', 'handover', 'put_down')
_CUSTODY_TRACKS = {'acquire': 'keep', 'handover': 'transfer', 'put_down': 'release'}
_RULES = (
    ('read_book', r'(?:책|책자|공책|문서)(?:을|를)\s*읽|\bread\w*\s+(?:the\s+)?(?:book|document)\b', ('read_book',), ('book', 'document')),
    ('turn_page', r'(?:책장|페이지|쪽)(?:을|를)?\s*(?:한\s*장\s*)?넘|\b(?:flip|turn)\w*\s+(?:a\s+|the\s+)?page', ('turn_page', 'flip_page'), ('book', 'document')),
    ('touch_head', r'머리카락(?:을|를)?\s*귀\s*뒤(?:로|에)\s*넘|\btuck\w*\s+.{0,24}hair\s+behind', ('touch_head', 'brush_hair', 'tuck_hair'), ()),
    ('acquire', r'(?:집어\s*(?:들|올)|(?:집는다|집고|집은))|\bpick\w*\s+up\b|\bpick\w*\s+.{0,24}\s+up\b', ('acquire',), ('cup', 'drink', 'bottle', 'book', 'document', 'toolbox')),
    ('eat', r'베어\s*물|(?:을|를)\s*먹(?:는다|으며|고|기)|\b(?:bite|eat)\w*\b', ('eat',), ()),
    ('drink', r'(?:한\s*모금\s*)?마(?:신다|시고|시며|시기)|\b(?:sip|drink)\w*\b', ('drink',), ('cup', 'drink', 'bottle')),
    ('close_book', r'(?:책|책자|공책|노트|앨범)(?:을|를)\s*덮|\bclos\w*\s+(?:the\s+)?(?:book|notebook|album)', ('close_book',), ('book', 'document')),
    ('lean', r'(?:의자|소파|벽|등받이)(?:에|에다)\s*기대|\blean\w*\s+(?:back\s+)?(?:on|against)', ('lean',), ('chair', 'sofa', 'wall', 'bench')),
    ('stand_up', r'일어서|일어선|기립\s*(?:하|한)|\bstands? up\b', ('stand_up',), ()),
    ('handover', r'건네|건넨|\bhands?\s+.{0,36}\s+to\b', ('handover',), ('book', 'document', 'cup', 'toolbox')),
    ('put_down', r'내려\s*놓|올려\s*놓|\b(?:put|set|plac)\w*\s+.{0,30}\s+(?:down|on|onto)\b', ('put_down',), ('book', 'document', 'cup', 'toolbox')),
)
_RULES = tuple((name, re.compile(pattern, re.I), verbs, kinds) for name, pattern, verbs, kinds in _RULES)


def _snapshot(model_input, response):
    parts = model_input.get('input') or []
    text = next((part['content'] for part in parts if isinstance(part, dict) and isinstance(part.get('content'), str)), '')
    if not text:
        text = next((item.get('text', '') for part in parts for item in
                     (part['content'] if isinstance(part, dict) and isinstance(part.get('content'), list) else ())
                     if isinstance(item, dict) and item.get('type') == 'input_text'), '')
    try:
        payload = json.loads(text)
        raw = json.loads(response.get('output_text') or '')
    except (TypeError, ValueError):
        return None, None
    return payload, raw


def _ids(rows):
    return {row['id']: row for row in rows if isinstance(row, dict) and isinstance(row.get('id'), str)}


def _events(source, registry):
    base = design_source_events({}, source, {'subjects': registry})
    cards = source_scene_sections(source) or [{'text': source}]
    humans = [o for o in registry if o.get('kind') == 'human']
    props = [o for o in registry if o.get('kind') == 'prop']
    for event in base:
        if event['action'] == 'look':
            event['acceptableActions'] = _GAZE
        elif event['action'] == 'turn_head':
            event['acceptableActions'] = _HEAD_TURN
    # Broad gaze and the grounded gaze with the same evidence describe one request.
    events = []
    for event in base:
        if event['action'] == 'look' and not event.get('target') and any(
                other['action'] == 'look' and other.get('target') and other['sourceCard'] == event['sourceCard']
                and other['subject'] == event['subject'] and event['sourceQuote'].strip() in other['sourceQuote']
                for other in base):
            continue
        events.append(dict(event))
    previous_sits = set()
    for card, section in enumerate(cards):
        text = mask_dialogue(section['text'])
        directive_start = re.search(r'(?m)^\s*(?:씬|장면)\s*연출\s*[:：]', text)
        prose = text[:directive_start.start()] if directive_start else text
        for row in (e for e in events if e['sourceCard'] == card and e['action'] == 'sit'):
            directive = bool(re.search(r'행동\s*[:：]\s*'+re.escape(row['sourceQuote'].strip()), text))
            fresh = re.search(r'다시\s*앉|(?:일어|걸어|들어|다가)[^.!?]{0,60}앉|\bsit\w* down again\b', prose, re.I)
            if directive and row['subject'] in previous_sits and not fresh and not re.search(r'앉', prose):
                row.update(action='seated_hold', acceptableActions=('sit',))
        if re.search(r'일어서|일어선|기립|\bstands? up\b', prose, re.I) or any(
                e['sourceCard'] == card and e['action'] in ('walk', 'run', 'move', 'enter', 'exit', 'stand_up')
                for e in events):
            previous_sits.clear()
        previous_sits.update(e['subject'] for e in events if e['sourceCard'] == card and e['action'] == 'sit')

        for clause in re.finditer(r'[^.!?。;\r\n]+', prose):
            quote = clause[0].strip()
            if re.search(r'않|금지|하지\s*말|\b(?:not|never)\b', quote, re.I):
                continue
            names = [o for o in humans if _mentions_entity(quote, o)]
            candidates = names or humans
            if len(candidates) != 1 and not names:
                continue
            for kind, pattern, verbs, kinds in _RULES:
                if kind == 'put_down' and lowers_hand_without_placement(quote):
                    continue
                for match in pattern.finditer(quote):
                    actors = [o for o in candidates if _mentions_entity(quote[:match.start()], o)] or candidates
                    if len(actors) != 1:
                        continue
                    named = [o['id'] for o in props if scene_prop_key(o) in kinds and _mentions_entity(quote, o)]
                    eligible = [o['id'] for o in props if scene_prop_key(o) in kinds]
                    targets = named or eligible
                    target = targets[0] if len(targets) == 1 else None
                    token = f'inspector_{card}_{clause.start()+match.start()}_{kind}'
                    if any(e['sourceCard'] == card and e['subject'] == actors[0]['id'] and e['action'] == kind
                           and e.get('target') in (None, target)
                           and (e['sourceQuote'].strip() in match[0] or match[0] in e['sourceQuote'])
                           for e in events):
                        continue
                    row = {'eventId': token, 'sourceCard': card, 'sourceQuote': quote,
                           'subject': actors[0]['id'], 'action': kind, 'acceptableActions': verbs}
                    if target:
                        row['target'] = target
                    elif kinds:
                        row['targetUnresolved'] = True
                    events.append(row)
    for event in events:
        if event['action'] == 'look' and re.search(r'계속|시선(?:을|이)?\s*유지|\bhold\w*\s+(?:the|their) gaze\b',
                                                  event['sourceQuote'], re.I):
            event.update(action='look_hold', acceptableActions=('look', 'look_forward', 'look_at'))
    return sorted(events, key=lambda e: e['sourceCard'])


def _references(raw):
    objects = _ids(raw.get('subjects') or [])
    counts = Counter(o['id'] for o in (raw.get('subjects') or ()) if isinstance(o, dict) and isinstance(o.get('id'), str))
    spatial = raw.get('spatialDesign')
    areas = _ids(spatial.get('areas') or ()) if isinstance(spatial, dict) else {}
    groups = raw.get('beatsByCard')
    if not isinstance(groups, dict):
        groups = {}
    rows = []
    for event in raw.get('eventStates') or ():
        if not isinstance(event, dict):
            continue
        card = event.get('sourceCard')
        slots = groups.get(f'card_{card}') if type(card) is int else None
        count = len(slots) if isinstance(slots, list) else 0
        actions = event.get('actions')
        for a in actions if isinstance(actions, list) and actions else [{}]:
            if not isinstance(a, dict):
                a = {}
            actor = a.get('subject', event.get('actor'))
            target, slot, verb = (a.get(k) for k in ('target', 'beatIndex', 'action'))
            participants = [actor, *(a[k] for k in ('target', 'recipient', 'support', 'interactionTarget', 'releaseTarget') if a.get(k) is not None)]
            valid_ids = all(isinstance(ref, str) and (counts[ref] == 1 or ref in areas or ref == 'camera')
                            for ref in participants)
            obj = objects.get(target) if isinstance(target, str) else None
            kinds = _OPERATION_KINDS.get(verb) if isinstance(verb, str) else None
            valid_target = not kinds or bool(obj and scene_prop_key(obj) in kinds)
            if verb in _CUSTODY:
                valid_target = bool(obj and obj.get('kind') == 'prop')
                if verb == 'acquire':
                    valid_target &= 'hand' in a and a['hand'] in ('left', 'right', None)
                if verb in ('handover', 'put_down'):
                    field, kind = ('recipient', 'human') if verb == 'handover' else ('support', 'prop')
                    ref = a.get(field)
                    valid_target &= isinstance(ref, str) and objects.get(ref, {}).get('kind') == kind and ref not in (actor, target)
            quote = event.get('sourceQuote')
            contradiction = (verb == 'put_down' and isinstance(quote, str)
                             and _CLOSE_BOOK.search(quote) is not None and not _PLACE_PROP.search(quote))
            conflict = 'book_close_is_not_placement' if contradiction else None
            if verb == 'put_down' and lowers_hand_without_placement(quote):
                conflict = 'hand_lowering_is_not_placement'
            rows.append({**a, 'subject': actor, 'sourceCard': card, 'eventId': event.get('eventId'),
                         'sourceConflict': conflict,
                         'referencesValid': (type(slot) is int and 0 <= slot < count and valid_ids and
                                             isinstance(actor, str) and actor in objects and valid_target)})
    return rows


def _matches(event, row):
    verb, kind = row.get('action'), event['action']
    equivalent = verb in event['acceptableActions']
    if kind in _CUSTODY and verb == 'hold':
        equivalent = (row.get('ownership') or 'keep') == _CUSTODY_TRACKS[kind]
    if kind == 'turn_head':
        equivalent &= verb == 'turn_head' or row.get('bodyPart') == 'head'
    return (equivalent and row.get('subject') == event['subject'] and not event.get('targetUnresolved')
            and (not event.get('target') or row.get('target') == event['target']))


def _match_events(events, rows, subjects=()):
    output, used = {}, set()
    seated_at_start = {obj['id'] for obj in subjects if isinstance(obj, dict) and isinstance(obj.get('id'), str)
                       and isinstance(obj.get('initialState'), dict)
                       and obj['initialState'].get('posture') in ('sitting', 'floor_sitting')}
    for event in sorted(events, key=lambda e: not bool(e.get('target'))):
        card = event['sourceCard']
        candidates = [i for i, row in enumerate(rows) if i not in used and row.get('sourceCard') == card
                      and row.get('referencesValid', True) and not row.get('sourceConflict') and _matches(event, row)]
        if event['action'] == 'seated_hold':
            root = [(i, r) for i, r in enumerate(rows)
                    if type(r.get('sourceCard')) is int and r['sourceCard'] < card
                    and r.get('referencesValid', True) and r.get('subject') == event['subject']
                    and r.get('action') in ('sit', 'stand_up', 'walk', 'run', 'move')]
            root.sort(key=lambda item: (item[1]['sourceCard'],
                                        item[1].get('beatIndex', item[1].get('start', 0))))
            if root and root[-1][1]['action'] == 'sit':
                output[event['eventId']] = root[-1][0]
            elif not root and event['subject'] in seated_at_start:
                output[event['eventId']] = None
        elif candidates:
            i = candidates[0]
            output[event['eventId']] = i
            used.add(i)
    return output


def _metric(passed, total, **detail):
    return {'passed': passed, 'total': total, 'percent': int(100 * passed / total + .5) if total else None, **detail}


def inspector_metrics(model_input, response, plan=None, *, render_plan=None, render_trace=None):
    payload, raw = _snapshot(model_input or {}, response or {})
    if not isinstance(payload, dict) or not isinstance(raw, dict):
        return None
    source = payload.get('request')
    registry = (payload.get('objectRegistry') or {}).get('objects') or raw.get('subjects') or []
    if not isinstance(source, str):
        return None
    events = _events(source, registry)
    authored = _references(raw)
    initial = _match_events(events, authored, raw.get('subjects') or ())
    tracks = plan.get('tracks', []) if isinstance(plan, dict) else []
    converted = _match_events([e for e in events if e['eventId'] in initial], tracks, (plan or {}).get('subjects') or ())
    attempts = (render_trace or {}).get('attempts') or []
    measured_attempt = attempts[-1] if (attempts and render_plan and
                                        attempts[-1].get('executionRevision') == execution_revision(render_plan)) else {}
    measurement = measured_attempt.get('events') or []
    measured = {t['trackIndex'] for r in measurement if r.get('measurement', {}).get('status') == 'verified'
                for t in r.get('tracks', [])}
    render_tracks = (render_plan or {}).get('tracks') or []
    confirmed = _match_events(events, render_tracks)
    confirmed = {e['eventId']: i for e in events if (i := confirmed.get(e['eventId'])) is not None
                 and render_tracks[i].get('sourceCard') == e['sourceCard']}
    examined = any(r.get('measurement', {}).get('evidence') for r in measurement)
    return {
        'initialDesign': _metric(len(initial), len(events)),
        'referenceIntegrity': _metric(sum(a['referencesValid'] for a in authored), len(authored)),
        'executionConversion': _metric(len(converted), len(initial)) if plan is not None else None,
        'blenderMeasurement': _metric(sum(event in confirmed and confirmed[event] in measured for event in
                                          (e['eventId'] for e in events)), len(events)) if examined else None,
        'events': [{**e, 'authored': e['eventId'] in initial, 'converted': e['eventId'] in converted} for e in events],
        'invalidReferences': [a for a in authored if not a['referencesValid']],
        'sourceConflicts': [a for a in authored if a.get('sourceConflict')],
    }
