"""Evidence-scoped relation normalization before any coordinate mutation."""
from copy import deepcopy
import re

INTERIOR=re.compile(r'내부|차\s*안|탑승|운전|\b(?:inside|driving|drives?|riding|back seat)\b',re.I)
SEATED_IN=re.compile(r'내부|차\s*안|탑승|운전|\b(?:inside|driving|seated in|sitting in|back seat)\b',re.I)
OUTER=re.compile(r'지붕|윗면|옥상|위에\s*(?:서|앉)|\b(?:roof|on top|top surface|outside|stands? on)\b',re.I)
NEGATED=re.compile(r'(?:운전|탑승)\s*(?:하지|하지는|안)|\b(?:not|never|without)\b.{0,20}\b(?:inside|driv\w*|riding)\b',re.I)


# Meaning families, not object/scenario exceptions. A quoted sentence alone is not proof.
RELATION_CUES={
    'supported_by':r'바닥|지면|위(?:에|에서).{0,12}(?:서|놓|올|앉)|지지|받치|\b(?:supported by|on top|stands? on|standing on|floor|on stage|on the stage|rests? on)\b',
    'inside':r'내부|안(?:에|에서)|탑승|타고|탄\s*채|\b(?:inside|within|riding in|seated in|sitting in)\b',
    'attached_to':r'부착|붙어|붙인|연결|착용|매달|\b(?:attach\w*|fasten\w*|mounted|worn|wearing)\b',
    'parented_to':r'부착|붙어|연결|착용|매달|\b(?:attach\w*|parented|mounted|carried)\b',
    'moves_with':r'실려|운반|싣|부착|붙어|\b(?:carried|mounted|attached|moves? (?:with|together))\b',
    'touching':r'접촉|맞닿|닿아|손을?\s*잡|손잡|\b(?:touch\w*|contact|holding hands)\b',
    'left_of':r'왼쪽|좌측|\bleft\b','right_of':r'오른쪽|우측|\bright\b',
    'behind':r'뒤(?:에|쪽|편)|\bbehind\b','in_front_of':r'앞(?:에|쪽|편)|\bin front\b',
}
_PHYSICAL={'supported_by','inside','attached_to','parented_to','moves_with','touching'}
_RELATION_NEGATION=re.compile(r'(?:부착|접촉|지지|고정|연결|탑승)(?:하|되)?지\s*(?:않|말)|'
    r'(?:붙|닿)지\s*(?:않|말)|\b(?:not|never|without)\b.{0,24}(?:attach|touch|contact|support|inside|carried)|'
    r'\bno\s+(?:contact|attachment|support)\b',re.I)


def relation_meaning(kind,evidence,source):
    from ai_video.video_higgsfield_jutsu.python_backend.previs.planning.scene_intent import source_quote_match
    quote=str(evidence or '');source=str(source or '')
    grounded=bool(source_quote_match(quote,source))
    pattern=RELATION_CUES.get(kind)
    if not pattern:return {'semanticMatch':None,'sourceVerified':grounded,'interpretation':'not_classified'}
    if grounded and _RELATION_NEGATION.search(quote):
        return {'semanticMatch':False,'sourceVerified':True,'interpretation':'negated_relation'}
    cue=bool(re.search(pattern,quote,re.I))
    if kind=='supported_by' and re.search(r'앉|\b(?:sitting|seated)\b',quote,re.I) and not re.search(r'서\s*있|standing|stands?',quote,re.I):
        return {'semanticMatch':False if grounded else None,'sourceVerified':grounded,'interpretation':'posture_or_placement'}
    return {'semanticMatch':cue if grounded else None,'sourceVerified':grounded,
            'interpretation':'physical' if kind in _PHYSICAL else 'relative_placement'}


