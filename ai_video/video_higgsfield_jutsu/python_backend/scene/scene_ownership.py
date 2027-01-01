"""Timeline reservations for portable props, independent of measured Blender grips."""

import math
import re

from ..resources.scene_motion import bimanual_hold_pair, human_pose, sample_track, _scene_rotate_xy
from ..resources.scene_props import scene_local_prop_parts, scene_part_bounds

_HANDS = ("left", "right")
_AUTHORED_HAND = re.compile(
    r"왼\s*손|오른\s*손|양\s*손|두\s*손|\b(?:left|right|both|two|each)[ -]+hands?\b", re.I,
)


def direct_pickup_evidence(prop, source):
    from ..resources.scene_props import CATALOG, scene_prop_key

    key = scene_prop_key(prop)
    names = (prop['label'], *(CATALOG[key][0] if key else ()))
    return any(re.search(r'(?<![\w])' + re.escape(name)
                         + r'(?:을|를)\s*(?:손으로\s*)?(?:든다|들어|집는다|잡는다)', source)
               for name in names if name)


_PICKUP_USE_WORDS = {
    'drink': r'마시|마신|삼킨|\b(?:drink\w*|sip\w*)\b',
    'eat': r'먹|한입|\b(?:eat\w*|bite\w*)\b',
    'pour': r'따르|따른|붓|\bpour\w*\b',
    'toast': r'건배|\btoast\w*\b',
    'use_phone': r'휴대폰을\s*보|화면을\s*(?:누르|터치)|\b(?:use|tap)\w* (?:the )?phone\b',
    'answer_phone': r'전화(?:를)?\s*받|\banswer\w* (?:the )?phone\b',
}


def source_pickup_use(prop, text, *, use='drink', require_use=True):
    from .scene_execution_links import _mentions_entity
    from ..resources.scene_props import scene_prop_key
    from ..resources.scene_interaction import _OPERATION_KINDS

    if require_use and (use not in _PICKUP_USE_WORDS or scene_prop_key(prop) not in _OPERATION_KINDS.get(use, ())):
        return False

    if not isinstance(text, str) or prop.get('kind') != 'prop':
        return False
    for clause in re.split(r'[.!?。\n]', text):
        if not _mentions_entity(clause, prop) or re.search(
                r'않|말고|금지|머리\s*위|천장|\b(?:not|never|without|overhead)\b', clause, re.I):
            continue
        pickup = re.search(r'집어\s*(?:들|든)|손에\s*(?:들|든|쥐)|\bpick\w*\s+up\b', clause, re.I)
        if pickup and (not require_use or re.search(_PICKUP_USE_WORDS[use], clause[pickup.end():], re.I)):
            return True
    return False


