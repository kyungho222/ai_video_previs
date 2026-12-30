"""Contact-driven blocking for registered props, packaged with the shared scene compiler."""

try:
    SWING_TOOL_KEYS
except NameError:
    from .scene_props import SWING_TOOL_KEYS

_OPERATION_KINDS = {
    'swing_equipment': SWING_TOOL_KEYS,
    'open_slide': ('sliding_door','subway_door'), 'close_slide': ('sliding_door','subway_door'),
    'wash_hands': ('sink',), 'brush_teeth': ('toothbrush',), 'brush_hair': ('hairbrush',), 'wipe_face': ('towel',),
    'remove_blanket': ('blanket',), 'remove_bag': ('bag',),
    'grab_overhead': ('subway_strap',), 'fasten_belt': ('car',), 'unfasten_belt': ('car',),
    'steer': ('car',), 'shift_gear': ('car',), 'pole_plant': ('trekking_pole',),
    'use_cooking_tool': ('pan','pot_can','fork','spoon','knife'),
    'curl_weight': ('dumbbell',), 'bench_press': ('barbell','dumbbell'),
    'open_door': ('door','fridge'), 'close_door': ('door','fridge'), 'open_drawer': ('drawer',),
    'close_drawer': ('drawer',), 'press_button': ('button','printer','keyboard','mouse'),
    'toast': ('cup','drink','bottle'), 'selfie': ('phone',), 'use_phone': ('phone',), 'zoom_phone': ('phone',), 'show_phone': ('phone',), 'answer_phone': ('phone',), 'read_book': ('book',), 'close_book': ('book',),
    'turn_page': ('book','document'), 'write': ('pen',), 'type_keyboard': ('keyboard',),
    'use_mouse': ('mouse',), 'drink': ('cup','drink','bottle'), 'eat': ('food','fork','spoon'),
    'pour': ('cup','drink','bottle'), 'wear_bag': ('bag',), 'chop': ('knife',),
}
_HELD_TASKS = ('brush_teeth','brush_hair','wipe_face','use_cooking_tool','pole_plant','curl_weight','bench_press')
_HANDHELD_OPERATIONS = ('swing_equipment','toast','selfie','use_phone','zoom_phone','show_phone','answer_phone','write','drink','eat','pour','wear_bag','chop') + _HELD_TASKS
_BODY_CONTROLLED = ('swing_equipment','toast','selfie','answer_phone','write','drink','eat','pour','wear_bag','chop')


def _prop_ease(value):
    u=max(0.,min(1.,value))
    return u*u*(3-2*u)


def _hinge_leaf_intersects(rig, kind, angle, position, radius):
    from mathutils import Vector
    root = rig['root']
    width, depth, height = rig.get('componentDimensions', root.scale)
    local = root.matrix_world.inverted() @ Vector(position)
    if local.z >= height or local.z < -height:
        return False
    delta = Vector((local.x + .5 * width, local.y - (.47 * depth if kind == 'fridge' else 0.), 0.))
    direction = Vector((_scene_math.cos(angle), _scene_math.sin(angle), 0.))
    nearest = direction * max(0., min(width, delta.dot(direction)))
    return (delta - nearest).length < radius + depth * .075


def _operation_geometry(rig, key, value, *, apply=False, hinge_contact=None):
    """Transform the moving component while the cabinet/hinge root stays fixed."""
    from mathutils import Quaternion, Vector
    root=rig['root']
    sx,sy,sz=rig.get('componentDimensions',root.scale)
    parts=rig['parts']
    if key in ('door','fridge'):
        fridge=key=='fridge'
        pivot=Vector((-.5*sx,.47*sy if fridge else 0.,0.))
        rotation=Quaternion((0,0,1),value)
        indices=('part_0','part_1')
        handle=Vector((.37*sx,.58*sy,.60*sz) if fridge else (.36*sx,.1*sy,.48*sz))
        if hinge_contact is not None:
            handle.x = (.5 - hinge_contact) * -sx
        center=lambda p:pivot+rotation @ (p-pivot)
    elif key in ('sliding_door','subway_door'):
        if apply:
            for index,sign in enumerate((-1,1)):
                name='part_'+str(index)
                part=parts[name]
                original=rig.setdefault('componentStart',{}).setdefault(name,part.location.copy())
                part.location=original+Vector((sign*value,0,0))
        return root.matrix_world.translation
    elif key=='drawer':
        rotation=Quaternion()
        indices=('part_2','part_4','part_5')
        handle=Vector((0,.56*sy,.5*sz))
        center=lambda p:p+Vector((0,value,0))
    elif key in ('book','book_page','document'):
        pivot=Vector((-.46*sx,0,.85*sz))
        rotation=Quaternion((0,1,0),-value)
        indices=('part_3',) if key=='book_page' else ('part_1',)
        leaf=parts[indices[0]]
        rest=rig.setdefault('componentStart',{}).setdefault(indices[0],leaf.location.copy())
        handle=rest+Vector((leaf.scale.x*.8,0,leaf.scale.z*.5))
        center=lambda p:pivot+rotation @ (p-pivot)
    else:
        rotation=Quaternion()
        index={'button':1,'printer':2,'keyboard':1,'mouse':1}.get(key,1)
        indices=('part_'+str(index),)
        part=parts[indices[0]]
        original=rig.setdefault('componentStart',{}).setdefault(indices[0],part.location.copy())
        handle=original+Vector((0,0,part.scale.z/2))
        center=lambda p:p+Vector((0,0,-value))
    if apply:
        for name in indices:
            part=parts[name]
            original=rig.setdefault('componentStart',{}).setdefault(name,part.location.copy())
            part.location=center(original)
            part.rotation_euler=(0,-value,0) if key in ('book','book_page','document') else rotation.to_euler()
    return root.matrix_world @ center(handle)


