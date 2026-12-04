"""Coordinate-only relative constraints; unsupported relations fail explicitly."""
from copy import deepcopy
import math
import re
from .resources.scene_props import CATALOG, scene_prop_parts
from .resources.scene_motion import initial_posture_action

class RelationError(ValueError):
    pass

_RELATIONS = {'left_of': (0, -1), 'right_of': (0, 1), 'behind': (1, -1), 'in_front_of': (1, 1)}


def normalize_relation_references(design, relations):
    """Resolve only registered IDs or unique exact labels; quarantine uncertainty."""
    objects={s['id']:s for s in design.get('subjects',[])}
    aliases={}
    key=lambda value:' '.join(value.split()).casefold()
    for ident,subject in objects.items():
        for value in (ident,subject.get('label')):
            if isinstance(value,str) and value.strip():aliases.setdefault(key(value),set()).add(ident)
    kept=[];report={'changes':[],'issues':[],'allowedObjectIds':sorted(objects),'aiCalls':0}
    for index,original in enumerate(relations):
        relation=deepcopy(original);candidates={};reason=None;changes=[]
        if not isinstance(relation,dict):reason='malformed_relation'
        else:
            for field in ('subject','target'):
                value=relation.get(field)
                matches=({value} if isinstance(value,str) and value in objects else
                         aliases.get(key(value),set()) if isinstance(value,str) else set())
                candidates[field]=sorted(matches)
                if len(matches)!=1:
                    reason='ambiguous_reference' if len(matches)>1 else reason or 'unknown_reference'
                else:
                    ident=next(iter(matches));relation[field]=ident
                    if ident!=value:changes.append({'path':f'relations[{index}].{field}',
                        'before':value,'after':ident,'reason':'unique_registered_reference'})
            if reason is None and relation['subject']==relation['target']:reason='self_reference'
        if reason:
            report['issues'].append({'stage':'relation_reference','relationIndex':index,'reason':reason,
                'severity':'core','validationStatus':'unverified','original':deepcopy(original),'candidates':candidates})
        else:
            kept.append(relation);report['changes'].extend(changes)
    return kept,report


def prioritize_relations(design, relations, request):
    """Only source-supported directional constraints may relocate authored staging."""
    directions={'left_of':r'왼|좌측|left','right_of':r'오른|우측|right',
        'behind':r'뒤|후방|behind','in_front_of':r'앞|전방|in front'}
    kept=[];rows=[];suppressed=[];distances=[]
    for relation in deepcopy(relations):
        evidence=relation.get('evidence') or ''
        quoted=bool(evidence and evidence in request)
        kind=relation.get('kind');pattern=directions.get(kind)
        opposites={'left_of':'right_of','right_of':'left_of','behind':'in_front_of','in_front_of':'behind'}
        opposite=opposites.get(kind)
        if quoted and pattern and not re.search(pattern,evidence,re.I) and re.search(directions[opposite],evidence,re.I):
            relation['kind']=kind=opposite;pattern=directions[kind]
        explicit=quoted and (pattern is None or bool(re.search(pattern,evidence,re.I)))
        entry={'relation':deepcopy(relation),'priority':'explicit' if explicit else 'inferred',
               'sourceMatched':quoted}
        rows.append(entry)
        if pattern and not explicit:
            suppressed.append({**entry,'reason':'inferred_direction_cannot_relocate_authored_positions'})
        else:kept.append(relation)
        match=re.search(r'(\d+(?:\.\d+)?)\s*(?:m\b|미터)',evidence,re.I) if quoted else None
        if match and pattern and relation.get('subject')!=relation.get('target'):
            distance=float(match[1])
            if 0<distance<=50:
                distances.append({'subject':relation['subject'],'target':relation['target'],
                    'kind':'distance','scope':'initial','referenceFrame':'world','distance':distance,'evidence':evidence})
    # New structured distance relations never rely on scene-specific wording.
    distances.extend(r for r in kept if r.get('kind')=='distance' and isinstance(r.get('distance'),(int,float)))
    kept=[r for r in kept if r.get('kind')!='distance']
    return kept,{'status':'classified','relations':rows,'suppressed':suppressed,'distances':distances}


