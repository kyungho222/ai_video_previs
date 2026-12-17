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
    assert job["scenePrompt"].count("건넨 뒤 얼굴을 비춘다.") == 1
    assert job["scenePrompt"].count('"여기 있어."') == 1
    assert job["scenarioSourceCards"][0]["range"] is None
    assert job["scenePrompt"].endswith("역광 유지")
    assert store.create.call_args.args[2] == 15
    assert "건넨 뒤" not in sessions.scenario_prompt(record)

@pytest.mark.parametrize(("summary", "scope", "draft_spoken", "repaired_spoken", "last_spoken"), [
    ("둘이 눈을 마주치고 손만 흔들며 지나간다.", "none", (), None, None),
    ("휴대폰에 메시지를 입력하고 화면에 문구만 표시한다.", "none", (0,), (), None),
    ("잔을 건넨 사람이 먼저 한마디 하고 상대가 답한다.", "some", (), (1,), None),
    ("장면이 바뀔 때마다 두 사람이 서로 말을 건넨다.", "all", (0,), (0, 1, 2), None),
    ("남성1이 '천천히 가요'라고 말한다.", "some", (0,), None, None),
    ("마지막 손인사에 '천천히 가요'라고 말한다.", "some", (0, 1, 2), (2,), None),
    ("마지막에 두 사람이 말을 주고받는다.", "some", (), (), ()),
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

    replies = [response({'scope': scope, 'allowRepeatedDialogue': False}), response(cards(draft_spoken))]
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

    if scope == 'some' and last_spoken == ():
        with pytest.raises(RuntimeError, match='대사가 사용자 요청과 일치하지 않습니다'):
            generate()
    else:
        result = generate()
        expected = replies[-1]
        expected = json.loads(expected['output'][0]['content'][0]['text'])['scenes']
        expected = [index for index, scene in enumerate(expected) if '남성1:' in scene['prompt']]
        assert [index for index, scene in enumerate(result['scenes']) if '남성1:' in scene['prompt']] == list(expected)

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