def review_source_relations(relations,source,objects=None):
    """Gate authored constraints before references, coordinates or runtime requirements."""
    from ai_video.video_higgsfield_jutsu.python_backend.previs.planning.scene_intent import source_quote_match
    objects=objects or {};kept=[]
    audit={'changes':[],'rejectedRelations':[],'assessments':[],'aiCalls':0}
    for index,original in enumerate(relations if isinstance(relations,list) else []):
        if not isinstance(original,dict):kept.append(deepcopy(original));continue
        row=deepcopy(original);kind=row.get('kind')
        assessment=relation_meaning(kind,row.get('evidence'),source)
        child=objects.get(row.get('subject'),{});parent=objects.get(row.get('target'),{})
        # A paraphrase may be accepted only with both exact endpoint names in
        # the same source clause and that clause's corresponding meaning cue.
        if assessment['semanticMatch'] is None and kind in RELATION_CUES:
            a=[child.get('id'),child.get('label')];b=[parent.get('id'),parent.get('label')]
            clauses=re.split(r'[.!?\n]',str(source or ''))
            for clause in clauses:
                if (any(token and token in clause for token in a) and any(token and token in clause for token in b)
                        and re.search(RELATION_CUES[kind],clause,re.I) and not _RELATION_NEGATION.search(clause)):
                    assessment.update(semanticMatch=True,sourceVerified=True,sourceClause=clause,interpretation='exact_endpoint_source_clause');break
        duplicate=(kind in ('attached_to','parented_to','moves_with')
                   and child.get('kind')=='prop' and child.get('heldBy')==row.get('target')
                   and parent.get('kind')=='human')
        # Existing seating recovery needs the original relation until posture
        # anchoring is applied; it must not become load-bearing validation.
        seating=kind=='supported_by' and assessment['interpretation']=='posture_or_placement'
        coordinated_people=(kind=='moves_with' and child.get('kind')=='human' and parent.get('kind')=='human'
                            and not re.search(r'업고|안고|운반|\b(?:carried|carrying|attached|mounted)\b',str(row.get('evidence') or ''),re.I))
        rejected=(duplicate or coordinated_people or assessment['semanticMatch'] is False and not seating
                  or kind in _PHYSICAL and assessment['semanticMatch'] is None and not seating)
        scope_source=str(row.get('evidence') or '') if source_quote_match(row.get('evidence'),str(source or '')) else assessment.get('sourceClause','')
        assessment.update(relationIndex=index,scopeClaim=row.get('scope'),
                          scopeOrigin='user_persistence' if re.search(r'내내|계속|유지|throughout|entire|remain',scope_source,re.I) else 'model_or_initial_state')
        audit['assessments'].append(assessment)
        if rejected:
            reason='ownership_uses_existing_hand_binding' if duplicate else 'coordinated_people_are_not_rigid_parenting' if coordinated_people else 'relation_not_grounded_in_user_meaning'
            audit['rejectedRelations'].append({'relationIndex':index,'originalRelation':deepcopy(original),
                'reason':reason,'assessment':deepcopy(assessment),'forwardAsRequired':False})
            audit['changes'].append({'relationIndex':index,'before':deepcopy(original),'after':None,'reason':reason})
            continue
        if kind in ('left_of','right_of','behind','in_front_of') and row.get('scope')=='entire' and assessment['scopeOrigin']!='user_persistence':
            row['scope']='initial'
            audit['changes'].append({'relationIndex':index,'before':deepcopy(original),'after':deepcopy(row),'reason':'initial_placement_is_not_lifetime_constraint'})
        kept.append(row)
    return kept,audit


def normalize_relationships(relations, request, duration):
    original=deepcopy(relations);removed={};source=str(request or '')
    def window(r):return (r.get('start') or 0,duration if r.get('end') is None else r['end'])
    if INTERIOR.search(source) and not OUTER.search(source) and not NEGATED.search(source):
        for i,row in enumerate(original):
            if row.get('kind')!='supported_by' or not SEATED_IN.search(str(row.get('evidence') or '')):continue
            if OUTER.search(str(row.get('evidence') or '')) or NEGATED.search(str(row.get('evidence') or '')):continue
            inside=[(j,r) for j,r in enumerate(original) if r.get('kind')=='inside'
                    and (r.get('subject'),r.get('target'))==(row.get('subject'),row.get('target'))
                    and window(r)==window(row) and INTERIOR.search(str(r.get('evidence') or ''))
                    and not (r.get('scope')=='initial' and r.get('end') is None)
                    and not OUTER.search(str(r.get('evidence') or ''))
                    and not NEGATED.search(str(r.get('evidence') or ''))]
            if len(inside)==1:
                removed[i]=dict(relationIndex=i,before=deepcopy(row),after=None,
                    retainedRelationIndex=inside[0][0],reason='evidenced_interior_not_outer_surface',
                    evidence=dict(source=source,inside=inside[0][1].get('evidence'),support=row.get('evidence')))
    kept=[r for i,r in enumerate(original) if i not in removed]
    return kept,dict(original=original,relations=deepcopy(kept),changes=list(removed.values()),
                     originalIndices=[i for i in range(len(original)) if i not in removed],aiCalls=0)


