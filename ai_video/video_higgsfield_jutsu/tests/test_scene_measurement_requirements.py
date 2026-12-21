from ai_video.video_higgsfield_jutsu.python_backend.scene.scene_measurement_requirements import audit_measurement_requirements
import pytest


def test_initial_hold_checks_frame_zero_without_requiring_a_new_pickup():
    source = 'The actor is already holding the case.'
    plan = {'subjects': [{'id': 'actor', 'kind': 'human'}, {'id': 'case', 'kind': 'prop'}],
            'scenes': [{'start': 0, 'end': 1, 'sourceBeat': 0}],
            'initialOwnership': [{'owner': 'actor', 'prop': 'case', 'evidence': source}]}
    direction = {'requirements': [{'kind': 'measurement', 'value': 'acquire', 'beats': [0],
                                  'subjects': ['actor', 'case'], 'sourceQuote': source}]}
    for frames, expected in [
        ([{'time': 0, 'subjects': [{'id': 'case', 'ownership': ['actor']}]}], 'matched'),
        ([{'time': 0, 'subjects': [{'id': 'case', 'ownership': []}]}], 'mismatch'),
        ([{'time': .5, 'subjects': [{'id': 'case', 'ownership': ['actor']}]}], 'unverified'),
    ]:
        result, = audit_measurement_requirements(plan, frames, direction, source)
        assert result['predicate'] == 'initial_hold'
        assert result['status'] == expected


def test_runtime_repair_cannot_remove_an_unrelated_card_or_action():
    from ai_video.video_higgsfield_jutsu.python_backend.previs.execution import verify_runtime_repair_coverage

    root = {'sourceCard': 0, 'subject': 'a', 'action': 'walk', 'target': 'shelf'}
    grip = {'sourceCard': 0, 'subject': 'a', 'action': 'hold', 'target': 'item'}
    later = {'sourceCard': 1, 'subject': 'a', 'action': 'read_book', 'target': 'item'}
    before = {'tracks': [root, grip, later]}
    with pytest.raises(ValueError, match='removed_source_cards'):
        verify_runtime_repair_coverage(before, {'tracks': [root, grip]}, [])
    with pytest.raises(ValueError, match='removed_existing_action'):
        verify_runtime_repair_coverage(before, {'tracks': [root, later]}, [])
    other_grip = {**grip, 'target': 'replacement'}
    verify_runtime_repair_coverage(before, {'tracks': [root, other_grip, later]}, [grip])


def test_measured_grip_and_continuity_require_cut_samples():
    plan = {'subjects': [{'id': 'actor', 'kind': 'human'}, {'id': 'item', 'kind': 'prop'}],
            'scenes': [{'start': i, 'end': i+1, 'sourceBeat': i} for i in range(2)]}
    source = 'Pick up the case and keep holding it.'
    direction = {'requirements': [
        {'kind': 'measurement', 'value': goal, 'subjects': ['actor', 'item'],
         'beats': beats, 'sourceQuote': source}
        for goal, beats in [('acquire', [0]), ('retain', [0, 1]), ('open', [1])]]}

    def frames(dropped=False):
        for i in (0, 12, 23, 24, 36, 47):
            yield {'time': i/24, 'subjects': [{'id': 'item', 'ownership':
                   [] if i == 0 or dropped and i == 24 else ['actor']}]}
    assert [r['status'] for r in audit_measurement_requirements(plan, frames(), direction, source)] == [
        'matched', 'matched', 'unverified']
    assert [r['status'] for r in audit_measurement_requirements(plan, frames(True), direction, source)] == [
        'matched', 'mismatch', 'unverified']


def test_geometry_checks_use_observations_instead_of_track_targets():
    ids = ['person', 'prop']
    plan = {'subjects': [dict(id=i, kind=k) for i, k in zip(ids, ('human', 'prop'))],
            'scenes': [{'start': 0, 'end': 1, 'sourceBeat': 0, 'sourceCard': 0}],
            'tracks': [{'action': 'read_book', 'target': 'prop'}]}
    source = 'Open and cradle it while looking toward it.'
    direction = {'requirements': [dict(kind='measurement', value=goal, subjects=ids, beats=[0], sourceQuote=source)
                                  for goal in ('gaze', 'open', 'hold_to_chest')]}
    actor = {'id': 'person', 'gazeMeasurement': {'target': 'prop', 'errorDegrees': 38},
             'joints': {'Torso': [0, 0, 1], 'Head': [0, 0, 1.5], 'Pelvis': [0, 0, .5]}}
    item = {'id': 'prop', 'openingAngle': 0, 'ownership': ['person'],
            'meshBounds': {'min': [.05, 0, .95], 'max': [.2, .2, 1.2]}}
    rows = [{'time': i/24, 'subjects': [actor, {**item, 'openingAngle': angle}]}
            for i, angle in ((0, 0), (12, 30), (23, 75))]
    assert [r['status'] for r in audit_measurement_requirements(plan, rows, direction, source)] == [
        'mismatch', 'matched', 'matched']

