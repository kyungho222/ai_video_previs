"""The model-independent boundary between authored responses and executable scenes."""
from copy import deepcopy
from ai_video.video_higgsfield_jutsu.python_backend.contracts.canonical_scene import (
    normalize_scene,
    normalize_schema_fields,
    CanonicalSceneError,
)
from ai_video.video_higgsfield_jutsu.python_backend.previs.planning.scene_response_adapter import extract_scene_object
from ai_video.video_higgsfield_jutsu.python_backend.previs.planning.scene_direction import compile_direction
from ai_video.video_higgsfield_jutsu.python_backend.contracts.scene_contract import validate_scene
from ai_video.video_higgsfield_jutsu.python_backend.previs.planning.scene_intent import prepare_authored_direction
from ai_video.video_higgsfield_jutsu.python_backend.previs.planning.scene_correction import correct_scene
from ai_video.video_higgsfield_jutsu.python_backend.previs.planning.scene_relations import (
    prepare_initial_contacts,
    reconcile_relations,
    derive_movement_limits,
    RelationError,
)
from ai_video.video_higgsfield_jutsu.python_backend.previs.planning.scene_state import (
    normalize_support_relations,
    resolve_scene_state,
)
from ai_video.video_higgsfield_jutsu.python_backend.previs.planning.object_union import merge_requested_props
from ai_video.video_higgsfield_jutsu.python_backend.previs.planning.scene_reference_adapter import repair_scene_references, require_scene_references

CONVENTIONS = {'positionAxes':['x','y','z'], 'sizeAxes':['width','depth','height'],
               'positionUnits':'metres', 'humanPositionAnchor':'feet',
               'propPositionAnchor':'base', 'gestureTargetAnchor':'separate_from_root'}


def adapt_saved_camera_revision(job):
    """A camera-only edit reuses the executed cast, state and timelines verbatim."""
    from ai_video.video_higgsfield_jutsu.python_backend.previs.planning.scene_revision import camera_edit_fields,reuse_subject_geometry
    from ai_video.video_higgsfield_jutsu.python_backend.contracts.scene_contract import execution_scene
    baseline=job.get('baseSnapshot') or {};changes=camera_edit_fields(job.get('request'))
    execution=baseline.get('sceneDesign');authored=baseline.get('sceneDirection')
    if not changes or not isinstance(execution,dict) or not execution.get('scenes') or not isinstance(authored,dict) or not authored.get('beats'):return None
    original_duration=max(s['end'] for s in execution['scenes'])
    if abs(original_duration-job['duration'])>1e-6:return None
    design=deepcopy(execution);direction=deepcopy(authored)
    for shot in design['scenes']:
        shot['camera'].update({k:v for k,v in changes.items() if k!='directionEvidence'})
        if 'framing' in changes:shot['camera'].pop('minimumOccupancyRequired',None)
        if 'lens' in changes:shot['camera'].update(lensRequired=True,numericConstraintEvidence=job['request'])
    for beat in direction['beats']:beat['camera'].update(deepcopy(changes))
    altered=set(changes)
    direction['requirements']=[r for r in direction.get('requirements') or [] if not (r.get('kind')=='camera' and
        (('framing' in altered and r.get('value') in ('wide','full','medium','close')) or
         ('movement' in altered and r.get('value') in ('locked','push','pull','track','pan','orbit'))))]
    defaults={s['id']:s for s in direction['subjects']}
    proposals=[deepcopy(defaults.get(s['id'],s)) for s in design['subjects']]
    design['subjects'],reuse=reuse_subject_geometry(proposals,execution,design['scenes'][0]['camera'])
    for before,after in zip(execution['subjects'],design['subjects']):
        for field in ('heldBy','heldHand'):
            if field in before:after[field]=deepcopy(before[field])
    try:validate_scene(design,job['duration'])
    except (ValueError,TypeError):design,repairs=execution_scene(design,job['duration'],request=job['request']);reuse['numericRepairs']=repairs
    # Remeasure placement/relationships in the regular execution path; no new
    # actor pose or action is generated to accommodate this camera edit.
    return {'version':1,'execution':design,'direction':direction,'normalized':direction,
        'changes':[{'reason':'python_camera_revision','fields':deepcopy(changes)}], 'adjustments':[],
        'conventions':deepcopy(CONVENTIONS),'referenceIntegrity':{'changes':[],'unresolved':[],'deferredExpressions':[],'aiCalls':0},
        'executionCompletion':{'changes':[],'unresolved':[],'deferredExpressions':[],'aiCalls':0}, 'geometryReuse':reuse}


