"""Resolve support and root-state transitions before animation and camera execution."""
from copy import deepcopy
import math
import re
from ai_video.video_higgsfield_jutsu.python_backend.previs.resources.scene_props import (
    CATALOG,
    scene_prop_parts,
)
from ai_video.video_higgsfield_jutsu.python_backend.contracts.scene_contract import action_channel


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
    parts = scene_prop_parts(subject.get('label'))
    top = max(p[1][2] + p[2][2]/2 for p in parts) if parts else 1.
    return subject['position'][2] + subject['size'][2] * top


def recover_generated_supports(design,relations,added,request):
    """Recover missing initial foot support, never bury a new support's base."""
    report={'relations':[],'skipped':[],'aiCalls':0,'executionConfirmed':False}
    objects={row['id']:row for row in design.get('subjects',[])}
    occupied={row.get('subject') for row in relations if row.get('kind') in
              ('supported_by','inside','parented_to','attached_to','moves_with')}
    source=str(request or '')
    clauses=[row.strip() for row in re.split(r'[.!?\n]+',source) if row.strip()]
    candidates={}
    for entry in added:
        target=objects.get(entry.get('id'));key=entry.get('type')
        if not target or target.get('kind')!='prop' or key not in CATALOG:continue
        aliases=CATALOG[key][0];size=target['size'];base=target['position'][2]
        broad_surface=min(size[:2])>=2 and size[2]<=min(size[:2])*.15
        evidence=None
        for clause in clauses:
            if re.search(r'앉|sitting|seated|없|금지|하지\s*않|\b(?:not|never|without)\b',clause,re.I):continue
            if not re.search(r'서서|서\s*있|선다|노래|춤|걷|뛰|공연|\b(?:stands?|standing|sing\w*|danc\w*|perform\w*|walk\w*|jump\w*)\b',clause,re.I):continue
            on_surface=any(re.search(re.escape(alias)+r'\s*위(?:에|에서|의)?',clause,re.I)
                or re.search(r'\bon\s+(?:the\s+|a\s+)?'+re.escape(alias)+r'\b',clause,re.I)
                or broad_surface and re.search(re.escape(alias)+r'에서',clause,re.I) for alias in aliases)
            if on_surface:evidence=clause;break
        if not evidence:continue
        top=support_top(target)
        angle=math.radians(-target.get('yaw',0));c,s=math.cos(angle),math.sin(angle)
        for actor in objects.values():
            ident=actor['id']
            if actor.get('kind') not in ('human','quadruped') or ident in occupied or actor.get('heldBy'):continue
            tracks=[row for row in design.get('tracks',[]) if row.get('subject')==ident]
            if any(row.get('start',0)<=0 and row.get('action') in ('fly','fall','sit','crouch','lie_down') for row in tracks):continue
            if min(abs(actor['position'][2]-base),abs(actor['position'][2]-top))>.03:continue
            dx,dy=actor['position'][0]-target['position'][0],actor['position'][1]-target['position'][1]
            x,y=c*dx-s*dy,s*dx+c*dy
            half=.25*actor['size'][2] if actor['kind']=='human' else max(actor['size'][:2])/2
            if abs(x)+half>size[0]/2 or abs(y)+half>size[1]/2:continue
            candidates.setdefault(ident,[]).append(dict(subject=ident,target=target['id'],kind='supported_by',
                scope='initial',evidence=evidence,referenceFrame='world',start=None,end=None,offset=None))
    for ident,rows in candidates.items():
        if len(rows)==1:report['relations'].append(rows[0])
        else:report['skipped'].append({'subject':ident,'reason':'ambiguous_generated_support','targets':[row['target'] for row in rows]})
    return deepcopy(relations)+deepcopy(report['relations']),report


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
    for actor in result['subjects']:
        if actor['kind'] != 'human' and actor['id'] not in links:
            continue
        ident = actor['id']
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
        base = support_top(support) if support else 0 if initial_seat else actor['position'][2]
        state = {'rootAnchor':'feet' if actor['kind']=='human' else 'base', 'supportId':support['id'] if support else None,
                 'supportHeight':base, 'status':'resolved' if support or base==0 else 'inherited',
                 'transitions':[]}
        actors[ident]=state
        if support and not initial_seat:
            change(actor,[*actor['position'][:2],base],ident,'position','support_surface_root')
        seated = False
        for t in tracks:
            action = t['action']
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
            if grounded and support and not support.get('roadPath'):
                angle=math.radians(-support.get('yaw',0))
                dx,dy=t['position'][0]-support['position'][0],t['position'][1]-support['position'][1]
                x,y=math.cos(angle)*dx-math.sin(angle)*dy,math.sin(angle)*dx+math.cos(angle)*dy
                if abs(x)>support['size'][0]/2 or abs(y)>support['size'][1]/2:
                    grounded=False
                    mode='unresolved_support_exit'
                    warnings.append({'subject':ident,'start':t['start'],'reason':mode})
            if grounded:
                change(t,[*t['position'][:2],base],ident,'track.position','grounded_root_on_support')
            state['transitions'].append({'start':t['start'],'end':t['end'],'action':action,'mode':mode,
                                         'rootPosition':t['position'][:]})
    return result, {'version':1, 'actors':actors,'supports':deepcopy(supports),
                    'changes':changes,'warnings':warnings,'aiCalls':0}


