"""Source-scoped open-office blocking using the shared prop and support contracts."""

from copy import deepcopy
import math
import re

from .prop_layout import default_prop_spec, placement_basis
from .resources.scene_props import CATALOG, scene_geometry_base, scene_prop_key
from .scene_state import _support_contains, _supported_prop_xy, support_top

OFFICE = re.compile(r'사무실|업무 공간|\b(?:open.plan office|office)\b', re.I)
OTHER_WORKSTATION = re.compile(
    r'다른\s*(?:직원|동료)(?:의)?\s*(?:자리|책상)|(?:다른|두 번째|두번째)\s*책상|'
    r"\b(?:another|second) (?:desk|workstation)\b|\b(?:colleague|coworker)'s (?:desk|workstation)\b", re.I,
)
AISLE = re.compile(r'통로|복도|\b(?:aisle|corridor|walkway)\b', re.I)
OFFICE_OBSTACLES = {'table', 'chair', 'partition', 'drawer', 'printer', 'shelf', 'wall'}
DESK_OFFSETS = {
    'monitor': (0, -.27), 'keyboard': (0, .22), 'mouse': (.30, .20),
    'desk_phone': (-.32, -.16), 'document': (-.28, .22), 'phone': (.32, -.16),
}


def needs_second_workstation(request):
    return bool(OFFICE.search(request) and OTHER_WORKSTATION.search(request))


def _world_xy(desk, x, y):
    angle = math.radians(desk.get('yaw', 0))
    c, s = math.cos(angle), math.sin(angle)
    return [desk['position'][0] + c*x - s*y, desk['position'][1] + s*x + c*y]


def prepare_office_layout(design, relations, request, generated=()):
    """Resolve explicit workstation groups before support, motion and camera processing."""
    report = {'changes': [], 'issues': [], 'aiCalls': 0}
    if not OFFICE.search(request):
        return design, relations, report
    from .scene_relations import source_has_coordinates

    result = deepcopy(design)
    links = deepcopy(relations)
    objects = result['subjects']
    generated = set(generated)
    reserved = {obj['id'] for obj in objects}
    actors = [obj for obj in objects if obj['kind'] == 'human']
    moving = {track['subject'] for track in result.get('tracks', []) if track.get('action') != 'idle'}
    held = {row['prop'] for row in result.get('initialOwnership', [])}
    locked_layout = any(source_has_coordinates(request, obj['position'], request) for obj in objects)
    desks = [obj for obj in objects if obj['kind'] == 'prop' and scene_prop_key(obj['label']) == 'table']

    def create(role, position, yaw):
        if len(objects) >= 24:
            report['issues'].append({'kind': 'workstation_object_limit', 'role': role})
            return None
        label = CATALOG[role][0][0]
        size, color = default_prop_spec(role)
        index = 1
        while f'office_{role}_{index}' in reserved:
            index += 1
        ident = f'office_{role}_{index}'
        item = {'id': ident, 'label': f'{label} {index}', 'kind': 'prop', 'shape': 'box',
                'size': size, 'position': position, 'yaw': yaw, 'color': color}
        objects.append(item)
        reserved.add(ident)
        generated.add(ident)
        report['changes'].append({'id': ident, 'reason': 'source_requested_workstation_object'})
        return item

    if desks and len(desks) == 1 and len(actors) >= 2 and needs_second_workstation(request) and not locked_layout:
        first = desks[0]
        second_actor = max(actors, key=lambda a: math.dist(a['position'][:2], first['position'][:2]))
        side = placement_basis(result)['right']
        separation = max(2.4, first['size'][0] + 1.0)
        position = second_actor['position'][:]
        if math.dist(position[:2], first['position'][:2]) < separation:
            position[:2] = [first['position'][i] + side[i]*separation for i in range(2)]
        else:
            position[:2] = _world_xy({**first, 'position': position}, 0, 1)
        position[2] = first['position'][2]
        if all(abs(v) <= 50 for v in position):
            new_desk = create('table', position, first['yaw'])
            if new_desk:
                desks.append(new_desk)
    if not desks:
        return result, links, report

    repeated = re.findall(r'(?:각\s*책상(?:에|마다)?|책상마다|each desk)\s*([^.!?\n]+)', request, re.I)
    # Source-backed support wins over array order and nearest-desk inference.
    track_by_prop = {item['id']: next((track for track in sorted(result.get('tracks', []), key=lambda t: t['start'])
                                     if track.get('target') == item['id'] and track.get('action') == 'hold'
                                     and track.get('ownership') not in ('release', 'transfer')), None)
                     for item in objects if item['kind'] == 'prop' and scene_prop_key(item['label']) == 'document'}
    actor_by_id = {actor['id']: actor for actor in actors}
    for role in (*DESK_OFFSETS, 'chair'):
        items = [obj for obj in objects if obj['kind'] == 'prop' and scene_prop_key(obj['label']) == role]
        each = bool(repeated and any(alias.casefold() in phrase.casefold()
                                     for alias in CATALOG[role][0] for phrase in repeated))
        used = set()
        for item in items:
            assigned = next((desk for desk in desks if any(
                r.get('kind') == 'supported_by' and r.get('subject') == item['id']
                and r.get('target') == desk['id'] for r in links)), None)
            if assigned:
                used.add(assigned['id'])
        for item in items:
            if locked_layout or item.get('geometryLocked') or item['id'] in moving | held:
                continue
            item_links = [r for r in links if r.get('subject') == item['id']]
            pickup = track_by_prop.get(item['id'])
            donor = actor_by_id.get(pickup['subject']) if pickup else None
            if item_links or role == 'document' and item['id'] not in generated and not donor:
                continue
            candidates = [desk for desk in desks if desk['id'] not in used] if each else desks
            if not candidates:
                continue
            origin = donor['position'] if donor else item['position']
            desk = min(candidates, key=lambda row: math.dist(row['position'][:2], origin[:2]))
            if role == 'chair' and item['id'] not in generated:
                used.add(desk['id'])
                continue
            _place_item(item, desk, role, links, report, request,
                        force=item['id'] in generated or donor is not None, actors=actors, donor=donor)
            if donor:
                _prepare_pickup_posture(result, donor, item, pickup, report)
            used.add(desk['id'])
        if each and not locked_layout:
            for desk in desks:
                if desk['id'] in used:
                    continue
                item = create(role, desk['position'][:], desk['yaw'])
                if item:
                    _place_item(item, desk, role, links, report, request, force=True, actors=actors)
    return result, links, report


