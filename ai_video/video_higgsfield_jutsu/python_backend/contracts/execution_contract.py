"""Python-owned directing evidence shared by every final delivery mode."""
from copy import deepcopy
import hashlib
import itertools
import json
import math

EXECUTION_VERSION = 'executed-previs-v1'


def _vector(value, n):
    return isinstance(value, list) and len(value) == n and all(type(v) in (int,float) and math.isfinite(v) for v in value)


def _camera_close(a,b):
    if not (_vector(a.get('position'),3) and _vector(b.get('position'),3) and
            _vector(a.get('rotation'),3) and _vector(b.get('rotation'),3)):
        return False
    return (max(abs(x-y) for x,y in zip(a['position'],b['position'])) < .002 and
            max(abs((x-y+math.pi)%(2*math.pi)-math.pi) for x,y in zip(a['rotation'],b['rotation'])) < .002 and
            abs(a.get('lens',50)-b.get('lens',50)) < .002)


def build_execution_contract(scene, duration, *, source_sha256=None):
    runtime=((scene or {}).get('serverSceneCorrection') or {}).get('runtime') or {}
    composition=runtime.get('screenComposition') or {}
    rows=[deepcopy(r) for r in composition.get('samples',[]) if isinstance(r,dict) and
          type(r.get('time')) in (int,float) and math.isfinite(r['time']) and 0<=r['time']<duration]
    rows.sort(key=lambda r:r['time'])
    result=dict(version=EXECUTION_VERSION,sourceSha256=source_sha256,sourceDuration=duration,
                status='measured' if rows else 'unavailable',objects=[],camera={'samples':[],'fixed':None},
                relations=[],shots=[],warnings=[],evidence='evaluated_geometry; occlusion_unknown',
                deferredExpressions=deepcopy(runtime.get('deferredExpressions') or []) +
                    deepcopy((((scene or {}).get('serverSceneCorrection') or {}).get('referenceIntegrity') or {}).get('deferredExpressions') or []))
    # Producer-visible objects need not be exposed in a final dramatic reveal.
    # This changes presentation expectations only, never geometry or motion.
    result['presentationVisibility'] = []
    for requirement in ((scene or {}).get('requirementLedger') or {}).get('requirements', []):
        if (requirement.get('sourceVerified') is not True or requirement.get('stage') != 'final'
                or requirement.get('purpose') != 'presentation' or requirement.get('kind') != 'visibility'):
            continue
        indices = requirement.get('beats', [])
        windows = [{'start':s['start'], 'end':s['end']} for s in ((scene or {}).get('sceneDesign') or {}).get('scenes', [])
                   if s.get('sourceBeat') in indices]
        if indices and not windows:
            continue
        result['presentationVisibility'].append({'requirementId':requirement.get('id'),
            'objectIds':deepcopy(requirement.get('subjects', [])), 'value':requirement.get('value'),
            'windows':windows or [{'start':0, 'end':duration}]})
    if not rows:
        if runtime.get('environmentExecution') or (scene.get('sceneDesign') or {}).get('motionGraph'):
            result['status']='invalid'
        result['warnings'].append('No evaluated execution samples; authored design is not substituted.')
        return result
    spatial=runtime.get('spatialValidation')
    environment=runtime.get('environmentExecution')
    result['spatialValidation']=deepcopy(spatial)
    required=(scene or {}).get('requiredExecutionValidation')
    if isinstance(required,dict) and required.get('passed') is False:
        deferred_only = (required.get('blocking') is False and bool(required.get('deferred'))
                         and not required.get('issues') and bool(result['deferredExpressions']))
        unsupported_only = (required.get('blocking') is False and not required.get('issues')
                            and bool(required.get('unsupported'))
                            and (not required.get('deferred') or bool(result['deferredExpressions'])))
        if not deferred_only and not unsupported_only:
            result['status']='invalid'
            result['warnings'].append('Required measured execution conditions were not fulfilled.')
        elif deferred_only:
            result['warnings'].append('Local proxy details are deferred; measured blocking is not proof of completed actions.')
        if unsupported_only:
            result['warnings'].append('Some required actions have no validation selector; user intent is retained and remains unverified.')
            result['unverifiedRequirements'] = deepcopy(required['unsupported'])
    relationship_links=((scene.get('sceneDesign') or {}).get('relationshipPlan') or {}).get('links',[])
    if relationship_links:
        if not spatial or spatial.get('passed') is not True or not spatial.get('relationships'):
            result['status']='invalid'
            result['warnings'].append('Object relationship execution evidence is missing or failed.')
        result['relationshipExecution']=deepcopy((spatial or {}).get('relationships',[]))
        result['relationshipTransitions']=deepcopy((spatial or {}).get('relationshipTransitions',[]))
    if environment:
        result['environmentExecution']=deepcopy(environment)
    if environment or (scene.get('sceneDesign') or {}).get('motionGraph'):
        if not spatial or spatial.get('passed') is not True or not environment or environment.get('evidence')!='final_evaluated_world_geometry':
            result['status']='invalid'
            result['warnings'].append('Core spatial execution was not validated; final delivery is blocked.')
    # Labels/kinds are identifiers only. Never copy authored positions, tracks or focus.
    names={s['id']:s for s in (scene.get('sceneDesign') or {}).get('subjects',[]) if isinstance(s,dict) and s.get('id')}
    objects={}
    for row in rows:
        time=row['time'];camera=row.get('camera') or {}
        if _vector(camera.get('position'),3) and _vector(camera.get('rotation'),3):
            result['camera']['samples'].append(dict(time=time,shot=row.get('shot'),**camera))
        for obj in row.get('subjects',[]):
            if not isinstance(obj,dict) or not isinstance(obj.get('id'),str):continue
            ident=obj['id'];meta=names.get(ident,{})
            target=objects.setdefault(ident,dict(objectId=ident,label=meta.get('label',ident),kind=meta.get('kind','unknown'),samples=[],pathChanges=[],holdIntervals=[]))
            sample={'time':time,'shot':row.get('shot')}
            for key,n in [('center',2),('bbox',4),('worldPosition',3)]:
                if _vector(obj.get(key),n):sample[key]=obj[key]
            for key in ('worldYaw','cameraDepth','inFront','intersectsFrame','rendered'):
                if key in obj:sample[key]=obj[key]
            sample['actions']=[deepcopy(a) for a in row.get('actions',[]) if a.get('subject')==ident]
            target['samples'].append(sample)
    result['objects']=list(objects.values())
    cameras=result['camera']['samples']
    result['camera']['fixed']=all(_camera_close(cameras[0],c) for c in cameras) if cameras else None
    result['camera']['holdIntervals']=[]
    for a,b in zip(cameras,cameras[1:]):
        if _camera_close(a,b):
            holds=result['camera']['holdIntervals']
            if holds and holds[-1]['end']==a['time']:holds[-1]['end']=b['time']
            else:holds.append(dict(start=a['time'],end=b['time']))
    interaction=runtime.get('interactionDiagnostics') or {}
    result['interactionEvidence']={k:deepcopy(interaction[k]) for k in ('ownershipTransitions','actionCoverage') if k in interaction}
    for obj in result['objects']:
        previous=None
        for row in obj['samples']:
            if previous and _vector(previous.get('center'),2) and _vector(row.get('center'),2):
                dx=row['center'][0]-previous['center'][0];dy=row['center'][1]-previous['center'][1]
                if max(abs(dx),abs(dy))>.03:
                    obj['pathChanges'].append(dict(window=[previous['time'],row['time']],
                        direction=('screen_right' if dx>0 else 'screen_left') if abs(dx)>=abs(dy) else ('screen_down' if dy>0 else 'screen_up')))
                elif _vector(previous.get('worldPosition'),3) and _vector(row.get('worldPosition'),3) and max(
                        abs(a-b) for a,b in zip(previous['worldPosition'],row['worldPosition']))<.01:
                    holds=obj['holdIntervals']
                    if holds and holds[-1]['end']==previous['time']:holds[-1]['end']=row['time']
                    else:holds.append(dict(start=previous['time'],end=row['time'],scope='sampled_screen_and_root_hold'))
            previous=row
    for a,b in itertools.combinations(result['objects'],2):
        common={r['time']:r for r in b['samples']};intervals=[];changes=[];previous=None
        for ra in a['samples']:
            rb=common.get(ra['time'])
            if not rb or not all(r.get('inFront') is True and r.get('intersectsFrame') is True and _vector(r.get('center'),2) for r in (ra,rb)):
                previous=None;continue
            delta=ra['center'][0]-rb['center'][0]
            relation='overlapping_x' if abs(delta)<.03 else 'left_of' if delta<0 else 'right_of'
            if previous and previous['relation']==relation:
                intervals[-1]['end']=ra['time']
            else:
                if previous:changes.append(dict(window=[previous['time'],ra['time']],before=previous['relation'],after=relation))
                intervals.append(dict(start=ra['time'],end=ra['time'],relation=relation))
            previous=dict(time=ra['time'],relation=relation)
        if intervals:
            relation=dict(subjects=[a['objectId'],b['objectId']],intervals=intervals,changes=changes)
            for name in ('vertical','depth'):
                spans=[];previous=None
                for ra in a['samples']:
                    rb=common.get(ra['time'])
                    if not rb:continue
                    if name=='vertical' and all(r.get('intersectsFrame') is True and _vector(r.get('center'),2) for r in (ra,rb)):
                        delta=ra['center'][1]-rb['center'][1]
                        state='aligned_y' if abs(delta)<.04 else 'above' if delta<0 else 'below'
                    elif name=='depth' and all(type(r.get('cameraDepth')) in (int,float) and math.isfinite(r['cameraDepth']) for r in (ra,rb)):
                        delta=ra['cameraDepth']-rb['cameraDepth']
                        state='similar_depth' if abs(delta)<.05 else 'in_front_of' if delta<0 else 'behind'
                    else:previous=None;continue
                    if previous==state:spans[-1]['end']=ra['time']
                    else:spans.append(dict(start=ra['time'],end=ra['time'],relation=state))
                    previous=state
                relation[name+'Intervals']=spans
            result['relations'].append(relation)
    for shot, group in itertools.groupby(rows,key=lambda r:r.get('shot')):
        group=list(group);result['shots'].append(dict(index=shot,start=group[0]['time'],lastSample=group[-1]['time']))
    result['warnings'].append('Relations/paths are sampled evidence; change windows are brackets, not invented exact event times.')
    from ai_video.video_higgsfield_jutsu.python_backend.previs.planning.scene_state import build_scene_continuity
    result['continuity']=build_scene_continuity(scene,result)
    return result


