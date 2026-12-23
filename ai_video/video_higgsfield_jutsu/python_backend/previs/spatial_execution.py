"""Opt-in spatial execution through the existing preview job lifecycle."""

from copy import deepcopy

from ..scene.contract_validation import contract_issues
from ..scene.scene_execution_audit import source_required_events
from ..scene.scene_execution_links import _mentions_entity
from ..scene.scene_response_adapter import extract_scene_object
from .space_prototype.actions import ACTIONS, blocking_action
from .space_prototype.direction import authored_direction, implementation
from .space_prototype.live_design import selection_body
from .space_prototype.pipeline import build, camera_plan, digest, layout_subjects, selection_request, timing
from .space_prototype.space import validate_space

SPATIAL_PATH = "spatial_v1"


class Stages:
    def stage(self, name, inputs, execute):
        return execute()


def inferred_head_tracking(job, measurement):
    """Distinguish inferred look targets from source-authored eyelines."""
    if measurement.get("kind") != "tracking_direction" or measurement.get("bodyPart") != "head":
        return False
    plan = job.get("sceneDesign") or {}
    target = next((row for row in plan.get("subjects", ()) if row["id"] == measurement.get("target")), None)
    index = measurement.get("track")
    if target is None or type(index) is not int or not 0 <= index < len(plan.get("tracks", ())):
        return False
    linked = {row["requirementId"] for row in job.get("requiredActionTrace", ())
              if any(track["index"] == index for track in row.get("executionTracks", ()))}
    events = [row for row in job.get("sourceRequiredEvents", ()) if row["eventId"] in linked]
    return bool(events) and {row["eventId"] for row in events} == linked and all(
        row.get("sourceQuote") and row.get("target") != target["id"]
        and not _mentions_entity(row["sourceQuote"], target) for row in events
    )


def validate_layout(layout, duration):
    if not isinstance(layout, dict) or set(layout) != {"space", "cast", "shots"}:
        raise ValueError("spatialLayout에는 space, cast, shots가 필요합니다.")
    space = layout["space"]
    if not space.get("walkableAreas"):
        raise ValueError("최소 한 개의 보행 가능 영역을 지정하세요.")
    validate_space(space)
    scene = {"cast": layout["cast"], "shots": layout["shots"], "duration": duration}
    placed = layout_subjects(space, scene)
    ids = {row["id"] for row in placed["subjects"]}
    if not placed["proxies"] or len(ids) != len(placed["subjects"]):
        raise ValueError("공간 객체 ID는 고유해야 하며 인물이 한 명 이상 필요합니다.")
    end = 0
    for shot in camera_plan(scene):
        timing(shot, duration)
        if shot["start"] != end or set(shot["camera"]["focus"]) - ids:
            raise ValueError("촬영 시간축과 촬영 대상을 확인하세요.")
        end = shot["end"]
    if end != duration:
        raise ValueError("촬영 구간이 전체 시간축을 덮어야 합니다.")


def setup(job):
    layout = job["spatialLayout"]
    source = job.get("scenePrompt") or job["request"]
    scene = {"story": source, "duration": job["duration"], "aspect": job["aspect"],
             "cast": layout["cast"], "fixtures": layout["space"]["fixtures"], "shots": layout["shots"]}
    subjects = layout_subjects(layout["space"], scene)["subjects"]
    events = source_required_events(source, subjects)
    job["sourceRequiredEvents"] = events
    subject_ids = {s["id"] for s in subjects}
    actors = {s["id"] for s in subjects if s["kind"] == "human"}
    requirements = [{"id": row["eventId"], **{key: row[key] for key in ("sourceQuote", "subject", "sourceCard")
                                             if key in row},
                     "acceptableActions": list(dict.fromkeys([row["action"], *row["acceptableActions"]])),
                     **({"target": row["target"]} if row.get("target") in subject_ids else {})}
                    for row in events if row.get("acceptableActions") and row.get("subject") in actors]
    scene["requirements"] = requirements
    return {"space": layout["space"], "scenario": scene}


