from ai_video.video_higgsfield_jutsu.python_backend.scene.object_union import bind_object_registry, build_object_registry
from ai_video.video_higgsfield_jutsu.python_backend.scene.scene_recovery import fallback_previs_scene, recover_scene


def test_throw_and_invalid_release_do_not_discard_the_scene():
    source = ('해질녘 노을 아래, PLAYER 1이 공을 던진다. '
              'PLAYER 2가 공을 옆에 내려놓고 두 사람이 대화한다.')
    registry = build_object_registry(source)
    assert [(row['id'], row['label']) for row in registry['objects']] == [
        ('requested_person_1', 'PLAYER 1'), ('requested_person_2', 'PLAYER 2'), ('requested_ball', '공'),
    ]
    assert any(row['id'] == 'requested_oar' for row in build_object_registry('노를 젓는다')['objects'])
    original = {'subjects': [
        {'id': ident, 'label': label, 'kind': kind, 'position': pos, 'size': [1, 1, 1], 'yaw': 0}
        for ident, label, kind, pos in [('requested_person_1', 'PLAYER 1', 'human', [0, 0, 0]),
                                       ('candidate_1', 'PLAYER 2', 'human', [2, 0, 0]),
                                       ('requested_ball', '공', 'prop', [1, 0, 0])]
    ], 'beats': [
        {'card': 0, 'intent': 'PLAYER 1이 공을 던진다.', 'actions': [
            {'subject': 'requested_person_1', 'action': 'throw_arm', 'target': 'requested_ball',
             'motion': {'reference': 'absolute', 'distance': 0, 'mode': 'ballistic', 'evidence': '공을 던진다'}},
        ]},
        {'card': 1, 'intent': 'PLAYER 2가 공을 내려놓고 대화한다.', 'actions': [
            {'subject': 'candidate_1', 'action': 'hold', 'target': 'requested_ball',
             'ownership': 'release', 'releaseTarget': 'candidate_1'},
            {'subject': 'candidate_1', 'action': 'speak', 'target': 'requested_person_1'},
        ]},
    ]}
    raw, report = bind_object_registry(original, registry, source, warning_only=True)
    assert not report['issues']
    recovered = recover_scene(raw, source=source, duration=10, skip_overlapping_actions=True)
    tracks = recovered['execution']['tracks']
    assert any(row['action'] == 'throw_arm' and not row.get('motion') for row in tracks)
    assert any(row['action'] == 'speak' and row['subject'] == 'requested_person_2' for row in tracks)
    assert all(row.get('ownership') != 'release' for row in tracks)
    deferred = {row['reason']: row['originalAction'] for row in recovered['changes'] if row.get('status') == 'deferred'}
    assert deferred['unverified_throw_trajectory']['motion']['mode'] == 'ballistic'
    assert deferred['unverified_track_reference']['releaseTarget'] == 'requested_person_2'


def test_failed_ownership_repair_preserves_valid_actions_and_each_camera():
    from ai_video.video_higgsfield_jutsu.python_backend.previs.rendering import completion_outcome

    source = 'A holds a ball, then looks at a book. In the last scene A smiles.'
    subjects = [{'id': ident, 'label': label, 'kind': kind, 'position': pos, 'size': [1, 1, 1], 'yaw': 0}
                for ident, label, kind, pos in [('actor', 'A', 'human', [0, 0, 0]),
                                               ('ball', 'ball', 'prop', [1, 0, 0]),
                                               ('book', 'book', 'prop', [2, 0, 0])]]
    beats = [
        ('A holds a ball.', 'close', [{'subject': 'actor', 'action': 'hold', 'target': 'ball', 'hand': 'right'}]),
        ('A looks at the book.', 'medium', [
            {'subject': 'actor', 'action': 'hold', 'target': 'book', 'hand': 'right'},
            {'subject': 'actor', 'action': 'look_forward', 'target': 'book'},
        ]),
        ('A smiles.', 'close', [{'subject': 'actor', 'action': 'smile'}]),
    ]
    raw = {'subjects': subjects, 'beats': [
        {'card': i, 'intent': intent, 'seconds': 5, 'actions': actions,
         'camera': {'framing': framing, 'movement': 'locked', 'focus': ['actor'], 'transition': 'cut'}}
        for i, (intent, framing, actions) in enumerate(beats)
    ]}
    job = {'scenePrompt': source, 'duration': 15, 'rawSceneDirection': raw}
    execution = fallback_previs_scene(job)

    assert job['previsFallback']['mode'] == 'recovered'
    assert job['previsFallback']['aiCalls'] == 0
    assert [s['camera']['framing'] for s in execution['scenes']] == ['close', 'medium', 'close']
    assert [(t['action'], t.get('target')) for t in execution['tracks']] == [
        ('hold', 'ball'), ('look_forward', 'book'), ('smile', None),
    ]
    warning, = job['pythonValidationWarnings'][0]['issues']
    assert warning['reason'] == 'occupied_hand_action_deferred'
    assert warning['originalAction']['target'] == 'book'
    assert warning['sourceCards'] == [1]
    assert completion_outcome(job)['completionStatus'] == 'incomplete'