def bind_execution_assets(contract, bundle, assets, cast):
    result=deepcopy(contract);facts=(bundle or {}).get('layoutGeometry',[])
    parts=(bundle or {}).get('assetParts') or [dict(sourceIndex=i) for i in range(1,len(assets)+1)]
    for obj in result.get('objects',[]):
        matches=[f for f in facts if f.get('executionObjectId',f.get('sourceObjectId'))==obj['objectId']]
        if not matches:matches=[f for f in facts if f.get('label')==obj['label'] and f.get('kind')==obj['kind']]
        keys={f['key'] for f in matches}
        entities=[e for e in ((bundle or {}).get('mapping') or {}).get('entities',[]) if
                  obj['objectId'] in e.get('sourceObjectIds',[]) or (len(keys)==1 and e.get('layoutEntityKey') in keys)]
        if len(entities)==1:
            indices=entities[0].get('assetIndices',[])
            refs=[]
            for i in indices:
                if type(i) is not int or not 1<=i<=len(parts):continue
                part=parts[i-1];source=part.get('sourceIndex')
                if type(source) is not int or not 1<=source<=len(assets):continue
                refs.append(dict(assetId=assets[source-1]['id'],sourceIndex=source,
                                 **{k:deepcopy(part[k]) for k in ('label','bbox') if k in part}))
            ids=list(dict.fromkeys(r['assetId'] for r in refs))
            # A single asset cannot silently become several executed objects.
            if ids:obj.update(assetIds=ids,assetRefs=refs,mappingEntityId=entities[0]['id'])
        joined=[c for c in cast if obj.get('mappingEntityId') in c.get('aliases',[])]
        if not joined:
            joined=[c for c in cast if any(r['asset_id']==ref['assetId'] and r.get('bbox')==ref.get('bbox')
                for r in c.get('asset_refs',[]) for ref in obj.get('assetRefs',[]))]
        obj['characterIds']=[c['character_id'] for c in joined] if len(joined)==1 else []
    def ref_keys(obj):return {(r['assetId'],tuple(r.get('bbox') or [])) for r in obj.get('assetRefs',[])}
    counts={key:sum(key in ref_keys(o) for o in result['objects']) for o in result['objects'] for key in ref_keys(o)}
    for obj in result['objects']:
        if any(counts[a]>1 for a in ref_keys(obj)):
            obj.pop('assetIds',None);obj.pop('assetRefs',None);obj['characterIds']=[]
            result['warnings'].append('Ambiguous asset binding for '+obj['objectId'])
        if not obj.get('assetIds'):obj['bindingStatus']='unconfirmed'
        else:obj['bindingStatus']='linked'
    return result


