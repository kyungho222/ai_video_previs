"""Conservative action inventory and measured execution coverage; never an LLM judge."""
import re as _audit_re

_ACTION_WORDS={
    'pickup':r'pick\s*up|집(?:기|어|고|는|는다)',
    'give':r'hand\w*\s+(?:it\s+)?to|pass\w*|건네|전달',
    'throw':r'throw\w*|던지|던진', 'catch':r'catch\w*|받기|받는|받고|받아',
    'place':r'put\s+down|place\w*|내려놓|내려\s*놓',
    'lift':r'lift\w*|들어\s*올|들어올', 'release':r'release\w*|손을\s*놓',
    'handshake':r'handshake|shake\w*\s+hand|악수',
    'approach':r'approach\w*|접근|다가(?:가|간|오|온)',
    'turn':r'turn\w*\s+toward|몸을\s*돌',
    'wave':r'wav\w*|손을\s*흔',
    'arms_up':r'양팔.{0,12}(?:들|올)|raise\w*\s+(?:both\s+)?arms'}


def _audit_action_owner(request, offset, subjects):
    """Distinguish production movement from actor movement using local subjects."""
    prefix=_audit_re.split(r'[\n.!?;。]',str(request)[:offset])[-1]
    mentions=[]
    for match in _audit_re.finditer(r'카메라(?=가|는|이|\s|:|$)|렌즈(?=가|는|\s|:|$)|\b(?:camera|lens|viewpoint)\b',prefix,_audit_re.I):
        after=prefix[match.end():]
        if _audit_re.match(r'(?:를|을|에|쪽|로)',after):continue
        mentions.append((match.start(),match.end(),'camera'))
    actor_pattern=r'(?:남성|여성|남자|여자|남녀|사람|인물|캐릭터|멤버|아이돌|배우)(?:들)?(?:이|가|은|는)|\b(?:actors?|characters?|performers?)\b'
    for match in _audit_re.finditer(actor_pattern,prefix,_audit_re.I):mentions.append((match.start(),match.end(),'actor'))
    for subject in subjects:
        if subject.get('kind')!='human':continue
        for name in (subject.get('id'),subject.get('label')):
            if not name:continue
            pattern=(r'\b'+_audit_re.escape(name)+r'\b') if name.isascii() else _audit_re.escape(name)+r'(?:이|가|은|는)'
            for match in _audit_re.finditer(pattern,prefix,_audit_re.I):mentions.append((match.start(),match.end(),'actor'))
    return max(mentions)[2] if mentions else 'unknown'


def build_action_expectations(request,original,plan):
    rows=[];events=plan.get('interactionEvents',[]);used=set()
    humans={s['id'] for s in plan['subjects'] if s['kind']=='human'}
    def add(kind,obj,actors,start,end,source,quote):
        index=next((i for i,e in enumerate(events) if (i not in used or kind=='lift') and e['kind']==kind and
                    e['object']==obj and set(actors)<=set(e['actors'])),None)
        if index is not None:used.add(index)
        planned=index is not None or (kind in ('handshake','approach','turn','wave','arms_up') and any(
            t['subject'] in actors and t['action'] in (('walk','run','move') if kind=='approach' else (kind,))
            for t in plan['tracks']))
        rows.append(dict(kind=kind,object=obj,actors=actors,start=start,end=end,source=source,
                         quote=quote,eventIndex=index,planned=planned))
    for t in original:
        if t['subject'] not in humans:continue
        kind=t['action']
        if kind in ('walk','run','move') and t.get('target'):
            add('approach',t['target'],[t['subject']],t['start'],t['end'],'explicit_track','')
        if kind in _ACTION_WORDS and kind!='handshake':
            add(kind,t.get('faceTarget') or ('camera' if t.get('faceCamera') else t.get('target')),[t['subject']],t['start'],t['end'],'explicit_track','')
        elif kind=='handshake':
            pair=sorted({t['subject'],t.get('target')}-{None})
            if not any(r['kind']==kind and r['actors']==pair and r['start']==t['start'] for r in rows):
                add(kind,None,pair,t['start'],t['end'],'explicit_track','')
    for i,e in enumerate(events):
        if i not in used:add(e['kind'],e['object'],e['actors'][:],e['start'],e['end'],'inferred_event','')
    duration=max((s['end'] for s in plan['scenes']),default=0)
    for kind,pattern in _ACTION_WORDS.items():
        for match in _audit_re.finditer(pattern,str(request),_audit_re.I):
            if _audit_action_owner(request,match.start(),plan['subjects'])=='camera':continue
            before=str(request)[max(0,match.start()-12):match.start()]
            after=str(request)[match.end():match.end()+12]
            if kind=='lift' and _audit_re.search(r'(?:양팔|두\s*팔|팔)(?:을|를)?\s*$',before):continue
            if (_audit_re.search(r'(?:하지|지)\s*(?:않|말)|금지',after) or
                    _audit_re.search(r'(?:do\s+not|don.t|no|never)\s*$',before,_audit_re.I)):continue
            if not any(r['kind']==kind for r in rows):
                add(kind,None,[],0,duration,'request_keyword',str(request)[max(0,match.start()-20):match.end()+20])
            break
    return rows


