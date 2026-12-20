"""Movie workspaces reuse existing video results and keep edit versions separate."""
import asyncio
import json
from io import BytesIO
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw

from ai_video.video_higgsfield_jutsu.python_backend import movie, movie_planning, movie_storyboard
from ai_video.video_higgsfield_jutsu.python_backend.movie_jobs import CLIP_HEADER, PROJECT_JOB_HEADER, track_movie_job
from ai_video.video_higgsfield_jutsu.python_backend.movie_production import (
    movie_clip_context, movie_scenario_context, production_cast, project_asset_bindings, project_look,
)
from ai_video.video_higgsfield_jutsu.python_backend.video.guides import prepare_storyboard_opening
from ai_video.video_higgsfield_jutsu.python_backend.video.replicate import HappyWanAdapter


@pytest.fixture
def workspace(tmp_path):
    app = FastAPI()
    source = tmp_path / "source.mp4"
    jobs = {}
    source.write_bytes(b"original")
    manager = SimpleNamespace(
        root=tmp_path, store=jobs, result_asset=lambda job: {"key": job["id"]},
        assets=SimpleNamespace(get=lambda _: (
            {"sourceKind": "shared_stylesheet", "stylesheet": {"id": 51},
             "role": "character", "label": "Lead"}, source)),
    )
    service = SimpleNamespace(archive=SimpleNamespace(path=lambda key: source), config={},
                              slots=asyncio.Semaphore(1), transport=None)
    app.include_router(movie.create_movie_router(service, manager))
    return TestClient(app), jobs


def timeline_clips(jobs):
    clips = []
    for _ in range(4):
        key = str(uuid4())
        jobs[key] = {"id": key, "state": "completed"}
        clips.append({"selected": key, "frames": 360, "inFrame": 0, "planVersion": 1,
                      "attempts": [{"videoId": key, "state": "completed", "planVersion": 1}]})
    return clips


def test_movie_project_revision_and_render_cache(workspace, monkeypatch):
    client, jobs = workspace
    project = client.post("/api/movies").json()
    endpoint = "/api/movies/" + project["id"]
    assert project["document"]["model"] == "replicate_video/alibaba/happywan"
    assert client.get(endpoint).json()["document"]["model"] == project["document"]["model"]
    project["document"]["clips"] = timeline_clips(jobs)
    assert client.put(endpoint, json=project).status_code == 200
    assert client.put(endpoint, json=project).status_code == 409
    assert client.get(endpoint).json()["revision"] == 1

    calls = []

    def render(sources, aspect, output):
        calls.append((sources, aspect))
        output.parent.mkdir(parents=True)
        output.write_bytes(b"film")

    monkeypatch.setattr(movie, "render_movie", render)
    response = client.post(endpoint + "/render")
    assert response.status_code == 200
    assert client.post(endpoint + "/render").json() == response.json()
    assert len(calls) == 1
    assert [item[2] for item in calls[0][0]] == [360] * 4
    assert client.get(response.json()["url"]).content == b"film"
    assert client.get(endpoint).json()["export"] == response.json()
    history = client.get(endpoint + "/history").json()
    assert [(row["revision"], row["action"]) for row in history["revisions"]] == [(1, "editing"), (0, "created")]
    assert history["exports"][0]["url"] == response.json()["url"]
    assert history["exports"][0]["revision"] == 1


def test_movie_history_keeps_old_snapshots_and_paginates(workspace):
    client, _ = workspace
    project = client.post("/api/movies").json()
    endpoint = "/api/movies/" + project["id"]
    other = client.post("/api/movies").json()
    for index in range(1, 22):
        project["document"]["title"] = f"Version {index}"
        project = client.put(endpoint, json=project).json()
    first = client.get(endpoint + "/history").json()
    assert len(first["revisions"]) == 20
    assert first["revisions"][0]["title"] == "Version 21"
    assert first["nextBefore"] == 2
    older = client.get(endpoint + "/history", params={"before": first["nextBefore"]}).json()
    assert [row["revision"] for row in older["revisions"]] == [1, 0]
    assert client.get(endpoint + "/history/1").json()["document"]["title"] == "Version 1"
    assert client.get(f"/api/movies/{other['id']}/history/1").status_code == 404


