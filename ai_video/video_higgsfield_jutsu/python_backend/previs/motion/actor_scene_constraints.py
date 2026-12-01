"""Reconcile actor-relative commands after spatial layout, before contact solving."""
from copy import deepcopy
import math
import re
from ai_video.video_higgsfield_jutsu.python_backend.previs.resources.scene_motion import sample_track
from ai_video.video_higgsfield_jutsu.python_backend.previs.planning.scene_intent import fixed_front_wide


def reconcile_actor_motion(design,before,request):
    plan=deepcopy(design);old={s['id']:s for s in before['subjects']};subjects={s['id']:s for s in plan['subjects']}
    changes=[]
    for key,subject in subjects.items():
        if subject['kind']!='human' or key not in old:continue
        delta=[b-a for a,b in zip(old[key]['position'],subject['position'])]
        # Support resolution has already written height into roots and tracks.
        # Spatial screen relations here only own the horizontal layout.
        delta[2]=0.
        if any(abs(v)>1e-7 for v in delta):
            for t in plan['tracks']:
                if t['subject']==key:t['position']=[a+b for a,b in zip(t['position'],delta)]
            changes.append({'reason':'actor_tracks_rebased','subject':key,'delta':delta})
    for t in sorted(plan['tracks'],key=lambda t:(t['start'],t['subject'])):
        if subjects[t['subject']]['kind']!='human':continue
        actor=t['subject'];current=sample_track(plan,actor,t['start'])['position']
        if t['action']=='turn':
            if t['position']!=current:
                changes.append({'reason':'rotation_keeps_root','subject':actor,'start':t['start'],'before':t['position'][:],'after':current[:]})
            t['position']=current[:]
            if t.get('target') in subjects and subjects[t['target']]['kind']=='human':t['faceTarget']=t['target']
            shot=next((s for s in plan['scenes'] if s['start']<=t['start']<s['end']),{})
            if (not t.get('target') and fixed_front_wide(request) and
                    re.search(r'look\w*\s+forward|정면',shot.get('description',''),re.I)):
                t['faceCamera']=True;t.pop('faceTarget',None)
        elif t['action'] in ('walk','move','run'):
            shot=next((s for s in plan['scenes'] if s['start']<=t['start']<s['end']),{})
            scoped=str(shot.get('description',''))
            step=bool(re.search(r'한\s*걸음|one\s+step',str(request),re.I) and
                      re.search(r'steps?\s*(?:closer|toward|forward)|한\s*걸음',scoped,re.I))
            prior=[r for r in plan['tracks'] if r['subject']==actor and r['action']=='turn' and
                   r['start']<=t['start'] and r.get('target') in subjects]
            partner=t.get('target') or (max(prior,key=lambda r:r['start'])['target'] if prior else None)
            if step and partner in subjects and subjects[partner]['kind']=='human':
                target=sample_track(plan,partner,t['start'])['position'];dx,dy=target[0]-current[0],target[1]-current[1]
                distance=math.hypot(dx,dy);length=min(.5*subjects[actor]['size'][2],max(0,distance-.58*subjects[actor]['size'][2]))
                t['position']=[current[0]+dx/max(distance,1e-9)*length,current[1]+dy/max(distance,1e-9)*length,current[2]]
                t['target']=partner;t['faceTarget']=partner
                changes.append({'reason':'actor_relative_one_step','subject':actor,'target':partner,'metres':length})
    for shot in plan['scenes']:
        for gesture in [t for t in plan['tracks'] if t['action']=='arms_up' and
                        shot['start']<=t['start']<shot['end']]:
            turns=[t for t in plan['tracks'] if t['subject']==gesture['subject'] and t['action']=='turn' and
                   t.get('faceCamera') and t['start']<=gesture['start']<t['end']]
            if turns and gesture['end']-gesture['start']>.5:
                ready=min(gesture['start']+.35,min(t['end'] for t in turns))
                for turn in turns:turn['end']=ready
                gesture['start']=ready
                changes.append({'reason':'front_before_group_arms','subject':gesture['subject'],'start':ready})
        waves=[t for t in plan['tracks'] if t['action']=='wave' and t['start']>=shot['start'] and t['end']<=shot['end']]
        for wave in waves:
            turns=[t for t in plan['tracks'] if t['subject']==wave['subject'] and t['action']=='turn'
                   and t['start']<=wave['start']<t['end']]
            if turns and wave['end']-wave['start']>.5:
                ready=min(wave['start']+.35,min(t['end'] for t in turns))
                for turn in turns:turn['end']=ready
                wave['start']=ready
                changes.append({'reason':'face_before_wave','subject':wave['subject'],'start':ready})
        if len(waves)==2 and re.search(r'wave\w*\s+back|화답',shot.get('description',''),re.I):
            first,reply=waves
            if first.get('target')==reply['subject'] and reply.get('target')==first['subject']:
                begin=max(t['start'] for t in waves);finish=min(t['end'] for t in waves)
                if finish-begin>=.5:
                    middle=(begin+finish)/2;first.update(start=begin,end=middle);reply.update(start=middle,end=finish)
                    changes.append({'reason':'wave_then_reply','subjects':[first['subject'],reply['subject']],'replyStart':middle})
    plan['tracks'].sort(key=lambda t:(t['start'],t['subject'],t.get('channel','')))
    return plan,changes