def bind_source_observations(direction, source, authored_events):
    """Separate a stated observation from an incompatible physical operation."""
    from ..resources.scene_interaction import _OPERATION_KINDS
    from ..resources.scene_props import scene_prop_key
    from .scene_execution_links import _mentions_entity
    from .scene_intent import source_quote_match, source_scene_sections
    from .scene_relations import source_support_placements
    from ..scenario.sections import mask_dialogue

    cards = source_scene_sections(source)
    props = {row['id']: row for row in direction.get('subjects', ()) if row['kind'] == 'prop'}
    placements = {(card, row['subject']): row['evidence']
                  for card, row in source_support_placements(direction, source)}
    events = {row['eventId']: row for row in authored_events or ()
              if isinstance(row, dict) and 'eventId' in row}
    observe = re.compile(r'바라본|바라보|응시|지켜본|눈길을\s*준다|\b(?:look(?:s|ed)? at|watch(?:es|ed)?|observe[sd]?)\b', re.I)
    negative = re.compile(r'않|말고|\b(?:not|never)\b', re.I)
    changes = []
    for beat in direction.get('beats', ()):
        card = beat.get('card')
        proof = beat.get('timingEvidence')
        if (type(card) is not int or not 0 <= card < len(cards)
                or not source_quote_match(proof, mask_dialogue(cards[card]['text']))):
            continue
        for action in list(beat.get('actions', ())):
            verb, target = action.get('action'), action.get('target')
            expected = _OPERATION_KINDS.get(verb)
            object_row = props.get(target)
            placement = placements.get((card, target))
            # Only an exclusively static, source-backed beat can reject the
            # generated manipulation. Maintain the semantic event elsewhere.
            if (not expected or not object_row or scene_prop_key(object_row) in expected
                    or not placement or proof.strip().rstrip('.。') != placement.strip()
                    or any(action.get(key) for key in ('ownership', 'interactionTarget', 'recipient', 'hand'))
                    or len(action.get('eventIds', ())) != 1):
                continue
            event_id, = action['eventIds']
            event = events.get(event_id, {})
            if (event.get('actor') != action.get('subject') or event.get('target') != target
                    or event.get('action') not in ('watch', 'observe', 'look', 'look_at', 'gaze')
                    or not source_quote_match(event.get('sourceQuote'), mask_dialogue(cards[card]['text']))):
                continue
            observations = []
            actor = next((row for row in direction['subjects'] if row['id'] == action['subject']), None)
            if actor is None:
                continue
            for other in direction['beats']:
                text = other.get('timingEvidence')
                if (other is not beat and other.get('card') == card
                        and source_quote_match(text, event['sourceQuote'])
                        and observe.search(text) and not negative.search(text)
                        and _mentions_entity(text, actor)
                        and {ident for ident, prop in props.items() if _mentions_entity(text, prop)} == {target}):
                    observations.append(other)
            if len(observations) != 1:
                continue
            destination, = observations
            if any(row.get('subject') == actor['id'] and row.get('bodyPart') == 'head'
                   and row.get('target') != target for row in destination.get('actions', ())):
                continue
            if not any(row.get('subject') == actor['id'] and row.get('bodyPart') == 'head'
                       and row.get('target') == target for row in destination.get('actions', ())):
                destination.setdefault('actions', []).append({
                    'action': 'turn', 'bodyPart': 'head', 'subject': actor['id'],
                    'target': target, 'tracking': 'continuous', 'eventIds': [event_id],
                })
            beat['actions'].remove(action)
            changes.append({'reason': 'stated_observation_not_manipulation', 'eventId': event_id,
                            'subject': actor['id'], 'target': target, 'rejectedAction': verb,
                            'sourceCard': card, 'placementEvidence': proof,
                            'observationEvidence': destination['timingEvidence']})
    return changes


def normalize_source_pickup(direction, source):
    from .scene_execution_links import _mentions_entity
    from .scene_intent import source_scene_sections
    from ..resources.scene_props import scene_prop_key

    if not isinstance(direction, dict):
        return
    cards = source_scene_sections(source)
    objects = {row['id']: row for row in direction.get('subjects', ())}
    for beat in direction.get('beats', ()):
        card = beat.get('card')
        if type(card) is not int or not 0 <= card < len(cards):
            continue
        text = cards[card]['text']
        for action in beat.get('actions', ()):
            prop = objects.get(action.get('target'))
            if (action.get('action') == 'hold' and action.get('ownership') == 'release'
                    and action.get('releaseTarget') and action.get('interactionTarget') == action['releaseTarget']):
                action['interactionTarget'] = None
            if (action.get('action') != 'grab_overhead' or not prop or prop.get('kind') != 'prop'
                    or scene_prop_key(prop) in ('subway_strap', 'door', 'fridge', 'chair', 'table')
                    or action.get('interactionTarget') not in (None, prop['id'])):
                continue
            phrases = [line for line in re.split(r'[.!?。\n]', text)
                       if _mentions_entity(line, prop)
                       and (re.search(r'집어\s*(?:들|든)|들어\s*손에|손에\s*든|pick(?:s|ed)?\s+up', line, re.I)
                            or direct_pickup_evidence(prop, line))
                       and not re.search(r'머리\s*위|천장|overhead|않|\b(?:not|never)\b', line, re.I)]
            if len(phrases) == 1:
                action.update(action='hold', ownership='keep', interactionTarget=None)
                left = bool(re.search(r'왼손|\bleft hand\b', phrases[0], re.I))
                right = bool(re.search(r'오른손|\bright hand\b', phrases[0], re.I))
                if left != right and not action.get('hand'):
                    action['hand'] = 'left' if left else 'right'


