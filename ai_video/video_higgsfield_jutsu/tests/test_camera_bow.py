from ai_video.video_higgsfield_jutsu.python_backend.scene_execution_links import prepare_execution_links


def test_camera_bow_turns_the_body_before_bending():
    actor = {"id": "woman", "label": "여성 1", "kind": "human", "position": [0, 1, 0],
             "yaw": 180, "size": [1, 1, 1],
             "initialState": {"posture": "standing", "facingTarget": "mirror", "facingPart": "body"}}
    mirror = {"id": "mirror", "label": "거울", "kind": "prop", "position": [0, 0, 1], "size": [1, .1, 2]}
    track = {"subject": "woman", "start": 5., "end": 10., "position": actor["position"], "yaw": 180,
             "sourceCard": 1, "sourceBeat": 1}
    plan = {"subjects": [actor, mirror], "scenes": [
        {"start": 0, "end": 5, "sourceCard": 0, "camera": {"focus": ["woman"]}},
        {"start": 5, "end": 10, "sourceCard": 1, "camera": {"focus": ["woman"]}}],
        "tracks": [{**track, "action": "bow", "target": None, "channel": "gesture"},
                   {**track, "action": "turn", "target": "camera", "bodyPart": "head", "channel": "gaze"}]}
    prefix = "## 씬 1. 준비\n여성이 거울을 본다.\n\n## 씬 2. 인사\n"
    for line in ("여성이 카메라를 응시한다. 그리고 정중하게 고개를 숙인다.",
                 "여성이 카메라를 향해 고개를 숙인다."):
        result, report = prepare_execution_links(plan, relations=[], request=prefix + line, duration=10)
        turn = next(t for t in result["tracks"] if t.get("faceCamera"))
        bow = next(t for t in result["tracks"] if t["action"] == "bow")
        assert turn["start"] == 5 and turn["end"] == bow["end"] == 10
        assert bow["start"] == turn["start"] + 5 * turn["faceCameraTurnFraction"]
        assert report["changes"][-1]["reason"] == "camera_bow_body_alignment"
    result, _ = prepare_execution_links(plan, relations=[], request=prefix + "여성이 거울 앞에서 고개를 숙인다.", duration=10)
    assert not any(t.get("faceCamera") for t in result["tracks"])
