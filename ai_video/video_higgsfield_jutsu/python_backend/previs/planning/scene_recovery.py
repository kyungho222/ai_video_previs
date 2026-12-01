"""Local, audited recovery of imperfect scene data without another model call."""
from copy import deepcopy
import re


def _explicit_subject_size(row, subjects, source):
    """Only direct named metric declarations can outrank a candidate scale."""
    if row.get('kind') not in ('human','person'):return None
    names=[name for name in (row.get('id'),row.get('label')) if isinstance(name,str) and name.strip()
           and sum(name in (s.get('id'),s.get('label')) for s in subjects if isinstance(s,dict))==1]
    number=r'([0-9]+(?:\.[0-9]+)?)'
    unit=r'(cm|센티미터|centimeters?|미터|met(?:er|re)s?|m)(?![A-Za-z])'
    for name in names:
        pattern=re.escape(name)+r"(?:의|은|는|'s| has a)?\s*(?:키|신장|height)\s*(?:는|가|is|of)?\s*[:=]?\s*"+number+r'\s*'+unit
        match=re.search(pattern,str(source or ''),re.I)
        if not match:continue
        height=float(match[1])*(.01 if match[2].lower() in ('cm','센티미터','centimeter','centimeters') else 1)
        if .005*1.94<=height<=20*1.94:return height,match.group()
    return None


def candidate_value_sources(raw, candidate, changes, *, origin='model_candidate'):
    changed={r.get('path'):r for r in changes if r.get('path')}
    numeric=[]
    def add(path):
        row=changed.get(path)
        kind=('user_explicit' if row and row.get('reason') in ('source_explicit_height','source_explicit_lens') else
              'source_derived' if row and row.get('sourceQuote') else
              'python_generated' if row or origin=='python_semantic_compiler' else 'ai_hint')
        numeric.append({'path':path,'origin':kind,'sourceQuote':row.get('sourceQuote') if row else None,
                        'status':'requires_execution_validation'})
    for i,row in enumerate(candidate.get('subjects') or []):
        for field in ('size','position','yaw'):
            if field in row:add(f'subjects[{i}].{field}')
    for i,beat in enumerate(candidate.get('beats') or []):
        for j,row in enumerate(beat.get('actions') or []):
            for field in ('position','yaw'):
                if field in row:add(f'beats[{i}].actions[{j}].{field}')
        for field in ('azimuth','end_azimuth','elevation','lens','minimumOccupancy'):
            if field in (beat.get('camera') or {}):add(f'beats[{i}].camera.{field}')
    return {'version':1,'candidateOrigin':origin,'numeric':numeric,'executionConfirmed':False,
            'policy':'original_user_source > verified_source_values > python_calculation; legacy_numbers_are_hints_not_truth'}
from ai_video.video_higgsfield_jutsu.python_backend.contracts.contract_validation import contract_issues
from ai_video.video_higgsfield_jutsu.python_backend.previs.planning.scene_direction import (
    DIRECTION_SCHEMA,
    direction_candidate,
    compile_direction,
)
from ai_video.video_higgsfield_jutsu.python_backend.contracts.scene_contract import (
    execution_scene,
    SceneValidationError,
)
from ai_video.video_higgsfield_jutsu.python_backend.previs.planning.scene_intent import prepare_authored_direction
from ai_video.video_higgsfield_jutsu.python_backend.previs.planning.common_scene_adapter import (
    CONVENTIONS,
    _named_axes,
)
from ai_video.video_higgsfield_jutsu.python_backend.contracts.canonical_scene import normalize_scene