def normalize_previs_prop_actions(direction, source):
    """Prefer source-backed representative operations over ambiguous grip instructions."""
    from ..resources.scene_props import scene_prop_key, scene_support_is_planar
    from .scene_execution_links import _mentions_entity
    from .scene_intent import source_scene_sections
    from .scene_relations import _PLACEMENT_RELEASE
    from ..scenario.sections import mask_dialogue

    cards = source_scene_sections(source)
    objects = {row['id']: row for row in direction.get('subjects', ())}
    initial_grips = direction.get('initialOwnership') or ()
    changes = []
    beats = direction.get('beats', ())
    page_turn = re.compile(r'책장[^.!?。\n]*넘|\bturn(?:s|ed|ing)? (?:a|the|one) page\b', re.I)
    readable_grips = [(link.get('owner'), link.get('prop')) for link in initial_grips
                      if isinstance(link, dict) and link.get('prop') in objects
                      and scene_prop_key(objects[link['prop']]) == 'book']
    for index, beat in enumerate(beats):
        card = beat.get('card')
        if type(card) is not int or not 0 <= card < len(cards):
            continue
        actions = beat.get('actions', ())
        if card == 0 and len(readable_grips) == 1 and sum(row.get('card') == card for row in beats) == 1:
            actor, book = readable_grips[0]
            lines = re.split(r'[.!?。\n]', mask_dialogue(cards[card]['text']))
            candidates = [slot for slot, row in enumerate(actions) if row.get('subject') == actor and
                          (row.get('action') == 'idle' and row.get('target') is None
                           or row.get('action') == 'read_book' and row.get('target') == book)]
            other_actors = {row.get('subject') for row in actions if row.get('subject') != actor}
            if (len(candidates) == 1 and not other_actors
                    and any(page_turn.search(line) and not re.search(r'넘기지|않는|\b(?:not|never)\b', line, re.I) for line in lines)
                    and not any(row.get('action') == 'turn_page' and row.get('target') == book for row in actions)):
                slot = candidates[0]
                before = actions[slot]['action']
                actions[slot].update(action='turn_page', target=book, ownership=None)
                changes.append({'path': f'beats[{index}].actions[{slot}]', 'reason': 'source_initial_page_turn',
                                'before': before, 'after': 'turn_page', 'target': book})
        absorbed = set()
        for slot, action in enumerate(actions):
            prop = objects.get(action.get('target'))
            if not prop or prop.get('kind') != 'prop':
                continue
            kind = scene_prop_key(prop)
            verb = action.get('action')
            clauses = [line for line in re.split(r'[.!?。\n]', cards[card]['text']) if _mentions_entity(line, prop)]
            if verb == 'release' and action.get('ownership') in (None, 'release'):
                support = objects.get(action.get('releaseTarget') or prop['id'])
                if support and support['kind'] == 'prop' and scene_support_is_planar(support):
                    mentions = [line for line in re.split(r'[.!?。\n]', cards[card]['text'])
                                if _PLACEMENT_RELEASE.search(line) and _mentions_entity(line, support)]
                    candidates = {row['prop'] for row in initial_grips
                                  if isinstance(row, dict) and row.get('owner') == action.get('subject')
                                  and row.get('prop') in objects and row['prop'] != support['id']
                                  and prop['id'] in (support['id'], row['prop'])
                                  and any(_mentions_entity(line, objects[row['prop']]) for line in mentions)}
                    if len(candidates) == 1:
                        held = next(iter(candidates))
                        action.update(action='hold', target=held, ownership='release',
                                      releaseTarget=support['id'], interactionTarget=None)
                        changes.append({'path': f'beats[{index}].actions[{slot}]',
                                        'reason': 'source_supported_release', 'before': verb,
                                        'after': 'hold', 'target': held, 'releaseTarget': support['id']})
                        continue
            if verb == 'chop' and not action.get('interactionTarget'):
                from ..resources.scene_props import CATALOG
                operand = set()
                for other in objects.values():
                    if other['kind'] != 'prop' or other['id'] == prop['id']:
                        continue
                    key = scene_prop_key(other)
                    names = (other['label'], *(CATALOG[key][0] if key else ()))
                    if any(re.search(r'(?<![\w])' + re.escape(name)
                                     + r'(?:들)?(?:을|를)\s*(?:썰|써는|자르|다지)', line)
                           for line in re.split(r'[.!?。\n]', cards[card]['text']) if not re.search(r'않|금지', line)
                           for name in names if name):
                        operand.add(other['id'])
                if len(operand) == 1:
                    action['interactionTarget'] = next(iter(operand))
                    changes.append({'path': f'beats[{index}].actions[{slot}].interactionTarget',
                                    'reason': 'source_tool_operand', 'after': action['interactionTarget']})
            replacement = None
            if verb == 'hold' and action.get('ownership') in (None, 'keep'):
                if kind == 'book' and any(re.search(r'덮|닫|\bclos(?:e|es|ed|ing)\b', line, re.I) for line in clauses):
                    replacement = 'close_book'
                if kind == 'bag' and any(re.search(r'메고|멘다|메는|어깨.{0,12}걸|\b(?:wear|shoulder)\w*\b', line, re.I)
                                         for line in clauses):
                    replacement = 'wear_bag'
            if verb == 'grab_overhead' and kind in ('cup', 'drink', 'bottle') and clauses and not any(
                    re.search(r'머리\s*위|천장|overhead', line, re.I) for line in clauses):
                if any(row['subject'] == action['subject'] and row.get('target') == prop['id']
                       and row.get('action') == 'drink' for row in actions):
                    if source_pickup_use(prop, cards[card]['text']):
                        action.update(action='hold', ownership='keep', interactionTarget=None)
                        changes.append({'path': f'beats[{index}].actions[{slot}]', 'reason': 'explicit_pickup_before_drink',
                                        'before': verb, 'after': 'hold', 'target': prop['id']})
                    else:
                        absorbed.add(slot)
                        changes.append({'path': f'beats[{index}].actions[{slot}]', 'reason': 'pickup_in_drink',
                                        'before': verb, 'after': 'drink'})
            if replacement or action.get('interactionTarget') == prop['id'] and verb in ('hold', 'open_door', 'close_door'):
                if replacement:
                    action.update(action=replacement, ownership=None)
                    changes.append({'path': f'beats[{index}].actions[{slot}]', 'reason': 'representative_prop_action',
                                    'before': verb, 'after': replacement})
                if action.get('interactionTarget') == prop['id']:
                    action['interactionTarget'] = None
        if absorbed:
            beat['actions'] = [row for slot, row in enumerate(actions) if slot not in absorbed]
    return changes


