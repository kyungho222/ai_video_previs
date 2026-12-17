"""Preflight authored contacts without inferring actions or objects from prose."""

from ..resources.scene_motion import (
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
    if request:
        design = _resolve_flight_camera(design, request, report['changes'])
    return design, report


def _resolve_flight_camera(design, source, changes):
    """Refresh source-backed flight endpoints and track the launched object."""
    from copy import deepcopy
    import re
    from ..resources.scene_motion import _scene_rotate_xy, linked_root_sample
    from ..resources.scene_props import scene_anchor_definitions, scene_prop_key
    from ..scene.scene_contract import SCENE_SCHEMA
    from ..scene.scene_execution_links import _mentions_entity
    from ..scene.scene_intent import _camera_source_lines, source_quote_match, source_scene_sections
    from ..scene.scene_relations import source_has_coordinates

    if not any((track.get('motion') or {}).get('mode')=='ballistic' for track in design['tracks']):
        return design
    result = deepcopy(design)
    objects = {row['id']:row for row in result['subjects']}
    sections = source_scene_sections(source)
    for flight in result['tracks']:
        motion = flight.get('motion') or {}
        target = objects.get(flight.get('target'))
        quote, card = motion.get('evidence'), flight.get('sourceCard')
        if motion.get('mode') != 'ballistic' or not target or not source_quote_match(quote, source):
            continue
        target_named = _mentions_entity(quote,target) or (
            scene_prop_key(target.get('label'))=='basketball_hoop' and bool(re.search(r'골대|\bhoop\b',quote,re.I)))
        if not target_named or source_has_coordinates(quote,flight['position'],source):
            continue
        actor = objects[flight['subject']]
        destination = linked_root_sample(result,target['id'],flight['end'])
        point = destination['position'][:]
        if anchor := scene_anchor_definitions(target).get('trajectory_target'):
            anchor = [a*b for a,b in zip(anchor,target['size'])]
            point = [a+b for a,b in zip(point,_scene_rotate_xy(anchor,destination['yaw']))]
            point[2] -= actor['size'][2]/2
        if point != flight['position']:
            changes.append({'subject':actor['id'],'reason':'flight_endpoint_refreshed',
                            'before':flight['position'],'after':point})
            flight['position'] = point
        if type(card) is not int or not 0 <= card < len(sections):
            continue
        for index, shot in enumerate(result['scenes']):
            if shot.get('sourceCard') != card or not shot['start'] < flight['start'] < shot['end']:
                continue
            instruction = next((line for line in _camera_source_lines(sections[card]['text'])
                               if _mentions_entity(line,actor) and re.search(
                                   r'따라|추적|팔로우|\b(?:follow|track)(?:s|ing)?\b',line,re.I)
                               and not re.search(r'금지|않|\b(?:not|never)\b',line,re.I)),None)
            if not instruction:
                continue
            if (len(result['scenes']) >= SCENE_SCHEMA['properties']['scenes']['maxItems']
                    or min(flight['start']-shot['start'],shot['end']-flight['start']) < 1/24 - 1e-9):
                break
            release = next((row for row in result['tracks'] if row.get('target') == actor['id']
                          and row['action'] in ('throw_arm','kick','kick_left','swing_equipment')
                          and row['start'] <= flight['start'] < row['end']),None)
            if not release or not _mentions_entity(instruction,objects[release['subject']]):
                break
            before = deepcopy(shot)
            after = deepcopy(shot)
            before['end'] = after['start'] = flight['start']
            before.pop('continuity',None)
            after.pop('appearanceDefaults',None)
            after.pop('appearanceChanges',None)
            before['camera'].update(focus=[release['subject']],movement='locked')
            after['camera'].update(focus=[actor['id']],movement='track',transition='continuous')
            for row in (before,after):
                row['camera']['directionPolicy'] = {'reference':'subject','view':'front',
                                                    'allowOcclusion':False,'requireFacing':False}
            result['scenes'][index:index+1] = [before,after]
            changes.append({'subject':actor['id'],'reason':'camera_tracks_launched_object','time':flight['start']})
            break
    return result


def exclude_prohibited_tracks(design, requirements, source):
    """Apply explicit negative requirements anchored to the original request."""
    from ..scene.scene_contract import ACTIONS

    forbidden = []
    for row in requirements:
        value, quote = row.get('value'), row.get('sourceQuote')
        if (row.get('kind') != 'action' or not isinstance(value, str) or not value.startswith('forbid:')
                or value[7:] not in ACTIONS or not isinstance(quote, str) or not quote.strip()
                or quote not in source or not row.get('beats')):
            continue
        forbidden.append((value[7:], set(row.get('subjects') or ()), set(row['beats']), row.get('id')))

    rows, omitted = [], []
    for track in design['tracks']:
        actors={track['subject']}
        if track['action'] in MUTUAL_PAIR_ACTIONS:
            actors.add(track.get('target'))
        blocked = next((entry for entry in forbidden if entry[0]==track['action']
                        and track.get('sourceBeat') in entry[2] and (not entry[1] or actors & entry[1])),None)
        if blocked:
            omitted.append({'reason':'source_prohibited_action','requirementId':blocked[3],
                            'subject':track['subject'],'action':track['action'],
                            'start':track['start'],'end':track['end']})
        else:
            rows.append(track)
    return ({**design,'tracks':rows} if omitted else design),omitted
