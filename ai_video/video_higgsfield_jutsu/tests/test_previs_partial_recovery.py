import pytest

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



def test_object_link_warnings_continue_without_regeneration(monkeypatch):
    import asyncio
    from ai_video.video_higgsfield_jutsu.python_backend.previs import workflow

    issue = {'path': 'initialOwnership[0].prop', 'message': 'invalid owner or prop'}
    job = {'regenerateIncomplete': True, 'validationWarningsOnly': True}
    calls = []

    async def plan(request, current, history, emit):
        calls.append('plan')
        workflow.reject_invalid_object_links(current, [issue], 'raw_registry')
        return {'tracks': []}

    async def execute(client, current, design, history, emit, **kwargs):
        calls.append('render')
        return {'completionStatus': 'incomplete', 'media': [{'mediaType': 'video/mp4'}]}

    monkeypatch.setattr(workflow, 'plan_scene', plan)
    monkeypatch.setattr(workflow, 'run_scene', execute)
    result = asyncio.run(workflow.build_scene(None, None, job, [], lambda *_: None))
    assert result['media'] and calls == ['plan', 'render']
    assert job['pythonValidationWarnings'][0]['issues'] == [issue]
    assert 'previsRegeneration' not in job


@pytest.mark.parametrize('cast_description', [
    '성인남성 5인', '성인 남성 5명', '남성 다섯 명', '다섯 명의 성인남성',
    '5명의 성인 남성', '다섯 남성',
])
def test_registry_keeps_all_five_requested_adults(cast_description):
    source = (
        f'개요: {cast_description}이 거실에서 시간을 보낸다.\n'
        '남성 1, 남성 2, 남성 3, 남성 4가 테이블 앞에 앉아 있다.'
    )

    rows = build_object_registry(source)['objects']
    assert [row['id'] for row in rows if row['kind'] == 'human' and row['required']] == [
        f'requested_male_{number}' for number in range(1, 6)
    ]
    assert any(row['id'] == 'requested_table' for row in rows)


def test_registry_distinguishes_a_numbered_role_from_a_group_count():
    rows = build_object_registry('남성 5가 테이블을 정리하고, 여성 2명이 다가온다.')['objects']

    assert [row['id'] for row in rows if row['kind'] == 'human'] == [
        'requested_male_5', 'requested_female_1', 'requested_female_2',
    ]



@pytest.mark.parametrize(('quote', 'total', 'should_register'), [
    ('동호회 선후배 5명이 테이블에 둘러앉는다.', 5, True),
    ('세입자와 관리인을 합쳐 다섯 명이 들어온다.', 5, True),
    ('Five participants are seated.', 5, True),
    ('동호회 선후배 5명이 테이블에 둘러앉는다.', 6, False),
    ('동호회 선후배 5명이 테이블에 둘러앉는다.', 4, False),
    ('동호회 선후배 5명은 제외한다.', 5, False),
    ('실제 원문에 없는 사람 5명', 5, False),
])
def test_scene_design_registers_counted_group_from_source_evidence(quote, total, should_register):
    source = quote if '원문에 없는' not in quote else '비어 있는 테이블이 보인다.'
    registry = build_object_registry(source)
    subjects = [
        {'id': f'candidate_{index}', 'kind': 'human', 'label': f'참석 배역 {index}'}
        for index in range(1, total + 1)
    ]
    subjects.extend({'id': row['id'], 'kind': row['kind'], 'label': row['label']}
                    for row in registry['objects'])
    draft = {'subjects': subjects, 'requirements': [{
        'kind': 'setting', 'value': 'cast_group', 'sourceQuote': quote,
        'subjects': [f'candidate_{index}' for index in range(1, total + 1)],
    }]}

    _, report = bind_object_registry(draft, registry, source, warning_only=True)

    assert bool(report['issues']) is not should_register
    assert all((row['evidenceKind'] == 'explicit_cast_group') is should_register
               for row in report['candidates'])


def test_scene_design_counts_already_registered_members_in_same_group():
    source = '동호회 선후배 5명이 모인다. 남성 1과 남성 2, 남성 3, 남성 4가 테이블을 정리한다.'
    registry = build_object_registry(source)
    subjects = [{'id': row['id'], 'kind': row['kind'], 'label': row['label']}
                for row in registry['objects']]
    subjects.append({'id': 'candidate_1', 'kind': 'human', 'label': '남성 5'})
    draft = {'subjects': subjects, 'requirements': [{
        'kind': 'setting', 'value': 'cast_group', 'sourceQuote': '동호회 선후배 5명이 모인다.',
        'subjects': [f'requested_male_{index}' for index in range(1, 5)] + ['candidate_1'],
    }]}

    _, report = bind_object_registry(draft, registry, source, warning_only=True)
    assert not report['issues']
    assert report['candidates'][0]['evidenceKind'] == 'explicit_cast_group'