def open_initial_books(plan, source):
    """Carry an already-reading opening state to the articulated cover."""
    from ..resources.scene_props import scene_prop_key
    from .scene_execution_links import _mentions_entity
    from .scene_intent import source_scene_sections
    from ..scenario.sections import mask_dialogue

    opening = (source_scene_sections(source) or [{'text': source}])[0]['text']
    clauses = re.split(r'[.!?。\n]', mask_dialogue(opening))
    books = [row for row in plan['subjects'] if row['kind'] == 'prop' and scene_prop_key(row) == 'book']
    readable = re.compile(r'읽|책장.*넘|펼쳐져|\b(?:read\w*|turn\w* (?:a|the) page|already open)\b', re.I)
    conflicts = re.compile(r'읽지|펴지\s*않|닫힌|덮인|펼치|펼친다|\b(?:closed book|unopened|open\w* the book|not read)\b', re.I)
    holdings = {row['prop'] for row in plan.get('initialOwnership', ())}
    changes = []
    for book in books:
        if book['id'] not in holdings or book.get('bookInitialOpen') is not None:
            continue
        evidence = [line.strip() for line in clauses if _mentions_entity(line, book)]
        if not evidence and len(books) == 1:
            evidence = [line.strip() for line in clauses if re.search(r'책장.*넘|\bturn\w* (?:a|the) page\b', line, re.I)]
        quote = next((line for line in evidence if readable.search(line)), None)
        if not quote or any(conflicts.search(line) and not re.search(r'펼쳐져|already open', line, re.I)
                            for line in evidence):
            continue
        book['bookInitialOpen'] = True
        changes.append({'subject': book['id'], 'reason': 'source_initial_reading_cover_open', 'sourceQuote': quote})
    return changes