def test_movie_project_job_aggregates_existing_children_and_failed_operations(workspace):
    client, jobs = workspace
    project = client.post("/api/movies").json()
    root = project["jobId"]
    endpoint = f"/api/movies/{root}"
    assert root == project["id"]
    assert client.post(endpoint + "/plan", json={}).status_code == 422
    project["document"]["scenarioJobId"] = str(uuid4())
    project["document"]["clips"] = timeline_clips(jobs)
    assert client.put(endpoint, json=project).json()["jobId"] == root
    status = client.get(endpoint + "/jobs").json()
    assert status["jobId"] == root
    assert status["jobs"][0]["stage"] == "plan"
    assert status["jobs"][0]["state"] == "failed"
    assert status["jobs"][0]["httpStatus"] == 422
    assert [job["childJobId"] for job in status["jobs"] if job["stage"] == "scenario"] == [
        project["document"]["scenarioJobId"],
    ]
    assert {job["childJobId"] for job in status["jobs"] if job["stage"] == "video"} == set(jobs)
    other = client.post("/api/movies").json()
    assert client.get(f"/api/movies/{other['jobId']}/jobs").json()["jobs"] == []


def test_project_cast_links_by_unique_role_and_repairs_reversed_clip_bindings():
    cast = production_cast({
        "planStatus": "confirmed",
        "plan": {"characters": [
            {"id": "a", "name": "민아", "role": "여주인공", "appearance": "낡은 외투를 걸치고 있다.", "assetId": None},
            {"id": "b", "name": "민수", "role": "남주인공", "appearance": "깔끔한 셔츠 차림. 침착한 표정", "assetId": None},
        ]},
        "assets": [{"id": "m", "role": "character", "label": "20대 남자"},
                   {"id": "f", "role": "character", "label": "20대 여자"}],
    })
    assert [row["assetId"] for row in cast] == ["f", "m"]
    assert [row["wardrobe"] for row in cast] == ["낡은 외투를 걸치고 있다", "깔끔한 셔츠 차림"]
    subjects = [{"id": "person1", "kind": "human", "label": "민수 (Minsu)"},
                {"id": "person2", "kind": "human", "label": "민아"}]
    old = [{"assetId": "f", "objectId": "person1", "purpose": "cast"},
           {"assetId": "m", "objectId": "person2", "purpose": "cast"},
           {"assetId": "bag", "objectId": "bag", "purpose": "prop"}]
    bindings = project_asset_bindings({"cast": cast}, subjects, old)
    assert {row["assetId"]: row["objectId"] for row in bindings} == {"f": "person2", "m": "person1", "bag": "bag"}


def test_project_cut_uses_previous_visual_context_and_shares_storyboard_defaults(tmp_path):
    projects = movie.MovieProjects(tmp_path / "runtime" / "movie")
    project = projects.create()
    first, second = str(uuid4()), str(uuid4())
    document = project["document"]
    document["plan"] = example_plan()
    document["plan"]["characters"] = [{
        "id": "a", "name": "하람", "role": "여성", "appearance": "짧은 머리", "wardrobe": "작업복",
        "personality": "침착함", "relationships": "", "motivation": "준비", "emotionalArc": "평온",
        "assetId": None, "voiceAssetId": None,
    }]
    document["scenes"] = [
        {"title": "입구", "prompt": '하람이 문을 열고 들어온다. "이전 대사"'},
        {"title": "안쪽", "prompt": "하람이 멈추고 주위를 본다."},
    ]
    document["clips"] = [
        {"id": first, "transition": "cut", "storyboardFrame": {"index": 0}},
        {"id": second, "transition": "cut", "storyboardFrame": {"index": 1}},
    ]
    saved = projects.save(project["id"], {**project, "confirmPlan": True})
    def request(clip_id):
        return Request({"type": "http", "headers": [
            (PROJECT_JOB_HEADER.lower().encode(), project["id"].encode()),
            (CLIP_HEADER.lower().encode(), clip_id.encode()),
        ]})
    look = project_look(saved["document"])
    start, next_cut = [movie_clip_context(request(clip_id), tmp_path) for clip_id in (first, second)]
    assert start["lookSha256"] == next_cut["lookSha256"]
    assert start["cast"] == next_cut["cast"] == look["cast"]
    assert start["previousVisual"] == ""
    assert next_cut["previousVisual"] == "하람이 문을 열고 들어온다."
    grid = movie_storyboard.storyboard_grid(2, "16:9")
    board_prompt = movie_storyboard.storyboard_request(document["scenes"], [], grid, "16:9", look)["prompt"]
    assert "작업복" in board_prompt and "one camera view of the opening instant" in board_prompt


