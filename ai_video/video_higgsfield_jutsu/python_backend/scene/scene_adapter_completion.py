"""Bounded, evidence-backed partial completion; never requests a full scene."""
import json
import re
import time
import httpx
from copy import deepcopy
from .contract_validation import contract_issues
from .scene_response_adapter import extract_scene_object
from ..previs.policy import (DEFAULT_REPAIR_MODEL, PARTIAL_AI_CORRECTION_ENABLED,
                            PARTIAL_REPAIR_STAGE, PREFLIGHT_AI_CORRECTION_ENABLED,
                            PREFLIGHT_REPAIR_STAGE)

MAX_FIELDS, MAX_INPUT_CHARS, MAX_OUTPUT_TOKENS = 6, 6000, 1200


async def request_missing_fields(request, job, items, audit, *, preflight=False):
    records = job['executionPreflight'] if preflight else job
    record_key = 'repair' if preflight else 'sceneAdapterCompletion'
    stage_label = PREFLIGHT_REPAIR_STAGE if preflight else PARTIAL_REPAIR_STAGE
    if job.get('runtimeRepairDesignBudget',{}).get('used',0):
        # The one runtime correction request already contains every failure.
        # Do not silently add another partial-completion AI call inside it.
        job['runtimeRepairDesignBudget']['partialCompletion']='skipped_runtime_repair_limit'
        return {}
    if not items or records.get(record_key, {}).get('used', 0):
        return {}
    enabled = PREFLIGHT_AI_CORRECTION_ENABLED if preflight else PARTIAL_AI_CORRECTION_ENABLED
    if not enabled and not preflight and job.get('previsExecution') == 'spatial_v1':
        # A missing whole card is a coverage failure. Repair it within the existing one-call budget.
        items = [item for item in items if item['context'].get('operation') == 'append_missing_beats_only']
        enabled = bool(items)
    if not enabled and not (preflight and job.get('executionAgentEnabled')):
        record = records.setdefault(record_key, {'used': 0, 'status': 'disabled', 'paths': [], 'applied': []})
        record['paths'] = list(dict.fromkeys([*record['paths'], *(item['path'] for item in items)]))
        return {}
    rejected = []
    selected = []

    def encode(batch):
        fields = {}
        payload = []
        original_sources = list(dict.fromkeys(item['context']['source'] for item in batch))
        sources = [source for source in original_sources if not any(
            source != other and source in other for other in original_sources)]
        for i, item in enumerate(batch):
            nullable = deepcopy(item['schema'])
            types = nullable.get('type')
            nullable['type'] = list(dict.fromkeys((types if isinstance(types, list) else [types]) + ['null']))
            if 'enum' in nullable:
                nullable['enum'].append(None)
            field = f'field_{i}'
            fields[field] = {'type': 'object', 'properties': {
                'confirmed': {'type': 'boolean'}, 'value': nullable,
                'evidence': {'type': 'string', 'maxLength': 240}},
                'required': ['confirmed', 'value', 'evidence'], 'additionalProperties': False}
            context = deepcopy(item['context'])
            if item.get('repairGroup'):
                context['repairGroup'] = item['repairGroup']
            source = context.pop('source')
            source_index = next(n for n, value in enumerate(sources) if source in value)
            payload.append({'field': field, 'path': item['path'], 'context': context, 'sourceIndex': source_index})
        text = json.dumps({'sources': sources, 'fields': payload}, ensure_ascii=False, separators=(',', ':'))
        schema = {'type': 'object', 'properties': fields, 'required': list(fields), 'additionalProperties': False}
        characters = len(text) + len(json.dumps(schema, ensure_ascii=False, separators=(',', ':'))) + 500
        removed = sum(map(len, original_sources)) - sum(map(len, sources))
        return text, schema, characters, removed

    def repair_priority(item):
        path = item['path']
        if item['context'].get('operation') == 'resolve_physical_support':
            return -1
        if path == 'beats' or item['context'].get('operation') == 'resolve_movement_target' or path.endswith(
                ('.target', '.subject', '.releaseTarget', '.interactionTarget', '.ownership')):
            return 0
        return 2 if path.endswith('.expression') else 1

    priority = sorted((item for item in items if item.get('repairable', True)), key=repair_priority)
    if not priority:
        return {}
    batches = {}
    for index, item in enumerate(priority):
        batches.setdefault(item.get('repairGroup') or index, []).append(item)
    for group in batches.values():
        if not all(item.get('context', {}).get('source', '').strip() for item in group):
            reason = 'missing_source'
        elif len(selected) + len(group) > MAX_FIELDS:
            reason = 'field_limit'
        else:
            candidate = encode([*selected, *group])
            if candidate[2] <= MAX_INPUT_CHARS:
                selected.extend(group)
                encoded = candidate
                continue
            reason = 'input_limit'
        rejected.extend({'path': item['path'], 'reason': reason} for item in group)
    if not selected:
        records[record_key] = {'used': 0, 'status': 'skipped_' + rejected[0]['reason'],
                                         'skippedFields': rejected}
        return {}
    items = selected
    text, output_schema, input_chars, removed = encoded
    fields = output_schema['properties']
    output_limit=3000 if any(i['path']=='beats' for i in items) else MAX_OUTPUT_TOKENS
    model = job.get('repairModel') or DEFAULT_REPAIR_MODEL
    record={'used':1,'model':model,'initialDesignModel':job.get('initialDesignModel') or job.get('chatModel'),
            'status':'requested','paths':[i['path'] for i in items],
            'inputChars':input_chars,'maxOutputTokens':output_limit,'applied':[],
            'sourceCharactersRemoved': removed, 'skippedFields': rejected}
    records[record_key]=record
    body={'model':model,'max_output_tokens':output_limit,
            'instructions':'Repair ONLY the listed fields from supplied source evidence; preserve surrounding design. '
            'Do not invent values or redesign the scene. Fields may be missing or semantically unresolved. '
            + ('Confirm fields sharing a repairGroup together only when all values are justified. '
               if any(item.get('repairGroup') for item in items) else '') +
            'If evidence is insufficient, confirmed=false and value=null. '
            'For confirmed values, evidence must be a verbatim excerpt of sources[field.sourceIndex]. '
            'For missing beats, put camera on each beat beside actions, never inside an action. '
            'Use registered subject IDs and put evidence beside confirmed and value. '
            'A label must retain the exact source name and only explicitly supported role; never infer gender from a name.',
            'input':text,'text':{'format':{'type':'json_schema','name':'scene_adapter_completion','strict':True,
              'schema':output_schema}}}
    record['request']=body
    started=time.monotonic()
    try:
        response=await request('responses',body,stage_label=stage_label)
        record.update(actualModel=response.get('model'),responseStatus=response.get('status'),
                      responseId=response.get('id'),usage=response.get('usage'))
        value=extract_scene_object(response)
        record['rawResponse']=deepcopy(value)
        from .scene_relations import object_reference_candidates
        from .common_scene_adapter import _nullable_defaults
        for i,item in enumerate(items):
            answer=value.get(f'field_{i}') if isinstance(value,dict) else None
            if isinstance(answer,dict) and answer.get('value') is not None:
                defaults=[]
                _nullable_defaults(answer['value'],item['schema'],defaults,f'field_{i}.value')
                if defaults:record.setdefault('normalizations',[]).extend(defaults)
                # Validate proposals independently so one malformed scene cannot
                # discard a complete proposal for another missing scene.
                if item['path'] == 'beats' and isinstance(answer['value'], list):
                    row_schema = item['schema']['items']
                    valid = []
                    outer_evidence = answer.get('evidence')
                    missing_outer_evidence = 'evidence' not in answer
                    for raw_row in answer['value']:
                        row, row_evidence = _normalize_partial_beat(raw_row, item['context'])
                        if missing_outer_evidence and not row_evidence:
                            continue
                        if not contract_issues(row, row_schema):
                            valid.append(row)
                            if row_evidence and row != raw_row:
                                record.setdefault('normalizations', []).append({
                                    'path':f'beats[{row["card"]}]','reason':'source_backed_partial_beat_shape'})
                            if missing_outer_evidence and not outer_evidence:
                                outer_evidence = row_evidence[:240]
                        else:
                            record.setdefault('fieldRejections', []).append({
                                'path': 'beats', 'card': row.get('card') if isinstance(row, dict) else None,
                                'reason': 'invalid_scene_proposal'})
                    if valid:
                        answer['value'] = valid
                        if missing_outer_evidence:
                            answer['evidence'] = outer_evidence
                        minimum = fields[f'field_{i}']['properties']['value']['minItems']
                        if len(valid) < minimum:
                            fields[f'field_{i}']['properties']['value']['minItems'] = 1
                            record.setdefault('fieldRejections', []).append({
                                'path': 'beats', 'reason': 'incomplete_scene_coverage'})
            if isinstance(answer,dict) and item['path'].endswith('.target') and isinstance(answer.get('value'),str):
                matches=object_reference_candidates(item['context'].get('subjects',[]),answer['value'])
                if len(matches)==1:
                    resolved=next(iter(matches))
                    if resolved!=answer['value']:
                        record.setdefault('normalizations',[]).append({'path':item['path'],'before':answer['value'],'after':resolved})
                        answer['value']=resolved
        field_issues=contract_issues(value,{'type':'object','properties':fields,'required':list(fields),'additionalProperties':False})
        if field_issues:
            record['status']='invalid_partial_response'
            record['fieldIssues']=field_issues
            if not isinstance(value,dict):return {}
        patches={}
        for i,item in enumerate(items):
            answer=value.get(f'field_{i}')
            if contract_issues(answer,fields[f'field_{i}']):
                record.setdefault('fieldRejections',[]).append({'path':item['path'],'reason':'invalid_field_schema'})
                continue
            evidence=answer['evidence']
            if item['path'].endswith('.label') and isinstance(answer['value'],str):
                from ..assets.asset_object_bindings import character_role_terms
                if not character_role_terms(answer['value']) <= character_role_terms(evidence):
                    continue
                if item.get('context',{}).get('issue')=='source_name_and_explicit_role_missing':
                    names={match.group(1).strip() for match in re.finditer(
                        r'(?m)^([^\n:：]{1,30})[:：]\s*["“]',item['context']['source'])}
                    tokens=set(re.findall(r'[^\W_]+',answer['value']))
                    if not any(name in tokens and name in evidence for name in names):
                        record.setdefault('fieldRejections',[]).append({'path':item['path'],
                            'reason':'source_speaker_name_not_preserved','value':answer['value']})
                        continue
            numbers = answer['value'] if isinstance(answer['value'],list) else [answer['value']]
            numeric = [float(v) for v in numbers if type(v) in (int,float)]
            source_numbers = [float(v) for v in re.findall(r'-?[0-9]+(?:\.[0-9]+)?', evidence)]
            if numeric and any(v not in source_numbers for v in numeric):
                continue
            if (answer['confirmed'] is True and evidence.strip() and evidence in item['context'].get('source','')
                    and not contract_issues(answer['value'],item['schema'])):
                patches[item['path']]=deepcopy(answer['value'])
        for group in batches.values():
            if len(group) < 2:
                continue
            paths = [item['path'] for item in group]
            if any(path in patches for path in paths) and not all(path in patches for path in paths):
                for path in paths:
                    patches.pop(path, None)
                record.setdefault('fieldRejections', []).extend(
                    {'path': path, 'reason': 'incomplete_repair_group'} for path in paths)
        record.update(status=('partial' if rejected or field_issues or record.get('fieldRejections')
                              or len(patches)<len(items) else 'completed') if patches else
                      'invalid_partial_response' if field_issues else 'unconfirmed',applied=list(patches))
        return patches
    except (ValueError,TypeError,KeyError,AttributeError,RuntimeError,httpx.HTTPError) as error:
        record.update(status='failed',errorType=type(error).__name__,error=str(error),
                      issues=deepcopy(getattr(error,'issues',[])))
        return {}
    finally:
        record['elapsedMs']=round((time.monotonic()-started)*1000)


