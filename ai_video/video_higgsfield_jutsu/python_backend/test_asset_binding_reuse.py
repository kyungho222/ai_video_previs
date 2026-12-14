"""Regression coverage for reusing one registered image on multiple objects."""
import pytest

from .asset_object_bindings import apply_confirmed_links, explicit_bindings, resolve_scene_asset_bindings
from .character_direction import character_records
from .scene_direction import direction_wire_schema
from .spatial_guides import validate_mapping


def test_guide_entrance_masks_only_the_early_frame_and_drops_unassigned_outfit():
    from .spatial_guide_generation import guide_mapping_for_frame

    visible = [{'index': i, 'visible': True, 'bbox': [.1, .1, .4, .8]} for i in range(2)]
    mapping = {'entities': [
        {'id': 'man_photo', 'label': 'man', 'executionObjectIds': ['man'], 'assetIndices': [1], 'frames': visible},
        {'id': 'woman_photo', 'label': 'woman', 'executionObjectIds': ['woman'], 'assetIndices': [2], 'frames': visible},
        {'id': 'outfit', 'label': 'outfit', 'assetIndices': [3], 'frames': visible},
    ]}
    resolved = {'woman_photo': {'objectId': 'woman', 'attributes': {'clothing': 'uniform'}}}
    opening = guide_mapping_for_frame(mapping, resolved, hidden_objects={'woman'}, omitted_assets={3}, frame_index=0)
    assert [entity['id'] for entity in opening['entities']] == ['man_photo', 'woman_photo']
    assert opening['entities'][0]['frames'][0]['visible']
    assert not opening['entities'][1]['frames'][0]['visible']
    assert opening['entities'][1]['frames'][1]['visible']
    assert mapping['entities'][1]['frames'][0]['visible']


def test_unnumbered_wearing_phrase_after_setting_keeps_the_costume_throughout():
    from .video.event_delivery import build_event_delivery

    actor = {'id': 'actor_m', 'kind': 'human', 'label': '남성'}
    other = {'id': 'actor_f', 'kind': 'human', 'label': '여성'}
    execution = {'subjects': [actor, other],
                 'scenes': [{'start': 0, 'end': 5}, {'start': 5, 'end': 10}]}
    options = {'duration': 10, 'scenarioDirection': {'title': '인사', 'summary': '', 'scenes': [
        {'title': '인사', 'prompt': '장식이 가득한 거실, 루돌프 옷을 입은 남자가 손을 흔든다.'},
        {'title': '마무리', 'prompt': '여성이 옆에 선다.'},
    ]}}
    cast = [{'character_id': 'profile', 'source_object_ids': ['actor_m'],
             'appearance': {'clothing': '교복', 'hair': '검은 머리'},
             'asset_refs': [{'asset_id': 'person'}]}]
    assets = [{'id': 'costume', 'role': 'object', 'name': '루돌프.png'},
              {'id': 'person', 'role': 'character'}]
    result = build_event_delivery(options, {'execution': execution}, provider='wan',
                                  mode='video', assets=assets, cast=cast)
    assert 'Image 1: clothing worn by actor_m throughout' in result['prompt']
    assert 'Image 2: character reference for actor_m' in result['prompt']
    assert 'Appearance throughout:\nactor_m: clothing=루돌프 옷' in result['prompt']
    assert '교복' not in result['prompt']


def test_event_wardrobe_reports_the_compared_clothing_and_link_outcome(caplog):
    import logging
    from .video.event_delivery import build_event_delivery

    options = {'duration': 5, 'scenarioDirection': {'title': '인사', 'summary': '', 'scenes': [
        {'title': '인사', 'prompt': '여성 1은 한복을 입고 인사한다.'},
    ]}}
    actor = {'id': 'woman', 'kind': 'human', 'label': '여성 1'}
    execution = {'subjects': [actor], 'scenes': [{'start': 0, 'end': 5}],
                 'appearanceDefaults': [{'subject': 'woman', 'attributes': [
                     {'name': 'clothing', 'value': '한복'},
                 ]}]}
    assets = [{'id': 'outfit', 'role': 'object', 'name': '여성한복.png'},
              {'id': 'other', 'role': 'object', 'name': '남성한복.png'},
              {'id': 'different', 'role': 'object', 'name': '코트.png'}]
    with caplog.at_level(logging.INFO, logger='uvicorn.error'):
        result = build_event_delivery(options, {'execution': execution}, provider='wan',
                                      mode='video', assets=assets, job_id='job')
    assert 'clothing worn by woman' in result['prompt']
    assert 'job=job stage=event_delivery' in caplog.text
    assert 'reason=matched' in caplog.text
    assert 'reason=role_mismatch' in caplog.text
    assert 'reason=no_clothing_match' in caplog.text
    assert '"woman": ["한복"]' in caplog.text