async def adapt_semantic_scenario(request_model, job, context):
    """Reuse stored meaning; request only unresolved edit fields, never a full scene."""
    import json
    from ai_video.video_higgsfield_jutsu.python_backend.scenario.production_plan import (
        prepare_semantic_plan, semantic_direction, semantic_camera, restore_source_dialogue, PLAN_SCHEMA,
        normalize_semantic_candidate,
    )
    from ai_video.video_higgsfield_jutsu.python_backend.previs.planning.scene_adapter_completion import request_missing_fields, apply_field_patches
    previous = ((job.get('baseSnapshot') or {}).get('semanticConversion') or {}).get('effectivePlan')
    latest = job.get('generationRequest', job.get('request', '') if job.get('baseSnapshot') else '')
    prepared_context=deepcopy(context)
    prepared_context['plan'],semantic_normalization=normalize_semantic_candidate(
        context.get('plan'),source=job.get('scenePrompt') or job.get('request') or '',
        registered_assets=job.get('assets') or [], validate_references=False)
    # Reference validation is mandatory before compilation. Use the existing
    # shared supplement only for unresolved leaves, never fabricate an actor.
    unresolved = semantic_normalization['referenceIntegrity']['unresolved']
    ref_items = []
    core_items = deepcopy(job.get('semanticRepairItems') or [])
    adding_objects = any(r.get('path') == 'objects' for r in core_items)
    if unresolved:
        if any(row['reason'] != 'unknown_object_reference' for row in unresolved):
            job['semanticConversion'] = {'status':'unresolved_identity','unresolved':deepcopy(unresolved),
                                         'sourceNormalization':semantic_normalization}
            raise ValueError('의미 설계의 식별자 무결성 오류: '+str(unresolved))
        source = str(latest or job.get('scenePrompt') or job.get('request') or '')[:1200]
        identifiers = semantic_normalization['referenceIntegrity']['objectIds']
        for path in dict.fromkeys(row['path'] for row in unresolved):
            if adding_objects:
                # The new object may satisfy this exact received ID. Do not
                # rebind its actions to an unrelated existing actor.
                continue
            spec = {'type':'string','enum':identifiers}
            if path.endswith(('.subjects', '.holding')):
                spec = {'type':'array','items':spec}
            ref_items.append({'path':path,'schema':spec,'context':{
                'source':source,'unresolved':[r for r in unresolved if r['path']==path],
                'objects':[{k:o.get(k) for k in ('id','label','kind')} for o in prepared_context['plan']['objects']]}})
    from ai_video.video_higgsfield_jutsu.python_backend.previs.planning.scene_adapter_completion import complete_semantic_checks
    plan, audit = prepare_semantic_plan(prepared_context, latest=latest, previous=previous)
    audit['aiCalls'] = (job.get('sceneAdapterCompletion') or {}).get('used', 0)
    if job.get('semanticIntegrityRecovery'):
        audit['integrityRecovery'] = deepcopy(job['semanticIntegrityRecovery'])
    audit['sourceNormalization']=semantic_normalization
    audit['relationAuthority']=[{'subject':r.get('subject'),'target':r.get('target'),
        'classification':'inferred_optional' if r.get('source')=='inferred' else 'declared_explicit_requires_source_validation',
        'executionConfirmed':False} for r in plan.get('relations',[])]
    if not job.get('baseSnapshot'):
        plan,audit['sourceDialogue']=restore_source_dialogue(plan,job.get('scenePrompt') or job.get('request') or '',job['duration'])
    job['semanticConversion'] = audit
    edits = audit['unresolved'][:]
    combined_items = [*core_items,*ref_items]
    pending = await complete_semantic_checks(request_model,job,plan,extra_items=combined_items,collect_only=True)
    check_pending = bool(pending)
    if edits:
        from ai_video.video_higgsfield_jutsu.python_backend.previs.planning.scene_revision import scoped_revision_context
        source = '\n'.join(dict.fromkeys(edit['source'] for edit in edits))
        projection={'subjects':deepcopy(plan['objects']), 'relations':deepcopy(plan['relations']),
            'beats':[{'actions':segment.get('actions') or [],'camera':{'focus':(segment.get('camera') or {}).get('subjects') or []}} for segment in plan['segments']]}
        _,scope=scoped_revision_context(projection,source)
        explicit={edit['segment'] for edit in edits if edit.get('segment') is not None}
        indices=sorted(explicit) if len(explicit)==len(edits) else scope['selectedBeats'] if scope['scoped'] else list(range(len(plan['segments'])))
        selected=[plan['segments'][i] for i in indices if i<len(plan['segments'])]
        selected_ids={row['id'] for row in selected}
        object_ids=set(scope['objectIds']) if scope['scoped'] else {row['id'] for row in plan['objects']}
        audit['revisionScope']={**scope,'selectedSegmentIds':sorted(selected_ids)}
        # One compact semantic patch collection, not repeated full execution schemas.
        from ai_video.video_higgsfield_jutsu.python_backend.scenario.structured_meaning import is_structured,structured_plan_schema
        segment_schema = (structured_plan_schema() if is_structured(plan) else PLAN_SCHEMA)['properties']['segments']['items']['properties']
        properties = {'segmentId': {'type': 'string'}}
        for field in ('actions', 'camera', 'stateChanges'):
            spec = deepcopy(segment_schema[field]); spec['type'] = [spec['type'], 'null']
            properties[field] = spec
        patch_schema = {'type':'array','items':{'type':'object','properties':properties,
                        'required':list(properties),'additionalProperties':False}}
        items = [{'path': 'edits', 'schema': patch_schema, 'context': {
            'source': source, 'selectedSegmentIds':sorted(selected_ids),
            'segments': [{k: row.get(k) for k in ('id','intent','actions','camera','stateChanges')} for row in selected],
            'objects': [{k: row.get(k) for k in ('id','label','kind','initialState')} for row in plan['objects'] if row['id'] in object_ids],
            'rule': 'Apply only the latest edits to existing segment IDs. Return null for unchanged fields. Do not change objects, identities or unrelated state.'}}]
        pending.extend(items)
    patches = {}
    if pending:
        patches = await request_missing_fields(request_model,job,pending,audit)
        audit['aiCalls'] = (job.get('sceneAdapterCompletion') or {}).get('used',0)
        if check_pending:
            try:
                plan = await complete_semantic_checks(request_model,job,plan,extra_items=combined_items,patches=patches)
                audit['integrityRecovery'] = deepcopy(job.get('semanticIntegrityRecovery'))
            except ValueError:
                audit['status'] = 'unresolved_identity' if ref_items else 'unresolved_requirements'
                raise
    if edits:
        if not patches:
            audit['status'] = 'unresolved_latest_request'
            raise ValueError('최신 수정의 의미를 확정할 수 없습니다. 기존 의미 설계는 보존했고 전체 재설계는 요청하지 않았습니다.')
        proposed = patches.get('edits') or []
        known = {row['id']: i for i,row in enumerate(plan['segments'])}
        if not proposed or any(row['segmentId'] not in selected_ids for row in proposed) or len({row['segmentId'] for row in proposed}) != len(proposed):
            audit['status'] = 'incomplete_semantic_patch'
            raise ValueError('최신 수정의 부분 보완이 완성되지 않았습니다. 기존 설계로 덮어 실행하지 않았습니다.')
        field_patches = {f"segments[{known[row['segmentId']]}].{field}": row[field]
                         for row in proposed for field in ('actions','camera','stateChanges') if row[field] is not None}
        if not field_patches:
            raise ValueError('최신 수정에 적용할 의미 변경값이 없습니다. 원본 설계는 보존했습니다.')
        plan = apply_field_patches(plan, field_patches)
        audit['unresolved'] = []
        audit['semanticPatches'] = deepcopy(field_patches)
    original_camera=semantic_camera((((context.get('plan') or {}).get('segments') or [{}])[0]).get('camera'))
    direction = semantic_direction(plan, audit, baseline=(job.get('baseSnapshot') or {}).get('sceneDesign'),reference_camera=original_camera)
    if audit['unresolved']:
        # Exact labels/IDs were already resolved in Python. Ask only about the
        # remaining reference leaves, sharing the same one-call edit budget.
        identifiers = [row['id'] for row in plan['objects']]
        items = []
        source = str(latest or job.get('scenePrompt') or job.get('request') or plan.get('description') or '')[:1200]
        for issue in audit['unresolved']:
            if issue['kind'] == 'camera_reference':
                path = f"segments[{issue['segment']}].camera.subjects"
                spec = {'type':'array','items':{'type':'string','enum':identifiers},'minItems':1}
                items.append({'path':path,'schema':spec,'context':{'source':source,'segment':plan['segments'][issue['segment']], 'objects':plan['objects']}})
            elif issue['kind'] == 'action_reference':
                segment = issue['segment']
                for index, action in enumerate(plan['segments'][segment]['actions']):
                    if action != issue['action']: continue
                    for field in ('subject','target'):
                        if action.get(field) and action[field] not in identifiers and action[field] != 'camera':
                            items.append({'path':f'segments[{segment}].actions[{index}].{field}',
                                'schema':{'type':'string','enum':identifiers},
                                'context':{'source':source,'action':action,'objects':plan['objects']}})
        patches = await request_missing_fields(request_model,job,items,audit)
        audit['aiCalls'] = (job.get('sceneAdapterCompletion') or {}).get('used',0)
        if patches:
            prior = deepcopy(audit)
            plan = apply_field_patches(plan, patches)
            audit.update(unresolved=[], relations=[], dialogue=[], deferredExpressions=[], changes=[])
            audit['referenceRepair'] = {'before':prior['unresolved'],'patches':deepcopy(patches)}
            direction = semantic_direction(plan,audit,baseline=(job.get('baseSnapshot') or {}).get('sceneDesign'),reference_camera=original_camera)
            audit['changes'][:0] = prior['changes']
        if audit['unresolved']:
            audit['status'] = 'unresolved_identity'
            raise ValueError('의미 설계의 객체·소품·촬영 대상 참조를 확정할 수 없습니다: ' + json.dumps(audit['unresolved'], ensure_ascii=False))
    source = '\n'.join([str(job.get('scenePrompt') or job.get('request') or ''),
                        str(latest or ''),
                        plan.get('description') or '',
                        *(str(segment.get('intent') or '') for segment in plan['segments']),
                        *(str((segment.get('camera') or {}).get('direction') or '') for segment in plan['segments']),
                        *(str(r.get('meaning') or '') for r in plan.get('relations') or []),
                        *(str(change) for segment in plan['segments'] for change in segment.get('stateChanges') or [])])
    try:
        adapted = adapt_scene_response({'structuredContent': direction}, request=source, duration=job['duration'], assets=job.get('assets') or (), origin='python_semantic_compiler')
    except (ValueError,TypeError,KeyError,AttributeError) as error:
        from ai_video.video_higgsfield_jutsu.python_backend.previs.planning.scene_recovery import recover_scene
        audit['executionRecovery'] = {'error':str(error), 'aiCalls':0, 'status':'attempted'}
        adapted = recover_scene(direction,source=source,duration=job['duration'])
        audit['executionRecovery']['status'] = 'python_recovered'
    execution = adapted['execution']
    # The semantic camera names its actual subjects, independently of who speaks.
    for scene in execution['scenes']:
        index = scene.get('sourceBeat', 0)
        scene['camera']['focus'] = audit['focus'][min(index, len(audit['focus'])-1)][:]
    for track in execution['tracks']:
        if track['action'] == 'sit' and {'segment':track.get('sourceBeat',0),'objectId':track['subject']} in audit['initialPostureSegments']:
            track['initialPosture'] = True
    validate_scene(execution, job['duration'])
    audit.update(status='compiled', executionConfirmed=False, objectCount=len(execution['subjects']), segmentCount=len(execution['scenes']))
    adapted['executionCompletion']['deferredExpressions'].extend(deepcopy(audit['deferredExpressions']))
    from ai_video.video_higgsfield_jutsu.python_backend.contracts.scene_contract import action_channel
    audit['executionCapabilities']={'owner':'python','executionConfirmed':False,
        'components':[{'kind':name,'policy':policy} for name,policy in (
            ('layout','catalog_size_and_minimum_spacing'),('state','initial_state_plus_explicit_changes'),
            ('actions','existing_action_channels'),('relations','source_review_and_relation_adapter'),
            ('time','contiguous_server_duration'),('camera','evaluated_bounds_and_framing_policy'))],
        'actionChannels':sorted({action_channel(track['action']) for track in execution['tracks']}),
        'deferred':deepcopy(audit['deferredExpressions']),
        'validationScopes':['execution_integrity','source_intent','proxy_quality']}
    from ai_video.video_higgsfield_jutsu.python_backend.assets.asset_object_bindings import semantic_asset_bindings
    audit['assetBindings']=semantic_asset_bindings(plan,job.get('assets') or [],audit['objectIds'])
    return adapted


