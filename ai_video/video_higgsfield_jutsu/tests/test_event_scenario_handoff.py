import asyncio
import json
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from ai_video.video_higgsfield_jutsu.python_backend.video.event_delivery import build_event_delivery
from fastapi import FastAPI
from fastapi.testclient import TestClient

from ai_video.video_higgsfield_jutsu.python_backend.previs import routes
from ai_video.video_higgsfield_jutsu.python_backend.scenario import generation, sessions


@pytest.mark.parametrize("garment", ["한복", "루돌프 복장", "정장", "운동복", None])
def test_prompt_only_wardrobe_on_event_clock(garment):
    actor = {"character_id": "c", "label": "배역1", "source_object_ids": ["a"],
             "asset_refs": [{"asset_id": "portrait"}],
             "appearance": {"face": "oval", "outfit": "denim"}}
    text = f"배역1은 {garment}을 입은 채 서 있다." if garment else "배역1이 서 있다."
    opts = {"scenarioDirection": {"title": "", "summary": "",
            "scenes": [{"title": "등장", "prompt": text, "direction": "정면 구도"}]},
            "duration": 5, "prompt": "바람 소리를 유지한다."}
    contract = {"execution": {"subjects": [{"id": "a", "label": "배역1", "kind": "human"}],
                              "scenes": [{"start": 0, "end": 5}]}}
    for provider in ("wan", "replicate_video"):
        result = build_event_delivery(opts, contract, provider=provider, mode="video", cast=[actor],
                                      assets=[{"id": "portrait", "role": "character"}])
        assert "Image 1" in result["prompt"] and "oval" in result["prompt"]
        assert ("denim" in result["prompt"]) == (garment is None)
        assert (garment or "denim") in result["prompt"]
    assert actor["appearance"]["outfit"] == "denim"


def test_wardrobe_reference_is_sent_once_for_two_previs_people():
    subjects = [{"id": "a", "label": "민아", "kind": "human"}, {"id": "b", "label": "민준", "kind": "human"}]
    contract = {"duration": 5, "execution": {"subjects": subjects, "scenes": [{"start": 0, "end": 5}]}}
    opts = {"scenarioDirection": {"title": "", "summary": "",
            "scenes": [{"title": "등장", "prompt": "두 사람이 인사한다."}]},
            "duration": 5, "prompt": "의상: 두 사람 모두 아름다운 한복"}
    assets = [{"id": "hanbok", "role": "object", "label": "한복.png"}]
    result = build_event_delivery(opts, contract, provider="wan", mode="video", assets=assets)
    assert result["prompt"].count("Image 1: clothing worn by a, b throughout") == 1
    assert "object reference for 한복.png" not in result["prompt"]
    assert "Video 1: framing, camera moves, layout, paths and verified support/contact." in result["prompt"]


@pytest.mark.parametrize("provider", ["wan", "replicate_video"])
@pytest.mark.parametrize("local_wardrobe", ["", "배역1은 우비를 입은 채 서 있다."])
def test_movie_common_wardrobe_yields_to_explicit_scene_wardrobe(provider, local_wardrobe):
    subjects = [{"id": "a", "label": "배역1", "kind": "human"}]
    actor = {"character_id": "c", "label": "배역1", "source_object_ids": ["a"],
             "asset_refs": [{"asset_id": "portrait"}], "appearance": {"outfit": "denim"}}
    opts = {
        "duration": 5, "prompt": "",
        "scenarioDirection": {"title": "", "summary": "", "scenes": [
            {"title": "등장", "prompt": local_wardrobe or "배역1이 서 있다."}]},
        "movieProductionContext": {"cast": [{"name": "배역1", "assetId": "portrait", "wardrobe": "회색 작업복"}],
                                   "visualStyle": "저채도", "previousVisual": "공구 가방을 들고 들어왔다."},
    }
    contract = {"execution": {"subjects": subjects, "scenes": [{"start": 0, "end": 5}]}}
    result = build_event_delivery(opts, contract, provider=provider, mode="spatial", spatial_input="first_frame",
                                  cast=[actor], assets=[{"id": "portrait", "role": "character"}])
    assert "공구 가방을 들고 들어왔다." in result["prompt"]
    assert "Do not replay the previous scene" in result["prompt"]
    assert "denim" not in result["prompt"]
    states = result["appearanceTimeline"]["states"]
    assert states[0]["appearance"]["clothing"] == ("우비" if local_wardrobe else "회색 작업복")
    assert actor["appearance"]["outfit"] == "denim"