@pytest.mark.parametrize('second_has_asset', [False, True])
def test_multiple_characters_keep_original_assets_even_with_wardrobe_change(second_has_asset, monkeypatch):
    import sys
    from types import SimpleNamespace
    from .character_direction import project_identity_references

    def fail_read(_):
        pytest.fail('A multi-character job must not open an image to crop the face')

    monkeypatch.setitem(sys.modules, 'cv2', SimpleNamespace(imread=fail_read))
    assets = [{'id': 'first-asset', 'role': 'character', 'path': 'first.png'}]
    bindings = [{'status': 'linked', 'assetIds': ['first-asset'], 'objectIds': ['first']}]
    if second_has_asset:
        assets.append({'id': 'second-asset', 'role': 'character', 'path': 'second.png'})
        bindings.append({'status': 'linked', 'assetIds': ['second-asset'], 'objectIds': ['later']})
    timeline = {'states': [{'object': 'first', 'appearance': {'clothing': '한복'},
                           'appearanceAuthority': 'asset_identity_prompt_style'}]}
    subjects = [{'id': 'first', 'kind': 'human'}, {'id': 'later', 'kind': 'human'}]
    kept, report = project_identity_references(assets, timeline, bindings, None, subjects=subjects)
    assert kept == assets
    assert all(row['reason'] == 'multiple_scene_characters' and row['sourceUnchanged'] for row in report)
    assert len(report) == len(assets)


def test_geometry_warning_explains_the_subject_threshold_and_box_evidence():
    from .spatial_guide_verification import geometry_warning_summary

    issue = {'kind': 'estimated_geometry_disagreement', 'id': 'asset-2',
             'centerDelta': .12345, 'allowedCenterDelta': .12,
             'heightRatio': .556783, 'allowedHeightRatio': [.65, 1.5],
             'sourceBox': [.1, .2, .4, .8], 'observedBox': [.23, .41, .51, .744]}
    summary = geometry_warning_summary([issue], {'asset-2': '여성 1 (requested_female_1)'})
    assert '여성 1 (requested_female_1) · 에셋 asset-2' in summary
    assert '허용 범위 이탈 중심 위치·화면 높이' in summary
    assert '중심차이 12.345% (허용 12%)' in summary
    assert '높이비 55.678% (허용 65~150%)' in summary
    assert '프리비즈 박스 [0.1,0.2,0.4,0.8]' in summary
    assert 'AI 추정 박스 [0.23,0.41,0.51,0.744]' in summary


def test_geometry_warning_breaks_down_vertical_boundary_disagreement():
    from .spatial_guide_verification import geometry_warning_summary

    issue = {'kind': 'estimated_geometry_disagreement', 'id': 'asset_2_id',
             'centerDelta': .10745, 'allowedCenterDelta': .12,
             'heightRatio': .592134, 'allowedHeightRatio': [.65, 1.5],
             'sourceBox': [.242, .3211, .8891, 1], 'observedBox': [.234, .567, .771, .969]}
    summary = geometry_warning_summary([issue], model_camera_composition_preserved=True)
    assert '화면 높이 67.89% → 40.2%' in summary
    assert '윗변 32.11% → 56.7% (+24.59%p)' in summary
    assert '아랫변 100% → 96.9% (-3.1%p)' in summary
    assert '높이 감소 기여: 윗변 24.59%p, 아랫변 3.1%p' in summary
    assert 'AI 구도 판정 유지' in summary
    assert '실제 크기 축소와 관측 박스 누락은 좌표만으로 구분 불가' in summary


