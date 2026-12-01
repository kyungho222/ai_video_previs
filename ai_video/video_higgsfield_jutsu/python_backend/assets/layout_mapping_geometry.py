"""Measured 2D layout geometry, independent of optional original 3D object IDs."""
from collections import Counter
from copy import deepcopy
import math
from ai_video.video_higgsfield_jutsu.python_backend.assets.mapping_identity import repair_identity_links


def _label(value):return ' '.join(str(value or '').casefold().split())


def guide_entity_geometry(entity,sample,report):
    unresolved=any(r.get('entityId')==entity.get('id') and r.get('frameIndex',sample['index'])==sample['index']
                   for r in (report or {}).get('issues',[]))
    return {'spatialStatus':'unresolved_use_source_layout'} if unresolved else {'bbox':deepcopy(sample['bbox'])}


def source_layout_geometry(scene):
    if not isinstance(scene,dict):return []
    subjects=(scene.get('sceneDesign') or {}).get('subjects',[])
    samples=(((scene.get('serverSceneCorrection') or {}).get('runtime') or {}).get('screenComposition') or {}).get('samples',[])
    result=[]
    for subject in subjects:
        if not isinstance(subject,dict) or subject.get('kind') not in ('human','prop','bird','quadruped'):continue
        observations=[]
        for sample in samples:
            time=sample.get('time')
            if type(time) not in (int,float) or not math.isfinite(time):continue
            matches=[row for row in sample.get('subjects',[]) if isinstance(row,dict) and row.get('id')==subject.get('id')]
            if len(matches)!=1:
                observations.append(dict(time=time,visible=None,bbox=None,visibilityState='missing_observation'))
                continue
            row=matches[0];box=row.get('bbox')
            if row.get('rendered') is False:
                observations.append(dict(time=time,visible=False,bbox=[0.,0.,0.,0.],visibilityState='not_rendered'));continue
            # inFront means every projected corner clears the near plane;
            # False is uncertain geometry, not proof that no pixel is visible.
            if row.get('inFront') is False:
                observations.append(dict(time=time,visible=None,bbox=None,visibilityState='projection_unresolved',
                    cameraDepth=row.get('cameraDepth'),rendered=row.get('rendered')));continue
            if (not isinstance(box,list) or len(box)!=4 or
                    any(type(x) not in (float,int) or not math.isfinite(x) for x in box)):
                observations.append(dict(time=time,visible=None,bbox=None,visibilityState='projection_unresolved'));continue
            box=[max(0.,min(1.,x)) for x in box]
            visible=box[0]<box[2] and box[1]<box[3]
            observations.append(dict(time=time,visible=None if visible else False,projectedPresence=visible,
                                     bbox=box if visible else [0.]*4,visibilityEvidence='projection_only',
                                     visibilityState='projected_occlusion_unknown' if visible else 'outside_frame'))
        if observations:
            result.append(dict(key='layout_'+str(len(result)+1),executionObjectId=subject.get('id'),label=subject.get('label',''),kind=subject['kind'],
                               frames=observations,source='evaluated_2d_projection',occlusion='source_image_authoritative'))
    return result


def select_layout_geometry(geometry,frames):
    result=[]
    for entity in geometry or []:
        observations=[]
        for frame in frames:
            time=frame.get('time')
            matching=[r for r in entity.get('frames',[]) if type(time) in (int,float) and
                      abs(r['time']-time)<1/48]
            if len(matching)!=1:break
            observations.append({**deepcopy(matching[0]),'index':frame['index']})
        if observations and len(observations)==len(frames):result.append({**deepcopy(entity),'frames':observations})
    return result


