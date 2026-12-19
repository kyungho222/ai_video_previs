import asyncio

from ai_video.video_higgsfield_jutsu.python_backend.assets.automatic_wardrobe import (
    apply_automatic_wardrobe,
    plan_automatic_wardrobe,
    wardrobe_candidates,
)
from ai_video.video_higgsfield_jutsu.python_backend.assets.character_direction import (
    guide_appearance_at,
    resolve_scene_appearance,
)
from ai_video.video_higgsfield_jutsu.python_backend.video.event_delivery import build_event_delivery


def design():
    return {
        'subjects': [
            {'id': 'actor_a', 'kind': 'human', 'label': '여성 1'},
            {'id': 'actor_b', 'kind': 'human', 'label': '여성 2'},
            {'id': 'table', 'kind': 'prop', 'label': '탁자'},
        ],
        'scenes': [{'start': 0, 'end': 5}, {'start': 5, 'end': 10}],
        'appearanceDefaults': [{'subject': 'actor_b', 'attributes': [
            {'name': 'clothing', 'value': '교복'}, {'name': 'hair', 'value': '단발'},
        ]}],
    }


def test_automatic_wardrobe_protects_prompt_and_asset():
    current = design()
    assert wardrobe_candidates(current, [], [], '의상(여성 1): 한복', '') == {'actor_b': '여성 2'}
    asset = {'id': 'dress', 'role': 'object', 'name': '한복.png', 'purpose': 'wear'}
    binding = {'assetId': 'dress', 'objectId': 'actor_a', 'purpose': 'wear'}
    assert wardrobe_candidates(current, [asset], [binding], '', '') == {'actor_b': '여성 2'}


def test_automatic_wardrobe_uses_same_outfit_in_guide_and_video():
    current = design()
    defaults = {'actor_b': '남색 니트와 베이지 바지'}
    guide_design = apply_automatic_wardrobe(current, defaults)
    timeline = resolve_scene_appearance(guide_design, [], 10)
    mapping = {'entities': [{'id': 'actor_b', 'executionObjectIds': ['actor_b']}]}
    for time in (0, 5):
        actual = guide_appearance_at({'time': time}, timeline=timeline, mapping=mapping,
                                     object_links={}, design=guide_design)
        assert actual['actor_b']['attributes'] == {'hair': '단발', 'clothing': defaults['actor_b']}
    options = {'duration': 10, 'scenarioDirection': {'title': '식당', 'summary': '', 'scenes': [
        {'title': '인사', 'prompt': '두 여성이 식당에 들어온다.'},
        {'title': '착석', 'prompt': '두 여성이 탁자 앞에 앉는다.'},
    ]}}
    for provider in ('wan', 'replicate_video'):
        delivery = build_event_delivery(options, {'duration': 10, 'execution': current},
                                        provider=provider, mode='video', automatic_wardrobe=defaults)
        assert defaults['actor_b'] in delivery['prompt']
        assert '교복' not in delivery['prompt']
    assert current['appearanceDefaults'][0]['attributes'][0]['value'] == '교복'


def test_automatic_wardrobe_validates_model_result_and_preserves_existing_change(monkeypatch):
    from ai_video.video_higgsfield_jutsu.python_backend.video import validation

    async def review(*args):
        return {'outfits': [{'objectId': 'actor_a', 'clothing': '검정 코트'},
                            {'objectId': 'unregistered', 'clothing': '교복'}]}

    monkeypatch.setattr(validation, 'analyze', review)
    result = asyncio.run(plan_automatic_wardrobe(
        None, 'review-model', candidates={'actor_a': '여성 1'}, assets=[],
        request='', original='추운 날 실외'))
    assert result == {'status': 'planned', 'defaults': {'actor_a': '검정 코트'}}
    current = design()
    current['scenes'][1]['appearanceChanges'] = [{
        'subject': 'actor_a', 'sourceQuote': '한복으로 갈아입는다',
        'attributes': [{'name': 'clothing', 'value': '한복'}],
    }]
    assert apply_automatic_wardrobe(current, result['defaults']) == current