def test_movie_job_follows_video_store_after_submission(workspace, tmp_path):
    client, video_store = workspace
    project = client.post("/api/movies").json()
    child, clip = str(uuid4()), str(uuid4())

    @client.app.post("/tracked-video")
    @track_movie_job("video", service=SimpleNamespace(root=tmp_path))
    async def submit_video(request: Request):
        return {"id": child, "state": "queued"}

    assert client.post("/tracked-video").status_code == 200
    list_url = f"/api/movies/{project['id']}/jobs"
    assert client.get(list_url).json()["jobs"] == []
    headers = {PROJECT_JOB_HEADER: project["jobId"], CLIP_HEADER: clip}
    assert client.post("/tracked-video", headers=headers).json()["id"] == child
    operation = client.get(list_url).json()["jobs"][0]
    assert (operation["clipId"], operation["childJobId"], operation["state"]) == (clip, child, "queued")
    video_store[child] = {"state": "completed"}
    completed = client.get(list_url).json()["jobs"][0]
    assert completed["operationId"] == operation["operationId"]
    assert completed["state"] == "completed"
    del video_store[child]
    assert client.get(list_url).json()["jobs"][0]["state"] == "completed"


def test_movie_rejects_stale_continuity_and_untrimmed_duration():
    clips = timeline_clips({})
    first, second = clips[:2]
    first["observedOut"] = "인물이 잔을 들고 서 있다."
    second["transition"] = "continuous"
    second["attempts"][0].update(previousVideo=first["selected"], previousState=first["observedOut"], previousEnd=360)
    assert len(movie.timeline({"clips": clips})) == 4
    first["inFrame"] = 12
    with pytest.raises(movie.HTTPException, match="종료 상태"):
        movie.timeline({"clips": clips})
    first["inFrame"] = 0
    second["frames"] -= 1
    with pytest.raises(movie.HTTPException, match="60초"):
        movie.timeline({"clips": clips})
    second["frames"] += 1
    second["planVersion"] += 1
    with pytest.raises(movie.HTTPException, match="현재 계획"):
        movie.timeline({"clips": clips})


def test_movie_skips_excluded_versions_without_breaking_included_continuity():
    clips = timeline_clips({})
    first, second = clips[:2]
    first["observedOut"] = "잔을 들고 있다."
    second["transition"] = "continuous"
    second["attempts"][0].update(
        previousVideo=first["selected"], previousState=first["observedOut"], previousEnd=360,
    )
    alternative = {"excludedFromEdit": True, "frames": 360}
    items = movie.timeline({"clips": [first, alternative, *clips[1:]]})
    assert [item[0] for item in items] == [clip["selected"] for clip in clips]


