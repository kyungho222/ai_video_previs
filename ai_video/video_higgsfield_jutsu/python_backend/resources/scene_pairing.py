"""Shared contact goals for character pairs, independent of the camera."""


def _scene_pair_goals(tracks, rigs, samples, busy, time, scopes):
    from mathutils import Vector

    requests={}
    goals={}
    claims=set()
    active=[row for row in tracks if row['start']<=time<row['end']]
    lookup={(row['subject'],row.get('target'),row['action']):row for row in active}
    for (actor,partner,action),row in lookup.items():
        if actor==partner or partner not in rigs or 'R_Hand' not in rigs[partner]['parts']:
            continue
        mutual=action in MUTUAL_PAIR_ACTIONS
        key=(actor,partner,action,row['start'],row['end'])
        if not interaction_track_enabled(scopes,row,time):
            requests[key]=(None,None)
            continue
        reverse=lookup.get((partner,actor,action)) if mutual else None
        if reverse and not interaction_track_enabled(scopes,reverse,time):
            reverse=None
        if mutual and not reverse and any(
                other['subject']==partner and other.get('target')==actor and other['action']==action
                and interaction_track_enabled(scopes,other,time) for other in tracks):
            # Authored reciprocal actions use their shared window only.
            continue
        if reverse and actor>partner:
            continue
        joints={ident:human_pose(samples[ident])['joints'] for ident in (actor,partner)}
        roots={ident:rigs[ident]['root'].matrix_world for ident in (actor,partner)}

        def point(ident,name):
            return roots[ident] @ Vector(joints[ident][name])

        def side(ident,other,preferred):
            return preferred or min(('L','R'),key=lambda s:
                (point(ident,s+'_Shoulder')-roots[other].translation).length_squared)

        def occupied(ident,palm):
            state=samples[ident]
            gesture=state.get('gesture_action') or state['action']
            partner_id=partner if ident==actor else actor
            if gesture==action and action_target(state)==partner_id:
                return False
            return (gesture in ARM_ACTIONS+PROP_ACTIONS+(
                'hold','reach','point','wave','wave_both','clap','handshake','hand_heart','arms_up')
                and scene_arm_uses_side(gesture,palm,state))

        def available(ident, palm):
            return (ident, palm) not in busy and (ident, palm) not in claims and not occupied(ident, palm)

        specified={'left':'L','right':'R'}
        hand=side(actor,partner,specified.get(row.get('hand')) or ('R' if action=='handshake' else None))
        other=(specified.get(reverse.get('hand')) if reverse else None) or (hand if action=='handshake' else None) or min(
            ('L','R'),key=lambda palm:(not available(partner, palm),
                (point(partner,palm+'_Shoulder')-point(actor,hand+'_Shoulder')).length_squared))
        start=max(row['start'],reverse['start']) if reverse else row['start']
        end=min(row['end'],reverse['end']) if reverse else row['end']
        elapsed=time-start
        duration=end-start
        if action in ('high_five','fist_bump'):
            # Reach, make brief contact, then separate before the action ends.
            hold_half=min(.08,duration*.10)
            reach=duration*.5-hold_half
            weight=max(0.,min(1.,elapsed/reach,(end-time)/reach))
        else:
            edge=min(.2,duration/4)
            weight=max(0.,min(1.,elapsed/edge,(end-time)/edge))
        # If the shared window is shorter than a pose ramp it still has one contact
        # sample, provided a frame falls inside the authored window.
        first=_scene_math.ceil(start*24-1.e-8)
        last=_scene_math.ceil(end*24-1.e-8)-1
        peak=max(first,min(last,round((start+end)*12)))
        if first<=last and abs(time-peak/24)<1.e-8:
            weight=1.
        anchored=[]
        joined=None
        one=row.get('handPosition')
        two=reverse.get('handPosition') if reverse else None
        if one is not None and two is not None and (Vector(one)-Vector(two)).length>.01:
            requests[key]=(None,None)
            requests[(partner,actor,action,reverse['start'],reverse['end'])]=(None,None)
            continue
        if action in ('hold_hands','handshake','high_five','fist_bump','shared_heart','link_arms'):
            a,b=point(actor,hand+'_Shoulder'),point(partner,other+'_Shoulder')
            normal=b-a
            normal.z=0
            if normal.length<1e-6:
                normal=roots[partner].translation-roots[actor].translation
                normal.z=0
            unit=normal.normalized()
            center=(a+b)/2
            if action=='handshake':
                center.z+=-.23+.036*_scene_math.sin(elapsed*13)
            else:
                center.z+={'hold_hands':-.38,'high_five':.26,'fist_bump':-.15,'shared_heart':.38,'link_arms':-.20}[action]
            if action in ('shared_heart','link_arms'):
                forward=roots[actor].to_quaternion() @ Vector((0,.20,0))
                center+=forward
            if one is not None or two is not None:
                center=Vector(one if one is not None else two)
            ra=.06*rigs[actor]['root'].scale.x
            rb=.06*rigs[partner]['root'].scale.x
            anchored=[(actor,hand,center-unit*ra),(partner,other,center+unit*rb)]
            if action == 'hold_hands' and one is None and two is None:
                # Give occupied-hand alternatives a reachable grip height
                # without changing either actor's root or authored hand.
                shoulder_midpoint = (a + b) / 2
                for lift in (.25, .5, .75, 1.):
                    if all(scene_arm_can_reach(roots[ident], joints[ident][palm+'_Shoulder'], goal)
                           for ident, palm, goal in anchored):
                        break
                    adjusted = center.lerp(shoulder_midpoint, lift)
                    anchored = [(actor, hand, adjusted-unit*ra), (partner, other, adjusted+unit*rb)]
            joined=ra+rb
        elif action=='hug':
            for ident,target in ((actor,partner),(partner,actor)):
                # Each arm wraps around the nearest side of the partner's torso.
                for palm in ('L','R'):
                    outward=point(ident,palm+'_Shoulder')-roots[ident].translation
                    target_side=min(('L','R'),key=lambda s:-(point(target,s+'_Shoulder')-roots[target].translation).dot(outward))
                    anchor=point(target,target_side+'_Shoulder')
                    across=anchor-roots[target].translation
                    across.z=0
                    anchor-=across.normalized()*.035*rigs[target]['root'].scale.x
                    anchor.z-=.18*rigs[target]['root'].scale.z
                    anchored.append((ident,palm,anchor))
        else:
            if action=='pat_head':
                height=1.88-human_pose(samples[partner])['crouch']
                anchor=roots[partner] @ Vector((0,.03,height))
            elif action=='shoulder_link':
                opposite='R' if other=='L' else 'L'
                anchor=point(partner,other+'_Shoulder').lerp(point(partner,opposite+'_Shoulder'),.22)
            else:
                anchor=point(partner,other+'_Shoulder')
            outward=point(actor,hand+'_Shoulder')-anchor
            outward.z=0
            anchor+=outward.normalized()*.105*rigs[partner]['root'].scale.x
            if action in ('pat_shoulder','pat_head'):
                anchor.z+=.052+.042*abs(_scene_math.sin(elapsed*10))
            elif action=='shoulder_link':
                anchor.z+=.06*rigs[partner]['root'].scale.z
            else:
                anchor.z-=.11*rigs[partner]['root'].scale.z
            anchored=[(actor,hand,anchor)]
        hands={(ident,palm) for ident,palm,_ in anchored}
        blocked=any(not available(ident,palm) for ident,palm in hands)
        blocked=blocked or any(not scene_arm_can_reach(roots[ident],joints[ident][palm+'_Shoulder'],anchor)
                               for ident,palm,anchor in anchored)
        observation=(None if blocked else anchored,joined) if weight>=.999 else ([],None)
        requests[key]=observation
        if reverse:
            requests[(partner,actor,action,reverse['start'],reverse['end'])]=observation
        if blocked:
            continue
        claims.update(hands)
        for ident,palm,anchor in anchored:
            rest=point(ident,palm+'_Hand')
            goals.setdefault(ident,{})[palm]=list(rest.lerp(anchor,weight*weight*(3-2*weight)))
    return goals,requests


