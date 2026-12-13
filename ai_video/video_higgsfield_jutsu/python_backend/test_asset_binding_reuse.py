"""Regression coverage for reusing one registered image on multiple objects."""
from .asset_object_bindings import apply_confirmed_links, explicit_bindings, resolve_scene_asset_bindings
from .character_direction import character_records
from .scene_direction import direction_wire_schema
from .spatial_guides import validate_mapping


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
