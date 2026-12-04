"""Resolve support and root-state transitions before animation and camera execution."""
from copy import deepcopy
import math
import re
from .resources.scene_props import CATALOG, scene_prop_parts, scene_support_bounds, scene_geometry_base, scene_seat_xy
from .scene_contract import action_channel
from .resources.scene_motion import face_camera_yaw, sample_track, execution_sample_frames


def resolve_initial_states(design):
    """Resolve semantic facing only after layout/support correction, without a turn interval."""
    result = deepcopy(design)
    objects = {s['id']:s for s in result['subjects']}
    report = {'subjects':[], 'changes':[], 'warnings':[], 'aiCalls':0}
    for actor in result['subjects']:
        initial = actor.get('initialState')
        if not isinstance(initial, dict):
            continue
        target_id = initial.get('facingTarget')
        before = actor['yaw']
        row = {'subject':actor['id'], 'posture':initial.get('posture'),
               'facingTarget':target_id, 'position':actor['position'][:],
               'beforeYaw':before, 'afterYaw':before, 'status':'resolved'}
        if target_id is not None:
            target = objects.get(target_id)
            reason = ('invalid_facing_target' if target is None or target_id == actor['id'] else
                      'coincident_facing_target' if math.dist(actor['position'][:2],target['position'][:2]) < 1e-6 else None)
            if reason:
                row.update(status='unresolved', reason=reason)
                report['warnings'].append({'stage':'initial_state','subject':actor['id'],
                    'target':target_id,'reason':reason})
            else:
                if initial.get('facingPart')=='head':
                    row.update(facingPart='head',headYaw=face_camera_yaw(actor['position'],target['position'],before)-before)
                    report['subjects'].append(row)
                    continue
                actor['yaw'] = face_camera_yaw(actor['position'],target['position'],before)
                row.update(afterYaw=actor['yaw'],targetPosition=target['position'][:])
                # Inherited idle/movement headings must not rotate back to the AI placeholder.
                # A later authored turn or a different heading remains an explicit state change.
                for track in sorted((t for t in result['tracks'] if t['subject']==actor['id']),key=lambda t:t['start']):
                    if track.get('channel') in ('gesture','vocal','gaze'):
                        continue
                    if track['action']=='turn':
                        # A source turn follows the corrected initial orientation.
                        # Target-facing turns derive their heading at runtime instead.
                        if (not track.get('target') and not track.get('motion')
                                and abs((track['yaw']-actor['yaw']+180)%360-180)<1e-6
                                and abs(abs((track['yaw']-before+180)%360-180)-180)<1e-6):
                            track['yaw'] += actor['yaw']-before
                        break
                    if abs(track['yaw']-before)>1e-6:
                        break
                    track['yaw'] = actor['yaw']
                if abs(actor['yaw']-before)>1e-6:
                    report['changes'].append({'subject':actor['id'],'field':'yaw','before':before,
                        'after':actor['yaw'],'target':target_id,'reason':'initial_facing_from_corrected_positions'})
        report['subjects'].append(row)
    return result, report


def normalize_support_relations(design, relations, request):
    objects = {s['id']: s for s in design['subjects']}
    supports, spatial, changes = [], [], []
    for original in relations:
        relation = deepcopy(original)
        target = objects.get(relation.get('target'), {})
        evidence = relation.get('evidence', '')
        parts = scene_prop_parts(target.get('label'))
        surface = next((key for key in ('stage', 'table') if parts == CATALOG[key][1]), None)
        aliases = CATALOG[surface][0] if surface else ()
        explicit_support = (surface and isinstance(evidence, str) and evidence and evidence in request and any(
            re.search(re.escape(alias) + r'(?:에서|\s*위(?:에|에서)?)', evidence, re.I)
            or re.search(r'\bon\s+(?:the\s+)?' + re.escape(alias) + r'\b', evidence, re.I)
            for alias in aliases))
        if relation.get('kind') == 'supported_by':
            supports.append(relation)
        elif explicit_support and relation.get('kind') in ('in_front_of', 'behind'):
            relation.update(kind='supported_by', referenceFrame='world')
            supports.append(relation)
            changes.append({'before':deepcopy(original), 'after':deepcopy(relation),
                            'reason':'support_evidence_is_not_depth'})
        else:
            spatial.append(relation)
    return supports, spatial, changes


