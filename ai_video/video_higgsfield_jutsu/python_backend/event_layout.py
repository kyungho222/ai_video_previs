"""Award ceremony blocking on the shared seating, terrain and grip pipeline."""
from copy import deepcopy
import math
import re

from .prop_layout import default_prop_spec, placement_basis
from .resources.scene_motion import face_camera_yaw
from .resources.scene_props import CATALOG, scene_geometry_base, scene_prop_key, scene_terrain_height
from .scene_contract import SCENE_SCHEMA, action_channel
from .scene_relations import source_has_coordinates
from .scene_state import _support_contains, support_top


VENUE = re.compile(r'행사장|시상(?:식|장)|객석|강당|\bauditorium\b|\baward ceremony\b', re.I)
AWARD = re.compile(r'시상식|수상자|상패|\baward(?: winner| recipient| ceremony| plaque)?\b', re.I)
HOST = re.compile(r'사회자|진행자|시상자|\b(?:host|emcee|presenter|mc)\b', re.I)
WINNER = re.compile(r'수상자|수상하는|\b(?:awardee|winner|recipient|honoree)\b', re.I)
AUDIENCE = re.compile(r'관객|청중|하객|\b(?:audience|attendee|spectator)s?\b', re.I)
INTRO = re.compile(r'소개|호명|\b(?:announc|introduc)\w*', re.I)
RISE = re.compile(r'일어나|기립|\b(?:rises?|stands? up|gets? up)\b', re.I)
AISLE = re.compile(r'통로|\baisle\b', re.I)
CLIMB = re.compile(r'(?:계단|단차).{0,18}(?:올라|오르)|\b(?:climbs?|ascends?|walks? up)\b.{0,28}\b(?:stairs|steps)\b', re.I)
HANDOVER = re.compile(
    r'(?:상패|상장).{0,18}(?:받|건네|전달|수여)|(?:받|건네|전달|수여).{0,18}(?:상패|상장)|'
    r'\b(?:receiv|accept|giv|hand|present)\w*\b.{0,45}\b(?:award|plaque)\b', re.I,
)
FIXED_CAMERA = re.compile(r'카메라.{0,12}고정|고정.{0,10}카메라|\b(?:locked|fixed|static) camera\b', re.I)
EXPLICIT_TIMES = re.compile(r'\d(?:\.\d+)?\s*초\s*(?:부터|까지|에)|\d\s*[~–-]\s*\d')
ANCHOR_RELATIONS = {'supported_by', 'inside', 'attached_to', 'rides_with', 'moves_with'}
AUDIENCE_SEATS = ((-1.30, 0), (1.30, 0), (-2.17, 0), (2.17, 0),
                  (-1.30, 1), (1.30, 1), (-2.17, 1), (2.17, 1))


def _at(anchor, x, y, z):
    angle = math.radians(anchor['yaw'])
    c, s = math.cos(angle), math.sin(angle)
    ox, oy = anchor['position'][:2]
    return [ox + c*x - s*y, oy + s*x + c*y, z]


def _unique(rows):
    return rows[0] if len(rows) == 1 else None


def _yaw(value):
    return (value + 180) % 360 - 180


def _fixture_yaw(role, stage):
    return _yaw(stage['yaw'] + (180 if role in ('display', 'banner', 'podium') else 0))


