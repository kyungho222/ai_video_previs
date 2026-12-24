"""Local, audited recovery of imperfect scene data without another model call."""
from copy import deepcopy
import re
from .contract_validation import contract_issues
from .scene_direction import DIRECTION_SCHEMA, direction_candidate, compile_direction
from .scene_contract import execution_scene, validate_scene, SceneValidationError
from .scene_intent import prepare_authored_direction
from .common_scene_adapter import CONVENTIONS, _named_axes, complete_authored_execution_values
from .canonical_scene import normalize_scene


def recover_scene(raw, *, source, duration, titles=(), skip_overlapping_actions=False,
                  defer_occupied_hands=False, partial_execution=False):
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
    changes, errors = [], contract_issues(raw, DIRECTION_SCHEMA)
    defaults = {'movement':'locked', 'framing':'full', 'transition':'continuous', 'scope':'all',
                'role':'performer', 'action':'idle', 'kind':'prop', 'shape':'box',
                'purpose':'performance', 'weight':1, 'elevation':10, 'size':[1,1,1],
                'position':[0,0,0], 'color':[.5,.5,.5], 'background':[.12,.14,.18]}

    def repair(value, schema, path='', key=''):
        kind = schema.get('type')
        if kind == 'object' or (key == 'motion' and isinstance(value, dict)
                                and value.get('reference') in ('absolute', 'target')):
            row = value if isinstance(value, dict) else {}
            props = schema['properties']
            result = {k:(deepcopy(row[k]) if not path and k=='initialOwnership' and k in row else
                         repair(row.get(k), spec, path+'.'+k if path else k, k))
                      for k,spec in props.items() if k in row or k in schema.get('required', [])}
        elif kind == 'array' and isinstance(value, list) and schema.get('items',{}).get('type') == 'object':
            result = [repair(v, schema['items'], f'{path}[{i}]') for i,v in enumerate(value[:schema.get('maxItems',160)])
                      if isinstance(v, dict)]
        elif not contract_issues(value, schema):
            return deepcopy(value)
        else:
            types = kind if isinstance(kind, list) else [kind]
            if 'null' in types:
                result = None
            elif key == 'kind' and path.startswith('subjects[') and isinstance(value,str) and value.casefold() in ('person','object'):
                result={'person':'human','object':'prop'}[value.casefold()]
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
        if result != value:
            changes.append({'path':path, 'before':deepcopy(value), 'after':deepcopy(result),
                            'reason':'local_execution_recovery',
                            **({'allowedValues':schema['enum'][:]} if 'enum' in schema else {})})
        return result

    candidate = deepcopy(raw)
    try:
        candidate, named_changes = _named_axes(candidate)
        changes.extend(named_changes)
        candidate, normalized_changes = normalize_scene(candidate,request=source)
        changes.extend(normalized_changes)
        conflicted_beats = {int(change['path'].split('[', 1)[1].split(']', 1)[0])
                           for change in normalized_changes if change['reason'] == 'continuity_field_conflict'}
        for index in sorted(conflicted_beats):
            continuity = candidate['beats'][index].pop('continuity', None)
            changes.append({'path': f'beats[{index}].continuity', 'before': continuity,
                            'after': None, 'reason': 'unverified_continuity_deferred'})
    except (ValueError, TypeError, KeyError, AttributeError) as error:
        if getattr(error, 'invalid_physical_size', False):
            raise  # A zero-size reference must not become a fabricated physical actor.
        errors.append({'path':'normalization', 'message':str(error)})
    # Ownership-backed relation aliases must reach the existing semantic
    # repair before generic schema defaults can erase their meaning.
    changes.extend(complete_authored_execution_values(candidate, source=source, recover_invalid=True))
    from .scene_relations import repair_authored_destinations
    try:
        candidate,semantic_changes=repair_authored_destinations(candidate,source)
        changes.extend(semantic_changes)
    except (ValueError,TypeError,KeyError,AttributeError) as error:
        errors.append({'path':'source_backed_recovery','message':str(error)})
    if partial_execution:
        for index, beat in enumerate(candidate.get('beats', ())):
            continuity = beat.get('continuity') if isinstance(beat, dict) else None
            if not isinstance(continuity, dict) or not isinstance(continuity.get('heldAfter'), list):
                continue
            retained = []
            for slot, state in enumerate(continuity['heldAfter']):
                quote = state.get('sourceQuote') if isinstance(state, dict) else None
                if isinstance(quote, str) and quote.strip() and quote in source:
                    retained.append(state)
                else:
                    changes.append({'path': f'beats[{index}].continuity.heldAfter[{slot}]',
                                    'reason': 'unverified_continuity_deferred', 'status': 'deferred',
                                    'before': deepcopy(state), 'after': None})
            continuity['heldAfter'] = retained
    candidate = repair(candidate, DIRECTION_SCHEMA)
    if partial_execution:
        from .scene_ownership import normalize_previs_prop_actions
        changes.extend(normalize_previs_prop_actions(candidate, source))
    if not candidate.get('beats'):
        raise ValueError('유효한 동작·장면 구간이 없어 장면 복구 불가')
    candidate, adjustments = prepare_authored_direction(candidate, source, duration=duration)
    candidate,destination_changes=repair_authored_destinations(candidate,source)
    adjustments.extend(destination_changes)
    direction_executable=True;execution_issues=[]
    try:
        design = compile_direction(candidate,duration,titles,adjustments=adjustments,source=source)
    except SceneValidationError as error:
        direction_executable=False;execution_issues=deepcopy(error.issues)
        errors.extend(error.issues)
        if skip_overlapping_actions:
            paths = sorted({
                (int(match[1]), int(match[2]))
                for row in error.issues if row.get('kind') == 'action_channel_overlap'
                and (match := re.fullmatch(r'beats\[(\d+)\]\.actions\[(\d+)\]\.subject', row['path']))
            }, reverse=True)
            if partial_execution:
                # A redundant preparatory grip should not displace the actual use.
                from .scene_contract import action_channel

                reordered = set()
                for beat_index, action_index in paths:
                    beat = candidate['beats'][beat_index]
                    action = beat['actions'][action_index]
                    if action['action'] in ('open_door', 'close_door', 'drink'):
                        preparatory = [i for i, earlier in enumerate(beat['actions'][:action_index])
                                       if earlier['subject'] == action['subject']
                                       and action_channel(earlier['action'], earlier.get('bodyPart')) == 'gesture'
                                       and earlier['action'] in ('hold', 'grab_overhead', 'close_book', 'wear_bag')]
                        if preparatory:
                            action_index = preparatory[-1]
                    reordered.add((beat_index, action_index))
                paths = sorted(reordered, reverse=True)
            for beat_index, action_index in paths:
                beat = candidate['beats'][beat_index]
                action = beat['actions'].pop(action_index)
                if action.get('action') == 'hold' and action in beat['actions'][:action_index]:
                    changes.append({'path': f'beats[{beat_index}].actions[{action_index}]',
                                    'reason': 'duplicate_hold_removed'})
                    continue
                changes.append({'path': f'beats[{beat_index}].actions[{action_index}]',
                                'reason': 'overlapping_action_skipped', 'status': 'deferred',
                                'sourceCards': [beat['card']], 'originalAction': action})
        execution = direction_candidate(candidate, duration, adjustments=adjustments, source_text=source)
        try:
            design, repairs = execution_scene(execution, duration, request=source)
        except SceneValidationError as track_error:
            execution = getattr(track_error, 'execution_candidate', None)
            if execution is None:
                raise
            if partial_execution:
                design = salvage_execution_rows(execution, duration, track_error, changes)
                return {'version':1, 'raw':deepcopy(raw), 'normalized':candidate, 'direction':candidate,
                        'execution':design, 'changes':changes, 'adjustments':adjustments,
                        'conventions':deepcopy(CONVENTIONS), 'errors':[*errors, *track_error.issues],
                        'directionExecutable':False,'executionRecoveryIssues':execution_issues}
            reference_fields = {'target', 'interactionTarget', 'releaseTarget'}
            affected = {}
            for issue in track_error.issues:
                match = re.fullmatch(r'tracks\[(\d+)\]\.([A-Za-z]+)', issue.get('path', ''))
                if not match or (match[2] not in reference_fields
                                 and not (defer_occupied_hands and match[2] == 'hand'
                                          and issue.get('kind') == 'occupied_hand')
                                 and not (skip_overlapping_actions and match[2] == 'motion'
                                          and issue['message'].startswith('object physics requires a prop'))):
                    raise
                affected.setdefault(int(match[1]), []).append(issue)
            kinds = {row['id']: row['kind'] for row in execution['subjects']}
            patched = deepcopy(execution)
            skipped = set()
            for slot, issues in affected.items():
                original = execution['tracks'][slot]
                motion_only = all(row['path'].endswith('.motion') for row in issues)
                if (motion_only and original['action'] == 'throw_arm' and kinds.get(original['subject']) == 'human'
                        and kinds.get(original.get('target')) == 'prop'):
                    # A valid throwing gesture can run without an unverified object trajectory.
                    patched['tracks'][slot].pop('motion', None)
                    reason = 'unverified_throw_trajectory'
                else:
                    skipped.add(slot)
                    if any(row.get('kind') == 'occupied_hand' for row in issues):
                        reason = 'occupied_hand_action_deferred'
                    else:
                        reason = 'unverified_track_physics' if motion_only else 'unverified_track_reference'
                changes.append({'path': f'tracks[{slot}]', 'reason': reason,
                                'sourceCards': [original['sourceCard']] if original.get('sourceCard') is not None else [],
                                'originalAction': deepcopy(original),
                                'issues': deepcopy(issues), 'status': 'deferred'})
            if not affected or (not defer_occupied_hands and len(skipped) >= len(execution['tracks'])):
                raise
            patched['tracks'] = [row for slot, row in enumerate(patched['tracks']) if slot not in skipped]
            design = validate_scene(patched, duration)
            repairs = track_error.execution_repairs
        changes.extend({'path':'execution','reason':r} for r in repairs)
    return {'version':1, 'raw':deepcopy(raw), 'normalized':candidate, 'direction':candidate,
            'execution':design, 'changes':changes, 'adjustments':adjustments,
            'conventions':deepcopy(CONVENTIONS), 'errors':errors,
            'directionExecutable':direction_executable,'executionRecoveryIssues':execution_issues}


