"""Compile and execute a prepared scene, then retain measured execution results."""
import json
import logging
import time
from collections import Counter
from pathlib import Path
from traceback import extract_tb
import httpx
from copy import deepcopy
from uuid import uuid4
from ..integrations.cloud_python import (
    HIGGSFIELD_PYTHON_BYTES, check_cloud_python_size, pack_cloud_scene_python, prepare_cloud_python,
)
from .rendering import completion_outcome, critical_visibility_issues, finalize_current_previs
from .execution_assets import bind_execution_assets
from .compiler import compile_scene
from ..integrations.remote_tools import operation_recovery_needed
from ..scene.scene_contract import legacy_plan
from ..scene.scene_execution_audit import (
    locomotion_findings, required_locomotion_checks, source_design_gaps, source_locomotion_events,
)
from ..scene.scene_intent import assess_intent, request_sources
from .adaptation import prepare_execution, review_prepared_execution
from .projects import DeferredPrevisConnection, invoke, ensure_project
from .policy import RUNTIME_CORRECTION_LIMIT
from .quality_control import (
    REPAIR_LIMIT, confirmed_runtime_findings, preserves_unaffected_execution, propose_scoped_repair,
    repair_preflight, video_grip_detail,
)

class SceneQualityGateError(RuntimeError):
    """The accepted remote scene cannot be rendered under the required quality policy."""


class RequiredLocomotionError(SceneQualityGateError):
    """Required travel cannot be treated as a reusable stationary preview."""


class SceneDesignError(RuntimeError):
    """Confirmed scene-data/ROI failure that the original model may revise."""

    def __init__(self, message, issues=None, *, stage='scene_design'):
        self.stage = stage
        self.issues = issues or [{'path': 'execution', 'message': message}]
        super().__init__(message)


def _log_projection_warnings(warnings, job_id, emit):
    labels = {'too_small': '화면 점유 부족', 'too_large': '화면 점유 과다',
              'outside_frame': '화면 이탈', 'behind_camera': '카메라 뒤 대상'}
    groups = {}
    for row in warnings:
        if not isinstance(row, dict) or type(row.get('frame')) is not int or row['frame'] < 1:
            continue
        for issue in row.get('issues', []):
            key = (row.get('framing', '?'), tuple(row.get('focus') or ()), issue, row.get('phase'))
            groups.setdefault(key, {})[row['frame']] = row

    # The Blender scene contract starts at frame 1 and runs at 24 fps.
    for (framing, focus, issue, phase), by_frame in sorted(groups.items(), key=lambda group: min(group[1])):
        ranges = []
        for frame in sorted(by_frame):
            if ranges and frame == ranges[-1][1] + 1:
                ranges[-1][1] = frame
            else:
                ranges.append([frame, frame])
        spans = []
        for start, end in ranges[:3]:
            start_seconds, end_seconds = (start - 1) / 24, (end - 1) / 24
            if start == end:
                spans.append(f'{start} ({start_seconds:.2f}초)')
            else:
                spans.append(f'{start}~{end} ({start_seconds:.2f}~{end_seconds:.2f}초)')
        if len(ranges) > 3:
            spans.append(f'외 {len(ranges) - 3}구간')
        phase_label = {'transition': ' · 전환 중', 'target': ' · 목표 구도'}.get(phase, '')
        emit('log', f"[previs-camera] 구도 검사 · {framing} · {labels.get(issue, issue)}{phase_label}"
             f" · 대상 {', '.join(focus) or '?'} · 프레임 {', '.join(spans)} · 총 {len(by_frame)}프레임")
        logging.getLogger('uvicorn.error').debug(
            'job=%s [previs-camera] 구도 검사 측정 · %s', job_id,
            json.dumps(by_frame[ranges[0][0]], ensure_ascii=False))


def execution_validation_issues(validation):
    """Keep every failed runtime check and subject in one model feedback batch."""
    issues = []
    for check, result in validation.items():
        if not isinstance(result, dict) or result.get('passed') is not False:
            continue
        if check == 'visibility' and 'criticalIssues' in result:
            issues.extend({'path': check, 'status': 'mismatch', **row}
                          for row in critical_visibility_issues(validation))
            continue
        subjects = result.get('subjects') or []
        blocked = [s for s in subjects if isinstance(s, dict) and s.get('blockedBodyFrames', 0) > 0]
        if blocked:
            issues.extend({'path': check, 'message': 'Subject visibility failed', **s} for s in blocked)
        else:
            details={k:v for k,v in result.items() if k not in ('checks','subjects')}
            if not details.get('issues'):
                details['checks']=[r for r in result.get('checks',[]) if isinstance(r,dict)
                    and r.get('status') not in ('observed','matched','pass','not_applicable')]
            evidence = details.get('issues') or details.get('checks') or []
            status = 'unverified' if evidence and all(row.get('status') == 'unverified' for row in evidence) else 'mismatch'
            issues.append({'path': check, 'message': 'Runtime validation failed', 'status': status, 'details': details})
    return issues or [{'path': 'execution', 'message': 'Runtime validation failed', 'details': validation}]


def record_previs_validation_skip(job, stage, issues, emit):
    """Keep skipped findings available to quality review and the original request."""
    if not issues:
        return
    records = job.setdefault('previsValidationSkips', [])
    entry = {'stage': stage, 'status': 'skipped', 'issues': deepcopy(issues)}
    if entry not in records:
        records.append(entry)
        emit('log', f'[previs-validation] {stage} · {len(issues)}건 기록 후 계속')
        emit('checkpoint', None)


def gate_required_locomotion(job, source, design, emit, *, runtime=None):
    if job.get('previsExecution') == 'spatial_v1' and 'sourceRequiredEvents' in job:
        events = [row for row in job['sourceRequiredEvents'] if row['eventId'].startswith('travel_')]
    else:
        registry = (job.get('objectRegistry') or {}).get('objects') or design['subjects']
        events = list(source_locomotion_events(source, registry))
    if not events:
        return
    direction = job.get('sceneDirection') or {}
    rows = required_locomotion_checks(events, direction, design, source=source, runtime=runtime)
    if job.get('previsExecution') == 'spatial_v1':
        trace = {row['requirementId']: row for row in job.get('requiredActionTrace', ())}
        for row in rows:
            authored = trace.get(row['eventId'])
            if authored:
                row['design'] = 'represented' if authored['design'] == 'present' else 'missing'
                row['actionIds'] = authored['actionIds']
    stage, expected = ('runtime', 'verified') if runtime is not None else ('preflight', 'planned')
    issues = locomotion_findings(rows, expected)
    job.setdefault('requiredLocomotion', {})[stage] = rows
    if issues:
        if job.get('previsPartialExecution'):
            record_previs_validation_skip(job, f'locomotion_{stage}', issues, emit)
            return
        job['sceneRenderGate'] = {'status': 'blocked_required_locomotion', 'issues': issues}
        emit('log', f'[previs-locomotion] 필수 이동 검증 실패 · 단계={stage} · ' + ' | '.join(
            f"장면 {row['sourceCard'] + 1} · {row['subject']} · {row['reason']}"
            + (f" · {row['interval'][0]:g}~{row['interval'][1]:g}초 · 이동 {row['distanceMetres']:.2f}m"
               if 'distanceMetres' in row else '')
            + (f" · 실측 {row['measuredDistanceMetres']:.2f}m" if 'measuredDistanceMetres' in row else '')
            for row in issues))
        emit('checkpoint', None)
        first = issues[0]
        descriptions = {
            'stationary_root': '출발 위치와 도착 위치가 같거나 이동 거리가 너무 짧습니다.',
            'locomotion_track_missing': '필수 걷기 또는 달리기 동작이 실행 계획에 없습니다.',
            'motion_window_too_short': '이동 거리에 비해 배정된 시간이 짧습니다.',
            'missing_boundary_samples': '출발 또는 도착 프레임의 위치 측정값이 없습니다.',
            'measured_travel_shortfall': '실제 이동 거리가 계획보다 짧습니다.',
            'measured_destination_mismatch': '실제 도착 위치가 계획과 다릅니다.',
        }
        reason = descriptions.get(first['reason'], '이동 경로와 시간 정보를 확인하세요.')
        raise RequiredLocomotionError(f'장면 {first["sourceCard"] + 1}의 필수 이동을 확인하지 못했습니다. {reason}')

def gate_required_visibility(job, validation, emit):
    issues = critical_visibility_issues(validation)
    if not issues:
        return
    gate = job.setdefault('sceneRenderGate', {})
    if gate.get('status') in (None, 'ready', 'blocked_required_visibility'):
        gate['status'] = 'ready_with_warnings'
    recorded = gate.setdefault('issues', [])
    recorded.extend(row for row in deepcopy(issues) if row not in recorded)
    record_previs_validation_skip(job, 'required_visibility', issues, emit)


def critical_execution_issues(job, validation, quality, *, measurement_failed=False):
    """Use measured failures and explicit requirements, not advisory AI findings."""
    required = validation.get('requiredMeasurements') or {}
    critical = [
        {'path': 'requiredMeasurements', **row}
        for row in required.get('issues', [])
        if row.get('status') in ('missing', 'mismatch', 'unmet', 'failed')
    ]
    if job.get('previsExecution') == 'spatial_v1':
        from .spatial_execution import inferred_head_tracking

        details = [row for row in critical if inferred_head_tracking(job, row)]
        job['spatialQualityWarnings'] = [{**row, 'reason': 'inferred_head_tracking_accuracy'} for row in details]
        critical = [row for row in critical if row not in details]
    for key in ('contacts', 'visibility', 'camera'):
        check = validation.get(key) or {}
        if check.get('passed') is False and check.get('status') != 'unverified':
            evidence = check.get('issues') or check.get('checks') or []
            if any(row.get('status') != 'unverified' for row in evidence) or not evidence:
                critical.extend(execution_validation_issues({key: check}))
    support = (job.get('sceneState') or {}).get('supportValidation') or {}
    support_issues = {}
    for row in support.get('issues', []):
        key = (row.get('subject'), row.get('target'), row.get('reason'))
        if key not in support_issues:
            support_issues[key] = {'path': 'supportValidation', **row, 'samples': 0}
        support_issues[key]['samples'] += 1
    critical.extend(support_issues.values())
    critical.extend(row for row in quality.get('issues', []) if row.get('status') != 'unverified' and (
        row.get('kind') in ('required_execution_violation', 'subject_missing', 'prohibited_action_present')
        or row.get('reason') == 'source_scenes_unrepresented'
        or row.get('kind') in ('source_blocking_action_missing', 'source_pass_by_missing', 'source_camera_sequence_missing',
                               'source_item_action_missing', 'source_possession_missing')
    ))
    if (job.get('previsFallback') or {}).get('mode') == 'minimal':
        critical.append({'path': 'sceneDesign', 'reason': 'minimal_scene_missing_requested_execution'})
    if measurement_failed:
        critical.append({'path': 'requiredMeasurements', 'reason': 'measurement_audit_failed', 'status': 'unverified'})
    return [row for row in critical if not video_grip_detail(row)]


