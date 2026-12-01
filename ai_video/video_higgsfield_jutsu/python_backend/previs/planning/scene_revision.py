"""Explicit revision provenance and structural changes; no semantic success claims."""
from uuid import UUID
from copy import deepcopy
import math
import re


def reuse_subject_geometry(subjects, baseline, camera, *, locations=None):
    """Reuse valid fields, never stale constraints or unverified transforms."""
    result=deepcopy(subjects);old={r['id']:r for r in (baseline or {}).get('subjects',[])}
    audit={'version':1,'reused':[],'rejected':[],'aiCalls':0,'executionConfirmed':False}
    finite=lambda v:type(v) in (int,float) and math.isfinite(v)
    for row in result:
        # Invalid authored defaults cannot become a second route for stale data.
        for field,default in (('size',[1,1,1]),('position',[0,0,0]),('yaw',0)):
            value=row.get(field)
            valid=(finite(value) and -720<=value<=720) if field=='yaw' else (isinstance(value,list) and len(value)==3 and all(finite(v) for v in value))
            if valid and field=='size':valid=all(.005<=v<=20 for v in value) and (row['kind']!='human' or max(value)/min(value)<=1.5)
            if valid and field=='position':valid=all(-50<=v<=50 for v in value) and value[2]>=0
            if not valid:
                row[field]=deepcopy(default)
                audit['rejected'].append({'objectId':row['id'],'field':field,'reason':'invalid_authored_geometry'})
        previous=old.get(row['id'],{})
        for field in ('size','position','yaw'):
            if field not in previous:continue
            value=previous[field]
            valid=(finite(value) and -720<=value<=720) if field=='yaw' else (
                isinstance(value,list) and len(value)==3 and all(finite(v) for v in value))
            if valid and field=='size':
                valid=all(.005<=v<=20 for v in value)
                if row['kind']=='human':valid=valid and max(value)/min(value)<=1.5
            if valid and field=='position':valid=all(-50<=v<=50 for v in value) and value[2]>=0
            if valid:
                row[field]=deepcopy(value);audit['reused'].append({'objectId':row['id'],'field':field})
            else:audit['rejected'].append({'objectId':row['id'],'field':field,'reason':'invalid_saved_geometry'})
    angle=math.radians(camera.get('azimuth',0));left_axis=[math.cos(angle),-math.sin(angle)]
    actors=[r for r in result if r['kind']!='prop']
    if len(actors)>1:
        center=sum(sum(r['position'][i]*left_axis[i] for i in (0,1)) for r in actors)/len(actors)
        proposed={r['id']:r for r in subjects}
        for row in actors:
            location=(locations or {}).get(row['id'],'')
            side=1 if re.search(r'왼쪽|\bleft\b',location,re.I) else -1 if re.search(r'오른쪽|\bright\b',location,re.I) else 0
            offset=sum(row['position'][i]*left_axis[i] for i in (0,1))-center
            if side and side*offset<=.01:
                row['position']=deepcopy(proposed[row['id']]['position'])
                audit['reused']=[r for r in audit['reused'] if not (r['objectId']==row['id'] and r['field']=='position')]
                audit['rejected'].append({'objectId':row['id'],'field':'position','reason':'conflicts_with_initial_screen_side'})
    return result,audit


def camera_edit_fields(text):
    """Only unambiguous camera-only changes qualify for zero-model edits."""
    from ai_video.video_higgsfield_jutsu.python_backend.scenario.production_plan import semantic_camera
    source=str(text or '')
    if not re.search(r'카메라|촬영|구도|샷|전신|상반신|클로즈업|camera|framing|shot',source,re.I):return None
    if re.search(r'자리|위치|대사|자료|펜|의상|앉|걷|달리|인사|손짓|노래|춤|교체|제거|삭제|추가',source,re.I):return None
    value=semantic_camera({'framing':source,'movement':source,'direction':source,'transition':source})
    changes={}
    if re.search(r'wide|와이드|넓|full|풀샷|전신|medium|미디엄|상반신|바스트|close|클로즈|얼굴',source,re.I):changes['framing']=value['framing']
    if re.search(r'고정|정지|locked|오빗|반원|궤도|orbit|후퇴|뒤로|pull|전진|접근|줌인|push|track|추적|트래킹|pan|패닝',source,re.I):changes['movement']=value['movement']
    if re.search(r'정면|측면|후면|뒤에서|옆에서|front|side|rear',source,re.I):
        changes.update(azimuth=value['azimuth'],end_azimuth=value['end_azimuth'],directionEvidence=source)
    if re.search(r'컷|연속|continuous|\bcut\b',source,re.I):changes['transition']=value['transition']
    lens=re.search(r'([0-9]+(?:\.[0-9]+)?)\s*(?:mm|㎜)',source,re.I)
    if lens:
        if not 8<=float(lens[1])<=250:return None
        changes['lens']=float(lens[1])
    # Leave unnamed/numeric radius, elevation and timing changes for a semantic patch.
    if re.search(r'[0-9]|초|높이|거리|반경|각도',re.sub(r'[0-9]+(?:\.[0-9]+)?\s*(?:mm|㎜)','',source,flags=re.I)):return None
    return changes or None


