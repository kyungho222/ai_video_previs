"""Budgeted semantic delivery; original execution evidence is never rewritten."""
from copy import deepcopy
import hashlib
import json
import math
import re

from ai_video.video_higgsfield_jutsu.python_backend.shared.video_errors import PromptLengthError

OUTPUT_VERSION='video-output-v4-source-references'
HEADER=('EXECUTED PREVIS — MODEL DIRECTION\n'
    'Preserve asset/character IDs, event order/timing, root travel, staging and camera. '
    'Reconstruct natural articulation and implement deferredExpressions. '
    'First image anchors initial state; camera segments never reset objects. '
    'Inherit identity, environment, posture, props and contact unless named changes or latest user edits override them. '
    'World=m; yaw=degrees; camera rotation=radians; screen=normalized x-right/y-down. '
    'pointFields/pointConstants define trajectories; visibilityFields define observations; '
    'eventFields/actionStates belong to enclosing objects unless subject is explicit. '
    'Change windows are sampled brackets, not exact times. Unknown data proves no contact or visibility. '
    'Proxy origins are not feet. Do not display metadata.\n')


def _json(value):
    return json.dumps(value,ensure_ascii=False,separators=(',',':'),allow_nan=False)


def _clean(value):
    if isinstance(value,float):return round(value,4)
    if isinstance(value,list):return [_clean(v) for v in value]
    if isinstance(value,dict):return {k:_clean(v) for k,v in value.items() if v is not None}
    return value


def _intervals(rows):
    result=[]
    for row in rows:
        item=[row['start'],row['end'],row['relation']]
        if result and result[-1][2]==item[2] and item[0]<=result[-1][1]+.05:result[-1][1]=item[1]
        else:result.append(item)
    return result


def _action(row):
    return [{k:v for k,v in action.items() if k not in ('evidence',) and v is not None}
            for action in row.get('actions',[])]


def _table(rows, fields):
    constants={name:rows[0][i] for i,name in enumerate(fields) if rows and all(r[i]==rows[0][i] for r in rows)}
    dynamic=[(i,name) for i,name in enumerate(fields) if name not in constants]
    return {'pointFields':[name for _,name in dynamic],'pointConstants':constants,
            'points':[[r[i] for i,_ in dynamic] for r in rows]}


def _key_samples(rows, fields, level):
    """Endpoint/error-bounded reduction with exact shot/action/state boundaries."""
    if len(rows)<3:return rows
    keep={0,len(rows)-1}
    for i in range(1,len(rows)):
        if (rows[i].get('shot')!=rows[i-1].get('shot') or _action(rows[i])!=_action(rows[i-1])
            or any(rows[i].get(k)!=rows[i-1].get(k) for k in ('rendered','inFront','intersectsFrame'))):
            keep.update((i-1,i))
    def components(row):
        result=[]
        for field in fields:
            value=row.get(field)
            tolerance=([.01,.02,.04,.06,.08][level] if field=='worldPosition' or field=='position' else
                       [.002,.004,.008,.012,.02][level] if field=='rotation' or field=='center' else
                       [.1,.2,.4,.6,1.][level])
            result.extend((v,tolerance) for v in (value if isinstance(value,list) else [value]) if type(v) in (int,float))
        return result
    def split(lo,hi):
        if hi-lo<2:return
        a,b=components(rows[lo]),components(rows[hi]);worst=1.;index=None
        for i in range(lo+1,hi):
            p=components(rows[i])
            if len(a)!=len(b) or len(p)!=len(a):keep.add(i);continue
            u=(rows[i]['time']-rows[lo]['time'])/max(1e-9,rows[hi]['time']-rows[lo]['time'])
            error=max((abs(v-(x+(y-x)*u))/t for (x,t),(y,_),(v,_) in zip(a,b,p)),default=0)
            if error>worst:worst,index=error,i
        if index is not None:keep.add(index);split(lo,index);split(index,hi)
    anchors=sorted(keep)
    for lo,hi in zip(anchors,anchors[1:]):split(lo,hi)
    return [rows[i] for i in sorted(keep)]


