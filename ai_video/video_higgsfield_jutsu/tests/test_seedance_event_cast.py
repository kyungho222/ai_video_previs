import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from ai_video.video_higgsfield_jutsu.python_backend.assets import character_direction
from ai_video.video_higgsfield_jutsu.python_backend.scene.scene_contract import execution_scene
from ai_video.video_higgsfield_jutsu.python_backend.video import preparation, submission
from ai_video.video_higgsfield_jutsu.python_backend.video.replicate import SeedanceAdapter


@pytest.mark.parametrize('timing_mode', ['event', 'fixed'])
def test_seedance_mp4_uses_selected_direction_policy(monkeypatch, timing_mode):
    design, _ = execution_scene(None, 5)
    subject = design['subjects'][0]
    clothing = '청색 코트'
    story = {'title': '입장', 'summary': '',
             'scenes': [{'title': '인사', 'prompt': '인물이 입장한다.', 'direction': '의상: ' + clothing}]}
    source = {'id': 'previs', 'duration': 5, 'sceneDesign': design}
    source_key = {'jobId': 'previs', 'mediaIndex': 0}
    identity = {'source': source_key, 'sha256': 'mock-sha'}
    asset = {'id': 'registered', 'role': 'character', 'label': subject['label'], 'name': 'registered.png',
             'sourceObjectId': subject['id'], 'mediaType': 'image/png'}
    opts = {'prompt': '의상: ' + clothing, 'scenarioDirection': story, 'timingMode': timing_mode, 'duration': 5,
            'provider': 'replicate_video', 'model': 'bytedance/seedance-2.0', 'referenceMode': 'video',
            'assets': [{'id': asset['id']}], 'region': 'global', 'resolution': '480P'}
    job = {'id': 'mock', 'state': 'queued', 'source': source_key, 'options': opts}
    for mod in (preparation, submission):
        monkeypatch.setattr(mod, 'source_scene_reference', lambda *_: source)
        monkeypatch.setattr(mod, 'bind_source_identity', lambda *_: identity)
    monkeypatch.setattr(preparation, 'inspect_video', lambda *_, **__: {'duration': 5})
    monkeypatch.setattr(preparation, 'scenario_frames', lambda *_: [])
    adapter = SeedanceAdapter('mock', model=opts['model'])
    monkeypatch.setattr(adapter, 'submit', AsyncMock(return_value='mock-id'))
    monkeypatch.setattr(adapter, 'upload', AsyncMock(side_effect=['mock-video', 'mock-image']))

    def project(assets, timeline, bindings, directory, *, subjects):
        assert any(row['appearance'].get('clothing') == clothing for row in timeline['states'])
        assert bindings[0]['objectIds'] == [subject['id']]
        assert any(row['id'] == subject['id'] for row in subjects)
        return [{**assets[0], 'path': Path('identity.png')}], [{'status': 'derived'}]

    monkeypatch.setattr(character_direction, 'project_identity_references', project)
    manager = SimpleNamespace(adapter_for=lambda _: adapter,
        store=SimpleNamespace(register_characters=lambda rows: rows, begin_submission=lambda *_: True, get=lambda _: job),
        assets=SimpleNamespace(get=lambda _: (asset, Path('original.png'))),
        service=SimpleNamespace(config={}), source=lambda _: {}, download_source=AsyncMock())
    updates = []
    asyncio.run(preparation._prepare_submission(manager, job, 'owner', Path('previs.mp4'), Path('.'),
                                                lambda **kwargs: updates.append(kwargs)))
    if timing_mode == 'fixed':
        assert adapter.submit.await_args.kwargs['final_prompt'] == opts['prompt']
        assert [call.args[0] for call in adapter.upload.await_args_list] == [Path('previs.mp4'), Path('original.png')]
        return
    assert [call.args[0] for call in adapter.upload.await_args_list] == [Path('previs.mp4'), Path('identity.png')]
    final = adapter.submit.await_args.kwargs['final_prompt']
    assert clothing in final and 'Image 1' in final and subject['id'] in final
    metadata = updates[-1]['metadata']
    assert metadata['deliveryDirection']['sourceContractSha256'] == metadata['executionContract']['sha256']
    assert metadata['referenceDelivery']['referenceVideoKind'] == 'original'
    assert metadata['identityReferenceProjection'] == [{'status': 'derived'}]
    assert metadata['characterDirection']['cast'][0]['source_object_ids'] == [subject['id']]