def _prop_point(rig, factors):
    from mathutils import Vector
    if frame:=rig.get('catalogFrame'):
        factors=scene_prop_local_point(factors,*frame)
    size=rig.get('componentDimensions',(1.,1.,1.))
    return rig['root'].matrix_world @ Vector([a*b for a,b in zip(factors,size)])


def _prop_world_extent(rig, scene):
    corners=_scene_bounds([rig['root']],scene,'full')
    return [(min(p[i] for p in corners),max(p[i] for p in corners)) for i in range(3)]


def _interaction_source_hand(actor, hand):
    return actor['parts']['L_Hand' if hand=='left' else 'R_Hand']


def _interaction_grip_goal(actor, prop, sample, owner, name, other, scene, weight, toast_goal=None):
    """Solve a held prop from its functional point, using the same wrist grip."""
    from mathutils import Euler, Vector
    root=prop['root']
    body=actor['root'].matrix_world
    body_yaw=body.to_euler().z
    head=actor['parts']['Head']
    # Heads have already been keyed through the previous frame; keeping the
    # current root transform means body movement never leaves the device behind.
    head_point=body @ head.location
    head_basis=body.to_quaternion() @ head.rotation_euler.to_quaternion()
    sign=-1 if owner=='left' else 1
    sx,sy,sz=root.scale
    rotation=Euler((0,0,body_yaw),'XYZ').to_quaternion()
    if name=='swing_equipment':
        gear=root.get('previs_prop_type')
        if gear in ('oar','fishing_rod'):
            pulse=_scene_math.sin(sample.get('gesture_seconds',sample['seconds'])*5)
            destination=body @ Vector((sign*(.46+.12*pulse),.47+.24*pulse,.78 if gear=='oar' else 1.58))
            tip=Vector((0,0,.84*sz))
            forward=Vector((sign*.36,.57+.12*pulse,-.48 if gear=='oar' else .36))
            rotation=(body.to_quaternion() @ forward).to_track_quat('Z','Y')
        else:
            if not other:
                return None
            center=_prop_world_extent(other,scene)
            destination=Vector([(a+b)*.5 for a,b in center])
            tip=(Vector((.16*sx,0,.09*sz)) if gear=='golf_club' else
                 Vector((0,0,.93*sz if gear in ('baseball_bat','billiard_cue') else .74*sz)))
            relative=body.inverted() @ destination
            relative-=Vector((sign*.31,.10,1.36-human_pose(sample)['crouch']))
            if gear=='golf_club':
                relative=-relative
            if relative.length>1e-6:
                rotation=(body.to_quaternion() @ relative).to_track_quat('Z','Y')
    elif name=='toast':
        destination=toast_goal
        tip=Vector((0,0,.80*sz))
    elif name=='selfie':
        crouch=human_pose(sample)['crouch']
        destination=body @ Vector((sign*.18,.47,1.60-crouch))
        tip=Vector((0,-.06*sy,.78*sz))
        rotation=Euler((-.13,0,body_yaw),'XYZ').to_quaternion()
    elif name=='answer_phone':
        destination=head_point+head_basis @ Vector((sign*.167,0,0))
        tip=Vector((0,-.075*sy,.77*sz))
    elif name in ('drink','eat'):
        destination=head_point+head_basis @ Vector((0,.192,-.077))
        tip=Vector((0,0,sz*(.9 if name=='drink' else .52)))
        rotation=Euler((-.56 if name=='drink' else -.20,0,body_yaw),'XYZ').to_quaternion()
    elif name=='write':
        extents=_prop_world_extent(other,scene)
        top=_scene_measured_support(scene,other,{'kind':'prop','label':other['root'].get('previs_label'),
                                                'shape':'box'})
        if not top or not top.get('horizontal'):
            return None
        center=[(a+b)/2 for a,b in extents]
        phase=sample['gesture_seconds']*8
        destination=Vector((center[0]+min(.055,(extents[0][1]-extents[0][0])*.26)*_scene_math.sin(phase),
                            center[1]+min(.025,(extents[1][1]-extents[1][0])*.26)*_scene_math.cos(phase*2),
                            top['height']))
        tip=Vector((-.5*sx,0,.42*sz))
        rotation=Euler((0,-1.03,body_yaw),'XYZ').to_quaternion()
    elif name=='chop':
        extents=_prop_world_extent(other,scene)
        x,y,z=[(a+b)/2 for a,b in extents]
        phase=sample['gesture_seconds']*13
        destination=Vector((x,y,z+.045*max(0.,_scene_math.sin(phase))))
        tip=Vector((-.22*sx,0,.02*sz))
    elif name=='pour':
        extents=_prop_world_extent(other,scene)
        receptacle=Vector(((extents[0][0]+extents[0][1])/2,(extents[1][0]+extents[1][1])/2,extents[2][1]))
        destination=receptacle+Vector((0,0,.18))
        tip=Vector((0,0,sz))
        rotation=Euler((-1.13,0,body_yaw),'XYZ').to_quaternion()
    else:
        return None
    if name in ('drink','toast','pour') and prop.get('catalogFrame'):
        # The mouth or rim is the physical top of an upright dimensions prop.
        tip.z=sz
    elif frame:=prop.get('catalogFrame'):
        physical_size=(sx,sy,sz)
        tip=Vector([a*b for a,b in zip(scene_prop_local_point(
            [v/k for v,k in zip(tip,physical_size)],*frame),physical_size)])
    center=_prop_world_extent(prop,scene)
    box_center=Vector([(a+b)/2 for a,b in center])
    grip_local=Vector([a*b for a,b in zip(root.matrix_world.inverted() @ box_center,root.scale)])
    wrist=root.rotation_euler.to_quaternion().slerp(rotation,weight)
    resting=sample.get('heldHands',{}).get(owner)
    if resting is None:
        return None
    resting=Vector(resting)
    start=sample.get('gesture_start')
    key=(start,name)
    local_rest=actor.setdefault('operationHandRest',{}).setdefault(key,body.inverted() @ resting)
    neutral=body @ local_rest
    # Use the actual grip offset rather than making the tool tip the palm.
    gap=box_center-resting
    grip_local-=root.rotation_euler.to_quaternion().inverted() @ gap
    goal=destination+wrist @ (grip_local-tip)
    requested=neutral.lerp(goal,weight)
    return {'hand':owner,'goal':requested,'tip':tip,'destination':destination,
            'grip':grip_local,'rotation':wrist,'stream':receptacle if name=='pour' else None}


