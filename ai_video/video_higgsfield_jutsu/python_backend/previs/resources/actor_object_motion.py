"""Pure actor/prop state sampler, also packaged verbatim into Blender."""
import math as _actor_math


def _actor_lerp(a,b,u):
    return [x+(y-x)*u for x,y in zip(a,b)]


def _actor_smooth(u):
    u=max(0.,min(1.,u));return u*u*(3-2*u)


def prop_grip_surface_error(shape,size,local):
    """Distance to the declared proxy surface, independent of commanded goals."""
    x,y,z=local
    if shape=='sphere':
        return abs(_actor_math.sqrt(x*x+y*y+(z-.5)**2)-.5)*min(size)
    nearest=[max(-.5,min(.5,x)),max(-.5,min(.5,y)),max(0,min(1,z))]
    outside=sum(((a-b)*s)**2 for a,b,s in zip(local,nearest,size))**.5
    if outside>0:return outside
    return min((.5-abs(x))*size[0],(.5-abs(y))*size[1],z*size[2],(1-z)*size[2])


def _actor_hand_anchor(actor, scale, hand='R', forward=.30, height=1.2):
    theta=_actor_math.radians(actor['yaw']);x=(0 if hand=='both' else -.25 if hand=='L' else .25)*scale;y=forward*scale
    p=actor['position']
    return [p[0]+x*_actor_math.cos(theta)-y*_actor_math.sin(theta),
            p[1]+x*_actor_math.sin(theta)+y*_actor_math.cos(theta),p[2]+height*scale]



def _actor_lift_grips(actor_state,obj,position,scale):
    p=actor_state['position'];dx=p[0]-position[0];dy=p[1]-position[1]
    theta=_actor_math.radians(obj['yaw']);c,s=_actor_math.cos(theta),_actor_math.sin(theta)
    lx,ly=c*dx+s*dy,-s*dx+c*dy
    hx,hy=obj['size'][0]/2,obj['size'][1]/2
    goals={}
    for index,side_name in ((-1,'L'),(1,'R')):
        spread=min(.24*scale,min(obj['size'][:2])*.4)
        if abs(lx)>=abs(ly):
            gx=_actor_math.copysign(hx,lx or 1)
            gy=max(-hy+spread,min(hy-spread,ly))+_actor_math.copysign(spread,lx or 1)*index
        else:
            gy=_actor_math.copysign(hy,ly or 1)
            gx=max(-hx+spread,min(hx-spread,lx))-_actor_math.copysign(spread,ly or 1)*index
        point=[position[0]+c*gx-s*gy,position[1]+s*gx+c*gy,position[2]+obj['size'][2]]
        goals[side_name]=point
    return goals

