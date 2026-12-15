from .scene_intent import prepare_authored_direction


def test_floor_sitting_end_state_corrects_only_the_linked_actor():
    quote = '인물 A는 힘없이 바닥에 주저앉아 얼굴을 감싸 쥔다.'
    source = f'## 씬 1. 마지막\n{quote} 인물 B는 발을 헛디뎌 넘어진다.'
    design = {
        'subjects': [{'id': ident, 'label': label, 'kind': 'human'}
                     for ident, label in [('a', '인물 A'), ('b', '인물 B')]],
        'beats': [{'card': 0, 'actions': [
            {'subject': 'a', 'action': 'fall', 'target': None},
            {'subject': 'a', 'action': 'cover_face', 'target': None},
            {'subject': 'b', 'action': 'fall', 'target': None},
        ], 'continuity': {'mode': 'continue', 'endStates': [
            {'subject': 'a', 'target': None, 'sourceQuote': quote},
        ]}}],
    }
    resolved, changes = prepare_authored_direction(design, source)
    assert [action['action'] for action in resolved['beats'][0]['actions']] == ['sit', 'cover_face', 'fall']
    assert any(change.get('sourceQuote') == quote for change in changes)

    resolved, _ = prepare_authored_direction(design, '## 씬 1. 마지막\n인물 A는 뒤로 넘어진다.')
    assert resolved['beats'][0]['actions'][0]['action'] == 'fall'