def _scene_interaction_requests(plan,rigs,samples,grips,worn,scene,time):
    """Resolve only explicit semantic actions to concrete, measurable hand targets."""
    from mathutils import Vector
    requests={}
    for ident,sample in samples.items():
        action=sample.get('gesture_action') or sample['action']
        target=action_target(sample)
        prop=rigs.get(target)
        actor=rigs[ident]
        if actor['root'].get('previs_kind')!='human':
            continue
        if action not in PROP_ACTIONS and not (action in ('push','pull') and prop and prop['root'].get('previs_kind')=='prop'):
            continue
        side=sample.get('gesture_hand') or 'right'
        start=sample.get('gesture_start',time)
        phase=sample.get('gesture_phase',sample['phase'])
        key=prop['root'].get('previs_prop_type') if prop else None
        owners=grips.get(target,{}).get('holders',{})
        owner=owners.get(ident,{}).get('hand')
        other=rigs.get(sample.get('interactionTarget'))
        row={'actor':ident,'target':target,'action':action,'start':start,'key':key,'hands':{},'phase':phase}
        requests[ident]=row
        if not prop or action in _OPERATION_KINDS and key not in _OPERATION_KINDS[action]:
            row['failure']='unsupported_target_geometry'
            continue
        if action in ('open_door', 'close_door', 'open_drawer', 'close_drawer') and not sample.get('gesture_hand_specified'):
            occupied = {state['holders'][ident]['hand'] for state in grips.values()
                        if ident in state.get('holders', {})}
            occupied.update(contact['hand'] for contact in (plan.get('executionLinks') or {}).get('contacts', ())
                            if contact.get('subject') == ident and contact.get('target') != target
                            and contact['start'] <= time < contact['end'])
            # Keep the originally selected side where possible, including across frames.
            operation_key = (start, action, target)
            preferred = actor.setdefault('operationHands', {}).get(operation_key, side)
            free = [hand for hand in (preferred, 'left' if preferred == 'right' else 'right')
                    if hand not in occupied]
            if not free:
                row['failure'] = 'hand_occupied'
                continue
            side = actor['operationHands'][operation_key] = free[0]
        if action in _HANDHELD_OPERATIONS and not owner:
            row['failure']='held_prop_required'
            continue
        if owner and action in ('use_phone','zoom_phone','turn_page','close_book') and not sample.get('gesture_hand_specified'):
            side='right' if owner=='left' else 'left'
        if action in ENVIRONMENT_PROP_ACTIONS:
            if action in _HELD_TASKS and sample.get('gesture_hand_specified') and owner!=side:
                row['failure']='specified_hand_does_not_hold_prop'
                continue
            _scene_prepare_environment_action(row,actor,prop,sample,owner,side,other,worn,scene)
            if row.get('done'):
                requests.pop(ident)
            continue
        if action in ('write','pour','chop') and (not other or other['root'].get('previs_kind')!='prop'):
            row['failure']='destination_required'
            continue
        if action in ('open_door','close_door','open_drawer','close_drawer','turn_page','read_book','close_book','press_button'):
            opening_passage = None
            if action == 'open_door' and key == 'door':
                tracks = plan.get('tracks', ())
                opening = next((track for track in tracks if track['subject'] == ident
                                and track['action'] == action and track.get('target') == target
                                and track['start'] == start), None)
                if opening:
                    opening_passage = next((track['passage'] for track in tracks
                                            if track['subject'] == ident and track['start'] >= opening['end']
                                            and track.get('sourceCard') == opening.get('sourceCard')
                                            and track.get('passage', {}).get('boundary') == target), None)
            evidence = ' '.join(((opening_passage or {}).get('sourceQuote') or '',
                                 (sample.get('gesture_motion') or {}).get('evidence') or '')).casefold()
            if action == 'turn_page' and key == 'book':
                if prop.get('componentValue',0.) < _scene_math.radians(110):
                    row['failure']='cover_not_open'
                    continue
                key = row['key'] = 'book_page'
            initial=actor.setdefault('operationStarts',{}).setdefault((start,action,target),prop.get('componentValue',0.))
            travel=_prop_ease((phase-.22)/.60)
            if key in ('door','fridge'):
                local=prop['root'].matrix_world.inverted() @ actor['root'].location
                # Hold the initial opening side for the operation as the actor crosses the fixture.
                sign = actor.setdefault('operationDirections', {}).setdefault(
                    (start, action, target), 1 if key == 'fridge' or local.y < 0 else -1)
                angle = 58 if key == 'fridge' else 72
                if opening_passage and not any(word in evidence for word in ('살짝', '조금만', '틈만', 'slightly', 'partway')):
                    width, depth = prop.get('componentDimensions', prop['root'].scale)[:2]
                    clearance = .5 * actor['root'].scale.x + .04
                    while angle < 90:
                        radians = _scene_math.radians(angle)
                        if width * (1 - _scene_math.cos(radians)) - depth * _scene_math.sin(radians) >= clearance:
                            break
                        angle += 1
                final=0. if action=='close_door' else sign*_scene_math.radians(angle)
            elif key=='drawer':
                final=0. if action=='close_drawer' else .55*prop.get('componentDimensions',prop['root'].scale)[1]
            elif action in ('read_book','turn_page','close_book'):
                final=_scene_math.radians({'read_book':125,'turn_page':145,'close_book':0}[action])
                if action=='turn_page':
                    # The turning leaf starts at the flat side of the opened book.
                    initial=0.
                row['heldReadable']=bool(owner)
                if action=='read_book' and owner:
                    row.update(component=initial+(final-initial)*travel, terminalValue=final, initialValue=initial)
                    continue
            else:
                initial=0.
                final=.13*prop.get('componentDimensions',prop['root'].scale)[2]
                travel=_prop_ease((phase-.25)/.20)*_prop_ease((.90-phase)/.22)
            value=initial+(final-initial)*travel
            if key in ('door','fridge') and any(
                    _hinge_leaf_intersects(prop, key, value, candidate['root'].matrix_world.translation,
                                           .25 * candidate['root'].scale.x)
                    for candidate in rigs.values() if 'Head' in candidate['parts']):
                row['failure']='door_sweep_intersects_actor'
                continue
            row['component']=value
            if action != 'press_button':
                row['terminalValue']=final
                row['initialValue']=initial
                if action.startswith('close') and abs(initial)<1e-5:
                    row['failure']='already_closed'
                    continue
                row['contactTolerance']=min(.06, max(.02, prop.get('componentDimensions',prop['root'].scale)[0]*.20))
            if opening_passage and not any(name in evidence for name in ('손잡이', '문고리', 'handle', 'knob', 'latch')):
                # Push against the leaf closer to the hinge. The contact still follows the
                # actual moving panel and must pass the same IK and aperture checks.
                point = _operation_geometry(prop, key, value, hinge_contact=.16)
                if not sample.get('gesture_hand_specified'):
                    previous_hand = actor.setdefault('hingeContactHands', {}).get(operation_key)
                    if previous_hand not in free:
                        previous_hand = min(free, key=lambda hand: (
                            actor['parts'].get(('L_' if hand == 'left' else 'R_') + 'Shoulder',
                                               _interaction_source_hand(actor, hand)).matrix_world.translation
                            - point).length)
                    side = actor['hingeContactHands'][operation_key] = previous_hand
                    actor['operationHands'][operation_key] = side
            else:
                point = _operation_geometry(prop, key, value)
            if action == 'close_book' and 'part_3' in prop['parts']:
                row['closeLeaf']=True
            if 'terminalValue' in row:
                row['mechanismReach']=True
            if action=='press_button':
                row['tips']={side:point}
                point=point+Vector((0,0,.117))
            row['hands'][side]=point
        elif action in ('push','pull'):
            root=prop['root']
            extent=_prop_world_extent(prop,scene)
            if owners:
                row['failure']='target_already_owned'
                continue
            center=Vector([(lo+hi)/2 for lo,hi in extent])
            initial,axis=actor.setdefault('pushStarts',{}).setdefault((start,target),
                (root.location.copy(),(center-actor['root'].location)))
            axis=Vector((axis.x,axis.y,0))
            if axis.length<1e-5:
                row['failure']='push_axis_unresolved'
                continue
            axis.normalize()
            distance=(sample.get('gesture_motion') or {}).get('distance')
            delta=axis*(1 if action=='push' else -1)*(distance if distance is not None else .22)*_prop_ease((phase-.25)/.65)
            explicit=any(t['subject']==target and t['action'] in ('move','walk','turn') and t['start']<=time<t['end'] for t in plan['tracks'])
            shift=Vector((0,0,0)) if explicit else initial+delta-root.location
            if not explicit:
                row['translation']=initial+delta
            reach=sum(abs(axis[i])*(extent[i][1]-extent[i][0])/2 for i in (0,1))
            palm=center-axis*(reach+.05)+shift
            palm.z=max(extent[2][0],min(extent[2][1],actor['root'].location.z+1.14))
            row['hands'][side]=palm
        elif action in ('type_keyboard','use_mouse','use_phone','zoom_phone','show_phone'):
            sides=('left','right') if action=='type_keyboard' else (side,)
            row['tips']={}
            if action in ('use_phone','zoom_phone','show_phone'):
                body=actor['root'].matrix_world
                hand_sign=1 if owner=='right' else -1
                crouch=human_pose(sample)['crouch']
                home=body @ Vector((hand_sign*.05,.32,1.29-crouch))
                row['phoneGrip']=(owner,home)
                row['screenYaw']=body.to_euler().z
                if action=='show_phone':
                    if other and other['root'].get('previs_kind')=='human':
                        viewer=(actor['parts']['Head'].matrix_world.translation+
                                other['parts']['Head'].matrix_world.translation)*.5
                        direction=viewer-home
                        row['screenYaw']=_scene_math.atan2(direction.x,-direction.y)
                    row['screenPitch']=-.32*_prop_ease(phase/.35)
                    row['hands'][owner]=home
                    row['ownedHand']=owner
                    continue
                if side==owner:
                    row['ownedHand']=owner
            # Keep the contact pose while the final video animates taps and keystrokes.
            for hand in sides:
                if action in ('use_phone','zoom_phone'):
                    point=body @ Vector((hand_sign*.05,.31,1.31-crouch))
                    retreat=body.to_quaternion() @ Vector((0,-.122,0))
                else:
                    point=_prop_point(prop,((-.23 if hand=='left' else .23) if action=='type_keyboard' else 0.,.12,.93))
                    retreat=Vector((0,0,.119))
                row['tips'][hand]=point
                row['hands'][hand]=home if hand==row.get('ownedHand') else point+retreat
        elif action=='wear_bag':
            # At the endpoint the hand gives way to a shoulder/body anchor.
            body=actor['root'].matrix_world
            offset=[0.,-.24,1.16-human_pose(sample)['crouch']]
            handle=prop['anchors'].get('carry_handle')
            if handle and any(t['action']=='remove_bag' and t.get('target')==target for t in plan['tracks']):
                offset[1]-=.1*prop['root'].scale.y
                offset[2]=1.44-handle.location.z*prop['root'].scale.z-human_pose(sample)['crouch']
            row['wear']=(owner,offset)
            row['hands'][owner]=body @ Vector((-.27 if owner=='left' else .27,-.12,1.48-human_pose(sample)['crouch']))
        elif action in _BODY_CONTROLLED:
            if action=='toast':
                other_id=sample.get('interactionTarget')
                fellow_owners=grips.get(other_id,{}).get('holders',{})
                partner=next(iter(fellow_owners),None)
                partner_sample=samples.get(partner,{})
                if (not other or partner==ident or len(fellow_owners)!=1
                        or other['root'].get('previs_prop_type') not in _OPERATION_KINDS['toast']
                        or (partner_sample.get('gesture_action') or partner_sample.get('action'))!='toast'
                        or action_target(partner_sample)!=other_id or partner_sample.get('interactionTarget')!=target):
                    row['failure']='reciprocal_toast_requires_two_held_cups'
                    continue
                a=actor['root'].matrix_world
                b=rigs[partner]['root'].matrix_world
                a_point=a @ Vector((0,.20,1.37-human_pose(sample)['crouch']))
                b_point=b @ Vector((0,.20,1.37-human_pose(partner_sample)['crouch']))
                axis=b.translation-a.translation
                axis.z=0.
                if axis.length<.10:
                    row['failure']='toast_requires_separate_actors'
                    continue
                sx,sy,_=prop['root'].scale
                row['toastGoal']=(a_point+b_point)/2-axis.normalized()*.36*max(sx,sy)
                row['toastPartner']=partner
                local_start=sample.get('gesture_start',start)
                partner_start=partner_sample.get('gesture_start',time)
                shared_start=max(local_start,partner_start)
                shared_end=min(local_start+sample.get('gesture_duration',0),
                               partner_start+partner_sample.get('gesture_duration',0))
                if not shared_start<=time<shared_end:
                    row['failure']='toast_outside_shared_window'
                    continue
                row['phase']=(time-shared_start)/(shared_end-shared_start)
            row['control']=(prop,owner,other)
            if action=='chop' and other['root'].get('previs_prop_type')=='ingredient':
                row['ingredient']=other
        elif action=='read_book':
            row['failure']='book_support_or_hold_required'
    _scene_validate_toast_partners(requests, rigs, samples, grips, scene)
    return requests


