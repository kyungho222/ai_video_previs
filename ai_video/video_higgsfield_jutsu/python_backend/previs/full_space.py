from copy import deepcopy
import json
import math
from pathlib import Path
import re


FULL_SPACE_VERSION = 22

KINDS = {
    'tree': ('cylinder', (.25, .25, 1.6), (.32, .20, .12), 'canopy'),
    'plant': ('sphere', (.55, .55, .65), (.23, .51, .23), None),
    'flowers': ('sphere', (.55, .55, .3), (.84, .27, .45), None),
    'furniture': ('box', (1.05, .48, .75), (.55, .36, .22), None),
    'architecture': ('box', (.25, .25, 2.25), (.65, .65, .6), None),
    'surface': ('box', (1.4, .9, .025), (.47, .36, .29), None),
    'light': ('sphere', (.28, .28, .4), (.95, .83, .49), None),
    'decor': ('box', (.36, .25, .35), (.43, .48, .51), None),
}


def spatial_schema(*, strict=False):
    from ..scene.scene_contract import TEXT, array, obj

    def choice(*values):
        return {'type': 'string', 'enum': list(values)}

    def rows(properties, limit):
        return {**array(obj(properties)), 'maxItems': limit}

    schema = obj({
        'areas': rows({'id': TEXT, 'label': TEXT, 'kind': choice('interior', 'exterior'),
                       'sourceQuote': TEXT, 'imageId': TEXT}, 8),
        'openings': rows({'from': TEXT, 'to': TEXT, 'kind': choice('window', 'door', 'open'),
                          'objectId': TEXT, 'sourceQuote': TEXT}, 16),
        'environment': rows({'id': TEXT, 'label': TEXT, 'area': TEXT, 'kind': choice(*KINDS),
                             'placement': choice('left', 'right', 'back', 'center', 'edge'),
                             'sourceQuote': TEXT, 'imageId': TEXT, 'objectId': TEXT}, 64),
        'shots': rows({'sourceCard': {'type': 'integer'}, 'area': TEXT, 'targetId': TEXT,
                       'mode': choice('pan_to_space', 'environment_only'), 'sourceQuote': TEXT}, 40),
    })
    if not strict:
        schema['properties']['environment']['items']['required'].remove('objectId')
    return schema


def _implicit_room_wall(row, area, walls, source, referenced):
    """Existing room boundaries satisfy generic walls inferred from an interior."""
    return (area['kind'] == 'interior' and bool(walls) and not referenced
            and row['kind'] == 'architecture' and not row.get('imageId') and not row.get('objectId')
            and re.search(r'(?:벽면|벽체|벽$|\bwall\b)', row['label'], re.I) is not None
            and not re.search(r'벽|칸막이|\b(?:wall|partition)\b', source, re.I))


def _open_work_zone(area, source):
    from ..resources.scene_props import scene_prop_key

    label, quote = area['label'].strip(), area['sourceQuote']
    if not quote or quote not in source:
        return False
    # A separated corridor still requires its own traversable topology.
    anchor = re.fullmatch(r'(.+?)\s+(?:주변|근처|곁|옆|앞|뒤|양옆|구역)', label)
    if anchor and scene_prop_key(anchor[1]):
        reference = anchor[1]
    elif re.fullmatch(r'(?:이동\s*통로|통로|작업\s*구역|대기\s*구역|대기선|이동로|'
                      r'aisle|lane|work zone|waiting area|queue line)', label, re.I):
        reference = label
    else:
        return False
    if reference not in quote:
        return False
    related = [sentence for sentence in re.split(r'[.!?\n]', source) if reference in sentence]
    if any(re.search(r'별도|독립|다른\s*(?:방|공간)|벽|출입구|게이트|문을\s*(?:열|통과)|'
                     r'복도|계단|이어(?:진|지|서)|다른\s*층|'
                     r'\b(?:separate|door|wall|hallway|stairs|leads?\s+to)\b', line, re.I)
           for line in related):
        return False
    return bool(re.search(re.escape(reference) + r'(?:의|에서|에|을|를)?\s*'
                          r'(?:양쪽|양편|양옆|한쪽|옆|곁|주변|근처|가운데|바깥|앞|뒤)'
                          r'|\b(?:side|edge|middle|outside)\s+(?:of\s+)?(?:the\s+)?'
                          + re.escape(reference) + r'\b', quote, re.I))


def _registered_zone_anchor(area, source, objects):
    """Infer an open subarea from a unique registered prop and a literal relation."""
    from ..scene.scene_relations import object_reference_candidates
    from ..scenario.sections import mask_dialogue

    label = area['label'].strip()
    match = re.fullmatch(r'(.+?)\s*(?:주변|근처|곁|옆|앞|뒤|양옆|구역)', label)
    if not match:
        match = re.fullmatch(r'(?:around|near|beside)\s+(?:the\s+)?(.+)', label, re.I)
    if not match:
        return None
    reference = match[1].strip()
    ids = object_reference_candidates(objects, reference, kind='prop')
    if len(ids) != 1:
        return None
    ident = next(iter(ids))
    prop = next(row for row in objects if row['id'] == ident)
    names = '|'.join(re.escape(name) for name in {prop['label'], reference})
    relation = re.compile(
        r'(?:' + names + r')\s*(?:의\s*)?(?:주변|근처|곁|옆|앞|뒤|양쪽|양옆|위(?:에|로)|상판)'
        r'|\b(?:around|near|beside|by|on(?: top of)?)\s+(?:the\s+)?(?:' + names + r')\b', re.I)
    boundary = re.compile(
        r'별도|독립|다른\s*(?:방|공간|층)|건너편\s*(?:방|공간)|벽|칸막이|출입구|출입문|'
        r'문을\s*(?:열|통과)|복도|계단|이어(?:진|지|서)|'
        r'\b(?:separate|another room|door|wall|partition|hallway|stairs|leads?\s+to)\b', re.I)
    related = [line for line in re.split(r'[.!?。\n]+', mask_dialogue(source))
               if re.search(names, line, re.I)]
    if any(boundary.search(line) for line in related):
        return None
    return next(((ident, line.strip()) for line in related if relation.search(line)), None)