def plan_hand_reservations(plan, kinds, *, operations=None):
    """Keep initial, active and in-transfer reservations scoped to an actor and hand."""
    issues, alternatives, occupied, sources, incoming, events = [], {}, {}, {}, {}, []
    auxiliary = {}
    initial = plan.get("initialOwnership")
    for i, link in enumerate(initial if isinstance(initial, list) else ()):
        if not isinstance(link, dict):
            continue
        actor, prop, hand = (link.get(k) for k in ("owner", "prop", "hand"))
        if not all(isinstance(key, str) for key in (actor, prop, hand)):
            continue
        if kinds.get(actor) != "human" or kinds.get(prop) != "prop" or hand not in _HANDS:
            continue
        slot = actor, hand
        if slot in occupied or prop in occupied.values():
            issues.append({"path": f"initialOwnership[{i}]", "kind": "initial_ownership_conflict",
                           "message": "initial hand and prop must each have a single reservation"})
            continue
        occupied[slot] = prop
    tracks = plan.get("tracks")
    if not isinstance(tracks, list):
        return issues, alternatives
    for i, row in enumerate(tracks):
        if not isinstance(row, dict):
            continue
        actor, prop, hand = (row.get(k) for k in ("subject", "target", "hand"))
        start, end = row.get("start"), row.get("end")
        if (not isinstance(actor, str) or not isinstance(prop, str)
                or kinds.get(actor) != "human" or kinds.get(prop) != "prop"
                or hand not in (None, *_HANDS)
                or not all(type(t) in (int, float) and math.isfinite(t) for t in (start, end))
                or end <= start):
            continue
        if row.get("ownership") == "release":
            events.append((end, 0, i, "release"))
        elif row.get("action") == "wear_bag":
            events.append((end, 0, i, "wear"))
        elif operations is not None and row.get("action") in ('open_door', 'close_door'):
            events.append((start, 5, i, "operate"))
        elif row.get("action") == "hold":
            if row.get("ownership") == "transfer":
                events.extend(((start, 4, i, "receive"), (end, 1, i, "handover")))
            else:
                # Blender treats the right hand as primary for a two-hand grip.
                events.append((start, 2 if hand != "left" else 3, i, "hold"))

    def clear(slots):
        for slot in slots:
            occupied.pop(slot)
            sources.pop(slot, None)
            auxiliary.pop(slot, None)

    for time, _, i, operation in sorted(events):
        row = tracks[i]
        actor, prop, hand = row["subject"], row["target"], row.get("hand") or "right"
        slot = actor, hand
        clear([key for key, stop in auxiliary.items() if stop <= time])
        slots = [key for key, target in occupied.items() if prop == target]
        if operation == "operate":
            other = "right" if hand == "left" else "left"
            if slot in occupied and (actor, other) not in occupied:
                operations[i] = other
            continue
        if operation == "wear":
            if prop not in incoming:
                clear([key for key in slots if key[0] == actor])
            continue
        if operation == "release":
            matches = [key for key in slots if key[0] == actor and row.get("hand") in (None, key[1])]
            if matches and prop in incoming and time < tracks[incoming[prop]]["end"]:
                issues.append({"path": f"tracks[{i}].ownership", "kind": "release_during_transfer",
                               "message": "a separate release cannot end before the handover finishes"})
            elif prop not in incoming:
                clear(matches)
            continue
        if operation == "handover":
            if incoming.get(prop) == i:
                clear([key for key in slots if key[0] != actor])
                incoming.pop(prop)
            continue
        if slot in occupied and occupied[slot] != prop and not (
                operation == "hold" and len(slots) == 1 and slots[0][0] == actor):
            issues.append({"path": f"tracks[{i}].hand", "kind": "occupied_hand",
                           "message": "hand is already holding a different prop; release or use a free hand",
                           "subject": actor, "hand": hand, "heldProp": occupied[slot],
                           "target": prop, "start": row["start"]})
            other = "right" if hand == "left" else "left"
            valid_donor = (operation == "receive" and prop not in incoming
                           and len({owner for owner, _ in slots}) == 1
                           and all(owner != actor for owner, _ in slots))
            if (actor, other) not in occupied and (operation == "hold" and not slots or valid_donor):
                alternatives[i] = other
            continue
        if operation == "receive":
            if len({key[0] for key in slots}) != 1 or slot in slots or any(key[0] == actor for key in slots) or prop in incoming:
                issues.append({"path": f"tracks[{i}].ownership", "kind": "transfer_without_unique_donor",
                               "message": "a handover requires one existing owner and a distinct receiver"})
                continue
            incoming[prop] = i
        elif slots and slot not in slots and not any(
                key[0] == actor and key in sources and bimanual_hold_pair(tracks[sources[key]], row)
                for key in slots):
            existing = [side for owner, side in slots if owner == actor]
            issues.append({"path": f"tracks[{i}].hand", "kind": "prop_already_held",
                           "message": "preserve the current grip until release or confirmed handover",
                           "subject": actor, "target": prop, "hand": hand, "heldHands": existing,
                           "start": row["start"], "trackIndex": i})
            if len(slots) == len(existing) == 1:
                alternatives[i] = existing[0]
            continue
        if operation == "hold" and slots and slot not in slots:
            auxiliary[slot] = row["end"]
        occupied[slot] = prop
        sources[slot] = i
    return issues, alternatives