def _semantic(value):
    """Remove audit fields recursively, retaining unknown semantic extensions."""
    omitted={'traceback','error','exception','stdout','stderr','stdoutTail','stderrTail','stack',
        'metrics','reason','executionConfirmed','status','source','revision','attempts','frames','worstError'}
    if isinstance(value,dict):return {k:_semantic(v) for k,v in value.items() if k not in omitted}
    if isinstance(value,list):return [_semantic(v) for v in value]
    return value


def directing_payload(contract, output_duration, *, level=0, required_pairs=()):
    if not contract or contract.get('status')!='measured':return {}
    value=deepcopy(contract);scale=output_duration/value['sourceDuration']
    def time(t):return round(t*scale,4)
    def timed(data):
        if isinstance(data,dict):
            return {k:time(v) if k in ('time','start','end','firstTime','lastTime') and type(v) in (int,float)
                    else [time(t) for t in v] if k in ('window','changeWindow','timeRange') and isinstance(v,list) and all(type(t) in (int,float) for t in v)
                    else timed(v) for k,v in data.items()}
        if isinstance(data,list):return [timed(v) for v in data]
        return data
    continuity=value.get('continuity')
    if not continuity:
        from ai_video.video_higgsfield_jutsu.python_backend.previs.planning.scene_state import build_scene_continuity
        continuity=build_scene_continuity({},value)
    def physical_group(t):
        return next((i for i,g in enumerate(continuity.get('sceneGroups',[])) if g['start']<=t<g['end']),0)
    objects=[]
    for obj in value['objects']:
        rows=obj['samples'];events=[]
        for row in rows:
            state=_action(row)
            if events and state==events[-1]['actions'] and physical_group(row['time'])==events[-1]['group']:
                events[-1]['end']=time(row['time'])
                if row.get('shot')!=events[-1]['shot']:events[-1]['shot']=None
            else:
                event={'start':time(row['time']),'end':time(row['time']),'shot':row.get('shot'),'actions':state,'group':physical_group(row['time'])}
                if events:event['changeWindow']=[events[-1]['end'],time(row['time'])]
                events.append(event)
        selected=_key_samples(rows,('worldPosition','worldYaw','center'),level)
        item={'id':obj['objectId'],'label':obj.get('label'),'kind':obj.get('kind'),
              'assets':obj.get('assetIds',[]),'assetRefs':obj.get('assetRefs',[]),
              'characters':obj.get('characterIds',[]),'binding':obj.get('bindingStatus','unconfirmed'),
              'pointFields':['time','shot','worldPosition','worldYaw','screenCenter'],
              'points':[[time(r['time']),r.get('shot'),r.get('worldPosition'),r.get('worldYaw'),r.get('center')] for r in selected],
              'events':events}
        if level<2:item['frameBounds']=[[time(r['time']),r.get('bbox')] for r in selected if r.get('bbox')]
        # Visibility change observations remain even at the minimum level.
        visibility=[]
        for row in rows:
            state=[row.get(k) for k in ('rendered','inFront','intersectsFrame')]
            if visibility and visibility[-1][2:]==state:visibility[-1][1]=time(row['time'])
            else:visibility.append([time(row['time']),time(row['time']),*state])
        item['visibility']=visibility
        states=[];event_rows=[]
        for event in events:
            actions=[{k:v for k,v in a.items() if not (k=='subject' and v==obj['objectId'])} for a in event['actions']]
            if actions not in states:states.append(actions)
            event_rows.append([event['start'],event['end'],event['shot'],states.index(actions),event.get('changeWindow')])
        item.update(actionStates=states,events=event_rows)
        item.update(_table(item['points'],item['pointFields']))
        objects.append(item)
    camera=value.get('camera') or {};samples=_key_samples(camera.get('samples',[]),('position','rotation','lens'),level)
    relations=[]
    for relation in value.get('relations',[]):
        item={'objects':relation['subjects']}
        for key,name in (('intervals','x'),('verticalIntervals','y'),('depthIntervals','depth')):
            intervals=_intervals(relation.get(key,[]))
            selected=[o for o in value['objects'] if o['objectId'] in relation['subjects']]
            if key!='intervals' and tuple(sorted(relation['subjects'])) not in required_pairs and len(selected)==2:
                # Projection-derived vertical/depth classifications duplicate
                # measured object/camera trajectories. Explicit user relations
                # and observations without reconstructible coordinates stay.
                field='center' if key=='verticalIntervals' else 'worldPosition'
                width=2 if key=='verticalIntervals' else 3
                reconstructible=all(o.get('samples') and all(isinstance(r.get(field),list)
                    and len(r[field])==width for r in o['samples']) for o in selected)
                if key=='depthIntervals':reconstructible=reconstructible and bool(camera.get('samples'))
                if reconstructible:continue
            if key=='intervals' and len(intervals)==1 and not relation.get('changes') and tuple(sorted(relation['subjects'])) not in required_pairs:
                # A constant left/right relation is already represented by
                # both objects' evaluated screen-center timelines. Keep all
                # change brackets and any relation lacking those observations.
                if len(selected)==2 and all(o.get('samples') and all(
                        isinstance(r.get('center'),list) and len(r['center'])==2 for r in o['samples']) for o in selected):continue
            # Constant vertical/depth alignments are optional; order changes stay.
            if intervals and (level<2 or key=='intervals' or len(intervals)>1 or tuple(sorted(relation['subjects'])) in required_pairs):
                item[name]=[[time(a),time(b),state] for a,b,state in intervals]
        if relation.get('changes'):item['changeWindows']=timed(relation['changes'])
        if set(item)-{'objects'}:relations.append(item)
    result={'version':OUTPUT_VERSION,'duration':output_duration,'shotMeaning':'camera_segments','objects':objects,'relations':relations,
        'shots':[{**s,'start':time(s['start']),'lastSample':time(s['lastSample'])} for s in value.get('shots',[])],
        'visibilityFields':['start','end','rendered','inFront','intersectsFrame'],
        'actionOwner':'enclosing_object_id_unless_explicit_subject',
        'relativePlacementFrom':'objects.screenCenter observations; explicit changes remain in relations',
        'camera':{'fixed':camera.get('fixed'),'holdIntervals':timed(camera.get('holdIntervals',[])),
            'pointFields':['time','shot','position','rotation','lens'],
            'points':[[time(r['time']),r.get('shot'),r.get('position'),r.get('rotation'),r.get('lens')] for r in samples]},
        'deferredExpressions':timed(_semantic(value.get('deferredExpressions',[]))),
        'presentationVisibility':timed(_semantic(value.get('presentationVisibility',[]))),
        'relationships':timed([{k:r[k] for k in ('subject','target','kind','start','end') if k in r}
                               for r in value.get('relationshipExecution',[])]),
        'unverifiedRequirements':timed(_semantic(value.get('unverifiedRequirements',[]))),
        'relationshipTransitions':timed(_semantic(value.get('relationshipTransitions',[])))}
    # Ownership and validated contact events carry intent, not validator statistics.
    interaction=value.get('interactionEvidence') or {}
    if interaction.get('ownershipTransitions'):result['ownershipTransitions']=timed(_semantic(interaction['ownershipTransitions']))
    result['continuity']=timed(deepcopy(continuity))
    # Opening transforms already live in the first object point/constant table.
    initial_states=[]
    for state in result['continuity'].get('initialStates',[]):
        state.pop('proxyAnchor',None);state.pop('facing',None);state.pop('identity',None)
        # Identity/transform already exist in object records and persistent rules.
        if set(state)-{'objectId'}:initial_states.append(state)
    result['continuity']['initialStates']=initial_states
    # The same evaluated action deltas were serialized twice: once in object
    # events and again in continuity. Reference events only when every delta is
    # demonstrably present; unmatched semantic state changes remain verbatim.
    deltas=result['continuity'].get('stateChanges') or []
    if deltas and all(any(o['id']==delta.get('objectId') and any(
            abs(event[0]-delta.get('time',-1))<.0002 and _clean(o['actionStates'][event[3]])==_clean([
                {k:v for k,v in a.items() if not (k=='subject' and v==o['id'])} for a in delta.get('actions',[])])
            for event in o['events']) for o in objects) for delta in deltas):
        result['continuity']['stateChanges']=[]
        result['continuity']['stateChangesFrom']='objects.events/actionStates'

    result['eventFields']=['start','lastObserved','shot','actionStateIndex','changeWindow']
    result['camera'].update(_table(result['camera']['points'],result['camera']['pointFields']))
    return _clean(result)