def normalize_spatial_design(proposal, job):
    """Project model output onto the execution contract and retain discarded evidence."""
    from ..scene.contract_validation import contract_issues
    from ..scene.scene_intent import source_scene_sections
    from .space_prototype.space import identifier

    if not isinstance(proposal, dict):
        return {}
    schema = spatial_schema()
    properties = schema['properties']
    evidence = {key: deepcopy(value) for key, value in proposal.items() if key not in properties}
    defaults = {'sourceQuote': '', 'imageId': '', 'objectId': '', 'targetId': ''}
    normalized, issues = {}, []
    source = job.get('scenePrompt') or job.get('request', '')
    cards = source_scene_sections(source)
    for group, spec in properties.items():
        source = proposal.get(group, [])
        normalized[group] = rows = []
        if not isinstance(source, list):
            issues.append({'kind': 'spatial_collection_skipped', 'path': group, 'reason': 'expected array'})
            continue
        row_spec = spec['items']
        fields = row_spec['properties']
        seen = set()
        for index, raw in enumerate(source):
            path = f'{group}[{index}]'
            if not isinstance(raw, dict) or len(rows) >= spec['maxItems']:
                reason = 'expected object' if not isinstance(raw, dict) else 'array limit'
                issues.append({'kind': 'spatial_record_skipped', 'path': path, 'reason': reason})
                continue
            row = {}
            for key, value in raw.items():
                where = f'{path}.{key}'
                if key not in fields:
                    evidence[where] = deepcopy(value)
                elif not contract_issues(value, fields[key]):
                    row[key] = deepcopy(value)
                else:
                    evidence[where] = deepcopy(value)
            for key in defaults.keys() & fields.keys():
                row.setdefault(key, defaults[key])
            if group == 'environment':
                row.setdefault('placement', 'center')
            if group == 'shots' and 'sourceCard' not in row and row['sourceQuote']:
                matches = [index for index, card in enumerate(cards) if row['sourceQuote'] in card['text']]
                if len(matches) == 1:
                    row['sourceCard'] = matches[0]
            problems = contract_issues(row, row_spec, path)
            ident = row.get('id')
            if problems or ('id' in fields and (not ident or not identifier(ident) or ident in seen)):
                issues.append({'kind': 'spatial_record_skipped', 'path': path,
                               'reason': [item['path'] for item in problems] or 'invalid or duplicate ID'})
                continue
            if ident:
                seen.add(ident)
            rows.append(row)

    source_text = job.get('scenePrompt') or job.get('request', '')
    exterior_place = re.compile(r'거리|도로|골목|광장|\b(?:street|road|alley|square)\b', re.I)
    open_air = re.compile(r'실외|야외|눈(?:이)?\s*내리|비(?:가)?\s*내리|\b(?:outdoor|open.air|snowing|raining)\b', re.I)
    indoor = re.compile(r'실내|건물\s*안|세트장|\b(?:indoor|interior|stage)\b', re.I)
    for row in normalized['areas']:
        label = row['label']
        if row['kind'] != 'interior' or not exterior_place.search(label) or indoor.search(label):
            continue
        proofs = [line.strip() for line in source_text.splitlines() if label in line
                  and open_air.search(line) and not indoor.search(line)]
        if proofs and not any(label in line and indoor.search(line) for line in source_text.splitlines()):
            evidence[f"areaKind:{row['id']}"] = {'before': row['kind'], 'after': 'exterior', 'sourceQuote': proofs[0]}
            row['kind'] = 'exterior'
    interior = [row for row in normalized['areas'] if row['kind'] == 'interior']
    linked = {row[key] for row in normalized['openings'] for key in ('from', 'to')}
    topology = job.get('autoSpatialStage')
    if isinstance(topology, dict) and isinstance(topology.get('connections'), list):
        connected_ids = {value for row in topology['connections'] if isinstance(row, dict)
                         for key in ('from', 'to') if isinstance(value := row.get(key), str)}
        linked.update(connected_ids)
        if isinstance(topology.get('rooms'), list):
            connected_labels = {row['label'] for row in topology['rooms'] if isinstance(row, dict)
                                and isinstance(row.get('id'), str) and row['id'] in connected_ids
                                and isinstance(row.get('label'), str)}
            linked.update(row['id'] for row in interior if row['label'] in connected_labels)
    registry = (job.get('objectRegistry') or {}).get('objects', ())
    subareas = {}
    for row in interior:
        if row['id'] in linked or row['imageId']:
            continue
        anchor = _registered_zone_anchor(row, source_text, registry)
        if anchor or _open_work_zone(row, source_text):
            subareas[row['id']] = (row, anchor)
    rooms = [row for row in interior if row['id'] not in subareas]
    room_ids = {row['id'] for row in rooms}
    merged = {}
    for key, (row, anchor) in subareas.items():
        if anchor:
            object_id, quote = anchor
            parents = {room['id'] for room in rooms if room['label'] in quote}
            parents.update(item['area'] for item in normalized['environment']
                           if item['objectId'] == object_id and item['area'] in room_ids)
        else:
            parents = set()
        if not parents and len(rooms) == 1:
            parents = room_ids
        if len(parents) == 1:
            merged[key] = {**row, 'parentArea': next(iter(parents))}
            if anchor:
                merged[key].update(anchorObjectId=object_id, resolvedSourceQuote=quote)
    if merged:
        for group in ('environment', 'shots'):
            for row in normalized[group]:
                if row['area'] in merged:
                    row['area'] = merged[row['area']]['parentArea']
        normalized['areas'] = [row for row in normalized['areas'] if row['id'] not in merged]
        evidence['openWorkZones'] = merged

    areas = {row['id'] for row in normalized['areas']}
    for group, keys in (('openings', ('from', 'to')), ('environment', ('area',)), ('shots', ('area',))):
        retained = []
        for row in normalized[group]:
            missing = [key for key in keys if row[key] not in areas and not (key == 'to' and row[key] == '')]
            if missing:
                issues.append({'kind': 'spatial_reference_skipped', 'path': group,
                               'fields': {key: row[key] for key in missing}, 'record': row})
            else:
                retained.append(row)
        normalized[group] = retained
    diagnostic = job.setdefault('spatialInputNormalization', {'metadata': {}, 'issues': []})
    diagnostic['metadata'].update(evidence)
    diagnostic['issues'].extend(item for item in issues if item not in diagnostic['issues'])
    return normalized