def assign_inferred_operation_hands(plan, request):
    from .scene_intent import source_scene_sections
    from ..scenario.sections import mask_dialogue

    if not request.strip():
        return []
    cards = source_scene_sections(request) or [{'text': request}]
    kinds = {row['id']: row['kind'] for row in plan['subjects']}
    operations = {}
    plan_hand_reservations(plan, kinds, operations=operations)
    changes = []
    for index, hand in operations.items():
        row = plan['tracks'][index]
        card = row.get('sourceCard')
        if type(card) is not int:
            card = next((shot.get('sourceCard', i) for i, shot in enumerate(plan['scenes'])
                         if shot['start'] <= row['start'] < shot['end']), -1)
        if len(cards) == 1:
            card = 0
        if 0 <= card < len(cards) and not _AUTHORED_HAND.search(mask_dialogue(cards[card]['text'])):
            changes.append({'reason': 'free_operation_hand', 'subject': row['subject'],
                            'target': row['target'], 'time': row['start'],
                            'before': row.get('hand') or 'right', 'hand': hand})
            row['hand'] = hand
    return changes


def proxy_pickup_reachable(actor_position, shoulder_local, yaw, prop_position, prop, hand_position=None):
    """Check the same proxy arm span as Blender before proposing a different hand."""
    shoulder = [a + b for a, b in zip(actor_position, _scene_rotate_xy(shoulder_local, yaw))]
    if hand_position is None:
        low, high = scene_part_bounds(scene_local_prop_parts(prop))
        local = [(lo + hi) * size / 2 for lo, hi, size in zip(low, high, prop["size"])]
        hand_position = [a + b for a, b in zip(prop_position, _scene_rotate_xy(local, prop["yaw"]))]
    return math.dist(shoulder, hand_position) <= .58


def _reachable(plan, row, prop, hand, reaches):
    contact_goal = row.get("handPosition") if row.get("ownership") == "transfer" else None
    if row.get("ownership") == "transfer" and not contact_goal:
        return False  # A moving donor requires a resolved shared contact point.
    if not contact_goal and (any(link.get("prop") == prop["id"] for link in plan.get("initialOwnership", ()))
            or any(t["start"] < row["start"] and (t["subject"] == prop["id"]
                       or t.get("target") == prop["id"] and t["action"] == "hold")
                   for t in plan["tracks"] if t is not row)):
        return False  # A previously held prop needs the measured release pose.
    for track in [*reaches, row]:
        time = (track["start"] + track["end"]) / 2
        sample = sample_track(plan, row["subject"], time)
        pose = human_pose(sample)
        if pose["pitch"] or pose["rootLift"] or pose["jump"]:
            return False
        prop_sample = sample_track(plan, prop["id"], time)
        if not proxy_pickup_reachable(sample["position"], pose["joints"][hand[0].upper() + "_Shoulder"],
                                      sample["yaw"], prop_sample["position"],
                                      {**prop, "yaw": prop_sample["yaw"]}, track.get("handPosition") or contact_goal):
            return False
    return True


