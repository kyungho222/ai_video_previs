"""Bounded scene quality review, render finalization and artifact recovery."""

import ast
import json
import re
import time
from uuid import uuid4

from ..integrations.cloud_python import check_cloud_python_size, prepare_cloud_python, motion_requirements


from ..integrations.remote_tools import tool_kind, result_data, call_tool, settle_operation, operation_recovery_needed


SCENE_REVIEW_LIMIT = 5
INITIAL_BUILD_LIMIT = 3
RENDERABLE_SCENE_GATE_STATES = frozenset(('ready', 'ready_with_warnings'))


def critical_visibility_issues(validation):
    report = validation.get('visibility') or {}
    return report.get('criticalIssues', []) if report.get('checked') is True else []

_RENDER_MARKER = re.compile(
    r"^JUTSU_RENDER (prepare_start|validation_start|check_start|check_end|validation_complete|"
    r"allocation_start|frame_plan|render_start|frame_start|frame_complete|render_error|render_return|"
    r"render_complete|publish_start|publish_complete|published|manifest_start|manifest_end)\b(.*)$"
)
_RENDER_FIELD = re.compile(
    r"\b(check|frame|elapsed|seconds|frame_seconds|last_started|last_completed|post_write_seconds|"
    r"start|end|step|fps|width|height|objects)="
    r"(None|-?\d{1,9}(?:\.\d{1,6})?|visibility|scene_build|motion|stage_camera|camera|vehicle|dog_mirror)(?=\s|$)"
)


def _render_progress(content, operation_id):
    if not isinstance(content, dict):
        return []
    operation = content.get("operation") or {}
    if operation.get("id") != operation_id:
        return []
    stdout = (operation.get("output") or {}).get("stdoutTail")
    if not isinstance(stdout, str):
        return []
    events = []
    for line in stdout.splitlines():
        match = _RENDER_MARKER.fullmatch(line.strip())
        if match:
            phase, detail = match.groups()
            fields = {} if phase == "render_start" else dict(_RENDER_FIELD.findall(detail))
            events.append({"phase": phase, **fields})
    return events


def _render_log_summary(diagnostic):
    status = diagnostic["status"]
    label = {"succeeded": "완료", "failed": "실패", "timed_out": "시간 초과", "expired": "만료"}[status]
    lines = [f"[previs-render] 렌더링 {label}"]
    if status != "succeeded":
        details = []
        if code := diagnostic.get("errorCode"):
            details.append(f"오류 코드 {code}")
        details.append(f"원격 작업 {diagnostic['operationId']}")
        lines.append(" · ".join(details))

        frame = (diagnostic.get("lastCompletedFrame") or {}).get("frame")
        if frame is not None:
            end = (diagnostic.get("framePlan") or {}).get("end")
            frame_progress = f"{frame}/{end}" if end is not None else str(frame)
            lines.append(f"마지막 완료 프레임 {frame_progress}")

    timings = []
    for caption, value in (
        ("렌더링", diagnostic.get("renderSeconds")),
        ("응답 대기", diagnostic.get("observedWaitSeconds")),
    ):
        try:
            seconds = float(value)
        except (TypeError, ValueError):
            continue
        timings.append(f"{caption} {seconds:.2f}초")
    if timings:
        lines.append(" · ".join(timings))
    return "\n  ".join(lines)


CAMERA_QUALITY_REPORT_CODE = """
_jutsu_visibility_report = previs_validate_visibility(_jutsu_motion_requirements)
print(_jutsu_json.dumps({"event": "previs_visibility", "report": _jutsu_visibility_report}))
_jutsu_camera_issues = [
    {"key": issue["key"], "message": issue["message"][:400]}
    for issue in previs_quality_report()["issues"]
    if issue.get("check") == "camera"
]
print(_jutsu_json.dumps({"event": "previs_camera_quality", "issues": _jutsu_camera_issues[:8]}))
"""


def camera_quality_feedback(job, project_id):
    report = job.get("cameraQuality") or {}
    if report.get("projectId") != project_id or not report.get("issues"):
        return None
    return {
        "code": "CAMERA_QUALITY_REPAIR_REQUIRED",
        "issues": report["issues"],
        "message": (
            "Use the committed scene and its current revision and scene sequence. "
            "Spend the next available review on a camera-only correction with a new operationId. "
            "Keep the existing subjects and their animation. Fix the reported framing or movement "
            "issues, including camera-to-subject line-of-sight obstructions. Preserve subjects and environment; "
            "choose a clear continuous camera route and recheck previs_validate_visibility() after the final camera changes "
            "before requesting the render. Respect intentional occlusion explicitly requested by the user."
        ),
    }