@pytest.mark.parametrize("saved", [True, False])
def test_direction_previs_handoff(saved, monkeypatch):
    session = str(uuid4())
    record = {"title": "만남", "summary": "편지를 전한다.", "settings": {"duration": 15},
              "scenes": [{"title": "전달", "prompt": '민준: "여기 있어."', "direction": "건넨 뒤 얼굴을 비춘다."}]}
    snapshot = deepcopy(record)
    job = {"id": str(uuid4()), "duration": 15, "sceneId": str(uuid4()), "version": 1, "baseVersion": None}
    store = SimpleNamespace(prompt_context=Mock(return_value=""), create=Mock(return_value=(job, session, [])),
                            checkpoint=Mock())
    service = SimpleNamespace(scenarios=SimpleNamespace(get=Mock(return_value=record)), store=store,
                              usage_history=SimpleNamespace(save_previs=Mock(), latest_completed_session_job=Mock(return_value=None)),
                              tasks=set(), execute=AsyncMock(), default_model="gpt-6-luna",
                              chat_models=["gpt-6-luna"], config={}, transport=None)
    monkeypatch.setattr(routes, "filter_user_prompts", AsyncMock(return_value={}))
    monkeypatch.setattr(routes, "prepare_previs_usage", AsyncMock())
    app = FastAPI()
    @app.middleware("http")
    async def trace(request, call_next):
        request.state.pipeline_id = "event-test"
        return await call_next(request)
    app.include_router(routes.create_previs_router(service))
    fields = {"sessionId": session} if saved else {"scenarioTitle": record["title"], "scenarioSummary": record["summary"],
                                                   "scenarioScenes": record["scenes"], "duration": 15}
    with TestClient(app) as client:
        response = client.post("/api/previs/generate", json={**fields, "message": "역광 유지", "timingMode": "event"})
    assert response.status_code == 202, response.text
    assert record == snapshot
    assert job["scenarioDirection"]["scenes"] == record["scenes"]
    assert job["timingMode"] == "event"
    assert job["scenePrompt"].startswith("# 만남\n\n장면 1. 전달")
    assert job["scenePrompt"].count("건넨 뒤 얼굴을 비춘다.") == 1
    assert job["scenePrompt"].count('"여기 있어."') == 1
    assert job["scenarioSourceCards"][0]["range"] is None
    assert job["scenePrompt"].endswith("역광 유지")
    assert store.create.call_args.args[2] == 15
    assert "건넨 뒤" not in sessions.scenario_prompt(record)

