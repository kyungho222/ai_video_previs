"""Resolve source-backed seating before support, motion and camera compilation."""
import math
import re
from collections import defaultdict
from copy import deepcopy

from ..resources.scene_motion import _scene_rotate_xy, face_camera_yaw
from ..resources.scene_props import scene_prop_key, scene_support_bounds
from ..scene.scene_relations import _MEASURED_DISTANCE, _reanchor_inherited_roots, source_has_coordinates

SEATING_RELATIONS = {
    'seated_around': {'table', 'desk'},
    'seated_along': {'sofa', 'bench', 'subway_seat'},
}
_OPENING_AROUND = re.compile(
    r'(?:테이블|탁자|식탁)(?:을|를|에)?\s*(?:둘러\s*앉|주변에\s*앉)'
    r'|\b(?:sit(?:s|ting)?|seated)\s+around\s+(?:the\s+|a\s+)?(?:\w+\s+){0,2}table\b', re.I)


def _slots(kind, anchor, count, phase=0):
    if kind == 'seated_along':
        low, high = scene_support_bounds(anchor)
        y = (low[1] + high[1]) * anchor['size'][1] / 2
        return [((low[0] + (high[0] - low[0]) * (i + .5) / count) * anchor['size'][0], y)
                for i in range(count)]
    half_x, half_y = (side / 2 + .38 for side in anchor['size'][:2])
    slots = []
    for i in range(count):
        angle = phase + i * math.tau / count
        x, y = math.cos(angle), math.sin(angle)
        edge = max(abs(x) / half_x, abs(y) / half_y)
        slots.append((x / edge, y / edge))
    return slots


def _world(anchor, local):
    offset = _scene_rotate_xy([*local, 0], anchor['yaw'])
    return [anchor['position'][i] + offset[i] for i in range(2)]


def _group_slots(kind, anchor, movable, fixed, obstacles):
    count = len(movable) + len(fixed)
    origins = {actor['id']: actor['position'][:2] for actor in movable}
    occupied = [actor['position'][:2] for actor in fixed] + obstacles
    best = None
    for phase in (0,) if kind == 'seated_along' else (i * math.tau / (count * 12) for i in range(12)):
        points = [_world(anchor, local) for local in _slots(kind, anchor, count, phase)]
        points = [point for point in points if all(math.dist(point, used) >= .52 for used in occupied)]
        if len(points) < len(movable):
            continue
        placement = {}
        for actor in movable:
            ident = actor['id']
            local_origin = origins[ident]
            point = min(points, key=lambda item: math.dist(item, local_origin))
            placement[ident] = point
            points.remove(point)
        values = list(placement.values())
        if any(math.dist(a, b) < .52 for i, a in enumerate(values) for b in values[i + 1:]):
            continue
        cost = sum(math.dist(origins[ident], point) ** 2 for ident, point in placement.items())
        if best is None or cost < best[0]:
            best = cost, placement
    return best[1] if best else {}