def capture_spatial_manifest(job, content, definitions):
    operation = content.get("operation") or {}
    if operation.get("status") != "succeeded":
        return
    tool = next((item for item in definitions if tool_kind(item["name"]) == "get_artifact"), None)
    if not tool:
        return
    for artifact in operation.get("generatedArtifacts", []):
        if (
            artifact.get("name") == "previs-spatial.json"
            and artifact.get("mediaType") == "application/json"
            and artifact.get("id")
        ):
            job["spatialManifestRef"] = {
                "tool": tool["name"],
                "arguments": {
                    "projectId": operation["projectId"],
                    "operationId": operation["id"],
                    "artifactId": artifact["id"],
                },
            }


def render_only_code(code):
    """Only the plain render helper call is exempt from the scene edit budget."""
    try:
        body = ast.parse(code).body
    except (SyntaxError, TypeError):
        return False
    if len(body) != 1:
        return False
    statement = body[0]
    if isinstance(statement, ast.Assign):
        if not all(isinstance(target, ast.Name) for target in statement.targets):
            return False
        value = statement.value
    elif isinstance(statement, ast.Expr):
        value = statement.value
    else:
        return False
    return (
        isinstance(value, ast.Call)
        and isinstance(value.func, ast.Name)
        and value.func.id == "render_previs"
        and not value.args
        and all(isinstance(keyword.value, ast.Constant) for keyword in value.keywords)
    )


def count_scene_review(job, kind, code, emit):
    budget = job.setdefault(
        "reviewBudget",
        {
            "limit": SCENE_REVIEW_LIMIT,
            "used": 0,
            "buildAttempted": False,
            "buildCommitted": False,
            "initialBuildAttempts": 0,
        },
    )
    mutation = kind == "run_python" and not render_only_code(code)
    if not budget.get("buildCommitted"):
        if mutation:
            budget["buildAttempted"] = True
            budget["initialBuildAttempts"] = budget.get("initialBuildAttempts", 0) + 1
            emit("checkpoint", None)
            emit(
                "log",
                f"[previs-build] 초기 장면 실행 {budget['initialBuildAttempts']}/{INITIAL_BUILD_LIMIT}",
            )
        return
    if mutation or kind in ("query_python", "get_project", "get_glb", "show_scene", "import_asset"):
        budget["used"] += 1
        emit("checkpoint", None)
        emit("log", f"[previs-review] 장면 조회·수정 {budget['used']}/{budget['limit']}")


def _measured_spatial_destinations(job):
    space = job.get('spatialImplementation') or {}
    bounds = {row['id']: row['bounds'] for row in space.get('areas', ())}
    report = (job.get('runtimeValidation') or {}).get('boundaryPassage') or {}
    measured = set()
    if report.get('status') != 'verified_samples':
        return measured
    for binding in space.get('passageBindings', ()):
        area = bounds.get(binding['area'])
        if not area:
            continue
        for crossing in report.get('checks', ()):
            if (crossing.get('subject') != binding['subject']
                    or crossing.get('boundary') != binding['opening']
                    or crossing.get('sourceCard') != binding['sourceCard']
                    or binding['sourceQuote'] not in crossing.get('sourceQuote', '')):
                continue
            position = crossing.get('measuredEnd')
            if position and area[0] < position[0] < area[2] and area[1] < position[1] < area[3]:
                measured.add((binding['sourceCard'], binding['subject'], crossing['action']))
    return measured


def _merge_occlusion_issues(issues):
    result, by_cause = [], {}
    for row in issues:
        blockers = tuple(sorted(row.get('occluders') or ()))
        if row.get('kind') != 'required_subject_occluded' or not blockers or not row.get('subject'):
            result.append(row)
            continue
        key = (row.get('shot'), row.get('startFrame'), row.get('endFrame'), blockers)
        if key not in by_cause:
            by_cause[key] = len(result)
            result.append(row)
            continue
        index = by_cause[key]
        prior = result[index]
        selected = row if row.get('stage') == 'previs_runtime_validation' else prior
        subjects = list(dict.fromkeys([*prior.get('affectedSubjects', [prior['subject']]), row['subject']]))
        result[index] = {**selected, **({'affectedSubjects':subjects} if len(subjects)>1 else {})}
    return result