def test_simple_toast_raises_the_cup_hand_without_an_extra_gesture():
    from ai_video.video_higgsfield_jutsu.python_backend.scene.scene_intent import prepare_authored_direction

    subjects = [
        {'id': 'actor', 'kind': 'human', 'label': 'Host'},
        {'id': 'cup', 'kind': 'prop', 'label': 'Cup'},
        {'id': 'partner_cup', 'kind': 'prop', 'label': 'Other cup'},
    ]
    toast = {'subject': 'actor', 'action': 'toast', 'hand': 'right',
             'target': 'cup', 'interactionTarget': 'partner_cup', 'ownership': 'keep'}
    gesture = {'subject': 'actor', 'action': 'gesture'}
    ownership = [{'owner': 'actor', 'prop': 'cup', 'hand': 'right'}]
    direction = {'subjects': subjects, 'initialOwnership': ownership, 'beats': [
        {'card': 0, 'intent': 'Toast', 'actions': [toast, gesture]},
    ]}

    result, changes = prepare_authored_direction(direction, 'Scene 1. The host raises the cup for a toast.')
    action, = result['beats'][0]['actions']
    assert action['action'] == 'raise_hand'
    assert (action['target'], action['hand'], action['ownership']) == ('cup', 'right', 'keep')
    assert action['interactionTarget'] is None
    assert result['initialOwnership'] == ownership
    assert {row['reason'] for row in changes} >= {
        'hand_detail_delegated_to_video', 'simple_toast_raises_cup_hand',
    }

    result, _ = prepare_authored_direction(direction, 'Scene 1. They clink cups during the toast.')
    assert [row['action'] for row in result['beats'][0]['actions']] == ['toast']

    direction['beats'][0]['intent'] = 'The host gestures, then raises the cup for a toast.'
    direction['beats'][0]['actions'].append({'subject': 'actor', 'action': 'hand_heart'})
    result, _ = prepare_authored_direction(direction, 'Scene 1. The host gestures, then raises the cup for a toast.')
    assert [row['action'] for row in result['beats'][0]['actions']] == ['raise_hand']
    assert result['beats'][0]['intent'] == direction['beats'][0]['intent']


def test_previs_dialogue_keeps_resting_hands_and_explicit_arm_blocking():
    from ai_video.video_higgsfield_jutsu.python_backend.resources.scene_motion import human_pose

    idle = {'action': 'idle', 'phase': 0.5, 'seconds': 1.0}
    speaking = {**idle, 'vocal_action': 'speak', 'vocal_phase': 0.5, 'vocal_seconds': 1.0}
    raised = {**speaking, 'gesture_action': 'raise_hand', 'gesture_hand': 'right'}
    idle_hands = human_pose(idle)['joints']
    speaking_hands = human_pose(speaking)['joints']
    raised_hands = human_pose(raised)['joints']
    assert speaking_hands['L_Hand'] == idle_hands['L_Hand']
    assert speaking_hands['R_Hand'] == idle_hands['R_Hand']
    assert raised_hands['R_Hand'][2] > speaking_hands['R_Hand'][2]




@pytest.mark.parametrize('source', [
    '다섯 명의 친구들이 테이블에 둘러앉아 있다. 두 명의 친구는 웃는다.',
    '친구 5명이 테이블에 둘러앉아 있다.',
    'Five friends sit at a table.',
])
def test_neutral_cast_count_and_numbered_aliases(source):
    registry = build_object_registry(source)
    people = [row for row in registry['objects'] if row['kind'] == 'human']
    assert [row['id'] for row in people] == [f'requested_person_{n}' for n in range(1, 6)]
    draft = {'subjects': [
        {'id': f'candidate_{n}', 'kind': 'human', 'label': f'Friend {n} (Speaker)'}
        for n in range(1, 6)
    ] + [row for row in registry['objects'] if row['kind'] != 'human']}
    result, report = bind_object_registry(draft, registry, source, warning_only=True)
    assert not report['issues']
    assert [row['id'] for row in result['subjects'][:5]] == [row['id'] for row in people]


def test_neutral_cast_count_ignores_quoted_or_excluded_group():
    for source in ('자막에 "다섯 명의 친구"가 표시된다.', '친구 5명은 제외한다.'):
        assert not any(row['kind'] == 'human' for row in build_object_registry(source)['objects'])



