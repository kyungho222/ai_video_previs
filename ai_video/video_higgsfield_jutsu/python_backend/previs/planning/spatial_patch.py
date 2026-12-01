"""One bounded data patch request; never re-send the full director prompt/schema."""
from ai_video.video_higgsfield_jutsu.python_backend.previs.planning.scene_adapter_recovery import select_repair_model
from copy import deepcopy
import json
from ai_video.video_higgsfield_jutsu.python_backend.previs.planning.scene_response_adapter import extract_scene_object
from ai_video.video_higgsfield_jutsu.python_backend.previs.planning.scene_adapter_completion import apply_field_patches
from ai_video.video_higgsfield_jutsu.python_backend.contracts.scene_contract import validate_scene
from ai_video.video_higgsfield_jutsu.python_backend.previs.planning.scene_adapter_recovery import claim_supplement, supplement_budget

MAX_INPUT_CHARS=7000
INSTRUCTIONS=('Repair ALL listed core spatial issues together. Return patches only for supplied current paths. '
              'valueJson is JSON data, never code. Preserve IDs, appearance, unrelated geometry/actions and camera constraints. '
              'Do not repeat the design or change fields not listed. Empty patches means no justified correction.')


async def repair_spatial_design(request,job,design,issues,emit):
    supplement_budget(job)
    baseline=deepcopy(design);affected={i for issue in issues for i in issue.get('objects',[])}
    camera_requirements={r['id'] for r in (job.get('sceneDirection') or {}).get('requirements',[]) if r.get('kind')=='camera' and r.get('id')}
    camera_only=bool(issues) and all('camera' in (str(issue.get('kind',''))+' '+str(issue.get('path',''))).lower()
        or issue.get('requirementId') in camera_requirements for issue in issues)
    if not affected:affected={s['id'] for s in baseline.get('subjects',[])}
    targets=[]
    def add(path,value):targets.append({'path':path,'value':value})
    spatial=baseline.get('spatialPlan') or {};paths=spatial.get('paths',[]);envs=spatial.get('environments',[])
    related_paths={m['pathId'] for m in spatial.get('motions',[]) if m['objectId'] in affected}
    related_envs={p['environmentId'] for p in paths if p['id'] in related_paths}
    for i,m in enumerate(spatial.get('motions',[])):
        if m['objectId'] in affected:add(f'spatialPlan.motions[{i}].keys',m['keys'])
    for i,e in enumerate(envs):
        if e['id'] in related_envs or e['objectId'] in affected:add(f'spatialPlan.environments[{i}].surfaceZ',e['surfaceZ'])
    for i,p in enumerate(paths):
        if p['id'] in related_paths and len(p['points'])<=12:add(f'spatialPlan.paths[{i}].points',p['points'])
    if not spatial:
        for i,t in enumerate(baseline.get('tracks',[])):
            if t['subject'] in affected:add(f'tracks[{i}].position',t['position'])
    for i,s in enumerate(baseline.get('subjects',[])):
        if s['id'] in affected:
            for key in ('position','size','yaw'):add(f'subjects[{i}].{key}',s[key])
    if any('camera' in i.get('kind','') for i in issues):
        for i,s in enumerate(baseline.get('scenes',[])):add(f'scenes[{i}].camera',s['camera'])
    if camera_only:
        # A camera fault is never permission to move a person or prop.
        targets=[row for row in targets if row['path'].startswith('scenes[')]
        selected={issue.get('shot') for issue in issues if type(issue.get('shot')) is int}
        for requirement in (job.get('sceneDirection') or {}).get('requirements',[]):
            if any(issue.get('requirementId')==requirement.get('id') for issue in issues):selected.update(requirement.get('beats') or [])
        if not targets:
            for i,shot in enumerate(baseline.get('scenes',[])):add(f'scenes[{i}].camera',shot['camera'])
        if selected:targets=[row for row in targets if int(row['path'].split('[')[1].split(']')[0]) in selected]
    allowed={row['path'] for row in targets}
    schema={'type':'object','properties':{'patches':{'type':'array','maxItems':24,'items':{'type':'object','properties':{
        'path':{'type':'string','enum':sorted(allowed)},'valueJson':{'type':'string','maxLength':3000}},
        'required':['path','valueJson'],'additionalProperties':False}}},'required':['patches'],'additionalProperties':False}
    payload={'issues':issues,'current':targets,'objects':[{k:s[k] for k in ('id','kind','size','position','yaw')} for s in baseline.get('subjects',[]) if not affected or s['id'] in affected],
             'contactEvents':(baseline.get('motionGraph') or {}).get('contactEvents',[]),
             'sceneWindows':[{k:s[k] for k in ('start','end','description')} for s in baseline.get('scenes',[])],
             'rule':'Every unlisted field remains identical. No full design response.'}
    text=json.dumps(payload,ensure_ascii=False,separators=(',',':'));size=len(text)+len(INSTRUCTIONS)+len(json.dumps(schema,separators=(',',':')))
    audit={'inputChars':size,'limitChars':MAX_INPUT_CHARS,'targetPaths':sorted(allowed),'status':'prepared','applied':[]}
    job['spatialPatchAudit']=audit
    if job.get('spatialRepairAttempts'):job['spatialRepairAttempts'][-1]['patch']=audit
    if not allowed or len(targets)>24 or size>MAX_INPUT_CHARS:
        audit['status']='skipped_input_limit';emit('checkpoint',None)
        raise ValueError('공간 부분 수정 입력 한도 초과: 전체 설계를 다시 보내지 않았습니다.')
    claim_supplement(job, 'spatial_patch')
    audit['status']='requested'
    emit('checkpoint',None)
    emit('log',f'[previs-spatial-patch] 부분 수정 입력 {size}/{MAX_INPUT_CHARS}자 · {len(targets)}개 필드 · 전체 설계 지시문 재전송 없음')
    response=await request('responses',{'model':select_repair_model(job)[0],'max_output_tokens':1600,'instructions':INSTRUCTIONS,
        'input':text,'text':{'format':{'type':'json_schema','name':'previs_spatial_patch','strict':True,'schema':schema}}},stage_label='프리비즈 공간 부분 수정')
    value=extract_scene_object(response);patches={}
    for patch in value.get('patches',[]):
        if patch.get('path') not in allowed or patch['path'] in patches:raise ValueError('공간 부분 수정 경로가 허용되지 않거나 중복됐습니다.')
        patches[patch['path']]=json.loads(patch['valueJson'])
    before={r['path']:r['value'] for r in targets}
    for path,value in patches.items():
        if not path.endswith('.camera'):continue
        previous=before[path]
        if not isinstance(value,dict) or set(value.get('focus') or [])!=set(previous['focus']):
            raise ValueError('카메라 복구는 필수 촬영 대상을 삭제·교체할 수 없습니다.')
        value['focus']=deepcopy(previous['focus'])
        for field in ('lensRequired','minimumOccupancyRequired','numericConstraintEvidence','vehicleRelativeFront'):
            if field in previous and value.get(field,previous[field])!=previous[field]:
                raise ValueError('카메라 복구가 사용자 필수 촬영 조건을 변경하려 했습니다: '+field)
            if field in previous:value[field]=deepcopy(previous[field])
        if previous.get('lensRequired') and value.get('lens',previous.get('lens'))!=previous.get('lens'):
            raise ValueError('카메라 복구가 사용자 지정 렌즈를 변경하려 했습니다.')
    patches={k:v for k,v in patches.items() if v!=before[k]}
    if not patches:audit['status']='no_effect';emit('checkpoint',None);raise ValueError('공간 부분 수정에서 변경된 값이 없습니다. 추가 재요청하지 않았습니다.')
    result=apply_field_patches(baseline,patches);result.pop('motionGraph',None)
    for subject in result['subjects']:
        for field in ('vehiclePath','roadSupport','travelFacing','roadPath','roadPaths','roadWidth'):subject.pop(field,None)
    result=validate_scene(result,job['duration'])
    audit.update(status='applied',applied=list(patches));emit('checkpoint',None)
    return result