def _measured_hand_detail_keys(validation):
    """Require a final-state measurement for the same operation and interval."""
    measurement = (validation or {}).get('requiredMeasurements') or {}
    matched = {_operation_key(row) for row in measurement.get('checks', ())
               if row.get('kind') == 'prop_final_state' and row.get('status') == 'matched'
               and type(row.get('measuredFrame')) is int and row.get('expected') is not None
               and row.get('observed') is not None}
    return {_operation_key(row) for row in measurement.get('issues', ())
            if row.get('kind') == 'prop_interaction' and row.get('handDetailDeferred') is True
            and _operation_key(row) in matched}


def _operation_key(row):
    return tuple(row.get(field) for field in ('subject', 'target', 'action', 'start', 'end'))


def _resolved_design_geometry(job, warning, issue):
    # Keep draft errors in the design log once the same geometry is resolved.
    import math
    import re

    if warning.get('stage') != 'scene_design' or issue.get('message') not in (
            'expected number', 'required field missing'):
        return False
    raw = job.get('rawSceneDirection') or {}
    final = job.get('sceneDesign') or {}
    path = issue.get('path', '')
    match = re.fullmatch(r'subjects\[(\d+)\]\.yaw', path)
    field = 'yaw'
    camera = re.fullmatch(r'beats\[(\d+)\]\.camera\.(azimuth|end_azimuth|elevation)', path)
    if camera:
        index, field = int(camera[1]), camera[2]
        beats = raw.get('beats', ())
        if index >= len(beats) or (beats[index].get('camera') or {}).get(field) is not None:
            return False
        shots = [row['camera'] for row in final.get('scenes', ())
                 if row.get('sourceBeat') == index and row.get('sourceCard') == beats[index].get('card')]
        return bool(shots) and all(type(shot.get(field)) in (int, float) and math.isfinite(shot[field])
                                   for shot in shots)
    if match:
        index = int(match[1])
        source = raw.get('subjects', ())
        if index >= len(source) or not isinstance(source[index], dict):
            return False
        if source[index].get(field) is not None:
            return False
        ident = source[index].get('id')
        rows = [row for row in final.get('subjects', ()) if ident and row.get('id') == ident]
    else:
        match = re.fullmatch(r'beats\[(\d+)\]\.actions\[(\d+)\]\.(position|yaw)', path)
        if not match:
            return False
        index, action_index, field = int(match[1]), int(match[2]), match[3]
        beats = raw.get('beats', ())
        if index >= len(beats) or not isinstance(beats[index], dict):
            return False
        beat = beats[index]
        actions = beat.get('actions') or ()
        if action_index >= len(actions) or not isinstance(actions[action_index], dict):
            return False
        action = actions[action_index]
        if action.get(field) is not None:
            return False
        # Require a single unambiguous executable instance of the exact draft action.
        identity = ('subject', 'action', 'target', 'hand', 'ownership')
        if not action.get('subject') or not action.get('action') or sum(
                isinstance(other, dict) and all(other.get(key) == action.get(key) for key in identity)
                for other in actions) != 1:
            return False
        rows = [row for row in final.get('tracks', ()) if row.get('sourceBeat') == index
                and row.get('sourceCard') == beat.get('card', 0)
                and all(row.get(key) == action.get(key) for key in identity)]
        if field == 'position' and action['action'] in ('walk', 'run', 'move'):
            return False  # A valid vector alone does not prove the route or its endpoint.
    if len(rows) != 1:
        return False
    value = rows[0].get(field)
    numbers = value if field == 'position' and isinstance(value, list) and len(value) == 3 else [value]
    return all(type(number) in (int, float) and math.isfinite(number) for number in numbers)