def support_top(subject):
    top = scene_support_bounds(subject)[1][2]
    return subject['position'][2] + subject['size'][2] * top


def _support_contains(subject, position):
    angle=math.radians(-subject.get('yaw',0))
    dx,dy=position[0]-subject['position'][0],position[1]-subject['position'][1]
    x=(math.cos(angle)*dx-math.sin(angle)*dy)/subject['size'][0]
    y=(math.sin(angle)*dx+math.cos(angle)*dy)/subject['size'][1]
    low,high=scene_support_bounds(subject)
    return low[0]-.02<=x<=high[0]+.02 and low[1]-.02<=y<=high[1]+.02


def validate_support_state(design,supports):
    objects={s['id']:s for s in design['subjects']};issues=[];checks=[]
    duration=max((s['end'] for s in design['scenes']),default=0)
    frames=execution_sample_frames(design,1,max(1,round(duration*24)))
    for relation in supports:
        actor=objects.get(relation.get('subject'));target=objects.get(relation.get('target'))
        if not actor or not target:continue
        for frame in frames:
            time=(frame-1)/24
            if relation.get('scope')=='initial' and frame!=1:continue
            state=sample_track(design,actor['id'],time)
            if state['action'] in ('jump','fly','fall','lie_down') or state.get('posture') in ('fall','lie_down'):continue
            seated=state['action']=='sit' or state.get('posture')=='sit'
            height=state['position'][2]+(.51*actor['size'][2] if seated else scene_geometry_base(actor))
            reason=('outside_support_footprint' if not _support_contains(target,state['position']) else
                    'support_contact_height_mismatch' if abs(height-support_top(target))>.06 else None)
            check={'subject':actor['id'],'target':target['id'],'time':time,'status':'mismatch' if reason else 'matched'}
            checks.append(check)
            if reason:issues.append({**check,'stage':'support_revalidation','reason':reason})
    return {'passed':not issues,'status':'sampled' if checks else 'not_applicable',
            'checks':checks,'issues':issues,'evidence':'execution_sampler','aiCalls':0}


