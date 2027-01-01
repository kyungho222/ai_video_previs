"""Existing AI direction call and bounded Python recovery; no remote scene mutations."""
import json
import re
import time
import hashlib
from ..policy.creative_policy import FRONT_CAMERA_RULE, KOREAN_ATMOSPHERE_RULE
from ..scene.object_union import (extract_prompt_hints, build_object_registry,
                           bind_object_registry, verify_execution_registry, recover_registered_objects,
                           OBJECT_REFERENCE_FIELDS, OBJECT_REFERENCE_LISTS)
from ..scene.scene_contract import legacy_plan
from ..scene.scene_response_adapter import extract_scene_object
from ..scene.scene_direction import direction_wire_schema, flatten_card_beats
from ..scene.scene_intent import omit_previs_hand_details, request_sources
from .policy import DEFAULT_REPAIR_MODEL, DESIGN_ATTEMPT_LIMIT, DESIGN_REPAIR_STAGE, PLAN_INSTRUCTIONS, REPAIR_INSTRUCTIONS, INITIAL_DESIGN_STAGE, RUNTIME_CORRECTION_LIMIT
from .policy import INITIAL_SEQUENCE_INSTRUCTIONS
from .adaptation import adapt_with_completion
from .execution import SceneDesignError
from copy import deepcopy
from .previs_diagnostics import validation_issue_details
from ..service.pipeline_log import log_message, logger


class SceneObjectLinkError(SceneDesignError):
    """A confirmed object identity or action binding invalidates the design."""


def reject_invalid_object_links(job, issues, stage):
    if not job.get('regenerateIncomplete'):
        return
    blocking = []
    for issue in issues:
        path = issue.get('path', '')
        field = path.rsplit('.', 1)[-1]
        if issue.get('objectId') == 'camera' or issue.get('kind') == 'action_channel_overlap':
            continue
        if (path == 'subjects' or path.startswith(('subjects[', 'initialOwnership', 'executionLinks.attachments',
                                                   'executionLinks.contacts'))
                or issue.get('kind') == 'occupied_hand'
                or (path.startswith(('beats[', 'tracks[')) and
                    field in ('subject', 'target', 'interactionTarget', 'releaseTarget', 'ownership', 'handPosition'))):
            blocking.append(issue)
    if blocking and job.get('validationWarningsOnly'):
        if not any(w.get('stage') == stage and all(item in w.get('issues', []) for item in blocking)
                   for w in job.get('pythonValidationWarnings', [])):
            _record_validation_warning(job, {'issues': blocking}, stage)
        return
    if blocking:
        raise SceneObjectLinkError('인물·소품 연결 검증 실패', blocking, stage=stage)


def _emit_validation_summary(emit, report, stage):
    issues = report.get('issues', [])
    repairs = len(report.get('normalizationChanges', []))
    deferred = len(report.get('deferredActions', [])) + len(report.get('deferredOwnership', []))
    rejected = sum(item.get('status') == 'unresolved' for item in report.get('candidates', []))
    if not emit or not (issues or repairs or deferred or rejected):
        return
    objects = list(dict.fromkeys(str(issue['objectId']) for issue in issues if issue.get('objectId')))
    details = []
    if objects:
        details.append('대상 ' + ', '.join(log_message(object_id)[:48] for object_id in objects[:3]))
        if len(objects) > 3:
            details[-1] += f' 외 {len(objects) - 3}개'
    if repairs:
        details.append(f'보정 {repairs}건')
    if deferred:
        details.append(f'영상 위임 {deferred}건')
    if rejected:
        details.append(f'미등록 후보 {rejected}개')
    suffix = ''.join(f' · {detail}' for detail in details)
    emit('log', f"[previs-validation] {stage} · {report.get('status', '확인 필요')} · 문제 {len(issues)}건{suffix}")


def _record_validation_warning(job, report, stage):
    if not report.get('issues'):
        return
    warning={'stage':stage,'status':'warning','issues':deepcopy(report['issues']),
             'deferredActions':deepcopy(report.get('deferredActions',[])),
             'deferredOwnership':deepcopy(report.get('deferredOwnership',[]))}
    if warning not in job.setdefault('pythonValidationWarnings',[]):
        job['pythonValidationWarnings'].append(warning)


def _verify_execution(execution, job, emit):
    report=verify_execution_registry(execution,job['objectRegistry'],warning_only=True)
    previous = job.get('executionRegistryLogSummary')
    _record_validation_warning(job,report,'execution_registry')
    reject_invalid_object_links(job, report['issues'], 'execution_registry')
    signature = deepcopy({key: report.get(key, []) for key in
                          ('issues', 'normalizationChanges', 'deferredActions', 'deferredOwnership', 'candidates')})
    if signature != previous:
        job['executionRegistryLogSummary'] = signature
        _emit_validation_summary(emit,report,'실행 객체 검증')


def _delegate_unregistered_subjects(direction, report, job, emit):
    rejected = {row['id']: row['label'] for row in report['candidates']
                if row['status'] == 'unresolved' and not row.get('requiredCast') and isinstance(row.get('id'), str)}
    if not rejected:
        return
    # A duplicate ID cannot be removed by identity without removing another actor.
    ids = [row.get('id') for row in direction['subjects']]
    rejected = {key: label for key, label in rejected.items() if ids.count(key) == 1}
    if not rejected:
        return
    records = []
    for key, label in rejected.items():
        entry = {'id': key, 'label': label}
        records.append({'reason': 'subject_delegated', 'objectId': key, 'label': label,
                        'status': 'unverified', 'completionTarget': 'final_video_model'})
    records_by_id = {row['objectId']: row for row in records}

    def record_reference(path, value, affected):
        for ident in affected:
            record = records_by_id[ident]
            record.setdefault('relatedReferences', []).append({'path': path, 'value': deepcopy(value)})

    for beat in direction.get('beats', []):
        for action in beat.get('actions', []):
            for field in OBJECT_REFERENCE_FIELDS:
                ident = action.get(field)
                if isinstance(ident, str) and ident in records_by_id:
                    actions = records_by_id[ident].setdefault('relatedActions', [])
                    entry = {'card': beat.get('card'), **deepcopy(action)}
                    if entry not in actions:
                        actions.append(entry)

    def prune(node, path=''):
        if not isinstance(node, dict):
            return
        for key, value in node.items():
            child_path = f'{path}.{key}' if path else key
            if isinstance(value, dict):
                if key == 'initialState' and value.get('facingTarget') in rejected:
                    record_reference(f'{child_path}.facingTarget', value['facingTarget'], [value['facingTarget']])
                    value.update(facingTarget=None, facingPart=None)
                prune(value, child_path)
            elif isinstance(value, list):
                kept = []
                for index, item in enumerate(value):
                    item_path = f'{child_path}[{index}]'
                    affected = set()
                    if isinstance(item, dict):
                        affected = {ref for field, ref in item.items()
                                    if field in OBJECT_REFERENCE_FIELDS | {'speaker'}
                                    and isinstance(ref, str) and ref in rejected}
                        if key == 'subjects' and item.get('id') in rejected:
                            affected.add(item['id'])
                        if key == 'cameraShots':
                            focus = (item.get('camera') or {}).get('focus')
                            if focus and all(ident in rejected for ident in focus):
                                affected.update(focus)
                    elif key in OBJECT_REFERENCE_LISTS and isinstance(item, str) and item in rejected:
                        affected.add(item)
                    if affected:
                        record_reference(item_path, item, affected)
                    else:
                        prune(item, item_path)
                        kept.append(item)
                node[key] = None if key == 'focus' and value and not kept else kept

    prune(direction)
    _record_validation_warning(job, {'issues': records}, 'subject_handoff')
    if emit:
        emit('log', '[previs-validation] 미등록 객체와 관련 동작 영상 위임 · ' + ', '.join(rejected.values()))