def _scene_validate_toast_partners(requests, rigs, samples, grips, scene):
    from mathutils import Vector
    for ident,row in requests.items():
        partner=requests.get(row.get('toastPartner'))
        if row['action']!='toast' or row.get('failure') or not partner or partner.get('failure'):
            if row['action']=='toast' and not row.get('failure'):
                row['failure']='toast_partner_unavailable'
            continue
        for contact in (row,partner):
            actor=rigs[contact['actor']]
            prop,hand,other=contact['control']
            bounds=_prop_world_extent(prop,scene)
            center=Vector([(lo+hi)/2 for lo,hi in bounds])
            offset=grips[contact['target']].get('contactOffset',(0,0,0))
            sample={**samples[contact['actor']],'heldHands':{hand:list(center-Vector(offset))}}
            pose=_interaction_grip_goal(actor,prop,sample,hand,'toast',other,scene,1.,contact['toastGoal'])
            shoulder=human_pose(sample)['joints'][hand[0].upper()+'_Shoulder']
            if not pose or not scene_arm_can_reach(actor['root'].matrix_world,shoulder,pose['goal']):
                row['failure']=partner['failure']='toast_pair_out_of_reach'
                break


def _scene_apply_interaction_request(row,sample,actor,scene):
    """Reserve only free wrists or the wrist that already holds this exact prop."""
    if not row or row.get('failure'):
        return
    from mathutils import Vector
    phase=row['phase']
    weight=_prop_ease(phase/.22)
    if row.get('phoneGrip'):
        hand,goal=row['phoneGrip']
        if hand in sample['heldHands']:
            sample['heldHands'][hand]=list(Vector(sample['heldHands'][hand]).lerp(goal,weight))
    if row.get('control'):
        prop,hand,destination=row['control']
        weight*=_prop_ease((1-phase)/.16)
        if row['action']=='swing_equipment':
            weight=_prop_ease(phase/.49)*_prop_ease((1-phase)/.49)
        if row['action']=='toast':
            weight=_prop_ease(phase/.42)*_prop_ease((1-phase)/.42)
        control=_interaction_grip_goal(actor,prop,sample,hand,row['action'],destination,scene,weight,
                                       toast_goal=row.get('toastGoal'))
        if not control:
            row['failure']='held_anchor_unavailable'
            return
        row['heldPose']=control
        row['weight']=weight
        sample['heldHands'][hand]=list(control['goal'])
    for hand,goal in row['hands'].items():
        wearer=row.get('wear')
        same_control = row['action']=='steer' and sample.get('contactTargets',{}).get(hand)==row['target']
        if hand in sample['heldHands'] and hand!=row.get('ownedHand') and not (same_control or wearer and wearer[0]==hand):
            row['failure']='hand_occupied'
            return
    for hand,goal in row['hands'].items():
        side='L' if hand=='left' else 'R'
        neutral=actor['root'].matrix_world @ Vector(human_pose(sample)['joints'][side+'_Hand'])
        original=Vector(sample['heldHands'][hand]) if hand in sample['heldHands'] else neutral
        position=original.lerp(goal,weight)
        row['hands'][hand]=position
        if hand in sample['heldHands']:
            sample['heldHands'][hand]=list(position)
        else:
            sample.setdefault('interactionHands',{})[hand]=list(position)
    if row.get('mechanismReach'):
        sample['mechanismReach'] = next(iter(row['hands'].items()))
    if row.get('ownedHand') in row.get('tips',{}):
        sample['operatingGripHand']=row['ownedHand']
    if weight>.9 and row.get('tips'):
        sample['interactionTips']=row['tips']