def test_object_link_error_restarts_the_design_and_never_renders_rejected_candidate(monkeypatch):
    import asyncio

    from ai_video.video_higgsfield_jutsu.python_backend.previs import planning, workflow
    from ai_video.video_higgsfield_jutsu.python_backend.scene.scene_contract import SceneValidationError

    job = {'id': 'job', 'request': 'original', 'regenerateIncomplete': True, 'validationWarningsOnly': True}
    calls = []
    issue = {'path': 'tracks[0].interactionTarget', 'message': 'requires a distinct destination prop'}

    async def plan(request, current, history, emit):
        attempt = current['previsRegeneration']['attempt']
        assert current['request'] == 'original'
        assert 'sceneDesign' not in current
        calls.append(('design', attempt))
        current['sceneDesign'] = {'attempt': attempt}
        return current['sceneDesign']

    async def run(client, current, design, history, emit, **kwargs):
        attempt = design['attempt']
        if attempt == 1:
            raise SceneValidationError([issue])
        calls.append(('render', attempt))
        return {'completionStatus': 'complete'}

    monkeypatch.setattr(workflow, 'plan_scene', plan)
    monkeypatch.setattr(workflow, 'run_scene', run)
    result = asyncio.run(workflow.build_scene(None, None, job, [], lambda *_: None))
    assert result['completionStatus'] == 'complete'
    assert calls == [('design', 1), ('design', 2), ('render', 2)]
    assert job['previsRegeneration']['rejectedAttempts'][0]['issues'] == [issue]

    registry = build_object_registry('A man sits.')
    candidate = {'subjects': [
        {'id': 'candidate_1', 'label': 'unmentioned guest', 'kind': 'human'},
    ]}
    import pytest
    with pytest.raises(planning.SceneObjectLinkError):
        planning._registered_direction(candidate, {**job, 'objectRegistry': registry},
                                       'A man sits.', stage='raw_registry', warning_only=True)
    planning.reject_invalid_object_links(job, [
        {'path': 'beats[0].actions[0].subject', 'objectId': 'camera'},
        {'path': 'camera.framing'},
    ], 'raw_registry')


def test_repeated_object_link_failure_stops_without_minimal_render(monkeypatch):
    import asyncio
    import pytest

    from ai_video.video_higgsfield_jutsu.python_backend.previs import workflow

    job = {'id': 'job', 'regenerateIncomplete': True, 'validationWarningsOnly': True}

    async def plan(request, current, history, emit):
        workflow.reject_invalid_object_links(current, [
            {'path': 'initialOwnership[0].prop', 'message': 'invalid owner or prop'}
        ], 'raw_registry')

    async def run(*args, **kwargs):
        pytest.fail('Rejected candidate entered execution')

    monkeypatch.setattr(workflow, 'plan_scene', plan)
    monkeypatch.setattr(workflow, 'run_scene', run)
    with pytest.raises(RuntimeError, match='initialOwnership'):
        asyncio.run(workflow.build_scene(None, None, job, [], lambda *_: None))
    assert job['previsRegeneration']['attempt'] == 2
    assert len(job['previsRegeneration']['rejectedAttempts']) == 2
    assert 'previsFallback' not in job