def resolve_initial_seating(design, relations, opening, request):
    """Use registered anchors and explicit grouping, with conservative replay for old designs."""
    result, links = deepcopy(design), deepcopy(relations)
    report = {'changes': [], 'issues': [], 'aiCalls': 0}
    objects = {row['id']: row for row in result['subjects']}
    actors = {ident: row for ident, row in objects.items() if row['kind'] == 'human'}
    groups = defaultdict(list)
    actor_groups = defaultdict(set)
    for row in links:
        kind, subject, target = row.get('kind'), row.get('subject'), row.get('target')
        if not isinstance(kind, str) or kind not in SEATING_RELATIONS:
            continue
        anchor = objects.get(target, {})
        evidence = row.get('evidence')
        if (subject not in actors or anchor.get('kind') != 'prop'
                or scene_prop_key(anchor.get('label')) not in SEATING_RELATIONS[kind]
                or row.get('scope') not in ('initial', 'entire') or row.get('referenceFrame') not in (('object', 'world', 'screen') if kind == 'seated_along' else ('object', 'world'))
                or not isinstance(evidence, str) or not evidence.strip() or evidence not in opening):
            report['issues'].append({'kind': 'initial_seating_relation_unresolved', 'subject': subject, 'target': target})
            continue
        actor_groups[subject].add((kind, target))
        if subject not in groups[kind, target]:
            groups[kind, target].append(subject)

    if not any(row.get('kind') in SEATING_RELATIONS for row in links):
        from ..scene.object_union import _CAST_COUNT, _ENGLISH_QUANTITIES, _KOREAN_QUANTITIES

        tables = [row['id'] for row in objects.values()
                  if row['kind'] == 'prop' and scene_prop_key(row.get('label')) in SEATING_RELATIONS['seated_around']]
        if len(tables) == 1 and len(actors) >= 2 and all(
                (actor.get('initialState') or {}).get('posture') == 'sitting' for actor in actors.values()):
            for clause in re.split(r'[.!?。\n]', opening):
                if not _OPENING_AROUND.search(clause):
                    continue
                counts = {int(token) if token.isdecimal() else
                          (_KOREAN_QUANTITIES.get(token.casefold()) or _ENGLISH_QUANTITIES.get(token.casefold()))
                          for match in _CAST_COUNT.finditer(clause) if (token := match['count'])}
                if counts == {len(actors)} or (not counts and re.search(r'모두|\ball\b', clause, re.I)):
                    table = tables[0]
                    groups['seated_around', table] = list(actors)
                    links.extend({'subject': ident, 'target': table, 'kind': 'seated_around',
                                  'scope': 'initial', 'referenceFrame': 'object', 'evidence': clause.strip()}
                                 for ident in actors)
                    break

    origins = {ident: row['position'][:] for ident, row in objects.items()}
    for (kind, target), members in groups.items():
        anchor = objects[target]
        allowed = [ident for ident in members if len(actor_groups[ident]) <= 1]
        for ident in members:
            if ident not in allowed:
                report['issues'].append({'kind': 'initial_seating_conflict', 'subject': ident})
        fixed, movable = [], []
        for ident in allowed:
            actor = actors[ident]
            other_support = any(row.get('subject') == ident and row.get('kind') == 'supported_by'
                                and row.get('target') != target
                                and scene_prop_key(objects.get(row.get('target'), {}).get('label')) in
                                ('chair', 'sofa', 'bench', 'subway_seat', 'swivel_chair') for row in links)
            if actor.get('geometryLocked') or other_support or source_has_coordinates(request, actor['position'], request):
                fixed.append(actor)
            else:
                movable.append(actor)
        if not movable:
            continue
        obstacles = [row['position'][:2] for ident, row in actors.items() if ident not in members
                     and abs(row['position'][2] - anchor['position'][2]) < .3]
        positions = _group_slots(kind, anchor, movable, fixed, obstacles)
        if not positions or any(abs(axis) > 50 for point in positions.values() for axis in point):
            report['issues'].append({'kind': 'initial_seating_capacity_unresolved', 'target': target, 'subjects': allowed})
            continue
        for actor in movable:
            ident = actor['id']
            xy = positions[ident]
            actor['position'] = [*xy, actor['position'][2]]
            actor['initialState'] = {**(actor.get('initialState') or {}), 'posture': 'sitting'}
            if kind == 'seated_around':
                facing = actor['initialState']
                if facing.get('facingPart') != 'body' or not facing.get('facingTarget'):
                    actor['yaw'] = face_camera_yaw(actor['position'], anchor['position'], actor['yaw'])
            if kind == 'seated_along' and not any(
                    row.get('kind') == 'supported_by' and row.get('subject') == ident
                    and row.get('target') == target for row in links):
                evidence = next(row['evidence'] for row in links if row.get('kind') == kind
                                and row.get('subject') == ident and row.get('target') == target)
                links.append({'subject': ident, 'target': target, 'kind': 'supported_by',
                              'scope': 'initial', 'referenceFrame': 'object', 'evidence': evidence})
            report['changes'].append({'subject': ident, 'target': target, 'kind': kind,
                                      'before': origins[ident], 'after': actor['position'][:]})
            for track in result['tracks']:
                if (track.get('subject') == ident and track.get('start') == 0 and track.get('action') == 'sit'
                        and track.get('initialPosture') and track.get('position') == origins[ident]):
                    track['position'] = actor['position'][:]
    placed = {change['subject'] for change in report['changes']}
    retained = []
    for row in links:
        evidence = row.get('evidence') or ''
        if (row.get('kind') == 'distance' and row.get('subject') in placed
                and not (evidence in opening and _MEASURED_DISTANCE.search(evidence))):
            report['changes'].append({'subject': row['subject'], 'target': row['target'],
                                      'reason': 'unmeasured_distance_yields_to_seat'})
            continue
        retained.append(row)
    shots = result.get('scenes') or []
    if placed and len(groups) == 1 and shots and re.search(
            r'인물들(?:의|이)\s*(?:얼굴|함께)|모두(?:의|가)\s*(?:얼굴|함께)|all (?:faces|participants)\b',
            opening, re.I):
        camera = shots[0]['camera']
        if camera.get('framing') in ('medium', 'full', 'wide') and set(camera.get('focus', ())) <= set(actors):
            member_ids = next(iter(groups.values()))
            camera['focus'] = list(dict.fromkeys([*camera.get('focus', ()), *member_ids]))
    report['changes'].extend(_reanchor_inherited_roots(result, origins))
    return result, retained, report