def test_geometry_warning_distinguishes_invalid_coordinate_format():
    from .spatial_guide_verification import geometry_warning_summary

    issue = {'kind': 'coordinate_unconfirmed', 'index': 1, 'reason': 'coordinate_units_unknown_or_out_of_bounds'}
    assert 'observations[1].bbox: 좌표 단위를 확인할 수 없거나 변환 후 범위를 벗어남' in geometry_warning_summary([issue])


def test_wardrobe_log_distinguishes_missing_media_metadata_and_scene_clothing(caplog):
    import logging
    from .character_direction import match_wardrobe_references

    asset = {'id': 'costume', 'role': 'object', 'name': '루돌프.png'}
    subjects = [{'id': 'requested_female_1', 'kind': 'human'}]
    with caplog.at_level(logging.INFO, logger='uvicorn.error'):
        for stage in ('guide', 'event_delivery'):
            assert match_wardrobe_references({'states': []}, [asset], subjects=subjects,
                                            job_id='job', stage=stage) == {}
        assert match_wardrobe_references({'states': [
            {'object': 'requested_female_1', 'appearance': {'clothing': item}}
            for item in ('루돌프', '정장')
        ]}, [{**asset, 'purpose': 'wardrobe'}], subjects=subjects, job_id='job') == {}

    assert caplog.text.count('등록 역할=object · 의상 용도 태그=없음 · 지정 착용자=없음') == 2
    assert caplog.text.count('의상 상태 근거=장면 의상 정보 없음') == 2
    assert caplog.text.count('장면 인물=["requested_female_1"]') == 3
    assert '의상 용도 태그={"purpose":"wardrobe"}' in caplog.text
    assert '의상 상태 근거=구간별 의상이 다르거나 일부 미확정' in caplog.text


def test_added_costume_is_a_wardrobe_reference_for_the_existing_actor():
    from .character_direction import (match_wardrobe_references, recover_authored_appearance,
                                      resolve_scene_appearance)
    from .spatial_guide_generation import guide_mapping_for_frame

    actor = {'id': 'woman', 'kind': 'human', 'label': '여성 1'}
    design = {'subjects': [actor], 'scenes': [{'start': 0, 'end': 5}],
              'appearanceDefaults': [{'subject': 'woman', 'attributes': [{'name': 'clothing', 'value': 'elegant Hanbok'}]}]}
    resolved, _ = recover_authored_appearance(design, '개요: 여자가 한복을 차려입고 인사한다.', asset_objects={'woman'})
    timeline = resolve_scene_appearance(resolved, [], 5)
    assert [state['appearance']['clothing'] for state in timeline['states']] == ['한복']
    asset = {'id': 'outfit', 'role': 'object', 'name': '여성한복.png'}
    links = match_wardrobe_references(timeline, [asset, CUP], subjects=[actor])
    assert links == {1: ('woman',)}
    assert match_wardrobe_references(timeline, [asset, dict(asset, id='alternate')], subjects=[actor]) == {}
    assert match_wardrobe_references(timeline, [asset], subjects=[actor], bindings=[{'assetId': 'outfit'}]) == {}
    assert match_wardrobe_references(timeline, [dict(asset, name='남성한복.png')], subjects=[actor]) == {}
    mapping = {'entities': [{'id': 'outfit', 'assetIndices': [1]}, {'id': 'identity', 'assetIndices': [2]}]}
    projected = guide_mapping_for_frame(mapping, {'identity': {'objectId': 'woman', 'attributes': {'clothing': '한복'}}}, links)
    assert projected['entities'] == [{'id': 'identity', 'label': 'woman', 'assetIndices': [2], 'wardrobeAssetIndices': [1]}]
    assert len(mapping['entities']) == 2