def _thin(rows, vector_fields):
    """Deterministic endpoint/error-bound simplification; retain shot/action changes."""
    if len(rows)<=2:return rows
    keep={0,len(rows)-1}
    for i in range(1,len(rows)):
        if any(rows[i].get(k)!=rows[i-1].get(k) for k in ('shot','actions','rendered','intersectsFrame','inFront')):keep.update((i-1,i))
    def split(lo,hi):
        if hi-lo<2:return
        a,b=rows[lo],rows[hi];worst=0;index=None
        for i in range(lo+1,hi):
            u=(rows[i]['time']-a['time'])/max(.000001,b['time']-a['time'])
            error=0
            for field in vector_fields:
                x,y,z=a.get(field),b.get(field),rows[i].get(field)
                if isinstance(x,list) and isinstance(y,list) and isinstance(z,list) and len(x)==len(y)==len(z):
                    error=max(error,max(abs(v-(p+(q-p)*u)) for p,q,v in zip(x,y,z)))
                elif x!=y or z!=x:error=max(error,1)
            if error>worst:worst,index=error,i
        if worst>.01:
            keep.add(index);split(lo,index);split(index,hi)
    anchors=sorted(keep)
    for a,b in zip(anchors,anchors[1:]):split(a,b)
    return [rows[i] for i in sorted(keep)]