def salvage_execution_rows(execution, duration, failure, changes):
    """Remove only invalid executable rows, then let validation find broken dependencies."""
    design = deepcopy(execution)
    collections = {
        'tracks': ('tracks',), 'initialOwnership': ('initialOwnership',),
        'appearanceDefaults': ('appearanceDefaults',), 'attachments': ('executionLinks', 'attachments'),
        'contacts': ('executionLinks', 'contacts'),
    }
    while True:
        affected = {}
        for issue in failure.issues:
            match = re.match(r'(tracks|initialOwnership|appearanceDefaults|executionLinks\.(attachments|contacts))\[(\d+)\]', issue['path'])
            if not match:
                continue
            collection = match[2] or match[1]
            affected.setdefault((collection, int(match[3])), []).append(issue)
        if not affected:
            raise failure
        for (collection, index), issues in sorted(affected.items(), reverse=True):
            rows = design
            for key in collections[collection]:
                rows = rows[key]
            original = rows.pop(index)
            changes.append({'path': issues[0]['path'], 'reason': 'invalid_execution_item_skipped',
                            'status': 'deferred', 'sourceCards': [original['sourceCard']]
                            if original.get('sourceCard') is not None else [],
                            'originalAction': original, 'issues': deepcopy(issues)})
        try:
            return validate_scene(design, duration)
        except SceneValidationError as next_failure:
            failure = next_failure