def _nullable_defaults(value, schema, changes, path=''):
    if isinstance(value,dict):
        for key,spec in schema.get('properties',{}).items():
            child=path+'.'+key if path else key
            kind=spec.get('type')
            if key not in value and key in schema.get('required',[]) and isinstance(kind,list) and 'null' in kind:
                value[key]=None
                changes.append({'path':child,'after':None,'reason':'nullable_field_unspecified'})
            elif key in value:
                _nullable_defaults(value[key],spec,changes,child)
    elif isinstance(value,list) and isinstance(schema.get('items'),dict):
        for index,item in enumerate(value):
            _nullable_defaults(item,schema['items'],changes,f'{path}[{index}]')


def _named_axes(value):
    result, changes = deepcopy(value), []
    def convert(row, field, names, path):
        if not isinstance(row, dict) or not isinstance(row.get(field), dict):
            return
        source=row[field]
        if set(source) != set(names):
            raise CanonicalSceneError(path+'.'+field+': 명시적 좌표 축이 누락되거나 중복됐습니다.')
        row[field]=[source[key] for key in names]
        changes.append({'path':path+'.'+field,'before':deepcopy(source),'after':row[field][:],
                        'reason':'explicit_named_axes'})
    if isinstance(result,dict):
        for i,subject in enumerate(result.get('subjects',[]) if isinstance(result.get('subjects'),list) else []):
            convert(subject,'size',('width','depth','height'),f'subjects[{i}]')
            convert(subject,'position',('x','y','z'),f'subjects[{i}]')
        for i,beat in enumerate(result.get('beats',[]) if isinstance(result.get('beats'),list) else []):
            for j,action in enumerate(beat.get('actions',[]) if isinstance(beat,dict) and isinstance(beat.get('actions'),list) else []):
                convert(action,'position',('x','y','z'),f'beats[{i}].actions[{j}]')
    return result, changes