@pytest.mark.parametrize(("summary", "scope", "draft_spoken", "repaired_spoken", "last_spoken"), [
    ("둘이 눈을 마주치고 손만 흔들며 지나간다.", "none", (), None, None),
    ("휴대폰에 메시지를 입력하고 화면에 문구만 표시한다.", "none", (0,), (), None),
    ("잔을 건넨 사람이 먼저 한마디 하고 상대가 답한다.", "some", (1,), None, None),
    ("장면이 바뀔 때마다 두 사람이 서로 말을 건넨다.", "all", (0,), (0, 1, 2), None),
    ("남성1이 '천천히 가요'라고 말한다.", "some", (0,), None, None),
    ("마지막 손인사에 '천천히 가요'라고 말한다.", "some", (0, 1, 2), (2,), None),
    ("모든 장면에서 인물들이 한마디씩 한다.", "all", (0,), (0, 1), (0, 1, 2)),
])
def test_scenario_dialogue_uses_context_and_verifies_cards(
        monkeypatch, summary, scope, draft_spoken, repaired_spoken, last_spoken):
    def response(payload):
        return {'output': [{'content': [{'type': 'output_text', 'text': json.dumps(payload)}]}]}

    def cards(spoken):
        return {'scenes': [{
            'title': f'장면 {index + 1}', 'direction': '정면 구도',
            'prompt': '남성1이 잔을 내민다.' + (
                f' 남성1: "천천히 가요{index if scope == "all" else ""}" [부드럽게]' if index in spoken else ''
            ),
        } for index in range(3)]}

    replies = [response({'scope': scope, 'allowRepeatedDialogue': False, 'spokenRequestEvidence': summary if scope != 'none' else ''}), response(cards(draft_spoken))]
    if repaired_spoken is not None:
        replies.append(response(cards(repaired_spoken)))
    if last_spoken is not None:
        replies.append(response(cards(last_spoken)))
    request = AsyncMock(side_effect=replies)
    monkeypatch.setattr(generation, '_request_cards', request)
    monkeypatch.setattr(generation, 'filter_user_prompts', AsyncMock(return_value={'generationRules': ''}))

    def generate():
        return asyncio.run(generation.generate_scenario(
            title='장면', summary=summary, model='gemma', api_key=None, transport=None,
        ))

    result = generate()
    expected = replies[-1]
    expected = json.loads(expected['output'][0]['content'][0]['text'])['scenes']
    expected = [index for index, scene in enumerate(expected) if '남성1:' in scene['prompt']]
    assert [index for index, scene in enumerate(result['scenes']) if '남성1:' in scene['prompt']] == expected

    calls = request.await_args_list
    assert len(calls) == len(replies)
    assert calls[0].args[0]['text']['format']['name'] == 'scenario_dialogue_intent'
    assert json.loads(calls[0].args[0]['input'][0]['content'])['summary'] == summary
    if repaired_spoken is not None:
        assert 'previousCards' in json.loads(calls[-1].args[0]['input'][1]['content'])



@pytest.mark.parametrize(('speakers', 'allow_repeat', 'rejected'), [
    (('인물1', '인물1'), False, True),
    (('인물1', '인물1'), True, False),
    (('인물1', '인물2'), False, False),
])
def test_scenario_dialogue_repetition_preserves_explicit_repeats_and_distinct_speakers(
        speakers, allow_repeat, rejected):
    from ai_video.video_higgsfield_jutsu.python_backend.scenario.response import scenario_dialogue_issues

    scenes = [
        {'prompt': f'두 사람이 미소 짓는다. {speakers[0]}: "어서 오세요!" [밝게]'},
        {'prompt': f'{speakers[1]}: “어서 오세요.” [조용히]'},
    ]
    issue = scenario_dialogue_issues(scenes, 'some', allow_repeated_dialogue=allow_repeat)
    assert bool(issue) is rejected


def test_scenario_retries_incomplete_cards_without_repeating_admission(monkeypatch):
    def response(payload):
        return {'output': [{'content': [{'type': 'output_text', 'text': json.dumps(payload)}]}]}

    scenes = [{'title': f'장면 {index}', 'prompt': '인물이 손을 흔든다.', 'direction': '정면 구도'}
              for index in range(1, 4)]
    request = AsyncMock(side_effect=[response({'scope': 'none'}), response({'scenes': scenes[:1]}),
                                    response({'scenes': scenes[:2]}), response({'scenes': scenes})])
    admission = AsyncMock(return_value={'generationRules': ''})
    monkeypatch.setattr(generation, '_request_cards', request)
    monkeypatch.setattr(generation, 'filter_user_prompts', admission)

    result = asyncio.run(generation.generate_scenario(
        title='인사', summary='두 사람이 말없이 손만 흔든다.', model='gemma', api_key=None, transport=None,
    ))

    assert result['scenes'] == scenes
    assert request.await_count == 4
    admission.assert_awaited_once()


