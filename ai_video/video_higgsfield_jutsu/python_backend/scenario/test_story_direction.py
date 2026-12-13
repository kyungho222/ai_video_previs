import asyncio
import json
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import FastAPI

from . import generation, routes
from .contract import resolve_scenario_duration, validate_draft_cards
from .response import normalize_scenario_response


def provider_result(data):
    return {"output": [{"content": [{"type": "output_text", "text": json.dumps(data)}]}]}


def test_minimum_three_cards_preserve_story_order_and_direction():
    card = {"title": "Arrival", "prompt": 'He enters.\nAna: "Keep  both spaces."\nHe waves.',
            "direction": "Pan with his entrance."}
    cards = [card, {"title": "Look", "prompt": "She looks up.", "direction": "Stay wide."},
             {"title": "Exit", "prompt": "He leaves.", "direction": "Hold the shot."}]
    for count in (0, 1, 2):
        with pytest.raises(RuntimeError, match="최소 3개"):
            normalize_scenario_response(provider_result({"scenes": cards[:count]}), title="Film",
                                        summary="Synopsis", duration=15, request_id="fixture")
    result = normalize_scenario_response(provider_result({"scenes": cards}), title="Film", summary="Synopsis",
                                         duration=15, request_id="fixture")
    assert result == cards
    assert resolve_scenario_duration({}, "Story only") is None
    assert resolve_scenario_duration({}, "Video length: 12 seconds") == 12


def test_story_accepts_partial_user_windows_and_rejects_invented_direction():
    card = {"title": "Cue", "prompt": 'Ana: "Wait 8 seconds."', "direction": "Hold at 3–5 seconds."}
    args = dict(title="Cue", summary="Hold 3~5초.", duration=12, request_id="fixture")
    tail = [{"title": "Pause", "prompt": "Ana waits.", "direction": "Stay wide."},
            {"title": "Exit", "prompt": "Ana leaves.", "direction": "Hold."}]
    assert normalize_scenario_response(provider_result({"scenes": [card, *tail]}), **args) == [card, *tail]
    wrong = {**card, "direction": "Hold 0–12초."}
    with pytest.raises(RuntimeError):
        normalize_scenario_response(provider_result({"scenes": [wrong, *tail]}), **args)


def test_direction_generation_only_changes_targets(monkeypatch):
    scenes = [{"title": "First", "prompt": "She waits.", "direction": "Wide."},
              {"title": "Next", "prompt": 'She says "Ready."'}]
    admit = AsyncMock(return_value={"generationRules": ""})
    request = AsyncMock(return_value=provider_result({"directions": [{"sceneIndex": 1, "direction": "Hold close."}]}))
    monkeypatch.setattr(generation, "filter_user_prompts", admit)
    monkeypatch.setattr(generation, "_request_cards", request)
    args = dict(scenes=scenes, indexes=[1], title="", summary="", duration=None, model="fixture", api_key=None,
                transport=None, usage_sink=None, content_filter_enabled=True)
    result = asyncio.run(generation.generate_directions(**args))
    assert result == [scenes[0], {**scenes[1], "direction": "Hold close."}]
    assert "direction" not in scenes[1]
    assert request.await_count == 1
    request.return_value = provider_result({"directions": [{"sceneIndex": 0, "direction": "Wrong card."}]})
    with pytest.raises(RuntimeError):
        asyncio.run(generation.generate_directions(**args))


def test_direction_http_edit_and_validation(monkeypatch):
    cards = [{"title": "A", "prompt": "She waves."}, {"title": "B", "prompt": "He nods."}]
    record = {"title": "Draft", "summary": "", "scenes": cards}
    sid = "test-session"
    sessions = SimpleNamespace(get=lambda _: deepcopy(record), save=lambda item, _: record.update(item))
    service = SimpleNamespace(config={"PREVIS_STORAGE_MODE": "local-files"}, scenarios=sessions, transport=None, slots=asyncio.Semaphore(1),
                              default_model="test", chat_models=["test"])
    monkeypatch.setattr(routes, "effective_chat_model", lambda *_: "test")
    usage = SimpleNamespace(capture=lambda _: None, finish=lambda _: None, annotate_result=lambda _: None)
    monkeypatch.setattr(routes, "begin_scenario_usage", AsyncMock(return_value=usage))
    async def scoped_generate(**kwargs):
        assert routes.openai_accounts.account_db_name == "dev_user"
        assert kwargs["content_filter_enabled"] is False
        kwargs["usage_sink"]({"id": "provider-receipt"})
        return [cards[0], {**cards[1], "direction": "Slow nod."}]
    generate = AsyncMock(side_effect=scoped_generate)
    monkeypatch.setattr(routes, "generate_directions", generate)
    app = FastAPI()
    app.include_router(routes.create_shortform_router(service))

    async def run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://localhost") as http:
            path = "/api/shortform/scenario"
            for bad in ([0, 0], [True], [2], [], None):
                assert (await http.post(path + "/directions", json={"scenes": cards, "sceneIndexes": bad})).status_code == 400
            response = await http.post(path + "/directions", json={"scenes": cards, "sceneIndexes": [1],
                "db_name": "dev_user", "contentFilterEnabled": False})
            assert response.status_code == 200, response.text
            assert sessions.get(sid)["scenes"] == cards
            updated = {"title": "Renamed", "summary": "New summary", **response.json()}
            assert (await http.put(path + "/" + sid, json=updated)).status_code == 200
            assert sessions.get(sid) == updated
    asyncio.run(run())
    assert generate.await_count == 1
    with pytest.raises(ValueError):
        validate_draft_cards([{**cards[0], "direction": 0}])