def test_wearing_instruction_matches_wardrobe_with_or_without_spacing():
    from .character_direction import match_wardrobe_references, recover_authored_appearance, resolve_scene_appearance

    actor = {'id': 'requested_female_1', 'kind': 'human', 'label': '여성 1'}
    design = {'subjects': [actor], 'scenes': [{'start': 0, 'end': 15}]}
    asset = {'id': 'outfit', 'role': 'object', 'name': '산타복_여성.png'}

    for prefix in ('- ', '- 의상: '):
        for verb in ('입고있다', '입고 있다'):
            request = f'{prefix}여자는 산타복을 {verb}.'
            resolved, receipts = recover_authored_appearance(design, request)
            timeline = resolve_scene_appearance(resolved, [], 15)
            assert receipts[0]['value'] == '산타복', request
            assert match_wardrobe_references(timeline, [asset], subjects=[actor]) == {1: (actor['id'],)}
            assert receipts[0]['sourceQuote'] == request


def test_scene_prose_binds_each_numbered_wearer_to_their_garment_image():
    from .video.event_delivery import _event_references

    story = {'title': '크리스마스', 'summary': '', 'scenes': [{
        'title': '크리스마스 인사', 'prompt': '거실의 화려한 크리스마스 트리 앞에 산타 복장을 한 여자 1과 '
        '한복을 입은 여자 2가 나란히 서서 카메라를 응시한다.'}]}
    people = [{'id': f'requested_female_{i}', 'kind': 'human', 'label': f'여성 {i}'} for i in (2, 1)]
    execution = {'subjects': people, 'scenes': [{'start': 0, 'end': 15}]}
    assets = [{'id': name, 'name': name, 'role': 'object'} for name in ('여성한복.png', '산타복_여성.png')]
    cast = []
    for i in (1, 2):
        assets.append({'id': f'portrait{i}', 'role': 'character'})
        cast.append({'character_id': f'char{i}', 'source_object_ids': [f'requested_female_{i}'],
                     'asset_refs': [{'asset_id': f'portrait{i}'}]})
    refs, timeline = _event_references(story, '', {'execution': execution}, assets, True, cast, [], 15)
    assert 'clothing worn by requested_female_2 throughout' in refs[0]
    assert 'clothing worn by requested_female_1 throughout' in refs[1]
    assert any('For requested_female_1,' in line and 'from Image 3; replace its clothing with the outfit from Image 2.' in line for line in refs)
    assert any('For requested_female_2,' in line and 'from Image 4; replace its clothing with the outfit from Image 1.' in line for line in refs)
    assert {s['object']: s['appearance']['clothing'] for s in timeline['states']} == {
        'requested_female_1': '산타 복장', 'requested_female_2': '한복'}


def test_clothing_aliases_link_the_requested_outfit():
    from .character_direction import match_wardrobe_references, recover_authored_appearance, resolve_scene_appearance

    actor = {'id': 'requested_female_1', 'kind': 'human', 'label': '여성 1'}
    design = {'subjects': [actor], 'scenes': [{'start': 0, 'end': 15}]}
    asset = {'id': 'outfit', 'role': 'object', 'name': '산타복_여성.png'}

    for request in ('옷: 산타복', '복장은 산타복', '옷은 산타복', '옷차림: 산타복',
                    '의복은 산타복', '착장은 산타복', '여성 1 코스튬: 산타복'):
        resolved, _ = recover_authored_appearance(design, request)
        timeline = resolve_scene_appearance(resolved, [], 15)
        assert match_wardrobe_references(timeline, [asset], subjects=[actor]) == {1: (actor['id'],)}, request