def _normalize_partial_beat(row, context):
    """Correct misplaced fields only when the row cites its own source card."""
    if not isinstance(row, dict) or not isinstance(row.get('evidence'), str):
        return row, None
    from .scene_intent import source_scene_sections
    source = context['source']
    cards = dict(zip(context['missingCards'], source_scene_sections(source)))
    card = row.get('card')
    excerpts = [line.strip() for line in row['evidence'].splitlines() if line.strip()]
    if (type(card) is not int or card not in cards or not excerpts
            or not all(line in cards[card]['text'] for line in excerpts)):
        return row, None
    actions = row.get('actions')
    if not isinstance(actions, list) or not all(isinstance(action, dict) for action in actions):
        return row, None
    nested = [action['camera'] for action in actions if 'camera' in action]
    if nested:
        camera = row.get('camera', nested[0])
        if not isinstance(camera, dict) or any(value != camera for value in nested):
            return row, None
        row = {**row, 'camera': camera, 'actions': [
            {key: value for key, value in action.items() if key != 'camera'} for action in actions]}
    row = {key: deepcopy(value) for key, value in row.items() if key != 'evidence'}
    from .scene_relations import object_reference_candidates
    subjects = context.get('subjects') or []

    def reference(value):
        candidates = object_reference_candidates(subjects, value)
        if not candidates and isinstance(value, str):
            compact = re.sub(r'\s+', '', value).casefold()
            candidates = {subject['id'] for subject in subjects
                          if re.sub(r'\s+', '', subject['label']).casefold() == compact}
        return next(iter(candidates)) if len(candidates) == 1 else value

    for action in row['actions']:
        for key in ('subject', 'target', 'releaseTarget'):
            if key in action:
                action[key] = reference(action[key])
    camera = row.get('camera')
    if isinstance(camera, dict) and isinstance(camera.get('focus'), list):
        camera['focus'] = [reference(value) for value in camera['focus']]
    return row, excerpts[0]