@pytest.mark.parametrize('failed_stage', ['scenario_dialogue_intent', 'shortform_scenario'])
def test_scenario_falls_back_to_gemma_on_openai_auth_failure(monkeypatch, failed_stage):
    import httpx
    from ai_video.model_gateway import routing

    terra = 'gpt-6.1-terra'
    gemma = 'google/gemma-4-26B-A4B-it'
    monkeypatch.setattr(routing, 'environment_config', lambda: {'LOCAL_API_KEY': 'gemma-test'})
    monkeypatch.setattr(generation, 'filter_user_prompts', AsyncMock(return_value={'generationRules': ''}))
    calls = []
    scenes = [{'title': f'장면 {index}', 'prompt': '인물이 손을 흔든다.', 'direction': '정면 구도'}
              for index in range(1, 4)]

    def respond(request):
        body = json.loads(request.content)
        model = body['model']
        calls.append(model)
        if model == terra:
            stage = body['text']['format']['name']
            assert request.headers['Authorization'] == 'Bearer openai-test'
            if stage == failed_stage:
                return httpx.Response(401, json={'error': {'code': 'invalid_api_key'}})
            return httpx.Response(200, json={
                'status': 'completed',
                'output': [{'content': [{'type': 'output_text', 'text': '{"scope":"none"}'}]}],
            })
        assert model == gemma
        assert request.headers['Authorization'] == 'Bearer gemma-test'
        assert request.url.path.endswith('/chat/completions')
        payload = {'scope': 'none'} if len(calls) == 2 and failed_stage == 'scenario_dialogue_intent' else {
            'scenes': scenes,
        }
        return httpx.Response(200, json={
            'model': gemma,
            'choices': [{'message': {'content': json.dumps(payload)}, 'finish_reason': 'stop'}],
        })

    result = asyncio.run(generation.generate_scenario(
        title='인사', summary='두 사람이 말없이 손만 흔든다.', model=terra, api_key='openai-test',
        transport=httpx.MockTransport(respond),
    ))

    assert result['scenes'] == scenes
    expected = [terra, gemma, gemma] if failed_stage == 'scenario_dialogue_intent' else [terra, terra, gemma]
    assert calls == expected
    assert result['ai_usage'][-1]['provider'] == 'gemma'


def test_scenario_does_not_count_original_brief_as_an_extra_spoken_line(monkeypatch):
    def reply(payload):
        return {'output': [{'content': [{'type': 'output_text', 'text': json.dumps(payload)}]}]}

    scenes = [
        {'title': '첫 장면', 'prompt': '## 씬 1\n남성1이 카메라를 바라본다.'},
        {'title': '둘째 장면', 'prompt': '## 씬 2\n남성1이 미소 짓는다.\n- **남성1:** “안녕하세요!”'},
        {'title': '마지막 장면', 'prompt': '## 씬 3\n남성1이 손을 흔든다.'},
    ]
    request = AsyncMock(side_effect=[
        reply({'scope': 'some', 'spokenRequestEvidence': '남성1: "안녕하세요!"'}),
        reply({'scenes': scenes}),
    ])
    monkeypatch.setattr(generation, '_request_cards', request)
    monkeypatch.setattr(generation, 'filter_user_prompts', AsyncMock(return_value={'generationRules': ''}))

    result = asyncio.run(generation.generate_scenario(
        title='인사', summary='둘째 장면에서 인사한다.\n남성1: "안녕하세요!"',
        model='gemma', api_key=None, transport=None,
    ))

    assert request.await_count == 2
    assert '개요:' in result['scenes'][0]['prompt']
    assert '안녕하세요!' in result['scenes'][1]['prompt']


def test_scenario_dialogue_accepts_wrapped_cues_and_excludes_visual_labels():
    from ai_video.video_higgsfield_jutsu.python_backend.scenario.response import scenario_dialogue_issues

    cue = {'prompt': '- **여성1**:\n  "첫 문장.\n둘째 문장." [천천히]'}
    visual = {'prompt': '- **화면 문구:** "첫 문장."\n카메라: "정면"'}
    assert not scenario_dialogue_issues([cue, visual], 'some')
    assert not scenario_dialogue_issues([visual], 'none')
    assert scenario_dialogue_issues([cue, visual], 'none')
    assert '씬 [2]' in scenario_dialogue_issues([cue, visual], 'all')