def complete_execution_fields(raw, *, source, duration, assets=()):
    """Complete only execution presentation fields; missing meanings remain missing."""
    value=deepcopy(raw)
    audit={'changes':[],'unresolved':[],'deferredExpressions':[],'aiCalls':0,'executionConfirmed':False}
    if not isinstance(value,dict):return value,audit
    def put(row,key,default,path,reason='python_execution_default'):
        if key not in row:
            row[key]=deepcopy(default)
            audit['changes'].append({'path':path+'.'+key,'after':deepcopy(default),'reason':reason})
    def rows(v):return v if isinstance(v,list) else []
    # Asset reuse is exact ID only. Similar names never establish identity.
    asset_map={r.get('objectId') or r.get('id'):r for r in rows(assets) if isinstance(r,dict)}
    subjects=rows(value.get('subjects'))
    existing={row.get('id') for row in subjects if isinstance(row,dict)}
    references=[]
    for beat in rows(value.get('beats')):
        for action in rows(beat.get('actions')) if isinstance(beat,dict) else []:
            if isinstance(action,dict):references.extend(action.get(key) for key in ('subject','target','recipient'))
    for relation in rows(value.get('relations')):
        if isinstance(relation,dict):references.extend(relation.get(key) for key in ('subject','target'))
    for ident in dict.fromkeys(ref for ref in references if isinstance(ref,str)):
        asset=asset_map.get(ident)
        if ident in existing or not asset or asset.get('kind') not in ('human','person','prop','object','quadruped','bird'):continue
        if len(subjects)>=24:
            audit['unresolved'].append({'objectId':ident,'reason':'subject_limit'});continue
        restored={key:deepcopy(asset[key]) for key in ('label','kind','shape','size','position','yaw','color') if key in asset}
        restored['id']=ident;subjects.append(restored);existing.add(ident)
        audit['changes'].append({'objectId':ident,'reason':'exact_referenced_asset_restored','after':deepcopy(restored)})
    value['subjects']=subjects
    for i,row in enumerate(subjects):
        if not isinstance(row,dict):continue
        asset=asset_map.get(row.get('id'),{})
        for key in ('label','kind'):
            if key not in row and isinstance(asset.get(key),str):put(row,key,asset[key],f'subjects[{i}]','exact_asset_identity')
    people=[s for s in subjects if isinstance(s,dict) and s.get('kind') in ('human','person')]
    for i,row in enumerate(subjects):
        if not isinstance(row,dict):continue
        path=f'subjects[{i}]';asset=asset_map.get(row.get('id'),{})
        for key in ('label','kind'):
            if key not in row and isinstance(asset.get(key),str):put(row,key,asset[key],path,'exact_asset_identity')
        if isinstance(row.get('id'),str) and row['id'].strip():
            put(row,'label',row['id'],path,'display_label_from_stable_id')
        kind=row.get('kind')
        if kind not in ('human','person','prop','object','quadruped','bird'):continue
        put(row,'color',[.5,.5,.5],path)
        put(row,'shape','sphere' if kind in ('human','person') else 'box',path)
        explicit_size=_explicit_subject_size(row,subjects,source)
        if explicit_size:
            height,quote=explicit_size
            row.update(size=[height]*3,sizeUnit='m',sizeMode='dimensions')
            audit['changes'].append({'path':path+'.size','after':[height]*3,'reason':'source_explicit_height','sourceQuote':quote})
        size=[1,1,1]
        if kind in ('prop','object'):
            from ai_video.video_higgsfield_jutsu.python_backend.previs.resources.scene_props import scene_prop_parts,CATALOG
            from ai_video.video_higgsfield_jutsu.python_backend.previs.planning.prop_layout import default_prop_spec
            parts=scene_prop_parts(row.get('label'))
            matched=next((key for key,(_,geometry) in CATALOG.items() if parts and parts==geometry),None)
            if matched:size=default_prop_spec(matched)[0]
        if 'size' not in row and not (row.get('sizeUnit') or (value.get('units') or {}).get('size')):
            put(row,'size',size,path)
            audit['deferredExpressions'].append({'objectId':row.get('id'),'representation':'proxy_dimensions',
                'status':'deferred_to_video_model','executionConfirmed':False,
                'instruction':'Keep the original object identity and requested dimensions; proxy dimensions are only blocking defaults.'})
        actor_index=people.index(row) if row in people else i
        put(row,'position',[(actor_index-(len(people)-1)/2)*1.5,0,0] if row in people else [i*1.5,1.5,0],path)
        put(row,'yaw',0,path)
    objects={s.get('id'):s for s in subjects if isinstance(s,dict) and isinstance(s.get('id'),str)}
    states={key:{k:deepcopy(row[k]) for k in ('position','yaw') if k in row} for key,row in objects.items()}
    for i,beat in enumerate(rows(value.get('beats'))):
        if not isinstance(beat,dict):continue
        path=f'beats[{i}]'
        for key,default in (('card',0),('weight',1),('seconds',None)):
            put(beat,key,default,path)
        for j,action in enumerate(rows(beat.get('actions'))):
            if not isinstance(action,dict):continue
            state=states.get(action.get('subject'),{})
            for key in ('position','yaw'):
                if key in state:put(action,key,state[key],f'{path}.actions[{j}]','inherit_root_execution_state')
            if 'action' in action:
                put(action,'role','speaker' if action['action']=='speak' else 'performer',f'{path}.actions[{j}]')
                from ai_video.video_higgsfield_jutsu.python_backend.contracts.scene_contract import action_channel
                if action_channel(action['action']) in ('movement','posture'):
                    state.update({k:deepcopy(action[k]) for k in ('position','yaw') if k in action})
        camera=beat.get('camera')
        if isinstance(camera,dict):
            yaw=next((s.get('yaw',0) for s in objects.values() if s.get('kind') in ('human','person')),0)
            from ai_video.video_higgsfield_jutsu.python_backend.scenario.production_plan import semantic_camera
            quote=camera.get('directionEvidence')
            quote=quote if isinstance(quote,str) and quote and quote in str(source or '') else ''
            inferred=semantic_camera({'direction':quote})
            # Metric lens declarations belong to Python as well. Multiple
            # different lenses require beat-local exact evidence, not guessing.
            lens_source=quote if re.search(r'\d\s*(?:mm|㎜)\b',quote,re.I) else str(source or '')
            lens_matches=list(re.finditer(r'(?<![\d.])([0-9]+(?:\.[0-9]+)?)\s*(?:mm|㎜)(?![A-Za-z])',lens_source,re.I))
            lenses={float(m[1]) for m in lens_matches}
            if len(lenses)==1 and re.search(r'카메라|렌즈|촬영|camera|lens|shot',lens_source,re.I):
                lens=next(iter(lenses))
                if 8<=lens<=250:
                    camera['lens']=lens
                    audit['changes'].append({'path':path+'.camera.lens','after':lens,
                        'reason':'source_explicit_lens','sourceQuote':lens_matches[0].group()})
            start=inferred['azimuth'] if quote else -yaw
            end=start
            if camera.get('movement')=='orbit':
                angles=re.findall(r'(-?[0-9]+(?:\.[0-9]+)?)\s*(?:도|°|degrees?|deg)',quote,re.I)
                travel=float(angles[0]) if len(angles)==1 else 120
                if re.search(r'반시계|counter.?clockwise|anticlockwise',quote,re.I):travel=-abs(travel)
                end=start+travel
            for key,default in (('azimuth',start),('end_azimuth',end if camera.get('movement')=='orbit' else camera.get('azimuth',start)),('elevation',10)):
                put(camera,key,default,path+'.camera')
                if quote and key in ('azimuth','end_azimuth'):
                    for change in audit['changes']:
                        if change.get('path')==path+'.camera.'+key:change['sourceQuote']=quote
    put(value,'background',[.12,.14,.18],'scene')
    audit['valueSources']=candidate_value_sources(raw,value,audit['changes'])
    return value,audit