def test_shared_wardrobe_matches_whole_garment_names_and_projects_to_confirmed_wearers():
    from .character_direction import match_wardrobe_references, recover_authored_appearance, resolve_scene_appearance
    from .spatial_guide_generation import guide_mapping_for_frame

    people = [{'id': ident, 'kind': 'human', 'label': label}
              for ident, label in [('a', '민아'), ('b', '민준')]]
    design = {'subjects': people, 'scenes': [{'start': 0, 'end': 5}]}
    design, authored = recover_authored_appearance(design, '의상: 두 사람 모두 아름다운 한복')
    timeline = resolve_scene_appearance(design, [], 5)
    asset = {'id': 'outfit', 'role': 'object', 'name': '한복.png'}
    assert match_wardrobe_references(timeline, [asset], subjects=people) == {}
    links = match_wardrobe_references(timeline, [asset], subjects=people, appearance_recovery=authored)
    assert links == {1: ('a', 'b')}
    sample = {'subjects': [{'id': ident, 'projectionPresence': 'in_frame', 'bbox': [.1, .1, .3, .5]}
                           for ident in ('a', 'b')]}
    assert match_wardrobe_references(timeline, [asset], subjects=people, previs_samples=[sample]) == links
    assert match_wardrobe_references(timeline, [dict(asset, name='복.png')], subjects=people,
                                     appearance_recovery=authored) == {}

    mapping = {'entities': [{'id': 'outfit', 'assetIndices': [1]},
                            {'id': 'a', 'assetIndices': [2]}, {'id': 'b', 'assetIndices': [3]}]}
    resolved = {ident: {'objectId': ident, 'attributes': {'clothing': '아름다운 한복'}} for ident in ('a', 'b')}
    projected = guide_mapping_for_frame(mapping, resolved, links)
    assert [row['wardrobeAssetIndices'] for row in projected['entities']] == [[1], [1]]
    assert [row['assetIndices'] for row in projected['entities']] == [[2], [3]]


def test_modified_garment_name_preserves_role_qualification():
    from .character_direction import match_wardrobe_references
    subjects = [{'id': 'woman', 'kind': 'human', 'label': '여성 1'}]
    for garment, expected in [('아름다운 한복', {1: ('woman',)}), ('아름다운 개량한복', {})]:
        timeline = {'states': [{'object': 'woman', 'appearance': {'clothing': garment}}]}
        assert match_wardrobe_references(
            timeline, [{'id': 'outfit', 'role': 'object', 'name': '여성한복.png'}], subjects=subjects
        ) == expected


OBJECTS = [{'id': 'cup_left', 'kind': 'prop'}, {'id': 'cup_right', 'kind': 'prop'}]
CUP = {'id': 'cup_image', 'role': 'object'}
PROPOSALS = [
    {'assetId': 'cup_image', 'objectId': target, 'purpose': 'prop', 'evidence': 'two cups'}
    for target in ('cup_left', 'cup_right')
]


def test_one_selected_asset_can_reference_two_execution_objects():
    links, issues = resolve_scene_asset_bindings([CUP], OBJECTS, proposals=PROPOSALS, request='Use two cups.')
    assert not issues
    assert links == [
        {'assetId': 'cup_image', 'objectId': 'cup_left', 'purpose': 'prop'},
        {'assetId': 'cup_image', 'objectId': 'cup_right', 'purpose': 'prop'},
    ]


def test_explicit_target_overrides_an_older_link_for_same_asset():
    links, _ = resolve_scene_asset_bindings([dict(CUP, sourceObjectId='cup_left')], OBJECTS,
        saved=[PROPOSALS[1]], proposals=PROPOSALS, request='Use two cups.')
    assert links == [{'assetId': 'cup_image', 'objectId': 'cup_left', 'purpose': 'prop'}]


def test_explicit_asset_overrides_the_previous_asset_on_the_same_object():
    replacement = {'id': 'replacement', 'role': 'object', 'sourceObjectId': 'cup_left'}
    links, _ = resolve_scene_asset_bindings([CUP, replacement], OBJECTS, saved=[PROPOSALS[0]])
    assert links == [{'assetId': 'replacement', 'objectId': 'cup_left', 'purpose': 'prop'}]


def test_ambiguity_and_missing_source_evidence_leave_objects_unbound():
    links, issues = resolve_scene_asset_bindings([CUP, {'id': 'another_image', 'role': 'object'}], OBJECTS,
        proposals=[PROPOSALS[0], dict(PROPOSALS[0], assetId='another_image'),
                   dict(PROPOSALS[1], evidence='different request')], request='Use two cups.')
    assert not links
    assert {row['reason'] for row in issues} == {'ambiguous_asset_candidates', 'missing_source_evidence'}


def test_initial_schema_limits_proposals_to_selected_asset_ids():
    schema = direction_wire_schema(object_registry={'objects': OBJECTS, 'candidateIds': []}, assets=[CUP])
    assert 'assetBindings' in schema['required']
    assert schema['properties']['assetBindings']['items']['properties']['assetId']['enum'] == ['cup_image']
    assert 'assetBindings' not in direction_wire_schema()['properties']


