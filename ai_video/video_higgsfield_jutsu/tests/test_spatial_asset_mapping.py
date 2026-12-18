import asyncio
import json
from copy import deepcopy
from pathlib import Path

import httpx
import pytest

from ai_video.video_higgsfield_jutsu.python_backend.assets.asset_object_bindings import (
    AssetObjectBindings, apply_execution_geometry, asset_key, capture_bindings,
    explicit_bindings, mapping_from_bindings,
)
from ai_video.video_higgsfield_jutsu.python_backend.integrations import model_client
from ai_video.video_higgsfield_jutsu.python_backend.spatial.spatial_guide_storage import invalidate_mapping_guides
from ai_video.video_higgsfield_jutsu.python_backend.spatial.spatial_guide_verification import read_json_response
from ai_video.video_higgsfield_jutsu.python_backend.spatial.spatial_guides import (
    GuideError, SpatialGuideBuilder, normalize_model_mapping, validate_mapping,
)


def asset(name, role='character', **metadata):
    return {'id': name, 'label': name, 'path': f'{name}.png', 'role': role, **metadata}


def sample(index=0, *, bbox=None, visible=True):
    return {'index': index, 'visible': visible, 'bbox': bbox if bbox is not None else [100, 200, 900, 800]}


def entity(identity, *, source=(), samples=None):
    return {'id': identity, 'label': identity, 'appearance': f'{identity} appearance', 'confidence': .8,
            'sourceObjectIds': list(source), 'frames': samples if samples is not None else [sample()]}


def layout(index=0):
    return {'index': index, 'time': float(index), 'path': Path(f'layout-{index}.png'),
            'width': 500, 'height': 500}


def native_manifest():
    return {'objects': [{'id': 'actor', 'kind': 'human'}],
            'frames': [{'time': 0., 'subjects': [{'id': 'actor', **sample(bbox=[.2, .1, .8, .9])}]}]}


def perform_mapping(assets, frames, responses, *, bundle=None):
    bundle = {} if bundle is None else bundle
    builder = SpatialGuideBuilder(None, None)
    requests = []

    async def analyze(name, schema, prompt, images):
        requests.append((name, schema, prompt, images))
        response = next(responses)
        if isinstance(response, Exception):
            raise response
        if response == 'incomplete':
            return read_json_response({'status': 'incomplete'})
        return response

    builder.analyze = analyze

    async def run():
        await builder.repair_mapping(bundle, assets, frames, None, lambda: None, None,
                                     mapping_request='current layout request')

    return run, bundle, requests


def test_capture_ignores_competing_inferences_but_keeps_same_person_references():
    assets = [asset('one'), asset('two')]
    first = {**entity('one', source=['actor']), 'assetIndices': [1]}
    second = {**entity('two', source=['actor']), 'assetIndices': [2]}
    manifest = native_manifest()
    competing = {'entities': [first, second]}
    assert capture_bindings(competing, assets, manifest) == []
    same_person = {'entities': [{**first, 'assetIndices': [1, 2]}]}
    refs = capture_bindings(same_person, assets, manifest)
    assert len(refs) == 2
    mapped, _ = mapping_from_bindings(refs, assets, [layout()], manifest)
    assert [e['assetIndices'] for e in mapped['entities']] == [[1, 2]]

    registered = [asset('one', sourceKind='shared_stylesheet', stylesheet={'id': 1}),
                  asset('two', sourceKind='shared_stylesheet', stylesheet={'id': 2})]
    assert capture_bindings(same_person, registered, manifest) == []


