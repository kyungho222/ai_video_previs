"""Scene-specific uses of shared hand contact, mechanisms and ownership."""

def _scene_prepare_environment_action(row, actor, prop, sample, owner, side, other, worn, scene):
    from mathutils import Vector
    action,target,key,start,phase=(row[k] for k in ('action','target','key','start','phase'))
    ident=row['actor']
    if action in _HELD_TASKS:
        body=actor['root'].matrix_world
        crouch=human_pose(sample)['crouch']
        sign=-1 if owner=='left' else 1
        pulse=(1-_scene_math.cos(sample['gesture_seconds']*7))/2
        if action in ('brush_teeth','brush_hair','wipe_face'):
            head=actor['parts']['Head']
            head_basis=body.to_quaternion() @ head.rotation_euler.to_quaternion()
            offset=(sign*(.21-.06*pulse),.06,.10+.08*pulse)
            if action!='brush_hair':
                offset=(sign*(.10+.055*pulse),.23,.02 if action=='wipe_face' else -.07)
            goal=body @ head.location + head_basis @ Vector(offset)
        elif action=='curl_weight':
            goal=body @ Vector((sign*.32,.26+.11*pulse,.97+.45*pulse-crouch))
        elif action=='bench_press':
            goal=body @ Vector((sign*.29,.24+.29*pulse,1.45-crouch))
            if key=='barbell':
                opposite='right' if owner=='left' else 'left'
                row['hands'][opposite]=body @ Vector((-sign*.29,.24+.29*pulse,1.45-crouch))
        elif action=='pole_plant':
            length=prop['root'].scale.z
            goal=body @ Vector((sign*.37,.18+.15*pulse,.91-crouch+.10*pulse))
            goal.z=body.translation.z+.81*length+.10*pulse
            row['upright']=True
        else:
            if not other:
                row['failure']='destination_required'
                return
            extent=_prop_world_extent(other,scene)
            goal=Vector([(lo+hi)/2 for lo,hi in extent])
            goal.x+=.09*_scene_math.sin(sample['gesture_seconds']*8)
            goal.z=extent[2][1]+.13+.035*pulse
        row['hands'][owner]=goal
        row['ownedHand']=owner
    elif action=='wash_hands':
        for hand,sign in (('left',-1),('right',1)):
            point=_prop_point(prop,(sign*.08,.24,.98))
            point.x+=.025*_scene_math.sin(sample['gesture_seconds']*12)
            row['hands'][hand]=point
    elif action=='grab_overhead':
        anchor=prop.get('anchors',{}).get('grip')
        if anchor:
            row['hands'][side]=anchor.matrix_world.translation
        else:
            row['failure']='grip_anchor_missing'
    elif action in ('fasten_belt','unfasten_belt','steer','shift_gear'):
        if action=='steer':
            from mathutils import Quaternion
            angle=_scene_math.radians(sample.get('gesture_yaw') or 55.)
            angle*=_prop_ease(phase/.8)
            rotation=Quaternion((0,1,0),angle)
            wheel=prop['parts']['part_8']
            for hand,sign in (('left',-1),('right',1)):
                row['hands'][hand]=prop['root'].matrix_world @ (
                    wheel.location+rotation @ Vector((sign*.072*prop['componentDimensions'][0],-.03,0)))
            spoke=prop['parts']['part_9']
            initial=prop.setdefault('steeringSpoke',spoke.location.copy())
            row['actuator']=('part_9',rotation.to_euler(),wheel.location+rotation @ (initial-wheel.location))
            row['angle']=_scene_math.degrees(angle)
        elif action=='shift_gear':
            gear=prop['parts']['part_10']
            shift=_prop_ease(phase/.8)
            from mathutils import Euler
            rotation=Euler((-.35*shift,0,0))
            row['actuator']=('part_10',rotation,gear.location.copy())
            row['hands'][side]=prop['root'].matrix_world @ (gear.location+
                rotation.to_quaternion() @ Vector((0,0,.072*prop['componentDimensions'][2])))
        else:
            buckle=_prop_ease(phase/.8)
            if action=='unfasten_belt':
                buckle=1.-buckle
            body=actor['root'].matrix_world
            crouch=human_pose(sample)['crouch']
            origin=body @ Vector((-.30,.03,1.46-crouch))
            latch=body @ Vector((.21,.16,1.14-crouch))
            row['hands'][side]=origin.lerp(latch,.16+.84*buckle)
            row['beltSpan']=(origin,side,buckle)
            if phase>=.8:
                row['beltFastened']=action=='fasten_belt'
    elif action in ('open_slide','close_slide'):
        initial=actor.setdefault('operationStarts',{}).setdefault((start,action,target),prop.get('componentValue',0.))
        final=.49*prop['componentDimensions'][0] if action=='open_slide' else 0.
        row['component']=initial+(final-initial)*_prop_ease(phase)
        row['terminalValue']=final
    elif action=='remove_blanket':
        root=prop['root']
        center=Vector([(lo+hi)/2 for lo,hi in _prop_world_extent(prop,scene)])
        initial=actor.setdefault('pushStarts',{}).setdefault((start,target),(root.location.copy(),center-root.location))
        shift=Vector(_scene_rotate_xy([0,.36*_prop_ease(phase),0],sample['yaw']))
        row['translation']=initial[0]+shift
        row['hands'][side]=row['translation']+initial[1]+Vector(_scene_rotate_xy([0,-.30*prop['root'].scale.y,0],sample['yaw']))
    elif action=='remove_bag':
        body=actor['root'].matrix_world
        crouch=human_pose(sample)['crouch']
        sign=-1 if side=='left' else 1
        goal=Vector((sign*.28,-.09,1.40-crouch))
        if target not in worn or worn[target]['actor']!=ident:
            if owner==side:
                row['ownedHand']=side
                carry=Vector((sign*.32,.14,1.01-crouch))
                row['hands'][side]=body @ goal.lerp(carry,_prop_ease((phase-.8)/.16))
            else:
                row['failure']='body_attachment_required'
            return
        row['hands'][side]=body @ goal
        if phase>=.8:
            row['detach']=side
            row['crouch']=crouch