def prepare_initial_ownership(design,relations,request):
    result=deepcopy(design);objects={s['id']:s for s in result['subjects']}
    links=[];remaining=[];changes=[];warnings=[]
    for link in result.get('initialOwnership',[]):
        evidence=link.get('evidence') or ''
        if (link.get('prop') in objects and objects[link['prop']]['kind']=='prop'
                and link.get('owner') in objects and objects[link['owner']]['kind']=='human'
                and evidence and evidence in request):links.append(deepcopy(link))
        else:warnings.append({'stage':'initial_ownership','reason':'unconfirmed_ownership_evidence','link':deepcopy(link)})
    for r in deepcopy(relations):
        prop=objects.get(r.get('subject'),{});owner=objects.get(r.get('target'),{});e=r.get('evidence') or ''
        releases=[t for t in result['tracks'] if t.get('target')==prop.get('id')
                  and t.get('ownership')=='release' and any(l['prop']==prop.get('id') and l['owner']==t['subject'] for l in links)]
        if (r.get('kind')=='supported_by' and owner.get('kind')=='prop' and releases
                and e and e in request and re.search(r'내려놓|놓으|놓는|put|place|set down',e,re.I)):
            supports={v['target'] for v in relations if v.get('subject')==prop['id'] and v.get('kind')=='supported_by'}
            if len(supports)==1:
                for t in releases:t['releaseTarget']=owner['id']
                changes.append({'prop':prop['id'],'target':owner['id'],'reason':'release_support_is_destination_not_initial_state'})
                continue
        holding=bool(e and e in request and re.search(r'들고|쥐고|잡고|\bhold(?:s|ing)?\b|\bcarrying\b',e,re.I))
        hand=('left' if re.search(r'왼손|left hand',e,re.I) else 'right' if re.search(r'오른손|right hand',e,re.I) else None)
        if r.get('kind')=='supported_by' and prop.get('kind')=='prop' and owner.get('kind')=='human' and holding and hand:
            link={'prop':prop['id'],'owner':owner['id'],'hand':hand,'evidence':e}
            if not any(l['prop']==link['prop'] for l in links):links.append(link)
            changes.append({'before':r,'after':link,'reason':'initial_hand_ownership_not_support_plane'})
        else:remaining.append(r)
    if links or 'initialOwnership' in result:result['initialOwnership']=links
    return result,remaining,{'changes':changes,'warnings':warnings}


def _reanchor_inherited_roots(result, origins):
    """Inherited stationary poses follow placement; explicit destinations stay absolute."""
    changes=[]
    for actor in result['subjects']:
        before=origins[actor['id']]
        if actor['position']==before:continue
        for track in result['tracks']:
            if (track['subject']==actor['id'] and track['action'] in ('idle','dance','turn','crouch')
                    and not track.get('motion') and track.get('position')==before):
                track['position']=actor['position'][:]
                changes.append({'subject':actor['id'],'start':track['start'],'field':'track.position',
                    'before':before[:],'after':track['position'][:],'reason':'inherited_root_follows_initial_placement'})
    return changes


def apply_initial_distances(design,distances,limits=None):
    result=deepcopy(design);objects={s['id']:s for s in result['subjects']};changes=[]
    for r in distances:
        a,b=objects.get(r['subject']),objects.get(r['target'])
        if not a or not b:continue
        dx,dy=a['position'][0]-b['position'][0],a['position'][1]-b['position'][1]
        current=math.hypot(dx,dy);desired=r['distance']
        if abs(current-desired)<1e-4:continue
        if current<1e-6:raise RelationError('거리 보정의 방향이 불명확합니다.')
        delta=[dx*(desired/current-1),dy*(desired/current-1)]
        policy=(limits or {}).get(a['id'],{})
        if policy.get('locked'):raise RelationError('명시된 거리와 고정 위치가 충돌합니다.')
        if policy.get('maxTranslation') is not None and math.hypot(*delta)>policy['maxTranslation']:
            raise RelationError('거리 보정이 허용 이동 범위를 초과합니다.')
        before=a['position'][:];a['position'][:2]=[v+d for v,d in zip(a['position'][:2],delta)]
        changes.append({'subject':a['id'],'target':b['id'],'before':before,'after':a['position'][:],
                        'reason':'explicit_initial_distance'})
    changes.extend(_reanchor_inherited_roots(result,{s['id']:s['position'][:] for s in design['subjects']}))
    return result,changes


