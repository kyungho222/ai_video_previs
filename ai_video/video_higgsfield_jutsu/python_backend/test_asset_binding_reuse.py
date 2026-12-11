"""Regression coverage for reusing one registered image on multiple objects."""
from .asset_object_bindings import apply_confirmed_links, explicit_bindings, resolve_scene_asset_bindings
from .character_direction import character_records
from .scene_direction import direction_wire_schema
from .spatial_guides import validate_mapping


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
