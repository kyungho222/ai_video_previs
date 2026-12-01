"""Actor-ID based interaction constraints; unrelated people never disable an action."""
from copy import deepcopy
import math
import re
from ai_video.video_higgsfield_jutsu.python_backend.previs.resources.scene_motion import sample_track
from ai_video.video_higgsfield_jutsu.python_backend.previs.planning.scene_intent import _faces_partner


def initial_pair_request(request):
    # Only the opening sentence can establish an initial relationship.
    text=re.sub(r'^\s*추가 요청사항\s*:\s*','',str(request or ''))
    return re.split(r'(?<!\d)[.!?。]|\n',text.strip(),maxsplit=1)[0]


def filter_pair_relations(design, relations):
    humans={s['id'] for s in design['subjects'] if s['kind']=='human'}
    kept,changes=[],[]
    words={'left_of':r'왼|좌측|left','right_of':r'오른|우측|right',
           'behind':r'뒤|behind','in_front_of':r'앞|in front'}
    for row in relations:
        if (isinstance(row,dict) and row.get('subject') in humans and row.get('target') in humans
                and row.get('kind') in words and not re.search(words[row['kind']],row.get('evidence',''),re.I)):
            changes.append({'relation':deepcopy(row),'reason':'direction_not_supported_by_evidence'})
        else:
            kept.append(row)
    return kept,changes


def _prepare_pair(design, request, pair, bind_initial=True):
    result=deepcopy(design)
    people=[s for s in result['subjects'] if s['id'] in pair and s['kind']=='human']
    report={'changes':[],'warnings':[],'aiCalls':0}
    if set(p['id'] for p in people)!=set(pair):
        report['warnings'].append({'reason':'invalid_interaction_participants','subjects':list(pair)})
        return result,report
    a,b=people;ids={a['id'],b['id']};other={a['id']:b['id'],b['id']:a['id']}
    opening=initial_pair_request(request)
    distance=re.search(r'(\d+(?:\.\d+)?)\s*(?:m|미터)\s*(?:간격|떨어|apart)',opening,re.I) if bind_initial else None
    delta=[b['position'][i]-a['position'][i] for i in range(2)]
    length=math.hypot(*delta)
    axis=[v/length for v in delta] if length>1e-6 else None
    if distance and axis is None:
        axis=[1.,0.]
        report['changes'].append({'reason':'initial_spacing_axis_default','axis':axis[:]})
    if distance and axis:
        gap=float(distance[1])
        if 0<gap<=50:
            center=[(a['position'][i]+b['position'][i])/2 for i in range(2)]
            for person,sign in ((a,-1),(b,1)):
                before=person['position'][:]
                person['position'][:2]=[center[i]+sign*axis[i]*gap/2 for i in range(2)]
                if before!=person['position']:
                    report['changes'].append({'subject':person['id'],'before':before,'after':person['position'][:],
                                              'reason':'explicit_initial_spacing','requestedMetres':gap})
    mutual=bind_initial and _faces_partner(opening)
    tracks=result['tracks']
    # Bind from source opening even if generated beat prose omits the relationship.
    active=ids.copy() if mutual else set()
    for track in sorted(tracks,key=lambda t:t['start']):
        actor=track['subject']
        if actor not in ids:continue
        if track.get('faceCamera') or (track['action']=='turn' and not track.get('faceTarget')):
            active.discard(actor)
        if actor in active:
            track['faceTarget']=other[actor]
    handshakes=[t for t in tracks if t['action']=='handshake' and t['subject'] in ids and t.get('target')==other[t['subject']]]
    handled=set()
    for contact in handshakes:
        peers=[t for t in handshakes if t['subject']==contact['target'] and
               t['start']<contact['end'] and t['end']>contact['start']]
        if not peers:continue
        peer=peers[0];key=tuple(sorted((tracks.index(contact),tracks.index(peer))))
        if key in handled:continue
        handled.add(key)
        # Approach and contact are successive phases, not simultaneous commands.
        begin=max(contact['start'],peer['start']);finish=min(contact['end'],peer['end'])
        overlapping=[t for t in tracks if t['subject'] in (contact['subject'],peer['subject'])
                     and t['action'] in ('walk','move','run') and t['start']<=begin and t['end']>begin]
        if overlapping and finish-begin>=4/24:
            contact_start=begin+(finish-begin)*.45
            for row in overlapping:row['end']=contact_start
            contact['start']=peer['start']=contact_start
            report['changes'].append({'reason':'approach_then_contact','subjects':list(ids),'contactStart':contact_start})
        turns=[t for t in tracks if t['subject'] in ids and t['action']=='turn' and t.get('faceTarget') in ids
               and t['start']<=contact['start']<t['end']]
        if turns and finish-contact['start']>=.5:
            ready=min(finish-1/24,contact['start']+.35,min(t['end'] for t in turns))
            for row in turns:row['end']=ready
            contact['start']=peer['start']=ready
            report['changes'].append({'reason':'turn_then_contact','subjects':sorted(ids),'contactStart':ready})
        start=max(contact['start'],peer['start'])
        roots={p['id']:sample_track(result,p['id'],start)['position'] for p in people}
        if axis is None:
            report['warnings'].append({'reason':'handshake_approach_axis_unknown','subjects':sorted(ids)})
            continue
        scale=min(p['size'][2] for p in people)
        gap=max(.8*scale,.24*sum(p['size'][2] for p in people)+.1)
        actual_gap=math.dist(roots[a['id']],roots[b['id']])
        if .24*sum(p['size'][2] for p in people)+.1<=actual_gap<=.9*scale:
            gap=actual_gap
        center=[sum(roots[p['id']][i] for p in people)/2 for i in range(2)]
        moving={p['id']: [t for t in tracks if t['subject']==p['id'] and t['action'] in ('walk','move','run')
                         and t['end']<=start+1e-6] for p in people}
        if bool(moving[a['id']]) != bool(moving[b['id']]):
            stationary=b if moving[a['id']] else a
            sign=1 if stationary['id']==b['id'] else -1
            center=[roots[stationary['id']][i]-sign*axis[i]*gap/2 for i in range(2)]
        for person,sign in ((a,-1),(b,1)):
            actor=person['id'];destination=[center[i]+sign*axis[i]*gap/2 for i in range(2)]+[roots[actor][2]]
            approach=moving[actor]
            for t in (contact,peer):
                if t['subject']==actor:t['faceTarget']=other[actor]
            if not approach and math.dist(roots[actor],destination)>.05:
                report['warnings'].append({'subject':actor,'reason':'handshake_has_no_approach_track'})
                continue
            before=roots[actor][:]
            if approach:
                last=max(approach,key=lambda t:t['end']);before=last['position'][:]
                last['position']=destination;last['faceTarget']=other[actor]
            elif start>=.35 and not any(t['subject']==actor and t.get('channel') in ('movement','posture')
                                        and t['start']<start and t['end']>start-.35 for t in tracks):
                tracks.append({'subject':actor,'action':'turn','channel':'movement','start':start-.35,'end':start,
                               'position':destination[:],'yaw':person['yaw'],'target':None,'faceTarget':other[actor]})
            for t in (contact,peer):
                if t['subject']==actor:
                    t['position']=destination[:];t['faceTarget']=other[actor]
            report['changes'].append({'subject':actor,'before':before,'after':destination,
                                      'reason':'handshake_standoff','rootGap':gap})
    return result,report