def example_plan():
    return {
        "title": "산책", "targetDuration": 60, "genres": ["드라마"], "visualStyle": "실사",
        "aspectRatio": "16:9", "theme": "재회", "mood": "따뜻함",
        "logline": "두 친구가 다시 만난다.", "planningIntent": "오래된 친구 사이의 편안함을 보여 준다.",
        "synopsis": "친구들이 만나 함께 산책한다.",
        "characters": [], "locations": [], "props": [],
        "storyBeats": [
            {"id": "b1", "order": 1, "title": "Meeting", "type": "Introduction",
             "estimatedDuration": 22, "description": "두 친구가 만난다.", "characterIds": [], "locationId": None,
             "propIds": [], "startEmotion": "Uneasy", "endEmotion": "따뜻함", "cause": "",
             "nextCondition": "They decide to walk."},
            {"id": "b2", "order": 2, "title": "Walking", "type": "Resolution",
             "estimatedDuration": 38, "description": "두 친구가 산책한다.", "characterIds": [],
             "locationId": None, "propIds": [], "startEmotion": "따뜻함", "endEmotion": "Calm",
             "cause": "They agreed to walk.", "nextCondition": ""},
        ],
        "emotionFlow": ["Uneasy", "따뜻함", "Calm"],
        "audioDirection": {"dialogueStyle": "무대사", "silence": "중간의 침묵을 유지한다.", "ambience": "공원 소리",
                           "effects": "발걸음 소리", "musicMood": "따뜻함", "musicArc": "서서히 잦아든다."},
    }


