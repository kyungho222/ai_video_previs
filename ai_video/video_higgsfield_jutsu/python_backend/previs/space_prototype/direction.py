"""Preserve authored direction independently of its Blender implementation."""

from .actions import ACTIONS, ACTION_MODULE, CORE_MODULES, STATE_ACTIONS, blocking_action, preview_profile
from .space import identifier


def direction_schema(actors, targets, requirement_ids, *, areas=(), marks=(), approach_fixtures=()):
    fields = {
        "id": {"type": "string"},
        "subject": {"type": "string", "enum": actors},
        "action": {"type": "string", "description": "Name any action required by the story."},
        "blockingAction": {"enum": [None, *ACTIONS], "description": (
            "Optional explicit spatial or pose component of the authored action. Use null when no listed component "
            "is individually requested. Keep the full action and intent unchanged.")},
        "target": {"enum": [None, *targets]},
        "hand": {"enum": [None, "left", "right"]},
        "start": {"type": "number"},
        "end": {"type": "number"},
        "intent": {"type": "string"},
        "requirementIds": {"type": "array", "items": {"enum": requirement_ids} if requirement_ids else {"type": "string"}},
        "preview": {"enum": ["required", "preferred", "delegate"]},
    }
    if areas:
        fields["goal"] = {
            "type": ["object", "null"], "additionalProperties": False,
            "required": ["relation", "targetId", "viaAreaId"],
            "description": "Use exactly a goal object or null. For at/along use a floor mark; for near use a fixture ID.",
            "properties": {"relation": {"enum": ["at", "near", "along"]},
                           "targetId": {"enum": list(dict.fromkeys([*marks, *approach_fixtures])),
                                        "description": "Near fixture IDs: " + ", ".join(approach_fixtures)},
                           "viaAreaId": {"enum": [None, *areas]}},
        }
    return {"type": "object", "additionalProperties": False, "required": ["actions", "performance"],
            "properties": {"actions": {"type": "array", "items": {
                "type": "object", "additionalProperties": False, "required": list(fields),
                "properties": fields}},
                "performance": {"type": "array", "items": {"type": "string"}}}}


def authored_direction(selections, requirements, *, source=None):
    ledger = {}
    for requirement in requirements:
        key = requirement["id"]
        if not identifier(key) or key in ledger or not requirement["sourceQuote"].strip():
            raise ValueError(f"Invalid source requirement: {key}.")
        if source is not None and requirement["sourceQuote"] not in source:
            raise ValueError(f"{key}: source quote is absent from the scenario.")
        if requirement.get("blockingKind") not in (None, "movement", "posture"):
            raise ValueError(f"{key}: invalid required blocking kind.")
        ledger[key] = requirement
    actions = {}
    coverage = {key: [] for key in ledger}
    for row in selections["actions"]:
        action = dict(row)
        key = action.get("id")
        if not identifier(key) or key in actions:
            raise ValueError(f"Invalid or duplicate action ID: {key}.")
        if not isinstance(action.get("action"), str) or not action["action"].strip():
            raise ValueError(f"{key}: provide a named action.")
        if ((component := action.get("blockingAction")) is not None
                and (not isinstance(component, str) or component not in ACTIONS
                     or action["action"] in ACTIONS and component != action["action"])):
            raise ValueError(f"{key}: invalid blocking component.")
        if (goal := action.get("goal")) is not None:
            if (not isinstance(goal, dict) or goal.keys() != {"relation", "targetId", "viaAreaId"}
                    or goal["relation"] not in ("at", "near", "along") or not identifier(goal["targetId"])
                    or goal["viaAreaId"] is not None and not identifier(goal["viaAreaId"])
                    or blocking_action(action) not in ("walk", "run")):
                raise ValueError(f"{key}: invalid spatial goal.")
        if not isinstance(action.get("requirementIds"), list) or len(set(action["requirementIds"])) != len(action["requirementIds"]):
            raise ValueError(f"{key}: provide unique source requirement IDs.")
        if action.get("preview") not in ("required", "preferred", "delegate"):
            raise ValueError(f"{key}: choose a preview level.")
        for requirement_id in action["requirementIds"]:
            if requirement_id not in ledger:
                raise ValueError(f"{key}: unknown source requirement {requirement_id}.")
            requirement = ledger[requirement_id]
            if requirement.get("subject", action["subject"]) != action["subject"]:
                raise ValueError(f"{key}: source subject mismatch for {requirement_id}.")
            if requirement.get("target", action.get("target")) != action.get("target"):
                raise ValueError(f"{key}: source target mismatch for {requirement_id}.")
            if requirement.get("action", action["action"]) != action["action"]:
                raise ValueError(f"{key}: source action mismatch for {requirement_id}.")
            operation = blocking_action(action)
            acceptable = requirement.get("acceptableActions")
            if acceptable and action["action"] not in acceptable and operation not in acceptable:
                raise ValueError(f"{key}: action does not implement {requirement_id}.")
            inferred = (requirement.get("required", True) and ACTION_MODULE.get(operation) in CORE_MODULES
                        and operation not in STATE_ACTIONS)
            if requirement.get("mustPreview", inferred) or requirement.get("blockingKind"):
                action["preview"] = "required"
            coverage[requirement_id].append(key)
        actions[key] = action
    missing = [key for key, rows in coverage.items() if not rows and ledger[key].get("required", True)]
    return {"actions": list(actions.values()), "performance": selections["performance"],
            "requirements": requirements, "coverage": coverage, "missingRequirementIds": missing}