def adapt_scene_response(response, *, request, duration, titles=(), assets=(), origin='model_candidate'):
    raw=deepcopy(extract_scene_object(response))
    changes, normalized_changes, adjustments = [], [], []
    normalized = direction = None
    try:
        from ai_video.video_higgsfield_jutsu.python_backend.previs.planning.scene_recovery import complete_execution_fields
        spelled,spelling=normalize_schema_fields(raw)
        completed, completion=complete_execution_fields(spelled,source=request,duration=duration,assets=assets)
        if origin != 'model_candidate':
            from ai_video.video_higgsfield_jutsu.python_backend.previs.planning.scene_recovery import candidate_value_sources
            completion['valueSources']=candidate_value_sources(raw,completed,completion['changes'],origin=origin)
        named, changes=_named_axes(completed)
        changes[:0]=spelling+completion['changes']
        from ai_video.video_higgsfield_jutsu.python_backend.previs.planning.relationship_adapter import review_source_relations
        reviewed,relation_meaning=review_source_relations(named.get('relations',[]),request,
            {row.get('id'):row for row in named.get('subjects',[]) if isinstance(row,dict)})
        if 'relations' in named:named['relations']=reviewed
        adjustments.extend(relation_meaning['changes'])
        referenced, references=repair_scene_references(named)
        adjustments.extend(references['changes'])
        references['relationMeaning']=relation_meaning
        require_scene_references(references)
        named=referenced
        from ai_video.video_higgsfield_jutsu.python_backend.previs.planning.scene_direction import DIRECTION_SCHEMA
        normalized, normalized_changes=normalize_scene(named, request=request)
        _nullable_defaults(normalized,DIRECTION_SCHEMA,normalized_changes)
        from ai_video.video_higgsfield_jutsu.python_backend.previs.planning.motion_evidence import recover_motion_sources
        normalized,recovered_motion=recover_motion_sources(normalized,duration)
        normalized_changes.extend(recovered_motion['changes'])
        direction, authored_adjustments=prepare_authored_direction(normalized, request)
        adjustments.extend(authored_adjustments)
        execution=compile_direction(direction,duration,titles,adjustments=adjustments)
        # Keep numeric evidence separate from angle evidence, so source lens
        # declarations cannot accidentally authorize an inferred camera angle.
        import re
        for change in completion['changes']:
            match=re.fullmatch(r'beats\[(\d+)\]\.camera\.lens',change.get('path',''))
            if match and change.get('reason')=='source_explicit_lens':
                for shot in execution.get('scenes',[]):
                    if shot.get('sourceBeat')==int(match[1]):
                        shot['camera']['numericConstraintEvidence']=change['sourceQuote']
    except (ValueError,TypeError,KeyError,AttributeError) as error:
        error.scene_adapter_trace = {'version':1, 'raw':raw, 'normalized':normalized,
                                     'direction':direction,'changes':changes+normalized_changes,
                                     'adjustments':adjustments, 'referenceIntegrity':locals().get('references')}
        raise
    return {'version':1, 'raw':raw, 'normalized':normalized, 'direction':direction,
            'execution':execution, 'changes':changes+normalized_changes,
            'adjustments':adjustments, 'conventions':deepcopy(CONVENTIONS), 'referenceIntegrity':references, 'executionCompletion':completion, 'relationMeaning':relation_meaning}