def inherit_direction_state(value):
    """Only absent fields inherit. Explicit values/nulls retain their meaning."""
    result=deepcopy(value);changes=[]
    states={s['id']:{k:deepcopy(s[k]) for k in ('position','yaw') if k in s}
            for s in result.get('subjects',[]) if isinstance(s,dict) and isinstance(s.get('id'),str)}
    targets={}
    for i,beat in enumerate(result.get('beats',[])):
        actions=beat.get('actions',[])
        for j,action in enumerate(actions):
            ident=action.get('subject');state=states.get(ident)
            if state is None:continue
            for key in ('position','yaw'):
                if key not in action and key in state:
                    action[key]=deepcopy(state[key])
                    changes.append({'path':f'beats[{i}].actions[{j}].{key}','before':None,
                                    'after':deepcopy(action[key]),'reason':'inherit_persistent_state'})
            signature=(ident,action.get('action'))
            if 'target' not in action and signature in targets:
                action['target']=deepcopy(targets[signature])
                changes.append({'path':f'beats[{i}].actions[{j}].target','before':None,
                                'after':deepcopy(action['target']),'reason':'inherit_persistent_state'})
            if 'target' in action:targets[signature]=deepcopy(action['target'])
            # Sequential root changes inherit the preceding endpoint, including
            # changes inside the same authored beat. Overlays never own roots.
            if action_channel(action.get('action')) in ('movement','posture'):
                for key in ('position','yaw'):
                    if key in action:state[key]=deepcopy(action[key])
    return result,changes


def verified_scene_change(identifier, quote, source):
    """Reuse one source-grounded boundary policy for state and delivery."""
    from ai_video.video_higgsfield_jutsu.python_backend.previs.planning.scene_intent import source_quote_match
    return bool(isinstance(identifier,str) and identifier and isinstance(quote,str) and quote
        and source_quote_match(quote,source)
        and not re.search(r'금지|하지\s*않|없이|\b(?:no|not|without|never)\b',quote,re.I)
        and (re.search(r'장소.{0,12}(?:전환|변경)|다음\s*날|시간.{0,8}(?:점프|경과)|new location|time jump',quote,re.I)
             or identifier.casefold() in quote.casefold() and re.search(r'cut to|전환|이동|장면',quote,re.I)))