def execution_payload(contract, output_duration):
    value=deepcopy(contract);scale=output_duration/value['sourceDuration']
    for obj in value['objects']:
        obj['samples']=_thin(obj['samples'],('center','bbox','worldPosition','worldYaw'))
        for row in obj['samples']:row['time']=round(row['time']*scale,4)
        for change in obj['pathChanges']:change['window']=[round(t*scale,4) for t in change['window']]
        for hold in obj['holdIntervals']:
            for k in ('start','end'):hold[k]=round(hold[k]*scale,4)
    value['camera']['samples']=_thin(value['camera']['samples'],('position','rotation','lens'))
    for row in value['camera']['samples']:row['time']=round(row['time']*scale,4)
    for row in value['camera'].get('holdIntervals',[]):
        for k in ('start','end'):row[k]=round(row[k]*scale,4)
    for rel in value['relations']:
        for field in ('intervals','verticalIntervals','depthIntervals'):
            for row in rel.get(field,[]):
                for k in ('start','end'):row[k]=round(row[k]*scale,4)
        for row in rel['changes']:row['window']=[round(t*scale,4) for t in row['window']]
    for row in value['shots']:
        for k in ('start','lastSample'):row[k]=round(row[k]*scale,4)
    value['outputDuration']=output_duration
    def interaction_times(item):
        if isinstance(item,dict):
            for key,row in item.items():
                if key in ('time','start','end','firstTime','lastTime','firstContactTime','lastContactTime') and type(row) in (int,float):item[key]=round(row*scale,4)
                else:interaction_times(row)
        elif isinstance(item,list):
            for row in item:interaction_times(row)
    interaction_times(value.get('interactionEvidence',{}))
    interaction_times(value.get('deferredExpressions', []))
    interaction_times(value.get('presentationVisibility', []))
    interaction_times(value.get('environmentExecution',{}))
    interaction_times(value.get('spatialValidation',{}))
    interaction_times(value.get('relationshipExecution',[]))
    interaction_times(value.get('relationshipTransitions',[]))
    def rounded(row):
        if isinstance(row,float):return round(row,4)
        if isinstance(row,list):return [rounded(v) for v in row]
        if isinstance(row,dict):return {k:rounded(v) for k,v in row.items()}
        return row
    return rounded(value)