def resolve_scene_state(design, supports):
    result = deepcopy(design)
    objects = {s['id']:s for s in result['subjects']}
    changes, warnings, actors = [], [], {}
    links = {}
    for relation in supports:
        a, b = relation.get('subject'), relation.get('target')
        if a not in objects or b not in objects or a == b:
            warnings.append({'reason':'invalid_support_reference', 'relation':deepcopy(relation)})
            continue
        links.setdefault(a, []).append(b)
    def change(row, position, subject, field, reason):
        before = row['position'][:]
        if before != position:
            row['position'] = position
            changes.append({'subject':subject, 'field':field,'before':before,'after':position[:],'reason':reason})
    dependency_links={key:value[:] for key,value in links.items()}
    for relation in (result.get('spatialContext') or {}).get('relations',[]):
        if relation.get('kind')=='supported_by' and relation.get('subject') in objects and relation.get('target') in objects:
            dependency_links.setdefault(relation['subject'],[])
            if relation['target'] not in dependency_links[relation['subject']]:
                dependency_links[relation['subject']].append(relation['target'])
    ordered=[];visited=set();stack=[];cyclic=set()
    def visit(ident):
        if ident in stack:
            cyclic.update(stack[stack.index(ident):]);return
        if ident in visited:return
        stack.append(ident)
        for target in dependency_links.get(ident,[]):visit(target)
        stack.pop();visited.add(ident);ordered.append(objects[ident])
    for ident in objects:visit(ident)
    for actor in ordered:
        ident = actor['id']
        if ident in cyclic:
            warnings.append({'subject':ident,'reason':'cyclic_support_relations'})
            actors[ident]={'status':'unresolved','transitions':[]}
            continue
        if actor['kind'] != 'human' and ident not in links:
            continue
        tracks = sorted((t for t in result['tracks'] if t['subject'] == ident), key=lambda t:t['start'])
        targets = links.get(ident, [])
        support = objects[targets[0]] if len(targets)==1 else None
        if len(targets)>1:
            warnings.append({'subject':ident,'reason':'ambiguous_support'})
        if support and (support.get('kind')!='prop' or support.get('shape')!='box'
                        or any(t['subject']==support['id'] and t['position']!=support['position'] for t in result['tracks'])):
            warnings.append({'subject':ident,'support':support['id'],'reason':'unsupported_moving_or_nonplanar_support'})
            actors[ident]={'rootAnchor':'feet','supportId':support['id'],'status':'unresolved','transitions':[]}
            continue
        initial_seat = next((t for t in tracks if t['start']==0 and t['action']=='sit' and t.get('initialPosture')), None)
        if support and initial_seat and initial_seat.get('target') not in (None,support['id']):
            warnings.append({'subject':ident,'support':support['id'],'seatTarget':initial_seat['target'],
                             'reason':'initial_seat_support_conflict'})
            actors[ident]={'rootAnchor':'feet','supportId':support['id'],'status':'unresolved','transitions':[]}
            continue
        seated_initial=bool(initial_seat or (actor.get('initialState') or {}).get('posture')=='sitting')
        surface= support_top(support) if support else None
        offset=.51*actor['size'][2] if seated_initial else scene_geometry_base(actor)
        base = max(0,surface-offset) if support else 0 if initial_seat else actor['position'][2]
        state = {'rootAnchor':'feet', 'supportId':support['id'] if support else None,
                  'supportHeight':surface if support else base, 'status':'resolved' if support or base==0 else 'inherited',
                 'transitions':[]}
        actors[ident]=state
        if support:
            xy=scene_seat_xy(support,actor['position'],shared=sum(support['id'] in values for values in links.values())>1) if seated_initial and any(
                scene_prop_parts(support.get('label'))==CATALOG[k][1] for k in ('chair','bench','sofa','bed')) else actor['position'][:2]
            change(actor,[*xy,base],ident,'position','initial_seat_alignment' if xy!=actor['position'][:2] else 'support_surface_root')
        seated = seated_initial
        root_position=actor['position'][:]
        root_yaw=actor['yaw']
        for t in tracks:
            action = t['action']
            if action=='idle':
                change(t,root_position[:],ident,'track.position','idle_inherits_root')
                t['yaw']=root_yaw
            elif action=='turn' and not t.get('motion'):
                change(t,root_position[:],ident,'track.position','turn_preserves_root')
            mode = 'grounded'
            if action == 'sit':
                seated = True
                mode = 'seated'
            elif action in ('fly','fall','lie_down'):
                mode = 'airborne' if action=='fly' else 'special_posture'
                seated = False
            elif action == 'jump':
                mode = 'jump_from_support'
                seated = False
            elif action in ('walk','run','move','dance'):
                seated = False
            elif seated:
                mode = 'seated'
            grounded = mode in ('grounded','jump_from_support')
            if grounded and support:
                if not _support_contains(support,t['position']):
                    grounded=False
                    mode='unresolved_support_exit'
                    warnings.append({'subject':ident,'start':t['start'],'reason':mode})
            if grounded or (mode=='seated' and support):
                desired=surface-(.51*actor['size'][2] if mode=='seated' else scene_geometry_base(actor)) if support else base
                change(t,[*t['position'][:2],max(0,desired)],ident,'track.position','grounded_root_on_support')
            state['transitions'].append({'start':t['start'],'end':t['end'],'action':action,'mode':mode,
                                         'rootPosition':t['position'][:]})
            if t.get('channel') not in ('gesture','vocal','gaze'):
                root_position=t['position'][:]
                root_yaw=t['yaw']
    return result, {'version':1, 'actors':actors,'supports':deepcopy(supports),
                    'changes':changes,'warnings':warnings,'aiCalls':0}