def _scene_commit_prop_actuator(row, prop, record, frame):
    if 'actuator' in row:
        part,rotation,location=row['actuator']
        prop['parts'][part].rotation_euler=rotation
        prop['parts'][part].location=location
        _pv_key(prop['parts'][part],frame)
        if 'angle' in row:
            record['wheelAngle']=round(row['angle'],4)


def _scene_commit_seat_belt(row, actor, record, ident, frame):
    if 'beltSpan' in row:
        origin,hand,progress=row['beltSpan']
        palm=_interaction_source_hand(actor,hand).matrix_world.translation
        belt=actor.get('seatBelt')
        if belt is None:
            belt=_scene_primitive(ident+'_SeatBelt','box',(0,0,0),(.04,.015,.01),(.12,.12,.14),actor['root'])
            belt.hide_render=True
            belt.keyframe_insert(data_path='hide_render',frame=1)
            actor['seatBelt']=belt
        body=actor['root'].matrix_world.inverted()
        origin,palm=body @ origin,body @ palm
        span=palm-origin
        belt.hide_render=progress<=.03 or span.length<.015
        belt.keyframe_insert(data_path='hide_render',frame=frame)
        belt.location=(origin+palm)/2
        belt.scale.z=max(.01,span.length)
        if span.length>1e-6:
            belt.rotation_euler=span.to_track_quat('Z','Y').to_euler()
        _pv_key(belt,frame)
    if 'beltFastened' in row:
        actor['root']['seatBeltFastened']=row['beltFastened']
        actor['root'].keyframe_insert(data_path='["seatBeltFastened"]',frame=frame)
        record['beltFastened']=row['beltFastened']