def completion_outcome(job):
    quality = job.get('intentQuality')
    from copy import deepcopy
    from ..scene.scene_adapter_completion import semantic_completion_handoff
    issues=deepcopy((quality or {}).get('issues',[]))
    fallback_mode = (job.get('previsFallback') or {}).get('mode')
    if fallback_mode == 'minimal':
        issues.append({'kind': 'previs_fallback', 'status': 'mismatch', 'mode': fallback_mode,
                       'message': '요청 장면을 복구하지 못해 최소 프리비즈를 저장했습니다.'})
    issues.extend(deepcopy((job.get('executionPreflight') or {}).get('issues', [])))
    issues.extend(deepcopy((job.get('scopedPreflight') or {}).get('issues', [])))
    space_report = job.get('spatialImplementation')
    if isinstance(space_report, dict) and space_report.get('status') == 'incomplete':
        issues.extend({**row, 'status': row.get('status','unverified'),
                       'completionTarget':row.get('completionTarget','previs_spatial_design')} for row in space_report.get('issues', ()))
    visual_reviews = job.get('previsVisualReviews') or ()
    visual_details = []
    if visual_reviews:
        from .visual_delegation import classify_visual_details

        visual_issues, visual_details = classify_visual_details(job, visual_reviews[-1].get('issues', ()))
        issues.extend({**row, 'kind': 'previs_visual_review', 'stage': 'previs_visual_review',
                       'status': 'mismatch' if row['status'] == 'issue' else 'unverified'}
                      for row in visual_issues)
        if visual_reviews[-1]['status'] == 'unavailable':
            issues.append({'kind': 'previs_visual_review', 'status': 'unverified',
                           'message': '완성 MP4 프레임 검수를 완료하지 못했습니다.'})
    gate_issues = (job.get('sceneRenderGate') or {}).get('issues', [])
    for row in gate_issues:
        issue = {**deepcopy(row), 'completionTarget': 'final_video_model'}
        if row.get('path') in ('requiredMeasurements', 'contacts', 'visibility', 'camera', 'supportValidation'):
            issue['stage'] = 'previs_runtime_validation'
        match = next((existing for existing in issues if all(
            existing.get(key) == value for key, value in row.items() if key != 'path'
        ) and existing.get('path', row.get('path')) == row.get('path')), None)
        if match is not None:
            match.update(issue)
        else:
            issues.append(issue)
    runtime = (job.get('serverSceneCorrection') or {}).get('runtime') or {}
    for prop in (runtime.get('secondaryVisibility') or {}).get('propFraming', ()):
        if prop['status'] == 'unresolved':
            issues.append({'kind': 'requested_prop_offscreen', 'status': 'mismatch',
                           'subject': prop['subject'], 'reason': prop['reason'],
                           'message': '요청된 소품을 고정 샷의 화면 안에 배치하지 못했습니다.'})
    verified_destinations = _measured_spatial_destinations(job)
    verified_routes = {(row.get('sourceCard'), row.get('subject'), row.get('action'))
                       for row in (job.get('requiredLocomotion') or {}).get('runtime', ())
                       if row.get('trajectoryStatus') == 'verified'}
    for warning in job.get('pythonValidationWarnings',[]):
        # A preflight placeholder remains in diagnostics. A measured crossing
        # through the bound opening into the destination settles that warning.
        for row in warning.get('issues') or [warning]:
            if _resolved_design_geometry(job, warning, row):
                continue
            original = row.get('originalAction') or {}
            cards = row.get('sourceCards') or ()
            if (row.get('reason') == 'unverified_movement_destination' and len(cards) == 1
                    and (cards[0], original.get('subject'), original.get('action')) in verified_destinations | verified_routes):
                continue
            detail = deepcopy(row)
            detail.setdefault('kind', detail.get('reason') or 'python_validation_unmet')
            detail.setdefault('status', warning.get('status', 'warning'))
            if not any(all(existing.get(key) == detail.get(key) for key in (
                    'kind', 'path', 'subject', 'target', 'sourceQuote', 'message'
            )) for existing in issues):
                issues.append(detail)
    verified_event_ids = {row['eventId'] for row in (job.get('requiredLocomotion') or {}).get('runtime', ())
                          if row.get('eventId') and row.get('trajectoryStatus') == 'verified'}
    issues = [row for row in issues if not (row.get('kind') == 'source_required_locomotion'
                                            and row.get('eventId') in verified_event_ids)]
    for skip in job.get('previsValidationSkips', ()):
        for row in skip.get('issues', ()):
            if row.get('kind') == 'source_required_locomotion' and row.get('eventId') in verified_event_ids:
                continue
            detail = {**deepcopy(row), 'stage': skip['stage'], 'completionTarget': 'final_video_model'}
            detail.setdefault('status', 'unverified')
            if not any(all(existing.get(key) == detail.get(key) for key in (
                    'kind', 'path', 'subject', 'target', 'sourceCard', 'reason', 'message'
            )) for existing in issues):
                issues.append(detail)
    remaining = semantic_completion_handoff(job['sceneDirection'], job.get('request',''),
        observed_camera_cards=job.get('observedCameraCards', ()),
        measured_travel=(job.get('requiredLocomotion') or {}).get('runtime', ())) if job.get('sceneDirection') else []
    for issue in remaining:
        if issue not in issues:issues.append(issue)
    if job.get('eventStateDesign') and job.get('previsControlHolds'):
        from .event_states import reconcile_measured_possession

        measured_coverage = {'issues': issues}
        reconcile_measured_possession(measured_coverage, job['eventStateDesign'], job['previsControlHolds'])
        issues = measured_coverage['issues']
    from .quality_control import video_grip_detail
    completion_issues = [issue for issue in issues if issue.get('stage') != 'previs_runtime_validation'
                         and not (video_grip_detail(issue) or issue.get('passageDetail'))]
    incomplete = any(issue.get('status') != 'unverified' for issue in completion_issues) or any(
        issue.get('completionTarget') in ('final_video_model', 'previs_spatial_design')
        for issue in completion_issues
    )
    if not issues and (quality or {}).get('status') == 'mismatch':
        incomplete = True
    validation = job.get('runtimeValidation') or {}
    measured_hands = _measured_hand_detail_keys(validation)
    def is_measured_hand_detail(row):
        return (row.get('kind') == 'prop_interaction' and row.get('handDetailDeferred') is True
                and _operation_key(row) in measured_hands)

    outstanding = [issue for issue in issues if not issue.get('passageDetail') and not is_measured_hand_detail(issue)]
    violated = (any(issue.get('status') != 'unverified' for issue in outstanding)
                or (quality or {}).get('status') == 'mismatch' and (bool(outstanding) or not issues))
    measurement_only_handoff = (
        bool(issues) and all(is_measured_hand_detail(row) for row in issues)
        and bool(visual_reviews) and visual_reviews[-1].get('status') in ('passed', 'issues_found')
        and (quality or {}).get('semanticStatus') in ('unknown', 'matched', 'verified')
        and all((validation.get(key) or {}).get('passed') is True for key in (
            'continuity', 'environment', 'contacts', 'visibility', 'camera', 'executionContract', 'sourceEvidence'))
        and all(is_measured_hand_detail(row) for row in validation['requiredMeasurements'].get('issues', ())))
    semantic_verified = ((quality or {}).get('semanticStatus') in ('matched', 'verified')
                         and not any(is_measured_hand_detail(row) for row in issues))
    render_verified = bool(visual_reviews and visual_reviews[-1].get('status') in ('passed', 'issues_found')
                           and (validation.get('camera') or {}).get('passed') is True)
    verified = bool(not incomplete and not outstanding
                    and (semantic_verified or measurement_only_handoff or render_verified))
    passage_passed = bool(validation.get('boundaryPassage', {}).get('checks')
                          and issues and all(row.get('passageDetail') for row in issues))
    # Multiple stages report the same obstruction. Keep the measured interval
    # and retain every affected subject when the blocker and timing are equal.
    issues = _merge_occlusion_issues(issues)
    compliance={'status':'violated' if violated else 'matched_samples' if verified else 'unverified',
                'issues':issues,'scope':'previs_execution_and_available_measurements'}
    status='incomplete' if incomplete else 'completed' if verified or passage_passed else 'unverified'
    return {'generationOutcome':'succeeded','completionStatus':status,'requestCompliance':compliance,
            'previsVisualDelegations':visual_details}