def scoped_revision_context(baseline, request):
    """Select a dependency closure; unknown scope conservatively retains context."""
    value=deepcopy(baseline or {});subjects=value.get('subjects') or []
    def named(row):
        for token in (row.get('id'),row.get('label')):
            if not token:continue
            pattern=r'(?<![A-Za-z0-9_])'+re.escape(token)+r'(?![A-Za-z0-9_])' if token.isascii() else re.escape(token)
            if re.search(pattern,str(request or ''),re.I):return True
        return False
    selected={r['id'] for r in subjects if named(r)}
    camera_only=bool(camera_edit_fields(request))
    camera_requested=bool(re.search(r'카메라|촬영|구도|샷|camera|framing|shot',str(request or ''),re.I))
    geometry_requested=bool(re.search(r'위치|배치|이동|크기|키를|높이|좌표|방향|거리|돌아|회전|size|position|scale|rotate',str(request or ''),re.I))
    channel=('gesture' if re.search(r'손짓|팔|박수|손을|gesture|wave|clap',str(request or ''),re.I) else
             'vocal' if re.search(r'대사|말|목소리|노래|speak|sing|voice',str(request or ''),re.I) else None)
    audit={'scoped':bool(selected or camera_only),'selectedBeats':[],'objectIds':[],'targetObjectIds':sorted(selected),
           'cameraEditable':camera_requested or camera_only,'geometryEditable':geometry_requested,'actionChannel':channel,'aiCalls':0}
    if not value.get('beats'):
        audit['scoped']=False
    if not audit['scoped']:return value,audit
    beats=value.get('beats') or []
    chosen=set(range(len(beats))) if camera_only else set()
    # Each relevant camera/action and physical dependency must remain available.
    changed=True
    while changed:
        before=(set(selected),set(chosen))
        for i,beat in enumerate(beats):
            refs={a.get(k) for a in beat.get('actions',[]) for k in ('subject','target','recipient')}
            refs.update((beat.get('camera') or {}).get('focus') or [])
            if i in chosen or refs & selected:
                chosen.add(i);selected.update(refs-{None,'camera'})
        for row in subjects:
            if row.get('heldBy') in selected or row['id'] in selected:
                selected.add(row['id'])
                if row.get('heldBy'):selected.add(row['heldBy'])
        for relation in value.get('relations') or []:
            if relation.get('subject') in selected or relation.get('target') in selected:
                selected.update(r for r in (relation.get('subject'),relation.get('target')) if r)
        changed=before!=(selected,chosen)
    if camera_only and not selected:selected={r['id'] for r in subjects}
    value['subjects']=[r for r in subjects if r['id'] in selected]
    value['beats']=[{**deepcopy(beat),'card':i} for i,beat in enumerate(beats) if i in chosen]
    value['relations']=[r for r in value.get('relations') or [] if r.get('subject') in selected and r.get('target') in selected]
    value['requirements']=[r for r in value.get('requirements') or [] if not camera_only or r.get('kind')!='camera']
    audit.update(selectedBeats=sorted(chosen),objectIds=sorted(selected))
    return value,audit