def _record_skipped_spatial_references(job, report, stage, emit):
    if job.get('previsExecution') != 'spatial_v1':
        return
    semantic = job.get('spatialDesignForExecution') or job.get('spatialRawDesign') or {}
    spatial_ids = {row['id'] for key in ('areas', 'environment') for row in semantic.get(key, ())
                   if isinstance(row, dict) and 'id' in row}
    spatial_ids.update(row.get('objectId') for row in semantic.get('openings', ()) if isinstance(row, dict))
    spatial_ids.discard(None)
    unresolved = [issue for issue in report['issues'] if issue.get('objectId') in spatial_ids
                  and issue.get('message') == 'reference requires a registered scene object']
    if not unresolved:
        return

    skipped, remaining = [], []
    for entry in report.get('deferredActions', ()):
        if entry['issues'] and all(issue in unresolved for issue in entry['issues']):
            skipped.append({**entry, 'status': 'skipped'})
        else:
            remaining.append(entry)
    if skipped:
        report['deferredActions'] = remaining

    # The registry has already neutralized actions with broken references.
    # Record these skips independently of warnings sent to the video model.
    report['skippedSpatialReferences'] = deepcopy(unresolved)
    report['skippedSpatialActions'] = deepcopy(skipped)
    report['issues'] = [issue for issue in report['issues'] if issue not in unresolved]
    records = job.setdefault('spatialReferenceSkips', [])
    for issue in unresolved:
        entry = {**issue, 'stage': stage, 'status': 'skipped'}
        if entry in records:
            continue
        records.append(entry)
        if emit:
            emit('log', f"[previs-space] 미확정 공간 참조 스킵 · {stage} · "
                 f"{issue['path']} · {log_message(issue['objectId'])[:80]}")


def _registered_direction(value, job, source, *, stage='registry',emit=None, warning_only=False):
    registry = job['objectRegistry']
    if stage == 'raw_registry' and warning_only:
        from ..scene.object_union import restore_source_background_people
        value = deepcopy(value)
        if changes := restore_source_background_people(value, registry, source):
            job.setdefault('directionAdjustments', []).extend(changes)
            if emit:
                emit('log', f'[previs-registry] 원문 근거 배경 인물 복원 · {len(changes)}명')
    def record(report):
        previous=job.get('objectRegistryValidation',{})
        encoded=json.dumps(value,ensure_ascii=False,sort_keys=True,default=str).encode('utf-8')
        report.update(diagnosticVersion='registry-recovery-log-v1',jobId=job.get('id'),stage=stage,
            checkIndex=len(previous.get('checks',[]))+1,timestamp=time.time(),
            codeLocation='object_union.bind_object_registry',inputHash=hashlib.sha256(encoded).hexdigest(),
            sourceHash=hashlib.sha256(str(source).encode('utf-8')).hexdigest(),
            sourceReference='scenePrompt' if source==job.get('scenePrompt') else 'request' if source==job.get('request') else 'caller_supplied_source',
            detailSnapshot='after_id_binding_and_local_role_repair',
            requestedModel=job.get('chatModel'),responseModel=(job.get('rawSceneModelResponse') or {}).get('model'),
            budgets={k:{f:(job.get(k) or {}).get(f) for f in ('used','limit','status') if f in (job.get(k) or {})}
                     for k in ('designBudget','runtimeRepairDesignBudget','sceneAdapterCompletion')})
        job['objectRegistryValidation']={**report,'checks':[*previous.get('checks',[]),deepcopy(report)],
            'recoveryAttempts':previous.get('recoveryAttempts',[])}
        _emit_validation_summary(
            (lambda _, message: logger.debug("job=%s %s", job.get('id'), message))
            if stage in ('raw_registry', 'adapted_registry') else emit, report, stage)
    try:
        result, report = bind_object_registry(value, registry, source, warning_only=warning_only)
    except (ValueError, TypeError) as error:
        if getattr(error, 'object_registry_report', None):
            record(error.object_registry_report)
        raise
    _record_skipped_spatial_references(job, report, stage, emit)
    record(report)
    cast_errors = [issue for issue in report['issues'] if issue.get('kind') == 'required_cast_unresolved']
    if cast_errors:
        raise SceneObjectLinkError('필수 등장인물 연결 검증 실패', cast_errors, stage=stage)
    if warning_only and any(row['status'] == 'unresolved' for row in report['candidates']):
        _delegate_unregistered_subjects(result, report, job, emit)
        if not result.get('subjects'):
            raise SceneObjectLinkError('프리비즈 실행 객체 없음', [{'path': 'subjects',
                                       'message': 'no validated proxy subjects'}], stage=stage)
        result, report = bind_object_registry(result, registry, source, warning_only=True)
        _record_skipped_spatial_references(job, report, stage, emit)
    _record_validation_warning(job,report,stage)
    reject_invalid_object_links(job, report['issues'], stage)
    if report.get('normalizationChanges'):
        job.setdefault('directionAdjustments', []).extend(deepcopy(report['normalizationChanges']))
    for proposal in report['candidates']:
        if proposal['status'] == 'source_evidence_checked':
            registry['objects'].append({'id':proposal['id'],'kind':proposal['kind'],
                'label':proposal['label'],'role':None,'required':True,
                'source':'validated_proposal','assetIds':[]})
            registry['candidateIds'].remove(proposal['id'])
    return result