def stabilize_handshake_roots(design):
    """Routing is final: freeze each evaluated contact pose, never restore an old endpoint."""
    plan=deepcopy(design);changes=[];warnings=[]
    contacts=[deepcopy(t) for t in plan['tracks'] if t['action']=='handshake']
    for contact in contacts:
        actor=contact['subject'];a,b=contact['start'],contact['end'];snapshot=sample_track(plan,actor,a)
        position=snapshot['position'][:];kept=[]
        for t in plan['tracks']:
            if t['subject']==actor and t.get('channel') in ('movement','posture') and t['start']<b and t['end']>a:
                if a-t['start']>=1/24:
                    prior=deepcopy(t);prior.update(end=a,position=position[:]);kept.append(prior)
                if t['end']-b>=1/24:
                    tail=deepcopy(t);tail['start']=b;kept.append(tail)
            else:kept.append(t)
        kept.append(dict(subject=actor,action='turn',channel='movement',start=a,end=b,
                         position=position[:],yaw=snapshot['yaw'],target=None,faceTarget=contact['target']))
        plan['tracks']=sorted(kept,key=lambda t:(t['start'],t['subject'],t.get('channel','')))
        changes.append({'reason':'contact_root_frozen_after_routing','subject':actor,'start':a,'end':b,'position':position})
    return plan,changes,warnings


def prepare_interactions(design, request):
    result=deepcopy(design)
    humans={s['id'] for s in result['subjects'] if s['kind']=='human'}
    pairs=set()
    for track in result['tracks']:
        partner=track.get('target') if track['action']=='handshake' else track.get('faceTarget')
        if track['subject'] in humans and partner in humans and partner!=track['subject']:
            pairs.add(tuple(sorted((track['subject'],partner))))
    report={'changes':[],'warnings':[],'aiCalls':0,'actors':{x:{'hands':{'L':None,'R':None}} for x in sorted(humans)}}
    for pair in sorted(pairs):
        result,part=_prepare_pair(result,request,pair,bind_initial=len(pairs)==1)
        report['changes'].extend(part['changes']);report['warnings'].extend(part['warnings'])
    # Derive retreat from the actor's actual facing, not a world-axis guess.
    for track in sorted(result['tracks'],key=lambda t:t['start']):
        if track['action']!='step_back' or track['subject'] not in humans:continue
        previous=sample_track(result,track['subject'],max(0,track['start']-1e-6))
        if previous.get('facing_target') and not track.get('faceCamera'):
            track.setdefault('faceTarget',previous['facing_target'])
        sample=sample_track(result,track['subject'],track['start'])
        scale=next(p['size'][2] for p in result['subjects'] if p['id']==track['subject'])
        length=.55*scale if re.search(r'한\s*걸음|one\s+step',str(request),re.I) else math.dist(sample['position'],track['position'])
        theta=math.radians(sample['yaw']);before=track['position'][:]
        track['position']=[sample['position'][0]+math.sin(theta)*length,
                           sample['position'][1]-math.cos(theta)*length,sample['position'][2]]
        track['yaw']=sample['yaw']
        report['changes'].append({'subject':track['subject'],'before':before,'after':track['position'][:],
                                  'reason':'actor_relative_retreat','metres':length})
    result['tracks'].sort(key=lambda t:(t['start'],t['subject'],t.get('channel','')))
    return result,report
