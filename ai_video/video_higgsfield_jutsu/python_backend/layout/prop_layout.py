"""Reusable prop dimensions and open environment blocking, without model calls."""
import math
import re
from ..resources.scene_props import scene_prop_key, scene_prop_parts, CATALOG
from ..resources.scene_runtime import _scene_view_angles
from ..scene.scene_source_patterns import REAR_WALL_SOURCE as REAR_WALL_SOURCE

# Width, depth, height (metres) for Python-created or recovered proxy geometry.
PROFILES = {
    'pedestal': ([.54,.53,.73],[.48,.50,.52]),
    'box': ([.43,.33,.30],[.60,.46,.31]),
    'bowl': ([.19,.19,.10],[.67,.69,.72]),
    'ball': ([.16,.16,.16],[.77,.46,.25]),
    'toolbox': ([.38,.21,.19],[.42,.44,.48]),
    'rolling_cart': ([.65,.94,1.03],[.50,.56,.61]),
    'microphone_stand': ([.39,.39,1.38],[.25,.27,.30]),
    'headphones': ([.18,.091,.19],[.27,.28,.32]),
    'traffic_cone': ([.28,.28,.43],[.82,.39,.15]),
    'bed': ([1.48,2.07,.90],[.57,.48,.40]), 'sofa': ([1.92,.72,.83],[.38,.48,.58]),
    'nightstand': ([.46,.46,.56],[.58,.47,.33]), 'pillow': ([.62,.33,.092],[.77,.75,.68]),
    'cushion': ([.32,.25,.18],[.65,.50,.60]), 'tv': ([1.2,.22,1.03],[.17,.22,.30]),
    'remote': ([.052,.152,.021],[.21,.22,.26]), 'rug': ([2.35,1.70,.02],[.58,.45,.38]),
    'mirror': ([.77,.032,.70],[.47,.65,.72]), 'faucet': ([.16,.23,.23],[.61,.65,.69]),
    'soap': ([.08,.054,.034],[.76,.56,.49]), 'toilet': ([.44,.70,.81],[.82,.82,.76]),
    'shower': ([.91,.97,2.03],[.64,.72,.74]), 'desk_lamp': ([.26,.24,.44],[.52,.48,.31]),
    'lift_cabin': ([1.68,1.79,2.34],[.49,.53,.58]), 'car_cabin': ([1.62,1.93,1.62],[.28,.30,.33]),
    'handrail': ([3.2,.13,.86],[.57,.60,.62]), 'driver_seat': ([.56,.58,1.05],[.36,.34,.32]),
    'steering_wheel': ([.41,.08,.38],[.25,.25,.27]), 'seat_belt': ([.049,.05,.36],[.25,.26,.28]),
    'gearshift': ([.15,.16,.32],[.29,.30,.34]), 'pedal': ([.095,.14,.05],[.37,.41,.43]),
    'platform_floor': ([9.6,3.2,.04],[.56,.58,.59]), 'safety_line': ([9.4,.09,.015],[.92,.70,.16]),
    'train': ([8.6,2.75,2.65],[.55,.66,.70]), 'lane_line': ([.085,18.5,.012],[.82,.76,.53]),
    'sand': ([16,6,.027],[.79,.67,.49]), 'wave_surface': ([20,7,.065],[.27,.54,.66]),
    'water': ([20,7,.039],[.34,.59,.67]), 'parasol': ([1.65,1.65,2.03],[.74,.49,.42]),
    'beach_ball': ([.32,.32,.32],[.88,.68,.41]), 'pitch': ([9,13,.042],[.29,.48,.31]),
    'goal': ([2.55,.82,1.72],[.74,.76,.68]), 'bleachers': ([1.95,6.2,1.32],[.51,.57,.60]),
    'weight_rack': ([.87,.38,.73],[.42,.44,.46]), 'sliding_door': ([1.28,.085,2.10],[.51,.57,.61]),
    'blackboard': ([3, .2, 1.5], [.12, .3, .2]),
    'display': ([3.2, .15, 1.8], [.25, .5, .65]),
    'table': ([1.3, .75, .8], [.5, .35, .2]),
    'chair': ([.55, .55, 1], [.4, .35, .3]),
    'intersection_road': ([5.8,19,.045], [.30,.32,.34]),
    'sidewalk': ([1.3,6.8,.065], [.66,.67,.65]),
    'crosswalk': ([5.8,1.18,.008], [.91,.90,.84]),
    'stop_line': ([5.75,.10,.010], [.91,.90,.84]),
    'traffic_signal': ([.44,.45,2.95], [.28,.29,.31]),
    'pedestrian_signal': ([.39,.36,2.38], [.31,.32,.34]),
    'bollard': ([.22,.22,.78], [.45,.45,.43]),
    'building': ([3.6,2.6,5.2], [.62,.66,.69]),
    'guardrail': ([3.2,.22,.88], [.57,.60,.62]),
    'car': ([1.76,3.55,1.30], [.71,.31,.28]),
    'subway_floor': ([7.6,3.95,.08], [.33,.39,.43]),
    'subway_shell': ([7.6,3.05,2.40], [.65,.70,.75]),
    'subway_seat': ([2.1,.53,.94], [.35,.56,.70]),
    'subway_strap': ([.23,.10,.55], [.74,.72,.63]),
    'subway_pole': ([.09,.09,2.24], [.72,.76,.80]),
    'subway_door': ([1.58,.16,2.08], [.65,.70,.74]),
    'subway_route_map': ([1.20,.10,.42], [.72,.73,.65]),
    'podium': ([.64,.49,1.11], [.45,.31,.23]),
    'award_plaque': ([.17,.07,.22], [.65,.49,.26]),
    'banner': ([3.8,.10,1.0], [.34,.42,.58]),
    'bouquet': ([.32,.29,.52], [.65,.32,.46]),
    'walkway': ([11,1.88,.04], [.67,.62,.52]),
    'lawn': ([15,10,.018], [.31,.48,.23]),
    'bench': ([1.65,.73,.94], [.50,.32,.18]),
    'tree': ([1.65,1.55,3.15], [.24,.48,.24]),
    'streetlight': ([.57,.39,2.78], [.42,.42,.39]),
    'flowerbed': ([1.48,.8,.45], [.66,.32,.47]),
    'trash_bin': ([.39,.39,.72], [.34,.40,.35]),
    'sign': ([.63,.25,1.47], [.44,.59,.51]),
    'bicycle': ([.37,1.47,.95], [.42,.37,.32]),
    'fountain': ([1.85,1.85,1.17], [.53,.62,.65]),
    'fence': ([5.4,.16,.9], [.48,.42,.36]),
    'stairs': ([1.35, 2, .75], [.4, .36, .3]),
    'ramp': ([1.35, 3, .6], [.4, .36, .3]),
    'stage': ([6, 4, .4], [.25, .27, .32]),
    'wall': ([8, .2, 3.2], [.55, .6, .65]),
    'window': ([1.4, .15, 1.6], [.5, .65, .75]),
    'button': ([.16,.16,.12], [.35,.39,.43]),
    'drawer': ([.6,.48,.92], [.48,.39,.31]),
    'door': ([.9, .15, 2.1], [.45, .3, .2]),
    'neon': ([3, .1, 2.3], [.4, .6, .9]),
    'graffiti': ([3, .1, 1.6], [.65, .4, .7]),
    'spotlight': ([.6, .6, 2.5], [.5, .55, .65]),
    'speaker': ([.65, .55, 1.3], [.25, .27, .3]),
    'curtain': ([3, .2, 3], [.5, .2, .25]),
    'truss': ([3, .25, 3], [.55, .6, .65]),
    'microphone': ([.12, .12, .3], [.3, .3, .35]),
    'retail_shelf': ([1.62,.44,1.23], [.48,.48,.47]),
    'retail_product': ([.17,.13,.25], [.69,.43,.25]),
    'basket': ([.44,.31,.36], [.29,.54,.37]),
    'pos_terminal': ([.34,.26,.38], [.30,.33,.35]),
    'barcode_scanner': ([.15,.12,.27], [.28,.30,.31]),
    'drink': ([.115,.105,.22], [.37,.66,.63]),
    'counter': ([2.3,.75,1.02], [.46,.33,.24]),
    'coffee_machine': ([.47,.42,.46], [.31,.33,.35]),
    'tray': ([.39,.28,.035], [.37,.29,.24]),
    'menu_board': ([.83,.11,.56], [.49,.41,.31]),
    'cake_display': ([.55,.42,.48], [.44,.36,.27]),
    'napkin': ([.16,.16,.018], [.83,.79,.72]),
    'fridge': ([.72,.64,1.83], [.76,.79,.81]),
    'sink': ([.94,.66,.92], [.57,.58,.61]),
    'cabinet': ([.82,.52,1.52], [.52,.41,.31]),
    'cutting_board': ([.46,.34,.037], [.69,.47,.27]),
    'knife': ([.29,.042,.036], [.42,.47,.52]),
    'plate': ([.31,.31,.075], [.82,.82,.79]),
    'ingredient': ([.13,.09,.08], [.69,.40,.23]),
    'pot_can': ([.34,.31,.24], [.45,.49,.54]),
    'pan': ([.45,.29,.095], [.27,.29,.31]),
    'cup': ([.1, .1, .12], [.65, .65, .7]),
    'flower': ([.16,.16,.32],[.83,.45,.58]),
    'food': ([.16,.13,.085],[.72,.50,.26]),
    'bottle': ([.09, .09, .28], [.4, .6, .5]),
    'phone': ([.08, .015, .16], [.3, .3, .35]),
    'book': ([.2, .25, .04], [.5, .3, .25]),
    'monitor': ([.56, .24, .43], [.15, .18, .21]),
    'projector': ([.32,.25,.12], [.35,.38,.41]),
    'fork': ([.04,.025,.19], [.63,.65,.68]),
    'spoon': ([.045,.03,.18], [.63,.65,.68]),
    'pen': ([.14,.018,.016], [.2,.24,.28]),
    'laptop': ([.34,.24,.24], [.25,.28,.33]),
    'keyboard': ([.41, .14, .025], [.22, .24, .27]),
    'mouse': ([.065, .11, .038], [.2, .22, .25]),
    'desk_phone': ([.19, .19, .07], [.19, .21, .24]),
    'document': ([.21, .29, .015], [.8, .8, .74]),
    'partition': ([1.35, .3, 1.3], [.58, .64, .67]),
    'printer': ([.55, .47, .38], [.47, .49, .52]),
    'drawer': ([.45, .58, .68], [.43, .47, .50]),
    'shelf': ([.85, .35, 1.75], [.47, .41, .34]),
}