def _requirements(ledger):
    return [{k:deepcopy(r[k]) for k in ('id','kind','value','subjects','target','beats','sourceQuote','stage','purpose','priority') if r.get(k) is not None}
            for r in (ledger or {}).get('requirements',[]) if r.get('sourceVerified') is True
            and (r.get('stage') in ('common','final','unresolved') or r.get('stage')=='previs' and r.get('validationStatus')=='unverified')]


def _unique_blocks(text):
    seen=set();result=[]
    for block in re.split(r'\n\s*\n',text.strip()):
        if block.strip() and block.strip() not in seen:seen.add(block.strip());result.append(block.strip())
    return '\n\n'.join(result)


def _scenario_single_owner(base, requirements, contract):
    """Reduce only proven duplicate structured fields, never guessed paraphrases."""
    from ai_video.video_higgsfield_jutsu.python_backend.scenario.delivery import SCENARIO_DETAILS_PREFIX
    marker=SCENARIO_DETAILS_PREFIX.strip()
    start=base.find(marker)
    if start<0:return base,[]
    begin=start+len(marker)
    begin+=len(base[begin:])-len(base[begin:].lstrip())
    try:details,end=json.JSONDecoder().raw_decode(base[begin:])
    except (ValueError,TypeError):return base,[]
    if not isinstance(details,dict):return base,[]
    changes=[];known={r.get('id'):r for r in requirements if r.get('id')}
    for i,row in enumerate(details.get('requirements') or []):
        if not isinstance(row,dict):continue
        match=known.get(row.get('id'))
        if not match or any(row.get(k)!=match.get(k) for k in ('kind','value','sourceQuote')):continue
        remaining={k:v for k,v in row.items() if (k not in match or match[k]!=v) and v is not None}
        details['requirements'][i]={'requirementRef':row['id'],**remaining}
        changes.append({'path':f'scenario.requirements[{i}]','reason':'same_registered_requirement'})
    deferred={r.get('instruction') for r in (contract or {}).get('deferredExpressions',[]) if isinstance(r,dict)}
    final=details.get('finalDetails')
    if isinstance(final,list):
        matched=[s for s in final if isinstance(s,str) and s in deferred]
        if matched:
            details['finalDetails']=[s for s in final if s not in matched]
            details['finalDetailsFrom']='direction.deferredExpressions'
            changes.append({'path':'scenario.finalDetails','reason':'same_deferred_instruction','count':len(matched)})
    def compact(v):
        if isinstance(v,dict):return {k:compact(x) for k,x in v.items() if x is not None and x!=[] and x!={}}
        if isinstance(v,list):return [compact(x) for x in v]
        return v
    return base[:begin]+_json(compact(details))+base[begin+end:],changes