def recalculate_relative_execution(design,request):
    """Recompute target-relative paths after placement; absolute paths are untouched."""
    from .resources.scene_motion import sample_track
    result=deepcopy(design);objects={s['id']:s for s in result['subjects']};changes=[];warnings=[]
    for t in result['tracks'][:]:
        if t['action'] not in ('walk','run','move'):continue
        motion=t.get('motion')
        if isinstance(motion,dict) and motion.get('reference')=='absolute':continue
        if isinstance(motion,dict) and motion.get('reference')=='target' and t.get('target') not in objects:
            candidates={other.get('target') for other in result['tracks']
                if other['subject']==t['subject'] and other is not t
                and other.get('sourceBeat')==t.get('sourceBeat')
                and other['start']<t['end'] and other['end']>t['start']
                and other.get('target') in objects and other.get('target')!=t['subject']
                and other['action'] in ('point','reach','turn','handshake','push','pull')}
            if len(candidates)==1:
                t['target']=next(iter(candidates))
            else:
                warnings.append({'stage':'movement','subject':t['subject'],
                    'reason':'relative_movement_target_unresolved','candidates':sorted(candidates)})
                continue
        if t.get('target') not in objects:continue
        if not isinstance(motion,dict):
            intent=' '.join(s['description'] for s in result['scenes'] if s.get('sourceBeat')==t.get('sourceBeat'))
            evidence=[v.strip() for v in re.split(r'[\n.!?]+',request) if re.search(r'다가|접근|approach|closer',v,re.I)]
            if len(evidence)!=1 or not re.search(r'closer|approach|다가|접근',intent,re.I):continue
            quote=evidence[0];step=re.search(r'한\s*걸음|one\s+step',quote,re.I)
            amount=re.search(r'(\d+(?:\.\d+)?)\s*(?:m\b|미터)',quote,re.I)
            motion={'reference':'target','distance':.6 if step else float(amount[1]) if amount else None,'evidence':quote}
        if motion.get('reference')!='target':continue
        origin=sample_track(result,t['subject'],t['start'])['position']
        target=sample_track(result,t['target'],t['start'])['position']
        actor=objects[t['subject']];partner=objects[t['target']]
        dx,dy=target[0]-origin[0],target[1]-origin[1];distance=math.hypot(dx,dy)
        clearance=max(.2,(actor['size'][0]+partner['size'][0])*.25+.15)
        requested=motion.get('distance')
        # Leave room for an explicitly bounded approach when only inferred initial
        # staging crowded a stationary, unconstrained partner. Never move a locked,
        # supported or independently moving target to manufacture a successful step.
        protected=any(t['target'] in (r['subject'],r['target']) for r in result.get('executionConstraints',{}).get('distances',[]))
        constrained=any(r.get('subject')==t['target'] for r in result.get('spatialContext',{}).get('relations',[]))
        policy=derive_movement_limits(request,result).get(t['target'],{})
        dynamic=any(v['subject']==t['target'] and (v['action'] in ('move','walk','run','fly','jump','sit','lie_down')
            or v['action']=='turn' and v.get('motion')) for v in result['tracks'])
        extra=clearance+requested-distance if isinstance(requested,(int,float)) else 0
        if (0<extra<=2 and distance>1e-6 and not protected and not constrained and not dynamic
                and not policy.get('locked') and policy.get('maxTranslation') is None
                and partner['kind']=='human' and initial_posture_action(partner) is None
                and motion.get('evidence') and motion['evidence'] in request):
            old=partner['position'][:]
            partner['position'][:2]=[partner['position'][0]+dx*extra/distance,partner['position'][1]+dy*extra/distance]
            changes.append({'subject':partner['id'],'before':old,'after':partner['position'][:],
                'reason':'initial_clearance_for_explicit_approach'})
            target=sample_track(result,t['target'],t['start'])['position']
            dx,dy=target[0]-origin[0],target[1]-origin[1];distance=math.hypot(dx,dy)
        available=max(0,distance-clearance)
        amount=motion.get('distance');amount=available if amount is None else min(available,max(0,amount))
        endpoint=[origin[0]+dx*amount/max(distance,1e-9),origin[1]+dy*amount/max(distance,1e-9),origin[2]]
        before=deepcopy(t);end=t['end']
        t.update(position=endpoint,motion=deepcopy(motion))
        # Reserve the remainder for a completed stop, without delaying concurrent speech.
        stop=min(end-1/24,t['start']+max(.25,amount/(1.6 if t['action']=='run' else .9)))
        if stop-t['start']>=1/24:
            t['end']=stop
            hold={**deepcopy(t),'action':'idle','start':stop,'end':end,'position':endpoint[:],
                  'channel':'movement','motion':None}
            result['tracks'].append(hold)
        changes.append({'subject':t['subject'],'target':t['target'],'before':before,'after':deepcopy(t),
                        'clearance':clearance,'reason':'target_relative_destination_and_stop'})
        if amount<1e-6:warnings.append({'stage':'movement','subject':t['subject'],'reason':'no_clear_approach_distance'})
    result['tracks'].sort(key=lambda t:t['start'])
    return result,{'status':'performed' if changes else 'not_needed','changes':changes,'warnings':warnings}