@pytest.mark.parametrize(('scope', 'evidence', 'summary', 'expected_rule'), [
    ('some', '', '남성이 입구에서 손을 흔들며 인사한다.', 'Use no spoken dialogue'),
    ('all', '모든 씬에 대사를 추가해 주세요.', '남성이 입구에서 손을 흔들며 인사한다.', 'Use no spoken dialogue'),
    ('some', '한마디 건네 달라고 한다.', '남성이 한마디 건네 달라고 한다.', 'Include the authorized spoken dialogue'),
    ('all', '씬마다 한마디씩 말한다.', '남성이 씬마다 한마디씩 말한다.', 'Every scene card must contain'),
])
def test_scenario_only_keeps_silent_cards_when_speech_is_not_required(
    monkeypatch, scope, evidence, summary, expected_rule,
):
    def reply(payload):
        return {'output': [{'content': [{'type': 'output_text', 'text': json.dumps(payload)}]}]}

    scenes = [
        {'title': '시작', 'prompt': '남성1이 문을 연다.', 'direction': '고정 샷'},
        {'title': '손인사', 'prompt': '남성1이 손을 흔든다.', 'direction': '미디엄 샷'},
        {'title': '마무리', 'prompt': '남성1이 조용히 미소 짓는다.', 'direction': '클로즈업'},
    ]
    requires_speech = bool(evidence and evidence in summary and scope != 'none')
    repaired = [
        {**scene, 'prompt': scene['prompt'] + f'\n남성1: "대사 {index + 1}"'}
        if scope == 'all' or index == 0 else scene for index, scene in enumerate(scenes)
    ]
    replies = [reply({'scope': scope, 'spokenRequestEvidence': evidence}), reply({'scenes': scenes})]
    if requires_speech:
        replies.append(reply({'scenes': repaired}))
    request = AsyncMock(side_effect=replies)
    monkeypatch.setattr(generation, '_request_cards', request)
    monkeypatch.setattr(generation, 'filter_user_prompts', AsyncMock(return_value={'generationRules': ''}))

    result = asyncio.run(generation.generate_scenario(
        title='인사', summary=summary,
        model='gemma', api_key=None, transport=None,
    ))

    assert result['scenes'] == (repaired if requires_speech else scenes)
    assert request.await_count == (3 if requires_speech else 2)
    assert expected_rule in request.await_args_list[1].args[0]['instructions']


@pytest.mark.parametrize("authored_speech", [False, True])
def test_movie_plan_speech_notes_cannot_authorize_scenario_dialogue(monkeypatch, authored_speech):
    summary = "카페에서 창밖을 보며 미소 짓는다. 내레이션이 있다면 낮고 차분한 톤으로."
    original = '주인공: "오늘은 좋네요."' if authored_speech else "test"
    evidence = original if authored_speech else "내레이션이 있다면 낮고 차분한 톤으로."
    scenes = [
        {"title": f"장면 {n}", "prompt": "주인공이 창밖을 바라본다.", "direction": "고정 구도"}
        for n in range(1, 4)
    ]
    if authored_speech:
        scenes[0]["prompt"] += "\n" + original

    def reply(value):
        return {"output": [{"content": [{"type": "output_text", "text": json.dumps(value)}]}]}

    request = AsyncMock(side_effect=[
        reply({"scope": "some", "spokenRequestEvidence": evidence}),
        reply({"scenes": scenes}),
    ])
    monkeypatch.setattr(generation, "_request_cards", request)
    monkeypatch.setattr(generation, "filter_user_prompts", AsyncMock(return_value={"generationRules": ""}))

    result = asyncio.run(generation.generate_scenario(
        title="카페", summary=summary, dialogue_source=original,
        model="gemma", api_key=None, transport=None,
    ))

    assert result["scenes"] == scenes
    assert request.await_count == 2
    classifier = request.await_args_list[0].args[0]
    scene_generation = request.await_args_list[1].args[0]
    assert json.loads(classifier["input"][0]["content"])["summary"] == original
    assert json.loads(scene_generation["input"][0]["content"])["summary"] == summary
    expected = "Include the authorized spoken dialogue" if authored_speech else "Use no spoken dialogue"
    assert expected in scene_generation["instructions"]