def _scene_commit_detached_prop(row, actor, prop, root, grips, worn, record, ident, target, frame, scene):
    from mathutils import Vector
    if row.get('detach') and target in worn:
        hand=row['detach']
        palm=_interaction_source_hand(actor,hand).matrix_world.translation
        handle=prop['anchors'].get('carry_handle')
        points=_scene_bounds([root],scene,'full')
        center=Vector([(min(p[i] for p in points)+max(p[i] for p in points))/2 for i in range(3)])
        contact=handle.matrix_world.translation if handle else center
        root.location+=palm-contact
        worn.pop(target)
        grips[target]={'contactOffset':list(center-contact),
            'holders':{ident:{'hand':hand,'offset':_scene_rotate_xy(
            list(root.location-actor['root'].location),-_scene_math.degrees(actor['root'].rotation_euler.z)),
            'yawOffset':0.,'crouch':row['crouch']}}}
        _pv_key(root,frame)
        record['detachedToHand']=True


def _scene_commit_prop_screen(row, actor, root, grips, ident, target, frame):
    if 'screenYaw' in row:
        root.rotation_euler.z=row['screenYaw']
        if 'screenPitch' in row:
            root.rotation_euler.x=row['screenPitch']
        grip=grips.get(target,{}).get('holders',{}).get(ident)
        if grip:
            grip['yawOffset']=_scene_math.degrees(row['screenYaw']-actor['root'].rotation_euler.z)
        _pv_key(root,frame)