def missing_field_items(error, raw, source, schema):
    """Only structurally missing leaf fields qualify; never repair arbitrary paths."""
    items=[]
    for issue in getattr(error,'issues',[]):
        if issue.get('message') not in ('required field missing', 'continuity field conflict'):
            continue
        path=issue.get('path','')
        # Provider completion cannot decide server-owned root transforms.
        if re.fullmatch(r'(?:subjects\[\d+\]|beats\[\d+\]\.actions\[\d+\])\.(?:position|yaw)', path):
            continue
        tokens=re.findall(r'([A-Za-z_][A-Za-z_0-9]*)|\[([0-9]+)\]',path)
        node,spec=raw,schema
        try:
            for offset,(key,index) in enumerate(tokens):
                if key:
                    spec=spec['properties'][key]
                    if offset<len(tokens)-1: node=node[key]
                else:
                    spec=spec['items'];node=node[int(index)]
            # Missing whole objects/lists would effectively request a redesign.
            if spec.get('type')=='object' or (spec.get('type')=='array' and spec.get('items',{}).get('type')=='object'):
                continue
            label=node.get('label','') if isinstance(node,dict) else ''
            excerpt=str(source or '')[:1200]
            numeric = spec.get('type') in ('number','integer') or (spec.get('type')=='array' and spec.get('items',{}).get('type') in ('number','integer'))
            if numeric and not re.search(r'[0-9]',excerpt):
                continue
            related = {key:node[key] for key in ('id','subject','target','action','focus','kind') if key in node} if isinstance(node,dict) else {}
            if issue.get('alternatives'):
                related['conflictingValues'] = issue['alternatives']
            items.append({'path':path,'schema':deepcopy(spec),'context':{'label':label,'source':excerpt,
                'issue':issue['message'],'originalFields':related}})
        except (KeyError,TypeError,IndexError):
            continue
    return items


def apply_field_patches(raw, patches):
    result=deepcopy(raw)
    for path,value in patches.items():
        tokens=re.findall(r'([A-Za-z_][A-Za-z_0-9]*)|\[([0-9]+)\]',path)
        node=result
        for key,index in tokens[:-1]: node=node[key] if key else node[int(index)]
        key,index=tokens[-1]
        if key: node[key]=deepcopy(value)
        else: node[int(index)]=deepcopy(value)
    return result


async def _adapt_structural_fields(request, response, job, *, source, duration, titles=()):
    from .common_scene_adapter import adapt_scene_response
    from .scene_direction import DIRECTION_SCHEMA
    try:
        return adapt_scene_response(response,request=source,duration=duration,titles=titles)
    except (ValueError,TypeError,KeyError,AttributeError) as error:
        trace=getattr(error,'scene_adapter_trace',None)
        if not trace:
            raise
        # Complete the deterministic skeleton first. The same semantic pass below
        # then detects missing source scenes/actions instead of accepting an idle
        # recovery as a finished interpretation or spending a call per schema error.
        from .scene_recovery import recover_scene
        try:
            recovered = None if any(issue.get('message') == 'continuity field conflict'
                                    for issue in getattr(error, 'issues', [])) else recover_scene(
                                        trace['raw'], source=source, duration=duration, titles=titles)
        except (ValueError,TypeError,KeyError,AttributeError):
            recovered=None
        if recovered is not None:
            job.setdefault('designValidation',[]).append({'stage':'python_structural_recovery',
                'error':str(error),'issues':deepcopy(getattr(error,'issues',[])),'recovered':True})
            return recovered
        raw=trace.get('direction') or trace.get('normalized') or trace['raw']
        items=missing_field_items(error,raw,source,DIRECTION_SCHEMA)
        patches=await request_missing_fields(request,job,items,{})
        if not patches:
            raise
        job.setdefault('designValidation', []).append({'stage':'partial_completion',
            'error':str(error), 'issues':deepcopy(getattr(error,'issues',[])), 'recovered':True})
        patched=apply_field_patches(raw,patches)
        try:
            adapted=adapt_scene_response({'structuredContent':patched},request=source,duration=duration,titles=titles)
        except (ValueError,TypeError,KeyError,AttributeError) as error:
            job['sceneAdapterCompletion'].update(applied=[],revalidation={'status':'rejected',
                'issues':deepcopy(getattr(error,'issues',[])),'errorType':type(error).__name__})
            raise
        job['sceneAdapterCompletion']['revalidation']={'status':'accepted','scope':'structural'}
        adapted['raw']=trace['raw']
        adapted['changes']=[*trace['changes'],*adapted['changes'],
                            *[{'path':path,'after':value,'reason':'evidence_backed_model_supplement'}
                              for path,value in patches.items()]]
        return adapted