def place_seated_pickups(design, request):
    """Find a supported pickup location for loose props outside a seated actor's reach."""
    objects = {row['id']: row for row in design['subjects']}
    links = design.get('spatialContext', {}).get('relations', ())
    protected = {row['prop'] for row in design.get('initialOwnership', ())}
    protected.update(row[key] for row in links for key in ('subject', 'target') if key in row)
    tracks = sorted(design['tracks'], key=lambda row: row['start'])
    changes = []
    for row in tracks:
        prop = objects.get(row.get('target'))
        if row['action'] not in ('reach', 'hold') or not prop or prop['kind'] != 'prop' or prop['id'] in protected:
            continue
        protected.add(prop['id'])
        actor = objects[row['subject']]
        if actor['kind'] != 'human' or (actor.get('initialState') or {}).get('posture') != 'sitting':
            continue
        seat = next((objects.get(link['target']) for link in links if link['subject'] == actor['id']
                     and link['kind'] == 'seated_along'), None)
        if (not seat or prop.get('geometryLocked') or prop.get('floorContact')
                or max(prop['size']) > .4 or source_has_coordinates(request, prop['position'], request)
                or any(t['subject'] == prop['id'] or t['subject'] == actor['id'] and
                       t['start'] <= row['start'] and t['action'] in ('walk','run','move','stand_up') for t in tracks)):
            continue
        scale = actor['size'][2]
        sign = -1 if row.get('hand') == 'left' else 1
        shoulder = _scene_rotate_xy([sign*.19*scale, 0, 1.22*scale], actor['yaw'])
        if math.dist(prop['position'], [a+b for a,b in zip(actor['position'], shoulder)]) <= .72*scale:
            continue
        low, high = scene_support_bounds(seat)
        offset = _scene_rotate_xy([sign*.36*scale, .04*scale, 0], actor['yaw'])
        xy = [actor['position'][i]+offset[i] for i in range(2)]
        local = _scene_rotate_xy([xy[0]-seat['position'][0], xy[1]-seat['position'][1], 0], -seat['yaw'])
        margin = max(prop['size'][:2]) / 2
        bounds = [(low[i]*seat['size'][i]+margin, high[i]*seat['size'][i]-margin) for i in range(2)]
        if any(lo > hi for lo, hi in bounds):
            continue
        fitted = [max(lo, min(hi, local[i])) for i, (lo, hi) in enumerate(bounds)]
        xy = _world(seat, fitted)
        if math.dist(actor['position'][:2], xy) < .25*scale:
            continue
        # Avoid coincident triangles on the support plane during mesh intersection tests.
        dest = [*xy, seat['position'][2] + high[2] * seat['size'][2] + .0001]
        if any(other['id'] not in (actor['id'], seat['id'], prop['id']) and
               all(abs(other['position'][i]-dest[i]) < (other['size'][i]+prop['size'][i])/2 for i in range(3))
               for other in objects.values()):
            continue
        changes.append({'subject':prop['id'], 'before':prop['position'], 'after':dest, 'support':seat['id']})
        prop['position'] = dest
        links.append({'subject': prop['id'], 'target': seat['id'], 'kind': 'supported_by',
                      'scope': 'initial', 'referenceFrame': 'object'})
    return changes