def recover_scene(raw, *, source, duration, titles=()):
    if not isinstance(raw, dict) or not isinstance(raw.get('subjects'), list) or not any(
            isinstance(s, dict)
            and any(isinstance(s.get(k), str) and s[k].strip() for k in ('id','label'))
            and (s.get('kind') in ('human','person','prop','object','quadruped','bird')
                 or isinstance(s.get('position'), (list,dict))) for s in raw['subjects']):
        raise ValueError('유효한 피사체 정보가 없어 장면 복구 불가')
    beats = raw.get('beats')
    if not isinstance(beats, list) or not any(isinstance(b, dict) and (
            isinstance(b.get('intent'), str) and b['intent'].strip()
            or isinstance(b.get('actions'), list) and any(isinstance(a, dict)
                and isinstance(a.get('subject'), str) and isinstance(a.get('action'), str)
                for a in b['actions'])) for b in beats):
        raise ValueError('원본 동작·장면 정보가 없어 무관한 대체 영상을 생성하지 않습니다.')
    original=deepcopy(raw)
    raw, completion=complete_execution_fields(raw,source=source,duration=duration)
    semantic=[]
    for i,row in enumerate(raw.get('subjects',[])):
        if isinstance(row,dict):
            semantic.extend(f'subjects[{i}].{key}' for key in ('id','kind') if not row.get(key))
    for i,beat in enumerate(raw.get('beats',[])):
        for j,row in enumerate(beat.get('actions',[]) if isinstance(beat,dict) else []):
            if isinstance(row,dict):semantic.extend(f'beats[{i}].actions[{j}].{key}' for key in ('subject','action') if not row.get(key))
    if semantic:
        raise ValueError('필수 의미 정보는 실행 기본값으로 대체할 수 없습니다: '+', '.join(semantic))
    changes, errors = completion['changes'][:], contract_issues(raw, DIRECTION_SCHEMA)
    defaults = {'movement':'locked', 'framing':'full', 'transition':'continuous', 'scope':'all',
                'role':'performer', 'action':'idle', 'kind':'prop', 'shape':'box',
                'purpose':'performance', 'weight':1, 'elevation':10, 'size':[1,1,1],
                'position':[0,0,0], 'color':[.5,.5,.5], 'background':[.12,.14,.18]}

    def repair(value, schema, path='', key=''):
        kind = schema.get('type')
        if kind == 'object':
            row = value if isinstance(value, dict) else {}
            props = schema['properties']
            result={}
            for k,spec in props.items():
                if k not in row and k not in schema.get('required',[]):continue
                child=path+'.'+k if path else k
                if (k in ('hand','heldHand') and k not in schema.get('required',[]) and
                        isinstance(row.get(k),str) and row[k].lower() in ('none','null','unspecified','')):
                    changes.append({'path':child,'before':row[k],'after':None,'reason':'optional_hand_unspecified'})
                    continue
                result[k]=repair(row.get(k),spec,child,k)
        elif kind == 'array' and isinstance(value, list) and schema.get('items',{}).get('type') == 'object':
            result = [repair(v, schema['items'], f'{path}[{i}]') for i,v in enumerate(value[:schema.get('maxItems',160)])
                      if isinstance(v, dict)]
        elif not contract_issues(value, schema):
            return deepcopy(value)
        else:
            types = kind if isinstance(kind, list) else [kind]
            if 'null' in types:
                result = None
            elif key in defaults:
                result = deepcopy(defaults[key])
            elif 'enum' in schema:
                result = schema['enum'][0]
            elif kind == 'array':
                result = []
            elif kind in ('number','integer'):
                result = schema.get('minimum',0)
            else:
                result = source[:500] if key in ('intent','description') else 'recovered'
        if key=='action' and result!=value and isinstance(value,str):
            import re
            match=re.fullmatch(r'beats\[(\d+)\].actions\[(\d+)\].action',path)
            actor={}
            if match:
                beat=raw['beats'][int(match[1])];action=beat['actions'][int(match[2])]
                actor={'subject':action.get('subject'),'target':action.get('target'),'sourceBeat':int(match[1]),'intent':beat.get('intent',source)}
            completion['deferredExpressions'].append({**actor,'sourceAction':value,'path':path,
                'representation':result,'status':'deferred_to_video_model','executionConfirmed':False,
                'instruction':'Implement the original requested action '+value+' naturally; the proxy action '+str(result)+' is only a placeholder.'})
        if result != value:
            changes.append({'path':path, 'before':deepcopy(value), 'after':deepcopy(result),
                            'reason':'local_execution_recovery',
                            **({'allowedValues':schema['enum'][:]} if 'enum' in schema else {})})
        return result

    from ai_video.video_higgsfield_jutsu.python_backend.previs.planning.scene_reference_adapter import repair_scene_references, require_scene_references
    from ai_video.video_higgsfield_jutsu.python_backend.contracts.canonical_scene import normalize_schema_fields
    from ai_video.video_higgsfield_jutsu.python_backend.previs.planning.relationship_adapter import review_source_relations
    reviewed,spelling=normalize_schema_fields(raw)
    changes.extend(spelling)
    filtered,meaning=review_source_relations(reviewed.get('relations',[]),source,
        {row.get('id'):row for row in reviewed.get('subjects',[]) if isinstance(row,dict)})
    if 'relations' in reviewed:reviewed['relations']=filtered
    changes.extend(meaning['changes'])
    candidate, references = repair_scene_references(reviewed)
    references['relationMeaning']=meaning
    adjustments_from_references = references['changes']
    require_scene_references(references)
    normalization_failed=False
    conversion_units=deepcopy(candidate.get('units'))
    conversion_subjects={row.get('id'):{key:deepcopy(row[key]) for key in ('sizeUnit','sizeMode') if key in row}
                         for row in candidate.get('subjects',[]) if isinstance(row,dict)}
    original_sizes={row.get('id'):deepcopy(row.get('size')) for row in candidate.get('subjects',[]) if isinstance(row,dict)}
    try:
        candidate, named_changes = _named_axes(candidate)
        changes.extend(named_changes)
        candidate, normalized_changes = normalize_scene(candidate, request=source)
        changes.extend(normalized_changes)
    except (ValueError, TypeError, KeyError, AttributeError) as error:
        normalization_failed=True
        errors.append({'path':'normalization', 'message':str(error)})
    candidate = repair(candidate, DIRECTION_SCHEMA)
    if normalization_failed:
        # Enum recovery must not erase unit declarations before numeric conversion.
        if conversion_units is not None:candidate['units']=conversion_units
        for subject in candidate.get('subjects',[]):
            ident=subject.get('id');subject.update(conversion_subjects.get(ident,{}))
            if original_sizes.get(ident) is None and (conversion_units is not None or conversion_subjects.get(ident)):
                subject.update(size=[1.94]*3 if subject.get('kind')=='human' else [1,1,1],sizeUnit='m',sizeMode='dimensions')
                completion['deferredExpressions'].append({'objectId':ident,'representation':'proxy_dimensions',
                    'status':'deferred_to_video_model','executionConfirmed':False,
                    'instruction':'Proxy dimensions are defaults only; retain original requested object dimensions in final generation.'})
        candidate, normalized_again=normalize_scene(candidate,request=source)
        changes.extend(normalized_again)
    if not candidate.get('beats'):
        raise ValueError('유효한 동작·장면 구간이 없어 장면 복구 불가')
    candidate, adjustments = prepare_authored_direction(candidate, source)
    adjustments[:0] = adjustments_from_references
    try:
        design = compile_direction(candidate,duration,titles,adjustments=adjustments)
    except SceneValidationError as error:
        errors.extend(error.issues)
        design, repairs = execution_scene(direction_candidate(candidate,duration),duration,request=source)
        changes.extend({'path':'execution',**r} if isinstance(r,dict) else {'path':'execution','reason':r} for r in repairs)
    for deferred in completion['deferredExpressions']:
        if 'sourceBeat' not in deferred:continue
        matching=[row for row in design.get('tracks',[]) if row.get('sourceBeat')==deferred['sourceBeat'] and row.get('subject')==deferred.get('subject')]
        if matching:deferred.update(start=min(row['start'] for row in matching),end=max(row['end'] for row in matching))
    return {'version':1, 'raw':original, 'normalized':candidate, 'direction':candidate,
            'execution':design, 'changes':changes, 'adjustments':adjustments,
            'conventions':deepcopy(CONVENTIONS), 'errors':errors, 'referenceIntegrity':references,
            'executionCompletion':completion}