def merge_scoped_revision(baseline, patch, scope):
    """Merge only the returned object/beat changes, preserving omitted state."""
    if not scope.get('scoped'):return patch
    result=deepcopy(baseline);objects={r['id']:r for r in result['subjects']}
    for row in patch.get('subjects') or []:
        if row.get('id') not in scope['objectIds']:raise ValueError('수정 범위 밖 객체 변경: '+str(row.get('id')))
        if scope.get('geometryEditable') and row['id'] in scope['targetObjectIds']:
            objects[row['id']].update(deepcopy(row))
    for beat in patch.get('beats') or []:
        index=beat.get('card')
        if index not in scope['selectedBeats']:raise ValueError('수정 범위 밖 카메라·행동 구간입니다.')
        original=result['beats'][index]
        if scope.get('cameraEditable'):original['camera']=deepcopy(beat['camera'])
        if scope['targetObjectIds']:
            from ai_video.video_higgsfield_jutsu.python_backend.contracts.scene_contract import action_channel
            target=set(scope['targetObjectIds']);channel=scope.get('actionChannel')
            editable=lambda action:action.get('subject') in target and (not channel or action_channel(action.get('action'))==channel)
            replacement=[deepcopy(a) for a in beat.get('actions',[]) if editable(a)]
            if replacement:original['actions']=[a for a in original.get('actions',[]) if not editable(a)]+replacement
            original['intent']=beat.get('intent',original.get('intent'))
    additions=patch.get('relations') or []
    pairs={(r.get('subject'),r.get('target')) for r in additions}
    result['relations']=[r for r in result.get('relations') or [] if (r.get('subject'),r.get('target')) not in pairs]+deepcopy(additions)
    supplied={r.get('id') for r in patch.get('requirements') or []}
    result['requirements']=[r for r in result.get('requirements') or [] if r.get('id') not in supplied]+deepcopy(patch.get('requirements') or [])
    return result


def revision_history(history, request):
    """Keep prior user edits only when the current edit explicitly depends on them."""
    if not re.search(r'되돌|취소|이전|전처럼|원래|undo|previous|revert',str(request or ''),re.I):return []
    return [deepcopy(item) for item in history if item.get('role')=='user' and item.get('content','').strip()!=str(request or '').strip()][-2:]


def resolve_revision_baseline(service, source_job_id, session_id=None):
    try:
        source_job_id=str(UUID(source_job_id))
    except (ValueError,TypeError,AttributeError):
        raise ValueError('수정할 sourceJobId 형식이 올바르지 않습니다.') from None
    row=service.store.get(source_job_id)
    if row is not None:
        if row['state']!='completed':
            raise ValueError('완료된 프리비즈만 수정할 수 있습니다.')
        data=row['data']; version=data.get('version'); saved_session=row.get('session') or data.get('sessionId')
    else:
        data=service.archive.scene_reference(source_job_id)
        version=data.get('sceneVersion'); saved_session=data.get('sessionId')
    if not data.get('sceneDesign'):
        raise ValueError('수정 기준 프리비즈의 장면 정보가 없거나 만료됐습니다. 프리비즈를 다시 선택하세요.')
    if session_id and saved_session and session_id!=saved_session:
        raise ValueError('수정 대상 프리비즈와 sessionId가 일치하지 않습니다.')
    return {**{key:data.get(key) for key in ('scenePrompt','sceneDesign','sceneDirection','sceneState','scenarioTitles',
             'scenarioProduction','semanticConversion','remoteProjects','duration','aspect','plan','workSettings')},
            'id':source_job_id,'sceneId':data.get('sceneId') or source_job_id,
            'version':version,'sessionId':saved_session}


def revision_diagnostics(baseline, execution, request):
    before=baseline.get('sceneDesign') or {}
    a={s['id']:s for s in before.get('subjects',[])}
    b={s['id']:s for s in execution.get('subjects',[])}
    changed=sorted(key for key in a.keys() & b.keys() if a[key]!=b[key])
    removed=sorted(a.keys()-b.keys()); added=sorted(b.keys()-a.keys())
    actions=before.get('tracks')!=execution.get('tracks')
    cameras=before.get('scenes')!=execution.get('scenes')
    return {'sourceJobId':baseline.get('id'),'baseVersion':baseline.get('version'),
            'request':request,'changedObjectIds':changed,'removedObjectIds':removed,'addedObjectIds':added,
            'actionsChanged':actions,'shotsChanged':cameras,
            'status':'structural_changes_detected' if changed or removed or added or actions or cameras else 'no_structural_change',
            'semanticStatus':'not_verified'}
