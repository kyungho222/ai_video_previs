"""Block café service with the existing support, locomotion and grip contracts."""
from copy import deepcopy
import math
import re

from .prop_layout import placement_basis
from .resources.scene_motion import face_camera_yaw
from .resources.scene_props import scene_geometry_base, scene_prop_key
from .scene_contract import SCENE_SCHEMA, action_channel
from .scene_relations import source_has_coordinates
from .scene_state import _support_contains, support_top

CAFE = re.compile(r'카페|커피숍|\b(?:caf[eé]|coffee shop)\b', re.I)
STAFF = re.compile(r'직원|바리스타|점원|\b(?:staff|barista|server)\b', re.I)
GUEST = re.compile(r'손님|고객|\b(?:guest|customer)\b', re.I)
SERVICE = re.compile(r'이동|걸어|다가|\b(?:walk|move|approach)', re.I)
SET_DOWN = re.compile(r'내려\s*놓|놓아\s*주|\b(?:set|put)s?\s+(?:the cup\s+)?down\b', re.I)
PICK_UP = re.compile(r'집어\s*(?:들|든|올)|들어\s*올|\bpicks?\s+(?:up|the cup up)\b', re.I)
MOVEMENT = {'walk', 'move', 'run'}
COUNTER_ITEMS = {'coffee_machine': (-.56, .03), 'tray': (0, .04), 'cake_display': (.67, -.03)}


def _xy(anchor, x, y):
    angle = math.radians(anchor['yaw'])
    c, s = math.cos(angle), math.sin(angle)
    return [anchor['position'][0] + c*x - s*y, anchor['position'][1] + s*x + c*y]