def summarize_action_coverage(expectations,evidence=None):
    rows=[]
    for i,requirement in enumerate(expectations):
        measured=(evidence or {}).get(i,{})
        status=('missing' if not requirement['planned'] else 'planned_unverified' if evidence is None else
                'matched' if measured.get('confirmed') else 'unverified')
        rows.append({**requirement,'status':status,'evidence':measured})
    return {'status':'warning' if any(r['status'] in ('missing','unverified') for r in rows) else
            'matched' if evidence is not None else 'planned', 'requirements':rows,
            'scope':'supported_action_inventory_and_proxy_execution',
            'limitation':'Keyword coverage does not prove full prompt/video semantic equivalence.'}


def record_action_evidence(plan,time,frame,objects,valid_hands,contacts,evaluated,evidence,scope='all'):
    for i,r in enumerate(plan.get('actionExpectations',[])):
        if not r['planned']:continue
        if scope=='gestures' and r['kind'] not in ('turn','wave','arms_up'):continue
        if scope=='contacts' and r['kind'] in ('turn','wave','arms_up'):continue
        index=r['eventIndex'];hit=False
        if index is not None:
            e=plan['interactionEvents'][index]
            if not e['start']<=time<=e['end']:continue
            row=evidence.setdefault(i,{'contactActors':[],'observedFrames':0,'confirmed':False})
            state=objects.get(e['object'],{});owners=state.get('owners',[])
            touching={a for a,obj in valid_hands if obj==e['object']}
            row['contactActors']=sorted(set(row['contactActors'])|touching)
            participants=set(e['actors']);kind=e['kind']
            row.setdefault('initialPosition',state.get('position',[])[:])
            if kind in ('pickup','catch','lift'):
                hit=participants<=set(owners) and participants<=touching
                if kind=='lift':hit=hit and state['position'][2]-e['destination'][2]>=max(.03,min(.15,e['height']*.5))
                elif kind=='pickup':hit=hit and sum((a-b)**2 for a,b in zip(state['position'],row['initialPosition']))>=.03**2
            elif kind=='give':
                hit=e['recipient'] in owners and participants|{e['recipient']}<=set(row['contactActors'])
            elif kind=='throw':
                if not owners:row.setdefault('releasePosition',state.get('position',[])[:])
                travel=sum((a-b)**2 for a,b in zip(state.get('position',[]),row.get('releasePosition',[])))**.5
                hit=not owners and bool(participants&set(row['contactActors'])) and travel>=.15
            elif kind=='release':hit=not owners
            elif kind=='place':
                hit=not owners and participants<=set(row['contactActors']) and sum(
                    (a-b)**2 for a,b in zip(state.get('position',[]),e['destination']))<.03**2
        elif r['kind']=='handshake':
            row=evidence.setdefault(i,{'observedFrames':0,'confirmed':False})
            if not r['start']<=time<=r['end']:continue
            touching={c['subject'] for c in contacts if c['subject'] in r['actors'] and c['target'] in r['actors'] and
                      .2<=c['phase']<=.85 and sum((a-b)**2 for a,b in zip(c['hand'],c['goal']))<.05**2}
            hit=set(r['actors'])<=touching
        elif r['kind']=='approach':
            row=evidence.setdefault(i,{'observedFrames':0,'confirmed':False})
            if not r['start']<=time<=r['end']:continue
            actor=next(iter(r['actors']),None);target=r['object']
            if actor not in evaluated or target not in evaluated:continue
            distance=sum((a-b)**2 for a,b in zip(evaluated[actor]['position'][:2],evaluated[target]['position'][:2]))**.5
            row.setdefault('initialDistance',distance)
            hit=row['initialDistance']-distance>=.15
        elif r['kind'] in ('turn','wave','arms_up'):
            row=evidence.setdefault(i,{'observedFrames':0,'confirmed':False})
            if not r['start']<=time<=r['end']:continue
            actor=next(iter(r['actors']),None);sample=evaluated.get(actor,{})
            if not sample:continue
            if r['kind']=='turn':
                target=evaluated.get(r['object'],{})
                if not target or time<r['start']+.8*(r['end']-r['start']):continue
                import math
                dx=target['position'][0]-sample['position'][0];dy=target['position'][1]-sample['position'][1]
                desired=math.degrees(math.atan2(-dx,dy));error=abs((sample['yaw']-desired+180)%360-180)
                hit=error<10;row['lastFacingErrorDegrees']=error
            else:
                sides=('L','R') if r['kind']=='arms_up' else tuple(sample.get('gesture_hand','R').replace('both','LR'))
                hit=all(sample.get('hands',{}).get(s,[0,0,-100])[2]>sample.get('shoulders',{}).get(s,[0,0,100])[2]+.1 for s in sides)
        else:continue
        row['observedFrames']+=1
        if hit:
            row.update(confirmed=True,firstConfirmedFrame=row.get('firstConfirmedFrame',frame),lastConfirmedFrame=frame)
            ranges = row.setdefault('confirmedFrameRanges', [])
            if not ranges or frame > ranges[-1][1] + 1:
                ranges.append([frame, frame])
            else:
                ranges[-1][1] = max(ranges[-1][1], frame)
