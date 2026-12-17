from ai_video.video_higgsfield_jutsu.python_backend.scene.scene_execution_links import prepare_execution_links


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


def test_explicit_front_camera_keeps_stage_axis_and_turns_focused_actor():
    from ai_video.video_higgsfield_jutsu.python_backend.resources.scene_motion import sample_track
    from ai_video.video_higgsfield_jutsu.python_backend.resources.scene_runtime import _scene_view_angles
    from ai_video.video_higgsfield_jutsu.python_backend.scene.scene_direction import direction_candidate

    actors = [
        {'id': name, 'kind': 'human', 'position': [x, 0, 0], 'size': [1, 1, 1], 'yaw': 70}
        for name, x in [('a', -1), ('b', 1)]
    ]
    camera = {'framing': 'medium', 'movement': 'locked', 'azimuth': 0, 'end_azimuth': 0,
              'elevation': 8, 'focus': ['a']}
    plan = direction_candidate(
        {'subjects': actors, 'beats': [{'card': 0, 'actions': [], 'camera': camera}]},
        4, source_text='## Scene 1. Greeting\nA waves.\n\nAdditional requirements:\nCamera is directly in front.')
    setup = plan['scenes'][0]['camera']
    assert _scene_view_angles(setup, [{'yaw': 70}]) == [0]
    assert sample_track(plan, 'a', 1)['yaw'] == 0
    assert sample_track(plan, 'b', 1)['yaw'] == 70


def test_stage_front_preserves_authored_turn_towards_another_subject():
    from ai_video.video_higgsfield_jutsu.python_backend.resources.scene_motion import sample_track

    a = {'id': 'a', 'kind': 'human', 'position': [0, 0, 0], 'size': [1, 1, 1], 'yaw': -90,
         'initialState': {'facingTarget': 'b', 'facingPart': 'body'}}
    b = {'id': 'b', 'kind': 'human', 'position': [1, 0, 0], 'size': [1, 1, 1], 'yaw': 90}
    plan = {'subjects': [a, b], 'scenes': [{'start': 0, 'end': 5, 'camera': {
        'focus': ['a', 'b'], 'directionPolicy': {'stageFront': True}}}], 'tracks': []}
    assert sample_track(plan, 'a', 1)['yaw'] == -90
    assert sample_track(plan, 'b', 1)['yaw'] == 0
def test_object_bow_keeps_authored_angle_and_one_fixed_camera_envelope():
    from math import isclose, pi
    from ai_video.video_higgsfield_jutsu.python_backend.resources.scene_motion import (
        camera_lock_intervals, camera_quality, human_pose, sample_track,
    )
    from ai_video.video_higgsfield_jutsu.python_backend.scene.scene_execution_links import prepare_execution_links

    actor = {'id': 'woman', 'label': '여성 1', 'kind': 'human', 'position': [0, 1, 0], 'yaw': 360, 'size': [1, 1, 1]}
    prop = {'id': 'tree', 'label': '나무', 'kind': 'prop', 'position': [0, 0, 0], 'yaw': 0, 'size': [1, 1, 2]}
    camera = {'framing': 'full', 'movement': 'locked', 'azimuth': 0, 'end_azimuth': 0, 'elevation': 0,
              'transition': 'continuous', 'focus': ['woman']}
    plan = {'subjects': [actor, prop], 'tracks': [
        {'subject': 'woman', 'target': 'tree', 'action': 'bend', 'channel': 'posture',
         'start': 5, 'end': 10, 'position': [0, 1, 0], 'yaw': 360, 'sourceCard': 1},
    ], 'scenes': [{'start': 0, 'end': 5, 'sourceCard': 0, 'camera': camera},
                 {'start': 5, 'end': 10, 'sourceCard': 1, 'camera': {**camera, 'focus': ['woman', 'tree']}}]}
    source = ('## 씬 1. 준비\n여성이 서 있다.\n## 씬 2. 인사\n'
              '여성이 몸을 돌려 나무를 바라본다. 나무를 향해 90도로 허리를 굽혀 인사한다.\n'
              '카메라 고정, 여성과 나무를 함께 담는다.')
    result, _ = prepare_execution_links(plan, relations=[], request=source, duration=10, authored_direction=True)
    turn, bow = result['tracks']
    assert turn['action'] == 'turn' and bow['action'] == 'bow'
    assert turn['end'] <= bow['start']
    assert turn['target'] == bow['target'] == 'tree'
    sample = sample_track(result, 'woman', (bow['start'] + bow['end']) / 2)
    assert isclose(sample['yaw'] % 360, 180)
    assert isclose(human_pose(sample)['bow'], pi / 2)
    assert camera_lock_intervals(result, 1) == [0, 1]
    assert result['scenes'][0]['camera']['focus'] == ['woman', 'tree']
    frames = [{'frame': 1, 'shot': 0, 'lockGroup': 0, 'movement': 'locked',
               'position': [0, 3, 1], 'target': [0, 0, 1]},
              {'frame': 121, 'shot': 1, 'lockGroup': 0, 'movement': 'locked', 'transitioning': True,
               'position': [1, 3, 1], 'target': [0, 0, 1]}]
    assert camera_quality(frames, [])['status'] == 'mismatch'