@pytest.mark.parametrize(('source', 'count', 'labels'), [
    ('친구 3명과 직원 2명이 만난다.', 5, ()),
    ('친구 5명 중 남자 2명과 여자 1명이 대화한다.', 5, ('남성 1', '남성 2', '여성 1')),
    ('친구 5명이 모인다. 남성 1이 인사한다.', 5, ('남성 1',)),
    ('대표 1과 대표2가 회의한다.', 2, ('대표 1', '대표 2')),
    ('10대 여자와 20대 여자 한 명이 만난다.', 2, ('10대 여성 1', '20대 여성 2')),
    ('참가자 7명이 모인다.', 7, ()),
])
def test_compound_cast_is_reserved_before_design(source, count, labels):
    registry = build_object_registry(source)
    people = [row for row in registry['objects'] if row['kind'] == 'human']
    assert len(people) == count
    assert set(labels) <= {row['label'] for row in people}
    design = {'subjects': list(registry['objects'])}
    _, report = bind_object_registry(design, registry, source, warning_only=True)
    assert not report['issues']
    design['subjects'].remove(people[-1])
    _, report = bind_object_registry(design, registry, source, warning_only=True)
    assert any(row.get('objectId') == people[-1]['id'] for row in report['issues'])


def test_numbered_roles_reuse_registered_ids_across_spacing_variants():
    source = '대표 1과 대표 2가 회의한다.'
    registry = build_object_registry(source)
    response = {'subjects': [
        {'id': f'candidate_{i}', 'kind': 'human', 'label': f'대표{i}'} for i in (1, 2)
    ]}
    bound, report = bind_object_registry(response, registry, source, warning_only=True)
    assert not report['issues']
    assert [row['id'] for row in bound['subjects']] == ['requested_person_1', 'requested_person_2']


def test_cast_beyond_scene_capacity_fails_before_design():
    from ai_video.video_higgsfield_jutsu.python_backend.scene.scene_contract import SceneValidationError

    with pytest.raises(SceneValidationError) as error:
        build_object_registry('친구 25명이 모인다.')
    assert error.value.issues[0]['kind'] == 'cast_capacity'


def test_only_redundant_interaction_targets_are_removed():
    from ai_video.video_higgsfield_jutsu.python_backend.scene.scene_relations import repair_authored_destinations

    subjects = [{'id': ident, 'label': ident, 'kind': kind, 'position': [0, 0, 0]}
                for ident, kind in [('actor', 'human'), ('other', 'human'), ('cup', 'prop'), ('bottle', 'prop')]]
    actions = [{'subject': 'actor', 'action': action, 'target': target, 'interactionTarget': destination}
               for action, target, destination in [
                   ('laugh', 'other', 'other'), ('drink', 'cup', 'cup'),
                   ('pour', 'bottle', 'cup'), ('pour', 'bottle', 'bottle'),
                   ('show_phone', 'cup', 'cup'), ('drink', 'cup', 'bottle'),
               ]]
    fixed, changes = repair_authored_destinations({'subjects': subjects, 'beats': [{'actions': actions}]}, '')
    assert [a['interactionTarget'] for a in fixed['beats'][0]['actions']] == [
        None, None, 'cup', 'bottle', 'cup', 'bottle',
    ]
    assert [a['target'] for a in fixed['beats'][0]['actions']] == [a['target'] for a in actions]
    assert len(changes) == 2



@pytest.mark.parametrize('source', [
    '민수와 지연이 이야기를 나눈다.',
    '민수: "안녕하세요."\n지연: "반가워요."',
    '## 캐릭터\n- 민수: 검은 옷\n- 지연: 흰 옷',
])
def test_named_cast_is_registered_and_rebound_without_a_model_claim(source):
    registry = build_object_registry(source)
    people = [r for r in registry['objects'] if r['kind'] == 'human']
    assert [r['label'] for r in people] == ['민수', '지연']
    subjects = [{'id': f'candidate_{i}', 'kind': 'human', 'label': name}
                for i, name in enumerate(('민수', '지연'), 1)]
    subjects += [r for r in registry['objects'] if r['kind'] != 'human']
    bound, report = bind_object_registry({'subjects': subjects}, registry, source, warning_only=True)
    assert not report['issues']
    assert [r['id'] for r in bound['subjects'][:2]] == ['requested_person_1', 'requested_person_2']


@pytest.mark.parametrize('source', [
    '자막: "민수와 지연이 이야기를 나눈다."',
    '테이블과 의자가 보인다.',
    '컵과 접시가 나란히 놓여 있다.',
    '내레이션: "안녕하세요."',
])
def test_unrelated_or_quoted_names_do_not_create_cast(source):
    assert not any(row['kind'] == 'human' for row in build_object_registry(source)['objects'])