def test_confirmed_cast_and_wearables_reach_scenario_request(tmp_path, monkeypatch):
    from ai_video.video_higgsfield_jutsu.python_backend.scenario import generation

    projects = movie.MovieProjects(tmp_path / "runtime" / "movie")
    project = projects.create()
    document = project["document"]
    document["plan"] = example_plan()
    document["plan"]["characters"] = [
        {"id": "lead", "name": "하람", "role": "여주인공", "appearance": "재킷을 입고 있다.",
         "wardrobeAssetIds": ["coat", "shoes"], "personality": "침착함", "relationships": "",
         "motivation": "준비", "emotionalArc": "평온", "assetId": None, "voiceAssetId": None},
    ]
    document["plan"]["locations"] = [
        {"id": "park", "name": "공원", "features": "산책길", "timeOfDay": "낮", "season": "가을",
         "weather": "맑음", "mood": "조용함", "narrativeRole": "산책 장소", "assetId": "park-photo"},
        {"id": "home", "name": "집", "features": "거실", "timeOfDay": "낮", "season": "가을",
         "weather": "맑음", "mood": "조용함", "narrativeRole": "출발 장소", "assetId": "home-photo"},
    ]
    document["assets"] = [
        {"id": "park-photo", "role": "background", "label": "공원"},
        {"id": "home-photo", "role": "background", "label": "집"},
        {"id": "portrait", "role": "character", "label": "여성"},
        {"id": "coat", "role": "object", "label": "재킷"},
        {"id": "shoes", "role": "object", "label": "운동화"},
    ]
    saved = projects.save(project["id"], {**project, "confirmPlan": True})
    assert saved["document"]["plan"]["characters"][0]["assetId"] == "portrait"
    request = Request({"type": "http", "headers": [(PROJECT_JOB_HEADER.lower().encode(), project["id"].encode())]})
    context = movie_scenario_context(request, SimpleNamespace(root=tmp_path))
    context.pop("dialogueSource")
    assert context["characterCount"] == 1
    assert context["cast"][0]["wardrobeAssetIds"] == ["coat", "shoes"]

    async def allow(*args, **kwargs):
        return {"generationRules": []}

    calls = []
    async def request_cards(body, *args):
        source = json.loads(body["input"][0]["content"])
        calls.append(source)
        if len(calls) == 1:
            assert "confirmedProduction" not in source
            return {"scope": "none"}
        assert source["confirmedProduction"] == context
        cards = [
            {"title": "준비", "prompt": "하람이 재킷을 여민다.", "direction": "중경.",
             "characterIds": ["invented" if len(calls) == 2 else "lead"], "locationId": "park", "durationSeconds": 8,
             "openingState": "하람이 서 있다.", "endingState": "하람이 재킷을 여민다.", "storyTransition": "cut"},
            {"title": "길", "prompt": "빈 산책로에 바람이 분다.", "direction": "와이드.", "characterIds": [],
             "locationId": "park", "durationSeconds": 10,
             "openingState": "길이 비어 있다.", "endingState": "길에 바람이 분다.", "storyTransition": "cut"},
            {"title": "출발", "prompt": "하람이 산책을 시작한다.", "direction": "미디엄.", "characterIds": ["lead"],
             "locationId": "park", "durationSeconds": 12,
             "openingState": "바람이 부는 길에 하람이 등장한다.", "endingState": "하람이 걷는다.", "storyTransition": "continue"},
        ]
        return {"scenes": cards}

    monkeypatch.setattr(generation, "filter_user_prompts", allow)
    monkeypatch.setattr(generation, "_request_cards", request_cards)
    monkeypatch.setattr(generation, "model_object", lambda payload: payload)
    from ai_video.video_higgsfield_jutsu.python_backend.scenario import response
    monkeypatch.setattr(response, "model_object", lambda payload: payload)
    result = asyncio.run(generation.generate_scenario(
        title="산책", summary="하람이 산책을 한다.", model="gemma", api_key=None, transport=None,
        movie_context=context, dialogue_source="", duration=30,
    ))
    assert [scene["durationSeconds"] for scene in result["scenes"]] == [8, 10, 12]
    assert result["scenes"][2]["storyTransition"] == "continue"
    assert result["scenes"][1]["endingState"] == "길에 바람이 분다."
    assert [scene["characterIds"] for scene in result["scenes"]] == [["lead"], [], ["lead"]]
    assert [scene["locationId"] for scene in result["scenes"]] == ["park"] * 3
    assert len(calls) == 3
    clip_id = str(uuid4())
    linked_id = str(uuid4())
    saved["document"]["scenarioJobId"] = "scenario-test"
    saved["document"]["scenes"] = result["scenes"]
    saved["document"]["clips"] = [
        {"id": clip_id, "sceneIndex": 0, **result["scenes"][0]},
        {"id": linked_id, "sceneIndex": 2, "scenarioJobId": "scenario-test",
         "precedingSceneEnd": result["scenes"][1]["endingState"], **result["scenes"][2]},
    ]
    projects.save(project["id"], saved)
    linked_request = Request({"type": "http", "headers": [
        (PROJECT_JOB_HEADER.lower().encode(), project["id"].encode()),
        (CLIP_HEADER.lower().encode(), linked_id.encode()),
    ]})
    linked = movie_clip_context(linked_request, tmp_path)
    assert (linked["projectId"], linked["clipId"], linked["scenarioJobId"], linked["sceneIndex"]) == (
        project["id"], linked_id, "scenario-test", 2,
    )
    assert linked["previousVisual"] == "길에 바람이 분다."
    from ai_video.video_higgsfield_jutsu.python_backend.movie_production import movie_continuity_direction

    assert "Begin in the preceding scene's ending state" in movie_continuity_direction(linked)
    clip_request = Request({"type": "http", "headers": [
        (PROJECT_JOB_HEADER.lower().encode(), project["id"].encode()),
        (CLIP_HEADER.lower().encode(), clip_id.encode()),
    ]})
    clip = movie_clip_context(clip_request, tmp_path)
    assert clip["excludedAssetIds"] == ["home-photo"]
    from ai_video.video_higgsfield_jutsu.python_backend.scene.object_union import build_object_registry, normalize_previs_cast

    fixed = normalize_previs_cast(clip["cast"])
    registry = build_object_registry("남자와 여자가 벤치 옆에서 기다린다.", confirmed_cast=fixed,
                                     fixed_cast=clip["sceneCastConfirmed"])
    assert [row["label"] for row in registry["objects"] if row["kind"] == "human"] == ["하람"]
    assert any(row["kind"] == "prop" for row in registry["objects"])
    empty = build_object_registry("여성이 화면 밖에 있다.", fixed_cast=True)
    assert all(row["kind"] != "human" for row in empty["objects"])
    bindings = project_asset_bindings(clip, [{"id": "lead", "kind": "human", "label": "하람"}], [])
    assert {row["assetId"]: row["purpose"] for row in bindings} == {
        "portrait": "cast", "coat": "wear", "shoes": "wear", "park-photo": "environment",
    }