def test_shared_reference_does_not_merge_guide_entities():
    assets = [dict(CUP, sourceObjectIds=['cup_left', 'cup_right'])]
    manifest = {'objects': OBJECTS}
    mapping = {'cameraSummary': 'fixed', 'entities': [
        {'id': f'native_{target}', 'label': target, 'appearance': 'cup', 'assetIndices': [1],
         'sourceObjectIds': [target], 'confidence': 1, 'frames': []}
        for target in ('cup_left', 'cup_right')
    ]}
    records = explicit_bindings(assets, manifest)
    assert records[0]['sourceObjectIds'] == ['cup_left', 'cup_right']
    assert validate_mapping(mapping, assets, [], manifest) == []
    assert apply_confirmed_links(mapping, records, assets, [], manifest)[0] == mapping


def test_shared_character_image_keeps_separate_cast_and_voice_ids():
    cast = character_records([
        {'id': 'same_image', 'role': 'character', 'sourceObjectIds': ['person_a', 'person_b']},
    ])
    assert [row['source_object_ids'] for row in cast] == [['person_a'], ['person_b']]
    assert len({row['character_id'] for row in cast}) == 2
    assert len({row['voice_profile_id'] for row in cast}) == 2


@pytest.mark.parametrize('labels', [('여성 1', '여성 2'), ('여자1', '여자2')])
def test_scenario_wearing_clauses_feed_system_per_wearer_without_changing_display(labels):
    from copy import deepcopy
    from .character_direction import (
        match_wardrobe_references, project_cast_appearance, recover_authored_appearance, resolve_scene_appearance)
    from .scenario.sessions import (
        scenario_previs_input, scenario_prompt, scenario_source_cards)

    body = ('거실의 밝은 조명 아래, 산타 복장을 한 여자 1과 한복을 입은 여자 2가 나란히 서 있다. '
            '여자 1: "운동복을 입은 여자 2가 보여요."')
    record = {'title': '인사', 'summary': '', 'scenes': [
        {'title': '인사', 'prompt': '## 씬 1. 인사\n' + body},
        {'title': '유지', 'prompt': '## 씬 2. 유지\n두 사람이 손을 흔든다.'},
    ]}
    original = deepcopy(record)
    display = scenario_prompt(record)
    cards = scenario_source_cards(record)
    assert cards[0]['wardrobeAssignments'] == [
        {'wearer': '여자 1', 'clothing': '산타 복장'}, {'wearer': '여자 2', 'clothing': '한복'}]
    assert 'wardrobeAssignments' not in cards[1]
    assert body in display and record == original
    assert scenario_prompt(record) == display

    ids = ['requested_female_1', 'requested_female_2']
    subjects = [{'id': ident, 'kind': 'human', 'label': label} for ident, label in zip(ids, labels)]
    design = {'subjects': subjects, 'scenes': [{'start': 0, 'end': 5}, {'start': 5, 'end': 10}],
              'appearanceDefaults': [{'subject': ident, 'attributes': [{'name': 'clothing', 'value': clothing}]}
                                     for ident, clothing in zip(ids, ('산타 복장', '한복'))]}
    saved = deepcopy(design)
    request, _ = scenario_previs_input(record, '')
    recovered, notes = recover_authored_appearance(design, request, asset_objects=set(ids))
    assert not any(note['reason'] == 'asset_style_default_retained' for note in notes)
    assert request.count('"운동복을 입은 여자 2가 보여요."') == 1
    assert design == saved
    assets = [{'id': 'hanbok', 'role': 'object', 'name': '여성한복.png'},
              {'id': 'santa', 'role': 'object', 'name': '산타복_여성.png'}]
    authored = resolve_scene_appearance(recovered, [], 10)
    assert match_wardrobe_references(authored, assets, subjects=subjects) == {1: (ids[1],), 2: (ids[0],)}
    cast = [{'id': ids[0], 'appearance': {'clothing': '교복', 'hair': '긴 머리'}},
            {'id': ids[1], 'appearance': {'clothing': '청바지'}}]
    _, projected, _ = project_cast_appearance(recovered, cast, 10, identity_references={}, asset_objects=set(ids))
    states = {state['id']: state['appearance'] for state in projected['states']}
    for scene in projected['scenes']:
        appearance = {item['object']: states[item['state']] for item in scene['objects']}
        assert appearance[ids[0]] == {'clothing': '산타 복장', 'hair': '긴 머리'}
        assert appearance[ids[1]]['clothing'] == '한복'

    import asyncio
    import json
    from .previs.planning import plan_scene

    calls = []
    async def capture(path, body, **kwargs):
        calls.append(json.loads(body['input'][0]['content']))
        raise RuntimeError('stop at model boundary')

    job = {'chatModel': 'mock', 'request': request, 'duration': 10, 'aspect': '16:9',
           'scenarioTitles': ['인사', '유지'], 'scenarioSourceCards': cards}
    with pytest.raises(RuntimeError, match='stop at model boundary'):
        asyncio.run(plan_scene(capture, job, [], lambda *_: None))
    payload, = calls
    assert payload['request'] == request
    assert payload['sourceCards'][0]['wardrobeAssignments'] == cards[0]['wardrobeAssignments']
    assert 'wardrobeAssignments' not in payload['sourceCards'][1]


