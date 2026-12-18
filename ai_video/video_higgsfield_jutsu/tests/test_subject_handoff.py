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