def connect_legacy_gaze(design,request):
    """Bounded recovery: source explicitly locks the lower body and says head-turn.

    Targets must already be structured IDs. Never infer gaze from target alone.
    """
    result=deepcopy(design);changes=[]
    lock_match=re.search(r'(?:하체|몸|body).{0,30}(?:방향|direction).{0,20}(?:변경하지|유지|fixed|unchanged)',request,re.I)
    locked=bool(lock_match)
    head_source=bool(re.search(r'고개.{0,30}돌|머리.{0,30}돌|turn.{0,20}head',request,re.I))
    if not locked or not head_source:return result,changes
    objects={s['id']:s for s in result['subjects']}
    for s in result['subjects']:
        initial=s.get('initialState') or {}
        if initial.get('posture')=='sitting' and initial.get('facingTarget'):
            before=initial.get('facingPart')
            initial['facingPart']='head'
            changes.append({'subject':s['id'],'field':'initialState.facingPart','before':before,'after':'head',
                            'sourceQuote':lock_match.group(0),'reason':'source_locked_body_initial_look_is_head'})
    for t in result['tracks']:
        intent=' '.join(s['description'] for s in result['scenes'] if s.get('sourceBeat')==t.get('sourceBeat'))
        if (t.get('tracking') is None and t['action'] in ('idle','speak') and t.get('target') in objects
                and objects[t['target']]['kind']=='human' and re.search(r'head|고개|머리',intent,re.I)):
            before=deepcopy(t)
            t.update(bodyPart='head',tracking='continuous')
            changes.append({'subject':t['subject'],'target':t['target'],'before':before,'after':deepcopy(t),
                            'sourceQuote':lock_match.group(0),'reason':'source_head_turn_uses_structured_target'})
    return result,changes


