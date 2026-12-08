"""Deterministic post-design corrections; never calls a model."""
from copy import deepcopy
import colorsys
import re
from .resources.scene_props import CATALOG, scene_prop_parts, is_display_prop, scene_environment_type, scene_prop_key, scene_seat_xy


def source_requests_elevation(request):
    if request is None:
        return True
    physical = '\n'.join(line for line in request.splitlines()
        if not re.match(r'^\s*(?:[-*]\s*)?(?:카메라|발성|camera|delivery)\s*[:：]', line, re.I))
    return bool(re.search(
        r'공중|떠\s*있|매달|띄[워운]|부유|높이\s*(?:[:=]?\s*\d|에(?:서)?\b)|고도|좌표|\d+\s*층|'
        r'[\[(]\s*-?\d+(?:\.\d+)?\s*,\s*-?\d+(?:\.\d+)?\s*,\s*-?\d+(?:\.\d+)?\s*[\])]|'
        r'\b(?:float\w*|levitat\w*|suspend\w*|height|altitude|coordinates?|elevated|upper\s+floor)\b',
        physical, re.I))


def correct_scene(design, *, request=None):
    result = deepcopy(design)
    changes = []
    warnings = []
    subjects = {s['id']: s for s in result['subjects']}
    # Catalog furniture uses a base anchor. With no elevated placement or
    # supporting/animation link, a positive base is an unsupported float, not
    # an invitation to swap coordinate axes. Legacy callers without source
    # context retain their prior behavior.
    elevated = source_requests_elevation(request)
    relations=(result.get('spatialContext') or {}).get('relations',[])
    linked={r.get('subject') for r in relations if r.get('kind') in
            ('supported_by','attached_to','inside','moves_with','rides_with')}
    linked.update(a.get('subject') for a in result.get('executionLinks',{}).get('attachments',[]))
    linked.update(a.get('prop') for a in result.get('initialOwnership',[]))
    floor_objects = {'table', 'chair', 'bench', 'sofa', 'bed', 'tree', 'streetlight',
                     'wall', 'door', 'fence', 'shelf', 'stage', 'partition', 'drawer'}
    wall_objects = {'window', 'blackboard'}
    floor_to_ceiling = bool(re.search(r'통유리|바닥부터|floor.to.ceiling', request or '', re.I))
    animated = {track['subject'] for track in result['tracks'] if track.get('action') != 'idle'}
    for subject in subjects.values():
        ident = subject['id']
        if elevated or subject['kind'] != 'prop' or subject.get('geometryLocked') or ident in animated:
            continue
        role = scene_prop_key(subject.get('label'))
        bottom = subject['position'][2]
        mounted_to_wall = any(r.get('subject') == ident and r.get('kind') in ('inside', 'attached_to')
                              and scene_environment_type(subjects.get(r.get('target'), {}).get('label')) == 'wall'
                              for r in relations)
        if role in floor_objects and ident not in linked and bottom > .06:
            height = 0
            reason = 'floor_furniture_base'
        elif (role in wall_objects and (ident not in linked or mounted_to_wall)
              and (bottom > 1.6 or (role == 'window' and bottom < .35
                                    and subject['size'][2] < 2.1 and not floor_to_ceiling))):
            height = 1.0 if role == 'blackboard' else .8
            reason = 'architectural_mount_height'
        else:
            continue
        before = subject['position'][:]
        subject['position'][2] = height
        # Constant idle tracks otherwise put the uncorrected root back on frame one.
        for track in result['tracks']:
            if track['subject'] == ident:
                track['position'][2] = height
        changes.append({'subject': ident, 'field': 'position', 'before': before,
                        'after': subject['position'][:], 'reason': reason})
    # Preview identity colors only: independent of AI colors and input ordering.
    # All body parts consume the subject color when the runtime builds the rig.
    people = sorted((s for s in subjects.values() if s['kind'] == 'human'), key=lambda s: s['id'])
    color_changes = []
    for index, subject in enumerate(people):
        color = [round(c, 4) for c in colorsys.hsv_to_rgb(
            (.03 + index * .618033988749895) % 1, .70, .85)]
        before = deepcopy(subject.get('color'))
        subject['color'] = color
        if before != color:
            color_changes.append({'subject': subject['id'], 'field': 'color', 'before': before,
                            'after': color[:], 'reason': 'distinct_previs_actor_color'})
    for subject in subjects.values():
        environment=scene_environment_type(subject.get('label'))
        if subject['kind']=='prop' and environment and subject['shape']!='box':
            before=subject['shape'];subject['shape']='box'
            changes.append({'subject':subject['id'],'field':'shape','before':before,'after':'box',
                            'reason':'environment_proxy_shape','environmentType':environment})
    for subject in subjects.values():
        environment=scene_environment_type(subject.get('label'))
        if subject['kind'] != 'prop':
            continue
        role = scene_prop_key(subject.get('label'))
        if not elevated and role == 'curtain' and not subject.get('geometryLocked') and subject['id'] not in animated:
            width, depth, height = subject['size']
            if height < .15 * min(width, depth):
                subject['size'] = [width, height, min(depth, 3.2)]
                changes.append({'subject': subject['id'], 'field': 'size',
                                'before': [width, depth, height], 'after': subject['size'][:],
                                'reason': 'vertical_curtain_axes'})
        if environment not in ('stage','floor','road','ceiling','terrain','wall'):
            continue
        if re.search(r'수직|세워|vertical|upright', str(subject.get('label', '')), re.I):
            continue
        before = subject['size'][:]
        # A platform has two broad horizontal axes and a thin vertical axis.
        # Change only the unambiguous case with thickness in the depth slot.
        after=before[:]
        if environment=='wall':
            if before[2]<min(before[:2])*.15:after=[before[0],before[2],before[1]]
        elif before[1]<min(before[0],before[2])*.15:
            after=[before[0],before[2],before[1]]
        elif environment!='stage' and before[0]<min(before[1:])*.15:
            after=[before[2],before[1],before[0]]
        if after!=before:
            subject['size'] = after
            changes.append({'subject':subject['id'], 'field':'size', 'before':before,
                            'after':subject['size'][:], 'reason':'vertical_environment_axes' if environment=='wall' else 'horizontal_support_axes',
                            'environmentType':environment,'axes':['width','depth','height']})
    for subject in subjects.values():
        if subject['kind'] != 'prop' or not is_display_prop(subject.get('label')):
            continue
        if re.search(r'눕|수평|바닥|laid|horizontal|floor', str(subject.get('label', '')), re.I):
            continue
        before = subject['size'][:]
        if before[2] < before[1] * .25:
            subject['size'] = [before[0], before[2], before[1]]
            changes.append({'subject': subject['id'], 'field': 'size', 'before': before,
                            'after': subject['size'][:], 'reason': 'upright_blackboard_axes'
                            if scene_prop_parts(subject.get('label')) == CATALOG['blackboard'][1] else 'upright_display_axes'})
    for subject in subjects.values():
        if subject['kind'] != 'human':
            continue
        before = subject['size'][:]
        # Anisotropic human transforms deform every joint and invalidate contact IK.
        # Ambiguous axes cannot tell us the intended stature: use the canonical rig.
        scale = 1.0 if max(before) / min(before) > 1.5 else before[2]
        subject['size'] = [scale] * 3
        if before != subject['size']:
            changes.append({'subject': subject['id'], 'field': 'size', 'before': before,
                            'after': subject['size'][:], 'reason': 'preserve_human_proportions'})
    seat_members={}
    for track in result['tracks']:
        if track['action']=='sit' and track.get('target'):
            seat_members.setdefault(track['target'],set()).add(track['subject'])
    for actor in subjects.values():
        if actor['kind'] != 'human':
            continue
        support = None;seated_xy=None
        for track in sorted((t for t in result['tracks'] if t['subject'] == actor['id']),
                            key=lambda t: t['start']):
            if track['action'] in ('stand_up', 'move', 'walk', 'run', 'jump', 'fall', 'lie_down', 'lie_prone', 'kneel', 'fly'):
                support = None
            if track['action'] == 'sit':
                prop = subjects.get(track['target'])
                support = prop if prop and prop['kind'] == 'prop' and prop['shape'] == 'box' else None
                if support is None and track.get('target'):
                    warnings.append({'subject': actor['id'], 'reason': 'seat_geometry_unknown'})
                seated_xy=scene_seat_xy(support,actor['position'] if track.get('initialPosture') else track['position'],
                    shared=len(seat_members.get(support['id'],()))>1) if support else None
            if support is not None:
                before = track['position'][:]
                parts = scene_prop_parts(support.get('label'))
                seating = any(parts == CATALOG[key][1] for key in ('chair', 'bench', 'sofa', 'bed'))
                if parts and not seating:
                    warnings.append({'subject': actor['id'], 'reason': 'target_is_not_known_seating'})
                    support = None
                    continue
                surface = parts[0][1][2] + parts[0][2][2] / 2 if seating else 1.
                # Legacy inferred chairs may be undersized; authored geometry and other seats
                # instead determine the animated pelvis height.
                minimum_height = .51 * actor['size'][2]
                if (track.get('initialPosture') and not support.get('geometryLocked')
                        and parts == CATALOG['chair'][1] and support['size'][2] * surface < minimum_height):
                    old_size = support['size'][:]
                    support['size'][2] = minimum_height / surface
                    changes.append({'subject': support['id'], 'field': 'size', 'before': old_size,
                                    'after': support['size'][:], 'reason': 'seat_height_for_actor'})
                top = support['position'][2] + support['size'][2] * surface
                track['position'] = [*(seated_xy or support['position'][:2]), max(0, top - .51 * actor['size'][2])]
                if track['position'] != before:
                    changes.append({'subject': actor['id'], 'field': 'track.position',
                                    'start': track['start'], 'before': before,
                                    'after': track['position'][:], 'reason': 'seat_support_alignment'})
    # A source-linked work surface for seated people must not become a face-high
    # wall. Correct only obvious inferred anchor/height errors, preserving XY.
    for table in subjects.values():
        if table['kind']!='prop' or scene_prop_parts(table.get('label'))!=CATALOG['table'][1]:continue
        context=(result.get('spatialContext') or {}).get('relations',[])
        actors=[subjects[r['subject']] for r in context if r.get('target')==table['id']
            and r.get('subject') in subjects and subjects[r['subject']]['kind']=='human'
            and (subjects[r['subject']].get('initialState') or {}).get('posture')=='sitting']
        if not actors:continue
        # An explicit model field is preserved; local adapter supplies this only
        # when a source statement specifies this object's physical dimensions.
        if table.get('geometryLocked'):continue
        scale=min(a['size'][2] for a in actors)
        top=table['position'][2]+.84*table['size'][2]
        base=min(a['position'][2] for a in actors)
        if top>base+1.06*scale:
            before={'position':table['position'][:],'size':table['size'][:]}
            table['position'][2]=base
            table['size'][2]=.76*scale/.84
            changes.append({'subject':table['id'],'field':'seated_work_surface','before':before,
                'after':{'position':table['position'][:],'size':table['size'][:]},'reason':'seated_work_surface_below_shoulders'})
    return result, {'version': 1, 'changes': changes + color_changes, 'warnings': warnings, 'aiCalls': 0}