def _asset_single_owner(base):
    """Remove an appearance line only with exact asset ID + appearance evidence."""
    marker='CHARACTER ID ACTION AND VOICE CONTRACT'
    if marker not in base:return base,[]
    known=[]
    for line in base.split(marker,1)[1].splitlines():
        try:row=json.loads(line)
        except (ValueError,TypeError):continue
        if isinstance(row,dict) and isinstance(row.get('appearance'),str):known.append(row)
    result=[];changes=[];in_roles=False
    for line in base.splitlines():
        if line=='SPATIAL IMAGE ROLES':in_roles=True
        elif not line:in_roles=False
        matched=next((r for r in known if in_roles and any(
            line==f"{alias} ({r.get('label','')}): {r['appearance']}; maintain this identity on every later appearance."
            for alias in r.get('aliases',[]) if isinstance(alias,str))),None)
        if matched:
            changes.append({'reason':'same_asset_identity_and_appearance','characterId':matched.get('character_id')})
        else:result.append(line)
    return '\n'.join(result),changes


def _requirement_table(data):
    rows=data.get('requirements')
    if not rows or not all(isinstance(row,dict) for row in rows):return data
    keys=list(dict.fromkeys(k for row in rows for k in row))
    # A missing value is distinct from an explicitly null extension.
    table={'fields':keys,'rows':[[row.get(k) for k in keys] for row in rows],
           'present':[[i for i,k in enumerate(keys) if k in row] for row in rows]}
    if all(p==table['present'][0] for p in table['present']):
        table['presentConstant']=table.pop('present')[0]
    constants={k:rows[0][k] for k in keys if k in rows[0] and all(k in r and r[k]==rows[0][k] for r in rows)}
    if constants:
        dynamic=[k for k in keys if k not in constants]
        table={'fields':dynamic,'constants':constants,'rows':[[r.get(k) for k in dynamic] for r in rows],
               'present':[[i for i,k in enumerate(dynamic) if k in r] for r in rows]}
        if all(p==table['present'][0] for p in table['present']):table['presentConstant']=table.pop('present')[0]
    if len(_json(table))<len(_json(rows)):
        data=deepcopy(data);data['requirements']=table
    return data


