"""Shared contact goals for character pairs, independent of the camera."""


def _scene_pair_goals(tracks, rigs, samples, busy, time):
    from mathutils import Vector

    requests={}
    goals={}
    claims=set()
    active=[row for row in tracks if row['start']<=time<row['end']]
    lookup={(row['subject'],row.get('target'),row['action']):row for row in active}
    for (actor,partner,action),row in lookup.items():
        if partner not in rigs or 'R_Hand' not in rigs[partner]['parts']:
            continue
        mutual=action in ('handshake','hold_hands','hug')
        reverse=lookup.get((partner,actor,action)) if mutual else None
        if reverse and actor>partner:
            continue
        joints={ident:human_pose(samples[ident])['joints'] for ident in (actor,partner)}
        roots={ident:rigs[ident]['root'].matrix_world for ident in (actor,partner)}

        def point(ident,name):
            return roots[ident] @ Vector(joints[ident][name])

        def side(ident,other,preferred):
            return preferred or min(('L','R'),key=lambda s:
                (point(ident,s+'_Shoulder')-roots[other].translation).length_squared)

        specified={'left':'L','right':'R'}
        hand=side(actor,partner,specified.get(row.get('hand')) or ('R' if action=='handshake' else None))
        other=(specified.get(reverse.get('hand')) if reverse else None) or (hand if action=='handshake' else None) or min(
            ('L','R'),key=lambda palm:(point(partner,palm+'_Shoulder')-point(actor,hand+'_Shoulder')).length_squared)
        start=max(row['start'],reverse['start']) if reverse else row['start']
        end=min(row['end'],reverse['end']) if reverse else row['end']
        edge=min(.2,(end-start)/4)
        elapsed=time-start
        weight=max(0.,min(1.,elapsed/edge,(end-time)/edge))
        anchored=[]
        joined=None
        if action in ('hold_hands','handshake'):
            a,b=point(actor,hand+'_Shoulder'),point(partner,other+'_Shoulder')
            normal=b-a
            normal.z=0
            if normal.length<1e-6:
                normal=roots[partner].translation-roots[actor].translation
                normal.z=0
            unit=normal.normalized()
            center=(a+b)/2
            center.z-=.38 if action=='hold_hands' else .23-.036*_scene_math.sin(elapsed*13)
            if row.get('handPosition') is not None:
                center=Vector(row['handPosition'])
            ra=.06*rigs[actor]['root'].scale.x
            rb=.06*rigs[partner]['root'].scale.x
            anchored=[(actor,hand,center-unit*ra),(partner,other,center+unit*rb)]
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
            anchor=point(partner,other+'_Shoulder')
            outward=point(actor,hand+'_Shoulder')-anchor
            outward.z=0
            anchor+=outward.normalized()*.105*rigs[partner]['root'].scale.x
            if action=='pat_shoulder':
                anchor.z+=.052+.042*abs(_scene_math.sin(elapsed*10))
            else:
                anchor.z-=.11*rigs[partner]['root'].scale.z
            anchored=[(actor,hand,anchor)]
        key=(actor,partner,action,row['start'],row['end'])
        hands={(ident,palm) for ident,palm,_ in anchored}
        blocked=bool(hands & (busy | claims)) or (mutual and not reverse and
                    (samples[partner].get('gesture_action') or samples[partner]['action']) in
                    ARM_ACTIONS+PROP_ACTIONS+('hold','reach','point','wave','wave_both','clap','handshake'))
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