def prepare_initial_contacts(design, relations, request):
    """Resolve unambiguous already-seated starts without inventing spatial relations."""
    result, kept, changes = deepcopy(design), deepcopy(relations), []
    people = [s for s in result.get('subjects', []) if s.get('kind') == 'human']
    # A unique declared seat is sufficient evidence; reuse the existing sit solver.
    objects={s['id']:s for s in result.get('subjects',[])}
    for actor in people:
        initial=actor.get('initialState') or {}
        if initial.get('posture')!='sitting' or initial.get('facingPart') is not None:continue
        shared=[r for r in kept if r.get('kind')=='supported_by' and r.get('subject')==actor['id']
            and r.get('evidence') and r['evidence'] in request and re.search(r'나란히|side.by.side',r['evidence'],re.I)]
        if len(shared)!=1:continue
        seat=shared[0]['target'];partner=initial.get('facingTarget')
        if seat not in objects or not any(r.get('subject')==partner and r.get('target')==seat and r.get('kind')=='supported_by' for r in kept):continue
        before=actor['yaw'];actor['yaw']=objects[seat]['yaw'];initial['facingPart']='head'
        for track in result['tracks']:
            if track['subject']==actor['id'] and track['yaw']==before and track['action']!='turn':track['yaw']=actor['yaw']
        changes.append({'subject':actor['id'],'field':'initialState.facingPart','before':None,'after':'head',
            'reason':'side_by_side_seating_uses_head_gaze','sourceQuote':shared[0]['evidence']})
        if actor['yaw']!=before:
            changes.append({'subject':actor['id'],'field':'yaw','before':before,'after':actor['yaw'],
                'reason':'shared_seat_body_orientation','sourceQuote':shared[0]['evidence']})
    for relation in kept[:]:
        quote=relation.get('evidence')
        actor=objects.get(relation.get('subject'),{})
        if (relation.get('kind')=='supported_by' and actor.get('kind')=='human' and initial_posture_action(actor)=='sit'
                and isinstance(quote,str) and quote and quote in str(request or '')
                and re.search(r'사이에\s*두고|\b(?:sitting|seated)\b.*\bacross\b.*\bfrom\b',quote,re.I)
                and not re.search(r'위에|위에서|\bon\s+top\b|\bsupported\s+by\b',quote,re.I)):
            kept.remove(relation)
            changes.append({'relation':relation,'reason':'between_is_not_support_contact',
                'status':'rejected_relation','sourceQuote':quote})
    added=False
    for actor in people:
        if initial_posture_action(actor)!='sit':continue
        initial=[t for t in result.get('tracks',[]) if t['subject']==actor['id'] and t['start']==0]
        if any(t['action'] in ('sit','walk','run','move','jump','fly','lie_down') for t in initial):continue
        seats=list(dict.fromkeys(r.get('target') for r in kept if r.get('subject')==actor['id']
            and r.get('kind')=='supported_by' and r.get('target') in objects
            and any(scene_prop_parts(objects[r['target']].get('label'))==CATALOG[k][1]
                    for k in ('chair','bench','sofa','bed'))))
        if len(seats)!=1:continue
        end=min((t['end'] for t in initial),default=result['scenes'][0]['end'])
        result['tracks'].append({'subject':actor['id'],'action':'sit','channel':'posture',
            'start':0,'end':end,'position':actor['position'][:],'yaw':actor['yaw'],
            'target':seats[0],'initialPosture':True})
        changes.append({'subject':actor['id'],'target':seats[0],'reason':'initial_state_uses_declared_seat'})
        added=True
    if added:
        from .scene_correction import correct_scene
        result,repair=correct_scene(result)
        changes.extend(repair['changes'])
        result['tracks'].sort(key=lambda t:t['start'])
        people=[s for s in result['subjects'] if s['kind']=='human']
    # Structured initial poses identify actors directly; no cast-size heuristic is needed.
    for actor in people:
        posture = initial_posture_action(actor)
        initial_tracks = [t for t in result.get('tracks',[]) if t['subject']==actor['id']
                          and t['start']==0 and t['action']==posture]
        if posture and len(initial_tracks)==1:
            track=initial_tracks[0]
            before=actor['position'][:]
            actor['position']=track['position'][:]
            track['initialPosture']=True
            changes.append({'subject':actor['id'],'field':'initialPosture','before':before,
                            'after':actor['position'][:],'reason':'structured_initial_posture'})
    if changes or any((p.get('initialState') or {}).get('posture') is not None for p in people):
        return result, kept, {'changes':changes}
    # With several people, an unqualified sentence does not identify who sits.
    if len(people) != 1:
        return result, kept, {'changes': changes}
    sentences = re.split(r'[.!?\n]+', str(request or ''))
    seated = any(re.search(r'(?:앉아|앉은\s*(?:채|상태)|앉아\s*있|\bseated\b|\bsitting\b)', s, re.I)
                 and not re.search(r'(?:앉기\s*전|앉으려|앉았다가|앉아\s*일어나|sit\s+down)', s, re.I)
                 for s in sentences)
    if not seated:
        return result, kept, {'changes': changes}
    actor = people[0]
    tracks = [t for t in result.get('tracks', []) if t.get('subject') == actor.get('id') and t.get('action') == 'sit' and t.get('start') == 0]
    if len(tracks) != 1:
        return result, kept, {'changes': changes}
    track = tracks[0]
    if not any(s.get('id') == track.get('target') and s.get('kind') == 'prop' for s in result.get('subjects', [])):
        return result, kept, {'changes': changes}
    related = [r for r in kept if isinstance(r, dict) and r.get('subject') == actor['id'] and r.get('target') == track['target']]
    directional = re.compile(r'앞|뒤|왼쪽|오른쪽|좌측|우측|\b(?:front|behind|left|right)\b', re.I)
    # Preserve any actual positional instruction; it may require a transition.
    if any(directional.search(str(r.get('evidence') or '')) for r in related):
        return result, kept, {'changes': changes}
    for r in related:
        if r.get('scope') == 'initial' and r.get('evidence') and r['evidence'] in str(request or ''):
            kept.remove(r)
            changes.append({'relation': r, 'reason': 'contact_evidence_does_not_specify_relative_position'})
        else:
            return deepcopy(design), deepcopy(relations), {'changes': []}
    before = actor['position'][:]
    actor['position'] = track['position'][:]
    track['initialPosture'] = True
    changes.append({'subject': actor['id'], 'field': 'initialPosture', 'before': before,
                    'after': actor['position'][:], 'reason': 'explicit_initial_seated_state'})
    return result, kept, {'changes': changes}