def prepare_scene_execution(design, *, relations, request, limits=None, revision_request=None):
    # The AI returns a complete revised scene. Do not resurrect its removals
    # from historical nouns or reapply superseded source constraints.
    effective_request=request if revision_request is None else revision_request
    from ai_video.video_higgsfield_jutsu.python_backend.previs.planning.relationship_plan import RELATION_KINDS, compile_relationship_plan
    referenced=deepcopy(design)
    referenced['relations']=deepcopy(relations)
    design,references=repair_scene_references(referenced)
    require_scene_references(references)
    authored_relations=design.pop('relations')
    from ai_video.video_higgsfield_jutsu.python_backend.previs.planning.relationship_adapter import normalize_scene_semantics, apply_semantic_proxies
    duration=max((s['end'] for s in design.get('scenes',[])),default=0)
    design,authored_relations,preflight=normalize_scene_semantics(design,authored_relations,effective_request,duration)
    # Structural ambiguity must not feed support/coordinate correction.
    checked,check=compile_relationship_plan(design,authored_relations,limits=limits)
    structural=[i for i in check['issues'] if i['kind'] in {
        'competing_relationship_parents','relationship_pose_conflict','relationship_interval_conflict',
        'relationship_cycle','invalid_relationship_reference','invalid_relationship_interval',
        'invalid_relationship_offset','relationship_offset_reference_unresolved'}]
    preflight['issues']=structural
    if structural:
        checked['relationshipPlan']['issues']=structural
        return dict(version=1,execution=checked,beforeCorrection=deepcopy(design),objects={},
                    correction={'relationshipPreflight':preflight,'referenceIntegrity':references},relationQuality={'status':'blocked'},
                    sceneState={'warnings':deepcopy(structural)},unresolved=deepcopy(structural),
                    conventions=deepcopy(CONVENTIONS))
    relations=authored_relations
    relations=[r for r in relations if r.get('kind') not in RELATION_KINDS or r.get('kind')=='supported_by']
    from ai_video.video_higgsfield_jutsu.python_backend.previs.planning.motion_evidence import recover_motion_sources
    duration=max((s['end'] for s in design.get('scenes',[])),default=0)
    design,recovered_motion=recover_motion_sources(design,duration)
    execution, objects=merge_requested_props(effective_request,design)
    for relation in (objects.get('initialStates') or {}).get('relations',[]):
        pair=(relation['subject'],relation['target'])
        if not any((r.get('subject'),r.get('target'))==pair for r in relations):
            relations.append(deepcopy(relation));authored_relations.append(deepcopy(relation))
    execution, environment_supports=repair_scene_references(execution)
    require_scene_references(environment_supports)
    if objects['skipped']:
        raise RelationError('필수 객체 수가 씬 한도를 초과합니다: '+str(objects['skipped']))
    before=deepcopy(execution)
    from ai_video.video_higgsfield_jutsu.python_backend.previs.motion.scene_interactions import (
        filter_pair_relations,
        prepare_interactions,
    )
    relations, omitted_relations=filter_pair_relations(execution,relations)
    from ai_video.video_higgsfield_jutsu.python_backend.previs.planning.scene_state import verify_camera_constraints
    execution, camera_constraints=verify_camera_constraints(execution,effective_request)
    execution, correction=correct_scene(execution)
    correction['cameraConstraintClassification']=camera_constraints
    execution=apply_semantic_proxies(execution,preflight)
    correction['semanticRelations']=preflight
    correction['relationshipPreflight']=preflight
    correction['environmentSupports']={key:references[key]+environment_supports[key] for key in ('changes','unresolved')}
    correction['environmentSupports']['aiCalls']=0
    correction['referenceIntegrity']={key:references[key]+environment_supports[key]+(deepcopy(preflight.get('deferredExpressions',[])) if key=='deferredExpressions' else []) for key in ('changes','unresolved','deferredExpressions')}
    correction['referenceIntegrity']['deferredExpressions'].extend(deepcopy((objects.get('initialStates') or {}).get('deferredExpressions',[])))
    correction['referenceIntegrity']['aiCalls']=0
    from ai_video.video_higgsfield_jutsu.python_backend.previs.planning.scene_background import prevent_background_intrusions
    execution, background_placement=prevent_background_intrusions(execution,relations)
    correction['backgroundPlacement']=background_placement
    execution, relations, contacts=prepare_initial_contacts(execution,relations,effective_request)
    correction['initialContact']=contacts
    from ai_video.video_higgsfield_jutsu.python_backend.previs.planning.scene_state import recover_generated_supports
    relations,generated_supports=recover_generated_supports(execution,relations,objects['added'],effective_request)
    correction['generatedSupports']=generated_supports
    authored_relations.extend(deepcopy(generated_supports['relations']))
    supports, spatial, support_changes=normalize_support_relations(execution,relations,effective_request)
    from ai_video.video_higgsfield_jutsu.python_backend.previs.motion.spatial_motion import FOLLOW, SEPARATE
    moving={t['subject'] for t in execution['tracks'] if t['action'] in ('move','walk','run')}
    deferred=[]
    if FOLLOW.search(effective_request) and not SEPARATE.search(effective_request):
        deferred=[r for r in spatial if r.get('subject') in moving and r.get('target') in moving
                  and r.get('kind') in ('behind','in_front_of') and r.get('scope')=='entire']
        spatial=[r for r in spatial if r not in deferred]
    subjects={s['id']:s for s in execution['subjects']}
    unresolved, usable_supports=[],[]
    generated={row['id'] for row in objects['added']}
    from ai_video.video_higgsfield_jutsu.python_backend.previs.resources.scene_props import (
        CATALOG,
        scene_prop_parts,
    )
    for relation in supports:
        target=subjects.get(relation.get('target'))
        size=target.get('size') if target else None
        known_surface=bool(target and any(scene_prop_parts(target.get('label'))==CATALOG[key][1]
                           for key in ('stage','table','chair','sofa','bench','bed','road')))
        if (target and ((target['id'] in generated and not known_surface) or
                (isinstance(size,list) and len(size)==3 and size[2]>2*min(size[:2])))):
            unresolved.append({'stage':'support_geometry','subject':relation.get('subject'),
                               'target':target['id'],'size':deepcopy(size),
                               'reason':'support_axes_or_placeholder_geometry_unconfirmed'})
        else:
            usable_supports.append(relation)
    relation_base=deepcopy(execution)
    try:
        execution, relation_quality=reconcile_relations(execution,spatial,
            limits=derive_movement_limits(effective_request,execution) if limits is None else limits)
    except RelationError as error:
        relation_quality={'status':'warning','error':str(error),'corrections':[]}
        unresolved.append({'stage':'relations','message':str(error)})
    execution, state=resolve_scene_state(execution,usable_supports)
    from ai_video.video_higgsfield_jutsu.python_backend.previs.motion.actor_scene_constraints import reconcile_actor_motion
    execution,actor_motion=reconcile_actor_motion(execution,relation_base,effective_request)
    correction['actorMotion']=actor_motion
    from ai_video.video_higgsfield_jutsu.python_backend.previs.motion.actor_object_actions import compile_actor_objects
    execution, interactions=prepare_interactions(execution,effective_request)
    execution, actor_actions=compile_actor_objects(execution,effective_request)
    # Final coordinate corrections precede binding immutable environments/paths.
    from ai_video.video_higgsfield_jutsu.python_backend.previs.motion.vehicle_roads import prepare_vehicle_roads
    execution,road_geometry=prepare_vehicle_roads(execution,usable_supports,effective_request)
    correction['vehicleRoads']=road_geometry
    relation_quality['deferredPathRelations']=deferred
    if execution.get('motionGraph'):
        execution['motionGraph']['requestedRelations']=[{'subject':r['subject'] if r['kind']=='behind' else r['target'],
            'target':r['target'] if r['kind']=='behind' else r['subject'],'kind':'follow','minGap':.05} for r in deferred]
        execution,state=resolve_scene_state(execution,usable_supports)
    interactions['omittedRelations']=omitted_relations
    interactions['objectActions']=actor_actions
    correction['interactions']=interactions
    state['relationNormalization']=support_changes
    state['warnings'].extend(unresolved)
    state['warnings'].extend(interactions['warnings'])
    state['warnings'].extend(actor_actions['warnings'])
    state['warnings'].extend(road_geometry['warnings'])
    state['warnings'].extend(environment_supports['unresolved'])
    state['objectActions']=actor_actions
    state['unresolvedSupports']=[deepcopy(r) for r in supports if r not in usable_supports]
    execution,relationships=compile_relationship_plan(execution,authored_relations,
        limits=derive_movement_limits(effective_request,execution) if limits is None else limits)
    correction['relationships']=relationships
    from ai_video.video_higgsfield_jutsu.python_backend.previs.resources.overlap_motion import repair_scene_overlaps
    overlap_limits=derive_movement_limits(effective_request,execution) if limits is None else limits
    execution,overlap=repair_scene_overlaps(execution,relations=authored_relations,limits=overlap_limits)
    execution.setdefault('overlapPlan',{}).update(limits=deepcopy(overlap_limits),relations=deepcopy(authored_relations))
    correction['overlapRecovery']=overlap
    state['warnings'].extend(overlap['unresolved'])
    correction['motionRecovery']=recovered_motion
    from ai_video.video_higgsfield_jutsu.python_backend.previs.planning.scene_relations import build_dependency_graph
    correction['dependencies']=build_dependency_graph(execution,authored_relations)
    correction['processingOrder']=[{'stage':i,'name':name,'status':'completed' if i<7 else 'pending_execution' if i==7 else 'not_needed'} for i,name in enumerate(('format_normalization','reference_integrity','semantic_relations','spatial_correction','representation_simplification','dependency_recalculation','blender_validation','partial_recovery','minimal_previs'),1)]
    state['warnings'].extend(relationships['issues'])
    state['warnings'].extend(recovered_motion['unresolved'])
    return {'version':1,'execution':execution,'beforeCorrection':before,'objects':objects,
            'correction':correction,'relationQuality':relation_quality,'sceneState':state,
            'unresolved':deepcopy(state['warnings']),
            'conventions':deepcopy(CONVENTIONS)}
def accept_overlap_execution(job, design, runtime):
    """Persist only a validated repair of this scene, retaining original input."""
    report = runtime.get('overlapRecovery') or {}
    repaired = report.get('executionPlan')
    if repaired is None:
        return design
    if report.get('verified') is not True or report.get('frames', 0) < int(job['duration'] * 24):
        raise ValueError('Overlap repair lacks evaluated execution evidence')
    if {s['id'] for s in repaired.get('subjects', [])} != {s['id'] for s in design['subjects']}:
        raise ValueError('Overlap repair changed the object inventory')
    from ai_video.video_higgsfield_jutsu.python_backend.contracts.scene_contract import validate_scene
    validated = validate_scene(deepcopy(repaired), job['duration'])
    job.setdefault('sceneExecutionDesignBeforeOverlap', deepcopy(design))
    job['sceneExecutionDesign'] = validated
    return validated