def verify_source_blocking_repair(before, after, original, revised, source, feedback):
    """Require real coverage gains and preserve contracts outside the source cards."""
    def gaps(plan):
        return Counter((row['sourceCard'], row['kind'], row.get('subject'), row.get('action'), row['sourceQuote'])
                       for row in source_design_gaps(source, plan))

    old_gaps, new_gaps = gaps(before), gaps(after)
    if new_gaps - old_gaps or not old_gaps - new_gaps:
        raise ValueError('source_blocking_repair_did_not_restore_execution')

    cards = {row['sourceCard'] for row in feedback}
    for field in ('subjects', 'background', 'relations', 'initialOwnership', 'appearanceDefaults'):
        if original.get(field) != revised.get(field):
            raise ValueError('source_blocking_repair_changed_shared_direction')
    if [b for b in original.get('beats', ()) if b.get('card') not in cards] != [
            b for b in revised.get('beats', ()) if b.get('card') not in cards]:
        raise ValueError('source_blocking_repair_changed_unrelated_cards')

    def actions(plan):
        keys = ('sourceCard', 'subject', 'action', 'target', 'hand', 'ownership', 'releaseTarget')
        return Counter(tuple(t.get(key) for key in keys) for t in plan.get('tracks', ())
                       if t.get('action') != 'idle' and t.get('sourceCard') in cards)

    removed = actions(before) - actions(after)
    head_touch_gaps = {(row['sourceCard'], row['subject']) for row in feedback if row.get('action') == 'head_touch'}
    added = actions(after) - actions(before)
    for key in list(removed):
        card, actor, action, target, _, ownership, release = key
        if ((card, actor) in head_touch_gaps and action == 'reach' and target in (None, actor)
                and ownership is None and release is None
                and any(row[:3] == (card, actor, 'touch_head') for row in added)):
            del removed[key]
    if removed:
        raise ValueError('source_blocking_repair_removed_existing_action')

    def requirements(direction):
        return Counter(json.dumps({k: v for k, v in row.items() if k not in ('id', 'beats')},
                                  ensure_ascii=False, sort_keys=True)
                       for row in direction.get('requirements', ()))

    if requirements(original) - requirements(revised):
        raise ValueError('source_blocking_repair_removed_source_requirement')

    def unrelated(plan, name):
        return [{k: v for k, v in row.items() if k != 'sourceBeat'} for row in plan.get(name, ())
                if row.get('sourceCard') not in cards]

    if any(unrelated(before, name) != unrelated(after, name) for name in ('tracks', 'scenes')):
        raise ValueError('source_blocking_repair_changed_unrelated_timing')


def verify_runtime_repair_coverage(before, after, feedback):
    """Preserve represented source cards and actions when repairing an executed scene."""
    from ..scene.scene_contract import action_channel

    def actions(plan):
        return Counter((track.get('sourceCard'), track['subject'], track['action'], track.get('target'))
                       for track in plan.get('tracks', ()) if track.get('sourceCard') is not None
                       and track['action'] not in ('idle', 'speak'))

    old, new = actions(before), actions(after)
    old_cards = {key[0] for key in old}
    new_cards = {key[0] for key in new}
    if old_cards - new_cards:
        raise ValueError(f'runtime_repair_removed_source_cards: {sorted(old_cards - new_cards)}')
    repaired = {(row.get('subject'), row.get('action'), row.get('target')) for row in feedback
                if row.get('subject') and row.get('action')}
    replacements = Counter()
    for (card, actor, action, _), count in (new - old).items():
        replacements[card, actor, action_channel(action)] += count
    for (card, actor, action, target), count in (old - new).items():
        # A measured track may change its target or action to resolve the error.
        # It still needs the same actor in the same card on the same channel.
        channel = (card, actor, action_channel(action))
        if (actor, action, target) not in repaired or replacements[channel] < count:
            raise ValueError(f'runtime_repair_removed_existing_action: card={card} actor={actor} action={action}')
        replacements[channel] -= count


def causal_execution_feedback(issues, design):
    kinds = {'hold_contact', 'character_contact', 'prop_interaction', 'prop_final_state',
             'root_execution', 'ownership', 'ownership_transfer', 'transfer_ownership_maintenance'}
    props = {row['id'] for row in design.get('subjects', []) if row.get('kind') == 'prop'}
    tracks = design.get('tracks', [])
    findings = []
    for issue in issues:
        kind = issue.get('kind')
        if (issue.get('status') == 'unverified' or
                (kind not in kinds and issue.get('path') != 'contacts')):
            continue
        if kind == 'root_execution' and issue.get('subject') not in props:
            continue
        checks = (issue.get('details') or {}).get('checks', [])
        objects = {row.get(key) for row in [issue, *checks] for key in ('subject', 'target', 'prop', 'owner')} - {None}
        related = [track for track in tracks
                   if objects.intersection(track.get(key) for key in ('subject', 'target', 'interactionTarget', 'releaseTarget'))]
        if not related:
            continue
        findings.append({**issue, 'repairScope': 'action_dependency',
                         'relatedTracks': [{key: track[key] for key in (
                             'subject', 'action', 'target', 'interactionTarget', 'releaseTarget',
                             'hand', 'ownership', 'start', 'end', 'sourceBeat', 'sourceCard', 'motion'
                         ) if track.get(key) is not None} for track in related],
                         'initialOwnership': [row for row in design.get('initialOwnership', [])
                                              if row.get('prop') in objects]})
    return findings


async def _build_remote_scene(client, job, code, prepared_code, emit):
    if isinstance(client, DeferredPrevisConnection):
        await client.ready(job, emit)
    project_id = await ensure_project(client, job, emit)
    content = await invoke(client, 'get_project', {'projectId': project_id}, emit)
    project = content.get('project') or {}
    revision = project.get('revision')
    sequence = project.get('sceneSequence', project.get('appliedSceneSequence'))
    if type(revision) is not int or type(sequence) is not int:
        raise RuntimeError('프로젝트 리비전 정보를 확인하지 못했습니다.')
    if project.get('activeOperationId'):
        raise RuntimeError('기존 프로젝트 작업이 실행 중입니다. 중복 실행을 중단했습니다.')
    operation_id = 'scene-' + uuid4().hex[:20]
    record = {'projectId': project_id, 'operationId': operation_id, 'status': 'submitted', 'code': code}
    job.setdefault('codeOperations', []).append(record)
    job['composition'] = {'state': 'building', 'projectId': project_id}
    emit('checkpoint', None)
    emit('log', '[previs-scene] Python 장면·동작·카메라 구성 시작')
    remote_started=time.monotonic()
    try:
        content = await invoke(client, 'run_python', {
            'projectId': project_id, 'operationId': operation_id, 'revision': revision,
            'expectedSceneSequence': sequence, 'waitSeconds': 8,
            'code': prepared_code,
        }, emit)
    except (RuntimeError, TimeoutError, ConnectionError, httpx.RequestError) as error:
        if not operation_recovery_needed(error):
            raise
        record['status'] = 'unknown'
        emit('checkpoint', None)
        emit('log', '[previs-recovery] 장면 구성 중 연결 중단 · 기존 작업 상태 재확인')
        content = await invoke(client, 'get_operation', {
            'projectId': project_id, 'operationId': operation_id,
        }, emit)
    job.setdefault('pipelineTiming',{})['remote_build_wall']=time.monotonic()-remote_started
    operation = content.get('operation') or {}
    if operation.get('projectId') != project_id or operation.get('id') != operation_id:
        record['status'] = 'unknown'
        emit('checkpoint', None)
        raise RuntimeError('원격 작업 식별자가 일치하지 않습니다. 재실행하지 않았습니다.')
    record['status'] = operation.get('status', 'unknown')
    emit('checkpoint', None)
    if operation.get('status') != 'succeeded':
        error = operation.get('error') or content.get('error') or {}
        message = str(error.get('message') or error)
        if error.get('code') == 'PYTHON_EXCEPTION' and 'Python camera framing could not fit focus geometry' in message:
            raise SceneDesignError(message, stage='remote_scene_build')
        raise RuntimeError('Python 장면 실행 실패: ' + message)
    from .diagnostics import load_scene_diagnostics
    diagnostics_started=time.monotonic()
    execution_result = await load_scene_diagnostics(client, operation, job, emit, invoke=invoke)
    job['pipelineTiming']['diagnostics_transfer']=time.monotonic()-diagnostics_started
    return project_id, operation_id, operation, execution_result


def execution_preparation_issues(job, design):
    """Find structural loss independently of source-event coverage."""
    present = {row['id'] for row in design['subjects']}
    registry = (job.get('objectRegistry') or {}).get('objects', ())
    issues = [{'kind': 'required_actor_missing', 'objectId': row['id']}
              for row in registry if row.get('required') and row.get('kind') in ('human', 'quadruped', 'bird')
              and row['id'] not in present]
    issues.extend({'kind': 'event_identity_unresolved', **row} for row in job.get('eventReferenceRecovery', ())
                  if row.get('reason') == 'event_identity_unresolved' and row.get('objectId') not in present)
    from ..resources.scene_interaction import _OPERATION_KINDS
    from ..resources.scene_props import scene_prop_key
    subjects = {row['id']: row for row in design['subjects']}
    for index, track in enumerate(design.get('tracks', ())):
        action = track['action']
        expected = _OPERATION_KINDS.get(action)
        if not expected or not track.get('eventIds'):
            continue
        target = subjects.get(track.get('target'))
        context = {'track': index, 'action': action, 'eventIds': track['eventIds']}
        if not target or target['kind'] != 'prop' or scene_prop_key(target) not in expected:
            issues.append({'kind': 'incompatible_event_operation', **context, 'target': track.get('target')})
            continue
        if action in ('chop', 'pour', 'write'):
            operand = subjects.get(track.get('interactionTarget'))
            if not operand or operand['kind'] != 'prop' or operand['id'] == target['id']:
                issues.append({'kind': 'event_operation_operand_missing', **context})
    issues.extend({'kind': 'scene_support_unresolved', **row}
                  for row in job.get('sceneSupportPlacements', ()) if row['status'] == 'conflict')
    for ref in (job.get('sceneInformationPreservation') or {}).get('references', ()):
        if not ref.get('path', '').endswith('.focus'):
            continue
        focus = ref.get('resolvedId')
        if not focus or not any(shot.get('sourceCard', 0) == ref.get('sourceCard')
                                and focus in shot['camera']['focus'] for shot in design.get('scenes', ())):
            issues.append({'kind': 'explicit_camera_target_unresolved', 'sourceCard': ref.get('sourceCard'),
                           'objectId': focus or ref['objectId'], 'path': ref['path']})
    state = job.get('eventStateDesign') or {}
    trace = job.get('requiredEventTrace') or {}
    active_tracks = [track for track in design.get('tracks', ()) if track.get('action') != 'idle']
    projected = [action for beat in (job.get('rawSceneDirection') or {}).get('beats', ())
                 for action in beat.get('actions', ()) if action.get('action') != 'idle']
    accepted = {row['eventId'] for row in state.get('accepted', ())}
    projected_events = {ident for action in projected for ident in action.get('eventIds', ())}
    executed_events = {ident for track in active_tracks for ident in track.get('eventIds', ())}
    issues.extend({'kind': 'required_event_tracks_missing', 'eventId': ident}
                  for ident in sorted((accepted & projected_events) - executed_events))
    if not active_tracks:
        if projected or trace.get('events') or any(row.get('actions') for row in state.get('authored', ())):
            issues.append({'kind': 'no_required_action_executable'})
    return issues