def normalize_scene_semantics(design, relations, request, duration):
    """Separate load-bearing, placement, posture and possession before coordinates."""
    from ai_video.video_higgsfield_jutsu.python_backend.previs.resources.scene_props import CATALOG, scene_prop_parts
    value=deepcopy(design)
    objects={s['id']:s for s in value['subjects']}
    # Raw model candidates are gated at the common response/recovery boundary.
    # This execution API also accepts already-authored structured constraints.
    kept,audit=normalize_relationships(relations,request,duration)
    audit.update(seatedProxies=[],groundTargets=[],deferredExpressions=[],warnings=[])
    for actor in objects.values():
        prop=objects.get(actor.get('heldBy'))
        # A reciprocal prop->human edge proves which end is the owner. Do not
        # guess how an ambiguous or nonreciprocal carrying relation was intended.
        if (actor.get('heldBy')==actor['id'] or actor['kind']=='human' and prop and prop['kind']=='prop'
                and prop.get('heldBy')==actor['id']):
            before={k:deepcopy(actor.get(k)) for k in ('heldBy','heldHand')}
            actor['heldBy']=None
            actor.pop('heldHand',None)
            audit['changes'].append(dict(subject=actor['id'],before=before,
                after={'heldBy':None},reason='reciprocal_possession_owner_direction'))
    source=str(request or '')
    seated=re.compile(r'앉(?:은|는|았|아)|앉아|앉은\s*(?:채|상태)|\b(?:seated|sitting)\b',re.I)
    near=re.compile(r'\b(?:sitting|seated)\s+(?:at|beside|behind|in\s+front\s+of|next\s+to)\b|(?:앞|옆|근처).{0,12}앉',re.I)
    outer=re.compile(r'\b(?:on\s+top|standing\s+on|sitting\s+on|seated\s+on)\b|위(?:에|에서)?.{0,12}(?:앉|서\s*있)',re.I)
    result=[];indices=[]
    for index,row in zip(audit['originalIndices'],kept):
        actor,target=objects.get(row.get('subject')),objects.get(row.get('target'))
        parts=scene_prop_parts(target.get('label')) if target else None
        seat=target and any(parts==CATALOG[k][1] for k in ('chair','bench','sofa','bed'))
        evidence=str(row.get('evidence') or '')
        explicit_outer=bool(outer.search(evidence))
        # User evidence wins if it explicitly places someone on this surface.
        aliases=[target.get('label','')] if target else []
        if target:
            aliases.extend(a for names,geometry in CATALOG.values() if geometry==parts for a in names)
        for word in aliases:
            if not word:continue
            explicit_outer |= bool(re.search(r'(?:standing|sitting|seated)\s+on\s+(?:top\s+of\s+)?(?:the\s+)?'+re.escape(word)+r'\b',source,re.I)
                or re.search(re.escape(word)+r'\s*위(?:에|에서)?.{0,16}(?:앉|서\s*있)',source,re.I))
        seated_contact=bool((seat or explicit_outer) and seated.search(evidence) and seated.search(source)
            and not re.search(r'standing|서\s*있|일어서',evidence,re.I))
        if (row.get('kind')=='supported_by' and actor and actor['kind']=='human'
                and target and target['kind']=='prop'
                and (seated_contact or not seat and (near.search(evidence) or seated.search(evidence)) and seated.search(source) and not explicit_outer)
                and not re.search(r'앉지\s*(?:않|말)|not\s+(?:seated|sitting)',source,re.I)):
            audit['changes'].append(dict(relationIndex=index,before=deepcopy(row),after=None,
                reason='seated_contact_uses_posture_anchor' if seated_contact else 'seated_near_is_not_load_bearing'))
            audit['deferredExpressions'].append(dict(objectId=actor['id'],action='seated_on' if seated_contact else 'seated_near',target=target['id'],
                start=row.get('start') or 0,end=duration if row.get('end') is None else row['end'],
                originalRelation=deepcopy(row),representation='minimal_seated_proxy',executionConfirmed=False,
                status='deferred_to_video_model',instruction='Preserve the seated conversation near the object; reconstruct the seat and natural contact. The object is not the actor\'s ground.'))
            if (not row.get('start')
                    and not re.search(r'then\s+sit|sit\s+down|앉기\s*전|앉으려',source,re.I)):
                audit['seatedProxies'].append(dict(subject=actor['id'],target=target['id'],seat=bool(seated_contact)))
            if (any(parts==CATALOG[k][1] for k in ('table','chair','bench','sofa','bed'))
                    and not re.search(r'공중|떠\s*있|들려|floating|suspended|elevated|raised',source,re.I)):
                audit['groundTargets'].append(target['id'])
        else:
            result.append(row);indices.append(index)
    audit.update(relations=deepcopy(result),originalIndices=indices)
    return value,result,audit