def prepare_event_layout(design, relations, request, generated):
    report = {'changes': [], 'issues': [], 'aiCalls': 0}
    if not VENUE.search(request) or not AWARD.search(request) or any(
        source_has_coordinates(request, row['position'], request) for row in design['subjects']
    ):
        return design, relations, report

    result, links = deepcopy(design), deepcopy(relations)
    subjects, tracks = result['subjects'], result['tracks']
    limits = SCENE_SCHEMA['properties']
    subject_limit = limits['subjects']['maxItems']
    ids = {row['id'] for row in subjects}
    active = [row for row in tracks if row['action'] != 'idle']
    moved = {row['subject'] for row in active if action_channel(row['action'], row.get('bodyPart'))
             in ('movement', 'posture')}
    referenced = {row.get('target') for row in active}
    linked = {row['subject'] for row in links}
    held = {row['prop'] for row in result.get('initialOwnership', [])}
    movable = set(generated) - linked - held - {row['subject'] for row in active}
    roles = {}
    for row in subjects:
        if row['kind'] == 'prop':
            roles.setdefault(scene_prop_key(row['label']), []).append(row)
    actors = [row for row in subjects if row['kind'] == 'human']
    host = _unique([row for row in actors if HOST.search(f"{row['label']} {row['id']}")])
    winner = _unique([row for row in actors if WINNER.search(f"{row['label']} {row['id']}")])

    def new_id(role):
        index = 1
        while f'event_{role}_{index}' in ids:
            index += 1
        ident = f'event_{role}_{index}'
        ids.add(ident)
        return ident, index

    def new_prop(role):
        if role not in CATALOG or len(subjects) >= subject_limit:
            return None
        ident, index = new_id(role)
        size, color = default_prop_spec(role)
        row = dict(id=ident, label=f'{CATALOG[role][0][0]} {index}', kind='prop', shape='box',
                   size=size, color=color, yaw=0, position=[0, 0, 0])
        subjects.append(row)
        roles.setdefault(role, []).append(row)
        movable.add(ident)
        return row

    def fixture(role, *, required=False):
        rows = roles.get(role, [])
        return _unique(rows) if rows else new_prop(role) if required else None

    def can_place(row):
        return row and row['id'] in movable and not row.get('geometryLocked')

    def place(row, position, yaw, reason):
        row.update(position=position, yaw=_yaw(yaw))
        report['changes'].append({'id': row['id'], 'position': position[:], 'reason': reason})

    def support(row, surface, scope='initial'):
        links.append(dict(subject=row['id'], target=surface['id'], kind='supported_by',
                          scope=scope, referenceFrame='world', evidence=request))

    def has_anchor(row):
        return any(rel['subject'] == row['id'] and rel['kind'] in ANCHOR_RELATIONS for rel in links)

    ceremony_intent = all(pattern.search(request) for pattern in (RISE, AISLE, CLIMB, HANDOVER))
    stage = fixture('stage', required=ceremony_intent)
    stairs = fixture('stairs', required=ceremony_intent)
    podium = fixture('podium', required=bool(INTRO.search(request)))
    mic = fixture('microphone')
    plaque = fixture('award_plaque', required=ceremony_intent)
    if not stage:
        return result, links, report

    duration = result['scenes'][-1]['end']
    primary = {row['id'] for row in (host, winner) if row}
    authored_route = bool(primary & moved)
    if can_place(stage) and not authored_route and stage['id'] not in referenced:
        basis = placement_basis(result)
        center = [basis['center']*r + basis['centerDepth']*d
                  for r, d in zip(basis['right'], basis['depth'])]
        stage['size'] = [7.2, 4.4, 1.65]
        place(stage, [*center, 0], basis['yaw'], 'event_stage')
    width, depth = stage['size'][:2]
    front = -depth/2
    floor = stage['position'][2]
    deck = support_top(stage)
    axis = stage['yaw']

    if can_place(stairs) and (not authored_route or stairs['id'] not in referenced):
        run = max(1.45, min(2.15, (deck-floor)*3.0))
        stairs['size'] = [min(1.45, width*.32), run, max(.10, deck-floor)]
        place(stairs, _at(stage, 0, front-run/2+.23, floor), axis, 'event_stairs_to_stage')
    if can_place(podium):
        place(podium, _at(stage, width*.23, front+.62, deck), _fixture_yaw('podium', stage),
              'event_podium_on_stage')
        support(podium, stage)

    if podium and can_place(mic):
        place(mic, _at(podium, -.17*podium['size'][0], 0,
                       support_top(podium)-scene_geometry_base(mic)), podium['yaw'],
              'event_podium_microphone')
        support(mic, podium)
    if podium and can_place(plaque):
        place(plaque, _at(podium, .19*podium['size'][0], 0,
                          support_top(podium)-scene_geometry_base(plaque)), podium['yaw'],
              'event_plaque_pickup')
        support(plaque, podium)

    for role, horizontal, longitudinal in (
        ('display', 0, depth*.43), ('banner', -width*.36, depth*.42),
        ('bouquet', -width*.33, front+.55),
    ):
        prop = fixture(role)
        if can_place(prop):
            if role == 'banner':
                prop['size'][0] = min(prop['size'][0], width*.25)
            place(prop, _at(stage, horizontal, longitudinal, deck-scene_geometry_base(prop)),
                  _fixture_yaw(role, stage), f'event_stage_{role}')
            support(prop, stage)
    for index, lamp in enumerate(roles.get('spotlight', [])):
        if can_place(lamp):
            x = (1 if index % 2 == 0 else -1) * (width/2+.43)
            place(lamp, _at(stage, x, front+.42+(index//2)*.55, floor), axis, 'event_stage_light')

    if not ceremony_intent:
        return result, links, report
    if not all((host, winner, stairs, podium, plaque)):
        report['issues'].append({'kind': 'event_ceremony_references_unresolved'})
        return result, links, report

    first_row = front-(stairs['size'][1]+1.65)
    chairs = roles.get('chair', [])[:]
    used_chairs = {link['target'] for link in links if link['kind'] == 'supported_by'}

    def seat(actor, slot):
        x, row = AUDIENCE_SEATS[slot]
        position = _at(stage, x, first_row-row*1.0, floor)
        existing = _unique([chair for chair in chairs if any(
            link['subject'] == actor['id'] and link['target'] == chair['id']
            and link['kind'] == 'supported_by' and link.get('scope') == 'initial' for link in links
        )])
        if existing:
            return existing
        chair = next((row for row in chairs if can_place(row) and row['id'] not in used_chairs), None)
        if not chair:
            chair = new_prop('chair')
            if not chair:
                return None
            chairs.append(chair)
        used_chairs.add(chair['id'])
        place(chair, position, axis, 'event_auditorium_chair')
        place(actor, position[:], axis, 'event_auditorium_attendee')
        actor['initialState'] = {
            'facingTarget': None, **(actor.get('initialState') or {}), 'posture': 'sitting',
        }
        support(actor, chair)
        return chair

    if AUDIENCE.search(request):
        audience = [row for row in actors if row['id'] not in primary and AUDIENCE.search(row['label'])]
        for slot in range(1, 5):
            actor = audience[slot-1] if slot <= len(audience) else None
            if not actor:
                if len(subjects) > subject_limit-3:
                    break
                ident, index = new_id('audience')
                actor = dict(id=ident, label=f'관객 {index}', kind='human', shape='sphere',
                             size=[.94]*3, color=[.44, .48, .53], yaw=axis, position=[0, 0, 0])
                subjects.append(actor)
            if actor['id'] not in moved and not has_anchor(actor) and (
                (actor.get('initialState') or {}).get('posture') in (None, 'sitting')
            ):
                seat(actor, slot)

    if authored_route and all(any(check(row) for row in active) for check in (
        lambda row: row['subject'] == winner['id'] and row['action'] == 'stand_up',
        lambda row: row['subject'] == winner['id'] and row.get('target') == stairs['id']
        and (row.get('motion') or {}).get('mode') == 'stairs_up',
        lambda row: row['subject'] == winner['id'] and row.get('target') == plaque['id']
        and row.get('ownership') == 'transfer',
    )):
        return result, links, report

    if (authored_route or duration < 6 or len(tracks)+8 > limits['tracks']['maxItems']
            or EXPLICIT_TIMES.search(request) or (winner.get('initialState') or {}).get('posture') not in (None, 'sitting')
            or (host.get('initialState') or {}).get('posture') not in (None, 'standing')
            or has_anchor(host) or has_anchor(winner)
            or any(row.get('target') == plaque['id'] or row['subject'] == plaque['id'] for row in active)
            or any(row['prop'] == plaque['id'] and row['owner'] != host['id']
                   for row in result.get('initialOwnership', []))):
        report['issues'].append({'kind': 'event_ceremony_timeline_preserved'})
        return result, links, report

    stair_length = stairs['size'][1]
    landing = _at(stairs, 0, stair_length/2-.035, deck)
    entry = _at(stairs, 0, -stair_length/2-.16, floor)
    host_start = _at(podium, 0, -(podium['size'][1]/2+.19), deck)
    host_end = _at(stairs, .64, stair_length/2-.035, deck)
    if (not all(_support_contains(stage, point) for point in (landing, host_start, host_end))
            or abs(scene_terrain_height(stairs, *landing[:2], floor)-deck) > .035):
        report['issues'].append({'kind': 'event_stage_landing_unresolved'})
        return result, links, report
    winner_chair = seat(winner, 0)
    if not winner_chair:
        report['issues'].append({'kind': 'event_winner_seat_unresolved'})
        return result, links, report

    intro_yaw = podium['yaw']
    host_yaw = face_camera_yaw(host_end, landing, intro_yaw)
    winner_yaw = face_camera_yaw(landing, host_end, axis)
    aisle = _at(stairs, 0, -(stair_length/2+1.33), floor)
    place(host, host_start, intro_yaw, 'event_host_at_podium')
    support(host, stage, 'entire')

    def add(actor, action, begin, end, at, yaw, target=None, **extra):
        tracks.append(dict(subject=actor['id'], action=action, channel=action_channel(action),
                           start=round(duration*begin, 6), end=round(duration*end, 6),
                           position=at[:], yaw=_yaw(yaw), target=target, **extra))

    if INTRO.search(request) and not any(
        row['subject'] == host['id'] and action_channel(row['action'], row.get('bodyPart')) in ('vocal', 'gesture')
        for row in active
    ):
        add(host, 'gesture', .04, .22, host_start, intro_yaw)
    add(winner, 'stand_up', .22, .31, winner['position'], axis)
    add(winner, 'walk', .31, .53, entry, stairs['yaw'], motionPath=[aisle])
    add(winner, 'walk', .53, .75, landing, winner_yaw, stairs['id'],
        motion=dict(reference='absolute', mode='stairs_up', distance=None, evidence=request))
    donor_hand = next((row['hand'] for row in result.get('initialOwnership', [])
                       if row['prop'] == plaque['id']), 'left')
    if plaque['id'] not in held:
        add(host, 'hold', .32, .49, host_start, intro_yaw, plaque['id'], hand=donor_hand, ownership='keep')
    add(host, 'walk', .58, .74, host_end, host_yaw)
    add(host, 'hold', .75, .96, host_end, host_yaw, plaque['id'], hand=donor_hand, ownership='keep')
    add(winner, 'hold', .79, .99, landing, winner_yaw, plaque['id'], hand='right', ownership='transfer')
    tracks.sort(key=lambda row: row['start'])
    if len(result['scenes']) == 1 and not FIXED_CAMERA.search(request):
        camera = result['scenes'][0]['camera']
        if camera['movement'] == 'locked' and camera['framing'] in ('wide', 'full'):
            camera.update(movement='track', focus=[host['id'], winner['id']])
            if not re.search(r'카메라.{0,24}(?:정면|측면|후면|각도|앵글)|\b(?:front|side|rear) camera\b',
                             request,re.I):
                # The approach is on the stage's negative-depth side; favor that
                # side so the screen behind the stage cannot cover the stairs.
                audience_side = _yaw(157-axis)
                camera.update(azimuth=audience_side,end_azimuth=audience_side,
                              elevation=max(20,camera['elevation']))

    report['changes'].append({'id': winner['id'], 'reason': 'event_aisle_stairs_and_award_handover',
                              'seat': winner_chair['id'], 'plaque': plaque['id']})
    return result, links, report