def build_scene_continuity(scene, execution):
    """Semantic state/deltas, separate from measured camera segment numbering."""
    from ai_video.video_higgsfield_jutsu.python_backend.previs.planning.scene_intent import source_quote_match
    design=scene.get('sceneExecutionDesign') or scene.get('sceneDesign') or {}
    source=str(scene.get('request') or scene.get('scenePrompt') or '')
    duration=execution.get('sourceDuration',0);groups=[]
    current={'id':'continuous-0','start':0,'end':duration,'reason':'same_space_and_time'}
    for shot in design.get('scenes',[]):
        quote=shot.get('sceneChangeEvidence');identifier=shot.get('sceneId')
        explicit=verified_scene_change(identifier,quote,source)
        if explicit and shot.get('start',0)>current['start']:
            current['end']=shot['start'];groups.append(current)
            current={'id':identifier,'start':shot['start'],'end':duration,'reason':'verified_location_change','sourceQuote':quote}
    groups.append(current)
    initial=[];deltas=[]
    deferred=execution.get('deferredExpressions') or []
    owners=((execution.get('interactionEvidence') or {}).get('ownershipTransitions') or [])
    for obj in execution.get('objects',[]):
        rows=obj.get('samples') or []
        if not rows:continue
        first=rows[0];ident=obj['objectId'];state={'objectId':ident,'identity':'asset_mapping_is_persistent',
            'proxyAnchor':deepcopy(first.get('worldPosition')),'facing':first.get('worldYaw')}
        posture=next((a.get('posture') or a.get('action') for a in first.get('actions',[])
            if a.get('posture') or a.get('action') in ('sit','crouch','lie_down')),None)
        intended=next((r for r in deferred if r.get('objectId')==ident and (r.get('start') or 0)==0
                        and r.get('action') in ('seated_near','seated_on')),None)
        if intended:state.update(posture='seated',postureSource='retained_user_intent',contactTarget=intended.get('target'))
        elif posture:state.update(posture=posture,postureSource='opening_proxy_action; first_image_resolves_phase')
        opening_owners=next((r for r in owners if r.get('object')==ident and (r.get('time') or 0)==0),None)
        if opening_owners:state['owners']=deepcopy(opening_owners.get('owners',[]))
        initial.append(state)
        previous=None
        for row in rows:
            actions=[{k:deepcopy(v) for k,v in a.items() if k!='evidence'} for a in row.get('actions',[])]
            if previous is not None and actions!=previous:
                deltas.append({'time':row['time'],'objectId':ident,'actions':actions,
                               'meaning':'change_only_named_channels; inherit other state'})
            previous=actions
    return {'version':'scene-continuity-v1','initialFrameAuthority':'first_frame_defines_visible_cast_environment_pose_position_and_contacts',
        'default':'inherit prior physical state; camera segment changes never reset objects',
        'persistent':['asset_identity','wardrobe','environment','posture','relative_placement','prop_ownership','contact'],
        'sceneGroups':groups,'initialStates':initial,'stateChanges':deltas,
        'ownershipChanges':deepcopy([r for r in owners if (r.get('time') or 0)>0]),
        'explicitUserChangesOverride':True,
        'proxyAnchorMeaning':'proxy transforms are not foot positions or proof of standing; use opening image and semantic relations'}


def verify_camera_constraints(design, request):
    """Only source-verified numeric requirements lock an AI-selected fit value."""
    from ai_video.video_higgsfield_jutsu.python_backend.previs.planning.scene_intent import source_quote_match
    result=deepcopy(design);audit=[]
    for index,shot in enumerate(result.get('scenes',[])):
        setup=shot.get('camera') or {}
        quotes=[q for q in (setup.get('directionEvidence'),setup.get('numericConstraintEvidence'))
            if q and source_quote_match(q,request) and not re.search(r'금지|하지\s*않|\b(?:not|never|without)\b',q,re.I)]
        for key,flag in (('lens','lensRequired'),('minimumOccupancy','minimumOccupancyRequired')):
            value=setup.get(key);required=False
            quote=None
            if quotes and type(value) in (int,float):
                number=format(value if key=='lens' else value*100,'g')
                unit=r'\s*(?:mm|밀리미터)' if key=='lens' else r'\s*%'
                quote=next((q for q in quotes if re.search(r'(?<![\d.])'+re.escape(number)+unit,q,re.I)),None)
                required=quote is not None
            setup[flag]=required
            if value is not None:audit.append({'shot':index,'field':key,'value':value,
                'classification':'user_required' if required else 'internal_fit_goal',
                'sourceQuote':quote if required else None})
        if quotes:setup.setdefault('numericConstraintEvidence',quotes[0])
    return result,audit
