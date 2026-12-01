"""One bounded batch for unresolved relation data; no scene replanning."""
from ai_video.video_higgsfield_jutsu.python_backend.previs.planning.scene_adapter_recovery import select_repair_model
from copy import deepcopy
import json
from ai_video.video_higgsfield_jutsu.python_backend.previs.planning.scene_response_adapter import extract_scene_object
from ai_video.video_higgsfield_jutsu.python_backend.previs.planning.scene_direction import DIRECTION_SCHEMA
from ai_video.video_higgsfield_jutsu.python_backend.contracts.contract_validation import contract_issues
from ai_video.video_higgsfield_jutsu.python_backend.previs.planning.scene_adapter_recovery import claim_supplement


async def repair_relationships(request,job,design,relations,issues,emit):
    audit=job.setdefault('relationshipRepair',{'used':0,'limit':1,'attempts':[]})
    if audit['used']>=1:raise ValueError('관계 묶음 수정 1회 후에도 충돌이 남았습니다.')
    affected={v for i in issues for v in i.get('objects',[])}
    indices={v for i in issues for v in i.get('relationIndices',[])}
    indices.update(i['relationIndex'] for i in issues if 'relationIndex' in i)
    if not indices:
        indices={n for n,r in enumerate(relations) if r.get('subject') in affected}
    indices={n for n in indices if type(n) is int and 0<=n<len(relations)}
    instruction=('Resolve ALL supplied relation conflicts together. Return only listed indices; valueJson is a complete '
        'replacement relation JSON or null to remove a contradicted/redundant relation. Preserve subject and target IDs. '
        'Use user intent and source evidence. Do not invent geometry, people, anchors or offsets; preserve unrelated fields. '
        'inside already binds motion; supported_by means the target outer TOP surface. Empty patches if uncertain.')
    schema={'type':'object','properties':{'patches':{'type':'array','maxItems':12,'items':{'type':'object',
        'properties':{'index':{'type':'integer','enum':sorted(indices)},'valueJson':{'type':'string','maxLength':1600}},
        'required':['index','valueJson'],'additionalProperties':False}}},'required':['patches'],'additionalProperties':False}
    payload={'request':job.get('request',''),'issues':issues,
        'relations':[dict(index=n,value=relations[n]) for n in sorted(indices)],
        'objects':[{k:s.get(k) for k in ('id','label','kind','size','position','yaw')} for s in design['subjects']
                   if s['id'] in affected or any(s['id'] in (relations[n]['subject'],relations[n]['target']) for n in indices)],
        'duration':job.get('duration'),'relationSchema':DIRECTION_SCHEMA['properties']['relations']['items']}
    text=json.dumps(payload,ensure_ascii=False,separators=(',',':'))
    size=len(text)+len(instruction)+len(json.dumps(schema))
    attempt=dict(issues=deepcopy(issues),before=deepcopy(relations),inputChars=size,status='prepared')
    audit['attempts'].append(attempt)
    if not indices or len(indices)>12 or size>7000:
        attempt['status']='skipped_input_limit';emit('checkpoint',None)
        raise ValueError('관계 부분 수정 입력 한도 초과 · 전체 재설계 생략')
    claim_supplement(job, 'relationship_patch')
    audit['used']+=1;emit('checkpoint',None)
    emit('log',f'[previs-relationship-patch] 오류 {len(issues)}건 묶음 수정 1/1 · 입력 {size}/7000자')
    try:
        response=await request('responses',dict(model=select_repair_model(job)[0],instructions=instruction,input=text,
            max_output_tokens=1200,text={'format':{'type':'json_schema','name':'previs_relationship_patch','strict':True,'schema':schema}}),
            stage_label='프리비즈 관계 묶음 부분 수정')
        patches=extract_scene_object(response).get('patches',[]);changes={}
        for p in patches:
            n=p.get('index')
            if type(n) is not int or n not in indices or n in changes:raise ValueError('허용되지 않거나 중복된 관계 수정')
            value=json.loads(p['valueJson'])
            if value is not None:
                if contract_issues(value,DIRECTION_SCHEMA['properties']['relations']['items']):raise ValueError('관계 수정 형식 오류')
                if any(value.get(k)!=relations[n].get(k) for k in ('subject','target')):raise ValueError('관계 수정 객체 ID 변경 금지')
            changes[n]=value
        if not changes or all(v==relations[n] for n,v in changes.items()):raise ValueError('관계 수정에 유효한 변경이 없습니다.')
        result=[deepcopy(changes.get(n,r)) for n,r in enumerate(relations) if n not in changes or changes[n] is not None]
        attempt.update(status='applied',after=deepcopy(result),patches=deepcopy(patches));emit('checkpoint',None)
        return result
    except Exception as error:
        attempt.update(status='failed',error=str(error));emit('checkpoint',None);raise
