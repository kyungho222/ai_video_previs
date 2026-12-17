import asyncio
from pathlib import Path

import pytest

from ai_video.video_higgsfield_jutsu.python_backend.previs.previs_reference import SCENE_PLAN_POLICY
from ai_video.video_higgsfield_jutsu.python_backend.video.wan_boundary import review_boundary
from ai_video.video_higgsfield_jutsu.python_backend.video.wan_scene_plan import (
    compact_wan_scene_plan, verify_wan_scene_plan,
)


@pytest.mark.parametrize(('source', 'raw', 'observed', 'reason'), [
    ([.2, .15, .7, .85], [.2, .15, .7, .85], [.3, .2, .5, .65], None),
    ([0, .1, 1, 1], [-.2, .1, 1.4, 2.0], [.3, .2, .5, .65], 'frame_saturated'),
    ([0, .2, .6, 1], [-.8, .2, .6, 1.6], [.3, .2, .5, .65], 'projection_substantially_clipped'),
    ([.2, .15, .7, .85], [.2, .15, .7, .85], [.2, .5, .7, .5], 'unconfirmed_geometry'),
    ([.2, .15, .7, .85], None, [.3, .2, .5, .65], 'unconfirmed_projection'),
])
def test_guide_scale_target_does_not_override_unreliable_visible_bounds(source, raw, observed, reason):
    actor = 'actor'
    image = 'opening.png'
    bundle = {'mapping': {'entities': [{'id': 'portrait', 'executionObjectIds': [actor]}]},
              'guides': [{'name': image, 'time': 0, 'verificationDiagnostic': {'geometryReview': {'issues': [
                  {'kind': 'estimated_geometry_disagreement', 'id': 'portrait',
                   'sourceBox': source, 'observedBox': observed},
              ]}}}]}
    metadata = {'executionContract': {'samples': [{'time': 0, 'subjects': [{'id': actor, 'bbox': raw}]}]}}
    authored = 'Opening placement: actor sits on the bench in a medium shot.'
    final, report = asyncio.run(review_boundary(
        None, {'id': 'sample', 'options': {'duration': 10}}, metadata, authored, [], [], 7000,
        guides=[Path(image)], guide_bundle=bundle, checkpoint=lambda: None,
    ))
    assert authored in final
    assert ('planned normalized screen box' in final) is (reason is None)
    if reason:
        assert report['geometryScaleSkipped'][0]['reason'] == reason
        assert 'posture and support/contact' in final
    else:
        assert report['geometryCorrections'][0]['sourceBox'] == source


def test_scene_plan_compaction_round_trips_alias_defaults_state_and_clock():
    actor, other = 'requested_person_one', 'requested_person_two'
    camera = f'camera focus=["{actor}"] framing="medium" movement="locked" transition="continuous" azimuth=0'
    plan = '\n'.join([
        SCENE_PLAN_POLICY,
        f'Scene plan 1, 0–3s {camera}',
        f'Scene plan 1, 0–3s {actor} hold requested_cup hand="right" bowAngle=0',
        f'Scene plan 2, 3–6s {other} smile',
        f'Scene plan 3, 6–9s {camera}',
        f'Scene plan 3, 9–12s {camera.replace("locked", "pan")}',
        f'Scene plan 3, 9–12s continuity mode="continue" endStates='
        f'[{{"subject":"{other}","position":[0.5,0,0],"target":null,"offset":null,"sourceQuote":"Walk to the window."}}]',
        f'Scene plan 3, 9–11.5728s {other} walk detour {actor}',
        f'Scene plan 3, 11.5728–12s {other} idle {actor}',
        f'Scene plan 3, 12–15s {camera}',
    ])
    authored = f'Walk to the window.\n{actor} (0–3s): "Ready?"'
    prompt = f'{authored}\n\n{plan}\n\nImage 1: character reference for {actor}.'
    compact = compact_wan_scene_plan(prompt)
    assert len(compact) < len(prompt)
    assert authored in compact and f'Image 1: character reference for {actor}.' in compact
    assert 'Camera defaults for listed camera rows only:' in compact
    gap = compact.split('Scene 2, 3–6s:')[1].split('\nScene ', 1)[0]
    assert 'camera' not in gap
    assert 'sourceQuote' not in compact and '"position":[0.5,0,0]' in compact
    assert 'Plan IDs:' in compact and '11.57s' in compact and '11.5728' not in compact
    verify_wan_scene_plan(prompt, compact)
    with pytest.raises(ValueError):
        verify_wan_scene_plan(prompt, compact.replace('movement="pan"', 'movement="locked"'))
    with pytest.raises(ValueError):
        verify_wan_scene_plan(prompt, compact.replace('"position":[0.5,0,0]', '"position":[1,0,0]'))
    with pytest.raises(ValueError):
        verify_wan_scene_plan(prompt, compact + '\n\nScene plan 2, 3–6s camera movement="locked"')



def test_wan_and_hailuo_automatic_mode_prefers_previs_mp4_with_assets_and_opening_guide():
    from ai_video.video_higgsfield_jutsu.python_backend.integrations.wan import WanClient
    from ai_video.video_higgsfield_jutsu.python_backend.video.replicate import HailuoAdapter
    from ai_video.video_higgsfield_jutsu.python_backend.video.routes import _automatic_reference_mode

    inputs = dict(source={'jobId': 'previs'}, source_duration=15, duration=15, asset_count=3,
                  guide_configured=True)
    for adapter in (WanClient('test-key'), HailuoAdapter('test-key')):
        capabilities = adapter.capabilities
        assert _automatic_reference_mode(capabilities, **inputs) == 'camera_mp4'
        assert _automatic_reference_mode(capabilities, **{**inputs, 'asset_count': 0}) == 'video'
        assert _automatic_reference_mode(capabilities, **{**inputs, 'guide_configured': False}) == 'video'
        assert _automatic_reference_mode(capabilities, **{**inputs, 'duration': 60}) == 'video'
        media = adapter.build_media('spatial_motion', 'references',
                                    [{'url': 'asset'}], [{'url': 'guide', 'time': 0}], 'mp4')
        assert media == [{'type': 'reference_image', 'url': 'asset'},
                         {'type': 'reference_image', 'url': 'guide'},
                         {'type': 'reference_video', 'url': 'mp4'}]


def test_wan_explicit_first_frame_uses_only_the_first_frame_in_provider_request():
    import json

    import httpx

    from ai_video.video_higgsfield_jutsu.python_backend.integrations.wan import WanClient

    guide = {'url': 'https://media.example/guide.png', 'time': 0}

    def send(request):
        body = json.loads(request.content)
        assert body['input']['media'] == [{'type': 'first_frame', 'url': guide['url']}]
        assert body['input']['prompt'] == 'Begin in the provided composition.'
        assert body['parameters']['audio'] is True
        return httpx.Response(200, json={'output': {'task_id': 'wan-task'}})

    client = WanClient('test-key', transport=httpx.MockTransport(send))
    assert asyncio.run(client.submit(
        None, 'Begin in the provided composition.', 15, '480P', 'singapore',
        reference_mode='spatial', spatial_input='first_frame', guide_frames=[guide],
        reference_images=[{'url': 'https://media.example/portrait.png'}],
        final_prompt='Begin in the provided composition.',
    )) == 'wan-task'