def semantic_field_items(direction, source, *, sections=None, observed_camera_cards=()):
    """Small existing-field repairs only; no full scene redesign or guessed identity."""
    from .scene_intent import source_scene_sections
    from ..assets.asset_object_bindings import character_role_terms
    items=[]
    if sections is None:
        sections = source_scene_sections(source)
    subjects=direction.get('subjects',[]);ids=[s['id'] for s in subjects]
    from .scene_state import normalize_support_relations, support_graph_issues
    from ..resources.scene_props import scene_support_is_planar
    from .scene_direction import DIRECTION_SCHEMA
    relations=direction.get('relations') or []
    objects={s['id']:s for s in subjects}
    supports,_,repairs=normalize_support_relations(direction,relations,source)
    graph_issues=support_graph_issues(supports)
    recovered=[r['before'] for r in repairs if r['reason']=='source_confirmed_support_direction']
    for index,row in enumerate(relations):
        if row.get('kind')!='supported_by' or row in recovered:
            continue
        target=objects.get(row.get('target'),{})
        reason=graph_issues.get(row.get('subject'))
        if not reason and (target.get('kind')!='prop' or not scene_support_is_planar(target)):
            reason='support_surface_or_direction_unconfirmed'
        if not reason:
            continue
        spec=deepcopy(DIRECTION_SCHEMA['properties']['relations']['items'])
        spec['properties']['kind']['enum']=['supported_by','unsupported']
        spec['properties']['subject']['enum']=ids
        spec['properties']['target']['enum']=ids
        spec['required']=list(spec['properties'])
        items.append({'path':f'relations[{index}]','schema':spec,
                      'context':{'source':str(source)[:1800],'issue':reason,'originalFields':row,
                                 'subjects':[{'id':s['id'],'label':s['label'],'kind':s['kind']} for s in subjects],
                                 'instruction':'Resolve only this support from the source. Use supported_by with the supported object as subject, or unsupported if ambiguous. Preserve the original scope unless contradicted by source.'}})
    source_speakers={match.group(1).strip() for match in re.finditer(r'(?m)^([^\n:：]{1,30})[:：]\s*["“]',source)}
    # Generic translated roles are not missing proper names. Reuse the existing
    # role vocabulary; additional words in a real name still require preservation.
    source_speakers={name for name in source_speakers if not all(
        character_role_terms(token) or token.isdigit() for token in re.findall(r'[^\W_]+',name))}
    for i,subject in enumerate(subjects):
        label=subject.get('label','')
        # Named source speakers require original labels; generic person/role
        # descriptions do not trigger another call on otherwise normal scenes.
        tokens=re.findall(r'[^\W_]+',label)
        identities={subject['id'].casefold(),*(token.casefold() for token in tokens)}
        if (source_speakers and subject.get('kind')=='human' and label and label not in source
                and not any(name.casefold() in identities for name in source_speakers)
                and any(not character_role_terms(token) for token in tokens)
                and re.search(r'[A-Za-z]',label) and not re.search(r'[가-힣]',label)):
            items.append({'path':f'subjects[{i}].label','schema':{'type':'string','maxLength':120},
                'context':{'source':str(source)[:1800],'subjectId':subject['id'],'originalLabel':label,
                           'issue':'source_name_and_explicit_role_missing'}})
    for i,beat in enumerate(direction.get('beats',[])):
        card=beat.get('card');excerpt=sections[card]['text'] if type(card) is int and 0<=card<len(sections) else source
        for n,action in enumerate(beat.get('actions',[])):
            if ((action.get('motion') or {}).get('reference')=='target' and not action.get('target')):
                items.append({'path':f'beats[{i}].actions[{n}].target',
                    'schema':{'type':['string','null'],'enum':[None,*[v for v in ids if v!=action['subject']]]},
                    'context':{'source':str(excerpt)[:1800],'subjectId':action['subject'],
                        'subjects':[{'id':s['id'],'label':s['label']} for s in subjects],
                        'intent':beat.get('intent',''),'issue':'target_relative_movement_without_target'}})
    represented={b.get('card') for b in direction.get('beats',[]) if b.get('actions')} | set(observed_camera_cards)
    missing=[i for i in range(len(sections)) if i not in represented]
    if missing:
        from .scene_direction import DIRECTION_SCHEMA
        from .scene_contract import obj,array
        props=DIRECTION_SCHEMA['properties']['beats']['items']['properties']
        action_props=props['actions']['items']['properties']
        action=obj({k:deepcopy(action_props[k]) for k in
                    ('subject','action','position','yaw','target','role','hand','ownership','releaseTarget')})
        camera=deepcopy(props['camera'])
        camera['required']=list(camera['properties'])
        # A concise missing-beat proposal; Python owns duration/default channels
        # and retains all existing beats without asking the model to repeat them.
        beat=obj({'card':{'type':'integer','enum':missing},'intent':{'type':'string'},
                  'actions':array(action),'camera':camera})
        completed_cards = sorted(card for card in represented if type(card) is int)
        items.append({'path':'beats','schema':{**array(beat),'minItems':len(missing),'maxItems':len(missing)*2},
            'context':{'source':'\n'.join(sections[i]['text'] for i in missing)[:1800],
                'missingCards':missing,'preserveCards':completed_cards,
                'subjects':[{'id':s['id'],'label':s['label'],'position':s.get('position')} for s in subjects],
                'issue':'source_scenes_unrepresented','operation':'append_missing_beats_only'}})
    return items + internal_beat_items(direction,source)