def action_issue(row, case):
    """Validate goal relation types and leave the authored value intact on failure."""
    space = case["space"]
    mark = row.get("goal")
    operation = blocking_action(row)
    if operation in ("walk", "run"):
        if mark is None:
            return "goal_unresolved"
        if not isinstance(mark, dict):
            return "goal_must_be_an_object"
        relation = mark.get("relation")
        target = mark.get("targetId")
        if relation in ("at", "along") and target not in space["zones"]:
            return "destination_must_be_registered_mark"
        if relation == "near" and not any(r["id"] == target and r.get("approach") is not None
                                           for r in space["fixtures"]):
            return "destination_must_have_approach"
        if relation not in ("at", "along", "near"):
            return "unsupported_goal_relation"
        area = mark.get("viaAreaId")
        if (relation == "along" or area is not None) and area not in space["walkableAreas"]:
            return "goal_requires_walkable_area"
    entry = ACTIONS.get(operation)
    if entry and entry.target in ("seat", "bed", "surface") and not any(
            fixture["id"] == row.get("target") and fixture.get("support") == entry.target
            for fixture in space["fixtures"]):
        return "target_support_type_mismatch"
    return None


def review_candidate(job, case, selections, schema):
    scene = case["scenario"]
    job["spatialRawDesign"] = deepcopy(selections)
    requirements = scene["requirements"]
    envelope = {**schema, "properties": {**schema["properties"], "actions": {"type": "array"}}}
    shape = contract_issues(selections, envelope)
    rows = selections.get("actions", []) if not shape else []
    if shape or any(not isinstance(row, dict) or not isinstance(row.get("id"), str) for row in rows):
        job["spatialDesignIssues"] = [{"path": row["path"], "reason": row["message"]} for row in shape]
        raise ValueError("공간 설계 응답이 스키마를 충족하지 못했습니다.")
    by_id = {req["id"]: [] for req in requirements}
    for row in rows:
        links = row.get("requirementIds")
        for ident in links if isinstance(links, list) else ():
            if isinstance(ident, str) and ident in by_id:
                by_id[ident].append(row.get("id"))
    trace = job["requiredActionTrace"] = [
        {"requirementId": req["id"], "sourceCard": req.get("sourceCard"), "actionIds": by_id[req["id"]],
         "design": "present" if by_id[req["id"]] else "missing", "execution": "not_attempted"}
        for req in requirements]
    invalid = {}
    action_schema = schema["properties"]["actions"]["items"]
    for row in rows:
        try:
            reason = action_issue(row, case)
            issues = contract_issues(row, action_schema)
            if not reason and issues:
                reason = f"{issues[0]['path']}: {issues[0]['message']}"
            if not reason:
                authored_direction({"actions": [row], "performance": []}, requirements, source=scene["story"])
                timing(row, scene["duration"])
        except (KeyError, TypeError, ValueError) as error:
            reason = str(error)
        if reason:
            invalid[row["id"]] = reason
    if len({row["id"] for row in rows}) != len(rows):
        raise ValueError("공간 설계에서 행동 ID가 중복됐습니다.")
    job["spatialDesignIssues"] = [{"actionId": key, "reason": value} for key, value in invalid.items()]
    job["spatialNormalizedDesign"] = deepcopy(authored_direction(
        {"actions": [row for row in rows if row["id"] not in invalid], "performance": selections["performance"]},
        requirements, source=scene["story"]))
    for row in trace:
        if any(ident in invalid for ident in row["actionIds"]):
            row["execution"] = "rejected_design_relation"
        elif row["design"] == "present" and not job["spatialNormalizedDesign"]["coverage"][row["requirementId"]]:
            row["execution"] = "normalization_loss"
    if invalid or any(row["design"] == "missing" for row in trace):
        # Prefixes before an invalid action and independent actors are still inspectable.
        blocked = {}
        for row in rows:
            operation = blocking_action(row)
            entry = ACTIONS.get(operation)
            state_dependency = (entry is None or entry.channel in ("movement", "posture")
                                or entry.target in ("prop", "surface"))
            if row["id"] in invalid and state_dependency and type(row.get("start")) in (int, float):
                actor = row.get("subject")
                blocked[actor] = min(blocked.get(actor, row["start"]), row["start"])
        safe = [row for row in job["spatialNormalizedDesign"]["actions"]
                if row["end"] <= blocked.get(row["subject"], float("inf"))]
        unaffected = {action["id"] for action in safe}
        for row in trace:
            if row["execution"] == "not_attempted" and row["actionIds"] and not unaffected.intersection(row["actionIds"]):
                row["execution"] = "blocked_by_dependency"
        if safe:
            from .space_prototype.actions import compile_actions
            try:
                subjects = layout_subjects(case["space"], scene)["subjects"]
                partial = compile_actions(case["space"], subjects, safe, shots=scene["shots"])
            except (KeyError, TypeError, ValueError) as error:
                job["spatialExecutionError"] = str(error)
            else:
                job["spatialPartialExecution"] = partial
                retained = {decision["selection"]["id"] for decision in partial["decisions"]}
                for row in trace:
                    if row["execution"] == "not_attempted" and set(row["actionIds"]) & retained:
                        row["execution"] = "partial"
        raise ValueError("공간 설계에 누락되거나 실행할 수 없는 필수 행동이 있습니다. 단계별 기록을 확인하세요.")
    return trace


