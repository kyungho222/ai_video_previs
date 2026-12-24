"""Independent source requirements and checks before Blender materialization."""
import math
import re

from ..resources.scene_props import scene_prop_key
from ..scene.scene_intent import source_scene_sections


_EXTERIOR_VIEW = re.compile(
    r'창\s*(?:밖|너머)|(?:through|beyond|out of) (?:the )?window', re.I)
_VIEW = re.compile(r'보이|보여|바라|풍경|팬|향해|film|view|look|pan|show', re.I)
_VERTICAL = re.compile(
    r'공중|계단|경사|층간|층으로|단차|높이|airborne|stairs?|ramp|elevated|upper floor', re.I)


def spatial_source_requirements(source, objects, mentions):
    requirements = []
    for card, section in enumerate(source_scene_sections(source) or [{'text': source}]):
        text = section['text']
        if _EXTERIOR_VIEW.search(text) and _VIEW.search(text):
            requirements.append({'kind': 'exterior_window_view', 'card': card})
        for obj in objects:
            if (obj.get('role') in ('walkway', 'path') or scene_prop_key(obj) in ('walkway', 'path')) and mentions(text, obj):
                requirements.append({'kind': 'walkable_surface', 'card': card, 'objectId': obj['id']})
    return requirements


def check_space_before_blender(job, plan, source):
    from ..scene.scene_execution_links import _mentions_entity
    from ..scene.scene_relations import source_has_coordinates

    geometry = plan.get('spatialContext', {}).get('setGeometry') or {}
    subjects = {row['id']: row for row in plan['subjects']}
    spatial = job.get('spatialImplementation') or {}
    requirements = spatial_source_requirements(source, plan['subjects'], _mentions_entity)
    for row in job.get('sourceSpatialRequirements', ()):
        if row not in requirements:
            requirements.append(row)
    checks = []
    def mark(kind, status, **details):
        checks.append({'kind': kind, 'status': status, **details})

    exterior = {row['id'] for row in geometry.get('areas', ()) if row['kind'] == 'exterior'}
    environment_areas = {row['area'] for row in (*geometry.get('environment', ()),
                                                 *geometry.get('environmentRefs', ()))}
    linked_exterior = {row['area'] for row in geometry.get('camera', ()) if row['area'] in exterior}
    window_links = [row for row in spatial.get('openings', ()) if row.get('kind') == 'window']
    for required in requirements:
        if required['kind'] == 'exterior_window_view':
            planned = any(row['sourceCard'] == required['card'] and row['area'] in linked_exterior & environment_areas
                          for row in geometry.get('camera', ()))
            status = 'planned' if window_links and planned else 'unverified'
        else:
            status = 'planned' if required['objectId'] in subjects else 'missing'
        mark(required['kind'], status, sourceCard=required['card'], objectId=required.get('objectId'))
    floor = geometry.get('floorBounds')
    cards = source_scene_sections(source) or [{'text': source}]
    for ident, actor in subjects.items():
        if actor['kind'] != 'human':
            continue
        x, y, z = actor['position']
        initial = actor.get('initialState') or {}
        support = initial.get('supportTarget')
        if support:
            mark('initial_support', 'planned' if support in subjects else 'missing', subject=ident, target=support)
        has_walk = any(row['subject'] == ident and row['action'] in ('walk','run') for row in plan['tracks'])
        evidence = bool(_VERTICAL.search(cards[0]['text']) or source_has_coordinates(source, actor['position'], source))
        mark('initial_position', 'planned' if floor and floor[0] <= x <= floor[2] and floor[1] <= y <= floor[3] else 'unverified',
             subject=ident, position=[x,y,z])
        if has_walk and not support and z > .20 and not evidence:
            mark('walking_ground', 'unverified', subject=ident, height=z)
    for track in plan['tracks']:
        if track['action'] in ('sit','stand_up','walk','run','move'):
            target = track.get('target')
            expected = track['action'] == 'sit' and not track.get('floorSeat')
            status = 'missing' if target and target not in subjects else 'unverified' if expected and not target else 'planned'
            mark('support_or_destination', status, subject=track['subject'], target=target,
                 action=track['action'], time=track['start'])
    for index, shot in enumerate(plan['scenes']):
        target_ids = shot['camera']['focus']
        scenery = any(row['sourceCard'] == shot.get('sourceCard', index) for row in geometry.get('camera', ()))
        mark('camera_target', 'planned' if scenery or target_ids and all(i in subjects for i in target_ids) else 'missing',
             shot=index, targets=target_ids)
    for row in geometry.get('camera', ()):
        distance = math.dist(row['origin'], row['target'])
        mark('camera_travel', 'planned' if distance > .2 else 'missing', sourceCard=row['sourceCard'], distance=round(distance, 3))
    for row in spatial.get('issues', ()):
        mark(row['kind'], 'unverified', details=row)
    job['spatialPreflight'] = {'status': 'issues_found' if any(r['status'] != 'planned' for r in checks) else 'planned',
                               'requirements': requirements, 'checks': checks}
    return [row for row in checks if row['status'] == 'missing']


def reconcile_room_references(topology, semantic):
    """Resolve equivalent area IDs when room labels uniquely establish identity."""
    rooms = topology.get('rooms', ())
    actual_ids = {row['id'] for row in rooms}
    def key(label):
        return re.sub(r'[^\w]|_', '', label.casefold())
    alias = {}
    for area in semantic.get('areas', ()):
        matches = [room['id'] for room in rooms if key(room['label']) == key(area['label'])]
        if area['id'] not in actual_ids and len(matches) == 1:
            alias[area['id']] = matches[0]
    return {**topology, 'connections': [
        {**link, 'from': alias.get(link['from'], link['from']), 'to': alias.get(link['to'], link['to'])}
        for link in topology['connections']]}
