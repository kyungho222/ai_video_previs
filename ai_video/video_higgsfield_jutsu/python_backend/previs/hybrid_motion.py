"""Bounded model-authored Blender motion for underspecified generic tracks."""
import ast
import hashlib
import json
import math

import httpx

from ..scene.scene_response_adapter import extract_scene_object

STAGE = "프리비즈 미구현 동작 Python 생성"
MAX_TRACKS = 8


def candidates(job, design):
    beats = (job.get("sceneDirection") or {}).get("beats", [])
    subjects = {row["id"]: row for row in design["subjects"]}
    result = []
    for index, track in enumerate(design["tracks"]):
        beat = track.get("sourceBeat")
        if len(result) == MAX_TRACKS:
            break
        if type(beat) is not int or not 0 <= beat < len(beats):
            continue
        subject = subjects.get(track["subject"], {})
        action = track["action"]
        if action == "gesture" and subject.get("kind") == "human" and not track.get("target"):
            channels = ["left", "right"]
            if track.get("hand") in channels:
                channels = [track["hand"]]
        elif action == "move" and not any(track.get(k) for k in ("motion", "motionPath", "target")):
            channels = ["path"]
        else:
            continue
        intent = beats[beat].get("intent")
        if intent and track["end"] > track["start"]:
            result.append(dict(index=index, subject=track["subject"], start=track["start"], end=track["end"],
                               channels=channels, intent=intent, action=action))
    return result


def vector_source(code):
    """Accept an actual Python return statement containing bounded arithmetic only."""
    if not isinstance(code, str) or len(code) > 512:
        raise ValueError("invalid motion code length")
    tree = ast.parse(code.strip())
    if len(tree.body) != 1 or not isinstance(tree.body[0], ast.Return):
        raise ValueError("expected one return statement")
    vec = tree.body[0].value
    if not isinstance(vec, (ast.Tuple, ast.List)) or len(vec.elts) != 3:
        raise ValueError("expected a 3D motion vector")
    for axis in vec.elts:
        nodes = list(ast.walk(axis))
        if len(nodes) > 35:
            raise ValueError("motion expression too complex")
        for node in nodes:
            if isinstance(node, ast.Constant):
                if type(node.value) not in (float, int) or not math.isfinite(node.value) or abs(node.value) > 12:
                    raise ValueError("invalid motion coefficient")
            elif isinstance(node, ast.Name):
                if node.id != "u":
                    raise ValueError("unknown motion variable")
            elif not isinstance(node, (ast.BinOp, ast.UnaryOp, ast.Add, ast.Sub, ast.Mult,
                                       ast.USub, ast.UAdd, ast.Load)):
                raise ValueError("unsupported motion operation")
    return ast.unparse(vec)


def compile_motion(rows, proposals):
    targets = {row["index"]: row for row in rows}
    branches = []
    seen = set()
    for item in proposals:
        index, channel = item["index"], item["channel"]
        if type(index) is not int or index not in targets or channel not in targets[index]["channels"]:
            raise ValueError("invalid motion target")
        if (index, channel) in seen:
            raise ValueError("duplicate motion target")
        seen.add((index, channel))
        row = targets[index]
        vec = vector_source(item["code"])
        start, end = row["start"], row["end"]
        branches.extend([
            f"    if subject_id == {row['subject']!r} and {start!r} < time < {end!r}:",
            f"        u = (time - {start!r}) / ({end!r} - {start!r})",
            "        weight = 4*u*(1-u)",
            f"        delta = [weight*max(-0.25,min(0.25,v)) for v in {vec}]",
        ])
        if channel == "path":
            branches.append("        state['position'] = [a+b for a,b in zip(state['position'],delta)]")
        else:
            side = "L" if channel == "left" else "R"
            branches.append(f"        state.setdefault('hybridHands', {{}})[{side!r}] = delta")
    if not branches:
        return ""
    return "\n".join(["def _hybrid_sample(plan, subject_id, time, *, gaze_observer=None):",
        "    state = sample_track(plan, subject_id, time, gaze_observer=gaze_observer)", *branches,
        "    return state", ""])