SPATIAL_INSTRUCTIONS = '''
Before planning action beats, populate spatialDesign with one stable area per distinct space, both interior
and visible exterior. Include all major background features, including static furnishings and outdoor features
even if nobody interacts with them. Give trees, shrubs and flowers separate entries when requested.
An aisle, queue or work zone inside one room is relative staging, not a separate interior area.
Do not duplicate cast. When a registered prop also forms the environment, include its exact objectId
to assign both roles to the same entity; use an empty objectId for distinct new items. Put features in environment
with relative placement only. Do not repeat the same area or object per scene. Reuse registered IDs in opening.objectId for
interacted-with doors and windows. An exterior visible through a window is a separate area linked by a window,
not a doorway. Include source quotes copied verbatim in the original language. Use imageId only for features
recognizable in the attached background image with that ID. For inferred rows use empty evidence fields.
For an explicitly requested pan toward an exterior or a shot showing only the setting, supply the sourceCard
(zero-based) and destination area in spatialDesign.shots with the exact source quote. Omit ordinary actor shots
from this array. targetId can name an environment ID or be empty to frame the whole area. Keep interaction choreography in the declared action fields and do not insert
environment IDs into the action-level camera focus. Use simple IDs. Return no coordinate or size estimates for
environment; Python will lay out the area. If people actually cross between multiple interiors, also fill
connectedStage so the existing walk path can be verified; otherwise keep its arrays empty.
Use path_follow for movement along a path surface, within_area for movement within a region, around_object for
movement around a fixture, and follow/alongside for a person. Keep the registered ID and cite the action.
Distinguish cuts between viewpoints from tracking, horizontal pans, vertical tilts, dolly (push or pull)
and orbits inside a shot. Use end_elevation only for a tilt and preserve the intended vertical direction.
'''


async def background_parts(job):
    import asyncio
    from ..spatial.spatial_guides import image_data_url

    backgrounds = [asset for asset in job.get('previsCharacterAssets', ()) if asset.get('role') == 'background']
    parts, entries = [], []
    asset_paths = job.get('previsBackgroundAssetPaths', {})
    for asset in backgrounds:
        path = asset_paths.get(asset['id'])
        try:
            if not path or not Path(path).is_file():
                raise FileNotFoundError
            encoded = await asyncio.to_thread(image_data_url, path, 768)
        except (OSError, ValueError):
            entries.append({'id': asset['id'], 'status': 'unavailable'})
            continue
        entries.append({'id': asset['id'], 'status': 'submitted'})
        parts.extend([{'type': 'input_text', 'text': 'Background image ID: ' + asset['id']},
                      {'type': 'input_image', 'image_url': encoded}])
    job['spatialBackgroundImages'] = entries
    return parts


async def repair_environment_group(request, model, proposal, source, job):
    import httpx
    from ..scene.contract_validation import contract_issues
    from ..scene.scene_response_adapter import extract_scene_object
    from ..scene.scene_contract import obj

    if contract_issues(proposal, spatial_schema()) or job.get('spatialEnvironmentRepair'):
        return proposal
    entries = [row for row in proposal['environment'] if row['kind'] in ('plant', 'decor', 'furniture')
               and re.search(r'(?:과|와)\s|\band\b|[,·]', row['label'], re.I)
               and row['sourceQuote'] and row['sourceQuote'] in source]
    if len(entries) != 1:
        return proposal
    original = entries[0]
    schema = obj({'environment': {**spatial_schema(strict=True)['properties']['environment'], 'minItems':2,'maxItems':5}})
    body = {'model':model, 'max_output_tokens':1200,
            'instructions':'Split only the supplied compound environment entry into the different physical '
                           'objects explicitly present in its sourceQuote. Keep area and sourceQuote exactly '
                           'the same. Use unique IDs and existing categories. If they cannot be split, give an empty array.',
            'input':[{'role':'user','content':json.dumps(original, ensure_ascii=False)}],
            'text':{'format':{'type':'json_schema','name':'previs_environment_group','strict':True,'schema':schema}}}
    record = job.setdefault('spatialEnvironmentRepair', {'target':original['id'],'status':'requested'})
    try:
        response = await request('responses',body,stage_label='previs_spatial_environment_repair')
        value = extract_scene_object(response)
        if contract_issues(value,schema):
            raise ValueError('invalid_environment_repair')
        rows = value['environment']
        if any(row['area']!=original['area'] or row['sourceQuote']!=original['sourceQuote'] for row in rows):
            raise ValueError('environment_repair_changed_evidence')
        existing = {row['id'] for row in proposal['environment'] if row is not original}
        if len({row['id'] for row in rows}) != len(rows) or existing.intersection(row['id'] for row in rows):
            raise ValueError('environment_repair_duplicate_id')
    except (ValueError, RuntimeError, OSError, TimeoutError, KeyError, TypeError, httpx.HTTPError) as error:
        record.update(status='unverified',reason=type(error).__name__)
        return proposal
    replacement = {**proposal,
                   'environment':[item for row in proposal['environment'] for item in (rows if row is original else [row])],
                   'shots':[{**row,'targetId':''} if row['targetId']==original['id'] else row for row in proposal['shots']]}
    record.update(status='applied', ids=[row['id'] for row in rows])
    return replacement


def _evidence(row, source, images):
    quote = row.get('sourceQuote', '').strip()
    image = row.get('imageId', '')
    return {'source': 'image_observed' if image in images else 'source_explicit' if quote and quote in source else 'inferred',
            'sourceQuote': quote if quote in source else '',
            'imageId': image if image in images else ''}


def _box(left, bottom, right, top):
    return [round(a, 4) for a in (left, bottom, right, top)]


def _walls(rect, height, omit=()):
    x, y, a, b = rect
    for side, wall in {'west': [x-.06,y,x+.06,b], 'east': [a-.06,y,a+.06,b],
                       'south': [x,y-.06,a,y+.06], 'north': [x,b-.06,a,b+.06]}.items():
        if side not in omit:
            yield {'rect': wall, 'height': height}