PROFILES.update({
    'blanket': ([1.35,1.6,.05],[.62,.65,.72]), 'towel': ([.26,.42,.03],[.75,.78,.80]),
    'toothbrush': ([.18,.026,.028],[.4,.63,.68]), 'swivel_chair': ([.62,.62,1.04],[.33,.36,.4]),
    'trekking_pole': ([.055,.055,1.18],[.37,.39,.42]), 'rock': ([1.15,.95,.36],[.43,.44,.45]),
    'flat_rock': ([1.15,.95,.36],[.43,.44,.45]),
    'dumbbell': ([.31,.15,.15],[.28,.3,.32]), 'barbell': ([1.36,.25,.25],[.28,.3,.32]),
    'exercise_bench': ([.54,1.48,.48],[.26,.28,.31]), 'treadmill': ([.83,1.66,1.14],[.32,.34,.36]),
})


def default_prop_spec(key):
    size, color = PROFILES.get(key, ([.7, .7, .9], [.4, .4, .4]))
    return list(size), list(color)


def inferred_prop_spec(subject, source):
    """Use a catalog proxy and scale it only for unambiguous object modifiers."""
    key = scene_prop_key(subject)
    size, color = default_prop_spec(key)
    if key not in PROFILES:
        return size, color
    aliases = [subject['label'], *CATALOG[key][0]]
    names = '|'.join(re.escape(label) for label in sorted(set(filter(None, aliases)), key=len, reverse=True))
    if not names:
        return size, color
    pattern = r'(?<![\w])(?P<size>아주\s*작은|작은|커다란|큰|tiny|small|large|big)\s+(?:' + names + r')(?![A-Za-z])'
    sizes = {match['size'].replace(' ', '').lower() for match in re.finditer(pattern, source, re.I)}
    small = sizes & {'아주작은','작은','tiny','small'}
    large = sizes & {'커다란','큰','large','big'}
    if bool(small) != bool(large):
        factor = .5 if small & {'아주작은','tiny'} else .65 if small else 1.35
        size = [round(value * factor, 4) for value in size]
    return size, color


