"""Preflight authored contacts without inferring actions or objects from prose."""

import re

from .resources.scene_motion import (
    MUTUAL_PAIR_ACTIONS, PAIR_ACTIONS, interaction_scopes, interaction_track_enabled,
)


def prepare_compound_layout(design, request=None):
    """Keep the reviewed execution design intact and report unresolved links."""
    report = {'changes': [], 'issues': [], 'aiCalls': 0}
    scopes = interaction_scopes(design)
    subjects = {row['id']: row['kind'] for row in design['subjects']}
    contacts = [row for row in design['tracks'] if row['action'] in (*PAIR_ACTIONS, 'handshake', 'toast')
                or row.get('ownership') == 'transfer']
    for row in contacts:
        action = row['action']
        actor, target = row['subject'], row.get('target')
        index = {'subject': actor, 'target': target, 'action': action,
                 'start': row['start'], 'end': row['end']}
        paired = action in (*PAIR_ACTIONS, 'handshake')
        if subjects.get(actor) != 'human' or subjects.get(target) != ('human' if paired else 'prop'):
            if paired and action == 'handshake' and subjects.get(target) == 'prop':
                continue  # Keep archived one-person handshake target behavior.
            reason = 'invalid_interaction_entities'
        elif not interaction_track_enabled(scopes, row, row['start']):
            reason = 'interaction_target_in_different_space'
        elif action == 'toast' and subjects.get(row.get('interactionTarget')) != 'prop':
            reason = 'second_cup_required'
        else:
            continue
        report['issues'].append({**index, 'reason': reason})
    report['authoredContacts'] = len(contacts)
    return design, report


def exclude_prohibited_tracks(design, requirements, source):
    """Apply explicit negative requirements anchored to the original request."""
    from .scene_contract import ACTIONS

    forbidden = []
    for row in requirements:
        value, quote = row.get('value'), row.get('sourceQuote')
        if (row.get('kind') != 'action' or not isinstance(value, str) or not value.startswith('forbid:')
                or value[7:] not in ACTIONS or not isinstance(quote, str) or not quote.strip()
                or quote not in source or not row.get('beats')):
            continue
        if (value in ('forbid:walk', 'forbid:move', 'forbid:run')
                and re.search(r'관통|충돌|\b(?:penetrat\w*|collid\w*)\b', quote, re.I)
                and not re.search(r'(?:걷|이동하|달리)지\s*않|\b(?:not|never)\s+(?:walk|move|run)\b', quote, re.I)):
            continue
        body_turn_only = value == 'forbid:turn' and bool(re.search(
            r'(?:몸|몸통|상체)(?:을|를|은|는)?\s*(?:돌리지|회전하지)|\b(?:do not|does not)\s+turn\s+(?:the|their|his|her)\s+body\b',
            quote, re.I))
        forbidden.append((value[7:], set(row.get('subjects') or ()), set(row['beats']), row.get('id'), body_turn_only))

    rows, omitted = [], []
    for track in design['tracks']:
        actors={track['subject']}
        if track['action'] in MUTUAL_PAIR_ACTIONS:
            actors.add(track.get('target'))
        blocked = next((entry for entry in forbidden if entry[0]==track['action']
                        and track.get('sourceBeat') in entry[2] and (not entry[1] or actors & entry[1])
                        and not (entry[4] and track.get('bodyPart') == 'head')),None)
        if blocked:
            omitted.append({'reason':'source_prohibited_action','requirementId':blocked[3],
                            'subject':track['subject'],'action':track['action'],
                            'start':track['start'],'end':track['end']})
        else:
            rows.append(track)
    return ({**design,'tracks':rows} if omitted else design),omitted