def verify_execution_preparation(job, design, emit):
    issues = execution_preparation_issues(job, design)
    skipped = []
    if job.get('previsPartialExecution'):
        deferred_events = {
            ident: row
            for warning in job.get('pythonValidationWarnings', ())
            if warning.get('stage') == 'partial_direction_recovery'
            for row in warning.get('issues', ())
            if row.get('status') == 'deferred'
            for ident in (row.get('originalAction') or {}).get('eventIds', ())
        }
        for issue in issues:
            deferred = deferred_events.get(issue.get('eventId'))
            if issue['kind'] == 'required_event_tracks_missing' and deferred is not None:
                action = deferred['originalAction']
                skipped.append({**issue, 'subject': action.get('subject'), 'action': action.get('action'),
                                'reason': deferred.get('reason'), 'delegatedToVideo': True})
            else:
                skipped.append(issue)
        issues = []
    trace = job.get('requiredEventTrace') or {}
    attempt = (trace.get('attempts') or [{}])[-1]
    events = [row for row in attempt.get('events', ()) if row['status'] in ('missing', 'mismatch')]
    space = job.get('spatialImplementation') or {}
    # Structural readiness permits a partial render. Keep source coverage and
    # actual measurements separate from that ability to submit Blender code.
    job['executionPreparation'] = {
        'status': 'blocked' if issues else 'ready_with_warnings' if skipped or events or space.get('issues') else 'ready',
        'issues': issues, 'skipped': skipped,
        'sourceCoverage': {'unresolvedEventIds': [row['eventId'] for row in events],
                           'spatialIssues': deepcopy(space.get('issues', []))},
    }
    record_previs_validation_skip(job, 'execution_references', skipped, emit)
    if issues:
        job['sceneRenderGate'] = {'status': 'blocked_execution_references', 'issues': issues}
        emit('checkpoint', None)
        raise SceneQualityGateError('필수 객체 또는 동작을 실행 계획에 연결하지 못했습니다.')


