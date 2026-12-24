"""Deterministic post-design corrections; never calls a model."""
from copy import deepcopy
import colorsys
import re
from ..resources.scene_props import CATALOG, scene_prop_parts, is_display_prop, scene_environment_type, scene_prop_key, scene_seat_xy, scene_support_bounds


def source_requests_elevation(request, subject=None, *, use_aliases=True):
    if request is None:
        return True
    physical = '\n'.join(line for line in request.splitlines()
        if not re.match(r'^\s*(?:[-*]\s*)?(?:카메라|발성|camera|delivery)\s*[:：]', line, re.I))
    if subject:
        key = scene_prop_key(subject)
        names = (subject.get('label'), subject.get('id'), *(CATALOG[key][0] if key and use_aliases else ()))
        physical = '\n'.join(clause for clause in re.split(r'\n|[.!?。](?=\s|$)|[,，](?!\s*-?\d)|\band\b|반면', physical, flags=re.I)
                             if any(name and name.casefold() in clause.casefold() for name in names))
        # A dimension such as "table height: 80 cm" is not elevation evidence.
        physical = re.sub(r'\bheight\s*[:=]\s*\d+(?:\.\d+)?\s*(?:cm|m)\b|'
                          r'높이\s*[:=]?\s*\d+(?:\.\d+)?\s*(?:cm|m|센티미터|미터)(?!\s*(?:에|에서|위))',
                          '', physical, flags=re.I)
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
    from .scene_intent import source_scene_sections
    sections = source_scene_sections(request or '')
    opening = request[:request.index(sections[0]['text'])] + sections[0]['text'] if sections else request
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
    first_motion = {}
    for track in result['tracks']:
        if track['action']!='idle':
            ident=track['subject']
            first_motion[ident]=min(first_motion.get(ident,float('inf')),track['start'])
    roles = [scene_prop_key(s) for s in subjects.values() if s['kind']=='prop']
    explicit_dimensions = {s['id'] for s in subjects.values() if s.get('sizeMode')=='dimensions' and any(
        s['label'].casefold() in line.casefold() and re.search(
            r'(?:높이|너비|깊이|가로|세로|크기|치수|\b(?:height|width|depth|size|dimensions)\b)'
            r'\s*[:=]?\s*\d', line, re.I) for line in (request or '').splitlines())}
    for subject in subjects.values():
        ident = subject['id']
        if subject['kind'] != 'prop':
            continue
        subject.pop('floorContact', None)
        subject.pop('floorContactUntil', None)
        motion_time=first_motion.get(ident)
        if subject.get('geometryLocked') or motion_time==0:
            continue
        role = scene_prop_key(subject)
        use_aliases=roles.count(role)<=1
        if (request and role in wall_objects and subject.get('sizeMode') == 'dimensions'
                and ident not in explicit_dimensions and motion_time is None
                and not source_requests_elevation(request, subject, use_aliases=use_aliases)):
            width, depth, height = subject['size']
            if 0 < height <= .25 and min(width, depth) >= 5 * height:
                subject['size'] = [width, height, depth]
                changes.append({'subject': ident, 'field': 'size', 'before': [width, depth, height],
                                'after': subject['size'][:], 'reason': 'wall_fixture_dimension_axes'})
            walls = [subjects.get(r.get('target'), {}) for r in relations
                     if r.get('subject') == ident and r.get('kind') in ('inside', 'attached_to')]
            walls = [wall for wall in walls if scene_environment_type(wall) == 'wall']
            if len(walls) == 1:
                wall = walls[0]
                yaw = wall['yaw'] + (90 if wall['size'][1] > wall['size'][0] else 0)
                if abs((subject['yaw'] - yaw + 90) % 180 - 90) > 1e-6:
                    before = subject['yaw']
                    subject['yaw'] = (yaw + 180) % 360 - 180
                    for track in result['tracks']:
                        if track['subject'] == ident and track['action'] == 'idle':
                            track['yaw'] = subject['yaw']
                    changes.append({'subject': ident, 'field': 'yaw', 'before': before,
                                    'after': subject['yaw'], 'reason': 'wall_fixture_mount_axis'})
        if source_requests_elevation(opening, subject, use_aliases=use_aliases):
            continue
        if motion_time is not None and not any(
                source_requests_elevation(section['text'],subject,use_aliases=use_aliases)
                for section in sections[1:]):
            # A later motion with no scoped source evidence may already begin
            # at an authored elevated root. Preserve the existing trajectory.
            continue
        bottom = subject['position'][2]
        mounted_to_wall = any(r.get('subject') == ident and r.get('kind') in ('inside', 'attached_to')
                              and scene_environment_type(subjects.get(r.get('target'), {}).get('label')) == 'wall'
                              for r in relations)
        if role in floor_objects and ident not in linked:
            subject['floorContact'] = True
            if motion_time is not None:
                subject['floorContactUntil']=motion_time
            if bottom <= .06:
                continue
            height, reason = 0, 'floor_furniture_base'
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
            if track['subject'] == ident and (motion_time is None or
                    track['action']=='idle' and track['start']<motion_time and track['end']<=motion_time):
                track['position'][2] = height
        changes.append({'subject': ident, 'field': 'position', 'before': before,
                        'after': subject['position'][:], 'reason': reason})
    # Preview identity colors only: independent of AI colors and input ordering.
    # All body parts consume the subject color when the runtime builds the rig.
    people = sorted((s for s in subjects.values() if s['kind'] == 'human'), key=lambda s: s['id'])
    from .scene_execution_links import _mentions_entity

    # A standing person beside an architectural feature still uses the floor
    # unless the source or a resolved support establishes an elevated base.
    opening_clauses = re.split(r'[.!?\n,]', opening or '')
    near_fixture = re.compile(r'창가|(?:창문|벽|문)\s*(?:옆|앞|가|근처)|\b(?:beside|by|near) (?:the |a )?(?:window|wall|door)\b', re.I)
    elevated_support = re.compile(r'창턱|단상|계단|사다리|발판|옥상|난간|경사로|\b(?:sill|platform|stairs?|ladder|roof|balcony|ramp)\b', re.I)
    if not elevated and not elevated_support.search(request or ''):
        for subject in people:
            ident = subject['id']
            height = subject['position'][2]
            if (ident in linked or subject.get('geometryLocked') or height <= .06
                    or (subject.get('initialState') or {}).get('posture') != 'standing'):
                continue
            evidence = next((clause.strip() for clause in opening_clauses
                             if near_fixture.search(clause) and _mentions_entity(clause, subject)), None)
            if not evidence:
                continue
            before = subject['position'][:]
            subject['position'][2] = 0
            changes.append({'subject': ident, 'field': 'position', 'before': before,
                            'after': subject['position'][:], 'reason': 'standing_by_fixture_uses_floor',
                            'sourceQuote': evidence})
            for track in result['tracks']:
                if (track.get('subject') == ident and abs(track['position'][2] - height) < 1e-6
                        and track.get('action') not in ('jump', 'fly', 'fall') and not track.get('motionPath')):
                    track['position'][2] = 0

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
        environment=scene_environment_type(subject)
        if subject['kind']=='prop' and environment and subject['shape']!='box':
            before=subject['shape'];subject['shape']='box'
            changes.append({'subject':subject['id'],'field':'shape','before':before,'after':'box',
                            'reason':'environment_proxy_shape','environmentType':environment})
    for subject in subjects.values():
        environment=scene_environment_type(subject)
        if subject['kind'] != 'prop':
            continue
        if subject['id'] in explicit_dimensions:
            continue
        role = scene_prop_key(subject)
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
        if subject['kind'] != 'prop' or not is_display_prop(subject):
            continue
        if subject['id'] in explicit_dimensions:
            continue
        if re.search(r'눕|수평|바닥|laid|horizontal|floor', str(subject.get('label', '')), re.I):
            continue
        before = subject['size'][:]
        if before[2] < before[1] * .25:
            subject['size'] = [before[0], before[2], before[1]]
            changes.append({'subject': subject['id'], 'field': 'size', 'before': before,
                            'after': subject['size'][:], 'reason': 'upright_blackboard_axes'
                            if scene_prop_parts(subject) == CATALOG['blackboard'][1] else 'upright_display_axes'})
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
                parts = scene_prop_parts(support)
                seating = any(parts == CATALOG[key][1] for key in ('chair', 'bench', 'sofa', 'bed'))
                if parts and not seating:
                    warnings.append({'subject': actor['id'], 'reason': 'target_is_not_known_seating'})
                    support = None
                    continue
                surface = scene_support_bounds(support)[1][2]
                # Legacy inferred chairs may be undersized; authored geometry and other seats
                # instead determine the animated pelvis height.
                minimum_height = .51 * actor['size'][2]
                if (track.get('initialPosture') and not support.get('geometryLocked')
                        and support.get('sizeMode')!='dimensions'
                        and parts == CATALOG['chair'][1] and support['size'][2] * surface < minimum_height):
                    old_size = support['size'][:]
                    support['size'][2] = minimum_height / surface
                    changes.append({'subject': support['id'], 'field': 'size', 'before': old_size,
                                    'after': support['size'][:], 'reason': 'seat_height_for_actor'})
                top = support['position'][2] + support['size'][2] * surface
                track['position'] = [*(seated_xy or support['position'][:2]), max(0, top - .51 * actor['size'][2])]
                if track.get('initialPosture') and track['start']==0 and actor['position']!=track['position']:
                    changes.append({'subject':actor['id'],'field':'position','before':actor['position'][:],
                                    'after':track['position'][:],'reason':'initial_seat_root_alignment'})
                    actor['position']=track['position'][:]
                if track['position'] != before:
                    changes.append({'subject': actor['id'], 'field': 'track.position',
                                    'start': track['start'], 'before': before,
                                    'after': track['position'][:], 'reason': 'seat_support_alignment'})
    # A source-linked work surface for seated people must not become a face-high
    # wall. Correct only obvious inferred anchor/height errors, preserving XY.
    for table in subjects.values():
        if table['kind']!='prop' or scene_prop_parts(table)!=CATALOG['table'][1]:continue
        context=(result.get('spatialContext') or {}).get('relations',[])
        actors=[subjects[r['subject']] for r in context if r.get('target')==table['id']
            and r.get('subject') in subjects and subjects[r['subject']]['kind']=='human'
            and (subjects[r['subject']].get('initialState') or {}).get('posture')=='sitting']
        if not actors:continue
        # An explicit model field is preserved; local adapter supplies this only
        # when a source statement specifies this object's physical dimensions.
        if table.get('geometryLocked') or table.get('sizeMode')=='dimensions':continue
        scale=min(a['size'][2] for a in actors)
        surface=scene_support_bounds(table)[1][2]
        top=table['position'][2]+surface*table['size'][2]
        base=min(a['position'][2] for a in actors)
        if top>base+1.06*scale:
            before={'position':table['position'][:],'size':table['size'][:]}
            table['position'][2]=base
            table['size'][2]=.76*scale/surface
            changes.append({'subject':table['id'],'field':'seated_work_surface','before':before,
                'after':{'position':table['position'][:],'size':table['size'][:]},'reason':'seated_work_surface_below_shoulders'})
    return result, {'version': 1, 'changes': changes + color_changes, 'warnings': warnings, 'aiCalls': 0}