def internal_beat_items(direction, source):
    """Detect bounded execution contradictions, never infer a complete story."""
    from .scene_intent import source_scene_sections
    from .scene_execution_links import _mentions_entity
    from .scene_direction import DIRECTION_SCHEMA
    from .scene_contract import obj,array
    from .scene_relations import source_has_coordinates
    from ..scenario.contract import scene_directive
    sections=source_scene_sections(source);subjects=direction.get('subjects',[])
    objects={s['id']:s for s in subjects};items=[]
    origins={key:s.get('position') for key,s in objects.items()}
    # Only source-owned action/camera paragraphs qualify. Dialogue and sound
    # effects cannot authorize new physical actions or camera cuts.
    for index,beat in enumerate(direction.get('beats',[])):
        card=beat.get('card')
        if not (type(card) is int and 0<=card<len(sections)):continue
        text=sections[card]['text']
        excerpt='\n'.join(line for line in text.splitlines() if line.strip() and not re.search(
            r'^(?:대사|dialogue|음향|sound|사운드)\s*[:：]|["“]',line,re.I))[:1800]
        actions=beat.get('actions',[])
        cameras=[row[1] for line in text.splitlines() if (row:=scene_directive(line)) and row[0]=='camera']
        camera_text=' '.join(cameras)
        sequence=bool(re.search(r'했다가|한\s*뒤|한\s*후|\bthen\b|followed\s+by|(?:앵글|샷|shot|angle)에서',camera_text,re.I))
        camera_ids=[s['id'] for s in subjects if _mentions_entity(camera_text,s)]
        clauses=re.split(r'했다가|한\s*뒤|한\s*후|\bthen\b|followed\s+by|(?:앵글|샷|shot|angle)에서',camera_text,flags=re.I)
        groups=[[s['id'] for s in subjects if _mentions_entity(clause,s)] for clause in clauses if clause.strip()]
        focus_order=groups if len(groups)>=2 and all(len(group)==1 for group in groups) else None
        siblings=[b for b in direction.get('beats',[]) if b.get('card')==card]
        represented=sum(len(b.get('cameraShots') or [b.get('camera')]) for b in siblings)
        if sequence and len(camera_ids)>=2 and represented<2:
            schema=deepcopy(DIRECTION_SCHEMA['properties']['beats']['items']['properties']['cameraShots'])
            camera_schema=schema['items']['properties']['camera']
            camera_schema['properties']={k:v for k,v in camera_schema['properties'].items()
                if k in ('focus','framing','movement','transition','directionEvidence')}
            camera_schema['required']=list(camera_schema['properties'])
            camera_schema['properties']['focus']['type']='array'
            camera_schema['properties']['focus']['minItems']=1
            camera_schema['properties']['focus']['items']={'type':'string','enum':camera_ids}
            items.append({'path':f'beats[{index}].cameraShots','schema':schema,
                'context':{'source':excerpt,'issue':'camera_sequence_incomplete',
                    'subjects':[{'id':key,'label':objects[key]['label']} for key in camera_ids],
                    'focusOrder':focus_order,
                    'operation':'camera_only_sequence',
                    'instruction':'Return the source camera sequence only. Keep action timing unchanged. Weights are relative, not seconds.'}})
        body='\n'.join(line for line in text.splitlines() if not re.search(
            r'^(?:카메라|camera|대사|dialogue|음향|sound|남자|여자)\s*[:：]|["“]',line,re.I)
            and (scene_directive(line) or (None,))[0] not in ('camera','delivery','sound'))
        for n,action in enumerate(actions):
            origin=origins.get(action.get('subject'))
            from .scene_contract import action_channel
            if action_channel(action.get('action'),action.get('bodyPart')) in ('movement','posture'):
                origins[action.get('subject')]=action.get('position')
            target=objects.get(action.get('target'));actor=objects.get(action.get('subject'))
            if action.get('action') in ('reach','hold') and action.get('ownership')!='release' and actor and target and target['kind']=='prop':
                # A plain reach is valid. Ownership completion requires source
                # manipulation evidence in the same physical-action paragraph.
                manipulation=any(_mentions_entity(line,target) and re.search(
                    r'내려놓|놓는다|잡고|쥐고|들고|건네|\b(?:put|place|set|hold|grasp|release)\w*\b|\bhand(?:s|ed|ing)?\s+(?:over|to)\b',line,re.I)
                    and not re.search(r'않|금지|\b(?:not|never|without)\b',line,re.I) for line in body.splitlines())
                acquired=any(a.get('subject')==action['subject'] and a.get('target')==target['id']
                             and a.get('action')=='hold' for b in siblings for a in b.get('actions',[]))
                release_needed=bool(re.search(r'내려놓|놓는다|\b(?:put|place|set|release)\w*\b',body,re.I))
                released=any(a.get('subject')==action['subject'] and a.get('target')==target['id']
                             and a.get('ownership')=='release' and a.get('releaseTarget')
                             for b in siblings for a in b.get('actions',[]))
                if acquired and action.get('action')=='reach':continue
                if manipulation and (not acquired or release_needed and not released):
                    operation=obj({'action':{'type':'string','enum':['hold']},
                        'hand':{'type':'string','enum':[action.get('hand') or 'right']},
                        'ownership':{'type':'string','enum':['keep','release']},
                        'releaseTarget':{'type':['string','null'],'enum':[None,*[s['id'] for s in subjects if s['kind']=='prop' and s['id']!=target['id']]]}})
                    items.append({'path':f'beats[{index}].actions[{n}]','schema':{**array(operation),'minItems':1,'maxItems':2},
                        'context':{'source':excerpt,'issue':'prop_manipulation_incomplete','operation':'expand_prop_action',
                            'subjectId':action['subject'],'prop':target['id'],
                            'supports':[{'id':s['id'],'label':s['label']} for s in subjects if s['kind']=='prop' and s['id']!=target['id']],
                            'instruction':'Only add source-supported acquisition and release. Keep the original reach; release needs its support ID. If ownership/order is ambiguous return unconfirmed.'}})
            motion=action.get('motion') or {}
            if action.get('action') not in ('move','walk','run'):continue
            if (action['action'] in ('walk', 'run') and not motion.get('reference') and not action.get('target')
                    and origin and action.get('position') and action['position'][:2] == origin[:2]
                    and re.search(r'걸어[가간갔갈]|달려[가간갔갈]|\b(?:walk|run)(?:s|ing)?\s+(?:to|towards?)\b', body, re.I)):
                items.append({'path':f'beats[{index}].actions[{n}].motion','repairable':False,
                    'context':{'source':excerpt,'issue':'movement_destination_unresolved',
                               'subjectId':action['subject'],'sourceCard':beat.get('card'),'travelAction':action['action']}})
            if motion.get('reference')!='absolute':continue
            position=action.get('position')
            if not origin or not position or position[:2]!=origin[:2] or not motion.get('distance') or source_has_coordinates(motion.get('evidence'),position,source):continue
            ids=[key for key in objects if key!=action['subject']]
            schema=obj({'target':{'type':'string','enum':ids},'motion':obj({
                'reference':{'type':'string','enum':['target']},'distance':{'type':['number','null'],'minimum':0},
                'evidence':{'type':'string'},'mode':{'type':['string','null'],'enum':[None,'approach','follow']}})})
            items.append({'path':f'beats[{index}].actions[{n}].motion','schema':schema,
                'context':{'source':excerpt,'issue':'movement_destination_unresolved','operation':'resolve_movement_target',
                    'subjectId':action['subject'],'subjects':[{'id':key,'label':objects[key]['label']} for key in ids],
                    'instruction':'Resolve only a source-named registered destination. Never invent distance or position. Distance=null unless explicitly stated. No matching object means unconfirmed.'}})
    return items


def semantic_completion_handoff(direction, source, *, sections=None, observed_camera_cards=(), measured_travel=()):
    """Keep unresolved source intent distinct from measured previs implementation."""
    from .scene_intent import source_scene_sections
    rows=[]
    if sections is None:
        sections = source_scene_sections(source)
    for item in semantic_field_items(direction, source, sections=sections,
                                     observed_camera_cards=observed_camera_cards):
        context=item['context']
        if context.get('travelAction') and any(row.get('trajectoryStatus') == 'verified'
                and not row.get('target') and row.get('sourceCard') == context.get('sourceCard')
                and row.get('subject') == context.get('subjectId') and row.get('action') == context['travelAction']
                for row in measured_travel):
            continue
        row={'path':item['path'],'reason':context['issue'],
             'completionTarget':'final_video_model','implementation':'not_implemented_in_previs',
             'sourceQuote':context['source']}
        if context.get('operation') in ('expand_prop_action','camera_only_sequence','resolve_movement_target'):
            row.update(severity='core',completionTarget='previs_semantic_repair',
                       delegationAllowed=False)
        if context.get('missingCards') is not None:row['sourceCards']=context['missingCards'][:]
        if context.get('missingCards'):
            # Completion payload limits must not truncate final-model source intent.
            row['sourceQuote']='\n'.join(sections[card]['text'] for card in context['missingCards'])
        elif context['issue']=='source_name_and_explicit_role_missing':
            row['sourceQuote']='\n'.join(match.group(0) for match in re.finditer(
                r'(?m)^[^\n:：]{1,30}[:：]\s*(?:"[^"\n]*"|“[^”]*”)',source))
        if context.get('subjectId'):row['subjects']=[context['subjectId']]
        if context.get('originalLabel'):row['originalLabel']=context['originalLabel']
        rows.append(row)
    return rows