def test_fallback_extraction_uses_source_and_maps_cards_to_prepared_beats():
    import asyncio
    import json

    from ai_video.video_higgsfield_jutsu.python_backend.scene.scene_measurement_requirements import (
        extract_measurement_requirements,
    )

    source = '## Scene 1\nPick up the case.'
    job = {'sceneDirection': {'requirements': []}, 'chatModel': 'gemma'}
    objects = [{'id': 'actor', 'label': 'person', 'kind': 'human'},
               {'id': 'item', 'label': 'case', 'kind': 'prop'}]
    plan = {'subjects': objects, 'scenes': [{'sourceCard': 0, 'sourceBeat': 2}]}
    calls = []

    async def request(path, body, *, stage_label):
        calls.append(stage_label)
        assert json.loads(body['input'])['objects'] == objects
        return {'output_text': json.dumps({'conditions': [{
            'predicate': 'acquire', 'actor': 'actor', 'target': 'item',
            'sourceQuote': 'Pick up the case.', 'sourceCards': [0],
        }]})}

    async def run():
        first = await extract_measurement_requirements(request, job, plan, source, lambda *_: None)
        assert first['requirements'][0]['beats'] == [2]
        plan['scenes'][0]['sourceBeat'] = 4
        second = await extract_measurement_requirements(request, job, plan, source, lambda *_: None)
        assert second['requirements'][0]['beats'] == [4]

    asyncio.run(run())
    assert calls == ['previs_measurement_extraction']

def test_retention_in_next_card_checks_the_pre_cut_grip():
    source = 'Take the item and keep it in the next shot.'
    ids = ['a', 'b']
    plan = {'subjects': [dict(id=i, kind=k) for i, k in zip(ids, ('human', 'prop'))],
            'scenes': [{'start': i, 'end': i+1, 'sourceBeat': i} for i in (0, 1)]}
    direction = {'requirements': [dict(kind='measurement', value=k, subjects=ids, beats=[i], sourceQuote=source)
                                  for i, k in enumerate(('acquire', 'retain'))]}
    frames = [{'time': i/24, 'subjects': [{'id': 'b', 'ownership': ['a'] if i in (12, 24, 36, 47) else []}]}
              for i in (0, 12, 23, 24, 36, 47)]
    result = list(audit_measurement_requirements(plan, frames, direction, source))
    assert result[1]['status'] == 'mismatch' and result[1]['heldBeforeCut'] is False


def test_blocked_approach_ends_at_pickup_reach_without_replacing_the_container():
    import math
    from copy import deepcopy

    from ai_video.video_higgsfield_jutsu.python_backend.scene.scene_execution_links import enforce_motion_clearance

    def obj(ident, label, kind, position, size):
        return dict(id=ident, label=label, kind=kind, shape='box', position=position, size=size, yaw=0)

    def action(name, target, start, end, position, **extra):
        return dict(subject='a', action=name, target=target, start=start, end=end, position=position,
                    yaw=0, sourceBeat=0, sourceCard=0, **extra)

    plan = {'subjects': [obj('a', 'actor', 'human', [0, 1, 0], [1,1,1]),
                         obj('s', 'shelf', 'prop', [-1.5, 0, 0], [.85,.35,1.75]),
                         obj('p', 'spool', 'prop', [-1.5, 1, 0], [.18,.20,.12]),
                         obj('d', 'table', 'prop', [0, 0, 0], [1.3,.75,.8])],
            'scenes': [{'start': 0., 'end': 4., 'camera': {'focus': ['a']}}],
            'tracks': [action('walk', 's', 0., 2., [-1.,.34,0.], channel='movement',
                              motion={'reference': 'target', 'mode': 'slow', 'distance': 1.5,
                                      'evidence': 'Find the spool on the shelf'}),
                       action('reach', 'p', 1., 2.6, [0,1,0], channel='gesture'),
                       action('idle', 's', 2., 4., [-1.,.34,0.], channel='movement'),
                       action('hold', 'p', 2.6, 4., [0,1,0], channel='gesture')]}
    source = '## Scene 1\nFind the spool on the shelf and take the spool from the shelf.'
    original = deepcopy(plan)
    new, report = enforce_motion_clearance(plan, source)
    route, _, idle, hold = new['tracks']
    assert plan == original
    assert not report['issues']
    assert route['target'] == 's' and hold['target'] == 'p'
    assert route['position'] == idle['position'] and route['position'] != plan['subjects'][0]['position']
    assert hold['pickupSupport'] == 's'
    assert math.dist(route['position'][:2], new['subjects'][2]['position'][:2]) < .56
    assert new['subjects'][2]['position'][2] > .75
    plan['tracks'][0]['motion']['evidence'] = 'Approach exactly 1.5 m.'
    _, explicit = enforce_motion_clearance(plan, source + '\nApproach exactly 1.5 m.')
    assert not any(r['reason'] == 'pickup_approach_resolved' for r in explicit['changes'])