def _reference_delivery_text(data, base):
    """Exact, reversible Unicode character spans in the preceding base section."""
    changes=[]
    def visit(value,path='$'):
        if isinstance(value,dict):
            result={}
            for key,item in value.items():
                if key in ('instruction','sourceQuote','intent') and isinstance(item,str):
                    start=base.find(item)
                    ref={'baseSpan':[start,start+len(item)]}
                    if start>=0 and len(_json(ref))<len(_json(item)):
                        result[key]=ref;changes.append({'path':path+'.'+key,'span':ref['baseSpan']});continue
                result[key]=visit(item,path+'.'+key)
            return result
        if isinstance(value,list):return [visit(v,f'{path}[{i}]') for i,v in enumerate(value)]
        return value
    return visit(data),changes


def assemble_video_output(base_prompt, contract, output_duration, *, limit, required_texts=(),
                          user_prompt='', scene_prompt='', ledger=None, duplicate_texts=(), save=None):
    if type(limit) is not int or limit<1:raise PromptLengthError('영상모델 입력 한도가 올바르지 않습니다.')
    source_hash=hashlib.sha256(_json(contract or {}).encode()).hexdigest()
    base=base_prompt
    for block in duplicate_texts:
        if block:base=base.replace(block,'')
    # Deduplicate whole original briefs only, never character IDs, dialogue
    # fragments or individual action words that have distinct owning records.
    for source in sorted(set((user_prompt,scene_prompt)),key=len,reverse=True):
        if not source or not ('\n' in source or len(source)>=200):continue
        index=base.find(source)
        if index>=0:
            end=index+len(source)
            base=base[:end]+base[end:].replace(source,'')
    base=_unique_blocks(base)
    # Explicit requests/quoted words must survive an earlier AI paraphrase too.
    required=list(dict.fromkeys(s for s in required_texts if s and s.strip()))
    coverage=[]
    for role,source in (('latest_user',user_prompt),('scenario',scene_prompt)):
        if not source or not source.strip():continue
        blocks=[s.strip() for s in re.split(r'\n\s*\n',source) if s.strip()]
        # Exact clause provenance is sufficient even if different surrounding
        # headings prevented a whole-brief substring match. No semantic guessing.
        covered=source in base or all(s in base for s in blocks)
        required.extend(blocks if covered else [source])
        coverage.append({'role':role,'sha256':hashlib.sha256(source.encode()).hexdigest(),
                         'sourceChars':len(source),'blocks':len(blocks),'alreadyRepresented':covered})
    required=list(dict.fromkeys(required))
    missing=[s for s in required if s not in base]
    mandatory='REQUIRED USER VALUES\n'+'\n'.join(missing) if missing else ''
    requirements=_requirements(ledger)
    base,source_changes=_scenario_single_owner(base,requirements,contract)
    base,asset_changes=_asset_single_owner(base)
    source_changes+=asset_changes
    required_pairs={tuple(sorted(r['subjects'])) for r in (ledger or {}).get('requirements',[])
        if r.get('sourceVerified') is True and r.get('priority')=='required'
        and isinstance(r.get('subjects'),list) and len(r['subjects'])==2}
    target=max(1,int(limit*.9))
    report={'version':OUTPUT_VERSION,'sourceSha256':source_hash,'limit':limit,'target':target,'attempts':[],
        'additionalAiCalls':0,'inputBaseChars':len(base_prompt),'status':'preparing'}
    baseline=None
    for level in range(5):
        data=directing_payload(contract,output_duration,level=level,required_pairs=required_pairs)
        selected_requirements=[r for r in requirements if level<3 or r.get('priority')!='optional']
        if selected_requirements:data['requirements']=selected_requirements
        current_base=base
        if level>=3:
            current_base='\n\n'.join(block for block in base.split('\n\n')
                if not re.match(r'(?i)^optional (?:style|detail|embellishment|suggestion)',block)
                or any(value in block for value in required))
        # These fields may never be lost by a later compression level.
        signature={k:[{a:o.get(a) for a in ('id','assets','assetRefs','characters','events','actionStates','visibility')} for o in data.get('objects',[])]
                   for k in ('objects',)}
        signature.update(continuity=data.get('continuity'),shots=data.get('shots'),deferred=data.get('deferredExpressions'),
            cameraFixed=data.get('camera',{}).get('fixed'),cameraHolds=data.get('camera',{}).get('holdIntervals'),
            requirements=[r for r in data.get('requirements',[]) if r.get('priority')!='optional'],presentation=data.get('presentationVisibility'),
            transitions=data.get('relationshipTransitions'),relationships=data.get('relationships'),unverified=data.get('unverifiedRequirements'),
            relations=[{k:v for k,v in row.items() if k in ('objects','x','changeWindows') or isinstance(v,list) and len(v)>1}
                       for row in data.get('relations',[]) if 'x' in row or 'changeWindows' in row
                       or any(isinstance(v,list) and len(v)>1 for k,v in row.items() if k!='objects')])
        if baseline is None:baseline=signature
        if baseline!=signature:raise PromptLengthError('전달 데이터 압축 중 필수 의미 정보가 변경되었습니다.')
        delivery,text_refs=_reference_delivery_text(data,current_base)
        delivery=_requirement_table(delivery)
        reference_rule=('baseSpan=[start,end) copies exact Unicode characters from the preceding base section; '
                        'requirementRef refers to direction.requirements.id; local fields override inherited fields. '
                        'Table fields/rows/constants/present encode records; constants apply to every row; '
                        'present or presentConstant lists existing dynamic column indices.\n') if text_refs or source_changes or isinstance(delivery.get('requirements'),dict) else ''
        direction=HEADER+reference_rule+_json(delivery) if data else ''
        prompt='\n\n'.join(p for p in (current_base,mandatory,direction) if p)
        absent=[s for s in required if s not in prompt]
        sections={'base':len(current_base),'requiredText':len(mandatory),'direction':len(direction),
                  'objects':len(_json(delivery.get('objects',[]))),'camera':len(_json(delivery.get('camera',{}))),
                  'relations':len(_json(delivery.get('relations',[]))),'requirements':len(_json(delivery.get('requirements',[]))),
                  'deferred':len(_json(delivery.get('deferredExpressions',[]))),
                  'continuity':len(_json(delivery.get('continuity',{})))}
        report['attempts'].append({'level':level,'totalChars':len(prompt),'overflow':max(0,len(prompt)-limit),'sections':sections,
            'preserved':{'objectIds':[o['id'] for o in data.get('objects',[])],
                         'requirements':len(selected_requirements),'sourceValues':len(required),
                         'semanticSignature':hashlib.sha256(_json(signature).encode()).hexdigest(),
                         'missingValues':absent}})
        report.update(sections=sections,outputChars=len(prompt),overflow=max(0,len(prompt)-limit),
            level=level,validation={'missing':absent,'semanticInventoryPreserved':baseline==signature,
                'textReferencesVerified':all(0<=r['span'][0]<r['span'][1]<=len(current_base) for r in text_refs)},
            deduplication={'structured':source_changes,'textReferences':text_refs,'sourceCoverage':coverage},
            accounting={'topLevelTotal':len(current_base)+len(mandatory)+len(direction)+2*max(0,sum(bool(p) for p in (current_base,mandatory,direction))-1),
                        'topLevel':['base','requiredText','direction'],'childrenOfDirection':['objects','camera','relations','requirements','deferred','continuity']})
        if len(prompt)<=limit and not absent and (len(prompt)<=target or level==4):
            report.update(status='ready',prompt=prompt,delivery=delivery)
            if save:save(deepcopy(report))
            return report
    report.update(status='failed',issue='필수 사용자 지시·카메라·객체·행동 데이터를 보존한 최소 입력도 모델 한도를 초과합니다.')
    if save:save(deepcopy(report))
    raise PromptLengthError(report['issue']+f" 한도 {limit}자, 최소 {report['outputChars']}자, 초과 {report['overflow']}자. 항목별 사용량은 outputAdapter.sections를 확인하세요.")