def _source_gesture_tracks(section, actors, start, end, card):
    """Recover simple, positive gestures with a deterministically identified actor."""
    from ..scenario.contract import mask_dialogue, scene_directive

    aliases = {
        actor['id']: r'(?<![\w])' + r'\s*'.join(map(re.escape, actor['label'].split()))
        for actor in actors if actor['label'].strip()
    }

    def actor_ids(text):
        return [ident for ident, pattern in aliases.items()
                if re.search(pattern + r'(?:은|는|이|가|도)(?![\w])', text, re.I)]

    tracks = {}
    for line in mask_dialogue(section).splitlines():
        directive = scene_directive(re.sub(r'^\s*[-*]\s+', '', line))
        if not directive or directive[0] != 'action':
            continue
        for sentence in re.split(r'[.!?。;]+', directive[1]):
            ids = []
            for clause in re.split(r'[,，]|(?:고|며)\s+(?=\S)', sentence):
                named = actor_ids(clause)
                if named:
                    ids = named
                elif len(actors) == 2 and re.search(r'두\s*사람(?:은|이|모두)?|둘\s*다', clause):
                    ids = [actor['id'] for actor in actors]
                if re.search(r'금지|않|말라|(?:^|\s)안\s|하려다|시늉|척|것처럼', clause):
                    continue
                action = next((action for pattern, action in (
                    (r'손(?:을|을\s*가볍게)?\s*흔들(?:고|며|다|어|었다|면서|\b)|손을\s*흔든', 'wave'),
                    (r'박수(?:를)?\s*(?:친|치)', 'clap'),
                    (r'(?:고개|허리)를\s*(?:숙여\s*인사|굽혀\s*인사)', 'bow'),
                ) if re.search(pattern, clause)), None)
                if not action or not ids or (len(named) > 1):
                    continue
                for actor in actors:
                    if actor['id'] in ids and actor['id'] not in tracks:
                        tracks[actor['id']] = {'subject': actor['id'], 'action': action, 'channel': 'gesture',
                            'position': actor['position'][:], 'yaw': actor['yaw'], 'target': None,
                            'start': start, 'end': end, 'sourceCard': card}
    return list(tracks.values())


def reserve_source_scene_windows(adapted,source,duration, *, sections=None):
    """Reserve missing intervals and approximate only explicitly supported gestures.

    Authored beats remain incomplete, so partial execution does not certify
    other actions, contact, or state transitions in the reserved intervals.
    """
    from .scene_intent import (
        source_scene_sections, source_quote_match, source_timing_windows, _camera_source_lines,
        _source_camera_focus, _source_camera_framing, _source_camera_movement,
    )
    from .scene_contract import SCENE_SCHEMA, validate_scene
    if sections is None:
        sections = source_scene_sections(source)
    direction=adapted['direction'];execution=deepcopy(adapted['execution'])
    represented={s.get('sourceCard') for s in execution['scenes']}
    missing=set(range(len(sections)))-represented
    if not sections or not missing or len(sections)>40 or duration/len(sections)<1/24:return adapted
    if any(type(card) is not int or not 0<=card<len(sections) for card in represented):return adapted
    # Use the same proportional clock as the authored plan for complete source
    # timelines. Partial or gapped timelines remain unresolved.
    explicit=[s.get('range') for s in sections]
    if any(explicit):
        timing = source_timing_windows(sections, duration)
        if not timing:return adapted
        windows = [row['interval'] for row in timing]
        if any(end-start < 1/24 for start,end in windows):return adapted
    else:
        fixed={};weights={}
        for b in direction['beats']:
            card=b.get('card')
            if b.get('seconds') is not None:fixed[card]=fixed.get(card,0)+b['seconds']
            else:weights[card]=weights.get(card,0)+b.get('weight',1)
        # Mixed fixed/flexible beats in one card cannot safely be re-timed here.
        if set(fixed)&set(weights):return adapted
        mean=sum(weights.values())/len(weights) if weights else 1
        for card in missing:weights[card]=mean
        remaining=duration-sum(fixed.values());total=sum(weights.values())
        lengths=[fixed.get(i,remaining*weights.get(i,0)/total if total else 0) for i in range(len(sections))]
        if any(t<1/24 for t in lengths):return adapted
        windows=[];at=0
        for length in lengths:windows.append([at,at+length]);at+=length
    objects={s['id']:s for s in execution['subjects']}
    def source_camera(card,base):
        camera=deepcopy(base)
        facts=[r for r in direction.get('requirements',[]) if r.get('kind')=='camera'
            and source_quote_match(r.get('sourceQuote'),sections[card]['text'])
            and r.get('value') in ('full','medium','wide','close')]
        if len(facts)==1:
            fact=facts[0];focus=fact.get('subjects') or []
            if focus and all(i in objects for i in focus):
                camera.update(framing=fact['value'],focus=list(dict.fromkeys(focus)))
                camera.pop('directionPolicy',None)
        return camera
    scenes=[]
    approximations = []
    actors = [subject for subject in objects.values() if subject['kind'] == 'human']
    track_limit = SCENE_SCHEMA['properties']['tracks']['maxItems']
    for card,(start,end) in enumerate(windows):
        old=[s for s in execution['scenes'] if s.get('sourceCard')==card]
        if old:
            a,b=old[0]['start'],old[-1]['end'];scale=(end-start)/(b-a)
            for row in [*old,*[t for t in execution['tracks'] if t.get('sourceCard')==card]]:
                row['start']=start+(row['start']-a)*scale;row['end']=start+(row['end']-a)*scale
            for row in old:
                # Restore a source-backed full/wide environment without adding
                # an action partner to a close-up or replacing a solo focus.
                corrected=source_camera(card,row['camera'])
                if (row['camera'].get('framing') in ('full','wide') and corrected['framing']==row['camera']['framing']
                        and set(row['camera'].get('focus') or [])<=set(corrected.get('focus') or [])):
                    row['camera']=corrected
            scenes.extend(old)
        else:
            camera=source_camera(card,scenes[-1]['camera'] if scenes else execution['scenes'][0]['camera'])
            camera['movement']='locked';camera['transition']='continuous'
            section = sections[card]['text']
            local_camera = _camera_source_lines(section)
            if len(local_camera) == 1:
                line = local_camera[0]
                framing = _source_camera_framing(line)
                focus = _source_camera_focus(line, section, list(objects.values()))
                if framing:
                    camera['framing'] = framing
                if focus:
                    camera['focus'] = focus
                    camera.pop('directionPolicy', None)
                movement = _source_camera_movement(line)
                if movement in ('locked', 'push', 'pull'):
                    camera['movement'] = movement
            additions = _source_gesture_tracks(section, actors, start, end, card)
            if additions and len(execution['tracks']) + len(additions) <= track_limit:
                execution['tracks'].extend(additions)
                approximations.extend({'sourceCard': card, 'subject': track['subject'], 'action': track['action']}
                                      for track in additions)
            scenes.append({'title':sections[card]['heading'][:120],
                'description':'Partially implemented source interval: '+sections[card]['heading'] if additions
                              else 'Unimplemented source interval: '+sections[card]['heading'],
                'start':start,'end':end,'camera':camera,'sourceCard':card})
    execution['scenes']=scenes
    validate_scene(execution,duration)
    result={**adapted,'execution':execution,'adjustments':[*adapted['adjustments'],
        {'reason':'reserved_unimplemented_source_windows','sourceCards':sorted(missing),
         'windows':windows,'implementation':'partial' if approximations else 'not_implemented_in_previs',
         'recoveredGestures':approximations,'inventedActions':0}]}
    return result