def build_anchor_catalog(design):
    """Approximate local-space anchors, not evaluated Blender mesh geometry."""
    catalog = {}
    for obj in design.get('subjects', []):
        ident = obj.get('id')
        if not ident:
            continue
        if obj.get('kind') == 'human':
            points = {'feet': [0, 0, 0], 'pelvis': [0, 0, .93],
                      'left_hand': [-.32, 0, .94], 'right_hand': [.32, 0, .94],
                      'head': [0, 0, 1.76]}
        else:
            points = {'base': [0, 0, 0], 'center': [0, 0, .5], 'top': [0, 0, 1]}
            parts = scene_prop_parts(obj.get('label'))
            if parts and any(parts == CATALOG[key][1] for key in ('chair', 'bench', 'sofa', 'bed')):
                points['seat'] = [0, 0, parts[0][1][2] + parts[0][2][2] / 2]
        catalog[ident] = {'source': 'estimated', 'coordinateSystem': 'local_normalized' if obj.get('kind') != 'human' else 'local_rig', 'points': points}
    return catalog


def build_dependency_graph(design, relations):
    objects = {obj['id']: [] for obj in design.get('subjects', []) if obj.get('id')}
    def add(parent, child):
        if parent in objects and child in objects and child not in objects[parent]:
            objects[parent].append(child)
    for relation in relations:
        if isinstance(relation, dict):
            add(relation.get('target'), relation.get('subject'))
    for track in design.get('tracks', []):
        add(track.get('target'), track.get('subject'))
    for link in design.get('initialOwnership',[]):add(link['owner'],link['prop'])
    cameras = {str(i): list(scene.get('camera', {}).get('focus') or [])
               for i, scene in enumerate(design.get('scenes', []))}
    return {'objects': objects, 'cameras': cameras}