async def run_scene(client, job, design, history, emit,*,correction_request=None, prepared=False, review_request=None, resume_prepared=False):
    job['sceneRenderGate'] = {'status': 'pending'}
    prepared_started=time.monotonic()
    if resume_prepared:
        package = job['preparedExecution']
        blocking_source = package['source']
        measurement_direction = package['measurements']
        motion_code = package['motionCode']
        display_changes = job.get('previsDisplayChanges', ())
        control_holds = job.get('previsControlHolds', ())
        scoped_quality = bool(job.get('scopedExecutionQuality'))
    else:
        if not prepared and job.get('previsFallback',{}).get('used') and job['previsFallback'].get('mode')!='recovered':
            from ..scene.scene_contract import validate_scene
            design=validate_scene(design,job['duration'])
            warning={'kind':'previs_fallback','status':'unverified','reason':'minimum_or_existing_scene',
                     'mode':job['previsFallback']['mode']}
            job['sceneAdapter']={'status':'execution_ready_with_warnings','unresolved':[warning],
                                 'executionIntegrity':{'passed':False,'issues':[warning]}}
            job['serverSceneCorrection']={'runtime':{},'changes':[]}
            job['sceneState']={'warnings':[warning]}
            job['relationQuality']={'status':'warning','passed':False}
        elif not prepared:
            design = prepare_execution(design, job, emit)
        if job.get('executionAgentEnabled'):
            design = bind_execution_assets(job, design)
        blocking_source = job.get('request', '') if job.get('baseSnapshot') else (
            job.get('scenePrompt') or job.get('request', ''))
        if job.get('sceneDirection') and blocking_source:
            issues = source_design_gaps(blocking_source, design)
            job['designCoverage'] = {'status': 'issues_found' if issues else 'no_gaps_detected', 'issues': issues}
            for row in issues[:6]:
                emit('log', f"[previs-design-coverage] 씬 {row['sourceCard'] + 1} · "
                     f"{row.get('message') or '원문에 명시된 필수 동작 누락'} · {row['sourceQuote']}")
        scoped_quality = bool(job.get('scopedExecutionQuality'))
        spatial_auto = job.get('previsExecution') == 'spatial_v1' and job.get('spatialLayout') is None
        if scoped_quality and job.get('sceneDirection') and blocking_source and not spatial_auto:
            design, findings = await repair_preflight(correction_request, job, design, blocking_source, emit)
            confirmed = [row for row in findings if row['status'] in ('mismatch', 'missing')]
            emit('log', f'[previs-validation] 실행 전 원문 대조 · 핵심 {len(confirmed)}건 · 미확정 {len(findings) - len(confirmed)}건')
        if review_request is not None and not scoped_quality:
            design = await review_prepared_execution(review_request, job, design, emit)
            preflight = job.get('executionPreflight') or {}
            if job.get('regenerateIncomplete') and preflight.get('status') == 'issues_found':
                if not job.get('validationWarningsOnly'):
                    raise SceneDesignError('실행 전 검증에서 새 설계가 필요한 불일치가 확인됐습니다.',
                                           preflight.get('issues'), stage='execution_preflight')
                emit('log', '[previs-validation] 실행 전 검증 불일치 기록 · 실행 계속')
        if not job.get('executionAgentEnabled'):
            design = bind_execution_assets(job, design)
        if job.get('designCoverage'):
            coverage = job['designCoverage']
            if scoped_quality or (job.get('executionPreflight') or {}).get('patchedPaths'):
                issues = source_design_gaps(blocking_source, design)
                coverage.update(status='issues_found' if issues else 'no_gaps_detected', issues=issues)
            from ..scene.scene_execution_audit import required_event_coverage
            raw_direction = job.get('rawSceneDirection') or job.get('sceneDirection') or {}
            events = required_event_coverage(job.get('sourceRequiredEvents', ()), raw_direction, design, source=blocking_source)
            if events:
                coverage['requiredEvents'] = events
                raw_missing = sum(row['design'] == 'missing' for row in events)
                execution_missing = sum(row['execution'] == 'missing' for row in events)
                possession_missing = sum(row.get('executionPossession') == 'missing' for row in events)
                emit('log', f'[previs-design-coverage] 필수 사건 {len(events)}건 · 최초 설계 누락 {raw_missing}건'
                            f' · 실행 트랙 누락 {execution_missing}건 · 소지 조건 누락 {possession_missing}건')
            emit('log', f"[previs-design-coverage] Blender 실행 전 원문 대조 · 설계 누락 {len(coverage['issues'])}건")
        from ..scene.scene_measurement_requirements import (
            extract_measurement_requirements, preserves_pickup_actions, realize_cradle_goals,
        )
        measurement_direction = await extract_measurement_requirements(
            correction_request, job, design, blocking_source, emit)
        design = realize_cradle_goals(design, measurement_direction, blocking_source)
        if job.get('previsExecution') == 'spatial_v1' and job.get('spatialLayout') is None:
            from .spatial_execution import automatic_space_plan, verify_spatial_passage_references
            from .spatial_phases import record_execution, record_requirements
            if not (job.get('spatialPipeline') or {}).get('requirements'):
                record_requirements(job, blocking_source, design['subjects'])
            try:
                design = automatic_space_plan(job, design)
                topology_skip = job['spatialImplementation'].get('topologySkip')
                if topology_skip:
                    emit('log', f"[previs-space] 연결 공간 검증 스킵 · {topology_skip['message']} · 기존 장면으로 계속")
                else:
                    try:
                        verify_spatial_passage_references(job, design)
                    except ValueError as error:
                        if not job.get('previsPartialExecution'):
                            raise
                        record_previs_validation_skip(job, 'spatial_passage',
                                                      [{'message': str(error)}], emit)
                if (job.get('spatialTopologyInferred') or {}).get('internalRoute') and job.get('designCoverage'):
                    from ..scene.scene_execution_audit import required_event_coverage
                    issues = source_design_gaps(blocking_source, design)
                    raw_direction = job.get('rawSceneDirection') or job.get('sceneDirection') or {}
                    job['designCoverage'].update(
                        status='issues_found' if issues else 'no_gaps_detected', issues=issues,
                        requiredEvents=required_event_coverage(
                            job.get('sourceRequiredEvents', ()), raw_direction, design, source=blocking_source),
                    )
            except (RuntimeError, ValueError) as error:
                record_execution(job, design, space_issues=[{'kind': 'space_unconfirmed', 'message': str(error)}])
                raise
            report = job['spatialImplementation']
            emit('log', f"[previs-space] 공간 설계 {report['status']} · 공간 {len(report['areas'])}곳"
                        f" · 물리 벽 {report['physicalWalls']}개 · 환경 객체 {len(report['environment'])}개"
                        f" · 환경 촬영 {len(report['sceneryShots'])}건")
        structure = job.setdefault('executionStructure', {})
        if fallback := job.get('previsFallback'):
            structure.update(fallback=bool(fallback.get('used')), fallbackMode=fallback.get('mode'))
        else:
            structure.setdefault('fallback', False)
        emit('log', '[previs-adapter] 공통 장면 변환 완료 · 미확정 ' + str(len(job['sceneAdapter']['unresolved'])) + '건')
        emit('checkpoint', None)
        from ..scene.scene_intent import control_shot_actor_focus, previs_control_holds, previs_display_changes
        display_changes = previs_display_changes(job.get('sceneDirection'), design, blocking_source)
        control_holds = previs_control_holds(job.get('sceneDirection'), design, blocking_source)
        control_shot_actor_focus(job.get('sceneDirection'), design, blocking_source, control_holds)
        if scoped_quality and job.get('sceneDirection') and blocking_source:
            from .quality_control import execution_findings

            final_findings = execution_findings(job, design, blocking_source)
            job.setdefault('scopedPreflight', {})['issues'] = final_findings
    if not resume_prepared and spatial_auto and scoped_quality and job.get('sceneDirection') and correction_request is not None:
        design, findings = await repair_preflight(correction_request, job, design, blocking_source, emit)
        emit('log', f'[previs-validation] 공간 확정 후 행동·카메라 대조 · {len(findings)}건')
    if job.get('previsExecution') == 'spatial_v1' and not resume_prepared:
        from .spatial_integration import frame_required_runs, preserve_source_floor_seats, reserve_medium_reframes
        from .interaction_staging import preserve_authored_card_clock
        if retimed := preserve_authored_card_clock(design, blocking_source):
            job['sourceCardTimingRecovery'] = retimed
        authored_states = (job.get('eventStateDesign') or {}).get('resolved', ())
        if seats := preserve_source_floor_seats(design, blocking_source, authored_states):
            job['groundSeatRecovery'] = seats
            if coverage := job.get('designCoverage'):
                remaining = source_design_gaps(blocking_source, design)
                coverage.update(status='issues_found' if remaining else 'no_gaps_detected', issues=remaining)
            if scoped_quality:
                from .quality_control import execution_findings
                job.setdefault('scopedPreflight', {})['issues'] = execution_findings(job, design, blocking_source)
            emit('log', f'[previs-validation] 원문 근거 바닥 착석 트랙 복원 · {len(seats)}건')
        changes = reserve_medium_reframes(design, blocking_source)
        changes.extend(frame_required_runs(design, blocking_source, job.get('sourceRequiredEvents', ())))
        if changes:
            job['cameraReframePlan'] = changes
        from .interaction_staging import preserve_authored_head_pitch, preserve_named_camera_shots

        if head_changes := preserve_authored_head_pitch(design, blocking_source):
            job.setdefault('directionAdjustments', []).extend(head_changes)
        if camera_shots := preserve_named_camera_shots(design, blocking_source, job.get('rawSceneDirection')):
            job.setdefault('cameraReframePlan', []).extend(camera_shots)
            emit('log', f'[previs-validation] 원문 지정 카메라 초점·전환 복원 · {len(camera_shots)}건')
        from .portable_presentation import portable_presentations
        if presentations := portable_presentations(design, blocking_source, authored_states, job.get('rawSceneDirection')):
            props = {row['prop'] for row in presentations}
            control_holds = [row for row in control_holds if row['prop'] not in props] + presentations
            emit('log', f'[previs-validation] 소품 꺼내기·내밀기 실행 연결 · {len(presentations)}건')
            from .interaction_staging import stage_presentation_partners

            if restored := stage_presentation_partners(design, blocking_source, presentations):
                job['presentationApproaches'] = restored
                emit('log', f'[previs-validation] 소품 제시 전 접근 복원 · {len(restored)}건')
        from .spatial_phases import record_execution
        record_execution(job, design)
    if job.get('previsExecution') == 'spatial_v1' and not resume_prepared:
        from .pursuit_groups import frame_floor_seat_transitions, stage_pursuit_groups

        frame_floor_seat_transitions(design)
        job['previsPursuitGroups'] = stage_pursuit_groups(design, job.get('objectRegistry') or {'objects': []})
    job['previsControlHolds'] = control_holds
    if display_changes:
        job['previsDisplayChanges'] = display_changes
    else:
        job.pop('previsDisplayChanges', None)
    from ..scene.track_timing import validate_execution_timing, validate_partial_execution
    validate_timing = validate_partial_execution if job.get('previsPartialExecution') else validate_execution_timing
    design, timing_changes = validate_timing(design, job['duration'])
    if timing_changes:
        job.setdefault('executionTimingRepairs', []).extend(timing_changes)
        emit('log', f'[previs-timing] 제출 전 충돌 동작 보정 · {len(timing_changes)}건 · 씬·카메라 유지')
    if not resume_prepared:
        from .locomotion_repair import repair_required_travel
        design, travel_changes = repair_required_travel(job, blocking_source, design)
        if travel_changes:
            job.setdefault('executionTimingRepairs', []).extend(travel_changes)
            emit('log', f'[previs-locomotion] 필수 이동 경로 보정 · {len(travel_changes)}건')
            if job.get('previsExecution') == 'spatial_v1':
                from .spatial_execution import retry_spatial_passage_after_travel

                if connected := retry_spatial_passage_after_travel(job, design, blocking_source):
                    design = connected
                    emit('log', '[previs-spatial] 이동 보정 후 출입구와 실내외 경로 연결')
        from .locomotion_repair import fit_natural_jump_timing
        design, jump_timing = fit_natural_jump_timing(design, blocking_source, job['duration'])
        if jump_timing:
            job.setdefault('executionTimingRepairs', []).extend(jump_timing)
        if job.get('previsExecution') == 'spatial_v1':
            from .spatial_integration import align_seated_landmark_gaze

            if gaze_adjustments := align_seated_landmark_gaze(design, blocking_source):
                job.setdefault('spatialImplementation', {})['seatedLandmarkGaze'] = gaze_adjustments

    skipped_tracks = [
        {**{key: change['before'][key] for key in ('sourceCard', 'subject', 'target', 'action', 'start', 'end')
            if key in change['before']}, 'reason': change['reason']}
        for change in job.get('executionTimingRepairs', ())
        if change['after'] is None
    ]
    if skipped_tracks:
        record_previs_validation_skip(job, 'execution_track', skipped_tracks, emit)
    if not resume_prepared:
        from ..scene.scene_ownership import open_initial_books

        if reading := open_initial_books(design, blocking_source):
            job.setdefault('directionAdjustments', []).extend(reading)
            emit('log', f'[previs-prop] 원문 기반 초기 펼침 상태 연결 · {len(reading)}건')
    if not resume_prepared:
        from .prop_handover_staging import (
            align_handover_pickup, repair_placed_handover, repair_received_placement,
            repair_supported_carry, repair_supported_relocations, restore_passage_carry,
        )
        from .roll_acquisition import repair_roll_acquisition
        from .route_clearance import repair_requested_lane_clearance
        from ..scene.scene_passage import reserve_passage_operation_hand, stage_opening_before_crossing

        boundaries = {row['id']: row for row in design['subjects']}
        for track in list(design['tracks']):
            passage = track.get('passage')
            if not passage:
                continue
            if stage_opening_before_crossing(design, track, boundaries[passage['boundary']]):
                emit('log', '[previs-motion] 개구부 접근·개폐·통과 시간 분리')
            if grips := restore_passage_carry(design, blocking_source, track['subject'], passage,
                                               track.get('sourceCard')):
                job.setdefault('directionAdjustments', []).extend(
                    {'reason': 'source_passage_opening_carry', **row} for row in grips)
                emit('log', f'[previs-prop] 후속 내려놓기 원문에 근거한 시작 소지 연결 · {len(grips)}건')
            if change := reserve_passage_operation_hand(design, track, boundaries[passage['boundary']],
                                                         blocking_source):
                job.setdefault('directionAdjustments', []).append(change)

        design, received = repair_received_placement(design, blocking_source, job['duration'])
        design, carried = repair_supported_carry(design, blocking_source, job['duration'])
        if received or carried:
            job.setdefault('directionAdjustments', []).extend(received + carried)
            emit('log', f'[previs-prop] 원문 기반 인계·지지면 배치·획득 후 이동 연결 · {len(received + carried)}건')
        design, placed_handover = repair_placed_handover(design, blocking_source, job['duration'])
        if placed_handover:
            job.setdefault('directionAdjustments', []).extend(placed_handover)
            emit('log', '[previs-prop] 지지면에 놓기와 후속 인계 동작 연결')
        design, supported_relocations = repair_supported_relocations(design, blocking_source, job['duration'])
        if supported_relocations:
            job.setdefault('directionAdjustments', []).extend(supported_relocations)
            emit('log', f'[previs-prop] 지지물에서 획득·이동·내려놓기 연결 · {len(supported_relocations)}건')
        from .distributed_carry import repair_distributed_carries
        design, distributed = repair_distributed_carries(design, blocking_source, job['duration'])
        if distributed:
            job.setdefault('directionAdjustments', []).extend(distributed)
            emit('log', f'[previs-prop] 인물별 소품 획득·운반·배치 연결 · {len(distributed)}건')
        if aligned := align_handover_pickup(design, blocking_source):
            job.setdefault('directionAdjustments', []).extend(aligned)
            emit('log', f'[previs-prop] 내려놓기 위치 기준 인계 방향 보정 · {len(aligned)}건')

        design, roll_acquisition = repair_roll_acquisition(design, blocking_source, job['duration'])
        if roll_acquisition:
            job.setdefault('directionAdjustments', []).extend(roll_acquisition)
            emit('log', '[previs-prop] 바닥 이동과 입으로 획득하는 동작 연결')
        design, clearance = repair_requested_lane_clearance(design, blocking_source, job['duration'])
        if clearance:
            job.setdefault('directionAdjustments', []).extend(clearance)
            emit('log', f'[previs-motion] 원문 통로 비켜서기 · {len(clearance)}명')
        from .source_camera_cues import apply_source_camera_cues
        from ..scene.scene_contract import SceneValidationError, validate_scene as validate_final_timeline
        candidate = deepcopy(design)
        if camera_cues := apply_source_camera_cues(candidate, blocking_source, job.get('scenarioDirection')):
            try:
                design = validate_final_timeline(candidate, job['duration'])
            except SceneValidationError as error:
                record_previs_validation_skip(job, 'source_camera_cues', error.issues, emit)
            else:
                job.setdefault('cameraReframePlan', []).extend(camera_cues)
                emit('log', f'[previs-camera] 원문 매크로·후방 추적·화면 이탈 반영 · {len(camera_cues)}건')
        from .source_camera_cues import include_full_shot_interaction_partners, preserve_profile_tracking_gait

        full_shot_changes = include_full_shot_interaction_partners(design, blocking_source)
        full_shot_changes.extend(preserve_profile_tracking_gait(design, blocking_source))
        if full_shot_changes:
            job.setdefault('cameraReframePlan', []).extend(full_shot_changes)
            emit('log', f'[previs-camera] 측면 전신 구도 반영 · {len(full_shot_changes)}개 구간')
    if job.get('previsExecution') == 'spatial_v1' and not resume_prepared:
        from .spatial_preflight import check_space_before_blender

        missing = check_space_before_blender(job, design, blocking_source)
        from .spatial_coverage import assess_coverage, source_coverage
        geometry = (design.get('spatialContext') or {}).get('setGeometry') or {}
        semantic = job.get('spatialDesignForExecution') or job.get('spatialRawDesign')
        coverage = job.get('requiredSpatialCoverage') or source_coverage(blocking_source)
        if semantic:
            subjects = {row['id']:row for row in design['subjects']}
            refs = [{'area':row['area'],'id':row['id'],'kind':'registered',
                     'label':subjects[row['id']]['label']} for row in geometry.get('environmentRefs', ())
                    if row['id'] in subjects]
            declared = {**semantic, 'areas':geometry.get('areas', ()),
                        'environment':[*geometry.get('environment', ()), *refs],
                        'shots': geometry.get('camera', ())}
            design_camera = {'beats': [{'card':s.get('sourceCard',index), 'camera':s['camera']}
                                       for index,s in enumerate(design['scenes'])]}
            checks = assess_coverage(declared, coverage, direction=design_camera)
            if (job.get('spatialImplementation') or {}).get('topologySkip'):
                for row in checks:
                    if row['kind'] == 'connected_travel':
                        row.update(status='skipped', reason='room_connection_unconfirmed')
            report = job.setdefault('spatialCoverage', {})
            report['executionChecks'] = checks
            statuses = {row['status'] for row in checks}
            report['status'] = ('missing' if 'missing' in statuses else
                                'incomplete' if 'skipped' in statuses else 'represented')
            missing.extend({**row,'kind':'required_spatial_coverage','requirement':row['kind']}
                           for row in checks if row['status'] == 'missing')
        if missing:
            from .spatial_phases import record_execution
            record_execution(job, design, space_issues=missing)
            if job.get('previsPartialExecution'):
                record_previs_validation_skip(job, 'spatial_preflight', missing, emit)
            else:
                job['sceneRenderGate'] = {'status': 'blocked_spatial_preflight', 'issues': missing}
                emit('checkpoint', None)
                raise SceneQualityGateError('Blender 실행 전에 필수 공간·촬영 대상 누락을 확인했습니다.')
    if not resume_prepared:
        from ..scene.scene_relations import apply_scene_support_placements, resolve_opening_pickup_placements
        opening_pickups = resolve_opening_pickup_placements(design, blocking_source)
        if opening_pickups:
            job['openingPickupPlacements'] = opening_pickups
            emit('log', f'[previs-prop] 지지면 위 획득 시작 위치 연결 · {len(opening_pickups)}건')
        design, scene_placements = apply_scene_support_placements(design, blocking_source)
        if scene_placements:
            job['sceneSupportPlacements'] = scene_placements
            emit('log', f'[previs-prop] 씬 전환 지지 상태 검토 · {len(scene_placements)}건')
    if job.get('previsPartialExecution') and not resume_prepared:
        invalid_operations = [issue for issue in execution_preparation_issues(job, design)
                              if issue['kind'] in ('incompatible_event_operation', 'event_operation_operand_missing')]
        if invalid_operations:
            tracks = design['tracks']
            removed = {issue['track'] for issue in invalid_operations}
            record_previs_validation_skip(job, 'execution_operation', [
                {**issue, 'originalAction': deepcopy(tracks[issue['track']])}
                for issue in invalid_operations
            ], emit)
            design = {**design, 'tracks': [track for index, track in enumerate(tracks) if index not in removed]}
    gate_required_locomotion(job, blocking_source, design, emit)
    if not resume_prepared:
        from .hybrid_motion import prepare_motion
        motion_code = await prepare_motion(review_request, job, design, emit)
        hybrid = job.get('hybridMotion') or {}
        if job.get('previsPartialExecution') and hybrid.get('status') == 'skipped':
            record_previs_validation_skip(job, 'dynamic_motion',
                                          [{'reason': hybrid.get('reason'), 'tracks': hybrid.get('tracks', [])}], emit)
    compile_options = {'motion_code': motion_code, 'display_changes': display_changes, 'control_holds': control_holds,
                       'pursuit_groups': job.get('previsPursuitGroups', ()),
                       'body_expressions': job.get('previsExecution') == 'spatial_v1',
                       'movie_boundary': bool(job.get('movieProductionContext')),
                       'movie_opening': job.get('moviePrevisOpening')}
    code = compile_scene(design, job['duration'], job['aspect'], job_id=job['id'], **compile_options)
    # Parse/compile locally before any project mutation; model strings are literals only.
    compile(code, '<server-owned-scene>', 'exec')
    prepared_code = prepare_cloud_python(code)
    original_bytes = len(prepared_code.encode('utf-8'))
    if original_bytes > HIGGSFIELD_PYTHON_BYTES:
        compact_code = compile_scene(design, job['duration'], job['aspect'], job_id=job['id'], compact_data=True, **compile_options)
        compact_prepared = prepare_cloud_python(compact_code)
        if len(compact_prepared.encode('utf-8')) < original_bytes:
            prepared_code = compact_prepared
            code = compact_code
        emit('log', f'[previs-scene] 장면 데이터 압축 · {original_bytes} → '
                    f'{len(prepared_code.encode("utf-8"))}바이트')
    plain_python_bytes = len(prepared_code.encode('utf-8'))
    submitted_code = pack_cloud_scene_python(prepared_code)
    submitted_bytes = len(submitted_code.encode('utf-8'))
    encoding = 'zlib+base64' if submitted_code != prepared_code else 'plain'
    if encoding != 'plain':
        emit('log', f'[previs-scene] 장면 구성 Python 전송 압축 · {plain_python_bytes} → {submitted_bytes}바이트')
    job['sceneAdapter']['submissionSize'] = {
        'originalBytes': original_bytes, 'preparedBytes': submitted_bytes,
        'plainPythonBytes': plain_python_bytes, 'encoding': encoding,
        'remoteLimitBytes': HIGGSFIELD_PYTHON_BYTES,
        'compiledPayloadBytes': len(code.encode('utf-8')),
    }
    job['sceneAdapter']['executionBytes'] = submitted_bytes
    job.setdefault('pipelineTiming',{})['python_execution_preparation']=time.monotonic()-prepared_started
    job['sceneDesign'] = design
    job['preparedExecution'] = {'source': blocking_source, 'measurements': measurement_direction,
                                'motionCode': motion_code}
    check_cloud_python_size(submitted_code)
    if coverage := job.get('designCoverage'):
        from ..scene.scene_execution_audit import required_event_coverage
        final_gaps = source_design_gaps(blocking_source, design)
        raw_direction = job.get('rawSceneDirection') or job.get('sceneDirection') or {}
        coverage.update(status='issues_found' if final_gaps else 'no_gaps_detected', issues=final_gaps,
                        requiredEvents=required_event_coverage(
                            job.get('sourceRequiredEvents', ()), raw_direction, design, source=blocking_source))
    from .event_diagnostics import keep_coverage_status_honest
    keep_coverage_status_honest(job, blocking_source, design)
    from .event_trace import record_execution as trace_execution
    trace_execution(job, blocking_source, design, resume=resume_prepared)
    verify_execution_preparation(job, design, emit)
    if job.get('designInspection'):
        job['inspectionExecutionPrepared'] = True
        emit('checkpoint', None)
        emit('log', '[previs-design] Python 실행 계획 준비 완료 · 별도 렌더링 대기')
        return {'message': '프리비즈 설계 확인이 완료되었습니다.', 'media': []}
    emit('checkpoint', None)
    # Compare the executed tracks with the spatial plan actually submitted to Blender.
    # Source requirements and evaluated measurements are still audited independently.
    execution_baseline = deepcopy(design) if job.get('previsExecution') == 'spatial_v1' else None
    project_id, operation_id, operation, execution_result = await _build_remote_scene(
        client, job, code, submitted_code, emit)
    validation = execution_result.get('declarativeValidation') or {}
    job['runtimeValidation'] = validation
    job['serverSceneCorrection']['runtime'] = execution_result.get('serverCorrection', {})
    from .previs_reference import screen_order_changes
    runtime = job['serverSceneCorrection']['runtime']
    from .event_states import apply_measured_oral_custody

    if shot_custody := apply_measured_oral_custody(design, runtime, validation, blocking_source):
        validation['sceneEndOwnership'] = shot_custody
        if coverage := job.get('designCoverage'):
            prior_gaps = coverage.get('issues', ())
            updated_gaps = source_design_gaps(blocking_source, design)
            resolved_keys = {(row['sourceCard'], row['prop']) for row in shot_custody if not row['authoredConflict']}
            remaining = [issue for issue in prior_gaps
                         if not (issue.get('kind') == 'source_possession_missing'
                                 and (issue.get('sourceCard'), issue.get('target')) in resolved_keys
                                 and issue not in updated_gaps)]
            coverage.update(issues=remaining, status='issues_found' if remaining else 'no_gaps_detected')
        emit('log', f'[previs-state] 실측 소유권을 씬 종료 상태에 반영 · {len(shot_custody)}건')
    if job.get('eventStateDesign'):
        from .event_states import reconcile_measured_possession, record_execution_states
        record_execution_states(job, design, control_holds, runtime)
        if coverage := job.get('designCoverage'):
            reconcile_measured_possession(coverage, job['eventStateDesign'], control_holds)
    keep_coverage_status_honest(job, blocking_source, design)
    from ..scene.scene_passage import classify_frame_departures
    departures = classify_frame_departures(design, runtime, blocking_source)
    if departures:
        runtime['frameDepartures'] = departures
    if shot_design := job.get('spatialShotDesign'):
        samples = runtime.get('cameraSamples') or []
        shot_design['measured'] = []
        for index, shot in enumerate(design['scenes']):
            frames = [row for row in samples if row.get('shot') == index]
            shot_design['measured'].append({
                'shot': index, 'requested': deepcopy(shot['camera']),
                'start': deepcopy(frames[0]) if frames else None,
                'end': deepcopy(frames[-1]) if frames else None,
            })
        shot_design['runtimeAdjustments'] = deepcopy(runtime.get('cameraMotionWarnings') or [])
        shot_design['directionChecks'] = deepcopy(runtime.get('cameraDirection') or [])
        shot_design['frameDepartures'] = departures
    from .event_trace import event_rows, record_measurements as trace_measurements
    try:
        gate_required_locomotion(job, blocking_source, design, emit, runtime=runtime)
    except SceneQualityGateError:
        trace_measurements(job, validation, operation_id=operation_id)
        raise
    job['pipelineTiming']['blender']=runtime.get('phaseTiming',{})
    integrity=job.get('sceneAdapter',{}).get('executionIntegrity') or {'passed':False,'issues':[{'kind':'execution_contract_unverified'}]}
    validation['executionContract']=integrity
    from ..scene.scene_execution_audit import audit_execution_measurements
    measured_started=time.monotonic()
    measurement_failed = False
    try:
        validation['requiredMeasurements'] = audit_execution_measurements(
            design, runtime, direction=measurement_direction, source=blocking_source)
    except (UnboundLocalError, ValueError, TypeError, KeyError) as error:
        if not (isinstance(error, UnboundLocalError) or job.get('previsPartialExecution')):
            raise
        measurement_failed = True
        frame = extract_tb(error.__traceback__, limit=-1)[0]
        logging.getLogger('uvicorn.error').error(
            'job=%s [previs-runtime-validation] 측정 검사 실패 · %s · %s:%d · %s',
            job['id'], type(error).__name__, Path(frame.filename).name, frame.lineno, frame.name,
        )
        issue = {'kind': 'measurement_audit_failed', 'status': 'unverified',
                 'errorType': type(error).__name__, 'message': '서버 장면 측정 검사를 완료하지 못했습니다.'}
        validation['requiredMeasurements'] = {'passed': False, 'checks': [], 'issues': [issue]}
        from .planning import _record_validation_warning
        _record_validation_warning(job, {'issues': [issue]}, 'server_measurement_validation')
        emit('log', '[previs-runtime-validation] 측정 검사 미완료 · 기록 후 렌더링 계속')
        emit('checkpoint', None)
    job['pipelineTiming']['server_measurement_validation']=time.monotonic()-measured_started
    if not integrity['passed'] or not validation['requiredMeasurements']['passed']:validation['passed']=False
    emit('log', '[previs-runtime-validation] ' + json.dumps(validation, ensure_ascii=False))
    for diagnostic_key in ('projectionWarnings', 'cameraMotionWarnings', 'secondaryVisibility'):
        if runtime.get(diagnostic_key):
            emit('log', '[previs-runtime-' + diagnostic_key + '] ' + json.dumps(runtime[diagnostic_key], ensure_ascii=False))
    hidden_secondary=(runtime.get('secondaryVisibility') or {}).get('hidden') or []
    if hidden_secondary:
        emit('log','[previs-visibility] 주 피사체 가림 완화 · 보조 객체 표시 제외 '
             + str(len(hidden_secondary))+'개 · 재검사 완료 · 객체 데이터 유지')
    if runtime.get('screenComposition'):
        runtime['screenComposition']['orderChanges'] = screen_order_changes(runtime)
        emit('log', '[previs-composition] 실제 화면 배치 기록 · 표본 '
             + str(len(runtime['screenComposition'].get('samples', []))) + '개 · 좌우 순서 변경 '
             + str(len(runtime['screenComposition']['orderChanges'])) + '건')
    _log_projection_warnings(runtime.get('projectionWarnings') or [], job.get('id'), emit)
    motion_warnings = job['serverSceneCorrection']['runtime'].get('cameraMotionWarnings', [])
    if motion_warnings:
        emit('log', f'[previs-correction] 화면 맞춤 추가 이동 {len(motion_warnings)}프레임 · 보정 기록 저장 · 추가 AI 호출 없음')
    if not validation.get('passed'):
        issues = execution_validation_issues(validation)
        job.setdefault('designExecutionValidation', []).append({'issues': issues, 'validation': deepcopy(validation)})
        issue = '장면 구도·가시성 검증 실패: ' + json.dumps(issues, ensure_ascii=False)
        job.setdefault('designExecutionWarnings', []).append(issue)
        emit('log', '[previs-design] 검증 오류 기록 · 보정 가능 여부 확인: ' + json.dumps(issues, ensure_ascii=False))
    job['sceneDesign'], job['plan'] = design, legacy_plan(design)
    job['mutated'] = True
    job['composition']['state'] = 'executed'
    runtime = job['serverSceneCorrection']['runtime']
    verification_started=time.monotonic()
    measured_actions = [row for row in (job.get('requiredLocomotion') or {}).get('runtime', ())
                        if row.get('trajectoryStatus') == 'verified']
    event_measurements = {row['eventId'] for row in (job.get('eventStateDesign') or {}).get('execution', ())
                          if row.get('measurement') == 'verified' and row.get('unownedSamples')
                          and row.get('ownedSamples') and row.get('extendedSamples')}
    measured_actions.extend({'subject': hold['owner'], 'sourceCard': hold['sourceCard'],
                             'sourceQuote': hold['sourceQuote'], 'action': 'present'}
                            for hold in control_holds if hold.get('purpose') == 'portable_presentation'
                            and hold.get('eventId') in event_measurements)
    quality = assess_intent(job.get('sceneDirection'), design, runtime, request_sources(job.get('request', ''), history),
                            corrections=[job.get('serverSceneCorrection'),job.get('sceneState'),job.get('relationQuality')],
                            measurement_audit=validation['requiredMeasurements'],
                            dialogue_changes=job.get('sceneAdapter',{}).get('dialogue',{}).get('changes',()),
                            coarse_previs=bool(job.get('regenerateIncomplete')), execution_baseline=execution_baseline,
                            measured_actions=measured_actions)
    recovery_issues = [issue for row in job.get('designValidation', []) for issue in row.get('issues', [])]
    relation_issues = [{'path':'relations', 'message':job['relationQuality']['error']}] if job.get('relationQuality',{}).get('error') else []
    quality['recoveryHistory']=recovery_issues
    dialogue_issues = (job.get('sceneAdapter', {}).get('dialogue') or {}).get('issues', [])
    if dialogue_issues:
        quality['status'] = 'mismatch'
        quality['issues'].extend(dialogue_issues)
    # Rendering already reports these source gaps. Include the same evidence
    # before the bounded repair decision, so a physically valid partial scene
    # cannot bypass correction merely because its existing tracks executed.
    from ..scene.scene_adapter_completion import semantic_completion_handoff
    camera_failures = {row['shot'] for row in (validation.get('camera') or {}).get('issues', ())
                       if 'shot' in row}
    observed_camera_cards = sorted({row['sourceCard'] for row in runtime.get('environmentShots', ())
        if row.get('sourceCard') is not None and row.get('visible')
        and (not row.get('targetId') or row['targetId'] in row['visible'])
        and next((sample['shot'] for sample in runtime.get('cameraSamples', ())
                  if sample['frame'] == row['frame']), None) not in camera_failures})
    job['observedCameraCards'] = observed_camera_cards
    missing_execution = semantic_completion_handoff(job['sceneDirection'], job.get('request',''),
        observed_camera_cards=observed_camera_cards,
        measured_travel=(job.get('requiredLocomotion') or {}).get('runtime', ())) if job.get('sceneDirection') else []
    if missing_execution:
        quality['status']='mismatch'
        quality['issues'].extend(i for i in missing_execution if i not in quality['issues'])
    if relation_issues:
        quality['status'] = 'mismatch'
        quality['issues'].extend(relation_issues)
    validation['sourceEvidence']={'passed':not quality['sourceEvidenceAudit']['issues'],
        'issues':quality['sourceEvidenceAudit']['issues'],'evidence':'literal_source_vs_plan'}
    if not validation['sourceEvidence']['passed']:validation['passed']=False
    if not validation.get('passed'):
        quality['issues'].extend(
                                 i if i.get('path') == 'executionContract' else {**i, 'stage': 'previs_runtime_validation'}
                                 for i in execution_validation_issues(validation)
                                 if i.get('path') not in ('requiredMeasurements', 'sourceEvidence')
                                 and (i.get('path') != 'camera' or not runtime.get('cameraQuality')))
        if quality['issues']:
            quality['status'] = ('mismatch' if any(i.get('status')!='unverified' for i in quality['issues'])
                                 else 'unverified')
    quality['limitations'] = [r for r in job.get('directionAdjustments', [])
                              if r.get('reason') == 'front_start_only_for_turn']
    source_gaps = (job.get('designCoverage') or {}).get('issues', [])
    if source_gaps:
        if any(row.get('status') != 'unverified' for row in source_gaps):
            quality['status'] = 'mismatch'
        elif quality.get('status') != 'mismatch':
            quality['status'] = 'unverified'
        quality['issues'].extend(row for row in source_gaps if row not in quality['issues'])
        emit('log', f'[previs-feedback] 원문 대비 설계 누락 · {len(source_gaps)}건')
    job['intentQuality'] = quality
    job['pipelineTiming']['server_execution_audit']=time.monotonic()-verification_started
    emit('log','[previs-phase-timing] '+json.dumps(job['pipelineTiming'],ensure_ascii=False))
    job['cameraQuality'] = {'projectId': project_id, 'issues': quality['issues'],
                            'status': 'mismatch' if quality['issues'] else quality['camera']['status'],
                            'framingChecked': bool(runtime.get('cameraQuality'))}
    emit('log', '[previs-intent] 실행 불일치 ' + str(len(quality['issues'])) + '건 · 의미 일치 확인 불가')
    if quality['issues']:
        emit('log', '[previs-intent-details] ' + json.dumps(quality['issues'], ensure_ascii=False))
    budget = job.setdefault('runtimeCorrectionBudget', {'used': 0, 'limit': RUNTIME_CORRECTION_LIMIT})
    budget['limit'] = RUNTIME_CORRECTION_LIMIT
    from ..scene.scene_passage import measured_passages, passage_detail_handoffs

    if crossings := measured_passages(design, runtime):
        validation['boundaryPassage'] = {'status': 'verified_samples', 'checks': crossings}
        quality['issues'] = passage_detail_handoffs(quality['issues'], crossings, design, blocking_source)
        required = validation['requiredMeasurements']
        required['issues'] = passage_detail_handoffs(required['issues'], crossings, design, blocking_source)
        deferred = [row for row in required['issues'] if row.get('passageDetail')]
        if deferred:
            emit('log', f'[previs-passage] 경계 통과 실측 확인 · 세부 동작 {len(deferred)}건 영상 모델 위임')
    trace_measurements(job, validation, operation_id=operation_id)
    if trace := job.get('requiredEventTrace'):
        rows = list(event_rows(trace))
        gaps = [f"{row['eventId']}={row['firstConfirmedGap']}" for row in rows if row['firstConfirmedGap']]
        emit('log', f"[previs-event-trace] 필수 사건 {len(rows)}건 · 최초 누락·불일치 {len(gaps)}건"
                    + (f" · {', '.join(gaps[:6])}" if gaps else ''))
        emit('checkpoint', None)
    critical = critical_execution_issues(job, validation, quality, measurement_failed=measurement_failed)
    if details := job.get('spatialQualityWarnings'):
        emit('log', f'[previs-quality] 추론한 시선 대상의 추적 정밀도 경고 · {len(details)}건')
    # Source-backed absences can be repaired even when there is no failed
    # Blender motion sample, because the corresponding track was never built.
    resolved_intents = {(track.get('sourceCard'), track['subject'], track.get('target'))
                        for track in design.get('tracks', ()) if (track.get('motion') or {}).get('mode') == 'pass_by'}
    # A confirmed pass-by that geometry cannot realize is a Python route
    # failure. Sending it back for model-authored coordinates cannot fix it.
    semantic_gaps = [row for row in source_gaps if not video_grip_detail(row) and row.get('status') != 'unverified'
                     if row.get('kind') != 'source_pass_by_missing'
                     or (row['sourceCard'], row['subject'], row['target']) not in resolved_intents]
    support_feedback = []
    if 'postureSupportDesign' in job and job.get('sceneDirection'):
        from .posture_support import posture_support_issues
        support_findings = posture_support_issues(
            job['sceneDirection'], blocking_source,
            measurements=(validation.get('environment') or {}).get('checks', ()),
            frames=(runtime.get('screenComposition') or {}).get('samples', ()),
            shots=design.get('scenes', ()),
            grounding=(job.get('spatialImplementation') or {}).get('groundingCorrections', ()),
        )
        support_feedback = [row for row in support_findings if row['status'] == 'mismatch']
        job['postureSupportDesign']['measuredIssues'] = support_findings
        measured_repair = (job.get('postureSupportRepairs') or {}).get('measured')
        if measured_repair and measured_repair.get('status') == 'proposed':
            measured_repair['status'] = ('revalidated_with_issues' if support_feedback else
                                         'unverified' if support_findings else 'revalidated')
        if support_findings:
            critical.extend(support_feedback)
            quality['issues'].extend(row for row in support_findings if row not in quality['issues'])
            if support_feedback:
                quality['status'] = 'mismatch'
                validation['passed'] = False
            emit('log', f'[previs-support] Blender 접촉·구도 검증 · 불일치 {len(support_feedback)}건'
                        f' · 실측 미확인 {len(support_findings) - len(support_feedback)}건')
        else:
            emit('log', '[previs-support] Blender 접촉·구도 검증 · 보고된 불일치 없음')
    blocking_visibility = [{**row, 'status': 'mismatch', 'category': 'camera', 'measuredSamples': row.get('frames')}
                           for row in critical_visibility_issues(validation)]
    amend_support = bool(not blocking_visibility and support_feedback
                         and 'measured' not in (job.get('postureSupportRepairs') or {}))
    causal_feedback = blocking_visibility or (support_feedback if amend_support else
                       semantic_gaps or causal_execution_feedback(critical, design))
    if scoped_quality:
        runtime_findings = confirmed_runtime_findings(
            [*critical, *execution_validation_issues({key: validation.get(key)
                                                      for key in ('continuity', 'environment')})], design)
        # Specialized posture repair already has scoped inputs and a measured recheck.
        causal_feedback = blocking_visibility or (support_feedback if amend_support else runtime_findings)
        remaining_calls = REPAIR_LIMIT - (job.get('aiRepairBudget') or {}).get('used', 0)
        editable = bool(job.get('sceneDirection')) and (job.get('previsFallback') or {}).get('mode') != 'minimal'
        repair_limit = budget['used'] + remaining_calls if causal_feedback and editable else budget['used']
    else:
        runtime_findings = []
        repair_limit = max(RUNTIME_CORRECTION_LIMIT, 1) if causal_feedback else RUNTIME_CORRECTION_LIMIT
    budget['limit'] = max(budget['limit'], repair_limit, budget['used'])
    regeneration_owns_repair = job.get('regenerateIncomplete') and not causal_feedback
    if job.get('executionAgentEnabled'):
        from .execution_agent import record_measurements
        record_measurements(job, validation, critical, measurement_failed)
    if critical:
        details = []
        unlabelled = 0
        for row in critical:
            reason = row.get('reason') or row.get('kind')
            if not reason:
                unlabelled += 1
                continue
            label = {'hold_contact': '소지 접촉 미확인',
                     'outside_support_footprint': '지지면 범위 이탈'}.get(reason, reason)
            objects = ' → '.join(str(row[key]) for key in ('subject', 'target') if row.get(key))
            timing = (f"{row['start']}~{row['end']}초"
                      if row.get('start') is not None and row.get('end') is not None else '')
            samples = row.get('measuredSamples', row.get('samples'))
            details.append(' · '.join(part for part in (
                label, objects, timing, f'표본 {samples}개' if samples is not None else '',
            ) if part))
        summary = [f'[previs-feedback] 실측 보정 대상 {len(critical)}건', *details[:3]]
        if unlabelled:
            summary.append(f'검사 유형 미기록 {unlabelled}건')
        if len(details) > 3:
            summary.append(f'그 외 {len(details) - 3}건')
        emit('log', ' | '.join(summary))
        gates = [reason for blocked, reason in (
            (regeneration_owns_repair, '재생성 경로'),
            (measurement_failed, '실측 미완료'),
            (correction_request is None, '요청 함수 없음'),
            (budget.get('used', 0) >= repair_limit, '보정 한도 도달')) if blocked]
        if gates:
            emit('log', '[previs-feedback] 실측 기반 재설계·재실행 생략 · ' + ', '.join(gates))
    # Retry a measured named pan once with earlier settling. Only camera
    # timing changes; the existing scene is recompiled without an AI call.
    if not job.get('panCameraRetry') and not measurement_failed:
        affected = {row['shot'] for row in (validation.get('camera') or {}).get('issues', ())
                    if row.get('kind') in ('pan_motion_unobserved', 'pan_target_unreached')
                    and type(row.get('shot')) is int}
        if affected:
            revised = deepcopy(design)
            repaired_shots = []
            for index, shot in enumerate(revised['scenes']):
                policy = shot['camera'].get('directionPolicy') or {}
                if index in affected and policy.get('panTarget') and not policy.get('panSettleEarly'):
                    policy['panSettleEarly'] = True
                    repaired_shots.append(index)
            if repaired_shots:
                job['panCameraRetry'] = {'shots': repaired_shots, 'attempt': 1}
                emit('log', '[previs-camera] 팬 도착 보정 1/1회 · 샷 ' + ', '.join(map(str, repaired_shots)))
                emit('checkpoint', None)
                return await run_scene(client, job, revised, history, emit,
                                       correction_request=correction_request, prepared=True)
    failed = bool(blocking_visibility or runtime_findings or support_feedback) if scoped_quality else bool(critical)
    attempts=job.setdefault('runtimeCorrectionAttempts',[])
    active=attempts[-1] if attempts and attempts[-1].get('status')=='reexecuting' else None
    if active:
        active.update(status='remaining_issues' if failed else 'corrected',
            validationAfter=deepcopy(validation),issuesAfter=deepcopy(quality['issues']),
            executionOperationId=operation_id)
        emit('log','[previs-runtime-repair] 재검증 '+('핵심 불일치 남음' if failed else '핵심 검증 통과'))
        emit('checkpoint',None)
    while (failed and not regeneration_owns_repair and not measurement_failed and correction_request is not None
           and budget.get('used', 0) < repair_limit):
        # Retry only from a settled scene with measured or source-backed failures.
        feedback = causal_feedback or critical
        if job.get('previsPartialExecution'):
            keys = ('path', 'kind', 'reason', 'eventId', 'subject', 'target', 'sourceCard', 'action', 'start', 'end')
            fingerprint = {tuple(str(row.get(key, '')) for key in keys) for row in feedback}
            if any(fingerprint == {tuple(str(row.get(key, '')) for key in keys)
                                   for row in attempt.get('issuesBefore', ())} for attempt in attempts):
                record_previs_validation_skip(job, 'repeated_runtime_repair', feedback, emit)
                break
        budget['used'] += 1
        attempt={'attempt':budget['used'],'status':'requested','projectId':project_id,
            'sourceOperationId':operation_id,'issuesBefore':deepcopy(feedback),
            'validationBefore':deepcopy(validation),'sceneDesignBefore':deepcopy(design),
            'sceneDirectionBefore':deepcopy(job.get('sceneDirection'))}
        attempts.append(attempt)
        emit('log', f"[previs-runtime-repair] 핵심 오류 보정 {attempt['attempt']}/{repair_limit}"
                    f" · {len(feedback)}건")
        emit('checkpoint',None)
        # Preserve the last executed scene if the model cannot provide a valid
        # revision. This snapshot is local only, never part of the AI payload.
        snapshot=deepcopy(job)
        from .planning import plan_scene
        try:
            job.pop('semanticFinalization',None)
            if amend_support:
                from .posture_support import repair_posture_support
                from .planning import _registered_direction
                from ..scene.common_scene_adapter import adapt_scene_response
                revision = await repair_posture_support(correction_request, job, job['sceneDirection'],
                                                        blocking_source, support_feedback, emit, stage='measured')
                if revision is None:
                    raise ValueError('no targeted posture support repair adopted')
                revision = _registered_direction(revision, job, blocking_source,
                                                 stage='posture_support_repair', emit=emit, warning_only=True)
                adapted = adapt_scene_response({'structuredContent': revision}, request=blocking_source,
                                               duration=job['duration'], titles=job.get('scenarioTitles') or ())
                job['sceneDirection'] = adapted['direction']
                repaired = adapted['execution']
            elif scoped_quality:
                from ..scene.common_scene_adapter import adapt_scene_response

                revision = await propose_scoped_repair(correction_request, job, design, blocking_source, feedback, emit)
                if revision is None or revision == job.get('sceneDirection'):
                    raise ValueError('no effective measured repair')
                adapted = adapt_scene_response({'structuredContent': revision}, request=blocking_source,
                                               duration=job['duration'], titles=job.get('scenarioTitles') or ())
                job['sceneDirection'] = adapted['direction']
                repaired = adapted['execution']
                attempt['sceneDirectionProposed'] = revision
            else:
                repaired=await plan_scene(correction_request,job,history,emit,feedback=feedback)
            # A fallback to the unchanged design is not a successful repair.
            from ..scene.scene_contract import validate_scene
            validate_scene(repaired,job['duration'])
            if (job.get('previsFallback') or {}).get('mode') == 'minimal':
                raise ValueError('runtime_repair_returned_minimal_scene')
            repaired = bind_execution_assets(job, prepare_execution(repaired, job, emit))
            revised_measurements = await extract_measurement_requirements(None, job, repaired, blocking_source, emit)
            repaired = realize_cradle_goals(repaired, revised_measurements, blocking_source)
            if job.get('previsExecution') == 'spatial_v1' and job.get('spatialLayout') is None:
                from .spatial_execution import automatic_space_plan
                repaired = automatic_space_plan(job, repaired)
            if scoped_quality and not amend_support:
                if not preserves_unaffected_execution(design, repaired, job['sceneDirection'],
                                                      snapshot['sceneDirection']):
                    raise ValueError('measured repair changed execution outside edited beats')
            elif source_gaps and not amend_support:
                if job.get('previsAssetBindings') != snapshot.get('previsAssetBindings'):
                    raise ValueError('source_blocking_repair_changed_asset_bindings')
                verify_source_blocking_repair(design, repaired, snapshot.get('sceneDirection') or {},
                                              job.get('sceneDirection') or {}, blocking_source, source_gaps)
                cue_keys = ('text', 'speaker_ids', 'sourceScene', 'overlapGroup')
                def cues(record):
                    rows = (record['sceneAdapter'].get('dialogue') or {}).get('cues', ())
                    return [(tuple(row.get(k) for k in cue_keys),
                             (row['start'], row['end']) if row.get('implementation') == 'source_timed_previs_track' else None)
                            for row in rows]
                if cues(snapshot) != cues(job):
                    raise ValueError('source_blocking_repair_changed_dialogue')
            else:
                verify_runtime_repair_coverage(design, repaired, feedback)
            if not preserves_pickup_actions(design, repaired, measurement_direction):
                raise ValueError('runtime_repair_removed_required_pickup')
            if repaired == design and job.get('sceneDirection') == snapshot.get('sceneDirection'):
                raise ValueError('runtime_repair_no_effective_change')
        except (ValueError,TypeError,KeyError,AttributeError,RuntimeError,OSError,httpx.HTTPError) as error:
            rejected={k:deepcopy(job.get(k)) for k in ('rawSceneModelResponse','rawSceneDirection','designValidation','runtimeRepairDesignBudget')}
            support_attempts = job.get('postureSupportRepairs')
            shared_budget = job.get('aiRepairBudget')
            scoped_responses = job.get('scopedRepairResponses')
            if scoped_responses and scoped_responses[-1]['status']=='candidate':
                scoped_responses[-1].update(status='rejected',reason=str(error))
            job.clear();job.update(snapshot)
            if scoped_responses:
                job['scopedRepairResponses'] = scoped_responses
            if shared_budget is not None:
                job['aiRepairBudget'] = shared_budget
            if amend_support and support_attempts:
                support_attempts['measured'].update(status='rejected', error=str(error))
                job['postureSupportRepairs'] = support_attempts
            if rejected.get('runtimeRepairDesignBudget'):
                job['runtimeRepairDesignBudget'] = rejected['runtimeRepairDesignBudget']
            budget = job['runtimeCorrectionBudget']
            attempt=job['runtimeCorrectionAttempts'][-1]
            attempt.update(status='correction_failed',errorType=type(error).__name__,
                error=str(error),rejectedCorrection=rejected)
            emit('log',f'[previs-runtime-repair] 보정안 미적용 · {type(error).__name__} · {str(error)[:320]} · 이전 장면 보존')
            emit('checkpoint',None)
            if scoped_quality:
                break
        else:
            if (fallback := job.pop('previsFallback', None)) is not None:
                attempt['previousFallback'] = deepcopy(fallback)
            attempt.update(status='reexecuting')
            responses = job.get('scopedRepairResponses') or []
            if responses and responses[-1]['status']=='candidate':
                responses[-1]['status']='submitted_for_revalidation'
            emit('log', '[previs-feedback] 보정 설계로 Blender 장면 재실행 시작')
            emit('checkpoint',None)
            return await run_scene(client,job,repaired,history,emit,correction_request=correction_request,
                                   prepared=True)
    if scoped_quality:
        preflight_issues = [row for row in (job.get('scopedPreflight') or {}).get('issues', ())
                            if row.get('status') in ('mismatch', 'missing')]
        for row in [*preflight_issues, *runtime_findings]:
            identity = row.get('kind') or row.get('reason')
            if not any(identity == (saved.get('kind') or saved.get('reason'))
                       and all(row.get(key) == saved.get(key) for key in
                               ('subject', 'target', 'sourceCard', 'start', 'end')) for saved in critical):
                critical.append(row)
    grip_details = [{'kind': 'representative_prop_grip', 'subject': row['owner'], 'target': row['prop'],
                     'sourceCard': row['sourceCard'], 'sourceQuote': row['sourceQuote'],
                     'presentationWindow': [row['opening'], row['end']]}
                    for row in control_holds if row.get('purpose') == 'portable_presentation']
    for row in [*source_gaps, *(job.get('scopedPreflight') or {}).get('issues', ()), *quality['issues'], *(validation.get('requiredMeasurements') or {}).get('issues', ())]:
        if (video_grip_detail(row) or row.get('passageDetail')) and row not in grip_details:
            grip_details.append(row)
    preparation_warnings = (job.get('executionPreparation') or {}).get('skipped', ())
    job['sceneRenderGate'] = {'status': 'ready_with_warnings' if critical or preparation_warnings else 'ready',
                              'videoGripDetails': deepcopy(grip_details),
                              'placementDetails': deepcopy((validation.get('environment') or {}).get('placementDetails', [])),
                              'issues': deepcopy(critical), 'correctionsUsed': budget['used']}
    responses = job.get('scopedRepairResponses') or []
    if responses and responses[-1]['status']=='submitted_for_revalidation':
        responses[-1]['status'] = 'revalidated' if validation.get('passed') else 'remaining_mismatch'
        responses[-1]['visibilityIssues'] = deepcopy((validation.get('visibility') or {}).get('criticalIssues',[]))
    if job.get('previsExecution') == 'spatial_v1':
        pipeline = job.setdefault('spatialPipeline', {})
        pipeline['measurement'] = {'status': 'mismatch' if critical else 'measured',
                                   'issues': deepcopy(critical), 'correctionAttempts': budget['used']}
    gate_required_visibility(job, validation, emit)
    if job.get('previsExecution') == 'spatial_v1':
        # Camera visibility findings are handled by the shared warning path.
        spatial_blockers = [row for row in critical if row.get('path') not in ('camera', 'visibility')]
        report = job.get('spatialImplementation') or {}
        if report.get('topologySkip'):
            # The simplified stage was explicitly allowed to proceed without
            # its authored room choreography. Keep missing actions visible in
            # the review while allowing the available preview to render.
            skipped_actions = [row for row in spatial_blockers if row.get('kind') == 'source_blocking_action_missing']
            if skipped_actions:
                job['sceneRenderGate']['skippedSourceActions'] = deepcopy(skipped_actions)
                spatial_blockers = [row for row in spatial_blockers if row not in skipped_actions]
                emit('log', f'[previs-space] 연결 공간 대체 장면 · 원문 동작 누락 {len(skipped_actions)}건 기록 후 계속')
        runtime = execution_result.get('serverCorrection') or {}
        if isinstance(report, dict) and 'status' in report:
            rendered = runtime.get('environmentObjects') or {}
            measured = runtime.get('environmentShots') or []
            missing = sorted(row['id'] for row in report.get('environment', ()) if row['id'] not in rendered)
            unseen = sorted({row['area'] for row in report.get('sceneryShots', ())}
                            - {row['area'] for row in measured if row.get('visible')})
            report['blender'] = {'environmentObjects': rendered, 'environmentShots': measured}
            for kind, values in (('environment_mesh_missing', missing), ('environment_shot_not_visible', unseen)):
                if values:
                    issue = {'kind':kind,'status':'mismatch','targets':values}
                    report['issues'].append(issue)
                    spatial_blockers.append(issue)
                    job['sceneRenderGate']['issues'].append(issue)
            failed_routes = [row for row in report['issues'] if row.get('kind')=='spatial_path_unresolved']
            spatial_blockers.extend(failed_routes)
            job['sceneRenderGate']['issues'].extend(failed_routes)
            if report['issues']:
                report['status'] = 'incomplete'
                job['executionStructure']['spatialStatus'] = 'incomplete'
            else:
                report['status'] = 'measured'
                job['executionStructure']['spatialStatus'] = 'measured'
        camera_blockers = ['connected_camera_path_blocked']
        if (validation.get('camera') or {}).get('passed') is False:
            camera_blockers.append('connected_locked_envelope_unverified')
        for reason in camera_blockers:
            blocked = [row for row in motion_warnings if row.get('reason') == reason]
            if blocked:
                finding = {'kind': reason, 'status': 'mismatch',
                           'shots': sorted({row['shot'] for row in blocked}), 'sampleCount': len(blocked)}
                spatial_blockers.append(finding)
                job['sceneRenderGate']['issues'].append(finding)
    else:
        spatial_blockers = []
    if spatial_blockers:
        if job.get('previsPartialExecution'):
            job['sceneRenderGate']['status'] = 'ready_with_warnings'
            record_previs_validation_skip(job, 'spatial_measurement', spatial_blockers, emit)
        else:
            job['sceneRenderGate']['status'] = 'blocked_spatial_validation'
            emit('checkpoint', None)
            raise SceneQualityGateError('공통 공간 프리비즈의 통합 검증을 통과하지 못했습니다.')
    if not critical and job.get('regenerateIncomplete') and not job.get('validationWarningsOnly'):
        outcome = completion_outcome(job)
        if outcome['completionStatus'] == 'incomplete':
            raise SceneDesignError('프리비즈 실행 결과가 불완전해 새 설계가 필요합니다.',
                                   outcome['requestCompliance']['issues'], stage='runtime_validation')
    if critical:
        emit('log', f'[previs-quality] 핵심 실행 검증 미충족 · {len(critical)}건 · 기록 후 렌더링 계속 · 미충족 연출 영상 모델 위임')
    job['composition']['state'] = 'completed'
    if quality.get('status') == 'mismatch':
        job.setdefault('qualityWarnings', []).append({'stage': 'previs_execution', 'issues': quality.get('issues', [])})
        emit('log', '[previs-quality] 장면 실행 조건 미달 · 경고 기록 후 렌더링 계속')
        emit('checkpoint', None)
    job['reviewBudget'] = {'used': 0, 'limit': 2, 'buildCommitted': True}
    emit('checkpoint', None)
    emit('log', '[previs-scene] ' + ('Python 구도 검증 완료' if validation.get('passed') else 'Python 구도 검증 경고')
         + ' · MP4 렌더링 시작')
    # Read-only queries can advance the tool's operation sequence. Refresh guards
    # before rendering instead of reusing the preceding mutation's sequence.
    diagnostics = job.get('sceneDiagnosticsRef') or {}
    transfer = diagnostics.get('transfer') or {}
    needs_refresh = diagnostics.get('transport') == 'blender_text_chunks' and not transfer.get('inline')
    settled = None if needs_refresh else operation
    result = await finalize_current_previs(client, job, history, emit, settled_operation=settled)
    if job.get('previsExecution') == 'spatial_v1':
        job.setdefault('spatialPipeline', {})['render'] = {
            'status': 'generated' if any(row.get('mediaType') == 'video/mp4' for row in job.get('media', ()))
            else 'unavailable',
        }
    return result