def repair_inferred_hands(plan, request):
    """Reassign a conservative subset of inferred pickups and retain the grip through release."""
    from .scene_intent import source_scene_sections
    from ..scenario.sections import mask_dialogue

    if not request.strip():
        return []
    sections = source_scene_sections(request) or [{"text": request}]
    objects = {row["id"]: row for row in plan["subjects"]}
    kinds = {key: row["kind"] for key, row in objects.items()}
    changes = []
    for _ in plan["tracks"]:
        issues, alternatives = plan_hand_reservations(plan, kinds)
        held = {issue["trackIndex"] for issue in issues if issue["kind"] == "prop_already_held"}
        repaired = False
        for index, alternate in alternatives.items():
            row = plan["tracks"][index]
            actor, prop = row["subject"], row["target"]
            end = next((t["end"] for t in plan["tracks"] if t["start"] >= row["end"]
                        and t["subject"] == actor and t.get("target") == prop
                        and t.get("ownership") == "release"), float("inf"))
            related = [t for t in plan["tracks"] if t["subject"] == actor and t.get("target") == prop
                       and row["start"] <= t["start"] < end
                       and (t.get("channel") == "gesture" or t["action"] == "hold" or t.get("ownership") == "release")]
            reaches = [t for t in plan["tracks"] if t["subject"] == actor and t.get("target") == prop
                       and t["action"] == "reach" and abs(t["end"] - row["start"]) <= 1/24]
            related.extend(reaches)
            if index in held:
                card = row.get("sourceCard")
                if type(card) is not int:
                    card = next((shot.get("sourceCard", i) for i, shot in enumerate(plan["scenes"])
                                 if shot["start"] <= row["start"] < shot["end"]), -1)
                if len(sections) == 1:
                    card = 0
                if 0 <= card < len(sections) and not _AUTHORED_HAND.search(mask_dialogue(sections[card]["text"])):
                    before = row.get("hand") or "right"
                    row["hand"] = alternate
                    changes.append({"reason": "preserve_current_grip", "subject": actor, "target": prop,
                                    "start": row["start"], "before": before, "hand": alternate})
                    repaired = True
                    break
                continue
            if any((t is not row and t.get("ownership") == "transfer") or any(
                    other is not t and bimanual_hold_pair(t, other) for other in plan["tracks"])
                   for t in related):
                continue
            cards = set()
            for t in related:
                shot = next((i for i, s in enumerate(plan["scenes"])
                             if s["start"] <= t["start"] < s["end"]), None)
                cards.add(t.get("sourceCard", plan["scenes"][shot].get("sourceCard", shot)
                            if shot is not None else -1) if len(sections) > 1 else 0)
            if any(not 0 <= card < len(sections) for card in cards):
                continue
            if any(_AUTHORED_HAND.search(mask_dialogue(sections[card]["text"])) for card in cards):
                continue
            if any(t["subject"] == actor and t.get("channel") == "gesture" and t.get("target") != prop
                   and t.get("hand") in (None, alternate) and t["start"] < end
                   and t["end"] > min(track["start"] for track in related) for t in plan["tracks"]):
                continue
            if any(c["subject"] == actor and c["hand"] == alternate and c["start"] < end
                   and c["end"] > row["start"] for c in plan.get("executionLinks", {}).get("contacts", ())):
                continue
            if not _reachable(plan, row, objects[prop], alternate, reaches):
                continue
            before = row.get("hand") or "right"
            for t in related:
                t["hand"] = alternate
            changes.append({"reason": "reachable_free_hand",
                            "subject": actor, "target": prop,
                            "start": row["start"], "before": before, "hand": alternate})
            repaired = True
            break
        if not repaired:
            break
    return changes