async def run_spatial(job, client, request, history, emit):
    from .execution import run_scene
    from ..scene.scene_contract import legacy_plan

    job["sceneRenderGate"] = {"status": "blocked_spatial_validation"}
    case = setup(job)
    packet = selection_request(case["space"], case["scenario"])
    packet["input"]["shots"] = case["scenario"]["shots"]
    space = case["space"]
    packet["input"]["spaceRelations"] = {
        "at": {"targetType": "floor_mark", "targets": list(space["zones"])},
        "along": {"targetType": "floor_mark", "requiresArea": list(space["walkableAreas"])},
        "near": {"targetType": "fixture_with_approach",
                 "targets": [row["id"] for row in space["fixtures"] if row.get("approach")]},
        "support": [{"id": row["id"], "type": row["support"]} for row in space["fixtures"] if row.get("support")],
    }
    job["executionStructure"] = {"path": SPATIAL_PATH, "version": 2, "spaceRevision": digest(case["space"])}
    emit("log", f"[previs-mode] 실행 구조 {SPATIAL_PATH} · 공간 {job['executionStructure']['spaceRevision'][:12]}")
    from .policy import INITIAL_DESIGN_STAGE
    response = await request("responses", selection_body(packet, job["initialDesignRequestedModel"]),
                             stage_label=INITIAL_DESIGN_STAGE)
    job["rawSceneModelResponse"] = response
    job["initialDesignModel"] = (response.get("_model_route") or {}).get("model") or response.get("model")
    selections = extract_scene_object(response)
    trace = review_candidate(job, case, selections, packet["schema"])
    try:
        plan, _, motion, review = build({**case, "selections": selections}, Stages())
    except (TypeError, ValueError, KeyError) as error:
        for row in trace:
            if row["design"] == "present":
                row["execution"] = "execution_conversion_failed"
        job["spatialExecutionError"] = str(error)
        raise
    outcomes = implementation(motion["direction"], motion)
    job["spatialImplementation"] = outcomes
    job["spatialShotDesign"] = {"authored": deepcopy(case["scenario"]["shots"]),
                                "resolved": deepcopy(plan["scenes"]), "changes": review["cameraAdjustments"]}
    for row in trace:
        linked = [entry for entry in outcomes if row["requirementId"] in entry["requirementIds"]]
        row["execution"] = ("partial" if any(entry["compiledLevel"] for entry in linked)
                            else "delegated" if linked and all(entry["status"] == "delegated" for entry in linked)
                            else "execution_conversion_failed")
    if review["designIssues"] or review["motionIssues"]:
        job["spatialExecutionError"] = {"design": review["designIssues"], "motion": review["motionIssues"]}
        raise ValueError("공통 공간 실행 계획이 필수 검증을 통과하지 못했습니다.")
    # Keep authored IDs in the audit and supply the derived card link to the existing motion gate.
    cards = {req["id"]: req.get("sourceCard") for req in case["scenario"]["requirements"]}
    for index, (track, decision) in enumerate(zip(plan["tracks"], motion["decisions"])):
        selection = decision["selection"]
        card = {cards[key] for key in selection["requirementIds"]} - {None}
        if len(card) == 1:
            track["sourceCard"] = next(iter(card))
        for row in trace:
            if row["requirementId"] in selection["requirementIds"]:
                row.setdefault("executionTracks", []).append({"index": index, "actionId": selection["id"],
                                                              "start": track["start"], "end": track["end"]})
    job.update(sceneDesign=plan, plan=legacy_plan(plan), sceneAdapter={
        "status": "execution_ready", "unresolved": [], "executionIntegrity": {"passed": True, "issues": []}},
        sceneDirection=None, serverSceneCorrection={"runtime": {}, "changes": []},
        sceneState={}, relationQuality={"passed": True},
        runtimeCorrectionBudget={"used": 0, "limit": 0})
    emit("checkpoint", None)
    try:
        return await run_scene(client, job, plan, history, emit, prepared=True)
    finally:
        measured = {row["eventId"] for row in job.get("requiredLocomotion", {}).get("runtime", ())
                    if row["trajectoryStatus"] == "verified"}
        for row in trace:
            if row["requirementId"] in measured:
                row["execution"] = "implemented"