def _pack_execution_rows(rows,fields):
    vectors={k:len(rows[0][k]) for k in fields if rows and isinstance(rows[0].get(k),list)
             and rows[0][k] and all(isinstance(r.get(k),list) and len(r[k])==len(rows[0][k]) and
             all(type(v) in (int,float,bool) for v in r[k]) for r in rows)}
    flat_fields=[]
    for k in fields:flat_fields.extend([f'{k}[{i}]' for i in range(vectors[k])] if k in vectors else [k])
    flat=[]
    for row in rows:
        item={}
        for k in fields:
            if k in vectors:item.update({f'{k}[{i}]':v for i,v in enumerate(row[k])})
            else:item[k]=row.get(k)
        flat.append(item)
    constants={k:flat[0][k] for k in flat_fields if flat and all(r[k]==flat[0][k] for r in flat)}
    dynamic=[k for k in flat_fields if k not in constants]
    matrix=[[r[k] for k in dynamic] for r in flat]
    result=dict(sampleFields=dynamic,sampleConstants=constants,vectorSizes=vectors,samples=matrix)
    if len(matrix)>1 and all(type(v) in (int,float) for row in matrix for v in row):
        scales=[1 if all(type(row[i]) is int for row in matrix) else 10000 for i in range(len(dynamic))]
        integers=[[round(v*scale) for v,scale in zip(row,scales)] for row in matrix]
        result.update(sampleEncoding='delta-integer-v1',sampleOrigin=matrix[0],sampleScales=scales,
            samples=[[b-a for a,b in zip(prior,row)] for prior,row in zip(integers,integers[1:])])
    return result


