"""A source-backed pocket-to-hand presentation with timed proxy ownership."""
import re

from ..scene.scene_execution_links import _is_clause_subject, _mentions_entity
from ..scene.scene_intent import _source_camera_focus, source_scene_sections
from ..scenario.sections import mask_dialogue

_REVEAL = re.compile(
    r'(?:에서|속에서)\s*(?P<item>[^.!?\n]{1,55}?)\s*꺼내(?:서|어|고)?'
    r'(?P<offer>[^.!?\n]{0,55}?(?:내밀|내민|내미|건네보|보여))'
    r'|\b(?:takes?|pulls?)\s+(?:out\s+)?(?P<english_item>[^.!?\n]{1,55}?)\s+'
    r'(?:out\s+)?from\b[^.!?\n]{1,55}?(?P<english_offer>\band\s+(?:holds?\s+out|presents?|shows?))',
    re.I,
)


def reveal_clauses(text):
    for clause in re.split(r'[.!?。\n]', text):
        match = _REVEAL.search(clause)
        if match and not re.search(r'않|금지|하지\s*말|\b(?:not|never)\b', clause, re.I):
            yield clause, match


def portable_presentations(plan, source, event_states=(), direction=None):
    people = [s for s in plan['subjects'] if s['kind'] == 'human']
    props = [s for s in plan['subjects'] if s['kind'] == 'prop']
    recognized = []
    tracks = plan['tracks']
    for card, section in enumerate(source_scene_sections(source)):
        shots = [shot for shot in plan['scenes'] if shot.get('sourceCard') == card]
        if not shots:
            continue
        opening, end = shots[0]['start'], shots[-1]['end']
        if end - opening < 1.:
            continue
        text = mask_dialogue(section['text'])
        for clause, match in reveal_clauses(text):
            item = match['item'] or match['english_item']
            candidates = [s['id'] for s in props if _mentions_entity(item, s)]
            if len(candidates) != 1:
                continue
            prop = candidates[0]
            if any(row['prop'] == prop for row in recognized):
                continue
            uses = [row for row in tracks if row.get('target') == prop and row.get('sourceCard') == card
                    and row['action'] in ('hold', 'reach', 'grab_overhead', 'show_phone')
                    and row.get('ownership') not in ('transfer', 'release')]
            initial = [row for row in plan.get('initialOwnership', ()) if row['prop'] == prop]
            owners = {row['subject'] for row in uses} or {row['owner'] for row in initial}
            designed = next((row for row in event_states if row['action'] == 'present'
                             and row['sourceCard'] == card and row['target'] == prop), None)
            if designed:
                owners = {designed['actor']}
            if not owners:
                owners = {action.get('subject') for beat in (direction or {}).get('beats', ())
                          if beat.get('card') == card for action in beat.get('actions') or ()
                          if action.get('target') == prop and action.get('action') in
                          ('present', 'show', 'show_phone', 'hold', 'acquire')}
                owners.discard(None)
            if not owners:
                actor_text = clause[:match.start()]
                owners = set(_source_camera_focus(actor_text, section['text'], people))
                if not owners and text.count(clause) == 1:
                    preceding = text.partition(clause)[0]
                    previous = re.split(r'[.!?。\n]', preceding.rstrip(' .!?。'))[-1]
                    # Carry the previous sentence's explicit subject only within this scene.
                    if re.search(r'(?:은|는|이|가)\s', previous):
                        owners = {s['id'] for s in people if _is_clause_subject(previous, s)}
            if len(owners) != 1:
                continue
            owner = next(iter(owners))
            if not any(s['id'] == owner for s in people):
                continue
            if any(t['start'] < opening and prop in (t.get('target'), t['subject'])
                   and t['action'] != 'idle' for t in tracks):
                continue
            offer = match['offer'] or match['english_offer']
            viewer = [ident for ident in _source_camera_focus(offer, section['text'], people) if ident != owner]
            if designed and designed['recipient'] in {s['id'] for s in people} and designed['recipient'] != owner:
                viewer = [designed['recipient']]
            hand = next((row['hand'] for row in [*uses, *initial] if row.get('hand')), None)
            start = opening + min(.5, (end - opening) * .25)
            plan['initialOwnership'] = [row for row in plan.get('initialOwnership', ()) if row['prop'] != prop]
            # Replace only the duplicate handling actions this one coarse proxy implements.
            tracks[:] = [row for row in tracks if row not in uses]
            recognized.append({'owner': owner, 'prop': prop, 'hand': hand, 'time': start, 'opening': opening,
                               'end': end, 'sourceCard': card, 'sourceQuote': clause.strip(),
                               'viewer': viewer[0] if len(viewer) == 1 else None,
                               'purpose': 'portable_presentation',
                               **({'eventId': designed['eventId']} if designed else {})})
    return recognized