def required_event_completion_items(direction, expected, sections):
    """Ask the existing patch call for source-proven actions with one possible beat."""
    from .scene_contract import ACTIONS, array, obj
    from .scene_intent import source_quote_match

    subjects = {row['id'] for row in direction.get('subjects', ())}
    beats = direction.get('beats', ())
    items = {}
    for event in expected:
        card, actor, target = (event.get(key) for key in ('sourceCard', 'actor', 'target'))
        actions = [action for action in (event.get('acceptableActions') or [event.get('action')])
                   if action in ACTIONS and action != 'idle']
        if (type(card) is not int or not 0 <= card < len(sections) or actor not in subjects
                or target is not None and target not in subjects or not actions
                or not source_quote_match(event.get('sourceQuote'), sections[card]['text'])):
            continue
        slots = [(index, beat) for index, beat in enumerate(beats) if beat.get('card') == card]
        if len(slots) != 1:
            continue
        index, beat = slots[0]
        if any(row.get('subject') == actor and row.get('action') in actions
               and (target is None or row.get('target') == target) for row in beat.get('actions', ())):
            continue
        path = f'beats[{index}].actions'
        context = items.setdefault(path, {'source': sections[card]['text'][:1800],
                                          'operation': 'append_required_events',
                                          'issue': 'source_event_action_unrepresented', 'events': []})
        context['events'].append({'eventId': event['eventId'], 'sourceQuote': event['sourceQuote'],
                                  'subject': actor, 'target': target, 'actions': actions})
    schema = array(obj({'eventId': {'type': 'string'}, 'action': {'type': 'string'}}))
    return [{'path': path, 'schema': {**schema, 'maxItems': len(context['events'])}, 'context': context}
            for path, context in items.items()]


