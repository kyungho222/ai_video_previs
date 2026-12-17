from ai_video.video_higgsfield_jutsu.python_backend.scene.object_union import bind_object_registry, build_object_registry
from ai_video.video_higgsfield_jutsu.python_backend.scene.scene_recovery import recover_scene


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