def _scene_measure_pairs(scene,rigs,frames):
    if not frames:
        return []
    old=scene.frame_current
    reports={}
    try:
        for frame,requests in frames.items():
            if any(anchors for anchors,_ in requests.values()):
                scene.frame_set(frame)
            for (actor,partner,action,start,end),(anchors,joined) in requests.items():
                key=(actor,partner,action,start,end)
                row=reports.setdefault(key,dict(subject=actor,target=partner,action=action,start=start,end=end,
                    measuredFrames=0,blockedFrames=0,mismatchFrames=0,maxError=0.))
                if anchors is None:
                    row['blockedFrames']+=1
                if not anchors:
                    continue
                actual=[rigs[ident]['parts'][hand+'_Hand'].matrix_world.translation for ident,hand,_ in anchors]
                error=max((position-anchor).length for position,(_,_,anchor) in zip(actual,anchors))
                if joined is not None:
                    error=max(error,abs((actual[0]-actual[1]).length-joined))
                row['measuredFrames']+=1
                row['maxError']=max(row['maxError'],round(error,5))
                row['mismatchFrames']+=error>.08
    finally:
        scene.frame_set(old)
    return [{**row,'status':('mismatch' if row['mismatchFrames'] or row['blockedFrames'] else 'matched' if row['measuredFrames'] else 'unverified')}
            for row in reports.values()]
