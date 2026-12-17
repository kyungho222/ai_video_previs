import re

from ..resources.scene_motion import _scene_rotate_xy
from ..resources.scene_props import scene_environment_type, scene_prop_key
from ..scenario.sections import mask_dialogue


_DRIVING = re.compile(
    r'(?:자동차|차량|승용차|(?:^|\s)차)(?:로|를|가|는|에|를?\s*타)[^.!?\n]{0,72}(?:달리|달린|주행|드라이브|운전|몰아|전진)'
    r'|(?:도로|차도)(?:에서|를|을)?[^.!?\n]{0,32}(?:주행|드라이브|차를\s*몰)'
    r'|\b(?:car|vehicle|truck)\b[^.!?\n]{0,55}\b(?:drives?|driving|travels?|moving)\b'
    r'|\bdriv(?:es?|ing)\b[^.!?\n]{0,55}\b(?:car|vehicle|road|highway|lane)\b', re.I)
_EXCEPTION = re.compile(
    r'차선(?:을|이|에서)?\s*(?:변경|이탈|벗어|넘|바꾸)|중앙선(?:을)?\s*넘|갓길|추월|역주행|드리프트|충돌|후진|정차|멈추|주행하지\s*않'
    r'|\b(?:chang(?:e|es|ing) lanes?|cross(?:es|ing)? (?:the )?cent(?:er|re) ?line|off[- ]road|drift\w*|overtak\w*|'
    r'pull(?:s|ing)? over|revers(?:e|es|ing)|stops?|(?:not|never)\s+driv\w*)\b', re.I)
_CURVE = re.compile(r'굽|곡선|커브|교차로|사거리|회전|좌회전|우회전|\b(?:curv\w*|bend\w*|turn\w*|intersection)\b', re.I)


def driving_direction(source):
    text = mask_dialogue(source)
    if _DRIVING.search(text) and not _EXCEPTION.search(text):
        return ("While driving, keep the vehicle centered in its travel lane and aligned with the road's curve, "
                "with wheels on the pavement throughout camera moves and cuts.")
    return ''


def restore_straight_vehicle_motion(plan, source, relations):
    """Recover forward motion only from a unique, already aligned road placement."""
    if not driving_direction(source) or _CURVE.search(mask_dialogue(source)):
        return []
    if re.search(r'좌표|방위각|\bcoordinates?\b|\d+(?:\.\d+)?\s*(?:m\b|km\b|미터)', source, re.I):
        return []
    vehicles = [row for row in plan['subjects'] if row['kind'] == 'prop' and scene_prop_key(row['label']) == 'car']
    roads = [row for row in plan['subjects'] if row['kind'] == 'prop' and scene_environment_type(row['label']) == 'road']
    if len(vehicles) != 1 or len(roads) != 1:
        return []
    car, road = vehicles[0], roads[0]
    ident = car['id']
    if any(track['subject'] in (ident, road['id']) for track in plan['tracks']):
        return []
    if not any(row.get('subject') == ident and row.get('target') == road['id']
               and row.get('kind') == 'supported_by' for row in relations):
        return []
    angle = (car['yaw'] - road['yaw'] + 180) % 360 - 180
    if abs(angle) > 1 and abs(angle) < 179:
        return []
    direction = 1 if abs(angle) <= 1 else -1
    delta = [a - b for a, b in zip(car['position'], road['position'])]
    x, y, _ = _scene_rotate_xy(delta, -road['yaw'])
    half_width = (road['size'][0] - car['size'][0]) / 2
    half_length = (road['size'][1] - car['size'][1]) / 2
    if abs(x) > half_width or abs(y) > half_length:
        return []
    changes = []
    from ..scene.scene_intent import source_scene_sections
    sections = source_scene_sections(source)
    for shot in plan['scenes']:
        card = shot.get('sourceCard')
        if sections and (type(card) is not int or not 0 <= card < len(sections)):
            continue
        if not driving_direction(sections[card]['text'] if sections else source):
            continue
        distance = min(half_length - direction * y, 1.2 * (shot['end'] - shot['start']))
        if distance <= .01:
            break
        y += direction * distance
        offset = _scene_rotate_xy([x, y, delta[2]], road['yaw'])
        plan['tracks'].append({'subject': ident, 'action': 'move', 'target': None,
                               'position': [a + b for a, b in zip(road['position'], offset)],
                               'yaw': car['yaw'], 'start': shot['start'], 'end': shot['end'],
                               'channel': 'movement', 'sourceCard': card, 'sourceBeat': shot.get('sourceBeat', 0)})
        changes.append({'subject': ident, 'target': road['id'], 'reason': 'source_forward_motion_inside_road',
                        'distance': distance, 'start': shot['start'], 'end': shot['end']})
    return changes
