"""Compile object relations independently of object category and spatialPlan."""
from copy import deepcopy
import math
from ai_video.video_higgsfield_jutsu.python_backend.previs.resources.relationship_motion import relation_rotate

BINDING_KINDS=frozenset({'inside','parented_to','attached_to','moves_with','supported_by'})
RELATION_KINDS=BINDING_KINDS|{'touching'}


def compile_relationship_plan(design,relations,*,limits=None):
    from ai_video.video_higgsfield_jutsu.python_backend.previs.resources.scene_motion import sample_track
    from ai_video.video_higgsfield_jutsu.python_backend.previs.planning.scene_state import support_top
    value=deepcopy(design);value.pop('relationshipPlan',None)
    objects={s['id']:s for s in value['subjects']}
    duration=max((s['end'] for s in value['scenes']),default=0)
    links=[];issues=[];changes=[];limits=limits or {}
    for index,row in enumerate(relations):
        if row.get('kind') not in RELATION_KINDS:continue
        a,b=row.get('subject'),row.get('target');kind=row['kind']
        def fail(reason):issues.append(dict(kind=reason,objects=[a,b],severity='core',relationIndex=index))
        if a not in objects or b not in objects or a==b:fail('invalid_relationship_reference');continue
        start=row.get('start');end=row.get('end')
        start=0. if start is None else start;end=duration if end is None else end
        if (type(start) not in (float,int) or type(end) not in (float,int)
                or not math.isfinite(start) or not math.isfinite(end) or not 0<=start<end<=duration or end-start<1/24):
            fail('invalid_relationship_interval');continue
        # An initial spatial support is not an indefinite moving-parent binding.
        if row.get('scope')=='initial' and row.get('end') is None:continue
        value['relationshipPlan']=dict(version=1,links=links,issues=[])
        child,parent=sample_track(value,a,start),sample_track(value,b,start)
        offset=row.get('offset')
        explicit_offset=offset is not None
        if offset is None:
            offset=relation_rotate([x-y for x,y in zip(child['position'],parent['position'])],-parent['yaw'])
            if kind=='supported_by':offset[2]=support_top(objects[b])-objects[b]['position'][2]
        if not isinstance(offset,list) or len(offset)!=3 or any(type(v) not in (int,float) or not math.isfinite(v) for v in offset):
            fail('invalid_relationship_offset');continue
        if explicit_offset:
            if row.get('referenceFrame')=='world':offset=relation_rotate(offset,-parent['yaw'])
            elif row.get('referenceFrame')!='object':fail('relationship_offset_reference_unresolved');continue
        authored_offset=offset[:] if explicit_offset else None
        # Explicit model coordinates are not proof of containment. Reconcile them
        # with the semantic relation under the same correction budget as inferred offsets.
        if kind=='inside':
            sa,sb=objects[a]['size'],objects[b]['size']
            yaw=math.radians(child['yaw']-parent['yaw']);c,s=abs(math.cos(yaw)),abs(math.sin(yaw))
            extents=[(c*sa[0]+s*sa[1])/2,(s*sa[0]+c*sa[1])/2,sa[2]]
            margins=[sb[0]/2-extents[0],sb[1]/2-extents[1],sb[2]-extents[2]]
            if any(v<0 for v in margins):fail('containment_size_incompatible');continue
            before=offset[:]
            offset=[max(-margins[0],min(margins[0],offset[0])),max(-margins[1],min(margins[1],offset[1])),max(0,min(margins[2],offset[2]))]
            delta=math.dist(before,offset);policy=limits.get(a,{})
            if delta>1e-7 and (policy.get('locked') or policy.get('maxTranslation') is not None and delta>policy['maxTranslation']):
                fail('relationship_exceeds_allowed_correction');continue
            if delta>1e-7:changes.append(dict(subject=a,target=b,before=before,after=offset[:],reason='containment_from_existing_bounds'))
        if kind=='supported_by':
            # Feet/base-to-surface is one geometry-owned vertical anchor. A
            # model's zero offset must not undo support correction at runtime.
            expected=support_top(objects[b])-objects[b]['position'][2]
            delta=abs(offset[2]-expected)
            policy=limits.get(a,{})
            if delta>1e-7 and (policy.get('locked') or policy.get('maxTranslation') is not None and delta>policy['maxTranslation']):
                fail('relationship_exceeds_allowed_correction');continue
            if delta>1e-7:
                before=offset[:];offset=[offset[0],offset[1],expected]
                changes.append(dict(subject=a,target=b,before=before,after=offset[:],reason='support_anchor_from_geometry'))
        if start>0 and kind in BINDING_KINDS:
            world_offset=relation_rotate(offset,parent['yaw'])
            attached=[x+y for x,y in zip(parent['position'],world_offset)]
            if math.dist(attached,child['position'])>.03:
                fail('relationship_transition_pose_conflict');continue
        link=dict(id='relation_'+str(index),relationIndex=index,subject=a,target=b,kind=kind,start=start,end=end,
                  offset=offset,yawOffset=child['yaw']-parent['yaw'],bind=kind in BINDING_KINDS,
                  source='authored_relation',evidence=row.get('evidence',''))
        if authored_offset is not None:link['authoredOffset']=authored_offset
        duplicate=next((r for r in links if all(r[k]==link[k] for k in ('subject','target','kind','start','end','offset'))),None)
        if duplicate:continue
        overlapping=[r for r in links if r['bind'] and r['subject']==a
                     and max(r['start'],start)<min(r['end'],end)] if link['bind'] else []
        if overlapping:
            conflict=None
            for previous in overlapping:
                if previous['target']!=b:reason='competing_relationship_parents'
                elif (math.dist(previous.get('authoredOffset',previous['offset']),link.get('authoredOffset',offset))>1e-7
                      or math.dist(previous['offset'],offset)>1e-7 or abs((previous['yawOffset']-link['yawOffset']+180)%360-180)>1e-7):
                    reason='relationship_pose_conflict'
                elif (previous['start'],previous['end'])!=(start,end):reason='relationship_interval_conflict'
                else:continue
                conflict=(previous,reason);break
            if conflict:
                previous,reason=conflict
                fail(reason)
                issues[-1].update(parents=[previous['target'],b],
                    relationIndices=[previous['relationIndex'],index],
                    conflictingRelations=deepcopy([relations[previous['relationIndex']],row]),
                    offsets=[previous.get('authoredOffset',previous['offset'])[:],link.get('authoredOffset',offset)[:]],
                    intervals=[[previous['start'],previous['end']],[start,end]])
                continue
            # Identical parent transform/window needs only one motion binding.
            # Keep each semantic constraint for evaluated geometry validation.
            link['bind']=False
            changes.append(dict(subject=a,target=b,reason='shared_relationship_binding',
                                relationIndex=index,bindingId=overlapping[0]['id']))
        links.append(link);changes.append(dict(subject=a,target=b,reason='relative_binding_from_existing_pose',start=start,end=end))
    # A shared model-default offset is not evidence that distinct children
    # should lose their authored individual locations.
    groups={}
    for link in links:
        if link.get('bind'):groups.setdefault((link['target'],link['start'],link['end']),[]).append(link)
    base=deepcopy(design);base.pop('relationshipPlan',None)
    for group in groups.values():
        distinct={r['subject'] for r in group}
        if len(distinct)<2:continue
        same=[r for r in group if all(abs(r['offset'][i]-group[0]['offset'][i])<1e-8 for i in (0,1))]
        if len(same)!=len(group):continue
        poses={r['subject']:sample_track(base,r['subject'],r['start']) for r in group}
        if all(math.dist(poses[r['subject']]['position'][:2],poses[group[0]['subject']]['position'][:2])<1e-8 for r in group):continue
        for link in group:
            parent=sample_track(base,link['target'],link['start']);child=poses[link['subject']]
            local=relation_rotate([x-y for x,y in zip(child['position'],parent['position'])],-parent['yaw'])
            if link['kind'] in ('inside','supported_by'):
                sa,sb=objects[link['subject']]['size'],objects[link['target']]['size']
                if any(abs(local[i])+sa[i]/2>sb[i]/2+.03 for i in (0,1)):continue
            before=link['offset'][:];link['offset']=[*local[:2],link['offset'][2]]
            if before!=link['offset']:
                changes.append(dict(subject=link['subject'],target=link['target'],before=before,after=link['offset'][:],
                                    reason='shared_parent_preserve_child_pose'))
    # Cycles are only invalid when every edge is active at the same time.
    for time in sorted({r['start'] for r in links}):
        parents={r['subject']:r['target'] for r in links if r['bind'] and r['start']<=time<r['end']}
        for ident in parents:
            seen=set();node=ident
            while node in parents:
                if node in seen:
                    issues.append(dict(kind='relationship_cycle',objects=sorted(seen),severity='core',time=time));break
                seen.add(node);node=parents[node]
    value['relationshipPlan']=dict(version=1,links=links,issues=issues)
    # A moving support is now implemented by the generic relation sampler.
    graph=value.get('motionGraph')
    if graph:
        implemented={(r['subject'],r['target']) for r in links if r['kind']=='supported_by'}
        graph['planningIssues']=[i for i in graph.get('planningIssues',[]) if not (
            i.get('kind')=='moving_support_unresolved' and tuple(i.get('objects',[])) in implemented)]
    return value,dict(changes=changes,issues=issues,aiCalls=0)