def derive_movement_limits(text, design):
    # Only lock human roots when the user explicitly requires people to stay put.
    if re.search(r'(?:인물|캐릭터|멤버|사람).{0,20}위치.{0,12}(?:고정|유지)', str(text or ''), re.S):
        return {obj['id']: {'locked': True} for obj in design.get('subjects', [])
                if obj.get('kind') == 'human' and obj.get('id')}
    return {}


def apply_relations(design, relations, *, limits=None):
    result = deepcopy(design)
    subjects = {s.get('id'): s for s in result.get('subjects', [])}
    tracks = result.get('tracks', [])
    corrections = []
    limits = limits or {}
    origins = {ident: obj['position'][:] for ident, obj in subjects.items()}
    constraints = []
    for r in relations:
        if not isinstance(r, dict):
            raise RelationError('객체 관계가 올바른 형식이 아닙니다.')
        a, b, kind, scope = r.get('subject'), r.get('target'), r.get('kind'), r.get('scope')
        if a not in subjects or b not in subjects or a == b:
            raise RelationError('객체 관계의 대상 ID가 없거나 중복됩니다: ' + str((a, b)))
        if kind not in _RELATIONS or scope not in ('initial', 'entire'):
            raise RelationError('지원하지 않는 객체 관계 또는 적용 구간입니다: ' + str((kind, scope)))
        axis, sign = _RELATIONS[kind]
        reference = r.get('referenceFrame', 'world')
        direction = [1. if i == axis else 0. for i in range(3)]
        if reference == 'screen':
            shots = result.get('scenes', [])
            if not shots:
                raise RelationError('화면 관계를 계산할 기준 카메라가 없습니다.')
            angle = math.radians(shots[0]['camera'].get('azimuth', 0))
            direction = [-math.cos(angle), math.sin(angle), 0] if axis == 0 else [math.sin(angle), math.cos(angle), 0]
        elif reference == 'object':
            angle = math.radians(subjects[b].get('yaw', 0))
            direction = [math.cos(angle), math.sin(angle), 0] if axis == 0 else [-math.sin(angle), math.cos(angle), 0]
        elif reference != 'world':
            raise RelationError('지원하지 않는 공간 기준입니다: ' + str(reference))
        constraints.append((a, b, direction, sign, scope, kind, reference))
    def points(key, scope):
        values = [subjects[key]['position']]
        if scope == 'entire':
            values += [t['position'] for t in tracks if t.get('subject') == key and isinstance(t.get('position'), list)]
        return values
    for _ in range(max(1, len(constraints) * 4)):
        changed = False
        for a, b, direction, sign, scope, kind, reference in constraints:
            ap, bp = points(a, scope), points(b, scope)
            # A conservative envelope keeps a persistent relation across all keyframes.
            half_a = sum(abs(d)*v for d,v in zip(direction, subjects[a].get('size', [1,1,1]))) / 2
            half_b = sum(abs(d)*v for d,v in zip(direction, subjects[b].get('size', [1,1,1]))) / 2
            def projection(p): return sum(d*v for d,v in zip(direction,p))
            gap = max(.2, half_a + half_b + .1)
            limit = (min(projection(p) for p in bp) - gap) if sign < 0 else (max(projection(p) for p in bp) + gap)
            extreme = max(projection(p) for p in ap) if sign < 0 else min(projection(p) for p in ap)
            delta = min(0, limit - extreme) if sign < 0 else max(0, limit - extreme)
            if abs(delta) > 1e-7:
                policy = limits.get(a, {})
                if policy.get('locked'):
                    raise RelationError('고정된 객체는 관계 보정을 위해 이동할 수 없습니다: ' + str(a))
                proposed = subjects[a]['position'][:]
                proposed = [v+d*delta for v,d in zip(proposed,direction)]
                distance = math.dist(proposed, origins[a])
                maximum = policy.get('maxTranslation')
                if maximum is not None and (type(maximum) not in (int, float) or not math.isfinite(maximum) or maximum < 0 or distance > maximum + 1e-7):
                    raise RelationError('객체 관계 보정이 허용 이동 범위를 초과합니다: ' + str(a))
                for p in ap:
                    p[:] = [v+d*delta for v,d in zip(p,direction)]
                    if any(not math.isfinite(v) or abs(v) > 50 for v in p):
                        raise RelationError('객체 관계를 허용 좌표 범위에서 만족할 수 없습니다: ' + str((a,b,kind)))
                corrections.append({'subject': a, 'target': b, 'kind': kind, 'direction': direction, 'referenceFrame': reference, 'offset': round(delta,4)})
                changed = True
        if not changed:
            return result, {'relations': deepcopy(relations), 'corrections': corrections, 'status': 'passed',
                            'anchors': build_anchor_catalog(result),
                            'dependencies': build_dependency_graph(result, relations), 'limits': deepcopy(limits)}
    raise RelationError('객체 관계가 서로 충돌하거나 보정 후에도 유지되지 않습니다.')