def test_binding_cache_retains_legacy_explicit_but_not_legacy_inferred_or_changed_images(tmp_path):
    db = AssetObjectBindings(tmp_path / 'bindings.sqlite')
    first, second = asset('one', sourceObjectId='actor'), asset('two', sha256='initial')
    manifest = native_manifest()
    old_explicit = explicit_bindings([first], manifest)[0]
    old_explicit.pop('stableAssetKey')
    old_explicit['assetKey'] = asset_key(first, legacy=True)
    new_inferred = capture_bindings({'entities': [{**entity('two', source=['actor']), 'assetIndices': [1]}]},
                                    [second], manifest)[0]
    db.save('source', [old_explicit])
    db.save('legacy', [{**new_inferred, 'assetKey': asset_key(second, legacy=True)}])
    db.save('current', [new_inferred])
    assert db.load('source', [first])[0]['assetKey'] == asset_key(first)
    assert db.load('legacy', [second]) == []
    assert len(db.load('current', [second])) == 1
    assert db.load('current', [{**second, 'sha256': 'modified'}]) == []
    db.save('source', [new_inferred])
    assert [r['origin'] for r in db.load('source', [first, second])] == ['explicit']
    another = asset('third', sha256='third-image')
    competing = capture_bindings({'entities': [{**entity('third', source=['actor']), 'assetIndices': [1]}]},
                                 [another], manifest)[0]
    db.save('current', [competing])
    assert db.load('current', [second, another]) == []
    # An explicit assignment must win even if the same key already has an inferred record.
    db.save('override', [new_inferred])
    registered = {**second, 'sourceObjectId': 'actor'}
    db.save('override', explicit_bindings([registered], manifest))
    assert [r['origin'] for r in db.load('override', [registered])] == ['explicit']


def test_partial_asset_merges_same_identity_and_preserves_background_evidence():
    assets = [asset('front'), asset('side'), asset('room', 'background')]
    first = {'cameraSummary': 'original camera', 'assetMappings': {
        'asset_1': entity('person'),
        'asset_3': {'id': 'room', 'label': 'room', 'appearance': 'oak walls', 'confidence': .8},
    }}
    second = {'cameraSummary': 'repair camera', 'assetMappings': {'asset_2': entity('person')}}
    run, bundle, requests = perform_mapping(assets, [layout()], iter([first, second]))
    asyncio.run(run())
    assert [r[1]['properties']['assetMappings']['required'] for r in requests] == [
        ['asset_1', 'asset_2', 'asset_3'], ['asset_2']]
    assert 'frames' not in requests[0][1]['properties']['assetMappings']['properties']['asset_3']['properties']
    assert [str(p) for p in requests[0][3]] == ['layout-0.png', 'front.png', 'side.png', 'room.png']
    assert bundle['mapping']['cameraSummary'] == 'original camera'
    assert bundle['mapping']['entities'][0]['assetIndices'] == [1, 2]
    assert bundle['mapping']['environmentReferences'][0]['sourceEntities'][0]['appearance'] == 'oak walls'
    assert bundle['mappingAttempts'][0]['candidate']['entities'][0]['assetIndices'] == [1]


def test_partial_asset_with_conflicting_geometry_cannot_replace_existing_candidate():
    first = {'cameraSummary': 'camera', 'assetMappings': {'asset_1': entity('person')}}
    second = {'cameraSummary': 'camera', 'assetMappings': {
        'asset_2': entity('person', samples=[sample(bbox=[150, 200, 950, 800])])}}
    run, bundle, _ = perform_mapping([asset('front'), asset('side')], [layout()], iter([first, second]))
    with pytest.raises(GuideError, match='Conflicting observations'):
        asyncio.run(run())
    assert 'mapping' not in bundle
    assert bundle['mappingAttempts'][0]['candidate']['entities'][0]['assetIndices'] == [1]


def test_partial_frame_requests_and_merges_only_missing_observation():
    first = {'cameraSummary': 'camera', 'assetMappings': {'asset_1': entity('person')}}
    second = {'cameraSummary': 'camera', 'assetMappings': {'asset_1': entity('person', samples=[sample(1)])}}
    run, bundle, requests = perform_mapping([asset('one')], [layout(), layout(1)], iter([first, second]))
    asyncio.run(run())
    payload_text = requests[1][2].split('MANDATORY MAPPING INPUT/OUTPUT CONTRACT\n', 1)[1]
    assert json.loads(payload_text)['pythonAssetFacts']['asset_1']['requiredFrameIndices'] == [1]
    assert [f['index'] for f in bundle['mapping']['entities'][0]['frames']] == [0, 1]


def test_confirmed_native_geometry_skips_analysis_entirely():
    manifest = native_manifest()
    builder = SpatialGuideBuilder(None, None)
    bundle = {}
    asyncio.run(builder.repair_mapping(
        bundle, [asset('one', sourceObjectId='actor')], [layout()], manifest,
        lambda: None, None, mapping_request='current layout request',
    ))
    assert bundle['mappingSource'] == 'saved_binding_and_blender_measurements'
    assert bundle['mappingAttempts'] == []