def _scene_commit_prop_component(row, prop, root, used, record, name, target, key, phase, frame):
    if 'component' in row:
        used.add(target)
        state = 'pageValue' if key=='book_page' else 'componentValue'
        prop[state]=row['component']
        if row.get('closeLeaf'):
            prop['pageValue']=min(prop.get('pageValue',0.),row['component'])
            _operation_geometry(prop,'book_page',prop['pageValue'],apply=True)
        _operation_geometry(prop,key,row['component'],apply=True)
        for part in prop['componentStart']:
            _pv_key(prop['parts'][part],frame)
        record['componentValue']=round(row['component'],5)
        if 'initialValue' in row:
            record['changed']=record.get('changed',False) or abs(row['component']-row['initialValue'])>.001
        if ((name=='press_button' and phase>=.66) or (name=='turn_page' and phase>=.82)) and not record.get('activated'):
            record['activated']=True
            counter='buttonState' if name=='press_button' else 'page'
            prop[counter]=1-prop.get(counter,0) if name=='press_button' else prop.get(counter,0)+1
            record[counter]=prop[counter]
            root[counter]=prop[counter]
            root.keyframe_insert(data_path='["'+counter+'"]',frame=frame)


def _scene_commit_prop_translation(row, root, released, record, target, time, frame):
    if 'translation' in row:
        root.location=row['translation']
        released[target]={'position':list(root.location),'yaw':_scene_math.degrees(root.rotation_euler.z),'time':time}
        _pv_key(root,frame)
        record['position']=list(root.location)


def _scene_commit_worn_prop(row, actor, root, grips, worn, record, ident, target, time, phase):
    if row.get('wear') and phase>=.80 and target in grips and target not in worn:
        hand,offset=row['wear']
        initial=list(actor['root'].matrix_world.inverted() @ root.location)
        worn[target]={'actor':ident,'offset':offset,'initialOffset':initial,'hand':hand,'time':time}
        grips.pop(target,None)
        record['attachedToBody']=True