def recover_environment_dimensions(subjects, source):
    """Recover oversized inferred footprints with existing environment profiles."""
    from ..scene.scene_contract import physical_size_maximum
    measurement = r'\d+(?:\.\d+)?\s*(?:(?:mm|cm|m)(?![A-Za-z])|밀리미터|센티미터|미터)'
    changes = []
    for index, subject in enumerate(subjects):
        size = subject.get('size')
        key = scene_prop_key(subject.get('label'))
        if (subject.get('kind') != 'prop' or subject.get('sizeMode') != 'dimensions'
                or subject.get('geometryLocked') or key not in ('walkway', 'sand', 'wave_surface', 'water')
                or not isinstance(size, list) or len(size) != 3 or not all(
                    type(value) in (int, float) and math.isfinite(value) and value > 0 for value in size)
                or all(size[axis] <= physical_size_maximum(subject, axis) for axis in (0, 1))
                or size[2] > physical_size_maximum(subject, 2)):
            continue
        aliases = (*CATALOG[key][0], subject['label'])
        name = '(?:' + '|'.join(re.escape(alias) for alias in dict.fromkeys(aliases)) + ')'
        if re.search(name + r'[^\n.!?]{0,60}' + measurement + '|' +
                     measurement + r'[^\n.!?]{0,30}' + name, source, re.I):
            continue
        profile, _ = default_prop_spec(key)
        if size[1] > size[0]:
            profile[0], profile[1] = profile[1], profile[0]
        if key != 'walkway':
            profile[2] = size[2]
        subject['size'] = profile
        changes.append({'path':f'subjects[{index}].size', 'before':size, 'after':profile[:],
                        'reason':f'inferred_{key}_profile_dimensions'})
    return changes


