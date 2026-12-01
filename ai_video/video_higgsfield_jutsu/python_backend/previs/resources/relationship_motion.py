"""Time-varying object relationships; identical sampling locally and in Blender."""
import math as _relation_math


def relation_rotate(vector, yaw):
    angle=_relation_math.radians(yaw);c,s=_relation_math.cos(angle),_relation_math.sin(angle)
    return [c*vector[0]-s*vector[1],s*vector[0]+c*vector[1],vector[2]]


def sample_relationship_pose(plan, ident, time, base, stack=()):
    result=base(plan,ident,time)
    links=[r for r in (plan.get('relationshipPlan') or {}).get('links',[])
           if r['subject']==ident and r['start']<=time and r.get('bind')]
    if not links:return result
    # Most recent binding wins after a non-overlapping transfer. A release keeps
    # its world pose plus any independent movement after the release boundary.
    link=max(links,key=lambda r:r['start'])
    if any(node==ident and time>=when-1e-10 for node,when in stack):raise ValueError('Cyclic execution relationship: '+ident)
    at=min(time,link['end'])
    if time>=link['end']:at=max(link['start'],at-1e-8)
    parent=sample_relationship_pose(plan,link['target'],at,base,stack+((ident,time),))
    offset=relation_rotate(link['offset'],parent['yaw'])
    position=[a+b for a,b in zip(parent['position'],offset)]
    if time>link['end']:
        released=base(plan,ident,link['end'])
        position=[p+a-b for p,a,b in zip(position,result['position'],released['position'])]
    result['position']=position
    result['yaw']=parent['yaw']+link['yawOffset']+(result['yaw']-base(plan,ident,link['end'])['yaw'] if time>link['end'] else 0)
    result['relationshipState']={'target':link['target'],'kind':link['kind'],
        'status':'bound' if time<link['end'] else 'released','start':link['start'],'end':link['end']}
    return result


def audit_relationship_frame(plan,time,measured,issues):
    objects={s['id']:s for s in plan['subjects']}
    ownership_state=None
    for link in (plan.get('relationshipPlan') or {}).get('links',[]):
        if not link['start']<=time<link['end']:continue
        a,b=measured.get(link['subject']),measured.get(link['target'])
        def issue(kind,**detail):
            issues.append(dict(kind=kind,objects=[link['subject'],link['target']],time=round(time,6),severity='core',**detail))
        if not a or not b:issue('relationship_evidence_missing');continue
        if link.get('bind'):
            offset=relation_rotate(link['offset'],b['yaw'])
            expected=[x+y for x,y in zip(b['position'],offset)]
            error=_relation_math.dist(a['position'],expected)
            yaw_error=abs((a['yaw']-b['yaw']-link['yawOffset']+180)%360-180)
            child=objects.get(link['subject'],{});parent=objects.get(link['target'],{})
            hand_owned=(link['kind'] in ('attached_to','parented_to','moves_with')
                and child.get('heldBy')==link['target'] and parent.get('kind')=='human'
                and all(abs(v)<1e-8 for v in link['offset']))
            if hand_owned:
                # heldBy is executed by the existing ownership/contact sampler.
                # A default zero attachment offset does not mean feet/root origin.
                if ownership_state is None:
                    if 'sample_actor_objects' in globals():ownership_state=sample_actor_objects(plan,time)
                    else:
                        from .actor_object_motion import sample_actor_objects as ownership_sampler
                        ownership_state=ownership_sampler(plan,time)
                desired=(ownership_state.get('objects') or {}).get(link['subject'])
                owner=(ownership_state.get('actors') or {}).get(link['target'])
                if not desired or not owner or link['target'] not in desired.get('owners',[]):
                    issue('relationship_owner_mismatch');continue
                delta=b['yaw']-owner['yaw']
                relative=relation_rotate([x-y for x,y in zip(desired['position'],owner['position'])],delta)
                expected=[x+y for x,y in zip(b['position'],relative)]
                error=_relation_math.dist(a['position'],expected)
                yaw_error=abs((a['yaw']-desired['yaw']-delta+180)%360-180)

            if error>.03 or yaw_error>2:issue('relationship_pose_mismatch',error=round(error,5),degrees=round(yaw_error,3))
        if link['kind']=='inside':
            local=relation_rotate([x-y for x,y in zip(a['position'],b['position'])],-b['yaw'])
            sa,sb=objects[link['subject']]['size'],objects[link['target']]['size']
            angle=_relation_math.radians(a['yaw']-b['yaw']);c,s=abs(_relation_math.cos(angle)),abs(_relation_math.sin(angle))
            half_x,half_y=(c*sa[0]+s*sa[1])/2,(s*sa[0]+c*sa[1])/2
            if (abs(local[0])+half_x>sb[0]/2+.03 or abs(local[1])+half_y>sb[1]/2+.03
                    or local[2]<-.03 or local[2]+sa[2]>sb[2]+.03):issue('containment_violation')
        if link['kind']=='supported_by':
            if 'bottomZ' not in a or 'topZ' not in b:issue('support_geometry_evidence_missing')
            elif abs(a['bottomZ']-b['topZ'])>.05:issue('support_gap',error=round(abs(a['bottomZ']-b['topZ']),5))
        if link['kind']=='touching':
            if not a.get('bounds') or not b.get('bounds'):issue('contact_geometry_evidence_missing')
            else:
                gaps=[max(a['bounds'][0][i]-b['bounds'][1][i],b['bounds'][0][i]-a['bounds'][1][i],0) for i in range(3)]
                if _relation_math.sqrt(sum(v*v for v in gaps))>.05:issue('required_contact_missing')