def test_legacy_entity_response_remains_usable():
    response = {'cameraSummary': 'camera', 'entities': [{**entity('person'), 'assetIndices': [1]}]}
    run, bundle, requests = perform_mapping([asset('one')], [layout()], iter([response]))
    asyncio.run(run())
    assert bundle['mappingStatus'] == 'ready'
    assert len(requests) == 1


@pytest.mark.parametrize('failure', ['incomplete', httpx.ReadTimeout('transient')])
def test_transient_mapping_failure_retries_once_inside_existing_budget(failure):
    good = {'cameraSummary': 'camera', 'assetMappings': {'asset_1': entity('person')}}
    run, bundle, requests = perform_mapping([asset('one')], [layout()], iter([failure, good]))
    asyncio.run(run())
    assert len(requests) == 2 and bundle['mappingStatus'] == 'ready'
    assert [attempt['mode'] for attempt in bundle['mappingAttempts']] == ['repair', 'retry']


def test_repeated_incomplete_stops_at_two_without_losing_diagnostics():
    run, bundle, requests = perform_mapping([asset('one')], [layout()], iter(['incomplete', 'incomplete']))
    with pytest.raises(GuideError, match='2회 시도'):
        asyncio.run(run())
    assert len(requests) == 2
    assert all(row['responseDiagnostic']['code'] == 'response_incomplete' for row in bundle['mappingAttempts'])


def test_normal_mapping_finishes_in_one_call_and_canonicalizes_hidden_box():
    response = {'cameraSummary': 'camera', 'assetMappings': {
        'asset_1': entity('person', samples=[sample(visible=False)])}}
    run, bundle, requests = perform_mapping([asset('one')], [layout()], iter([response]))
    asyncio.run(run())
    saved = bundle['mapping']['entities'][0]['frames'][0]
    assert saved == sample(visible=False, bbox=[0, 0, 0, 0])
    assert bundle['mappingAttempts'][0]['rawCandidate'] == response
    assert len(requests) == 1
    broken = deepcopy(bundle['mapping'])
    broken['entities'][0]['frames'][0]['bbox'] = [.2, .1, .8, .9]
    with pytest.raises(GuideError, match='화면 밖'):
        validate_mapping(broken, [asset('one')], [layout()], None)
    assert normalize_model_mapping({'entities': [entity('person')]})['entities'][0]['frames'][0]['bbox'] == [.2, .1, .8, .9]


def test_geometry_invalidation_only_affects_changed_frame_without_resetting_budget():
    before = {'entities': [{**entity('person'), 'executionObjectIds': ['actor'],
                            'frames': [sample(bbox=[.2, .1, .8, .9]), sample(1, bbox=[.2, .1, .8, .9])]}]}
    contract = {'execution': {'subjects': [{'id': 'actor', 'kind': 'human'}]},
                'samples': [{'time': 0., 'subjects': [{'id': 'actor', 'bbox': [.3, .1, .9, .9]}]},
                            {'time': 1., 'subjects': [{'id': 'actor', 'bbox': [.201, .1, .8, .9]}]}]}
    _, report = apply_execution_geometry(before, contract, [layout(), layout(1)])
    bundle = {'guides': [{'index': i, 'status': 'verified', 'generationAttempts': 1} for i in range(2)]}
    invalidate_mapping_guides(bundle, report)
    assert [g['status'] for g in bundle['guides']] == ['invalid', 'verified']
    assert all(g['generationAttempts'] == 1 for g in bundle['guides'])


def test_mapping_http_failure_is_delegated_to_mapping_budget(monkeypatch):
    monkeypatch.setattr(model_client, 'openai_routing_options', dict)
    requests = []

    def respond(request):
        requests.append(json.loads(request.content))
        return httpx.Response(503, json={'error': {'code': 'overloaded'}}, headers={'Retry-After': '3'})

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            await model_client.request_openai(
                client, 'test', 'responses', {'model': 'google/gemma-4-26B-A4B-it', 'input': 'mapping',
                    'text': {'format': {'type': 'json_schema', 'name': 'spatial_asset_mapping', 'schema': {}}}},
                lambda *_: None, allow_fallback=False)

    with pytest.raises(model_client.MappingRequestInterrupted) as error:
        asyncio.run(run())
    assert error.value.retry_delay == 3
    assert len(requests) == 1