async def prepare_motion(request, job, design, emit):
    rows = candidates(job, design)
    if job.get('previsExecution') == 'spatial_v1':
        from .dynamic_motion import classify_execution_capability
        job['motionCapabilities'] = [
            {'id': event['eventId'], 'action': event['action'],
             'capability': classify_execution_capability(event.get('acceptableActions', ())),
             'represented': any(track['subject'] == event.get('subject')
                                and track.get('sourceCard') == event.get('sourceCard', event.get('card'))
                                and track['action'] in event.get('acceptableActions', ()) for track in design['tracks'])}
            for event in job.get('sourceRequiredEvents', ())
        ]
    job['hybridEligibility'] = {
        'eligibleTracks': [row['index'] for row in rows],
        'evaluatedTrackCount': len(design['tracks']),
        'policy': 'unresolved_free_gesture_or_move_with_source_beat',
    }
    if job.get("previsMode") != "gemma_json" or not request or (job.get("previsFallback") or {}).get("mode") == "minimal":
        job['hybridEligibility']['status'] = 'generation_disabled'
        return ""
    if not rows:
        job['hybridEligibility']['status'] = 'no_eligible_tracks'
        emit('log', '[previs-hybrid] 작업 전용 Python 생성 생략 · 지원 대상 트랙 0개')
        return ""
    job['hybridEligibility']['status'] = 'eligible'
    source = job.get("scenePrompt") or job.get("request") or ""
    for row in rows:
        row["evidence"] = [req["sourceQuote"] for req in (job.get("sceneDirection") or {}).get("requirements", [])
                           if req.get("kind") == "action" and row["subject"] in (req.get("subjects") or [])
                           and design["tracks"][row["index"]]["sourceBeat"] in (req.get("beats") or [])
                           and req.get("sourceQuote") and req["sourceQuote"] in source][:3]
    model = job.get("initialDesignRequestedModel") or job.get("chatModel")
    key = hashlib.sha256(json.dumps([model, source, rows], ensure_ascii=False, sort_keys=True).encode()).hexdigest()
    prior = job.get("hybridMotion", {})
    if prior.get("key") == key:
        emit('log', f"[previs-hybrid] 기존 결과 재사용 · 상태={prior.get('status')}")
        return compile_motion(rows, prior.get("proposals", []))
    report = {"key": key, "status": "requested", "model": model, "tracks": [r["index"] for r in rows]}
    job["hybridMotion"] = report
    emit("checkpoint", None)
    schema = {"type":"object","additionalProperties":False,"required":["motions"],"properties":{"motions":{
        "type":"array","maxItems":2*len(rows),"items":{"type":"object","additionalProperties":False,
        "required":["index","channel","code"],"properties":{"index":{"type":"integer"},
        "channel":{"type":"string","enum":["left","right","path"]},"code":{"type":"string"}}}}}}
    body = {"model":model, "max_output_tokens":1800, "instructions":
        "Write small Python motion implementations only for listed generic tracks whose source intent needs "
        "a specific movement. Omit already adequate tracks and unsupported requests. No invented actors or motion. "
        "Each code is one Python return x,y,z giving metre offsets from the resting hand (actor local +Y forward) "
        "or existing trajectory (world coordinates). Use only u (0..1), numeric literals, +, -, *, parentheses. "
        "The host blends offsets to zero at the boundaries and limits each axis to 0.25 m. No Markdown.",
        "input":json.dumps({"tracks":rows},ensure_ascii=False),
        "text":{"format":{"type":"json_schema","name":"previs_hybrid_motion","strict":True,"schema":schema}}}
    try:
        emit('log', f'[previs-hybrid] 작업 전용 Python 요청 · 트랙 {len(rows)}개 · 원문 근거 발췌'
             ' · 실측 결과·소유 관계 미첨부')
        response = await request("responses", body, stage_label=STAGE)
        proposals = extract_scene_object(response)["motions"]
        if not isinstance(proposals, list) or len(proposals) > 2*len(rows):
            raise ValueError("unexpected motion count")
        compiled = compile_motion(rows, proposals)
        report.update(status="compiled" if compiled else "not_needed", proposals=proposals, model=response.get("model") or model)
    except (ValueError, TypeError, KeyError, SyntaxError, RuntimeError, OSError, httpx.HTTPError) as error:
        compiled = ""
        report.update(status="skipped", reason=type(error).__name__)
    emit("log", f"[previs-hybrid] 동작 코드 {report['status']} · 후보 {len(rows)}개 · 컴파일된 제안 {len(report.get('proposals', [])) if compiled else 0}개 · 사유={report.get('reason', '-')}")
    emit("checkpoint", None)
    return compiled

