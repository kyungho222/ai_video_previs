"""Source-scoped ensemble pursuit and readable posture transitions."""
import math
import re
from copy import deepcopy

from ..scenario.sections import mask_dialogue
from ..scene.scene_intent import source_scene_sections

_GROUP = re.compile(r'(?P<label>[가-힣A-Za-z][가-힣A-Za-z-]+)\s+(?:무리|떼|집단)(?:에게|한테|가|는|이)?'
                    r'|\b(?:a\s+)?(?:group|crowd|pack|horde)\s+of\s+(?P<english>[A-Za-z -]{2,40})'
                    r'(?=\s+(?:chases?|chased|pursues?|pursued|runs?|follows?)\b|[,.]|$)', re.I)
_CHASE = re.compile(r'쫓|추격|\b(?:chas\w+|pursu\w+)\b', re.I)
_NEGATED = re.compile(r'추격하지\s*않|쫓지\s*않|\b(?:without|not)\s+(?:chasing|pursuing)\b', re.I)


def register_pursuit_groups(registry, source):
    from ..scene.object_union import _CAST_COUNT, _KOREAN_QUANTITIES, _ENGLISH_QUANTITIES
    from ..scene.scene_contract import MAX_PREVIS_HUMANS
    from ..scene.scene_execution_audit import source_locomotion_events

    if registry.get('fixedCast') or 'pursuitGroups' in registry:
        return
    objects = registry['objects']
    sections = source_scene_sections(source) or [{'text': source}]
    runners = source_locomotion_events(source, objects)
    groups = []
    for card, section in enumerate(sections):
        for clause in re.split(r'[.!?。\n]', mask_dialogue(section['text'])):
            match = _GROUP.search(clause)
            if not match or not _CHASE.search(clause) or _NEGATED.search(clause):
                continue
            targets = {event['subject'] for event in runners if event['sourceCard'] == card and event['action'] in ('run', 'walk', 'move')}
            if len(targets) != 1 or any(g['sourceCard'] == card for g in groups):
                continue
            available = min(MAX_PREVIS_HUMANS - sum(row['kind'] == 'human' and row['required'] for row in objects),
                            24 - sum(row['required'] for row in objects))
            numeric = _CAST_COUNT.search(clause[max(0, match.start()-12):match.end()+12])
            token = (numeric['count'] or numeric['english']).casefold() if numeric else ''
            requested = int(token) if token.isdecimal() else (_KOREAN_QUANTITIES.get(token) or _ENGLISH_QUANTITIES.get(token))
            # Unspecified groups share the supported cast budget with principals.
            # Explicit counts retain their size within the existing render capacity.
            count = min(available, requested if requested is not None else max(2, math.isqrt(max(0, available))))
            if count < 2:
                continue
            label = (match['label'] or match['english']).strip()
            ids = []
            for number in range(1, count + 1):
                ident = f'pursuit_{card + 1}_{number}'
                if not any(row['id'] == ident for row in objects):
                    objects.append({'id': ident, 'kind': 'human', 'label': f'{label} 무리 {number}', 'role': None,
                                    'required': True, 'source': 'pursuit_group', 'assetIds': [],
                                    'sourceQuote': clause.strip()})
                ids.append(ident)
            groups.append({'sourceCard': card, 'subject': next(iter(targets)), 'members': ids,
                           'sourceQuote': clause.strip(), 'requestedCount': requested})
    if groups:
        registry['pursuitGroups'] = groups
        registry['candidateIds'] = registry['candidateIds'][:max(0, 24-sum(row['required'] for row in objects))]


def stage_pursuit_groups(plan, registry):
    from ..resources.scene_motion import sample_track

    subjects = {row['id']: row for row in plan['subjects']}
    labels = {row['id']: row['label'] for row in registry['objects']}
    staged = []
    for group in registry.get('pursuitGroups', ()):
        card, target, members = group['sourceCard'], group['subject'], group['members']
        movement = [row for row in plan['tracks'] if row.get('sourceCard') == card
                    and row['subject'] == target and row['action'] in ('walk', 'run', 'move')]
        if not movement:
            continue
        start = min(row['start'] for row in movement)
        end = max(row['end'] for row in movement)
        path = [sample_track(plan, target, start)['position'], *[
            point for row in movement for point in [*row.get('motionPath', ()), row['position']]]]
        dx, dy = [b-a for a,b in zip(path[0], path[-1])][:2]
        distance = math.hypot(dx, dy)
        if distance < .5:
            continue
        along = dx/distance, dy/distance
        yaw = math.degrees(math.atan2(-along[0], along[1]))
        lanes = math.ceil(math.sqrt(len(members)))
        plan['tracks'] = [row for row in plan['tracks']
                          if row['subject'] not in members or row.get('sourceCard') != card]
        for index, ident in enumerate(members):
            lane = (index % lanes - (lanes-1)/2) * .95
            trailing = 1.65 + 1.05*(index//lanes) + .32*(index % lanes)
            points = [[x - along[0]*trailing + along[1]*lane,
                       y - along[1]*trailing - along[0]*lane, z] for x,y,z in path]
            if ident not in subjects:
                shape = {key: deepcopy(value) for key,value in subjects[target].items()
                         if key in ('size', 'sizeMode', 'shape')}
                subjects[ident] = {'id': ident, 'kind': 'human', 'label': labels[ident], 'color': [0.25, 0.36, 0.62], **shape}
                plan['subjects'].append(subjects[ident])
            subjects[ident].update(position=points[0], yaw=yaw)
            plan['tracks'].append({'subject': ident, 'action': movement[0]['action'], 'channel': 'movement',
                                   'position': points[-1], 'yaw': yaw,
                                   'start': start, 'end': end, 'sourceCard': card,
                                   'sourceBeat': movement[0].get('sourceBeat', card), 'target': None,
                                   **({'motionPath': points[1:-1]} if len(points) > 2 else {})})
        for shot in plan['scenes']:
            camera = shot['camera']
            if shot.get('sourceCard') == card and shot['start'] < end and shot['end'] > start and target in camera['focus']:
                camera['focus'] = list(dict.fromkeys([*camera['focus'], *members]))
                camera['framing'] = 'wide'
            elif shot['start'] >= end or shot['end'] <= start:
                camera['focus'] = [actor for actor in camera['focus'] if actor not in members] or [target]
        staged.append({**group, 'start': start, 'end': end})
    if staged:
        plan['tracks'].sort(key=lambda row: row['start'])
    return staged


def frame_floor_seat_transitions(plan):
    for shot in list(plan['scenes']):
        camera = shot['camera']
        if camera['framing'] != 'close' or not any(
            row['action'] == 'sit' and not row.get('target') and row.get('interactionTarget')
            and row['subject'] in camera['focus'] and abs(row['start']-shot['start']) < .05
            for row in plan['tracks']
        ):
            continue
        # Show the descent in frame, then return to the scripted close-up.
        if shot['end'] - shot['start'] < 1.45:
            continue
        close = deepcopy(shot)
        close['start'] = shot['start'] + .95
        close['camera']['transition'] = 'cut'
        shot['end'] = close['start']
        camera['framing'] = 'full'
        camera['transition'] = 'cut'
        plan['scenes'].insert(plan['scenes'].index(shot)+1, close)