def execution_prompt(contract, output_duration):
    if not contract or contract.get('status')!='measured':return ''
    value=execution_payload(contract,output_duration)
    environment=value.get('environmentExecution')
    if environment:
        paths={p['id']:p for p in environment.get('paths',[])}
        for env in environment.get('environments',[]):
            # Rendering centerlines are already recorded exactly in surfacePaths.
            if env.get('centerlines')==env.get('surfacePaths'):env.pop('centerlines',None)
            surfaces=[]
            for points in env.get('surfacePaths',[]):
                match=next((p for p in paths.values() if p['environmentId']==env['id'] and (points==p['points'] or points[1:-1]==p['points'])),None)
                if match:
                    surfaces.append({'pathRef':match['id'],**({'startCap':points[0],'endCap':points[-1]} if points!=match['points'] else {})})
                else:surfaces.append({'points':points})
            if surfaces:env['surfacePaths']=surfaces
        # Cumulative arc distances are redundant with the recorded path geometry.
        for path in paths.values():
            path.pop('lengths',None)
            points=path['points']
            if points and all(p[2]==points[0][2] for p in points):
                path['pointFields']=['x','y'];path['z']=points[0][2];path['points']=[p[:2] for p in points]
            points=path.pop('points');origin=points[0]
            integer=[[round(v*10000) for v in p] for p in points]
            path.update(pointOrigin=origin,pointScale=10000,
                pointDeltas=[[b-a for a,b in zip(prior,row)] for prior,row in zip(integer,integer[1:])])
    fields=['time','shot','center','bbox','worldPosition','worldYaw','cameraDepth','intersectsFrame','inFront','rendered','actions']
    value['objectSampleFields']=fields
    for obj in value['objects']:
        if len(obj['pathChanges'])>2:
            directions=list(dict.fromkeys(r['direction'] for r in obj['pathChanges']))
            obj['pathDirections']=directions;obj['pathChangeFields']=['start','end','directionIndex']
            obj['pathChanges']=[[r['window'][0],r['window'][1],directions.index(r['direction'])] for r in obj['pathChanges']]
        states=[];packed=[]
        for row in obj['samples']:
            actions=row.get('actions',[])
            if actions not in states:states.append(actions)
            packed.append([states.index(actions) if k=='actions' else row.get(k) for k in fields])
        obj['actionStates']=states
        obj.update(_pack_execution_rows([dict(zip(fields,row)) for row in packed],fields))
    camera_fields=['time','shot','position','rotation','lens']
    value['camera'].update(_pack_execution_rows(value['camera']['samples'],camera_fields))
    return ('EXECUTED PREVIS — AUTHORITATIVE DIRECTION\n'
            'This Python-extracted evaluated execution overrides authored design, AI summaries and conflicting staging text. '
            'Applies identically to video-reference and text-reference delivery. objectId/assetIds/characterIds identify the SAME entity. '
            'Screen x increases to viewer-right, y down. Preserve hold intervals, relative formations, paths, action timing, camera and transitions. '
            'Sample actions is an index into that object\'s actionStates. worldYaw is degrees; camera rotation radians, lens millimeters. '
            'Object sampleFields override the global columns; sampleConstants apply to every row. Path pointFields/z restore XYZ; '
            'Bracketed field names are exact vector components; vectorSizes reconstructs their arrays. '
            'For delta-integer-v1, start with sampleOrigin then cumulatively add each samples row divided by sampleScales. '
            'Path pointOrigin/pointDeltas follow the same cumulative rule with pointScale; no points are omitted. '
            'When pathChangeFields is present, its rows index pathDirections; all recorded windows are preserved. '
            'surface pathRef reuses that path, with explicit endpoint caps. Arc distances derive from those spatial points. '
            'Only recorded change windows allow corresponding side/order changes; never mirror or reset at a beat boundary. '
            'If camera.fixed=true, or within its holdIntervals, keep the camera pose/lens despite speaker or action changes. '
            'Autonomy: expressions, texture and natural local articulation only; no new cuts, relocation or changed root paths. '
            'Unknown/occluded/unbound observations are unknown, not permission to invent a confirmed connection. '
            'Actions record runtime dispatch; contact success requires separate measured evidence. Times below are output seconds.\n'
            'deferredExpressions are incomplete proxy details, NOT completed actions: implement their original events naturally, '
            'preserving object IDs, targets, timing, relationships, measured root paths and camera. Do not copy a frozen fallback pose. '
            'presentationVisibility explicitly scopes final presentation differences: producer-visible reference objects '
            'may remain concealed during those windows without relocation or deletion of their structural identity. '
            +json.dumps(value,ensure_ascii=False,separators=(',',':')))


def execution_review_times(contract, output_duration):
    if not contract or contract.get('status')!='measured':return []
    scale=output_duration/contract['sourceDuration'];times={0.,max(0,output_duration-1/24)}
    for shot in contract['shots']:
        boundary=shot['start']*scale
        times.update((max(0,boundary-1/12),boundary,min(output_duration-1/24,boundary+1/12)))
    for rel in contract['relations']:
        for change in rel['changes']:times.update(t*scale for t in change['window'])
    for obj in contract['objects']:
        times.update(row['time']*scale for row in _thin(obj['samples'],('center','worldPosition','worldYaw')))
    times.update(row['time']*scale for row in _thin(contract['camera']['samples'],('position','rotation','lens')))
    return sorted(round(t,4) for t in times if 0<=t<output_duration)