def completion_result(job, message="프리비즈 MP4 생성이 완료되었습니다."):
    from copy import deepcopy

    outcome = completion_outcome(job)
    if outcome['completionStatus'] == 'incomplete':
        count = len(outcome['requestCompliance']['issues'])
        message = f"미완성 프리비즈 MP4를 저장했습니다. 요청·실행 불일치 또는 미구현 {count}건이 남아 있습니다."
    elif outcome['completionStatus'] == 'unverified':
        message += ' 요청 연출의 완전한 구현은 아직 확인되지 않았습니다.'
    job.update(deepcopy(outcome))
    gate = job.get('sceneRenderGate') or {}
    return {"message": message, "media": job["media"], "intentQuality": job.get('intentQuality'),
            "previsValidationSkips": deepcopy(job.get('previsValidationSkips', [])),
            "previsModelHandoff": bool(outcome['previsVisualDelegations'] or job.get('previsValidationSkips') or gate.get('issues') or any(
                row.get('completionTarget') == 'final_video_model'
                for row in outcome['requestCompliance']['issues']) or any(
                row.get('passageDetail') for row in gate.get('videoGripDetails', ()))),
            "previsFallbackMode": (job.get('previsFallback') or {}).get('mode'), **outcome}


async def finalize_current_previs(client, job, history, emit, *, settled_operation=None, render_source=None):
    """Retrieve a published video, or render the last settled scene, without another AI turn."""
    from .execution import gate_required_visibility

    gate_required_visibility(job, job.get('runtimeValidation') or {}, emit)
    if (gate := job.get('sceneRenderGate')) and gate.get('status') not in RENDERABLE_SCENE_GATE_STATES:
        raise RuntimeError('핵심 실행 검증 결과가 확정되지 않아 MP4 렌더링을 시작할 수 없습니다.')
    if job.get("unresolvedValidation"):
        from .planning import _record_validation_warning
        _record_validation_warning(job,{'issues':[{'path':'unresolvedValidation',
            'message':'실행·필수 검증 미충족','details':job['unresolvedValidation']}]},'finalization')
        emit("checkpoint", None)
    if any(media.get("mediaType") == "video/mp4" for media in job.get("media", [])):
        return completion_result(job)
    projects = job.get("remoteProjects", [])
    if not projects:
        raise RuntimeError("조회·수정을 마쳤지만 생성된 원격 장면이 없어 렌더링할 수 없습니다.")
    project_id = projects[-1]
    emit(
        "log",
        "[previs-finalize] 추가 조회·수정을 종료하고 현재 장면의 영상 생성·회수를 진행합니다.",
    )
    previous = job.get("finalization") or {}
    render_id = previous.get("operationId") if previous.get("projectId") == project_id else None
    job["finalization"] = previous if render_id else {"projectId": project_id, "state": "checking"}
    emit("checkpoint", None)

    async def invoke(kind, arguments):
        tool = next((tool for tool in client.definitions if tool_kind(tool["name"]) == kind), None)
        if tool is None:
            raise RuntimeError("결과 마무리에 필요한 도구가 없습니다: " + kind)
        emit(
            "payload",
            {"endpoint": client.status["endpoint"], "tool": tool["name"], "arguments": arguments},
        )
        operation_id = arguments.get("operationId")
        trace_render = operation_id and operation_id == job["finalization"].get("operationId") and kind in (
            "run_python", "get_operation",
        )
        started = time.monotonic()
        progress = {}

        def capture(content):
            for event in _render_progress(content, operation_id):
                phase = event["phase"]
                if phase in ("frame_start", "frame_complete") and phase in progress:
                    if int(event.get("frame", 0)) < int(progress[phase].get("frame", 0)):
                        continue
                key = phase + "." + event["check"] if event.get("check") else phase
                progress.pop(key, None)
                progress[key] = event

        def tap(event, value):
            if trace_render and event == "response" and isinstance(value, dict):
                capture(result_data(value))
            emit(event, value)

        content = None
        try:
            response = await call_tool(client, tool["name"], arguments, tap)
            tap("response", response)
            response = await settle_operation(client, response, tap)
            content = result_data(response)
        finally:
            if trace_render:
                capture(content)
                operation = (content.get("operation") or {}) if isinstance(content, dict) else {}
                if operation.get("status") in ("succeeded", "failed", "timed_out", "expired"):
                    error = content.get("error") or operation.get("error") or {}
                    previous = job["finalization"].get("renderDiagnostics") or {}
                    diagnostic = {
                        "operationId": operation_id,
                        "status": operation["status"],
                        "errorCode": error.get("code") if isinstance(error, dict) else None,
                        "observedWaitSeconds": round(time.monotonic() - started, 2),
                        "lastMarker": next(reversed(progress.values()), previous.get("lastMarker")),
                        "framePlan": progress.get("frame_plan", previous.get("framePlan")),
                        "lastCompletedFrame": progress.get("frame_complete", previous.get("lastCompletedFrame")),
                        "validationSeconds": (progress.get("validation_complete") or {}).get("seconds"),
                        "renderSeconds": (progress.get("render_complete") or {}).get("seconds"),
                        "publishSeconds": (progress.get("publish_complete") or {}).get("seconds"),
                        "markers": list(progress.values()) or previous.get("markers", []),
                    }
                    job["finalization"]["renderDiagnostics"] = diagnostic
                    emit("log", _render_log_summary(diagnostic))
                    emit("checkpoint", None)
        if not isinstance(content, dict):
            raise RuntimeError("결과 마무리 도구 응답 형식이 올바르지 않습니다: " + kind)
        if content.get("ok") is False or (content.get("operation") or {}).get("status") in (
            "failed",
            "timed_out",
            "expired",
        ):
            error = content.get("error") or (content.get("operation") or {}).get("error") or content
            failure = RuntimeError(
                "현재 장면의 결과 마무리 실패: " + json.dumps(error, ensure_ascii=False)
            )
            failure.tool_response = content
            raise failure
        return content, tool["name"]

    async def retrieve(operation):
        capture_spatial_manifest(job, {"operation": operation}, client.definitions)
        videos = [
            artifact
            for artifact in operation.get("generatedArtifacts", [])
            if artifact.get("mediaType") == "video/mp4" and artifact.get("id")
        ]
        if not videos:
            return None
        arguments = {
            "projectId": project_id,
            "operationId": operation["id"],
            "artifactId": videos[-1]["id"],
        }
        content, name = await invoke("get_artifact", arguments)
        if (content.get("artifact") or {}).get("mediaType") != "video/mp4" or (
            content.get("download") or {}
        ).get("method") != "GET":
            raise RuntimeError("생성된 MP4 다운로드 정보를 확인할 수 없습니다.")
        item = {
            "name": content["artifact"].get("name") or "previs.mp4",
            "mediaType": "video/mp4",
            "download": content["download"],
            "artifactRef": {"tool": name, "arguments": arguments},
        }
        job.setdefault("media", []).append(item)
        render_result = operation.get("result") or {}
        warnings = render_result.get("validationWarnings", [])
        gate_required_visibility(job, {"visibility": render_result.get("visibilityValidation")}, emit)
        job["finalization"].update(
            state="completed", operationId=operation["id"], qualityWarnings=warnings
        )
        emit("checkpoint", None)
        message = "프리비즈 MP4 생성이 완료되었습니다."
        if warnings:
            emit(
                "log",
                f"[previs-finalize] 품질 검증 경고 {len(warnings)}개를 기록하고 영상을 반환합니다.",
            )
            message += f" 품질 검증 경고 {len(warnings)}개가 남아 있습니다."
        return completion_result(job, message)

    async def resume_render(operation_id):
        emit("log", "[previs-recovery] 기존 렌더 작업 상태와 MP4를 조회합니다.")
        arguments = {"projectId": project_id, "operationId": operation_id}
        content, _ = await invoke("get_operation", arguments)
        operation = content.get("operation") or {}
        if (operation.get("projectId") != project_id or operation.get("id") != operation_id
                or operation.get("status") != "succeeded"):
            raise RuntimeError("기존 렌더 작업의 완료 여부를 확인하지 못했습니다.")
        return content

    if render_id:
        content = await resume_render(render_id)
        for record in reversed(job.get("codeOperations", [])):
            if record.get("projectId") == project_id and record.get("operationId") == render_id:
                record["status"] = "succeeded"
                emit("checkpoint", None)
                break
        result = await retrieve(content["operation"])
        if result:
            return result
        raise RuntimeError("기존 렌더 작업에서 게시된 MP4 파일을 찾지 못했습니다.")

    if (
        settled_operation
        and settled_operation.get("status") == "succeeded"
        and settled_operation.get("projectId") == project_id
        and type(settled_operation.get("revisionAfter")) is int
        and type(settled_operation.get("sceneSequenceAfter")) is int
    ):
        result = await retrieve(settled_operation)
        if result:
            return result
        project = {
            "revision": settled_operation["revisionAfter"],
            "sceneSequence": settled_operation["sceneSequenceAfter"],
        }
    else:
        content, _ = await invoke("get_project", {"projectId": project_id})
        project = content.get("project") or content
        active = project.get("activeOperationId")
        last = next(
            (
                operation
                for operation in reversed(job.get("codeOperations", []))
                if operation.get("projectId") == project_id
            ),
            {},
        )
        operation_id = active or last.get("operationId")
        if operation_id:
            # Resolve even a previously submitted/unknown mutation; never blindly replay it.
            tool = next(
                (tool for tool in client.definitions if tool_kind(tool["name"]) == "get_operation"),
                None,
            )
            if tool is None:
                raise RuntimeError("마지막 원격 작업을 확인할 get_operation 도구가 없습니다.")
            arguments = {"projectId": project_id, "operationId": operation_id}
            emit(
                "payload",
                {
                    "endpoint": client.status["endpoint"],
                    "tool": tool["name"],
                    "arguments": arguments,
                },
            )
            response = await call_tool(client, tool["name"], arguments, emit)
            emit("response", response)
            settled = result_data(await settle_operation(client, response, emit)) or {}
            operation = settled.get("operation") or {}
            if operation.get("status") not in ("succeeded", "failed", "timed_out", "expired"):
                raise RuntimeError(
                    "마지막 원격 작업의 완료 여부가 불명확하여 중복 렌더링하지 않았습니다."
                )
            if operation.get("status") == "succeeded" and (
                active or operation.get("revisionAfter") == project.get("revision")
            ):
                result = await retrieve(operation)
                if result:
                    return result
            elif operation.get("status") != "succeeded":
                raise RuntimeError(
                    "마지막 원격 작업 실패: "
                    + json.dumps(settled.get("error") or operation.get("error"), ensure_ascii=False)
                )
            if active:
                content, _ = await invoke("get_project", {"projectId": project_id})
                project = content.get("project") or content
    revision, sequence = project.get("revision"), project.get("sceneSequence")
    if type(revision) is not int or type(sequence) is not int or revision < 1:
        failures = [
            item for item in job.get("repairHistory", []) if item.get("projectId") == project_id
        ]
        detail = (
            json.dumps(failures[-1]["error"], ensure_ascii=False)
            if failures
            else "초기 장면 생성이 완료되지 않았습니다."
        )
        raise RuntimeError("초기 장면을 확정하지 못해 렌더링할 수 없습니다. 마지막 원인: " + detail)
    operation_id = "finalize-previs-" + uuid4().hex[:16]
    render_code = render_source or "result=render_previs()"
    arguments = {
        "projectId": project_id,
        "operationId": operation_id,
        "revision": revision,
        "expectedSceneSequence": sequence,
        "waitSeconds": 8,
        "code": render_source or prepare_cloud_python(
            render_code,
            pack_prelude=True,
            requirements=motion_requirements(
                history,
                detailed_motion=(job.get("plan") or {}).get("motion_detail") == "requested_detail",
            ),
        ),
    }
    python_bytes = check_cloud_python_size(arguments['code'])
    record = {
        "projectId": project_id,
        "operationId": operation_id,
        "status": "submitted",
        "code": render_code,
    }
    job.setdefault("codeOperations", []).append(record)
    job["finalization"].update(state="rendering", operationId=operation_id)
    emit("checkpoint", None)
    emit("log", f"[previs-render] 제출 · operationId={operation_id} · revision={revision} · "
        f"sceneSequence={sequence} · pythonBytes={python_bytes}")
    render_started=time.monotonic()
    try:
        content, _ = await invoke("run_python", arguments)
    except Exception as error:
        response = getattr(error, "tool_response", {})
        if isinstance(response, dict) and "operation" not in response:
            response = result_data(response) or response
        status = (
            (response.get("operation") or {}).get("status") if isinstance(response, dict) else None
        )
        record["status"] = "failed" if status in ("failed", "timed_out", "expired") else "unknown"
        emit("checkpoint", None)
        if record["status"] == "failed" or not operation_recovery_needed(error):
            raise
        content = await resume_render(operation_id)
    finally:
        job.setdefault('pipelineTiming',{})['mp4_render_remote_wall']=time.monotonic()-render_started
    record["status"] = "succeeded"
    emit("checkpoint", None)
    retrieval_started=time.monotonic()
    result = await retrieve(content.get("operation") or {})
    job['pipelineTiming']['artifact_resolution_wall']=time.monotonic()-retrieval_started
    if result:
        return result
    raise RuntimeError("렌더링은 종료됐지만 게시된 MP4 파일 정보를 찾지 못했습니다.")