def _prepare_pickup_posture(design, actor, item, pickup, report):
    from .scene_contract import SCENE_SCHEMA, action_channel
    from .resources.scene_motion import sample_track

    tracks = design['tracks']
    if len(tracks) >= SCENE_SCHEMA['properties']['tracks']['maxItems']:
        return
    start = pickup['start']
    walking = [track['start'] for track in tracks if track['subject'] == actor['id']
               and track['action'] in ('walk', 'run', 'move') and track['start'] >= start]
    if not walking:
        return
    end = min(pickup['end'], *walking, start + .7)
    if end - start < .25:
        return
    if (actor.get('initialState') or {}).get('posture') not in (None, 'standing'):
        return
    if any(t['subject'] == actor['id'] and t['start'] < end and t['end'] > start
           and t.get('channel', action_channel(t['action'])) in ('movement', 'posture') for t in tracks):
        return
    pose = sample_track(design, actor['id'], start)
    scale = actor['size'][2]
    dz = item['position'][2] - pose['position'][2]
    if not .4 * scale <= dz <= 1.15 * scale:
        return
    if math.dist(item['position'][:2], pose['position'][:2]) > .85 * scale:
        report['issues'].append({'kind': 'workstation_pickup_out_of_reach', 'id': item['id'], 'owner': actor['id']})
        return
    tracks.append({'subject': actor['id'], 'action': 'bend', 'channel': 'posture',
                   'target': None, 'start': start, 'end': end, 'position': pose['position'][:],
                   'yaw': pose['yaw']})
    tracks.sort(key=lambda track: track['start'])
    report['changes'].append({'id': item['id'], 'owner': actor['id'], 'start': start,
                              'end': end, 'reason': 'desk_pickup_posture'})


def _place_item(item, desk, role, links, report, request, *, force, actors, donor=None):
    before = item['position'][:]
    z = desk['position'][2]
    if role == 'chair':
        offset = desk['size'][1] / 2 + .47
        choices = [_world_xy(desk, 0, side * offset) for side in (1, -1)]
        nearest = min(choices, key=lambda xy: min((math.dist(actor['position'][:2], xy)
                                                  for actor in actors), default=0))
        position = [*nearest, z]
    else:
        x, y = DESK_OFFSETS[role]
        top = support_top(desk) - scene_geometry_base(item)
        if donor:
            position = [*_supported_prop_xy(desk, {**item, 'position': donor['position']}), top]
        elif not force and _support_contains(desk, before) and abs(before[2] - top) < .07:
            position = before
        else:
            position = [*_world_xy(desk, x * desk['size'][0], y * desk['size'][1]), top]
        links.append({'subject': item['id'], 'target': desk['id'], 'kind': 'supported_by',
                      'scope': 'initial', 'referenceFrame': 'world', 'evidence': request})
    item['position'] = position
    if force:
        item['yaw'] = desk['yaw']
    if position != before:
        report['changes'].append({'id': item['id'], 'desk': desk['id'], 'before': before,
                                  'after': position, 'reason': 'workstation_fixture_placement'})