def fallback_previs_scene(job, *, prefer_existing=True):
    """Use an existing valid execution or a bounded proxy without another AI call.

    Original direction, relationships and unsupported actions remain job-owned
    evidence, never a claim that the proxy implemented the requested scene.
    """
    import math
    import re
    from .scene_contract import validate_scene, legacy_plan
    from .object_union import build_object_registry
    prior = job.get('previsFallback') or {}
    if prior.get('used'):
        if prefer_existing or prior.get('mode') == 'minimal':
            raise RuntimeError('최소 프리비즈 대체는 이미 실행했습니다.')
        job.setdefault('previsFallbackHistory', []).append(deepcopy(prior))
    source=job.get('scenePrompt') or job.get('request','')
    original={key:deepcopy(job.get(key)) for key in ('sceneDirection','sceneDesign','plan','sceneAdapter','sceneState')}
    candidates=[job.get('sceneDesign'),(job.get('baseSnapshot') or {}).get('sceneDesign')] if prefer_existing else []
    design=None
    for candidate in candidates:
        if not isinstance(candidate,dict):continue
        try:validated=validate_scene(deepcopy(candidate),job['duration'])
        except (ValueError,TypeError,KeyError,AttributeError):continue
        design=validated;break
    mode='existing' if design is not None else 'minimal'
    recovered=None;candidate_attempts=[]
    if design is None and prefer_existing:
        seen=[]
        for candidate in (job.get('lastSceneDirectionCandidate'),job.get('sceneDirection'),job.get('rawSceneDirection')):
            if not isinstance(candidate,dict) or candidate in seen:continue
            seen.append(candidate)
            try:
                recovered=recover_scene(
                    candidate, source=source, duration=job['duration'], titles=job.get('scenarioTitles') or (),
                    skip_overlapping_actions=True, defer_occupied_hands=True,
                    partial_execution=bool(job.get('previsPartialExecution')),
                )
            except (ValueError,TypeError,KeyError,AttributeError) as error:
                candidate_attempts.append({'status':'failed','errorType':type(error).__name__,
                    'issues':deepcopy(getattr(error,'issues',[])),'message':str(error)})
                continue
            design=recovered['execution'];mode='recovered'
            candidate_attempts.append({'status':'recovered','changes':deepcopy(recovered['changes']),
                                      'adjustments':deepcopy(recovered['adjustments'])})
            break
    if design is None:
        registry=job.get('objectRegistry') or build_object_registry(source, confirmed_cast=job.get('previsCast', ()))
        raw=job.get('rawSceneDirection') or job.get('sceneDirection') or {}
        rows=raw.get('subjects',[]) if isinstance(raw,dict) else []
        rows=[row for row in rows if isinstance(row,dict)] if isinstance(rows,list) else []
        registered=[row for row in registry.get('objects',[]) if isinstance(row,dict) and row.get('required',True)]
        subject_handoff = any(w.get('stage') == 'subject_handoff' for w in job.get('pythonValidationWarnings', []))
        entries = registered if subject_handoff else registered or rows
        def vector(value,default,low,high):
            return [min(high,max(low,v)) if type(v) in (int,float) and math.isfinite(v) else default[i]
                    for i,v in enumerate(value if isinstance(value,list) and len(value)==3 else default)]
        subjects=[];used=set();occupied=[]
        for index,entry in enumerate(entries[:24]):
            ident=entry.get('id')
            if not isinstance(ident,str) or not re.fullmatch(r'[A-Za-z][A-Za-z0-9_]{0,47}',ident) or ident in used:
                ident=f'proxy_{index+1}'
            used.add(ident)
            row=next((r for r in rows if r.get('id')==entry.get('id')),entry)
            kind=entry.get('kind') if entry.get('kind') in ('human','prop','bird','quadruped') else 'prop'
            position=vector(row.get('position'),[(index-(len(entries[:24])-1)/2)*2,0,0],-40,40)
            position[2]=max(0,position[2])
            # Only separate coincident roots; preserve other known placements.
            while any(abs(position[0]-x)<1.5 and abs(position[1]-y)<1 for x,y in occupied):
                if position[0]+2<=40:position[0]+=2
                else:position[0]=-40;position[1]=min(40,position[1]+2)
            occupied.append(position[:2])
            subjects.append({'id':ident,'label':str(entry.get('label') or ident)[:120],'kind':kind,
                'shape':'box','color':vector(row.get('color'),[.4,.5,.7],0,1),
                'size':[1,1,1],'position':position,'yaw':0})
        if not subjects:
            subjects=[{'id':'unresolved_scene','label':'장면 미확정 대역','kind':'prop','shape':'box',
                       'color':[.4,.5,.7],'size':[1,1,1],'position':[0,0,0],'yaw':0}]
        ids=[row['id'] for row in subjects]
        minimal={'description':source[:8000] or '미확정 장면의 최소 프리비즈', 'subjects':subjects,
            'background':[.12,.14,.18],'tracks':[],
            'scenes':[{'title':'최소 프리비즈','description':source[:4000] or '미구현 내용은 최종 영상에 위임',
                       'start':0,'end':job['duration'],
                       'camera':{'focus':ids,'framing':'wide','movement':'locked','transition':'continuous',
                                 'azimuth':0,'end_azimuth':0,'elevation':10}}]}
        design,_=execution_scene(minimal,job['duration'],request=source)
    job['previsFallback']={'used':1,'mode':mode,'status':'unverified','original':original,
                          'aiCalls':0,'delegatedIntent':source,'candidateRecovery':candidate_attempts}
    job['sceneDirection']=recovered['direction'] if mode=='recovered' else None
    if mode=='recovered':
        job['normalizedSceneDirection']=recovered['normalized']
        job['normalizationChanges']=recovered['changes']
        job.setdefault('directionAdjustments',[]).extend(recovered['adjustments'])
        job['sceneAdapter']={'version':1,'status':'recovered','conventions':recovered['conventions']}
        deferred = [{**change, 'status': 'unverified', 'completionTarget': 'final_video_model'}
                    for change in recovered['changes'] if change.get('status') == 'deferred']
        if deferred:
            job.setdefault('pythonValidationWarnings', []).append({
                'stage': 'partial_direction_recovery', 'status': 'warning', 'issues': deferred,
            })
    job['sceneDesign']=design
    job['plan']=legacy_plan(design)
    job['canonicalSceneStatus']='recovered' if mode=='recovered' else 'warning'
    return design