def test_movie_plan_uses_only_gemma_and_supports_partial_changes(workspace, monkeypatch):
    client, _ = workspace
    project = client.post("/api/movies").json()
    endpoint = "/api/movies/" + project["id"]
    brief = "Two friends reunite in a park."
    result = example_plan()

    async def filter_prompts(title, input_brief, *options, **kwargs):
        assert title == "" and input_brief == brief
        return {"generationRules": ""}

    async def respond(_http, _key, path, body, _emit, **kwargs):
        assert path == "responses"
        assert body["model"] == "gemma4-26b-a4b-it"
        assert kwargs["allow_fallback"] is False
        assert body["text"]["format"]["name"] == "movie_plan"
        assert "한국어" in body["instructions"]
        source = json.loads(body["input"][0]["content"])
        assert source["brief"] == brief and source["options"]["targetDuration"] == 60
        if source.get("regenerate"):
            assert source["regenerate"] == ["audioDirection"]
            payload = {"audioDirection": {**result["audioDirection"], "effects": "효과음 없음"}}
        else:
            assert source["options"]["aspectRatio"] == "9:16"
            assert source["options"]["genre"] == "Drama"
            payload = result
        return {"status": "completed", "output": [{"content": [
            {"type": "output_text", "text": json.dumps(payload)}
        ]}]}

    monkeypatch.setattr(movie_planning, "filter_user_prompts", filter_prompts)
    monkeypatch.setattr(movie_planning, "request_openai", respond)
    assert client.post(endpoint + "/plan", json={"brief": " "}).status_code == 422
    project["document"]["planOptions"] = {"aspectRatio": "9:16", "genre": "Drama"}
    project = client.put(endpoint, json=project).json()
    response = client.post(endpoint + "/plan", json={"brief": brief, "model": "other"})
    assert response.status_code == 200
    plan = response.json()["plan"]
    assert plan["aspectRatio"] == "9:16" and plan["title"] == "산책"
    assert plan["genres"] == ["드라마"]
    result["logline"] = "Two friends reunite."
    rejected = client.post(endpoint + "/plan", json={"brief": brief})
    assert rejected.status_code == 502 and "한국어" in rejected.json()["detail"]
    result["logline"] = plan["logline"]
    assert client.get(endpoint).json()["document"]["summary"] == ""
    project["document"].update(plan=plan, brief=brief)
    project = client.put(endpoint, json=project).json()
    assert project["document"]["planStatus"] == "draft"
    response = client.post(endpoint + "/plan", json={"brief": brief, "group": "audio"})
    revised = response.json()["plan"]
    assert revised["storyBeats"] == plan["storyBeats"]
    assert revised["audioDirection"]["effects"] == "효과음 없음"
    project["document"]["plan"] = revised
    confirmed = client.put(endpoint, json={**project, "confirmPlan": True})
    assert confirmed.status_code == 200
    confirmed_doc = confirmed.json()["document"]
    assert confirmed_doc["planStatus"] == "confirmed"
    assert confirmed_doc["planVersion"] == project["document"]["planVersion"] + 1
    assert revised["synopsis"] in confirmed_doc["summary"]
    assert confirmed_doc["scenarioDialogueSource"] == brief
    edited = confirmed.json()
    edited["document"]["brief"] = "다른 아이디어"
    saved = client.put(endpoint, json=edited).json()["document"]
    assert saved["scenarioDialogueSource"] == brief
    assert saved["planStatus"] == "draft"
    assert confirmed_doc["scenes"] == confirmed_doc["clips"] == []


@pytest.mark.parametrize("invalid_field", ["time", "order", "reference", "schema"])
def test_movie_project_rejects_inconsistent_plan(workspace, invalid_field):
    client, _ = workspace
    project = client.post("/api/movies").json()
    plan = example_plan()
    if invalid_field == "time":
        plan["storyBeats"][1]["estimatedDuration"] = 37
    elif invalid_field == "order":
        plan["storyBeats"][1]["order"] = 1
    elif invalid_field == "reference":
        plan["storyBeats"][0]["characterIds"] = ["unknown"]
    else:
        plan["dialogue"] = "Extra field"
    project["document"]["plan"] = plan
    assert client.put("/api/movies/" + project["id"], json=project).status_code == 422