def apply_layout_geometry(value,facts,assets,*,wire=True,reserved_keys=()):
    result=deepcopy(value);report={'status':'unavailable','bindings':[],'adjustments':[],'issues':[],'coordinateComparisons':[],'visibilityObservations':[],
                                  'source':'evaluated_2d_projection','requiresOriginal3dObjects':False}
    if not facts or not isinstance(result,dict) or not isinstance(result.get('entities'),list):return result,report
    result,identity_check=repair_identity_links(result,facts,assets,reserved_keys=reserved_keys)
    report['identityCheck']=identity_check
    report['issues'].extend(deepcopy(identity_check['remainingConflicts']))
    by_key={r['key']:r for r in facts};choices={};foreground=[];identity_evidence={}
    conflicted={i.get('entityId') for i in identity_check['remainingConflicts']}
    for index,entity in enumerate(result['entities']):
        if not isinstance(entity,dict):continue
        indices=entity.get('assetIndices',[])
        registered=[assets[i-1] for i in indices if type(i) is int and 1<=i<=len(assets)]
        if not registered or any(a.get('role') in ('background','environment') for a in registered):continue
        foreground.append(index);key=entity.get('layoutEntityKey')
        if entity.get('id') in conflicted:continue
        allowed_kinds={'human'} if all(a.get('role')=='character' for a in registered) else {'prop','bird','quadruped'}
        compatible=[r for r in facts if r['kind'] in allowed_kinds]
        matched_boxes=[]
        for candidate in compatible:
            comparisons=[]
            for measured in candidate.get('frames',[]):
                old=next((f for f in entity.get('frames',[]) if f.get('index')==measured.get('index')),None)
                box=measured.get('bbox')
                if old and old.get('visible') is True and isinstance(box,list) and len(box)==4:
                    expected=[box[1]*1000,box[0]*1000,box[3]*1000,box[2]*1000] if wire else box
                    received=old.get('bbox')
                    if isinstance(received,list) and len(received)==4:
                        comparisons.append(max(abs(a-b) for a,b in zip(expected,received)) <= (2 if wire else .002))
            if comparisons and all(comparisons):matched_boxes.append(candidate['key'])
        report['coordinateComparisons'].append({'entityId':entity.get('id'),'matchingKeys':matched_boxes,
                                                'identityEstablished':False,'evidence':'bbox_comparison_only'})
        links={a.get('confirmedExecutionObjectId') or a.get('sourceObjectId') for a in registered}
        links.discard(None)
        linked=[r for r in compatible if r.get('executionObjectId') in links]
        if len(links)==1 and len(linked)==1:
            key=linked[0]['key'];identity_evidence[index]='explicit_asset_object_link'
        elif key is None and 'layoutEntityKey' not in entity:
            exact=[r for r in facts if r['kind'] in allowed_kinds and _label(r['label']) and _label(r['label'])==_label(entity.get('label'))]
            if len(exact)==1:key=exact[0]['key']
        if key not in by_key or by_key[key]['kind'] not in allowed_kinds:
            report['issues'].append({'reason':'layout_identity_unresolved','entityId':entity.get('id'),
                                     'assetIndices':indices,'layoutEntityKey':key});continue
        choices[index]=key
    counts=Counter(choices.values())
    for index,key in choices.items():
        entity=result['entities'][index]
        if counts[key]>1:
            report['issues'].append({'reason':'duplicate_layout_entity_key','entityId':entity.get('id'),'key':key});continue
        measured=by_key[key];old=deepcopy(entity.get('frames',[]));observed=[];precision_failure=False
        if not isinstance(old,list):
            report['issues'].append({'reason':'layout_visibility_unresolved','entityId':entity.get('id'),'key':key});continue
        for sample in measured['frames']:
            matches=[r for r in old if isinstance(r,dict) and r.get('index')==sample['index']]
            observed_visible=matches[0].get('visible') if len(matches)==1 else None
            report['visibilityObservations'].append({'entityId':entity.get('id'),'executionObjectId':measured.get('executionObjectId'),
                'frameIndex':sample['index'],'projectionState':sample.get('visibilityState','legacy_projection'),
                'imageVisible':observed_visible,'linkStatus':'linked',
                'state':sample.get('visibilityState','measured_absent') if sample['visible'] is False else
                    'image_observed_absent' if observed_visible is False else 'image_observed_visible' if observed_visible is True else 'unobserved'})
            if sample['visible'] is False:visible=False
            elif len(matches)==1 and type(matches[0].get('visible')) is bool:visible=matches[0]['visible']
            else:
                observed.extend(deepcopy(matches))
                report['issues'].append({'reason':'layout_visibility_unresolved','entityId':entity.get('id'),'key':key,'frameIndex':sample['index']})
                continue
            measured_box=sample.get('bbox')
            if not isinstance(measured_box,list) or len(measured_box)!=4:
                if len(matches)==1:observed.append(deepcopy(matches[0]))
                report['issues'].append({'reason':'projection_unresolved','entityId':entity.get('id'),'key':key,'frameIndex':sample['index']})
                continue
            x1,y1,x2,y2=measured_box;box=[round(y1*1000),round(x1*1000),round(y2*1000),round(x2*1000)]
            if visible and (box[0]>=box[2] or box[1]>=box[3]):precision_failure=True;break
            observed.append(dict(index=sample['index'],visible=visible,bbox=(box if wire else sample['bbox'][:]) if visible else [0]*4))
        if precision_failure:
            report['issues'].append({'reason':'measured_bbox_below_coordinate_precision','entityId':entity.get('id'),'key':key});continue
        selected={r['index'] for r in measured['frames']}
        observed.extend(deepcopy(r) for r in old if not isinstance(r,dict) or r.get('index') not in selected)
        entity['frames']=observed;entity['layoutEntityKey']=key
        report['bindings'].append({'entityId':entity.get('id'),'assetIndices':entity['assetIndices'],'key':key,
                                   'executionObjectId':measured.get('executionObjectId'),
                                   'identityEvidence':identity_evidence.get(index,'model_layout_key' if entity.get('layoutEntityKey') else 'exact_label'),
                                   'method':'explicit_layout_key' if 'layoutEntityKey' in value['entities'][index] else 'unique_exact_layout_label'})
        if old!=observed:report['adjustments'].append({'entityId':entity.get('id'),'before':old,'after':observed,'reason':'measured_layout_geometry_authority'})
    if report['bindings']:
        result['cameraSummary']='Use the exact source layout camera and measured 2D centers, scale and overlap; asset references define appearance only.'
    report['status']='warning' if report['issues'] else 'measured' if foreground else 'unavailable'
    return result,report