@pytest.mark.parametrize(('source', 'count'), [
    ('10명의 선수가 잔디에서 공을 굴린다.', 10),
    ('선수 15명이 잔디에서 공을 굴린다.', 15),
    ('15 players train on the field.', 15),
    ('남성 8명과 여성 7명이 테이블 앞에 선다.', 15),
])
def test_previs_cast_accepts_up_to_fifteen_independently_of_props(source, count):
    registry = build_object_registry(source)
    people = [row for row in registry['objects'] if row['kind'] == 'human']
    assert len(people) == count
    assert all(row['required'] for row in people)
    response = {'subjects': registry['objects']}
    _, report = bind_object_registry(response, registry, source, warning_only=True)
    assert not report['issues']


@pytest.mark.parametrize('source', [
    '16명의 선수가 준비한다.',
    '남성 16명이 준비한다.',
    '남성 8명과 여성 8명이 준비한다.',
    '친구 9명과 선수 7명이 만난다.',
])
def test_previs_rejects_explicit_cast_above_fifteen(source):
    from ai_video.video_higgsfield_jutsu.python_backend.scene.scene_contract import SceneValidationError

    with pytest.raises(SceneValidationError) as error:
        build_object_registry(source)
    issue, = error.value.issues
    assert (issue['kind'], issue['count'], issue['limit']) == ('cast_capacity', 16, 15)


def test_previs_rejects_model_reply_that_exceeds_cast_capacity():
    source = '15명의 선수가 경기한다.'
    registry = build_object_registry(source)
    extra = {'id': registry['candidateIds'][0], 'kind': 'human', 'label': '선수 16'}
    _, report = bind_object_registry({'subjects': [*registry['objects'], extra]}, registry, source, warning_only=True)
    assert any(issue.get('kind') == 'cast_capacity' and issue['limit'] == 15 for issue in report['issues'])


def test_gesture_overlap_reaches_recovery_but_unknown_actor_still_blocks():
    from ai_video.video_higgsfield_jutsu.python_backend.previs.planning import (
        SceneObjectLinkError, reject_invalid_object_links,
    )

    issue = {'path': 'beats[1].actions[1].subject', 'kind': 'action_channel_overlap',
             'objectId': 'actor', 'actions': ['hold', 'hold']}
    job = {'regenerateIncomplete': True}
    reject_invalid_object_links(job, [issue], 'scene_design')
    unknown = {'path': issue['path'], 'message': 'unknown subject: actor'}
    with pytest.raises(SceneObjectLinkError) as exc:
        reject_invalid_object_links(job, [issue, unknown], 'scene_design')
    assert exc.value.issues == [unknown]


@pytest.mark.parametrize('second_target', ['cup', 'book'])
def test_same_hand_overlap_renders_one_hold_and_delegates_only_distinct_action(second_target):
    hold = {'subject': 'actor', 'action': 'hold', 'hand': 'right', 'target': 'cup'}
    raw = {'subjects': [
        {'id': key, 'label': key, 'kind': kind, 'position': [i, 0, 0], 'size': [1, 1, 1], 'yaw': 0}
        for i, (key, kind) in enumerate([('actor', 'human'), ('cup', 'prop'), ('book', 'prop')])],
        'beats': [{'card': 0, 'intent': 'Hold.', 'seconds': 5,
                   'actions': [hold, {**hold, 'target': second_target}],
                   'camera': {'framing': 'medium', 'movement': 'locked', 'focus': ['actor']}}]}
    recovered = recover_scene(raw, source='Hold.', duration=5, skip_overlapping_actions=True)
    assert [row['target'] for row in recovered['execution']['tracks'] if row['action'] == 'hold'] == ['cup']
    skipped = [c['originalAction']['target'] for c in recovered['changes']
               if c.get('reason') == 'overlapping_action_skipped']
    assert skipped == ([] if second_target == 'cup' else ['book'])


def test_unverified_movement_and_other_link_findings_remain_warnings():
    from ai_video.video_higgsfield_jutsu.python_backend.previs.planning import reject_invalid_object_links

    job = {'regenerateIncomplete': True, 'validationWarningsOnly': True}
    issues = [{'path': 'beats[3].actions[1].interactionTarget', 'reason': 'unverified_locomotion_prop'},
              {'path': 'tracks[0].subject', 'message': 'unknown subject'}]
    reject_invalid_object_links(job, issues, 'execution_preparation')
    assert job['pythonValidationWarnings'][0]['issues'] == issues