def test_movie_asset_snapshot_preserves_stylesheet_identity(workspace):
    client, _ = workspace
    asset_id = str(uuid4())
    response = client.post("/api/movies/assets/resolve", json={"ids": [asset_id, asset_id]})
    assert response.status_code == 200
    [asset] = response.json()
    assert asset["id"] == asset_id
    assert asset["stylesheetId"] == 51
    assert asset["role"] == "character"
    assert len(asset["sha256"]) == 64


def test_storyboard_generates_one_sheet_and_routes_exact_first_frame(workspace, monkeypatch, tmp_path):
    client, _ = workspace
    project = client.post("/api/movies").json()
    endpoint = "/api/movies/" + project["id"]
    project["document"]["scenes"] = [
        {"title": f"장면 {index}", "prompt": f"장면 {index}의 첫 순간", "direction": ""}
        for index in range(1, 6)
    ]
    saved = client.put(endpoint, json=project)
    assert saved.status_code == 200
    current_look = saved.json()["lookSha256"]
    assert client.get(endpoint).json()["lookSha256"] == current_look
    palette = ["red", "green", "blue", "yellow", "white"]
    calls = []
    grid = movie_storyboard.storyboard_grid(len(palette), "16:9")

    class FakeEditor:
        def __init__(self, *args, **kwargs):
            pass

        async def __call__(self, body):
            calls.append(body)
            image = Image.new("RGB", grid["canvas"])
            draw = ImageDraw.Draw(image)
            for box, color in zip(grid["boxes"], palette):
                draw.rectangle((box[0], box[1], box[2] - 1, box[3] - 1), fill=color)
            return movie_storyboard.png_bytes(image)

    monkeypatch.setattr(movie_storyboard, "OpenAIGuideImageEditor", FakeEditor)
    response = client.post(endpoint + "/storyboard")
    assert response.status_code == 200, response.text
    board = response.json()
    assert board["lookSha256"] == current_look
    assert len(calls) == 1 and calls[0]["n"] == 1
    assert len(calls[0]["images"]) == 1
    assert len(board["frames"]) == len(palette)
    board_url = endpoint + "/storyboard/" + board["id"]
    assert client.get(board_url + "/sheet").status_code == 200

    dimensions = set()
    for index, color in enumerate(palette):
        frame = client.get(f"{board_url}/frames/{index}")
        assert frame.status_code == 200
        with Image.open(BytesIO(frame.content)) as image:
            dimensions.add(image.size)
            assert image.getpixel((0, 0)) == Image.new("RGB", (1, 1), color).getpixel((0, 0))
    assert len(dimensions) == 1
    width, height = dimensions.pop()
    assert width * 9 == height * 16
    assert client.get(f"{board_url}/frames/{len(palette)}").status_code == 404

    tracked = []
    manager = SimpleNamespace(root=tmp_path, service=SimpleNamespace(archive=SimpleNamespace(
        safe_path=lambda path: tmp_path / path, track=lambda *args, **kwargs: tracked.append(args))))
    target = tmp_path / "guides"
    link = {"projectId": project["id"], "boardId": board["id"], **board["frames"][2]}
    bundle = prepare_storyboard_opening(manager, {"id": "video", "created": 0,
                                                   "options": {"storyboardFrame": link}}, target)
    assert bundle["guides"][0]["time"] == 0
    assert bundle["guides"][0]["status"] == "user_selected"
    assert tracked and (target / "spatial-0.png").read_bytes() == client.get(f"{board_url}/frames/2").content
    adapter = HappyWanAdapter("test")
    payloads = []
    async def submit(payload):
        payloads.append(payload)
        return "provider-job"
    monkeypatch.setattr(adapter, "_submit_prediction", submit)
    assert asyncio.run(adapter.submit(
        None, "Describe the scene.", 15, "720P", "global", reference_mode="spatial",
        spatial_input="first_frame", guide_frames=[{"url": "chosen-frame"}], ratio="16:9",
    )) == "provider-job"
    assert payloads[0]["first_frame_image"] == "chosen-frame"
    assert "reference_videos" not in payloads[0] and "reference_images" not in payloads[0]