@pytest.mark.parametrize('binding_origin', ['saved', 'proposals'])
def test_one_cast_asset_uses_only_its_highest_priority_role(binding_origin):
    from ai_video.video_higgsfield_jutsu.python_backend.assets.asset_object_bindings import resolve_scene_asset_bindings

    subjects = [{'id': f'player_{i}', 'label': f'선수 {i}', 'kind': 'human'} for i in range(1, 11)]
    assets = [
        {'id': 'face_a', 'role': 'character'},
        {'id': 'face_b', 'role': 'character'},
    ]
    duplicate = [{'assetId': 'face_a', 'objectId': object_id, 'purpose': 'cast', 'evidence': '선수'}
                 for object_id in ('player_4', 'player_2')]
    bindings, issues = resolve_scene_asset_bindings(
        assets, subjects, request='선수', role_order=['player_2', 'player_4', 'player_1'],
        auto_assign_cast=True, **{binding_origin: duplicate},
    )

    assert [(row['assetId'], row['objectId']) for row in bindings] == [
        ('face_a', 'player_2'), ('face_b', 'player_4'),
    ]
    assert [issue['reason'] for issue in issues] == ['duplicate_cast_binding']


def test_cast_priority_preserves_explicit_roles_and_reuses_prop_assets():
    from ai_video.video_higgsfield_jutsu.python_backend.assets.asset_object_bindings import resolve_scene_asset_bindings

    subjects = [
        {'id': 'actor1', 'label': '선수 1', 'kind': 'human'},
        {'id': 'actor2', 'label': '선수 2', 'kind': 'human'},
        {'id': 'actor3', 'label': '선수 3', 'kind': 'human'},
        {'id': 'prop1', 'label': '공 1', 'kind': 'prop'},
        {'id': 'prop2', 'label': '공 2', 'kind': 'prop'},
    ]
    assets = [
        {'id': 'face_a', 'role': 'character', 'sourceObjectId': 'actor3'},
        {'id': 'face_b', 'role': 'character'},
        {'id': 'ball', 'role': 'object'},
    ]
    saved = [{'assetId': 'ball', 'objectId': subject_id, 'purpose': 'prop'}
             for subject_id in ('prop1', 'prop2')]
    bindings, issues = resolve_scene_asset_bindings(
        assets, subjects, saved=saved, auto_assign_cast=True, role_order=['actor2', 'actor1', 'actor3'],
    )

    assert not issues
    assert {(row['assetId'], row['objectId']) for row in bindings} == {
        ('face_a', 'actor3'), ('face_b', 'actor2'), ('ball', 'prop1'), ('ball', 'prop2'),
    }



def test_explicit_cast_and_multiple_object_assets_keep_identity_and_physical_props_separate():
    from ai_video.video_higgsfield_jutsu.python_backend.assets.asset_object_bindings import resolve_scene_asset_bindings
    from ai_video.video_higgsfield_jutsu.python_backend.scene.object_union import build_object_registry

    source = '남성 1이 공을 든다.'
    assets = [
        {'id': 'face', 'role': 'character', 'sourceObjectId': 'requested_male_1'},
        {'id': 'jacket', 'role': 'object', 'purpose': 'wear', 'sourceObjectId': 'requested_male_1'},
        {'id': 'hat', 'role': 'object', 'purpose': 'wear', 'sourceObjectId': 'requested_male_1'},
        {'id': 'ball', 'role': 'object', 'sourceObjectId': 'requested_ball'},
    ]
    registry = build_object_registry(source, assets=assets)
    bindings, issues = resolve_scene_asset_bindings(assets, registry['objects'])

    assert not issues
    assert [(row['id'], row['kind']) for row in registry['objects']] == [
        ('requested_male_1', 'human'), ('requested_ball', 'prop'),
    ]
    assert [(row['assetId'], row['objectId'], row['purpose']) for row in bindings] == [
        ('face', 'requested_male_1', 'cast'),
        ('jacket', 'requested_male_1', 'wear'),
        ('hat', 'requested_male_1', 'wear'),
        ('ball', 'requested_ball', 'prop'),
    ]