def _scene_commit_interactions(requests,rigs,grips,worn,released,report,scene,frame,time,stream):
    """Apply only reachable mechanisms and measure the final contact against the rig."""
    import bpy
    from mathutils import Vector
    if stream:
        stream.hide_render=True
    used=set()
    for ident,row in requests.items():
        actor=rigs[ident]
        name,target,key,phase=(row[k] for k in ('action','target','key','phase'))
        prop=rigs.get(target)
        record=report.setdefault((ident,row['start'],name,target),{'subject':ident,'target':target,
            'action':name,'start':row['start'],'samples':0,'matchedSamples':0,'maximumError':0.})
        if 'terminalValue' in row:
            record['expectedComponentValue']=row['terminalValue']
            record['initialComponentValue']=row.get('initialValue',prop.get('componentValue',0.))
            record['mechanismType']=key
            if row.get('heldReadable'):
                record['heldReadable']=True
        if row.get('failure'):
            if not record.get('attachedToBody'):
                record['reason']=row['failure']
            continue
        if row.get('mechanismReach'):
            record['operatingHands'] = sorted(set(record.get('operatingHands', ())) | row['hands'].keys())
        if target in used and 'component' in row:
            record['reason']='competing_actuator'
            continue
        contacts=[(_interaction_source_hand(actor,hand).matrix_world.translation-point).length
                  for hand,point in row['hands'].items()]
        error=max(contacts,default=0.)
        tolerance=row.get('contactTolerance',.06)
        if phase>=.22:
            record['contactTolerance']=round(tolerance,4)
            record['samples']+=1
            record['handSamples']=record.get('handSamples',0)+bool(contacts)
            record['maximumError']=max(record['maximumError'],round(error,4))
            record['matchedSamples']+=error<=tolerance and (bool(contacts) or not row.get('heldReadable'))
        if error>tolerance:
            if not row.get('heldReadable'):
                if phase>.40:
                    record['reason']='hand_could_not_reach'
                continue
            if phase>=.22:
                record['handApproximationSamples']=record.get('handApproximationSamples',0)+1
        root=prop['root']
        _scene_commit_prop_actuator(row, prop, record, frame)
        if row.get('upright'):
            root.rotation_euler.x=root.rotation_euler.y=0.
            _pv_key(root,frame)
        _scene_commit_seat_belt(row, actor, record, ident, frame)
        _scene_commit_detached_prop(row, actor, prop, root, grips, worn, record, ident, target, frame, scene)
        for hand,point in row.get('tips',{}).items():
            index=actor['parts'].get(('L' if hand=='left' else 'R')+'_Index')
            if index and not index.hide_render:
                tip=index.matrix_world @ Vector((0,0,.5))
                if (tip-point).length<=.035:
                    record['fingertipSamples']=record.get('fingertipSamples',0)+1
        _scene_commit_prop_screen(row, actor, root, grips, ident, target, frame)
        _scene_commit_prop_component(row, prop, root, used, record, name, target, key, phase, frame)
        _scene_commit_prop_translation(row, root, released, record, target, time, frame)
        if row.get('heldPose'):
            pose=row['heldPose']
            palm=_interaction_source_hand(actor,pose['hand']).matrix_world.translation
            root.rotation_euler=pose['rotation'].to_euler()
            root.location=palm-pose['rotation'] @ pose['grip']
            _pv_key(root,frame)
            if phase >= .22 and not contacts:
                holder = grips.get(target, {}).get('holders', {}).get(ident)
                if holder and holder['hand'] == pose['hand']:
                    bpy.context.view_layer.update()
                    held_contact = root.matrix_world @ Vector(pose['grip'])
                    hand_error = (held_contact - _interaction_source_hand(actor, pose['hand']).matrix_world.translation).length
                    record['handSamples'] += 1
                    record['maximumError'] = max(record['maximumError'], round(hand_error, 4))
                    if hand_error > tolerance:
                        record['matchedSamples'] -= 1
            actual=root.location+pose['rotation'] @ pose['tip']
            if row['weight']>.95:
                distance=(actual-pose['destination']).length
                record['functionalContact']=record.get('functionalContact',0)+(distance<=.065)
                record['maximumFunctionalError']=max(record.get('maximumFunctionalError',0.),round(distance,4))
                ingredient=row.get('ingredient')
                if ingredient and distance<=.065 and phase>=.52 and not ingredient.get('prepared'):
                    # Keep the ingredient root and ID while separating its visible pieces.
                    for index,offset in ((0,-.10),(2,.10)):
                        part=ingredient['parts']['part_'+str(index)]
                        _pv_key(part,frame-1)
                        part.location.x+=offset
                        _pv_key(part,frame)
                    ingredient['prepared']=True
                    record['prepared']=True
                if stream and pose['stream'] is not None and distance<=.065:
                    drop=pose['stream']-actual
                    if drop.z<-.045 and drop.length>.05:
                        stream.hide_render=False
                        stream.location=(actual+pose['stream'])/2
                        stream.scale.z=drop.length
                        stream.rotation_euler=drop.to_track_quat('Z','Y').to_euler()
                        record['streamSamples']=record.get('streamSamples',0)+1
            if target in grips:
                grip=grips[target]['holders'].get(ident)
                if grip:
                    grip['offset']=_scene_rotate_xy(list(root.location-actor['root'].location),
                                                  -_scene_math.degrees(actor['root'].rotation_euler.z))
        _scene_commit_worn_prop(row, actor, root, grips, worn, record, ident, target, time, phase)
    if stream:
        stream.keyframe_insert(data_path='hide_render',frame=frame)
        _pv_key(stream,frame)