def apply_semantic_proxies(design, audit):
    """Use existing posture/placement primitives, then rebuild all dependents."""
    import math
    from ai_video.video_higgsfield_jutsu.python_backend.previs.planning.scene_background import _bounds
    value=deepcopy(design);objects={s['id']:s for s in value['subjects']}
    duration=max((s['end'] for s in value['scenes']),default=0)
    angle=math.radians(value['scenes'][0]['camera']['azimuth'])
    back=[-math.sin(angle),-math.cos(angle)]
    planes=[e for e in (value.get('spatialPlan') or {}).get('environments',[])
            if e.get('kind')=='plane' and e.get('surfaceZ')==0]
    if planes:
        constrained={r.get('subject') for r in audit.get('relations',[]) if r.get('kind') in
            ('supported_by','inside','attached_to','parented_to','moves_with')}
        for ident in set(audit.get('groundTargets',[])):
            obj=objects[ident]
            if ident in constrained or obj.get('heldBy') or any(t['subject']==ident for t in value['tracks']):continue
            if obj['position'][2]!=0:
                before=obj['position'][:];obj['position'][2]=0
                audit['changes'].append(dict(subject=ident,before=before,after=obj['position'][:],
                    reason='stationary_seating_furniture_on_declared_ground'))
    applied=set()
    for proxy in audit.get('seatedProxies',[]):
        ident=proxy['subject'];actor=objects[ident];target=objects[proxy['target']]
        if ident in applied:continue
        tracks=[t for t in value['tracks'] if t['subject']==ident]
        # Explicit root motion/posture remains authoritative.
        root_tracks=[t for t in tracks if t.get('channel') in ('movement','posture') or t['action'] in
               ('move','walk','run','sit','jump','fall','dance','turn','crouch','lie_down')]
        if any(t['start']<=0 for t in root_tracks):
            audit['warnings'].append(dict(subject=ident,reason='seated_proxy_preserves_authored_root'))
            continue
        applied.add(ident)
        before=actor['position'][:]
        lo,hi=_bounds(actor);tlo,thi=_bounds(target)
        if proxy.get('seat'):
            from ai_video.video_higgsfield_jutsu.python_backend.previs.resources.scene_props import scene_prop_parts
            from ai_video.video_higgsfield_jutsu.python_backend.previs.planning.scene_state import support_top
            actor['position']=[*target['position'][:2],max(0,support_top(target)-.51*actor['size'][2])]
        elif all(lo[i]<thi[i]+.05 and tlo[i]<hi[i]+.05 for i in range(3)):
            # Move the proxy away from the initial camera, leaving the surface
            # in front; keep lateral positions, IDs, action timing and targets.
            support_extent=sum(abs(back[i])*(thi[i]-tlo[i])/2 for i in (0,1))
            actor_extent=sum(abs(back[i])*(hi[i]-lo[i])/2 for i in (0,1))
            center=[(tlo[i]+thi[i])/2 for i in (0,1)]
            offset=sum((actor['position'][i]-center[i])*back[i] for i in (0,1))
            distance=max(0,support_extent+actor_extent+.10-offset)
            actor['position'][:2]=[actor['position'][i]+back[i]*distance for i in (0,1)]
        if not proxy.get('seat'):actor['position'][2]=0
        if any(abs(v)>50 for v in actor['position']):
            actor['position']=before
            audit['warnings'].append(dict(subject=ident,reason='seated_proxy_exceeds_scene_bounds'))
            continue
        first_change=min((t['start'] for t in root_tracks),default=duration)
        for track in tracks:
            if track['start']<first_change:track['position']=actor['position'][:]
        value['tracks'].append(dict(subject=ident,action='sit',start=0,end=first_change,
            position=actor['position'][:],yaw=actor['yaw'],target=target['id'] if proxy.get('seat') else None,channel='posture',initialPosture=True))
        audit['changes'].append(dict(subject=ident,before=before,after=actor['position'][:],
            reason='minimal_seated_pose_with_clearance'))
    value['tracks'].sort(key=lambda t:(t['start'],t['end'],t['subject']))
    return value