async def plan_scene(request, job, history, emit, *, feedback=None):
    repairing=bool(feedback)
    model = (job.get('repairModel') or DEFAULT_REPAIR_MODEL) if repairing else (
        job.get('initialDesignRequestedModel') or job['chatModel'])
    causal_repair = repairing and any(row.get('repairScope') in ('action_dependency', 'source_design_coverage')
                                     for row in feedback)
    if causal_repair:
        model = (job.get('initialDesignModel') or job.get('initialDesignRequestedModel') or job['chatModel'])
    current_request = job.get('request', '')
    context = [item for item in history[-6:] if not (
        item.get('role') == 'user' and item.get('content', '').strip() == current_request.strip())]
    payload = {'request': job.get('request', ''), 'duration': job['duration'], 'aspect': job['aspect'],
               'scenarioTitles': job.get('scenarioTitles', []), 'history': context,
               'baseline': job.get('sceneDirection') or (job.get('baseSnapshot') or {}).get('sceneDirection')
                   or job.get('sceneDesign') or (job.get('baseSnapshot') or {}).get('sceneDesign')}
    rejected = (job.get('previsRegeneration') or {}).get('rejectedAttempts') or []
    if rejected and not repairing:
        issues = rejected[-1]['issues']
        instruction = 'Generate a complete new design from the request. Avoid these failures in the discarded candidate.'
        card_issue = next((row for row in issues if row.get('kind') == 'scenario_card_coverage'), None)
        channel_issue = any(row.get('kind') == 'action_channel_overlap' for row in issues)
        semantic_issue = any(row.get('kind') == 'ai_execution_preflight' and row.get('status') == 'mismatch'
                             and row.get('sourceQuote') for row in issues)
        gemma_regeneration = model in ('gemma4-26b-a4b-it', 'google/gemma-4-26B-A4B-it')
        link_regeneration = rejected[-1].get('reason') == 'object_link_validation'
        if card_issue or (gemma_regeneration and not link_regeneration):
            model = job.get('repairModel') or DEFAULT_REPAIR_MODEL
        if card_issue:
            instruction += (' Provide at least one beat for each expected source card. '
                            'Add further beats only for that card’s content, '
                            'within the original timing and camera constraints.')
            emit('log', f'[previs-regeneration] 시나리오 카드 범위 누락 또는 순서 오류 · 새 설계 모델 {model}')
        elif semantic_issue:
            instruction += (' Use the quoted source excerpts to fix the verified semantic mismatches '
                            'while retaining the full scene sequence.')
            emit('log', f'[previs-regeneration] 원문 근거가 확인된 연출 불일치 · 새 설계 모델 {model}')
        if channel_issue:
            instruction += (' For each action channel conflict, check the original request. Use one action for '
                            'one requested motion. Place distinct successive actions in separate beats on the same card, '
                            'preserving its timing and camera continuity.')
            emit('log', f'[previs-regeneration] 같은 인물의 동작 채널 충돌 · 새 설계 모델 {model}')
        elif gemma_regeneration and not (card_issue or semantic_issue or link_regeneration):
            emit('log', f'[previs-regeneration] Gemma 설계 검증 오류 · 새 설계 모델 {model}')
        payload['regeneration'] = {
            'instruction': instruction,
            'issues': [{key: row[key] for key in (
                'path', 'kind', 'reason', 'message', 'objectId', 'channel', 'actions',
                'expectedCards', 'observedCards', 'missingCards', 'sourceQuote',
            ) if key in row} for row in sorted(issues, key=lambda row: row.get('kind') != 'scenario_card_coverage')[:5]],
        }
    revising=bool(job.get('baseSnapshot'))
    if revising:
        executed=(job['baseSnapshot'].get('sceneDesign') or {}).get('subjects',[])
        authored={s['id']:s for s in (payload.get('baseline') or {}).get('subjects',[])}
        actual_overrides=[{'id':s['id'],**{key:s[key] for key in ('size','position','yaw')
                            if key in s and s.get(key)!=authored.get(s['id'],{}).get(key)}}
                          for s in executed]
        actual_overrides=[s for s in actual_overrides if len(s)>1]
        payload['revision']={'sourceJobId':job['baseSnapshot'].get('id'), 'baseVersion':job.get('baseVersion'),
                             'executedObjectOverrides':actual_overrides,
                             'rule':'Return the complete revised scene. Apply requested object removals and changes to actions, staging, camera and timing. Preserve unrelated baseline details. Latest request supersedes old constraints.'}
    hints = extract_prompt_hints(current_request if revising else job.get('scenePrompt') or current_request)
    job['pythonPromptHints'] = hints
    # Identity facts are owned by the registry, not repeated as competing hints.
    payload['pythonExtractedHints'] = {key:value for key,value in hints.items()
                                      if value and key not in ('people','objects')}
    registry_source = current_request if revising else job.get('scenePrompt') or current_request
    if not job.get('objectRegistry'):
        job['objectRegistry'] = build_object_registry(registry_source, baseline=payload.get('baseline'),
                                                     assets=job.get('previsCharacterAssets') or job.get('assets') or (),
                                                     confirmed_cast=job.get('previsCast', ()),
                                                     fixed_cast=bool((job.get('movieProductionContext') or {}).get('sceneCastConfirmed')))
    registry = job['objectRegistry']
    if not repairing and not revising and job.get('previsExecution') == 'spatial_v1':
        from .pursuit_groups import register_pursuit_groups

        register_pursuit_groups(registry, registry_source)
    if context := job.get('movieProductionContext'):
        from ..movie_production import previs_movie_direction
        payload.update(previs_movie_direction(context, registry['objects']))
    # The object inventory describes the scene. Explicit links travel in assetMapping.
    payload['objectRegistry'] = {**registry, 'objects': [
        {key: value for key, value in row.items() if key != 'assetIds'}
        for row in registry['objects']
    ]}
    if not repairing and job.get('previsExecution') != 'spatial_v1':
        from ..layout.prop_layout import PROFILES, default_prop_spec
        from ..resources.scene_props import scene_prop_key
        prop_defaults = {}
        for row in job['objectRegistry']['objects']:
            if row.get('kind') == 'prop':
                key = scene_prop_key(row.get('label'))
                if key in PROFILES:
                    prop_defaults[row['id']] = default_prop_spec(key)[0]
        if prop_defaults:
            payload['propPlacementDefaults'] = prop_defaults
    from ..assets.asset_object_bindings import SCENE_ASSET_USE, resolve_scene_asset_bindings
    cast_asset_targets = {row['assetId']: row['id'] for row in job.get('previsCast', ()) if row.get('assetId')}
    active_cast = {row['id'] for row in registry['objects'] if row['required']}
    scene_assets = [asset for asset in job.get('previsCharacterAssets', ())
                    if asset.get('role') in SCENE_ASSET_USE
                    and (asset['id'] not in cast_asset_targets or cast_asset_targets[asset['id']] in active_cast)]
    candidates = []
    if scene_assets:
        from ..assets.character_direction import previs_character_cast
        objects = [row for row in job['objectRegistry']['objects'] if row['required']]
        saved = job.get('previsAssetBindings', (job.get('baseSnapshot') or {}).get('previsAssetBindings', ()))
        declared = [{'objectId': row['id'], 'assetId': asset_id, 'purpose': 'cast'}
                    for row in objects if row['source'] == 'confirmed_cast' for asset_id in row['assetIds']]
        from ..movie_production import project_asset_bindings
        saved = project_asset_bindings(job.get('movieProductionContext'), objects, [*declared, *saved])
        assignments, issues = resolve_scene_asset_bindings(scene_assets, objects, saved=saved)
        linked = {row['assetId'] for row in assignments}
        automatic, _ = previs_character_cast(
            [asset for asset in scene_assets if asset['role'] == 'character' and asset['id'] not in linked
             and not asset.get('sourceObjectId')],
            [row for row in objects if all(b['objectId'] != row['id'] for b in assignments)], registry_source,
            auto_assign=False, exact_only=True)
        assignments, _ = resolve_scene_asset_bindings(scene_assets, objects, saved=[*assignments, *automatic])
        job.update(previsAssetBindings=assignments, previsAssetBindingVersion=1, previsCastingReport=issues)
        linked = {row['assetId'] for row in assignments if row['purpose'] == 'cast'}
        candidates = [asset for asset in scene_assets if asset['id'] not in linked and not asset.get('sourceObjectId')]
        payload['assetMapping'] = {
            'confirmed': assignments,
            'candidates': [{key: asset[key] for key in ('id', 'role', 'label', 'name', 'appearance') if key in asset}
                           for asset in candidates],
            'rule': 'Preserve confirmed links. If assetBindings is in the response schema, propose only unambiguous '
                    'pairs with an exact source quote showing their use. Use cast for character appearance; prop for '
                    'an object in use or placed; wear links each clothing/accessory asset directly to its wearer, '
                    'who may have several wearable assets plus one cast asset. Keep held props as separate '
                    'scene objects linked by action or ownership. Use environment for setting '
                    '(null objectId for a scene-wide reference). A cast asset is exclusive to one actor. A prop or environment asset may reference several distinct objects. '
                    'Describe timed possession, contact, wearing, support and state changes using existing actions '
                    'and relations with those object IDs. Omit unclear pairs. Confirmed cast assets supply appearance.',
        }
    if not repairing:
        rows = job['objectRegistry']['objects']
        emit('log', f'[previs-registry] 장면 설계 전 객체 목록 · 총 {len(rows)}개')
        for row in rows:
            emit('log', f"[previs-registry] {log_message(row['id'])} · 이름={log_message(row['label'])}"
                        f" · 유형={log_message(row['kind'])} · 역할={log_message(row.get('role') or '미지정')}"
                        f" · 필수={'예' if row['required'] else '아니오'}")
    emit('checkpoint', None)
    from ..scene.scene_intent import source_scene_sections
    stored_cards = job.get('scenarioSourceCards')
    cards = stored_cards or source_scene_sections(registry_source)
    if revising and not stored_cards and len(cards) != len(job.get('scenarioTitles') or ()):
        # A numbered patch may name only the edited cards. It does not define the output inventory.
        cards = []
    compact_spatial = not repairing and not revising and job.get('previsExecution') == 'spatial_v1' and job.get('spatialLayout') is None
    group_cards = bool(cards and not repairing and (job.get('regenerateIncomplete') or compact_spatial))
    if job.get('scenarioDirection'):
        payload['directionUse'] = ('Preserve the approved story and explicit timing. A speak action is only a preview '
                                   'marker for an existing utterance. Link dialogue requirements to the exact source '
                                   'quote, its speaker and its own card. Keep each occurrence once. Put observable acting, '
                                   'including breath and reactions, in intent and continuity outcome. Do not write '
                                   'dialogue or paraphrase speech in those fields. Carry state between scenes and shots. '
                                   'Internal animation timing estimates apply to previs only.')
    if cards:
        # Refer to exact request text once instead of repeating each card.
        prompt_text = payload['request']
        card_references = {}
        cursor = 0
        for index, section in enumerate(cards):
            text = section['text']
            offset = prompt_text.find(text, cursor) if text and not repairing else -1
            if offset >= 0:
                card_references[index] = [offset, offset + len(text)]
                cursor = offset + len(text)
        payload['sourceCards'] = [
            {'card': i, 'heading': section['heading'], 'range': section.get('range'),
             **({'outputGroup': f'card_{i}'} if group_cards else {}),
             **({'wardrobeAssignments': section['wardrobeAssignments']} if section.get('wardrobeAssignments') else {}),
             **({'requestTextRange': card_references[i]} if i in card_references else
                {'text': section['text']} if group_cards or stored_cards else {})}
            for i, section in enumerate(cards)
        ]
    gemma_initial = not repairing and model in ('gemma4-26b-a4b-it', 'google/gemma-4-26B-A4B-it')
    compact_event_contract = False
    if gemma_initial and compact_spatial:
        from .spatial_phases import source_has_dimensions
        compact_event_contract = not source_has_dimensions(registry_source)
    if not repairing:
        from ..scene.scene_execution_audit import initial_direction_evidence, source_required_events

        requirements = source_required_events(registry_source, registry['objects'])
        if compact_event_contract:
            # Reserve Python's hint IDs so unconstrained model IDs do not collide with them.
            requirements = [{**row, 'eventId': 'source_hint_' + row['eventId']} for row in requirements]
        job['sourceRequiredEvents'] = requirements
        if cards and gemma_initial and (evidence := initial_direction_evidence(registry_source, cards, registry['objects'])):
            payload['initialDesignEvidence'] = evidence
    from .event_trace import design_source_events, record_design
    if not repairing:
        record_design(job, registry_source)
    trace_events = design_source_events(job, registry_source, {})
    event_state_design = True
    if event_state_design:
        from .event_states import INSTRUCTIONS as EVENT_STATE_INSTRUCTIONS, add_wire_schema, assess_states, reconcile_states, source_expectations

        state_requirements = source_expectations(registry_source, registry['objects'], trace_events)
        payload['sourceEventStates'] = state_requirements
    if repairing:
        payload.pop('pythonExtractedHints')
        payload.pop('history')
        if not revising:
            payload['request'] = registry_source
        source_repair = any(row.get('kind') in ('source_blocking_action_missing', 'source_pass_by_missing',
                                               'source_camera_sequence_missing') for row in feedback)
        if causal_repair and not source_repair:
            payload['baseline'] = job.get('rawSceneDirection') or payload['baseline']
        payload['baseline'] = payload['baseline'] or job.get('rawSceneDirection')
        payload['executionFeedback'] = feedback
        baseline = payload.get('baseline') or {}
        emit('log', f"[previs-feedback] 재설계 입력 · 원문 {len(payload.get('request') or '')}자"
             f" · 설계 비트 {len(baseline.get('beats') or []) if isinstance(baseline, dict) else 0}개"
             f" · 초기 소유 관계 {len(baseline.get('initialOwnership') or []) if isinstance(baseline, dict) else 0}개"
             f" · 실측 피드백 {len(feedback)}건 · 관련 실행 트랙 {sum(len(row.get('relatedTracks', ())) for row in feedback)}개")
    for key in ('history', 'baseline', 'scenarioTitles', 'pythonExtractedHints'):
        if key in payload and not payload[key]:
            del payload[key]
    spatial_design = not repairing and job.get('previsExecution') == 'spatial_v1' and job.get('spatialLayout') is None
    content = json.dumps(payload, ensure_ascii=False, separators=(',', ':'))
    images = []
    if spatial_design:
        from .spatial_phases import record_requirements
        record_requirements(job, registry_source, registry['objects'])
        from .full_space import background_parts
        from .spatial_preflight import spatial_source_requirements
        from ..scene.scene_execution_links import _mentions_entity
        from .spatial_coverage import source_coverage
        coverage = source_coverage(registry_source)
        job['requiredSpatialCoverage'] = coverage
        if coverage:
            payload['requiredSpatialCoverage'] = [{k:v for k,v in row.items() if k != 'quote'} for row in coverage]
        requirements = spatial_source_requirements(registry_source, registry['objects'], _mentions_entity)
        job['sourceSpatialRequirements'] = requirements
        if requirements:
            payload['requiredSpatialEvidence'] = requirements
        content = json.dumps(payload, ensure_ascii=False, separators=(',', ':'))
        images = await background_parts(job)
        if images:
            content = [{'type': 'input_text', 'text': content}, *images]
    storyboard = job.get('moviePrevisStoryboardImage')
    if storyboard:
        parts = content if isinstance(content, list) else [{'type': 'input_text', 'text': content}]
        content = [*parts, {'type': 'input_text', 'text':
                           'This image is the storyboard tile of the current clip at time zero. '
                           'Use it for the opening composition and placement of the scripted subjects. '
                           'Follow the written opening state, camera and lighting where they are explicit. '
                           'Do not treat the drawing style, borders or incidental objects as requirements.'},
                   {'type': 'input_image', 'image_url': storyboard}]
    if opening := job.get('moviePrevisOpening'):
        parts = content if isinstance(content, list) else [{'type': 'input_text', 'text': content}]
        measured = {ident: {key: row[key] for key in ('label', 'posture', 'support', 'holders')}
                    for ident, row in opening['subjects'].items()}
        instruction = ("The attached previous previs frame is a composition reference only. "
                       "Begin from the measured cast and prop state below; do not replay the previous shot. "
                       + ("Continue the camera from the previous pose. " if opening['camera'] else
                          "Keep the actors and props at the boundary, but compose a new camera angle for this cut. ")
                       + json.dumps(measured, ensure_ascii=False, separators=(',', ':')))
        content = [*parts, {'type': 'input_text', 'text': instruction},
                   {'type': 'input_image', 'image_url': job['moviePrevisOpeningImage']}]
    messages = [{'role': 'user', 'content': content}]
    budget_key='runtimeRepairDesignBudget' if feedback else 'designBudget'
    limit = max(RUNTIME_CORRECTION_LIMIT, int(causal_repair)) if repairing else DESIGN_ATTEMPT_LIMIT
    budget = job.setdefault(budget_key, {'used': 0, 'limit': limit})
    budget['limit'] = limit
    # One correction proposal per measured execution round.
    attempt_limit = min(limit, budget['used'] + 1) if repairing else limit
    instructions = REPAIR_INSTRUCTIONS if repairing else PLAN_INSTRUCTIONS + '\n' + KOREAN_ATMOSPHERE_RULE + '\n' + FRONT_CAMERA_RULE
    if gemma_initial:
        instructions = INITIAL_SEQUENCE_INSTRUCTIONS + '\n\n' + instructions
    if compact_spatial:
        from .spatial_phases import SEMANTIC_INSTRUCTIONS
        instructions = SEMANTIC_INSTRUCTIONS + '\n' + KOREAN_ATMOSPHERE_RULE + '\n' + FRONT_CAMERA_RULE
    if group_cards and not compact_event_contract:
        instructions += (' Fill every beatsByCard outputGroup before returning. Put each beat only in its own '
                         'source group, using that source card only. Number its beats locally from zero.')
    if (not repairing or trace_events) and not compact_event_contract:
        instructions += (
            ' When requirements are needed, reuse sourceEventStates.eventId for each corresponding action. '
            'For other explicit essential actions or state changes, add an action '
            'requirement with exact sourceQuote and subjects. For beatsByCard, use the separate requirements.beats '
            'field only when independently needed; keep event action beatIndex card-local. Use the action enum '
            'as value when available. If the scene has no implementing beat, leave beats empty.'
        )
    if registry.get('pursuitGroups'):
        instructions += (' For each registry pursuitGroups entry, use every distinct member on the specified source card '
                         'to chase its subject. Keep the separately registered lead actors and group members distinct. '
                         'Frame both the runner and pursuing group in a tracking shot. Group members do not speak.')
    if event_state_design and not compact_event_contract:
        instructions += EVENT_STATE_INSTRUCTIONS
    if event_state_design and not compact_event_contract:
        instructions += (
            ' Include each explicit change back to a prior state. For each state transition write a matching '
            'beat action on the affected channel, including return to neutral posture. Gaze and expression '
            'do not reset body posture. Preserve a continuous fixed shot across cards unless directed otherwise.')
    if not repairing and not compact_event_contract:
        instructions += (
            ' Write eventStates before the beat actions. Cover source-supported events, '
            'including each explicit reversal or return. Then cover each essential source action and '
            'state change; supplied event IDs are a starter list. For a missing source-backed event '
            'create a new eventStates ID with a verbatim quote and correct actor and card. Before writing a beat, '
            'check each action clause in that card in order: an opening pose, the change, and any explicit return '
            'to a prior state are separate obligations. A gaze, expression or beat description cannot cover a '
            'body or object state change. Put each implementing '
            'action INSIDE its eventStates row, alongside endState. Set beatIndex relative to that source card '
            '(0 for the first beat). Design every actor action in a source-grounded event, even when the starter list '
            'covers only a secondary action in that card. Beats contain timing and camera only. '
            'Before camera design, cross-check that each required event has an action that actually '
            'produces its final state. Give a separate action for returning to an earlier state, '
            'even when it is simultaneous with an expression or a change of gaze.'
        )
    if cards and card_references:
        instructions += (' sourceCards.requestTextRange is a zero-based [start,end) character span in request;'
                         ' use that original card text as evidence. Include explicit camera-only cards too.')
    while budget['used'] < attempt_limit:
        budget['used'] += 1
        attempt = budget['used']
        stage_label=DESIGN_REPAIR_STAGE if repairing else INITIAL_DESIGN_STAGE
        emit('log', f'[previs-design] AI {stage_label} {attempt}/{limit} · 모델 {model}')
        design_started=time.monotonic()
        body={
            'model': model, 'instructions': instructions,
            'input': messages,
            'text': {'format': {'type': 'json_schema', 'name': 'previs_scene_design',
                                'strict': True, 'schema': direction_wire_schema(source=registry_source, object_registry=job['objectRegistry'], sections=cards, assets=candidates if not repairing else (), group_cards=group_cards)}},
        }
        if event_state_design:
            add_wire_schema(body['text']['format']['schema'])
        if spatial_design:
            from .full_space import SPATIAL_INSTRUCTIONS, spatial_schema
            from .spatial_execution import connected_stage_schema
            schema = body['text']['format']['schema']
            schema['properties']['connectedStage'] = connected_stage_schema()
            schema['properties'] = {'spatialDesign': spatial_schema(strict=True), **schema['properties']}
            schema['required'] = ['spatialDesign', *schema['required'], 'connectedStage']
            body['instructions'] += '\n' + SPATIAL_INSTRUCTIONS
            body['instructions'] += ' Reuse spatialDesign area IDs in connectedStage rooms.'
            body['instructions'] += (
                ' connectedStage must be a JSON object with rooms and connections arrays. For a source-described '
                'walk between two explicitly connected interiors, give each named room and link their shared '
                'opening. Otherwise return empty arrays. Each room needs id, label, local floor bounds '
                '[minX,minY,maxX,maxY] and height in meters. Give the connecting side and verbatim travel '
                'sourceQuote. Keep all character and prop placements in shared world XYZ with Z up, '
                'and keep wall-mounted props upright. Do not duplicate structural walls for the same room.')
        if compact_spatial:
            from .spatial_phases import request_components, semantic_schema, source_has_dimensions
            explicit_geometry = source_has_dimensions(registry_source)
            schema = body['text']['format']['schema']
            if not explicit_geometry:
                schema['properties'].pop('connectedStage', None)
                schema['required'].remove('connectedStage')
                body['instructions'] = (instructions + '\n' + SPATIAL_INSTRUCTIONS.split(
                    'If people actually cross between multiple interiors, also fill', 1)[0]
                    + '\nUse spatialDesign.openings for actual room connections. '
                      'Preserve path_follow, within_area, around_object, follow and alongside when requested. '
                      'Distinguish shot transitions from in-shot camera movement.')
            body['text']['format']['schema'] = semantic_schema(schema, explicit_geometry=explicit_geometry)
        if event_state_design and not repairing:
            from .event_states import use_event_owned_actions
            use_event_owned_actions(body['text']['format']['schema'])
            if compact_event_contract:
                from .spatial_phases import COMPACT_EVENT_INSTRUCTIONS, compact_event_response
                compact_event_response(body['text']['format']['schema'], has_images=bool(images or storyboard))
                from .semantic_prop_actions import INSTRUCTIONS as PROP_EVENT_INSTRUCTIONS
                body['instructions'] += '\n' + COMPACT_EVENT_INSTRUCTIONS + PROP_EVENT_INSTRUCTIONS
        if compact_spatial:
            job['spatialDesignInput'] = request_components(payload, body, content if isinstance(content, list) else ())
        if causal_repair:
            body['instructions'] += (
                ' Repair the causal sequence in the affected source cards. Trace prerequisite actions, '
                'contact, release or transfer, object motion and resulting state in time order. '
                'Use distinct sequential beats when actions compete for one channel. Restore source-required '
                'actions omitted by normalization. Do not remove a contact, ownership or motion requirement '
                'or merely change the hand to hide a missing prerequisite. Preserve unrelated cards.'
            )
        if repairing:
            if source_repair:
                body['instructions'] += (
                    ' Insert the missing authored actions only in the listed source cards, using their '
                    'sourceQuote, subject and acceptableActions. Use short separate beats when necessary. '
                    'Keep existing actions, cast, props, relationships, camera intent and user-specified times. '
                    'Update beat indices in existing requirements as needed. Never rewrite unrelated cards.'
                )
            budget.update(model=model,status='requested',request=body,
                initialDesignModel=job.get('initialDesignModel') or job['chatModel'])
        try:
            response = await request('responses',body,stage_label=stage_label)
        except (ValueError, RuntimeError, OSError) as error:
            if repairing:
                budget.update(status='failed',errorType=type(error).__name__)
            raise
        finally:
            elapsed=time.monotonic()-design_started
            job.setdefault('pipelineTiming',{})['ai_design_repair' if repairing else 'ai_design']=elapsed
            if repairing:
                budget['elapsedMs']=round(elapsed*1000)
        actual_model=response.get('model') or model
        if repairing:
            budget.update(status='received',actualModel=response.get('model'),usage=response.get('usage'),response=response)
        else:
            job['initialDesignModel']=actual_model
        adapter_started=time.monotonic()
        job['rawSceneModelResponse'] = response
        if compact_event_contract and group_cards:
            from .initial_design_review import audit_initial_design
            initial = job.get('inspectionInitialResponse')
            job['initialDesignAudit'] = audit_initial_design(
                initial or response, registry, registry_source, card_count=len(cards),
                model=model if initial else actual_model,
                origin='initialResponse' if initial else 'selectedResponse')
        if compact_spatial:
            job['spatialDesignInput']['providerUsage'] = response.get('usage')
        if any(p.get('type') == 'refusal' for o in response.get('output', []) for p in o.get('content', [])):
            raise RuntimeError('선택 모델의 안전 정책으로 장면 설계가 거절되었습니다.')
        value = registered = None
        asset_proposals = []
        try:
            if compact_event_contract and not repairing:
                from .spatial_phases import extract_compact_event_response
                value = extract_compact_event_response(response, body['text']['format']['schema'], job, emit)
            else:
                value = extract_scene_object(response)
            if compact_spatial:
                from .spatial_phases import record_proposal
                record_proposal(job, value)
            from ..scene.object_union import bind_scoped_duplicate_references
            if event_state_design and not repairing:
                from .semantic_prop_actions import custody_step
                source_prop_events = [
                    row for row in value.get('eventStates', ())
                    if isinstance(row, dict) and any(value is not None for value in custody_step(row))
                ]
            else:
                source_prop_events = []
            if not repairing:
                initial_trace = deepcopy(value)
            if source_prop_events:
                value['eventStates'] = [row for row in value['eventStates'] if row not in source_prop_events]
            reference_fixes = bind_scoped_duplicate_references(value, registry, registry_source)
            if reference_fixes:
                job.setdefault('directionAdjustments', []).extend(
                    row for row in reference_fixes if row['status'] == 'recovered')
                _record_validation_warning(job, {'issues': [
                    row for row in reference_fixes if row['status'] == 'unverified'
                ]}, 'identity_preservation')
                job.setdefault('sceneInformationPreservation', {})['references'] = reference_fixes
            if not repairing and 'connectedStage' in value and job.get('previsExecution') == 'spatial_v1':
                job['autoSpatialStage'] = value.get('connectedStage')
                value = {key: item for key, item in value.items() if key != 'connectedStage'}
            if spatial_design and 'spatialDesign' in value:
                from .full_space import normalize_spatial_design, repair_environment_group
                from .spatial_coverage import complete_spatial_coverage
                proposal = value.pop('spatialDesign')
                job['spatialRawDesign'] = proposal
                job.pop('spatialInputNormalization', None)
                proposal = normalize_spatial_design(proposal, job)
                proposal = await complete_spatial_coverage(request, job, proposal, registry_source, registry, emit)
                if not (job.get('spatialCoverage') or {}).get('repair'):
                    proposal = await repair_environment_group(request, actual_model, proposal, registry_source, job)
                job['spatialDesignForExecution'] = normalize_spatial_design(proposal, job)
            if group_cards:
                value = flatten_card_beats(value, len(cards))
            if not repairing:
                if group_cards:
                    initial_trace = flatten_card_beats(initial_trace, len(cards))
                if event_state_design:
                    from .event_states import attach_event_actions
                    if compact_event_contract or source_prop_events:
                        from .semantic_prop_actions import compile_prop_events
                        compile_prop_events(initial_trace, registry_source)
                    attach_event_actions(initial_trace, strict_prop_events=compact_event_contract)
            recovered_references = []
            semantic = job.get('spatialDesignForExecution') or {}
            area_ids = {row['id'] for row in semantic.get('areas', ())}
            if event_state_design and not repairing:
                from ..scene.object_union import recover_event_references
                from .event_states import attach_event_actions
                from .event_states import repair_source_event_targets
                target_fixes = repair_source_event_targets(value, area_ids, registry_source)
                if target_fixes:
                    job.setdefault('directionAdjustments', []).extend(target_fixes)
                recovered_references = recover_event_references(value, registry, registry_source, area_ids=area_ids)
                if recovered_references:
                    job['eventReferenceRecovery'] = recovered_references
                    job.setdefault('directionAdjustments', []).extend(recovered_references)
                from .prop_handover_staging import bind_source_handover_targets
                role_changes = bind_source_handover_targets(value, registry_source)
                if role_changes:
                    job.setdefault('directionAdjustments', []).extend(role_changes)
                prop_issues = []
                if compact_event_contract or source_prop_events:
                    from .semantic_prop_actions import compile_prop_events
                    value['eventStates'] = [*value.get('eventStates', ()), *source_prop_events]
                    prop_issues = compile_prop_events(value, registry_source)
                    job['semanticPropEvents'] = {
                        'authored': len(source_prop_events),
                        'compiled': sum(bool(row.get('actions')) for row in source_prop_events),
                        'issues': prop_issues,
                    }
                    _record_validation_warning(job, {'issues': prop_issues}, 'semantic_prop_events')
                    if prop_issues:
                        emit('log', f'[previs-prop-events] 실행 연결 보류 {len(prop_issues)}건')
                job['initialEventActionProjectionIssues'] = prop_issues + attach_event_actions(
                    value, source=registry_source, registry=registry,
                    adjustments=job.setdefault('directionAdjustments', []),
                    strict_prop_events=compact_event_contract)
                if compact_event_contract or source_prop_events:
                    from .event_diagnostics import source_order_issues
                    job['authoredEventOrderIssues'] = source_order_issues(registry_source, value)
                    semantic_gaps = [row for row in (job.get('initialDesignAudit') or {}).get('issues', ())
                                     if row.get('kind') in ('summary_action_not_executable', 'source_action_missing_in_array')]
                    _record_validation_warning(job, {'issues': semantic_gaps}, 'authored_action_coverage')
                from .event_states import remove_foreign_card_beats
                foreign_beats = remove_foreign_card_beats(value, registry_source)
                if foreign_beats:
                    job.setdefault('directionAdjustments', []).extend(foreign_beats)
            asset_proposals = value.get('assetBindings', []) if isinstance(value, dict) and not repairing else []
            if isinstance(value, dict) and 'assetBindings' in value:
                value = {key: item for key, item in value.items() if key != 'assetBindings'}
            if compact_spatial and isinstance(value.get('beats'), list):
                beats = value['beats']
                value['beats'] = [beat for beat in beats if not (
                    isinstance(beat, dict) and beat.get('card') is None
                    and not any(beat.get(key) for key in ('intent', 'actions', 'seconds', 'sourceQuote'))
                    and not any((beat.get('camera') or {}).get(key) for key in ('focus', 'directionEvidence'))
                )]
                if len(value['beats']) != len(beats):
                    for extra in beats:
                        if extra in value['beats'] or not isinstance(extra, dict):
                            continue
                        for field in ('requirements', 'initialOwnership', 'appearanceDefaults', 'relations', 'eventStates'):
                            if extra.get(field) and not value.get(field):
                                value[field] = extra[field]
                    emit('log', '[previs-validation] 원문 카드와 내용이 없는 빈 비트 제외')
            if compact_spatial:
                from .spatial_phases import hydrate_direction
                candidate = hydrate_direction(value, registry_source)
                from ..scene.scene_relations import source_support_placements
                later_placements = [
                    {**relation, 'scope': 'scene', 'sourceCard': card} for card, relation in
                    source_support_placements(candidate, registry_source) if card > 0
                ]
                if later_placements:
                    job['laterSourcePlacements'] = later_placements
            else:
                candidate = deepcopy(value)
            if event_state_design:
                if recovered_references and any(row.get('resolvedId') for row in recovered_references):
                    from ..scene.scene_execution_audit import source_required_events
                    rebuilt = source_required_events(registry_source, registry['objects'])
                    job['sourceRequiredEvents'] = ([{**row, 'eventId': 'source_hint_' + row['eventId']} for row in rebuilt]
                                                  if compact_event_contract else rebuilt)
                authored_states = candidate.pop('eventStates', None)
                job['rawSceneDirection'] = deepcopy(candidate)
                from .event_states import audit_action_event_ids, restore_unambiguous_postures
                if not repairing:
                    original = assess_states(authored_states, state_requirements, candidate,
                                             registry_source, registry['objects'], area_ids=area_ids, sparse=compact_event_contract)
                    before = audit_action_event_ids(candidate, state_requirements, original['accepted'])
                    before['stateIssues'] = original['issues']
                    before['projectionIssues'] = job.get('initialEventActionProjectionIssues', [])
                restored = restore_unambiguous_postures(state_requirements, candidate)
                state_audit = assess_states(authored_states, state_requirements, candidate,
                                            registry_source, registry['objects'], area_ids=area_ids, sparse=compact_event_contract)
                state_audit['restoredActions'] = restored
                reconcile_states(state_audit, candidate)
                if state_audit['corrections']:
                    corrected = {r['eventId']: r for r in state_audit['resolved']}
                    rows = [corrected.get(r['eventId'], r) if isinstance(r, dict)
                            and isinstance(r.get('eventId'), str) else r for r in state_audit['authored']]
                    checked = assess_states(rows, state_requirements, candidate, registry_source, registry['objects'], area_ids=area_ids, sparse=compact_event_contract)
                    state_audit.update(remainingIssues=checked['issues'], bindings=checked['bindings'],
                                       status='issues_found' if checked['issues'] else 'corrected')
                if not repairing:
                    after = audit_action_event_ids(candidate, state_requirements, state_audit['accepted'])
                    after['stateIssues'] = state_audit['remainingIssues']
                    state_audit['actionEventLinks'] = {'beforePythonRepair': before, 'afterPythonRepair': after}
                if compact_event_contract:
                    from .event_states import restore_event_continuity
                    restored_continuity = restore_event_continuity(candidate, state_audit, registry_source)
                    if restored_continuity:
                        state_audit['restoredContinuity'] = restored_continuity
                        emit('log', f'[previs-validation] 사건 기반 종료 상태 복원 · {len(restored_continuity)}건')
                job['eventStateDesign'] = state_audit
                emit('log', f"[previs-validation] 필수 사건 상태 · 보정 {len(state_audit['corrections'])}건 "
                            f"· 미해결 {len(state_audit['remainingIssues'])}건")
            else:
                job['rawSceneDirection'] = deepcopy(candidate)
            if not repairing:
                record_design(job, registry_source, initial_trace)
            if job.get('previsExecution') == 'spatial_v1':
                from .spatial_execution import (
                    bind_initial_room_positions, bind_spatial_camera_focus, bind_spatial_passage_references,
                    preserve_fixture_passage_actions,
                )
                from .spatial_route_chain import bind_environment_ids, prepare_internal_route_references
                if fixture_changes := preserve_fixture_passage_actions(
                        candidate, job.get('spatialDesignForExecution'), registry_source):
                    job.setdefault('directionAdjustments', []).extend(fixture_changes)
                from .exterior_route import bind_exterior_travel
                job['exteriorTravelBindings'] = bind_exterior_travel(
                    candidate, job.get('spatialDesignForExecution'), registry_source,
                    (job.get('eventStateDesign') or {}).get('authored', ()))
                environment_ids = bind_environment_ids(candidate, job.get('spatialDesignForExecution'), registry_source)
                job['spatialEnvironmentIdBindings'] = environment_ids
                route_binding = prepare_internal_route_references(
                    candidate, job.get('spatialDesignForExecution'), registry_source, job['objectRegistry'])
                if route_binding:
                    job['spatialRouteReferences'] = route_binding
                    emit('log', f"[previs-space] 공간 참조 연결 · {len(route_binding['references'])}건")
                elif not repairing:
                    job.pop('spatialRouteReferences', None)
                bind_spatial_camera_focus(candidate, job.get('spatialDesignForExecution'), registry_source)
                bindings = bind_spatial_passage_references(
                    candidate, job.get('spatialDesignForExecution'), registry_source)
                placements = bind_initial_room_positions(candidate, job.get('spatialDesignForExecution'), registry_source)
                if placements or not repairing:
                    job['spatialInitialRoomPositions'] = placements
                if bindings or not repairing:
                    job['spatialPassageBindings'] = bindings
                if bindings:
                    emit('log', f'[previs-space] 이동 목적 공간 연결 · {len(bindings)}건')
            hand_details = omit_previs_hand_details(candidate, registry_source)
            if hand_details:
                job.setdefault('directionAdjustments', []).extend(hand_details)
                emit('log', f'[previs-design] 세부 손동작 영상 연출 위임 · {len(hand_details)}건')
            if not repairing and isinstance(candidate, dict) and (
                gemma_initial or job.get('previsMode') == 'gemma_json'
            ):
                from .posture_support import bind_source_seated_support, posture_support_issues, repair_posture_support
                from ..scene.scene_intent import normalize_ground_seats
                job.setdefault('directionAdjustments', []).extend(normalize_ground_seats(candidate, registry_source))
                findings = posture_support_issues(candidate, registry_source)
                job['postureSupportDesign'] = {'issues': findings}
                if findings:
                    candidate, deterministic = bind_source_seated_support(
                        candidate, findings, candidates=job['objectRegistry'].get('candidateIds', ())
                        if job.get('previsPartialExecution') else ())
                    if deterministic:
                        job['postureSupportDesign']['pythonBindings'] = deterministic
                        findings = posture_support_issues(candidate,registry_source)
                        emit('log',f'[previs-support] 원문에 지정된 착석 지지 연결 · {len(deterministic)}건')
                if findings:
                    emit('log', f'[previs-support] 최초 설계 지지 누락·충돌 · {len(findings)}건')
                    revision = await repair_posture_support(request, job, candidate, registry_source, findings, emit)
                    if revision is not None:
                        candidate = revision
            from ..layout.meeting_layout import bind_opening_table_posture
            from ..scene.scene_ownership import normalize_source_pickup
            bind_opening_table_posture(candidate, registry_source)
            normalize_source_pickup(candidate, registry_source)
            from ..scene.scene_ownership import bind_source_observations
            observations = bind_source_observations(candidate, registry_source, authored_states) if event_state_design and not repairing else []
            if observations:
                job.setdefault('directionAdjustments', []).extend(observations)
            if job.get('previsPartialExecution'):
                from ..scene.scene_ownership import normalize_previs_prop_actions
                job.setdefault('directionAdjustments', []).extend(normalize_previs_prop_actions(candidate, registry_source))
            registered = _registered_direction(candidate, job, registry_source,stage='raw_registry',emit=emit,warning_only=True)
            source_roles = {row['id']: row['label'] for row in registry['objects']
                            if row['kind'] == 'human'
                            and row.get('source') in ('prompt', 'pursuit_group')
                            and re.search(r'[가-힣]', row['label'])}
            for subject in registered.get('subjects', ()):
                label = subject.get('label', '')
                if (subject['id'] in source_roles and re.search(r'[A-Za-z]', label)
                        and not re.search(r'[가-힣]', label) and label not in registry_source):
                    subject['label'] = source_roles[subject['id']]
            adapter_source = current_request if revising else request_sources(current_request, history)
            adapter_args = {'duration': job['duration'], 'titles': job.get('scenarioTitles') or ()}
            adapter_input = {**response, 'structuredContent': registered}
            represented_cards = {beat.get('card') for beat in registered.get('beats', ())
                                 if isinstance(beat, dict) and beat.get('actions')}
            missing_cards = set(range(len(cards))) - represented_cards
            if (job.get('regenerateIncomplete') and not missing_cards
                    and not (job.get('eventStateDesign') or {}).get('remainingIssues',
                        (job.get('eventStateDesign') or {}).get('issues', ()))):
                from ..scene.common_scene_adapter import adapt_scene_response
                adapted = adapt_scene_response(adapter_input, request=adapter_source, **adapter_args)
            else:
                adapted = await adapt_with_completion(request, adapter_input, job, source=adapter_source, **adapter_args)
            from .event_diagnostics import keep_semantic_status_honest
            keep_semantic_status_honest(job)
            semantic = job.get('semanticFinalization') or {}
            emit('log', f"[previs-adapter] Python 설계 보정 · {semantic.get('status', 'checked')} · "
                 f"미해결 {len(semantic.get('remainingIssues', []))}건")
            if job.get('sceneAdapterCompletion', {}).get('used'):
                completion = job['sceneAdapterCompletion']
                repair_status=(completion.get('revalidation') or {}).get('status', completion['status'])
                emit('log', f"[previs-adapter] 필수값 부분 보완 · 모델 {completion.get('actualModel') or completion['model']}"
                     f" · {repair_status} · 적용 {len(completion.get('applied', []))}개")
            value = adapted['direction']
            value = _registered_direction(value, job, registry_source,stage='adapted_registry',emit=emit,warning_only=True)
            _verify_execution(adapted['execution'],job,emit)
            if 'postureSupportDesign' in job and not repairing:
                from .posture_support import posture_support_issues
                remaining_supports = posture_support_issues(value, registry_source)
                job['postureSupportDesign']['remaining'] = remaining_supports
                if (job.get('postureSupportRepairs') or {}).get('design', {}).get('status') == 'proposed':
                    job['postureSupportRepairs']['design']['status'] = 'accepted' if not remaining_supports else 'partially_resolved'
                emit('log', f'[previs-support] 렌더 전 설계 재검증 · 잔여 {len(remaining_supports)}건')
            job['normalizedSceneDirection'] = adapted['normalized']
            job['normalizationChanges'] = adapted['changes']
            job['canonicalSceneStatus'] = 'recovered' if adapted.get('errors') else 'normalized'
            job.setdefault('directionAdjustments', []).extend(adapted['adjustments'])
            job['lastSceneDesignCandidate'] = value
            job['lastSceneDirectionCandidate'] = value
            design = adapted['execution']
            job['sceneDirection'] = value
            job['sceneAdapter'] = {'version': adapted['version'], 'conventions': adapted['conventions'],
                                   'normalizationChanges': adapted['changes'], 'status': 'authored_ready'}

        except (ValueError, TypeError, KeyError, AttributeError) as error:
            trace = getattr(error, 'scene_adapter_trace', None)
            if trace:
                if not isinstance(job.get('rawSceneDirection'),dict):job['rawSceneDirection'] = trace['raw']
                job['normalizedSceneDirection'] = trace['normalized']
                job['normalizationChanges'] = trace['changes']
                job['sceneAdapter'] = {'version':trace['version'], 'status':'failed'}
            issues = getattr(error, 'issues', None) or [{'path': 'scene', 'message': str(error)}]
            issue = str(error)
            job['canonicalSceneStatus'] = 'failed'
            job.setdefault('designValidation', []).append({'attempt': attempt, 'model': model,
                'error': issue, 'issues': issues,
                'issueDetails':deepcopy(getattr(error,'object_registry_report',{}).get('issueDetails'))
                    or validation_issue_details((trace or {}).get('direction') or value,issues,job['objectRegistry'])})
            emit('checkpoint', None)
            emit('log', '[previs-design] 검증 오류: ' + json.dumps(issues, ensure_ascii=False))
            reject_invalid_object_links(job, issues, 'scene_design')
            warnings_only = job.get('validationWarningsOnly')
            if job.get('regenerateIncomplete') and not warnings_only:
                raise SceneDesignError(str(error), issues) from error
            from ..scene.scene_recovery import recover_scene
            recovery_audit={'stage':'registry_recovery','status':'started','timestamp':time.time(),'limit':128,'decisions':[],'omitted':0}
            job.setdefault('objectRegistryValidation',{}).setdefault('recoveryAttempts',[]).append(recovery_audit)
            recovery_input=None
            registry_changes = []
            try:
                recovery_input = registered if registered is not None else value
                if warnings_only and group_cards and isinstance(recovery_input, dict) and 'beatsByCard' in recovery_input:
                    recovery_input = flatten_card_beats(recovery_input, len(cards), allow_partial=True)
                if not warnings_only:
                    recovery_input,registry_changes = recover_registered_objects(
                        job.get('rawSceneDirection'),job['objectRegistry'],registry_source,diagnostics=recovery_audit)
                    recovery_input = _registered_direction(recovery_input, job, registry_source,stage='recovery_registry',emit=emit,warning_only=True)
                if registry_changes:
                    job.setdefault('directionAdjustments',[]).extend(deepcopy(registry_changes))
                    job.setdefault('designValidation',[]).append({'stage':'registry_recovery',
                        'changes':deepcopy(registry_changes),'status':'revalidated'})
                if getattr(error,'object_registry_report',None) and not warnings_only:
                    # A repaired registry now enters the same structural and
                    # semantic adapter as a normal response, with its existing
                    # single completion budget; never bypass that pass.
                    recovered = await adapt_with_completion(request,{'structuredContent':recovery_input},job,
                        source=current_request if revising else request_sources(current_request,history),
                        duration=job['duration'],titles=job.get('scenarioTitles') or ())
                else:
                    recovered = recover_scene(recovery_input,
                        source=current_request if revising else request_sources(current_request, history), duration=job['duration'],
                        titles=job.get('scenarioTitles') or (), skip_overlapping_actions=bool(warnings_only),
                        partial_execution=bool(job.get('previsPartialExecution')))
                _registered_direction(recovered['direction'], job, registry_source,stage='recovered_registry',emit=emit,warning_only=True)
                _verify_execution(recovered['execution'],job,emit)
                recovery_audit['status']='revalidated'
            except (ValueError, TypeError, KeyError, AttributeError) as recovery_error:
                recovery_audit.update(status='revalidated_failed',errorType=type(recovery_error).__name__,error=str(recovery_error))
                job.setdefault('designValidation', []).append({'stage':'local_recovery',
                    'error':str(recovery_error), 'issues':getattr(recovery_error,'issues',[]),
                    'issueDetails':deepcopy(getattr(recovery_error,'object_registry_report',{}).get('issueDetails'))
                        or validation_issue_details(recovery_input,getattr(recovery_error,'issues',[]),job['objectRegistry'])})
                emit('log', '[previs-design] 실행 가능한 장면 복구 실패: ' + str(recovery_error))
                conflicts = getattr(recovery_error, 'issues', [])
                reject_invalid_object_links(job, conflicts, 'local_recovery')
                if (repairing or len(conflicts) != 1 or conflicts[0].get('kind') != 'occupied_hand'
                        or job.get('ownershipDesignRepair')):
                    continue
                from .ownership_repair import repair_missing_release
                repair = job['ownershipDesignRepair'] = {'status': 'requested', 'model': model,
                                                         'conflict': deepcopy(conflicts[0])}
                recovery_audit['ownershipDesignRepair'] = repair
                emit('log', f"[previs-feedback] 손 점유 보정 요청 · {model} · "
                     f"{conflicts[0]['subject']} {conflicts[0]['hand']} · "
                     f"{conflicts[0]['heldProp']} → {conflicts[0]['target']}")
                emit('checkpoint', None)
                try:
                    recovered = await repair_missing_release(request, model, recovery_input, registry_source,
                        job['duration'], job.get('scenarioTitles') or (), conflicts[0], repair)
                    _registered_direction(recovered['direction'], job, registry_source,
                                          stage='ownership_repair_registry', emit=emit, warning_only=True)
                    _verify_execution(recovered['execution'], job, emit)
                except (ValueError, TypeError, KeyError, RuntimeError, OSError) as repair_error:
                    repair.update(status='failed', error=str(repair_error))
                    emit('log', '[previs-feedback] 손 점유 보정 미채택 · ' + str(repair_error))
                    continue
                repair['status'] = 'accepted'
                recovery_audit['status'] = 'revalidated'
                emit('log', '[previs-feedback] 손 점유 보정 채택 · 소유 해제 및 후속 잡기 재검증 완료')
            finally:
                recovery_audit['finishedAt']=time.time()
                emit('log', f"[previs-registry] 복구 판단 · {recovery_audit['status']} · "
                     f"검토 {len(recovery_audit['decisions']) + recovery_audit['omitted']}건")
            design, value = recovered['execution'], recovered['direction']
            job.setdefault('designValidation',[]).append({'stage':'local_recovery',
                'status':'recovered','issues':deepcopy(recovered.get('errors') or issues)})
            job['normalizedSceneDirection'] = recovered['normalized']
            job['normalizationChanges'] = recovered['changes']
            job['canonicalSceneStatus'] = 'recovered'
            job['sceneDirection'] = value
            job.setdefault('directionAdjustments', []).extend(recovered['adjustments'])
            job['sceneAdapter'] = {'version':1, 'status':'recovered',
                'conventions':recovered['conventions'], 'normalizationChanges':recovered['changes']}
            if warnings_only:
                findings = [*issues, *(row for row in recovered['errors'] if row not in issues)]
                _record_validation_warning(job, {'issues': findings}, 'scene_design')
                emit('log', f'[previs-validation] 장면 설계 불일치 기록 · 문제 {len(findings)}건 · 실행 계속')
            emit('log', '[previs-design] Python 복구 후 생성 계속: ' + json.dumps({
                'issues':recovered.get('errors',[]), 'changes':recovered['changes']}, ensure_ascii=False))
        finally:
            job.setdefault('pipelineTiming',{})['normalization_and_recovery']=time.monotonic()-adapter_started
        recovery_issues = [
            {**change, 'message': message}
            for change in job.get('normalizationChanges', [])
            if (message := {
                'expression_unresolved': '표정을 확정하지 못해 사용자 장면 지시를 최종 영상에 유지합니다.',
                'unverified_track_reference': '대상 참조가 확정되지 않은 동작만 최종 영상에 위임합니다.',
                'unverified_throw_trajectory': '던지는 팔 동작은 유지하고 미확정 소품 궤적은 최종 영상에 위임합니다.',
                'unverified_track_physics': '실행 조건을 충족하지 못한 소품 물리 동작만 최종 영상에 위임합니다.',
                'overlapping_action_skipped': '같은 인물의 같은 동작 채널에서 겹친 동작을 건너뛰었습니다.',
                'invalid_execution_item_skipped': '보정할 수 없는 실행 항목을 건너뛰고 원문 지시를 유지합니다.',
                'unverified_locomotion_prop': '이동은 유지했지만 함께 사용하는 소품과 손 연결은 미확정입니다.',
                'unverified_continuity_deferred': '충돌하는 연속성 값은 미확정으로 남겼습니다.',
                'unverified_movement_destination': '이동 목적지를 확정할 수 없어 프리비즈에서는 제자리를 유지하고 원래 동작을 최종 영상에 위임합니다.',
            }.get(change.get('reason')))
        ]
        _record_validation_warning(job, {'issues': recovery_issues}, 'partial_direction_recovery')
        if recovery_issues:
            emit('log', f'[previs-validation] 부분 보정 · 미확정 동작·조건 {len(recovery_issues)}건 위임 · 실행 계속')
        if scene_assets:
            selected = {asset['id'] for asset in candidates}
            proposals = [row for row in asset_proposals if isinstance(row, dict) and isinstance(row.get('assetId'), str)
                         and row['assetId'] in selected] if isinstance(asset_proposals, list) else []
            bindings, issues = resolve_scene_asset_bindings(scene_assets, design['subjects'],
                saved=job['previsAssetBindings'], proposals=proposals, request=registry_source,
                auto_assign_cast=True, role_order=[row['id'] for row in registry['objects'] if row['required']])
            job['previsAssetBindings'] = bindings
            job['previsCastingReport'].extend(issues)
        from .event_diagnostics import keep_semantic_status_honest
        keep_semantic_status_honest(job)
        job['sceneDesign'] = design
        job['plan'] = legacy_plan(design)
        job['pipeline'] = {'version': 'direction-v2', 'model': actual_model,
                           'initialDesignModel':job.get('initialDesignModel') or job['chatModel'],
                           'repairModel':job.get('repairModel') or DEFAULT_REPAIR_MODEL}
        if repairing:
            budget.update(status='accepted_for_execution',revalidation={'status':job['canonicalSceneStatus'],
                'changes':deepcopy(job.get('normalizationChanges',[]))})
        if job.get('normalizationChanges'):
            emit('log', '[previs-normalization] ' + json.dumps(job['normalizationChanges'], ensure_ascii=False))
        if job.get('designValidation'):
            emit('log', '[previs-validation-history] ' + json.dumps(job['designValidation'], ensure_ascii=False))
        emit('checkpoint', None)
        emit('log', '[previs-design] 장면 설계 검증 완료 · Python 실행 준비')
        return design
    failures = job.get('designValidation') or []
    detail = failures[-1].get('error', '알 수 없는 형식 오류') if failures else '알 수 없는 형식 오류'
    if repairing:
        budget.update(status='rejected',revalidation={'status':'failed','issues':deepcopy(failures)})
    emit('checkpoint', None)
    raise SceneDesignError('장면 정규화·실행 검증 실패: ' + str(detail),
                           failures[-1].get('issues') if failures else None, stage='scene_normalization')