def compare_execution_observations(contract, observations, output_duration):
    report={'status':'unassessed','issues':[],'assessed':0,'unknown':0,'missing':[]}
    if not contract or contract.get('status')!='measured':return report
    scale=output_duration/contract['sourceDuration'];expected={o['objectId']:o for o in contract['objects']};at={}
    for row in observations:
        ident=row.get('objectId');t=row.get('time');obj=expected.get(ident)
        if not obj or type(t) not in (float,int) or not math.isfinite(t):continue
        candidates=sorted(obj['samples'],key=lambda s:abs(s['time']*scale-t))
        if not candidates or abs(candidates[0]['time']*scale-t)>.13 or row.get('visible') is not True or not _vector(row.get('center'),2):
            report['unknown']+=1;continue
        sample=candidates[0]
        if sample.get('intersectsFrame') is not True or sample.get('inFront') is not True or not _vector(sample.get('center'),2):
            report['unknown']+=1;continue
        report['assessed']+=1;at.setdefault(t,{})[ident]=(sample,row)
        if max(abs(a-b) for a,b in zip(sample['center'],row['center']))>.18:
            report['issues'].append(dict(code='screen_position_mismatch',objectId=ident,time=t,expected=sample['center'],observed=row['center']))
    for t,rows in at.items():
        for a,b in itertools.combinations(sorted(rows),2):
            ae,ao=rows[a];be,bo=rows[b];before=ae['center'][0]-be['center'][0];after=ao['center'][0]-bo['center'][0]
            if abs(before)>.05 and abs(after)>.05 and before*after<0:
                report['issues'].append(dict(code='relative_order_mismatch',subjects=[a,b],time=t,expected='left_of' if before<0 else 'right_of',observed='left_of' if after<0 else 'right_of'))
            before=ae['center'][1]-be['center'][1];after=ao['center'][1]-bo['center'][1]
            if abs(before)>.05 and abs(after)>.05 and before*after<0:
                report['issues'].append(dict(code='vertical_order_mismatch',subjects=[a,b],time=t))
    for ident in expected:
        sequence=[(t,rows[ident]) for t,rows in sorted(at.items()) if ident in rows]
        for (ta,(ae,ao)),(tb,(be,bo)) in zip(sequence,sequence[1:]):
            desired=[b-a for a,b in zip(ae['center'],be['center'])]
            actual=[b-a for a,b in zip(ao['center'],bo['center'])]
            if any(abs(a)>.05 and abs(b)>.05 and a*b<0 for a,b in zip(desired,actual)):
                report['issues'].append(dict(code='path_direction_mismatch',objectId=ident,time=tb,window=[ta,tb]))
            elif max(abs(v) for v in desired)<.02 and max(abs(v) for v in actual)>.12:
                report['issues'].append(dict(code='unexpected_relocation',objectId=ident,time=tb,window=[ta,tb]))
    for t in execution_review_times(contract,output_duration):
        for ident,obj in expected.items():
            if any(r.get('value') == 'hidden' and ident in r.get('objectIds', []) and
                   any(w['start']*scale <= t < w['end']*scale for w in r.get('windows', []))
                   for r in contract.get('presentationVisibility', [])):
                continue
            candidate=min(obj['samples'],key=lambda s:abs(s['time']*scale-t))
            if abs(candidate['time']*scale-t)<=.13 and candidate.get('intersectsFrame') is True:
                if not any(ident in rows and abs(time-t)<=1/24+.001 for time,rows in at.items()):
                    report['missing'].append(dict(objectId=ident,time=t))
    report['status']='issues_found' if report['issues'] else 'passed_at_assessed_samples' if report['assessed'] else 'unassessed'
    if report['status']=='passed_at_assessed_samples' and report['missing']:report['status']='incomplete'
    return report