def _place_static_objects(center, size, bounds, occupied, travel):
    from .space_prototype.space import crosses

    half_x, half_y = size[0]/2+.10, size[1]/2+.10
    left,bottom,right,top = bounds
    candidates = [center]
    candidates.extend((left+(right-left)*i/8,bottom+(top-bottom)*j/8)
                      for i in range(1,8) for j in range(1,8))
    for x,y in sorted(candidates, key=lambda point: math.dist(point, center)):
        footprint = (x-half_x,y-half_y,x+half_x,y+half_y)
        a,b,c,d = footprint
        if not (left<=a and bottom<=b and c<=right and d<=top):
            continue
        if any(max(a,box[0]) < min(c,box[2]) and max(b,box[1]) < min(d,box[3]) for box in occupied):
            continue
        clearance = (a-.28,b-.28,c+.28,d+.28)
        if any(crosses(start,end,clearance) for start,end in travel):
            continue
        occupied.append(footprint)
        return x,y
    return None


def _gaze_only_window_areas(proposal, source):
    from .spatial_coverage import _WINDOW, _WINDOW_SCENERY, source_coverage
    import re

    if any(row['kind'] == 'window_view' for row in source_coverage(source)):
        return set()
    used = {row['area'] for group in ('environment', 'shots') for row in proposal[group]}
    unused = set()
    for area in proposal['areas']:
        quote = area['sourceQuote']
        if (area['kind'] != 'exterior' or area['id'] in used or area['imageId']
                or not quote or quote not in source or not _WINDOW.search(quote)
                or _WINDOW_SCENERY.search(quote)
                or not re.search(r'바라|쳐다|시선|\b(?:look|gaze)\w*\b', quote, re.I)):
            continue
        links = [row for row in proposal['openings'] if area['id'] in (row['from'], row['to'])]
        if links and all(row['kind'] == 'window' and row['to'] == area['id'] for row in links):
            unused.add(area['id'])
    return unused