def test_add_conversation_retries_silent_draft_and_single_speaker(monkeypatch):
    def reply(payload):
        return {'output': [{'content': [{'type': 'output_text', 'text': json.dumps(payload)}]}]}

    scenes = [
        {'title': f'장면 {n}', 'direction': '고정 구도', 'prompt': '두 사람이 잔을 든다.'}
        for n in range(1, 4)
    ]
    one_speaker = [{**scenes[0], 'prompt': scenes[0]['prompt'] + '\n남성 1: "고마웠습니다."'}, *scenes[1:]]
    exchange = [{**one_speaker[0], 'prompt': one_speaker[0]['prompt'] + '\n남성 2: "저도 고마웠어요."'}, *scenes[1:]]
    request = AsyncMock(side_effect=[
        reply({'scope': 'some', 'spokenRequestEvidence': '대화 추가'}),
        reply({'scenes': scenes}), reply({'scenes': one_speaker}), reply({'scenes': exchange}),
    ])
    monkeypatch.setattr(generation, '_request_cards', request)
    monkeypatch.setattr(generation, 'filter_user_prompts', AsyncMock(return_value={'generationRules': ''}))
    result = asyncio.run(generation.generate_scenario(
        title='송별회', summary='남자 5인이 송별회를 즐긴다.\n대화 추가',
        model='gemma', api_key=None, transport=None,
    ))
    assert result['scenes'] == exchange
    assert request.await_count == 4
    assert 'at least two distinct speakers' in request.await_args_list[1].args[0]['instructions']
    assert '요청된 대사가 씬에 없습니다' in request.await_args_list[2].args[0]['instructions']
    assert '서로 다른 두 인물' in request.await_args_list[3].args[0]['instructions']



@pytest.mark.parametrize("authored_links", [True, False])
def test_one_character_reference_and_multiple_wearable_references(authored_links):
    from ai_video.video_higgsfield_jutsu.python_backend.assets.asset_object_bindings import resolve_scene_asset_bindings

    subjects = [{"id": "a", "label": "주인공", "kind": "human"}]
    opts = {"duration": 5, "scenarioDirection": {"title": "", "summary": "",
            "scenes": [{"title": "등장", "prompt": "주인공이 걸어온다."}]},
            "prompt": "" if authored_links else "의상: 재킷과 모자"}
    assets = [
        {"id": "portrait", "role": "character", "sourceObjectId": "a"},
        {"id": "jacket", "role": "object", "label": "재킷"},
        {"id": "hat", "role": "object", "label": "모자"},
    ]
    proposed = [{"assetId": key, "objectId": "a", "purpose": "wear", "evidence": "주인공"}
                for key in ("jacket", "hat")] if authored_links else []
    bindings, issues = resolve_scene_asset_bindings(assets, subjects, proposals=proposed, request="주인공")
    assert not issues
    assert [row["purpose"] for row in bindings] == (["cast", "wear", "wear"] if authored_links else ["cast"])
    contract = {
        "duration": 5, "assetBindings": bindings,
        "execution": {"subjects": subjects, "scenes": [{"start": 0, "end": 5}]},
    }
    for provider in ("wan", "replicate_video"):
        result = build_event_delivery(opts, contract, provider=provider, mode="video", assets=assets)
        prompt = result["prompt"]
        assert prompt.count("Image 1: character reference for a.") == 1
        assert prompt.count("Image 2: clothing worn by a") == 1
        assert prompt.count("Image 3: clothing worn by a") == 1
        assert "object reference for 재킷" not in prompt
        assert "object reference for 모자" not in prompt
        assert any("재킷" in row["appearance"].get("clothing", "") and
                   "모자" in row["appearance"].get("clothing", "")
                   for row in result["appearanceTimeline"]["states"])


@pytest.mark.parametrize('provider', ['wan', 'replicate_video', 'seedance'])
def test_prop_control_detail_is_preserved_in_video_without_a_previs_press_track(provider):
    body = '남성이 오른손에 스마트폰을 든 채 앉아 있다. 스마트폰의 버튼을 누르자 화면이 바뀐다.'
    options = {'duration': 5, 'scenarioDirection': {'title': '전환', 'summary': '',
               'scenes': [{'title': '조작', 'prompt': body, 'direction': '정면 구도'}]}}
    execution = {'scenes': [{'start': 0, 'end': 5}], 'tracks': [],
                 'subjects': [{'id': 'actor', 'label': '남성', 'kind': 'human'},
                              {'id': 'phone', 'label': '스마트폰', 'kind': 'prop'}]}
    result = build_event_delivery(options, {'execution': execution}, provider=provider, mode='video')
    assert '스마트폰의 버튼을 누르자 화면이 바뀐다.' in result['prompt']