def repair_request(approved, issues):
    """Restrict a subsequent design request to failed items using their stable IDs."""
    ids = {issue["actionId"] for issue in issues if issue.get("actionId")}
    missing = {issue["requirementId"] for issue in issues if issue.get("requirementId")}
    return {
        "instructions": "Return replacements keyed by listed action IDs and additions for the listed missing requirements. Preserve all approved actions and space facts.",
        "actions": [action for action in approved["actions"] if action["id"] in ids],
        "requirements": [row for row in approved["requirements"] if row["id"] in missing],
        "issues": issues,
    }


def apply_repair(approved, request, replacements, additions, *, source=None):
    editable = {row["id"] for row in request["actions"]}
    missing = {row["id"] for row in request["requirements"]}
    existing = {row["id"] for row in approved["actions"]}
    changed = {row["id"]: row for row in replacements}
    if len(changed) != len(replacements) or not changed.keys() <= editable & existing:
        raise ValueError("The repair may only replace failed action IDs once.")
    for row in additions:
        links = set(row["requirementIds"])
        if row["id"] in existing or not links or not links <= missing:
            raise ValueError("Repair additions must use a new ID and link only missing requirements.")
    actions = [changed.get(row["id"], row) for row in approved["actions"]] + additions
    return authored_direction({"actions": actions, "performance": approved["performance"]},
                              approved["requirements"], source=source)


def implementation(direction, motion, measurements=None):
    profiles = motion.get("previewProfiles", {})
    compiled_ids = {row["selection"]["id"] for row in motion["decisions"]}
    passed_ids = set((measurements or {}).get("verifiedActionIds", []))
    results = []
    for action in direction["actions"]:
        key = action["id"]
        profile = profiles[key] if key in profiles else preview_profile(action)
        expected = {req["blockingKind"] for req in direction["requirements"]
                    if req["id"] in action["requirementIds"] and req.get("blockingKind")}
        critical = profile["criticalBlocking"] or bool(expected)
        matches = not expected or expected == {profile["module"]} and profile["level"] == 2
        component_verified = matches and key in passed_ids and key in compiled_ids
        status = ("unimplemented" if not matches
                  else "implemented" if component_verified and action["action"] == profile["operation"]
                  else "partial" if key in compiled_ids else "unimplemented" if critical else "delegated")
        results.append({"actionId": key, "requirementIds": action["requirementIds"],
                        "status": status, "hasMotionModule": profile["module"] is not None, "preview": action["preview"],
                        **profile, "criticalBlocking": critical, "blockingVerified": component_verified,
                        "compiledLevel": profile["level"] if key in compiled_ids else 0})
    return results