def prepare_cafe_layout(design, relations, request, generated):
    report = {'changes': [], 'issues': [], 'aiCalls': 0}
    if not CAFE.search(request):
        return design, relations, report
    result, links = deepcopy(design), deepcopy(relations)
    subjects, tracks = result['subjects'], result['tracks']
    actors = [obj for obj in subjects if obj['kind'] == 'human']
    props = {}
    for obj in subjects:
        if obj['kind'] == 'prop':
            props.setdefault(scene_prop_key(obj['label']), []).append(obj)

    def unique(rows):
        return rows[0] if len(rows) == 1 else None

    counter = unique(props.get('counter', []))
    table = unique(props.get('table', []))
    if not counter or not table:
        return result, links, report
    has_coordinates = any(source_has_coordinates(request, row['position'], request) for row in subjects)
    authored_props = {link['subject'] for link in links}
    moving = {track['subject'] for track in tracks if track['action'] != 'idle'}
    held = {entry['prop'] for entry in result.get('initialOwnership', [])}
    movable = set(generated) - authored_props - moving - held

    def place(obj, position, yaw, reason):
        if obj['position'] != position or obj['yaw'] != yaw:
            obj.update(position=position, yaw=yaw)
            report['changes'].append({'id': obj['id'], 'reason': reason, 'position': position})

    def support(obj, surface, x, y):
        if obj['id'] in authored_props | moving | held or obj.get('geometryLocked'):
            return
        z = support_top(surface) - scene_geometry_base(obj)
        if obj['id'] in movable or not _support_contains(surface,obj['position']) or abs(z-obj['position'][2]) > .08:
            place(obj, [*_xy(surface,x,y), z], surface['yaw'], 'cafe_surface_placement')
        links.append({'subject': obj['id'], 'target': surface['id'], 'kind': 'supported_by',
                      'scope': 'initial', 'referenceFrame': 'world', 'evidence': request})

    if not has_coordinates:
        basis = placement_basis(result)
        if table['id'] in movable:
            center = [basis['center']*r + basis['centerDepth']*d for r,d in zip(basis['right'],basis['depth'])]
            place(table, [*center, 0], basis['yaw'], 'cafe_seating_zone')
        if counter['id'] in movable:
            x = -(table['size'][0]+counter['size'][0])/2 - 1.05
            place(counter, [*_xy(table,x,-1.5), table['position'][2]], table['yaw'], 'cafe_service_zone')
        for key, (x,y) in COUNTER_ITEMS.items():
            item = unique(props.get(key, []))
            if item and item['id'] in movable:
                support(item, counter, counter['size'][0]*x/2, counter['size'][1]*y)
        napkin = unique(props.get('napkin', []))
        if napkin and napkin['id'] in movable:
            support(napkin, table, table['size'][0]*.29, table['size'][1]*.12)
        for key, anchor, x, y, z in (
            ('chair',table,table['size'][0]/2+.3,-table['size'][1]/2-.30,0),
            ('door',table,table['size'][0]/2+1.65,-2.5,0),
            ('menu_board',counter,0,-counter['size'][1]/2,support_top(counter)+.6),
        ):
            obj = unique(props.get(key, []))
            if obj and obj['id'] in movable:
                place(obj,[*_xy(anchor,x,y),z],anchor['yaw'],'cafe_zone_fixture')

    if not all(pattern.search(request) for pattern in (SERVICE, SET_DOWN, PICK_UP)):
        return result, links, report
    staff = unique([obj for obj in actors if STAFF.search(obj['label'])])
    guest = unique([obj for obj in actors if GUEST.search(obj['label'])])
    cups = props.get('cup', [])
    cup = unique(cups)
    if not staff or not guest or staff is guest or not cup:
        report['issues'].append({'kind': 'cafe_service_reference_unresolved'})
        return result, links, report

    cup_tracks = [track for track in tracks if track.get('target') == cup['id']]
    release = unique([t for t in cup_tracks if t['subject']==staff['id'] and t.get('ownership')=='release'])
    if release and release.get('releaseTarget') is None:
        release['releaseTarget'] = table['id']
        report['changes'].append({'id': cup['id'], 'reason': 'cafe_release_surface_restored'})
    if cup['id'] in held | moving or cup_tracks or has_coordinates:
        return result, links, report

    staff_id, guest_id = staff['id'], guest['id']
    duration = result['scenes'][-1]['end']
    if (duration < 4 or len(tracks)+9 > SCENE_SCHEMA['properties']['tracks']['maxItems']
            or re.search(r'\d(?:\.\d+)?\s*(?:초|seconds?\b)',request,re.I)
            or any(t['subject'] in (staff_id,guest_id) and
                   t.get('channel',action_channel(t['action'],t.get('bodyPart'))) in ('movement','posture','gesture')
                   for t in tracks)
            or any(obj['id'] in authored_props or obj.get('initialState') for obj in (staff,guest))):
        report['issues'].append({'kind': 'cafe_service_timeline_not_inferred'})
        return result, links, report

    staff_x = -min(counter['size'][0]*.36, .72)
    start_xy = _xy(counter,staff_x,counter['size'][1]/2+.34)
    serve_xy = _xy(table,0,table['size'][1]/2+.32)
    guest_xy = _xy(table,0,-table['size'][1]/2-.22)
    staff_start, serve, receive = ([*xy,obj['position'][2]] for xy,obj in
                                  ((start_xy,staff),(serve_xy,staff),(guest_xy,guest)))
    cup_xy = _xy(counter,staff_x,counter['size'][1]*.34)
    staff_yaw = face_camera_yaw(staff_start,cup_xy,staff['yaw'])
    serve_yaw = face_camera_yaw(serve,table['position'],staff['yaw'])
    clear_service = [*_xy(table,max(.8,table['size'][0]/2),table['size'][1]/2+.32),serve[2]]
    guest_yaw = face_camera_yaw(receive,table['position'],guest['yaw'])
    place(staff,staff_start,staff_yaw,'cafe_staff_start')
    place(guest,receive,guest_yaw,'cafe_customer_position')
    support(cup,counter,staff_x,counter['size'][1]*.34)

    def track(actor, action, start, end, pos, yaw, target=None, **extra):
        return {'subject':actor,'action':action,'channel':action_channel(action),
                'start':start*duration,'end':end*duration,'position':pos,'yaw':yaw,
                'target':target, **extra}

    hand = {'target':cup['id'],'hand':'right'}
    machine = unique(props.get('coffee_machine', []))
    if machine and re.search(r'커피.{0,12}준비|prepare.{0,12}coffee',request,re.I):
        tracks.append(track(staff_id,'reach',0,.09,staff_start,staff_yaw,target=machine['id'],hand='right'))
    tracks.extend([
        track(staff_id,'bend',.09,.31,staff_start,staff_yaw),
        track(staff_id,'hold',.09,.62,staff_start,staff_yaw,ownership='keep',**hand),
        track(staff_id,'walk',.31,.62,serve,serve_yaw),
        track(staff_id,'bend',.62,.78,serve,serve_yaw),
        track(staff_id,'hold',.62,.78,serve,serve_yaw,ownership='release',releaseTarget=table['id'],**hand),
        track(staff_id,'move',.785,.90,clear_service,serve_yaw,
              motion={'mode':'sideways','reference':'absolute','distance':None,'evidence':None}),
        track(guest_id,'bend',.82,.95,receive,guest_yaw),
        track(guest_id,'hold',.82,1,receive,guest_yaw,ownership='keep',target=cup['id'],hand='left'),
    ])
    tracks.sort(key=lambda t:t['start'])
    report['changes'].append({'id':cup['id'],'reason':'cafe_carry_place_pickup','surface':table['id']})
    return result, links, report