def placement_basis(design):
    people = [s for s in design.get('subjects', []) if s.get('kind') in ('human','quadruped','bird')]
    points = [s['position'] for s in people]
    ids = {s['id'] for s in people}
    points += [t['position'] for t in design.get('tracks', []) if t.get('subject') in ids]
    points = points or [[0,0,0]]
    shots = design.get('scenes', [])
    camera = (shots[0].get('camera') or {}) if shots else {}
    azimuth = camera.get('azimuth', 0)
    policy = camera.get('directionPolicy') or {}
    if policy.get('reference') in ('subject', 'group'):
        people_by_id = {person['id']: person for person in people}
        focus = [people_by_id[key] for key in camera.get('focus', []) if key in people_by_id]
        actors = [{'yaw': person.get('yaw', 0)} for person in (focus or people)]
        azimuth = _scene_view_angles({**camera, 'azimuth': azimuth}, actors)[0]
    angle = math.radians(azimuth)
    right, depth = [math.cos(angle), -math.sin(angle)], [math.sin(angle), math.cos(angle)]
    xs = [p[0]*right[0]+p[1]*right[1] for p in points]
    ys = [p[0]*depth[0]+p[1]*depth[1] for p in points]
    return {'right':right, 'depth':depth, 'center':(min(xs)+max(xs))/2,
            'centerDepth':(min(ys)+max(ys))/2, 'depthSpan':max(4,max(ys)-min(ys)+2),
            'rear':min(ys)-3, 'width':max(6, max(xs)-min(xs)+4),
            'yaw':-math.degrees(angle)}