def reconcile_relations(design, relations, *, limits=None):
    """Apply relations, recompute known dependent poses and recheck constraints."""
    from .scene_correction import correct_scene
    adjusted, report = apply_relations(design, relations, limits=limits)
    if not report['corrections']:
        report['dependencyCorrections'] = []
        return adjusted, report
    root_changes=_reanchor_inherited_roots(adjusted,{s['id']:s['position'][:] for s in design['subjects']})
    # An occupied initial seat and its actor form one placement unit. Carry the
    # seat's offset with the corrected actor before rerunning the existing sit fit.
    originals={s['id']:s for s in design['subjects']}
    objects={s['id']:s for s in adjusted['subjects']}
    for seat in adjusted['subjects']:
        occupants=list(dict.fromkeys(t['subject'] for t in adjusted['tracks'] if t['action']=='sit'
            and t.get('initialPosture') and t.get('target')==seat['id']))
        if not occupants:continue
        offsets=[[objects[a]['position'][i]-originals[a]['position'][i] for i in range(2)] for a in occupants]
        if any(math.dist(offsets[0],d)>1e-6 for d in offsets[1:]):
            raise RelationError('공유 좌석의 초기 착석 위치 보정이 서로 충돌합니다.')
        delta=offsets[0]
        if any(abs(v)>1e-6 for v in delta):
            desired=[v+d for v,d in zip(originals[seat['id']]['position'][:2],delta)]
            displacement=[v-p for v,p in zip(desired,seat['position'][:2])]
            policy=(limits or {}).get(seat['id'],{})
            maximum=policy.get('maxTranslation')
            if ((policy.get('locked') and math.dist(desired,originals[seat['id']]['position'][:2])>1e-6)
                    or (maximum is not None and math.dist(desired,originals[seat['id']]['position'][:2])>maximum+1e-6)):
                raise RelationError('초기 착석 보정이 좌석의 허용 이동 범위를 초과합니다.')
            for row in [seat]+[t for t in adjusted['tracks'] if t['subject']==seat['id']]:
                row['position'][:2]=[v+d for v,d in zip(row['position'][:2],displacement)]
            report.setdefault('seatCorrections',[]).append({'subject':seat['id'],'occupants':occupants,
                'offset':delta,'reason':'occupied_initial_seat_follows_placement'})
    dependent, dependent_report = correct_scene(adjusted)
    _, recheck = apply_relations(dependent, relations, limits=limits)
    if recheck['corrections']:
        raise RelationError('의존 동작을 재계산하면 객체 관계가 다시 위반됩니다.')
    report['dependencyCorrections'] = root_changes+dependent_report['changes']
    report['dependencyWarnings'] = dependent_report['warnings']
    report['anchors'] = build_anchor_catalog(dependent)
    report['dependencies'] = build_dependency_graph(dependent, relations)
    return dependent, report