def test_bound_wardrobe_overrides_portrait_clothing_from_opening():
    from .video.event_delivery import build_event_delivery

    note = '아름다운 한복을 입은 여성 1이 손을 흔든다.'
    options = {'duration': 10, 'scenarioDirection': {'title': '인사', 'summary': '', 'scenes': [
        {'title': '준비', 'prompt': '여성 1이 정면을 본다.'},
        {'title': '인사', 'prompt': note},
    ]}}
    subject = {'id': 'woman', 'kind': 'human', 'label': '여성 1'}
    contract = {'execution': {'subjects': [subject], 'scenes': [
        {'start': 0, 'end': 5, 'sourceCard': 0},
        {'start': 5, 'end': 10, 'sourceCard': 1,
         'appearanceChanges': [{'subject': 'woman', 'sourceQuote': note, 'attributes': [
             {'name': 'clothing', 'value': '아름다운 한복'},
         ]}]},
    ]}}
    assets = [{'id': 'outfit', 'role': 'object', 'name': '여성한복.png'},
              {'id': 'portrait', 'role': 'character', 'name': 'portrait.png'}]
    cast = [{'character_id': 'person', 'source_object_ids': ['woman'], 'label': '여성 1',
             'asset_refs': [{'asset_id': 'portrait'}], 'appearance': {'clothing': '청바지', 'hair': '긴 머리'}}]
    result = build_event_delivery(options, contract, provider='wan', mode='spatial_motion', assets=assets, cast=cast)
    timeline = result['appearanceTimeline']
    assert [state['appearance']['clothing'] for state in timeline['states']] == ['한복']
    assert not timeline['changes']
    assert 'Image 1: clothing worn by woman throughout' in result['prompt']
    assert '청바지' not in result['prompt']
    assert contract['execution']['scenes'][1]['appearanceChanges'][0]['sourceQuote'] == note


def test_bound_wardrobe_preserves_explicit_change_time():
    from .character_direction import apply_bound_wardrobe_defaults, resolve_scene_appearance, wardrobe_reference_line

    actor = {'id': 'woman', 'kind': 'human'}
    design = {'subjects': [actor], 'scenes': [
        {'start': 0, 'end': 5},
        {'start': 5, 'end': 10, 'appearanceChanges': [
            {'subject': 'woman', 'sourceQuote': '5초부터 여성은 한복을 착용한다.',
             'attributes': [{'name': 'clothing', 'value': '한복'}]},
        ]},
    ]}
    authored = resolve_scene_appearance(design, [], 10)
    resolved, defaults = apply_bound_wardrobe_defaults(design, authored, {1: ('woman',)})
    original_style = [{'id': 'woman', 'appearance': {'clothing': '청바지'}}]
    assert defaults == {}
    assert [s['appearance']['clothing'] for s in resolve_scene_appearance(resolved, original_style, 10)['states']] == [
        '청바지', '한복',
    ]
    assert 'according to their resolved wardrobe timeline' in wardrobe_reference_line(1, ('woman',), full_sequence=defaults)