def test_repair_cannot_drop_the_required_grasp_or_its_approach():
    from ai_video.video_higgsfield_jutsu.python_backend.scene.scene_measurement_requirements import preserves_pickup_actions

    original = {'tracks': [
        {'subject': 'actor', 'target': 'container', 'action': 'walk', 'sourceBeat': 1, 'sourceCard': 1},
        {'subject': 'actor', 'target': 'item', 'action': 'hold', 'sourceBeat': 1, 'sourceCard': 1},
    ]}
    goals = {'requirements': [{'value': 'acquire', 'subjects': ['actor', 'item'], 'beats': [1]}]}
    assert not preserves_pickup_actions(original, {'tracks': original['tracks'][:1]}, goals)
    assert not preserves_pickup_actions(original, {'tracks': original['tracks'][1:]}, goals)
    assert preserves_pickup_actions(original, {'tracks': [{**row, 'sourceBeat': 3} for row in original['tracks']]}, goals)


def test_gemma_first_design_request_binds_continuous_prop_gaze_and_camera():
    import asyncio
    import json

    from ai_video.video_higgsfield_jutsu.python_backend.previs.planning import plan_scene

    source = (
        '## 씬 1. 준비\n주인공이 창밖을 바라보며 웃는다. 가방에서 나침반을 꺼낸다.\n'
        '카메라: 정면 고정.\n'
        '## 씬 2. 이동\n주인공이 나침반을 품에 안는다.\n카메라: 나침반 클로즈업.\n'
    )
    captured = []
    async def capture(path, body, **kwargs):
        captured.append(body)
        return {"status": "incomplete", "incomplete_details": {"reason": "max_output_tokens"}}

    job = {"chatModel": "gemma4-26b-a4b-it", "request": source, "duration": 10, "aspect": "16:9"}
    with pytest.raises(RuntimeError):
        asyncio.run(plan_scene(capture, job, [], lambda *_: None))
    assert len(captured) == 1
    body = captured[0]
    assert body["instructions"].startswith("Plan the full sequence")
    payload = json.loads(body["input"][0]["content"])
    assert payload["request"] == source
    design = payload["initialDesignEvidence"]["sceneCues"]
    assert [row["card"] for row in design] == [0, 1]
    by_kind = [{cue["kind"]: cue for cue in row["cues"]} for row in design]
    assert by_kind[0]["same_item_across_cards"]["object"] == by_kind[1]["same_item_across_cards"]["object"]
    assert by_kind[0]["gaze"]["target"] == "requested_window"
    assert by_kind[0]["camera"]["sourceQuote"] == "정면 고정."
    assert by_kind[1]["camera"]["sourceQuote"] == "나침반 클로즈업."


def test_required_events_distinguish_missing_design_from_missing_compilation():
    from ai_video.video_higgsfield_jutsu.python_backend.scene.object_union import build_object_registry
    from ai_video.video_higgsfield_jutsu.python_backend.scene.scene_execution_audit import (
        required_event_coverage, source_required_events,
    )

    source = (
        '## 씬 1. 작동\n남성이 리모컨을 조작한다.\n'
        '## 씬 2. 정지\n남성은 리모컨을 누르지 않는다.'
    )
    registry = build_object_registry(source)['objects']
    events = source_required_events(source, registry)
    assert len(events) == 1
    event = events[0]
    assert (event['sourceCard'], event['subject'], event['target']) == (0, 'requested_male_1', 'requested_remote')
    wrong = {'subject': event['subject'], 'target': 'other_prop', 'action': 'reach'}
    action = {**wrong, 'target': event['target']}
    direction = {'beats': [{'card': 0, 'actions': [wrong]}, {'card': 1, 'actions': [action]}]}
    assert required_event_coverage(events, direction, {})[0]['design'] == 'missing'
    direction['beats'][0]['actions'].append(action)
    assert required_event_coverage(events, direction, {})[0]['execution'] == 'missing'
    tracks = {'tracks': [{**action, 'sourceCard': 0, 'start': 2.0, 'end': 3.0}]}
    result, = required_event_coverage(events, direction, tracks)
    assert (result['design'], result['execution'], result['interval']) == ('represented', 'represented', [2, 3])
    tracks['scenes'] = [{'end': 2, 'sourceCard': 0, 'continuity': {'heldAfter': [
        {'owner': event['subject'], 'prop': event['target'], 'sourceQuote': event['sourceQuote']},
    ]}}]
    result, = required_event_coverage(events, direction, tracks, source=source)
    assert result['executionPossession'] == 'missing'
    tracks['initialOwnership'] = [{'owner': event['subject'], 'prop': event['target']}]
    result, = required_event_coverage(events, direction, tracks, source=source)
    assert result['executionPossession'] == 'represented'