def compile_spatial_design(job, plan, space, topology, *, prepare_camera=None):
    from ..resources.scene_props import scene_prop_key
    from .space_prototype.space import physical_set_geometry, identifier

    proposal = normalize_spatial_design(job.get('spatialDesignForExecution') or job.get('spatialRawDesign'), job)
    normalization = job.get('spatialInputNormalization') or {}
    report = job.setdefault('spatialImplementation', {})
    report.update(status='incomplete', issues=list(normalization.get('issues', ())),
                  inputNormalization=deepcopy(normalization))
    areas = {row['id']: row for row in proposal.get('areas', ())}
    if not areas:
        raise ValueError('실행 가능한 공간 설계가 없습니다.')
    source = job.get('scenePrompt') or job.get('request', '')
    gaze_only = _gaze_only_window_areas(proposal, source)
    if areas.keys() - gaze_only and gaze_only:
        proposal = {**proposal, 'openings': [row for row in proposal['openings'] if row['to'] not in gaze_only]}
        for key in gaze_only:
            del areas[key]
        report['gazeOnlyAreas'] = sorted(gaze_only)
    images = {row['id'] for row in job.get('spatialBackgroundImages', ()) if row['status'] == 'submitted'}
    primary = next((key for key, row in areas.items() if row['kind'] == 'interior'), next(iter(areas)))
    room_bounds = {}
    connected_rects = space.get('roomBounds', {})
    proposed_rooms = (job.get('spatialTopologyInferred') or job.get('autoSpatialStage') or {}).get('rooms', ())
    for key,row in areas.items():
        if key in connected_rects:
            room_bounds[key] = connected_rects[key][:]
            continue
        peers = [candidate['id'] for candidate in proposed_rooms
                 if candidate.get('label') == row['label'] and candidate.get('id') in connected_rects]
        if len(peers) == 1:
            room_bounds[key] = connected_rects[peers[0]][:]
    registered = {row['id']: row for row in plan['subjects']}
    left, bottom, right, top = space['bounds']
    if primary not in room_bounds:
        wide_focus = max((sum(registered.get(ident, {}).get('kind') == 'human'
                              for ident in shot['camera']['focus']) for shot in plan['scenes']
                          if shot['camera'].get('framing') == 'wide'), default=0)
        margin = 1 + min(.9, .18 * max(0, wide_focus - 3)) if len(areas) == 1 else 1
        room_bounds[primary] = _box(min(left-margin,-3), min(bottom-margin,-2.5),
                                    max(right+margin,3), max(top+margin,2.5))
    indoor = room_bounds[primary]
    walls = list(space.get('walls', ()))
    openings = list(space.get('openings', ()))
    portals = {}
    issues = report['issues']
    issues.extend({'kind':'spatial_path_unresolved',**row} for row in report.get('movementResolution',())
                  if row['status']=='unresolved')
    if (job.get('spatialEnvironmentRepair') or {}).get('status') == 'unverified':
        issues.append({'kind':'environment_group_unverified','id':job['spatialEnvironmentRepair']['target']})
    if len([a for a in areas.values() if a['kind']=='interior']) > 1 and topology != 'validated':
        skip = {'kind': 'room_connection_unconfirmed', 'status': 'skipped',
                'message': '복수 실내 공간의 연결과 통행 경로가 확인되지 않았습니다.'}
        issues.append(skip)
        report['topologySkip'] = skip
    if areas[primary]['kind'] == 'interior':
        has_partitions = bool(walls)
        for link in proposal['openings']:
            if (link['kind'] != 'window' or link['from'] != primary
                    or link['to'] and (link['to'] not in areas or areas[link['to']]['kind'] != 'exterior')):
                continue
            window = registered.get(link['objectId'])
            if window is None and not link['objectId']:
                options = [row for row in registered.values() if scene_prop_key(row) == 'window']
                window = options[0] if len(options) == 1 else None
            if window is None or scene_prop_key(window) != 'window':
                issues.append({'kind': 'opening_object_unresolved', 'from': link['from'],
                               'to': link['to'], 'objectId': link['objectId']})
                continue
            x, y, z = window['position']
            width, depth, height = window['size']
            if height < depth:
                depth, height = height, depth
            actors = [row['position'] for row in registered.values() if row['kind']=='human']
            actor_x = sum(p[0] for p in actors)/len(actors) if actors else 0
            actor_y = sum(p[1] for p in actors)/len(actors) if actors else 0
            # Use the wall orientation best supported by the positions of the shot subjects.
            axis = int(abs(y-actor_y) > abs(x-actor_x))
            cross = 1-axis
            center = [x,y]
            outward = 1 if center[axis] >= (actor_x,actor_y)[axis] else -1
            endpoints = [track['position'][axis] for track in plan['tracks']
                         if track.get('target') == window['id']
                         and track['action'] in ('walk','run','move','idle')
                         and registered[track['subject']]['kind']=='human']
            if endpoints and not window.get('geometryLocked'):
                clearance = max([.90, *(float((track.get('motion') or {}).get('clearance') or 0)+.10
                                         for track in plan['tracks'] if track.get('target')==window['id'])])
                extent = max(outward*value for value in endpoints) + clearance
                center[axis] = outward * max(extent,outward*center[axis])
            x,y = center
            wall_edge = axis + (2 if outward > 0 else 0)
            if has_partitions:
                exterior = room_bounds.get(link['to'])
                shared = [(ax, edge) for ax in range(2) for edge in (ax, ax + 2)
                          if exterior and abs(indoor[edge] - exterior[ax + (0 if edge == ax + 2 else 2)]) < 1e-5]
                if len(shared) != 1:
                    continue
                axis, wall_edge = shared[0]
                cross = 1 - axis
                outward = 1 if wall_edge == axis + 2 else -1
                center[axis] = indoor[wall_edge]
                width = min(max(width, 1.0), 3.0)
                lower = max(indoor[cross], exterior[cross]) + width / 2 + .14
                upper = min(indoor[cross + 2], exterior[cross + 2]) - width / 2 - .14
                if lower > upper:
                    continue
                candidates = [min(upper, max(lower, center[cross])), lower, upper]
                clear = [value for value in candidates if not any(
                    abs(opening['from'][axis] - center[axis]) < 1e-5
                    and min(opening['from'][cross], opening['to'][cross]) - .10 < value + width / 2
                    and max(opening['from'][cross], opening['to'][cross]) + .10 > value - width / 2
                    for opening in openings)]
                if not clear:
                    continue
                center[cross] = min(clear, key=lambda value: abs(value - center[cross]))
                x, y = center
            else:
                indoor[wall_edge] = center[axis]
            width = min(max(width, 1.0), 3.0)
            low = min(max(z-.15,.55),1.05)
            high = min(low + max(height,1.1),2.65)
            window.update(position=[x,y,low], size=[width,.10,high-low],
                          yaw=90 if axis==0 else 0, geometryLocked=True)
            for track in plan['tracks']:
                if track.get('target') != window['id']:
                    continue
                if track['action'] in ('walk','run','move'):
                    track['yaw'] = (track['yaw']+180)%360-180
                if track['action']=='idle' and any(
                        other['subject']==track['subject'] and other.get('target')==window['id']
                        and other.get('channel')=='gaze' and other['start']<track['end'] and other['end']>track['start']
                        for other in plan['tracks']):
                    px,py,_ = track['position']
                    heading = math.degrees(math.atan2(px-x,y-py))
                    prior = next((row['yaw'] for row in reversed(plan['tracks'])
                                  if row['subject']==track['subject'] and row['end']<=track['start']
                                  and row['action'] in ('walk','run','move','turn') and row.get('bodyPart')!='head'),
                                 track['yaw'])
                    if abs((heading-prior+180)%360-180)>55:
                        track.update(action='turn', bodyPart='body', end=min(track['end'],track['start']+.42),yaw=heading)
            start, end = center[:], center[:]
            start[cross] -= width/2
            end[cross] += width/2
            openings.append({'from': start, 'to': end, 'vertical': [low, high],
                             'kind': link['kind'], 'objectId': window['id'],
                             'fromArea': link['from'], 'toArea': link['to']})
            if not link['to']:
                continue
            outdoor = indoor[:]
            outdoor[axis], outdoor[axis+2] = sorted((center[axis], center[axis]+outward*6))
            outdoor[cross], outdoor[cross+2] = center[cross]-3.6, center[cross]+3.6
            if not has_partitions:
                room_bounds[link['to']] = outdoor
            portals[link['to']] = {'center':center,'axis':axis,'outward':outward,'height':(low+high)/2,
                                  'objectId':window['id']}
            break
        if not has_partitions:
            walls.extend(_walls(indoor, 2.9))
    if areas[primary]['kind']=='exterior':
        from ..scene.scene_execution_links import _mentions_entity
        area_anchors = {key: {row.get('objectId') for row in proposal['environment'] if row['area'] == key}
                        for key in areas}
        for key,row in areas.items():
            if key in room_bounds or row['kind']!='exterior':
                continue
            quote = row['sourceQuote']
            if not quote or quote not in source:
                continue
            anchors = [item for item in registered.values() if item['kind']=='prop'
                       and _mentions_entity(row['label'],item) and _mentions_entity(quote,item)]
            parent_is_named = areas[primary]['label'].casefold() in quote.casefold()
            if parent_is_named:
                declared = [registered[ident] for ident in area_anchors[key] if ident in registered
                            and _mentions_entity(quote, registered[ident])]
                if len(declared) == 1:
                    anchors = declared
            if len(anchors)==1:
                anchor = anchors[0]
                x,y,_ = anchor['position']
                width,depth,_ = anchor['size']
                angle=math.radians(anchor['yaw'])
                c,s=abs(math.cos(angle)),abs(math.sin(angle))
                half_x,half_y=max(1.,(width*c+depth*s)/2),max(1.,(width*s+depth*c)/2)
                rect = _box(x-half_x,y-half_y,x+half_x,y+half_y)
                if parent_is_named:
                    rect = [max(rect[i], indoor[i]) if i < 2 else min(rect[i], indoor[i]) for i in range(4)]
                    if rect[0] >= rect[2] or rect[1] >= rect[3]:
                        continue
                    report.setdefault('subareas', {})[key] = {'parent': primary, 'anchor': anchor['id'],
                                                             'sourceQuote': quote}
                room_bounds[key] = rect
    from .exterior_route import place_exterior_dead_end

    exterior_route = place_exterior_dead_end(proposal, areas, room_bounds, primary, plan,
                                             space.get('fixtures', ()), source)
    if exterior_route:
        report['exteriorRoute'] = exterior_route
    from .exterior_route import place_exterior_travel
    travel_bindings = place_exterior_travel(
        job.get('exteriorTravelBindings', ()), areas, room_bounds, primary, plan, space.get('fixtures', ()))
    if travel_bindings:
        report['exteriorTravel'] = travel_bindings
    missing = set(areas)-room_bounds.keys()
    issues.extend({'kind': 'area_position_unresolved', 'area': key} for key in sorted(missing))
    from ..resources.scene_motion import sample_track
    from .space_prototype.space import footprint

    travel = []
    for track in plan['tracks']:
        if track['action'] in ('walk','run','move') and registered[track['subject']]['kind']=='human':
            start = sample_track(plan, track['subject'], track['start'])['position']
            points = [start, *track.get('motionPath',()), track['position']]
            travel.extend(zip(points, points[1:]))
    occupied = [footprint(fixture) for fixture in space.get('fixtures', ()) if fixture['size'][2] > .10]
    occupied.extend((point[0]-.35,point[1]-.35,point[0]+.35,point[1]+.35)
                    for row in registered.values() if row['kind']=='human' for point in [row['position']])
    from .spatial_integration import resolve_environment_identity, roles_for

    environment, merged = [], []
    aliases, claimed = {}, set()
    used = set(registered)
    references = {row[key] for row in plan['tracks']
                  for key in ('subject', 'target', 'interactionTarget', 'releaseTarget') if row.get(key)}
    environment_recoveries = []
    registry = job.setdefault('objectRegistry', {}).setdefault('objects', [])
    # A measured repair may compile the same job again. Rebuild only the
    # environment contribution and keep the registered object entries.
    registry[:] = [row for row in registry if row.get('source') != 'spatial_environment']
    registry_by_id = {row['id']:row for row in registry}
    for row in proposal['environment']:
        ident, area = row['id'], row['area']
        if (exterior_route and area == primary and row.get('objectId') == exterior_route['wall']
                and exterior_route['area'] in room_bounds):
            # The terminal segment extends the original exterior area.
            area = exterior_route['area']
        if identifier(ident) and area in room_bounds:
            canonical = resolve_environment_identity(row, registered, room_bounds[area], source, claimed)
            if canonical:
                aliases[ident] = canonical
                claimed.add(canonical)
                used.add(ident)
                entry = registry_by_id.get(canonical)
                if entry is None:
                    entry = {'id':canonical,'kind':'prop','label':registered[canonical]['label'],
                             'source':'scene_design','required':True,'assetIds':[]}
                    registry.append(entry)
                    registry_by_id[canonical] = entry
                roles = sorted(roles_for(canonical,plan) | {'environment'})
                entry.update(spatialRoles=roles,spatialArea=area)
                item = registered[canonical]
                evidence = _evidence(row, source, images)
                merged_row = {'proposalId': ident, 'objectId': canonical, 'area': area,
                              'roles': roles, **evidence}
                # Merging IDs must keep the layout intent of passive scenery.
                # Props used for actions, relationships or shot focus retain their anchors.
                placed_by_relation = any(canonical in (link.get('subject'), link.get('target'))
                                         for link in plan.get('relations', ()))
                if (roles == ['environment'] and canonical not in references and not placed_by_relation
                        and item.get('sizeMode') == 'dimensions' and not item.get('geometryLocked')
                        and row['placement'] in ('left', 'right', 'back', 'edge')
                        and evidence['source'] in ('source_explicit', 'image_observed')):
                    left, bottom, right, top = room_bounds[area]
                    u, v = {'left': (.23, .55), 'right': (.77, .55),
                            'back': (.5, .76), 'edge': (.8, .8)}[row['placement']]
                    center = [left + u * (right - left), bottom + v * (top - bottom)]
                    fixture = next((f for f in space.get('fixtures', ()) if f['id'] == canonical), None)
                    prior_footprint = footprint(fixture) if fixture and fixture['size'][2] > .10 else None
                    if prior_footprint in occupied:
                        occupied.remove(prior_footprint)
                    x0, y0, x1, y1 = footprint({**item, 'center': item['position'][:2]})
                    position = _place_static_objects(center, (x1-x0, y1-y0), room_bounds[area], occupied, travel)
                    if position is None:
                        if prior_footprint:
                            occupied.append(prior_footprint)
                        issues.append({'kind': 'merged_environment_placement_unresolved', 'id': canonical, 'area': area})
                    else:
                        previous = item['position'][:]
                        item['position'] = [*position, previous[2]]
                        merged_row.update(placement=row['placement'], previousPosition=previous,
                                          position=item['position'][:])
                merged.append(merged_row)
                continue
        object_id = row.get('objectId')
        evidence = _evidence(row, source, images)
        if (object_id and object_id not in registered and object_id not in references
                and evidence['source'] in ('source_explicit', 'image_observed')
                and identifier(ident) and ident not in used and area in room_bounds):
            environment_recoveries.append({'id': ident, 'obsoleteReference': object_id,
                                          'area': area, 'evidence': evidence['source']})
            object_id = None
        if object_id or not identifier(ident) or ident in used or area not in room_bounds:
            issues.append({'kind':'environment_reference','id':ident})
            continue
        used.add(ident)
        if _implicit_room_wall(row, areas[area], walls, source,
                               ident in references or any(shot.get('targetId') == ident for shot in proposal['shots'])):
            environment_recoveries.append({'id': ident, 'area': area, 'reason': 'existing_room_boundary'})
            continue
        x,y,a,b = room_bounds[area]
        ordinal = sum(obj['area']==area for obj in environment)
        u,v = {'left':(.23,.55), 'right':(.77,.55), 'back':(.5,.76), 'center':(.5,.52), 'edge':(.8,.8)}[row['placement']]
        u = min(.84,max(.16,u + ((ordinal % 3)-1)*.11))
        v = min(.84,max(.16,v + ((ordinal//3)%3-1)*.12))
        center = [x+u*(a-x), y+v*(b-y)]
        if area in portals:
            port=portals[area]
            axis=port['axis']
            center[axis]=port['center'][axis]+port['outward']*(2.4+ordinal%3*.55)
            center[1-axis]=port['center'][1-axis]+((ordinal%5)-2)*.56
        shape,size,color,detail = KINDS[row['kind']]
        if row['kind']=='plant' and areas[area]['kind']=='exterior':
            size = (1.05,.90,1.08)
        if row['kind'] != 'surface':
            center = _place_static_objects(center, size, room_bounds[area], occupied, travel)
            if center is None:
                issues.append({'kind':'environment_placement_unresolved','id':ident,'area':area})
                continue
        environment.append({'id':ident,'label':row['label'],'area':area,
                            'kind':row['kind'],'position':[round(n,4) for n in center]+[size[2]/2],
                            'shape':shape,'size':list(size),'color':list(color),'detail':detail,
                            **_evidence(row,source,images)})
        registry.append({'id':ident,'kind':'prop','label':row['label'],'role':row['kind'],
                         'source':'spatial_environment','required':False,'assetIds':[],
                         'spatialArea':area,'spatialRoles':['environment']})
    bounds = [min(r[0] for r in room_bounds.values()), min(r[1] for r in room_bounds.values()),
              max(r[2] for r in room_bounds.values()), max(r[3] for r in room_bounds.values())]
    geometry = physical_set_geometry({**space, 'bounds':bounds,'walls':walls,'openings':openings,'height':2.9})
    if travel_bindings and (grade := travel_bindings[0].get('floorGrade')):
        geometry['floorGrade'] = grade
    geometry['environment'] = environment
    geometry['environmentRefs'] = [
        {'id': row['objectId'], 'area': row['area'],
         **({'fitInShot': True,
             'fitSideLocked': bool(re.search(r'왼쪽|오른쪽|좌측|우측|\b(?:left|right)\b',
                                           row['sourceQuote'], re.I))}
            if row.get('position') and row['source'] == 'source_explicit' else {})}
        for row in merged]
    geometry['areas'] = [{'id':key,'label':areas[key]['label'],'kind':areas[key]['kind'],'bounds':rect,
                          **_evidence(areas[key],source,images)} for key,rect in room_bounds.items() if key in areas]
    geometry['camera'] = []
    if prepare_camera is not None:
        prepare_camera()
    shot_proposals = list(proposal['shots'])
    declared_views = {row['id']: row['area'] for row in (*environment, *merged)
                      if 'id' in row}
    declared_views.update({row['proposalId']: row['area'] for row in merged})
    # The shot can name a background feature that belongs to the spatial set, not the actor registry.
    for raw in (job.get('rawSceneDirection') or {}).get('beats', ()):
        card = raw.get('card')
        camera = raw.get('camera') or {}
        targets = [key for key in (camera.get('focus') or ()) if key in declared_views]
        if (camera.get('movement') == 'pan' and len(targets) == 1
                and not any(shot['sourceCard'] == card for shot in shot_proposals)
                and camera.get('directionEvidence') and camera['directionEvidence'] in source):
            shot_proposals.append({'sourceCard': card, 'area': declared_views[targets[0]],
                                   'targetId': targets[0], 'mode': 'pan_to_space',
                                   'sourceQuote': camera['directionEvidence']})
    verified_placements = []
    for placement in job.get('spatialInitialRoomPositions', ()):
        bounds = room_bounds.get(placement['area'])
        actor = registered.get(placement['subject'])
        if not bounds or not actor or not (bounds[0] < actor['position'][0] < bounds[2]
                                            and bounds[1] < actor['position'][1] < bounds[3]):
            issues.append({'kind': 'initial_room_position_unresolved', **placement})
            continue
        verified_placements.append(placement)
    if verified_placements:
        report['initialRoomPositions'] = verified_placements
    for key, portal in portals.items():
        if any(key in (row['area'], row['targetId']) for row in shot_proposals):
            continue
        # The existing direction already names the registered opening and requests a pan.
        # An unambiguous window-to-area link supplies its missing destination.
        camera_cards = {row.get('sourceCard',index) for index,row in enumerate(plan['scenes'])
                        if row['camera']['movement']=='pan' and portal['objectId'] in row['camera']['focus']}
        if len(camera_cards)==1:
            shot_proposals.append({'sourceCard':next(iter(camera_cards)),'area':key,'targetId':'','mode':'pan_to_space'})
    from ..scene.scene_intent import source_scene_sections

    cards = source_scene_sections(source)
    existing_pans = {row['sourceCard'] for row in shot_proposals}
    for index, shot in enumerate(plan['scenes']):
        card = shot.get('sourceCard', index)
        if card in existing_pans or not 0 <= card < len(cards) or shot['camera']['movement'] != 'pan':
            continue
        text = cards[card]['text']
        if not re.search(r'(?:배경|공간|가구|풍경|background|scenery|room|furnishings).{0,35}(?:팬|pan)|'
                         r'(?:팬|pan).{0,35}(?:배경|공간|가구|풍경|background|scenery|room|furnishings)', text, re.I):
            continue
        eligible = {row['area'] for row in (*environment, *merged)}
        named = {ident for ident in eligible if areas[ident]['label'].casefold() in text.casefold()}
        targets = named or eligible
        if len(targets) == 1:
            shot_proposals.append({'sourceCard':card,'area':next(iter(targets)),
                                   'targetId':'','mode':'pan_to_space'})
            existing_pans.add(card)
    from .source_camera_cues import source_camera_clauses, source_tracks_performer
    from ..scenario.sections import mask_dialogue
    from ..scene.scene_intent import _source_camera_framing, _source_camera_movement

    camera_cards = {row.get('sourceCard', index) for index, row in enumerate(plan['scenes'])}
    performer_cards = set()
    fixed_full_cards = set()
    axial_performer_cards = set()
    for index, row in enumerate(plan['scenes']):
        card = row.get('sourceCard', index)
        focused_people = [registered[key] for key in row['camera']['focus']
                          if registered.get(key, {}).get('kind') == 'human']
        if focused_people and 0 <= card < len(cards) and row['camera']['movement'] in ('push', 'pull', 'zoom_in', 'zoom_out'):
            clauses = source_camera_clauses(cards[card]['text'])
            motions = {_source_camera_movement(clause) for clause in clauses}
            explicit_pan = any(re.search(r'패닝|팬\s*(?:샷|숏|이동|촬|하|한|해|\()|\bpan(?:s|ning)?\b', clause, re.I)
                               for clause in clauses)
            if row['camera']['movement'] in motions and 'pan' not in motions and not explicit_pan:
                axial_performer_cards.add(card)
        if (focused_people and 0 <= card < len(cards)
                and source_tracks_performer(cards[card]['text'], focused_people)):
            performer_cards.add(card)
        if (focused_people and 0 <= card < len(cards)
                and any(_source_camera_framing(clause) == 'full' and _source_camera_movement(clause) == 'locked'
                        for clause in re.split(r'[.!?。\n]+', mask_dialogue(cards[card]['text'])))):
            fixed_full_cards.add(card)
    for shot in shot_proposals:
        area, card = shot['area'], shot['sourceCard']
        if area not in room_bounds or card not in camera_cards:
            issues.append({'kind': 'scenery_shot_unresolved', 'area': area, 'sourceCard': card})
            continue
        # A set proposal may describe the background visible behind the cast.
        # An explicit fixed full shot gives the performer camera that interval.
        if card in fixed_full_cards:
            continue
        if card in axial_performer_cards and shot['mode'] == 'pan_to_space':
            # An establishing view supplies context. It cannot replace a
            # source-backed push/pull with an inferred landscape pan.
            continue
        group_view = any(row.get('sourceCard', index) == card and sum(
            registered[key]['kind'] == 'human' for key in row['camera']['focus'] if key in registered
        ) > 1 for index, row in enumerate(plan['scenes']))
        quote = shot.get('sourceQuote') or ''
        camera_on_people = (quote in source and re.search(
            r'인물(?:들)?을 따라|단체|\b(?:group shot|across the (?:cast|people))\b', quote, re.I))
        target_is_actor = registered.get(shot['targetId'], {}).get('kind') == 'human'
        shared_view = re.search(r'함께\s*(?:보|담)|같이\s*(?:보|담)|한\s*화면|'
                                r'\b(?:same frame|together|also visible)\b', quote, re.I)
        if ((group_view or target_is_actor) and (camera_on_people or shot['mode'] == 'environment_only')
                or shot['mode'] == 'environment_only' and (shared_view or card in performer_cards)):
            # Composition context must not replace the performer or an insert.
            continue
        rect=room_bounds[area]
        authored_target = shot['targetId']
        target_room = authored_target if authored_target in room_bounds and authored_target != area else None
        if target_room:
            authored_target = ''
            if target_room in portals:
                area = target_room
                rect = room_bounds[area]
                target_room = None
        portal = portals.get(area)
        # The portal is the visual route. Its window is not the scenery destination.
        if authored_target == area or portal and authored_target == portal.get('objectId'):
            authored_target = ''
        target_id = aliases.get(authored_target, authored_target)
        mode = shot['mode']
        quote = shot.get('sourceQuote', '')
        if quote and quote in source and re.search(r'팬(?:\s|\(|하|한|촬)|\bpan(?:s|ning)?\b', quote, re.I):
            mode = 'pan_to_space'
        selected=next((row for row in environment if row['id']==target_id and row['area']==area),None)
        if target_id in registered:
            subject = registered[target_id]
            if subject['kind'] != 'prop':
                continue  # The existing character camera owns this target.
            selected = {'position':subject['position'][:]}
            selected['position'][2] += subject['size'][2]*.5
        if target_id and selected is None:
            issues.append({'kind':'scenery_target_unresolved','target':shot['targetId'],'area':area})
        target_rect = room_bounds[target_room] if target_room else rect
        target=[(target_rect[0]+target_rect[2])/2,(target_rect[1]+target_rect[3])/2,.85]
        if selected:
            target=selected['position'][:]
        elif area in portals:
            points = [row['position'] for row in environment if row['area']==area]
            if points:
                target = [sum(col)/len(points) for col in zip(*points)]
                target[2] = max(target[2],.65)
        origin=[target[0],rect[1]+.42,1.55]
        if target_room:
            axis = int(abs(target[1]-(rect[1]+rect[3])/2) > abs(target[0]-(rect[0]+rect[2])/2))
            origin = [(rect[0]+rect[2])/2, (rect[1]+rect[3])/2, 1.55]
            origin[axis] = rect[axis+2]-.42 if target[axis] < origin[axis] else rect[axis]+.42
        if area in portals:
            port=portals[area]
            axis=port['axis']
            origin=[*port['center'],port['height']]
            origin[axis]-=port['outward']*1.25
            origin[1-axis]+=.82
        geometry['camera'].append({'sourceCard':card,'area':area,'mode':mode,'target':target,'origin':origin,
                                   'actorHold':.56 if mode=='pan_to_space' else 0.,
                                   **({'targetId':target_id} if target_id and selected else {})})
    for key in portals:
        if not any(row['area']==key for row in geometry['camera']) and not any(
                key in opening.get('spaces', ()) and opening.get('kind') == 'door' for opening in openings):
            issues.append({'kind':'exterior_shot_unspecified','area':key})
        if not any(row['area']==key for row in (*environment,*merged)):
            issues.append({'kind': 'exterior_environment_missing', 'area': key})
    if any(row['status'] != 'submitted' for row in job.get('spatialBackgroundImages', ())):
        issues.append({'kind':'background_image_unavailable'})
    if images and not any(row['source']=='image_observed' for row in (*environment,*merged)):
        issues.append({'kind':'background_objects_unconfirmed'})
    report.update(status='incomplete' if issues else 'designed',areas=geometry['areas'], environment=environment,
                  mergedEnvironment=merged, environmentReferenceRepairs=environment_recoveries,
                  openings=openings, sceneryShots=geometry['camera'], physicalWalls=len(geometry['walls']),
                  scopedRepair=job.get('spatialEnvironmentRepair'), coordinateSource='python_inferred_layout')
    job['spatialNormalizedDesign']=deepcopy(report)
    context = plan['spatialContext']
    context['setGeometry'] = geometry
    ensemble = bool(report.get('ensembleActions') or report.get('sharedSeating'))
    # The retained primary room still has physical walls when its links are
    # unresolved. Use its real bounds for group framing without claiming a link.
    if ('connectedStage' not in context and areas[primary]['kind']=='interior'
            and (ensemble or not report.get('topologySkip'))):
        context['connectedStage'] = {'rooms':{primary:indoor},'connections':[]}
    return plan