async def adapt_with_completion(request, response, job, *, source, duration, titles=()):
    from .scene_intent import source_scene_sections
    sections = job.get('scenarioSourceCards') if not job.get('baseSnapshot') else None
    sections = sections or source_scene_sections(source)
    adapted=await _adapt_structural_fields(request,response,job,source=source,duration=duration,titles=titles)
    items=semantic_field_items(adapted['direction'],source,sections=sections)
    used_paths = {item['path'] for item in items}
    if 'beats' not in used_paths:
        items.extend(item for item in required_event_completion_items(
            adapted['direction'], (job.get('eventStateDesign') or {}).get('expected', ()), sections)
                     if item['path'] not in used_paths)
    from ..resources.scene_motion import EXPRESSION_ACTIONS
    for change in adapted['changes']:
        if change.get('reason') != 'expression_unresolved' or not isinstance(change.get('before'), str):
            continue
        cards = change.get('sourceCards', [])
        excerpt = sections[cards[0]]['text'] if cards and 0 <= cards[0] < len(sections) else ''
        if excerpt:
            items.append({'path': change['path'], 'schema': {'type': 'string', 'enum': list(EXPRESSION_ACTIONS)},
                          'context': {'source': excerpt[:1800], 'subjectId': change.get('subject'),
                                      'issue': 'unmapped_expression', 'originalExpression': change['before'],
                                      'instruction': 'Map only a supported expression backed by this source.'}})
    if not items:
        job['semanticFinalization'] = {'status': 'no_semantic_issues',
                                       'aiCalls': job.get('sceneAdapterCompletion', {}).get('used', 0),
                                       'remainingIssues': []}
        return adapted
    # Same single partial-completion budget as structural repair, all detected
    # semantic fields together; no retries per issue and no normal-path call.
    job['semanticFinalization']={'issues':[{'path':i['path'],'reason':i['context']['issue']} for i in items],
                                'status':'unresolved','aiCalls':0,
                                'remainingIssues':semantic_completion_handoff(adapted['direction'],source,sections=sections)}
    patches=await request_missing_fields(request,job,items,{})
    job['semanticFinalization']['aiCalls']=job.get('sceneAdapterCompletion',{}).get('used',0)
    if not patches:return reserve_source_scene_windows(adapted,source,duration,sections=sections)
    # Expand small proposals into existing fields; never replace healthy actions
    # or ask the model to repeat entire beats. Descending indices avoid shifts.
    expanded=deepcopy(adapted['direction'])
    special=set()
    for item in reversed(items):
        path=item['path'];operation=item['context'].get('operation')
        if path in patches and operation == 'append_required_events':
            special.add(path)
            index = int(re.search(r'\[(\d+)\]', path)[1])
            expected = {row['eventId']: row for row in item['context']['events']}
            seen = set()
            for row in patches[path]:
                event = expected.get(row['eventId'])
                if not event or row['eventId'] in seen or row['action'] not in event['actions']:
                    job['sceneAdapterCompletion'].setdefault('fieldRejections', []).append(
                        {'path': path, 'reason': 'source_event_action_out_of_scope'})
                    continue
                seen.add(row['eventId'])
                expanded['beats'][index]['actions'].append({
                    'action': row['action'], 'subject': event['subject'], 'target': event['target'],
                    'role': 'performer', 'position': None, 'yaw': None,
                    'eventIds': [row['eventId']]})
            if not seen:
                patches.pop(path)
            continue
        if path not in patches or operation not in ('expand_prop_action','resolve_movement_target'):continue
        special.add(path)
        indices=[int(i) for i in re.findall(r'\[(\d+)\]',path)]
        beat=expanded['beats'][indices[0]];old=beat['actions'][indices[1]];proposal=patches[path]
        if operation=='expand_prop_action':
            if (old['action']=='reach' and proposal[0]['ownership']!='keep' or any(p['ownership']=='release' and not p.get('releaseTarget') for p in proposal)
                    or any(p['ownership']=='keep' and p.get('releaseTarget') for p in proposal)):
                job['sceneAdapterCompletion'].setdefault('fieldRejections',[]).append({'path':path,'reason':'invalid_acquisition_release_order'})
                patches.pop(path)
                continue
            beat['actions'][indices[1]:indices[1]+1]=[deepcopy(old),*[dict(deepcopy(old),**p) for p in proposal]]
        else:
            motion=proposal['motion'];distance=motion.get('distance');evidence=motion.get('evidence','')
            amounts=[float(v) for v in re.findall(r'(?<![\d.])(\d+(?:\.\d+)?)\s*(?:m\b|미터)',evidence,re.I)]
            if evidence not in item['context']['source'] or distance is not None and distance not in amounts:
                patches.pop(path)
                job['sceneAdapterCompletion'].setdefault('fieldRejections',[]).append({'path':path,'reason':'movement_distance_not_source_backed'})
                continue
            old.update(target=proposal['target'],motion=deepcopy(motion))
    for item in items:
        path=item['path']
        if path in patches and item['context'].get('operation')=='camera_only_sequence':
            index=int(re.search(r'\[(\d+)\]',path)[1])
            parent=expanded['beats'][index]['camera']
            focus=[shot['camera'].get('focus') for shot in patches[path]]
            if (len({tuple(group or []) for group in focus})<2 or
                    item['context'].get('focusOrder') and focus!=item['context']['focusOrder']):
                patches.pop(path)
                job['sceneAdapterCompletion'].setdefault('fieldRejections',[]).append({'path':path,'reason':'camera_source_order_not_preserved'})
                continue
            patches[path]=[{**shot,'camera':{**deepcopy(parent),**shot['camera']}} for shot in patches[path]]
    ordinary={k:v for k,v in patches.items() if k not in special}
    expanded=apply_field_patches(expanded,{k:v for k,v in ordinary.items() if k!='beats'})
    if 'beats' in patches:
        missing=next(i['context']['missingCards'] for i in items if i['path']=='beats')
        extra=patches['beats']
        covered = {beat['card'] for beat in extra}
        if not covered or not covered <= set(missing):
            patches.pop('beats')
        else:
            completed=[]
            counts={card:sum(b['card']==card for b in extra) for card in missing}
            flexible_cards={}
            for beat in expanded['beats']:
                if beat.get('seconds') is None:
                    card=beat.get('card')
                    flexible_cards[card]=flexible_cards.get(card,0)+beat.get('weight',1)
            default_weight=sum(flexible_cards.values())/len(flexible_cards) if flexible_cards else 1
            for beat in extra:
                card=beat['card'];window=sections[card].get('range')
                seconds=(window[1]-window[0])/counts[card] if window else None
                completed.append({**beat,'purpose':'performance','weight':default_weight/counts[card],'seconds':seconds,
                                  'timingEvidence':sections[card]['timingEvidence'] if window else None})
            retained=[b for b in expanded['beats'] if b.get('actions') or b.get('card') not in covered]
            expanded['beats']=sorted([*retained,*completed],key=lambda b:b['card'])
            patches['beats']=deepcopy(expanded['beats'])
    try:
        # Reuse the same local recovery boundary as the first adaptation. A
        # pre-existing root conflict must not discard unrelated camera fixes.
        # The shared completion budget is already used, so this cannot trigger
        # another external completion call.
        repaired=await _adapt_structural_fields(request,{'structuredContent':expanded},job,
                                              source=source,duration=duration,titles=titles)
    except (ValueError,TypeError,KeyError,AttributeError) as error:
        job['sceneAdapterCompletion']['applied']=[]
        job['sceneAdapterCompletion']['revalidation']={'status':'rejected',
            'issues':deepcopy(getattr(error,'issues',[])),'errorType':type(error).__name__}
        job['semanticFinalization'].update(status='repair_rejected',errorType=type(error).__name__,
            issuesAfterRepair=deepcopy(getattr(error,'issues',[])))
        return reserve_source_scene_windows(adapted,source,duration,sections=sections)
    repaired['raw']=adapted['raw']
    if adapted.get('errors'):
        repaired['errors']=[*deepcopy(adapted['errors']),*[e for e in repaired.get('errors',[]) if e not in adapted['errors']]]
    repaired['changes']=[*adapted['changes'],*repaired['changes'],
        *[{'path':p,'after':v,'reason':'source_backed_semantic_completion'} for p,v in patches.items()]]
    remaining=semantic_field_items(repaired['direction'],source,sections=sections)
    remaining.extend(required_event_completion_items(
        repaired['direction'], (job.get('eventStateDesign') or {}).get('expected', ()), sections))
    execution_issues=repaired.get('executionRecoveryIssues') or []
    job['sceneAdapterCompletion']['applied']=list(patches)
    job['sceneAdapterCompletion']['revalidation']={'status':'remaining_issues' if remaining or execution_issues else 'accepted',
        'remainingPaths':[i['path'] for i in remaining],'executionIssues':deepcopy(execution_issues)}
    job['semanticFinalization'].update(status='repaired' if not remaining and not execution_issues else 'partial',
        repairedPaths=list(patches),remaining=[i['path'] for i in remaining],
        remainingIssues=semantic_completion_handoff(repaired['direction'],source,sections=sections))
    if execution_issues:
        job['semanticFinalization']['remainingIssues'].append({'path':'execution','reason':'execution_direction_unresolved',
            'severity':'core','implementation':'not_implemented_in_previs','completionTarget':'previs_semantic_repair',
            'delegationAllowed':False,'issues':deepcopy(execution_issues)})
    return reserve_source_scene_windows(repaired,source,duration,sections=sections)
