from ai_video.video_higgsfield_jutsu.python_backend.scene.object_union import build_object_registry


def test_unregistered_subject_handoff_keeps_independent_action_and_removes_proxy_references():
    from ai_video.video_higgsfield_jutsu.python_backend.previs.planning import _registered_direction
    from ai_video.video_higgsfield_jutsu.python_backend.video.prompts import _wan_visual_completion

    source = 'A man looks up.'
    registry = build_object_registry(source)
    actor = registry['objects'][0]['id']
    raw = {'subjects': [{'id': actor, 'label': 'man', 'kind': 'human'},
                        {'id': 'candidate_1', 'label': 'robot visitor', 'kind': 'human'}],
           'beats': [{'actions': [{'subject': actor, 'action': 'idle'},
                                  {'subject': actor, 'target': 'candidate_1', 'action': 'reach'}],
                      'camera': {'focus': [actor, 'candidate_1']}}]}
    job = {'objectRegistry': registry, 'regenerateIncomplete': True}
    result = _registered_direction(raw, job, source, warning_only=True)
    assert [s['id'] for s in result['subjects']] == [actor]
    assert [a['action'] for a in result['beats'][0]['actions']] == ['idle']
    assert result['beats'][0]['camera']['focus'] == [actor]
    issue = job['pythonValidationWarnings'][0]['issues'][0]
    assert issue['reason'] == 'subject_delegated' and issue['label'] == 'robot visitor'
    assert issue['relatedActions'][0]['action'] == 'reach'
    assert len(raw['subjects']) == 2
    tasks = _wan_visual_completion({'unresolvedCore': [{'kind': 'unresolved_execution_input',
        'reason': issue['reason'], 'detail': issue['label']}]})
    assert 'robot visitor' in tasks[0]['instruction']



def test_confirmed_named_cast_keeps_ids_through_reordered_beats():
    from ai_video.video_higgsfield_jutsu.python_backend.scene.object_union import (
        bind_object_registry, normalize_previs_cast,
    )

    declared = [
        {'id': 'lead', 'name': '지수', 'role': '여성', 'assetId': 'asset-one'},
        {'id': 'guest', 'name': '재현', 'role': '남성', 'assetId': 'asset-two'},
        {'id': 'host', 'name': '소라', 'role': '여성'},
    ]
    cast = normalize_previs_cast(declared)
    first, second, absent = cast
    reordered = normalize_previs_cast(declared[::-1])
    assert [row['id'] for row in reordered] == [absent['id'], second['id'], first['id']]
    for source in ('지수와 재현이 걸어간다. 두 사람은 멈춘다.', '재현과 지수가 다시 돌아온다.'):
        registry = build_object_registry(source, confirmed_cast=cast)
        assert [(r['id'], r['assetIds']) for r in registry['objects']] == [
            (first['id'], ['asset-one']), (second['id'], ['asset-two']),
        ]
        raw = {'subjects': [
            {'id': first['id'], 'label': '재현 (Jaehyun)', 'kind': 'human'},
            {'id': second['id'], 'label': '지수 (Jisu)', 'kind': 'human'},
        ], 'beats': [{'actions': [{'subject': first['id'], 'action': 'look_forward', 'target': second['id']}],
                      'camera': {'focus': [first['id']]}}]}
        bound, report = bind_object_registry(raw, registry, source)
        assert report['status'] == 'validated'
        assert [s['id'] for s in bound['subjects']] == [second['id'], first['id']]
        assert bound['beats'][0]['actions'][0]['target'] == first['id']
        assert bound['beats'][0]['camera']['focus'] == [second['id']]
        assert absent['id'] not in bound['beats'][0]['camera']['focus']


def test_confirmed_performer_proxy_and_missing_prop_continuity_are_handled_independently():
    from ai_video.video_higgsfield_jutsu.python_backend.previs.planning import _registered_direction
    from ai_video.video_higgsfield_jutsu.python_backend.scene.object_union import normalize_previs_cast

    cast = normalize_previs_cast([{'name': '안내 로봇'}, {'name': '지수', 'role': '여성'}])
    source = '안내 로봇이 지수에게 다가간다.'
    actor, guest = cast
    job = {'objectRegistry': build_object_registry(source, confirmed_cast=cast)}
    raw = {'subjects': [
        {'id': 'candidate_1', 'label': '안내 로봇 (Guide Robot)', 'kind': 'prop'},
        {'id': 'candidate_2', 'label': '지수 (Jisu)', 'kind': 'human'},
        {'id': 'candidate_3', 'label': 'unrequested box', 'kind': 'prop'},
    ], 'beats': [{
        'actions': [{'subject': 'candidate_1', 'target': 'candidate_2', 'action': 'walk'}],
        'continuity': {'endStates': [{'subject': 'candidate_2', 'target': 'candidate_3'},
                                     {'subject': 'candidate_1', 'target': 'candidate_2'}],
                       'heldAfter': [{'owner': 'candidate_2', 'prop': 'candidate_3'}]},
    }]}
    result = _registered_direction(raw, job, source, warning_only=True)
    assert [(r['id'], r['kind']) for r in result['subjects']] == [
        (actor['id'], 'human'), (guest['id'], 'human'),
    ]
    beat = result['beats'][0]
    assert beat['actions'] == [{'subject': actor['id'], 'target': guest['id'], 'action': 'walk'}]
    assert beat['continuity']['endStates'] == [{'subject': actor['id'], 'target': guest['id']}]
    assert beat['continuity']['heldAfter'] == []
    assert job['pythonValidationWarnings'][0]['issues'][0]['objectId'] == 'candidate_3'