def sample_actor_objects(plan, time, _history=None):
    if _history is None:_history={}
    sampler=globals().get('sample_track')
    if sampler is None:
        from .scene_motion import sample_track as sampler
    subjects={s['id']:s for s in plan['subjects']}
    actors={s['id']:sampler(plan,s['id'],time) for s in plan['subjects'] if s['kind']=='human'}
    scales={key:subjects[key]['size'][2] for key in actors}
    objects={};hands={};poses={}
    def anchor(owner,hand):return _actor_hand_anchor(actors[owner],scales[owner],hand)
    def scheduled_anchor(owner,hand,when,forward=.30,height=1.2):
        return _actor_hand_anchor(sampler(plan,owner,when),scales[owner],hand,forward,height)
    def hand(actor,side,point,weight,prop):
        hands.setdefault(actor,{})[side]={'point':point[:],'weight':max(0,min(1,weight)),'object':prop}
    def grip(actor,side,center,weight,prop):
        if side!='both':
            point=center[:];obj=subjects[prop]
            if obj['shape']=='box':
                angle=_actor_math.radians(obj['yaw']);c,s=_actor_math.cos(angle),_actor_math.sin(angle)
                dx=actors[actor]['position'][0]-center[0];dy=actors[actor]['position'][1]-center[1]
                lx,ly=c*dx+s*dy,-s*dx+c*dy
                ratio=min(obj['size'][0]/2/max(abs(lx),1e-9),obj['size'][1]/2/max(abs(ly),1e-9))
                point[0]+=ratio*dx;point[1]+=ratio*dy
            hand(actor,side,point,weight,prop);return
        obj=subjects[prop];theta=_actor_math.radians(actors[actor]['yaw'])
        rx,ry=_actor_math.cos(theta),_actor_math.sin(theta)
        angle=_actor_math.radians(obj['yaw']);c,s=_actor_math.cos(angle),_actor_math.sin(angle)
        nx,ny=c*rx+s*ry,-s*rx+c*ry
        if obj['shape']=='sphere':
            distance=1/max(1e-9,((nx/(obj['size'][0]/2))**2+(ny/(obj['size'][1]/2))**2)**.5)
            for name,sign in (('L',-1),('R',1)):
                hand(actor,name,[center[0]+sign*rx*distance,center[1]+sign*ry*distance,center[2]],weight,prop)
        else:
            # Two hands grip distinct points on the near face of a box.
            fx,fy=-_actor_math.sin(theta),_actor_math.cos(theta)
            lx,ly=-(c*fx+s*fy),-(-s*fx+c*fy)
            hx,hy=obj['size'][0]/2,obj['size'][1]/2
            spread=min(.24*scales[actor],min(obj['size'][:2])*.4)
            for name,sign in (('L',-1),('R',1)):
                if abs(lx)>=abs(ly):gx,gy=_actor_math.copysign(hx,lx),_actor_math.copysign(spread,lx)*sign
                else:gx,gy=-_actor_math.copysign(spread,ly)*sign,_actor_math.copysign(hy,ly)
                hand(actor,name,[center[0]+c*gx-s*gy,center[1]+s*gx+c*gy,center[2]],weight,prop)
    grouped={}
    for event in plan.get('interactionEvents',[]):
        grouped.setdefault(event['object'],[]).append(event)
    for key,obj in subjects.items():
        if obj.get('heldBy') in actors:grouped.setdefault(key,[])
    for prop,events in grouped.items():
        obj=subjects[prop];offset=obj['size'][2]/2
        position=obj['position'][:];owners=[obj['heldBy']] if obj.get('heldBy') in actors else []
        mode='carry' if owners else 'rest';side=obj.get('heldHand','R')
        timeline=sorted(events,key=lambda e:(e['start'],e['end']))
        def prior_state(index,when):
            cache_key=(prop,index,when)
            if cache_key not in _history:
                prefix={**plan,'interactionEvents':timeline[:index]}
                _history[cache_key]=sample_actor_objects(prefix,when,_history)
            return _history[cache_key]
        for event_index,event in enumerate(timeline):
            if time<event['start']:
                if event['kind']=='lift':
                    for actor in event['actors']:
                        prep=[t for t in plan['tracks'] if t['subject']==actor and t['action']=='crouch'
                              and abs(t['end']-event['start'])<1e-6 and t['start']<=time]
                        if not prep:continue
                        begin=max(t['start'] for t in prep)
                        # Reach while approaching; full contact starts only once
                        # the actor has arrived at the lift formation.
                        weight=max(0,min(1,(time-begin)/max(1e-9,event['start']-begin)))
                        for side_name,point in _actor_lift_grips(actors[actor],obj,event['destination'],scales[actor]).items():
                            existing=hands.get(actor,{}).get(side_name)
                            if existing and existing['object']!=prop:continue
                            hand(actor,side_name,point,weight,prop)
                break
            kind=event['kind'];ids=event['actors'];side=event['hand']
            u=max(0,min(1,(time-event['start'])/max(1e-9,event['end']-event['start'])))
            active=time<event['end']
            state_time=min(time,timeline[event_index+1]['start']) if event_index+1<len(timeline) else time
            # A later event supersedes every old grip, including a completed lift.
            for actor in list(hands):
                hands[actor]={side:goal for side,goal in hands[actor].items() if goal['object']!=prop}
            if active:
                for actor in ids:
                    actors[actor].update(gesture_action=kind,gesture_phase=u,gesture_seconds=time-event['start'],
                                         interaction_hand=side)
            if owners and mode!='lift':
                center=anchor(owners[0],side);position=[center[0],center[1],center[2]-offset]
            center=[position[0],position[1],position[2]+offset]
            origin=None
            if event_index and kind in ('give','throw','place') and timeline[event_index-1]['kind']=='lift':
                prior=prior_state(event_index,event['start'])['objects'][prop]
                base=sampler(plan,ids[0],event['start'])['position'];now=actors[ids[0]]['position']
                origin=[prior['position'][i]+now[i]-base[i] for i in range(3)];origin[2]+=offset
            if kind=='pickup':
                poses[ids[0]]={'crouch':.3*_actor_smooth(u/.4)*(1-_actor_smooth((u-.4)/.6))}
                goal=anchor(ids[0],side)
                lift=_actor_smooth((u-.4)/.6)
                center=_actor_lerp(center,goal,lift)
                position=[center[0],center[1],center[2]-offset]
                owners=ids[:] if u>=.4 else []
                if active:grip(ids[0],side,center,_actor_smooth(u/.4),prop)
            elif kind=='give':
                donor=ids[0];recipient=event['recipient']
                start=origin or anchor(donor,side);end=anchor(recipient,side)
                ap,bp=actors[donor]['position'],actors[recipient]['position']
                fraction=scales[donor]/(scales[donor]+scales[recipient])
                middle=[ap[0]+(bp[0]-ap[0])*fraction,ap[1]+(bp[1]-ap[1])*fraction,
                        min(ap[2]+1.35*scales[donor],bp[2]+1.35*scales[recipient])]
                center=(_actor_lerp(start,middle,_actor_smooth(u/.4)) if u<.4 else
                        middle if u<=.6 else _actor_lerp(middle,end,_actor_smooth((u-.6)/.4)))
                position=[center[0],center[1],center[2]-offset]
                owners=[donor] if u<.5 else [recipient]
                if active:
                    grip(donor,side,center,1-_actor_smooth((u-.6)/.4),prop)
                    grip(recipient,side,center,_actor_smooth(u/.4),prop)
            elif kind=='throw':
                release_time=event['start']+.2*(event['end']-event['start'])
                start=scheduled_anchor(ids[0],side,release_time,-.15,1.55)
                end=(scheduled_anchor(event['recipient'],side,event['end']) if event['recipient'] in actors else
                     [event['destination'][0],event['destination'][1],event['destination'][2]+offset])
                flight=max(0,(u-.2)/.8)
                center=(_actor_lerp(origin or anchor(ids[0],side),start,_actor_smooth(u/.2)) if u<.2 else
                        _actor_lerp(start,end,flight))
                center[2]+=4*event['height']*flight*(1-flight)
                if time>event['end']:
                    center[2]=max(offset,center[2]-4.905*max(0,state_time-event['end'])**2)
                position=[center[0],center[1],center[2]-offset];owners=ids[:] if u<.2 else []
                if active and u<.2:grip(ids[0],side,center,1,prop)
                if active and flight>.8 and event['recipient'] in actors:
                    grip(event['recipient'],side,center,_actor_smooth((flight-.8)/.2),prop)
            elif kind=='catch':
                incoming=any(e['kind']=='throw' and e['recipient']==ids[0] and abs(e['end']-event['start'])<1e-6
                             for e in timeline[:event_index])
                end=anchor(ids[0],side);center=_actor_lerp(center,end,_actor_smooth(u/.25))
                position=[center[0],center[1],center[2]-offset];owners=ids[:] if incoming or u>=.25 else []
                if active:grip(ids[0],side,center,1 if incoming else _actor_smooth(u/.25),prop)
            elif kind=='place':
                poses[ids[0]]={'crouch':.3*_actor_smooth(u/.4)*(1-_actor_smooth((u-.8)/.2))}
                start=origin or anchor(ids[0],side);destination=event['destination']
                end=[destination[0],destination[1],destination[2]+offset]
                center=_actor_lerp(start,end,_actor_smooth(u/.8))
                position=[center[0],center[1],center[2]-offset];owners=ids[:] if u<.8 else []
                if active:grip(ids[0],side,center,1-_actor_smooth((u-.8)/.2),prop)
            elif kind=='release':
                if owners:
                    previous=prior_state(event_index,event['start'])['objects'].get(prop)
                    position=previous['position'][:] if previous else obj['position'][:]
                    floor=0.
                    for support in subjects.values():
                        if support['kind']!='prop' or support['id']==prop:continue
                        if (abs(position[0]-support['position'][0])<=support['size'][0]/2 and
                                abs(position[1]-support['position'][1])<=support['size'][1]/2):
                            top=support['position'][2]+support['size'][2]
                            if top<=position[2]:floor=max(floor,top)
                    position[2]=max(floor,position[2]-4.905*max(0,state_time-event['start'])**2)
                owners=[]
                recovery=min(.2,max(1/24,event['end']-event['start']))
                if event_index and time<event['start']+recovery:
                    previous=prior_state(event_index,event['start'])
                    weight=1-_actor_smooth((time-event['start'])/recovery)
                    for actor,goals in previous['hands'].items():
                        for name,goal in goals.items():
                            if goal['object']==prop:hand(actor,name,goal['point'],weight,prop)
            elif kind=='lift':
                position=event['destination'][:];position[2]+=event['height']*_actor_smooth(u)
                if not active:
                    prior={actor:sampler(plan,actor,event['end'])['position'] for actor in ids}
                    position=[position[i]+sum(actors[actor]['position'][i]-prior[actor][i] for actor in ids)/len(ids)
                              for i in range(3)]
                owners=ids[:]
                for actor in ids:
                    for side_name,point in _actor_lift_grips(actors[actor],obj,position,scales[actor]).items():
                        hand(actor,side_name,point,1,prop)
                    if active:poses[actor]={'crouch':.42*(1-_actor_smooth(u))}
            mode=kind
        if owners and mode not in ('lift',) and not any(e['start']<=time<e['end'] for e in events):
            center=anchor(owners[0],side);position=[center[0],center[1],center[2]-offset]
            grip(owners[0],side,center,1,prop)
        objects[prop]={'position':position,'yaw':obj['yaw'],'owners':owners,'mode':mode,'hand':'both' if mode=='lift' else side}
    occupied={};conflicts=[]
    for actor,goals in hands.items():
        # Solve torso height from actual world contacts and this actor's arm
        # length, rather than a fixed crouch depth for every body/object size.
        scale=scales[actor];row=actors[actor];theta=_actor_math.radians(row['yaw'])
        required=0.
        for side,goal in goals.items():
            sign=-1 if side=='L' else 1
            shoulder=[row['position'][0]+sign*.29*scale*_actor_math.cos(theta),
                      row['position'][1]+sign*.29*scale*_actor_math.sin(theta)]
            horizontal=sum((a-b)**2 for a,b in zip(shoulder,goal['point'][:2]))
            vertical=_actor_math.sqrt(max(0,(.56*scale)**2-horizontal))
            needed=1.48-(goal['point'][2]-row['position'][2]+vertical)/scale
            required=max(required,max(0,min(.85,needed))*goal['weight'])
        if goals:poses[actor]={'crouch':required}
        for goal in goals.values():
            obj=subjects[goal['object']];state=objects[goal['object']]
            dx=goal['point'][0]-state['position'][0];dy=goal['point'][1]-state['position'][1]
            theta=_actor_math.radians(state['yaw']);c,s=_actor_math.cos(theta),_actor_math.sin(theta)
            goal['localContact']=[(c*dx+s*dy)/obj['size'][0],(-s*dx+c*dy)/obj['size'][1],
                                  (goal['point'][2]-state['position'][2])/obj['size'][2]]
    for prop,row in objects.items():
        for actor in row['owners']:
            for side in (('L','R') if row['hand']=='both' else (row['hand'],)):
                key=(actor,side)
                if key in occupied and occupied[key]!=prop:
                    conflicts.append({'kind':'hand_ownership_conflict','subject':actor,'hand':side,
                                      'objects':[occupied[key],prop]})
                occupied[key]=prop
    feet={}
    for actor,row in actors.items():
        moving=any(t['subject']==actor and t.get('channel') in ('movement','posture')
                   and t['start']<=time<t['end'] and
                   _actor_math.dist(sampler(plan,actor,t['start'])['position'],t['position'])>.02
                   for t in plan['tracks'])
        if moving:continue
        contacts=[e for e in plan.get('interactionEvents',[]) if e['start']<=time and
                  (actor in e['actors'] or e['recipient']==actor) and e['kind']!='throw']
        contacts.extend(dict(start=t['start'],end=t['end'],kind='handshake') for t in plan['tracks']
                        if t['subject']==actor and t['action']=='handshake' and t['start']<=time<t['end'])
        if not contacts:continue
        latest=max(contacts,key=lambda e:e['start'])
        reference=latest['start']
        roots=[t['end'] for t in plan['tracks'] if t['subject']==actor and
               t.get('channel') in ('movement','posture') and latest['start']<=t['end']<=time]
        if roots:reference=max(roots)
        planted=sampler(plan,actor,reference);theta=_actor_math.radians(planted['yaw']);scale=scales[actor]
        feet[actor]={side:[planted['position'][0]+sign*.13*scale*_actor_math.cos(theta),
                          planted['position'][1]+sign*.13*scale*_actor_math.sin(theta),
                          planted['position'][2]+.08*scale] for side,sign in (('L',-1),('R',1))}
    return {'actors':actors,'objects':objects,'hands':hands,'feet':feet,'poses':poses,'conflicts':conflicts}