def prop_position(key, index, design):
    basis = placement_basis(design)
    x = basis['center'] + (index % 5 - 2) * 1.5
    y = basis['rear'] - (index // 5) * 1.5
    z = 0
    if key == 'stage':
        # Object positions use a base anchor; occupants are placed on the real top.
        x, y, z = basis['center'], basis['centerDepth'], 0
    elif key == 'window':
        x, y, z = basis['center'] + min(1.2, basis['width'] * .2), basis['rear'], .8
    elif key in ('blackboard','display','graffiti'):
        z = .8
    return [x*basis['right'][0]+y*basis['depth'][0],
            x*basis['right'][1]+y*basis['depth'][1],z], basis['yaw']


def place_opening_interactions(direction, source, inferred_positions):
    """Replace placeholder positions using an explicit opening station and contact relations."""
    from ..resources.scene_props import scene_support_is_planar
    from ..resources.scene_motion import face_camera_yaw, _scene_rotate_xy
    from ..scenario.sections import mask_dialogue
    from ..scene.scene_execution_links import _mentions_entity
    from ..scene.scene_intent import source_scene_sections
    from ..scene.scene_relations import source_support_placements
    from ..scene.scene_state import _support_contains, _supported_prop_xy, support_top
    from ..previs.space_prototype.space import footprint

    subjects = {row['id']: row for row in direction['subjects']}
    cards = source_scene_sections(source) or [{'text': source}]
    opening = mask_dialogue(cards[0]['text'])
    relations = direction.setdefault('relations', [])
    parents = {row['subject']: row['target'] for row in relations
               if row.get('kind') == 'supported_by' and row.get('scope') == 'initial'
               and row['subject'] in subjects and row['target'] in subjects}
    protected = {row['subject'] for row in relations if row.get('kind') != 'supported_by'}
    actors = [row for row in subjects.values() if row['kind'] == 'human']
    anchors = []
    for line in re.split(r'[.!?。\n]', opening):
        if not re.search(r'앞(?:에|에서)\s*서|stand\w*\s+in front of', line, re.I):
            continue
        for actor in actors:
            if not _mentions_entity(line, actor):
                continue
            fixtures = [row for row in subjects.values() if row['kind'] == 'prop'
                        and _mentions_entity(line, row) and scene_support_is_planar(row)]
            if len(fixtures) == 1:
                anchors.append((actor, fixtures[0], line.strip()))
    if len(anchors) == 1:
        actor, station, evidence = anchors[0]
        if actor['id'] in inferred_positions and actor['id'] not in protected and actor['id'] not in parents:
            front = _scene_rotate_xy([0., station['size'][1] / 2 + max(.22, actor['size'][1] * .22), 0.],
                                     station.get('yaw') or 0)
            actor['position'] = [station['position'][0] + front[0], station['position'][1] + front[1], 0.]
            actor['yaw'] = face_camera_yaw(actor['position'], station['position'], actor.get('yaw') or 0.)
        # For a stationary work interval, only place grasped tools and the
        # explicitly supported operands they interact with on the named surface.
        handled = {row.get('prop') for row in direction.get('initialOwnership') or []}
        from ..scene.scene_contract import DESTINATION_PROP_ACTIONS
        from ..scene.scene_ownership import direct_pickup_evidence
        reserved_placements = {row['subject'] for card, row in source_support_placements(direction, source)
                               if card > 0 or row['target'] != station['id']}
        for beat in direction.get('beats', ()):
            card = beat.get('card')
            if not isinstance(card, int) or not 0 <= card < len(cards):
                continue
            if any(action.get('subject') == actor['id'] and action.get('action') in ('move', 'walk', 'run')
                   for action in beat.get('actions', ())):
                break
            text = mask_dialogue(cards[card]['text'])
            for action in beat.get('actions', ()):
                if action.get('subject') != actor['id'] or action.get('action') not in (
                        'hold', 'grab_overhead', *DESTINATION_PROP_ACTIONS):
                    continue
                tool = subjects.get(action.get('target'))
                if tool and tool['kind'] == 'prop' and direct_pickup_evidence(tool, text):
                    candidates = [tool]
                    if action.get('action') in DESTINATION_PROP_ACTIONS:
                        for child, support in list(parents.items()):
                            if support != station['id'] and _mentions_entity(text, subjects[child]):
                                candidates.append(subjects[support])
                    for item in candidates:
                        ident = item['id']
                        if (ident in inferred_positions and ident not in handled | protected
                                and ident != station['id'] and ident not in parents
                                and item['size'][0] < station['size'][0] and item['size'][1] < station['size'][1]
                                and ident not in reserved_placements):
                            parents[ident] = station['id']
                            relations.append({'subject': ident, 'target': station['id'], 'kind': 'supported_by',
                                              'scope': 'initial', 'referenceFrame': 'world', 'evidence': evidence})
    pending = dict(parents)
    occupied = {}
    while pending:
        ready = [(child, parent) for child, parent in pending.items() if parent not in pending]
        if not ready:
            break
        for child, parent in ready:
            pending.pop(child)
            item, support = subjects[child], subjects[parent]
            if (child not in inferred_positions or item['kind'] != 'prop'
                    or not scene_support_is_planar(support)):
                continue
            surface = {**support, 'yaw': support.get('yaw') or 0.}
            center = surface['position']
            reserved = occupied.setdefault(parent, [])
            # Try the reachable middle of the surface first, then wider
            # alternatives for large footprints or already occupied positions.
            span = min(surface['size'][0] * .28, .22)
            depth = surface['size'][1] * .25
            for x, y in ((-span, depth), (span, depth), (0., depth), (0., 0.),
                         (-surface['size'][0] * .28, -depth), (surface['size'][0] * .28, -depth)):
                offset = _scene_rotate_xy([x, y, 0.], surface['yaw'])
                trial = {**item, 'yaw': surface['yaw'],
                         'position': [center[0] + offset[0], center[1] + offset[1], support_top(surface)]}
                trial['position'][:2] = _supported_prop_xy(surface, trial)
                fixture = {**trial, 'center': trial['position'][:2]}
                bounds = footprint(fixture)
                box = footprint(fixture, .025)
                if all(_support_contains(surface, point) for point in
                       (bounds[:2], bounds[2:], [bounds[0], bounds[3]], [bounds[2], bounds[1]])) and not any(
                           box[0] < other[2] and box[2] > other[0]
                           and box[1] < other[3] and box[3] > other[1] for other in reserved):
                    item.update(position=trial['position'], yaw=trial['yaw'])
                    reserved.append(box)
                    break


def add_environment_backdrop(request, design):
    """One open rear wall for explicit interiors; no enclosing box or invented furniture."""
    text = str(request or '')
    indoor = (r'교실|방송국|방송\s*스튜디오|서재|도서관|거실|작업실|회의실|사무실|카페|커피숍|주방|부엌|편의점|'
              r'\b(?:classroom|broadcast(?:ing)? studio|library|living room|meeting room|office)\b|'
              r'\b(?:in|inside)\s+(?:the|a|his|her)\s+study\b')
    if (not re.search(indoor, text, re.I)
            or re.search(r'벽.{0,12}(?:없|제외|제거)|배경.{0,12}(?:없|제외|제거)|without (?:a )?(?:wall|background)|no walls?', text, re.I)):
        return []
    subjects = design['subjects']
    if len(subjects) >= 24 or any(s.get('kind') == 'prop' and
            (scene_prop_parts(s.get('label')) == CATALOG['wall'][1] or
             re.search(r'classroom|studio|교실|스튜디오', str(s.get('label','')), re.I)) for s in subjects):
        return []
    basis = placement_basis(design)
    ident = 'environment_backdrop'
    ids = {s['id'] for s in subjects}
    while ident in ids:
        ident += '_1'
    subjects.append({'id':ident, 'label':'background wall', 'kind':'prop', 'shape':'box',
        'size':[basis['width']+2,.2,3.2], 'position':[
            basis['center']*basis['right'][0]+(basis['rear']-1)*basis['depth'][0],
            basis['center']*basis['right'][1]+(basis['rear']-1)*basis['depth'][1],0],
        'color':[.55,.6,.65], 'yaw':basis['yaw']})
    return [{'id':ident, 'type':'wall', 'reason':'explicit_interior_open_backdrop'}]
