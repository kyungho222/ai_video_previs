import asyncio
import json
from copy import deepcopy
from types import SimpleNamespace

import pytest

import httpx

from ai_video.video_higgsfield_jutsu.python_backend.video import results, segments, workflow
from ai_video.video_higgsfield_jutsu.python_backend.video.camera_mp4 import uses_camera_staging
from ai_video.video_higgsfield_jutsu.python_backend.video.models import resolve_video_model, video_adapters, video_model_adapters
from ai_video.video_higgsfield_jutsu.python_backend.video.preparation import selected_delivery_preflight
from ai_video.video_higgsfield_jutsu.python_backend.video.replicate import HailuoAdapter
from ai_video.video_higgsfield_jutsu.python_backend.video.seedance_assembly import uses_seedance_user_template


@pytest.mark.parametrize(
    "replicate, duration, resolution, expected",
    [
        (True, None, None, "alibaba/happywan"),
        (True, 15, "768P", "wan3.0-video"),
        (True, 30, None, "alibaba/happywan"),
        (True, 30, "768P", "wan3.0-video"),
        (True, 45, None, "alibaba/happywan"),
        (True, 3, None, "alibaba/happywan"),
        (True, 15, "480P", "alibaba/happywan"),
        (False, 15, None, "wan3.0-video"),
    ],
)
def test_default_video_model_prefers_happywan_for_supported_requests(replicate, duration, resolution, expected):
    from ai_video.video_higgsfield_jutsu.python_backend.video.models import default_video_adapter

    config = {"REPLICATE_API_TOKEN": "test" if replicate else None, "DASHSCOPE_API_KEY": "test"}
    adapters = video_adapters(config)
    models = video_model_adapters(adapters)

    selected = default_video_adapter(adapters, models, duration=duration, resolution=resolution)
    assert selected.capabilities.model == expected


def test_hailuo_accepts_long_jobs_but_rejects_oversized_provider_clips():
    from ai_video.video_higgsfield_jutsu.python_backend.video.errors import VideoError
    from ai_video.video_higgsfield_jutsu.python_backend.video.models import validate_video_input

    adapter = HailuoAdapter("token")
    validate_video_input(adapter, "video", "references", 30, "768P", "global", 0, sequence=True)
    with pytest.raises(VideoError, match="15초"):
        validate_video_input(adapter, "video", "references", 30, "768P", "global", 0)


def test_configured_hailuo_requests_select_hailuo_first():
    adapters = video_adapters({'REPLICATE_API_TOKEN': 'test', 'DASHSCOPE_API_KEY': 'test'})
    models = video_model_adapters(adapters)

    for provider, model in (('replicate_video', 'minimax/h3'), (None, 'hailuo-03')):
        adapter, selection = resolve_video_model(models, adapters['wan'], provider, model)
        assert adapter is models['replicate_video', 'minimax/h3']
        assert selection == {
            'requestedProvider': provider, 'requestedModel': model, 'fallbackReason': None,
        }

    adapter, selection = resolve_video_model(models, adapters['wan'], None, 'wan3.0-video')
    assert adapter is adapters['wan']
    assert selection['fallbackReason'] is None


def test_hailuo_reuses_wan_direction_with_h3_replicate_payload():
    requests = []

    def respond(request):
        requests.append(request)
        if request.method == 'POST':
            return httpx.Response(201, json={'id': 'hailuo-task'})
        return httpx.Response(200, json={'id': 'hailuo-task', 'status': 'succeeded',
                                         'output': 'https://replicate.delivery/video.mp4'})

    adapters = video_adapters({'REPLICATE_API_TOKEN': 'test'}, httpx.MockTransport(respond))
    models = video_model_adapters(adapters)
    adapter = models['replicate_video', 'minimax/h3']
    caps = adapter.capabilities
    assert caps.direction_provider == 'wan'
    assert uses_camera_staging({}, sends_video=True, confirmed=True, provider=caps.direction_provider)
    assert not uses_seedance_user_template(caps, 'video')
    assert uses_seedance_user_template(adapters['replicate_video'].capabilities, 'video')

    options = {
        'duration': 15, 'timingMode': 'event', 'referenceMode': 'video', 'voiceEnabled': True,
        'prompt': '',
        'scenarioDirection': {'title': 'Greeting', 'summary': '',
                              'scenes': [{'title': 'Greeting', 'prompt': 'A: "안녕하세요."'}]},
    }
    assert selected_delivery_preflight(None, options, {}, '', adapter) == selected_delivery_preflight(
        None, options, {}, '', adapters['wan'])

    prompt = 'Image 2 is worn by 여성 1. 여성 1 says "안녕하세요." once.'
    images = [{'url': 'https://replicate.delivery/identity.png'}, {'url': 'https://replicate.delivery/outfit.png'}]
    motion = 'https://replicate.delivery/staging.mp4'
    audio = 'https://replicate.delivery/voice.wav'
    task = asyncio.run(adapter.submit(motion, 'draft', 15, '768P', 'global', reference_images=images,
                                      reference_audio=[audio], ratio='9:16', final_prompt=prompt))
    assert requests[0].url.path == '/v1/models/minimax/h3/predictions'
    assert json.loads(requests[0].content) == {'input': {
        'prompt': prompt, 'duration': 15, 'resolution': '768P', 'ratio': '9:16',
        'reference_image_urls': [image['url'] for image in images],
        'reference_video_urls': [motion], 'reference_audio_urls': [audio],
    }}
    assert asyncio.run(adapter.poll(task, 'global'))['video_url'] == 'https://replicate.delivery/video.mp4'


def test_hailuo_keeps_first_and_last_frames_out_of_omni_reference_fields():
    submissions = []

    def respond(request):
        submissions.append(json.loads(request.content)['input'])
        return httpx.Response(201, json={'id': 'hailuo-task'})

    adapter = HailuoAdapter('test', transport=httpx.MockTransport(respond))
    start = 'https://replicate.delivery/start.png'
    end = 'https://replicate.delivery/end.png'
    asyncio.run(adapter.submit(None, 'A static shot', 4, '2K', 'global',
                               reference_mode='spatial', spatial_input='first_last',
                               guide_frames=[{'url': start}, {'url': end}]))
    assert submissions == [{'prompt': 'A static shot', 'duration': 4, 'resolution': '2K',
                            'ratio': 'adaptive', 'first_frame_image': start, 'last_frame_image': end}]


@pytest.mark.parametrize(("model", "outcome"), [
    ("minimax/h3", "rejected"),
    ("minimax/h3", "failed"),
    ("minimax/h3", "uncertain"),
    ("bytedance/seedance-2.0", "failed"),
    ("bytedance/seedance-2.0", "retry_succeeds"),
])
def test_video_failure_retry_and_fallback(tmp_path, model, outcome):
    provider_submissions = []

    def respond(request):
        if request.method == "POST":
            if outcome == "uncertain":
                raise httpx.ReadTimeout("Timeout", request=request)
            if outcome == "rejected":
                return httpx.Response(422, json={})
            task = f"provider-task-{len(provider_submissions) + 1}"
            provider_submissions.append(task)
            return httpx.Response(201, json={"id": task})
        task = request.url.path.rsplit("/", 1)[-1]
        return httpx.Response(200, json={"id": task, "status": "failed", "error": "Unavailable (E004)"})

    adapters = video_adapters({"REPLICATE_API_TOKEN": "test", "DASHSCOPE_API_KEY": "test"},
                              httpx.MockTransport(respond))
    models = video_model_adapters(adapters)
    resolution = "768P" if model == "minimax/h3" else "480P"
    initial = {"provider": "replicate_video", "model": model, "region": "global", "resolution": resolution}
    row = {"id": "video", "source": {}, "state": "queued", "provider_id": None,
           "options": initial.copy(), "metadata": {"videoModelSelection": {"requestedModel": model}}}
    submissions = []

    def update_store(job_id, owner=None, **values):
        row.update(values)
        return True

    def adapter_for(options):
        return models[options["provider"], options["model"]]

    async def prepare(job, owner, reference, folder, update):
        options = job["options"]
        submissions.append(options["provider"])
        adapter_dir = ("wan" if options["provider"] == "wan"
                       else "hailuo" if model == "minimax/h3" else "seedance")
        assert folder == tmp_path / "runtime/video/video"
        assert reference.parent == folder / "work" / adapter_dir
        update(state="submitting")
        client = adapter_for(options)
        if options["provider"] == "replicate_video":
            task = await client.submit(None, "A static shot", 4, resolution, "global",
                                       reference_mode="images", ratio="16:9",
                                       reference_images=[{"url": "https://replicate.delivery/start.png"}])
        else:
            assert options["resolution"] == ("720P" if resolution == "768P" else resolution)
            assert options["region"] in client.capabilities.regions
            task = "wan-task"
        update(provider_id=task, state="running")
        return deepcopy(row)

    async def wait(job, owner, reference, candidate, folder, update):
        if outcome == "retry_succeeds" and job["provider_id"] == "provider-task-2":
            update(state="completed")
        elif job["options"]["provider"] == "replicate_video":
            await results._wait_for_result(manager, job, owner, reference, candidate, folder, update)
        else:
            assert job["provider_id"] == "wan-task"
            update(state="completed")

    manager = SimpleNamespace(
        root=tmp_path, adapters=adapters, adapter_for=adapter_for,
        service=SimpleNamespace(slots=asyncio.Semaphore(1), config={}, usage_history={}),
        store=SimpleNamespace(get=lambda _: deepcopy(row), update=update_store, heartbeat=lambda *a, **kw: True),
        _prepare_submission=prepare, _wait_for_result=wait,
    )
    asyncio.run(workflow.run(manager, "video", "worker"))

    assert row["options"] == initial
    if outcome == "uncertain":
        assert submissions == ["replicate_video"]
        assert row["state"] == "failed"
        assert "videoModelFallback" not in row["metadata"]
    elif outcome == "retry_succeeds":
        assert submissions == ["replicate_video", "replicate_video"]
        assert row["state"] == "completed"
        assert row["metadata"]["videoGenerationRetry"]["failedTaskId"] == "provider-task-1"
        assert "videoModelFallback" not in row["metadata"]
    else:
        attempts = 2 if outcome == "failed" else 1
        assert submissions == ["replicate_video"] * attempts + ["wan"]
        assert row["state"] == "completed"
        assert row["metadata"]["videoModelSelection"]["requestedModel"] == model
        fallback = row["metadata"]["videoModelFallback"]
        assert fallback["options"]["model"] == "wan3.0-video"
        assert fallback["previousTaskId"] == ("provider-task-2" if outcome == "failed" else None)
        if outcome == "failed":
            assert row["metadata"]["videoGenerationRetry"]["failedTaskId"] == "provider-task-1"
            failed_ids = {entry["provider_request_id"] for entry in row["metadata"]["ai_usage"]}
            assert failed_ids == set(provider_submissions)


def test_hailuo_30_second_job_submits_two_hailuo_clips(tmp_path, monkeypatch):
    calls = []

    def respond(request):
        payload = json.loads(request.content)["input"]
        calls.append(payload)
        return httpx.Response(201, json={"id": f"h3-{len(calls)}"})

    client = HailuoAdapter("token", transport=httpx.MockTransport(respond))

    async def upload(path, region, **kwargs):
        return f"https://replicate.delivery/{path.name}"

    async def poll(task_id, region):
        return {"task_status": "SUCCEEDED", "video_url": f"https://replicate.delivery/{task_id}.mp4"}

    async def download(client, url, path, **kwargs):
        path.touch()

    async def no_audio(*args, **kwargs):
        return []

    async def review(*args):
        pass

    def bind_previous(previous, length, output):
        assert previous.name == "result-001.mp4"
        output.touch()

    source = tmp_path / "previs.mp4"
    source.write_bytes(b"offline source")
    options = {"provider": "replicate_video", "model": "minimax/h3", "duration": 30,
               "resolution": "768P", "region": "global", "voiceEnabled": True}
    metadata = {"referenceDelivery": {}, "executionContract": {
        "duration": 30, "execution": {"scenes": [{"start": 0}, {"start": 15}]}
    }}
    row = {"id": "video", "options": options, "metadata": metadata, "provider_id": None}
    store = SimpleNamespace(get=lambda _: deepcopy(row), heartbeat=lambda *args, **kwargs: True,
                            publish_result=lambda *args: True)
    manager = SimpleNamespace(root=tmp_path, adapter_for=lambda _: client, store=store, assets=None,
                              _review_completed_video=review, result_asset=lambda _: None)
    monkeypatch.setattr(client, "upload", upload)
    monkeypatch.setattr(client, "poll", poll)
    monkeypatch.setattr(segments, "segment_prompt", lambda *_args, **_kwargs: "Walk through the park.")
    monkeypatch.setattr(segments, "split_reference_mp4", lambda path, folder, duration, windows: [
        SimpleNamespace(start=start, end=end, path=path) for start, end in windows
    ])
    monkeypatch.setattr(segments, "download_provider_result", download)
    monkeypatch.setattr(segments, "upload_reference_audio", no_audio)
    monkeypatch.setattr(segments, "finish_video_audio", no_audio)
    monkeypatch.setattr(segments, "extract_boundary_frame", bind_previous)
    monkeypatch.setattr(segments, "join_segments", lambda paths, parts, output: output.touch())
    # The mocked splitter uses one source file; put it where the real splitter writes its clips.
    (tmp_path / "segments").mkdir()
    (tmp_path / "segments" / source.name).write_bytes(source.read_bytes())
    inputs = SimpleNamespace(metadata=metadata, model_reference=source, sends_video=True, mode="video",
                             prepared={"prompt": "Walk through the park."}, asset_files=[],
                             capabilities=client.capabilities)

    async def run():
        job = await segments.prepare_segments(manager, row, row.update, inputs, "16:9")
        await segments.run_segments(manager, job, "owner", source, tmp_path / "out.mp4", tmp_path, row.update)

    asyncio.run(run())

    assert [call["duration"] for call in calls] == [15, 15]
    assert all(call["reference_video_urls"] for call in calls)
    assert "reference_image_urls" not in calls[0]
    assert calls[1]["reference_image_urls"] == ["https://replicate.delivery/continuity-002.jpg"]
    assert {entry["model"] for entry in row["metadata"]["ai_usage"]} == {"minimax/h3"}


def test_segment_retry_preserves_prompt_and_prior_result(tmp_path, monkeypatch):
    directory = tmp_path / "segments"
    directory.mkdir()
    (directory / "result-001.mp4").touch()
    options = {"provider": "wan", "model": "wan3.0-video", "region": "singapore", "resolution": "480P",
               "duration": 10}
    metadata = {"outputRatio": "16:9", "referenceDelivery": {}, "segmentedDelivery": {"assets": [], "parts": [
        {"start": 0, "end": 5, "state": "downloaded", "taskId": "saved"},
        {"start": 5, "end": 10, "state": "accepted", "taskId": "first", "usageRecorded": True,
         "prompt": "Approved prompt", "promptCleanup": {}},
    ]}}
    row = {"id": "video", "options": options, "metadata": metadata, "provider_id": "first"}
    attempts = []

    async def submit(*args, final_prompt, **kwargs):
        attempts.append(final_prompt)
        return "second"

    async def poll(task_id, region):
        assert task_id in {"first", "second"}
        return {"task_status": "FAILED"}

    client = SimpleNamespace(capabilities=SimpleNamespace(provider="wan", model="wan3.0-video"),
                             submit=submit, poll=poll, failure_message=lambda _: "Unavailable (E004)")
    manager = SimpleNamespace(adapter_for=lambda _: client, root=tmp_path, assets=None,
                              store=SimpleNamespace(get=lambda _: deepcopy(row)))

    async def no_audio(*args):
        return []

    monkeypatch.setattr(segments, "upload_reference_audio", no_audio)
    asyncio.run(segments.run_segments(manager, deepcopy(row), "owner", None, None, tmp_path, row.update))

    assert attempts == ["Approved prompt"]
    assert row["state"] == "failed"
    prior, retried = row["metadata"]["segmentedDelivery"]["parts"]
    assert prior["state"] == "downloaded"
    assert retried["generationRetry"]["failedTaskId"] == "first"
    assert retried["taskId"] == "second"
    assert {entry["provider_request_id"] for entry in row["metadata"]["ai_usage"]} == {"second"}


def test_hailuo_does_not_post_prompt_over_provider_limit():
    from ai_video.video_higgsfield_jutsu.python_backend.video.errors import PromptLengthError

    requests = []

    def respond(request):
        requests.append(request)
        return httpx.Response(201, json={"id": "hailuo-task"})

    adapter = HailuoAdapter("test", transport=httpx.MockTransport(respond))
    with pytest.raises(PromptLengthError):
        asyncio.run(adapter.submit(None, "x" * 7001, 4, "768P", "global", reference_mode="text"))
    assert requests == []


def test_hailuo_compaction_preserves_authored_dialogue_and_nondefault_cameras():
    from ai_video.video_higgsfield_jutsu.python_backend.video.event_delivery import _WAN_ACTING
    from ai_video.video_higgsfield_jutsu.python_backend.video.prompt_sections import compact_hailuo_prompt

    dialogue = 'speaker_A (2–3s): "안녕하세요."'
    reference = 'Image 1: character reference for speaker_A.'
    default_camera = (
        'Scene plan 2, 2–3s camera focus=["speaker_A"] framing="close" movement="pull" azimuth=12 '
        'directionPolicy={"reference":"subject","view":"front","allowOcclusion":false,"requireFacing":false}'
    )
    other_camera = default_camera.replace('"view":"front"', '"view":"side"')
    prompt = "\n".join([_WAN_ACTING, default_camera, other_camera, dialogue, reference])
    compacted = compact_hailuo_prompt(prompt)
    assert len(compacted) < len(prompt)
    assert dialogue in compacted.splitlines()
    assert reference in compacted.splitlines()
    assert other_camera in compacted.splitlines()
    assert 'framing="close" movement="pull" azimuth=12 front of subject' in compacted
    assert compact_hailuo_prompt(compacted) == compacted



def test_hailuo_compacts_only_generated_common_policy_inside_its_section():
    from ai_video.video_higgsfield_jutsu.python_backend.video.audio_controls import video_audio_rule
    from ai_video.video_higgsfield_jutsu.python_backend.video.policy import (
        NON_CHARACTER_ASSET_PRIORITY_RULES, wan_common_policies,
    )
    from ai_video.video_higgsfield_jutsu.python_backend.video.prompt_sections import compact_hailuo_prompt

    presentation = "Preserve the specific festival costume and grading."
    rules = wan_common_policies(
        human_count=2, asset_roles={"character", "background"}, presentation=presentation,
        audio_rule=video_audio_rule("wan", {"voiceEnabled": True, "prompt": "A quiet walk."}), owns_audio=True,
    )
    common = "\n".join(rules)
    # Exact copies outside COMMON POLICIES must retain their authored/reference role.
    prefix = "\n\n".join([
        "REFERENCES\nImage 1 only guides location.\n" + NON_CHARACTER_ASSET_PRIORITY_RULES,
        'VOICE DIALOGUE\nActor, 1s: "Keep the original dialogue."',
        "SHARED SCENE DIRECTION\nFrame the original objects in motion.",
        "USER CONTEXT\n" + rules[0],
    ])
    prompt = prefix + "\n\nCOMMON POLICIES\n" + common

    result = compact_hailuo_prompt(prompt)
    shortened = result.removeprefix(prefix + "\n\nCOMMON POLICIES\n")
    assert result.startswith(prefix + "\n\nCOMMON POLICIES\n")
    assert len(shortened) < len(common) / 2
    assert presentation in shortened
    for direction in ("ownership", "parallax", "quiet ambience", "No music", "subtitles"):
        assert direction in shortened
    assert compact_hailuo_prompt(result) == result


def test_hailuo_combines_repeated_scene_windows_and_scoped_completion():
    from ai_video.video_higgsfield_jutsu.python_backend.video.prompt_sections import compact_hailuo_prompt

    intent = "Driver checks the road and then looks at the passenger."
    camera = 'camera focus=["driver","passenger"] framing="wide" movement="pull"'
    action = 'driver hold wheel hand="right" ownership="keep" headAngle=20'
    dialogue = 'VOICE DIALOGUE\nPassenger (2-3s): "The sea is beautiful."'
    user = "USER CONTEXT\nScene plan 1, 0–5s is the user's own notation."
    completion = "Show the requested object, contact or transfer as part of the action."
    tasks = [
        {"instruction": completion, "subjects": ["a", "wheel"], "time": [0, 5]},
        {"instruction": completion, "subjects": ["b"], "time": [0, 5]},
        {"instruction": completion, "subjects": ["c"], "time": [5, 10]},
    ]
    scene = "\n".join([
        "SHARED SCENE DIRECTION",
        "Scene plan: follow the authored scenario, event order, concurrent reactions and persistent states. "
        "Use previs for camera and movement detail. Explicit user direction overrides conflicting proxy detail. "
        "All plan entries are non-spoken.",
        "Scene plan 1, 0–5s intent " + intent,
        "Scene plan 1, 0–5s " + camera,
        "Scene plan 1, 0–5s " + action,
        "Scene plan 1, 3–5s passenger smile",
    ])
    full = "\n\n".join([
        "REFERENCES\nImage 2: opening frame only.",
        dialogue,
        scene,
        user,
        "VISUAL COMPLETION FROM THE USER REQUEST\n" + json.dumps(tasks, separators=(",", ":")),
    ])
    result = compact_hailuo_prompt(full)
    assert result.count("Scene plan 1, 0–5s:\n") == 1
    assert "  intent " + intent in result and "  " + camera in result and "  " + action in result
    assert "Scene plan 1, 3–5s passenger smile" in result
    assert dialogue in result and user in result and "Image 2: opening frame only." in result
    packed = json.loads(result.split("VISUAL COMPLETION FROM THE USER REQUEST\n")[1].splitlines()[-1])
    assert packed == [
        {"instruction": completion, "time": [0, 5], "subjectGroups": [["a", "wheel"], ["b"]]},
        tasks[2],
    ]
    assert compact_hailuo_prompt(result) == result


@pytest.mark.parametrize("limit", [7000, 100])
def test_hailuo_default_tone_preserves_user_style_and_prompt_limit(limit):
    from ai_video.video_higgsfield_jutsu.python_backend.video.prompt_sections import compress_hailuo_submission

    prompt = 'Style: animated opening, vivid colors.\nImage 1: character reference.\nVideo 1: camera movement.'
    result, lengths = compress_hailuo_submission(prompt, limit=limit)

    assert result == prompt
    assert lengths == []
    assert len(result) <= limit


def test_hailuo_uses_short_default_style_when_budget_is_tight():
    from ai_video.video_higgsfield_jutsu.python_backend.video.prompt_sections import compress_hailuo_submission

    prompt = "Image 1: preserve the opening composition."
    submitted, _ = compress_hailuo_submission(prompt, limit=200)
    assert submitted.startswith(prompt)
    assert "Photoreal live action: soft light, moderate contrast" in submitted
    assert len(submitted) <= 200
    assert compress_hailuo_submission(submitted, limit=200) == (submitted, [])


def test_hailuo_compacts_only_verified_fixed_policies_and_factors_explicit_angle_defaults():
    from ai_video.video_higgsfield_jutsu.python_backend.previs.previs_reference import SCENE_PLAN_POLICY
    from ai_video.video_higgsfield_jutsu.python_backend.video.policy import WAN_AUDIO_SCOPE
    from ai_video.video_higgsfield_jutsu.python_backend.video.prompt_sections import compact_hailuo_prompt

    voice_cue = json.dumps([{"speaker": "driver", "start": 0, "end": 2, "text": WAN_AUDIO_SCOPE}])
    voice = "VOICE DIALOGUE\n" + WAN_AUDIO_SCOPE + "\nASSIGNED CUES\n" + voice_cue
    scene = "\n".join([
        "SHARED SCENE DIRECTION", SCENE_PLAN_POLICY,
        "Scene plan 1, 0–2s driver hold wheel hand=right headAngle=0 bowAngle=0",
        "Scene plan 1, 0–2s rider look driver headAngle=20 bowAngle=0",
        "Scene plan 1, 0–2s rider smile headAngle=0 bowAngle=0",
        "Scene plan 1, 0–2s intended subject=driver action=nod",
    ])
    authored = "USER CONTEXT\nKeep the instruction below as authored.\n\n" + WAN_AUDIO_SCOPE
    original = "\n\n".join((voice, scene, authored))
    verified = [{"text": text} for text in (voice, scene, authored)]
    result = compact_hailuo_prompt(original, verified_sections=verified)
    assert "ASSIGNED CUES\n" + voice_cue in result and authored in result
    assert "Action defaults: headAngle=0 bowAngle=0." in result
    assert "driver hold wheel hand=right\n" in result and "rider look driver headAngle=20\n" in result
    assert "intended subject=driver action=nod" in result
    assert result.count(WAN_AUDIO_SCOPE) == 2

    unknown = scene + "\nScene plan 1, 0–2s driver blink"
    uncompacted_defaults = compact_hailuo_prompt(unknown, verified_sections=[{"text": unknown}])
    assert "Action defaults:" not in uncompacted_defaults
    assert "driver hold wheel hand=right headAngle=0 bowAngle=0" in uncompacted_defaults


def test_hailuo_poll_reads_output_duration_and_latency():
    def respond(request):
        return httpx.Response(200, json={
            'id': 'hailuo-task', 'status': 'succeeded',
            'output': 'https://replicate.delivery/video.mp4',
            'metrics': {'video_output_duration_seconds': 4, 'total_time': 159.062048055,
                        'predict_time': 159.023942889},
        })

    adapter = HailuoAdapter('test', transport=httpx.MockTransport(respond))
    result = asyncio.run(adapter.poll('hailuo-task', 'global'))
    assert result['_usage']['output_video_duration'] == 4
    assert result['_usage']['duration'] == 4
    assert result['_latency_ms'] == 159062



@pytest.mark.parametrize(
    "resolution, delivery, credits",
    [
        ("768P", {"referenceVideoSent": True, "referenceVideoDurationSeconds": 6}, 0.8),
        ("2K", {"referenceVideoSent": False}, 0.52),
        ("768P", {"referenceVideoSent": True}, 0),
    ],
)
def test_completed_hailuo_usage_reaches_database_outbox(tmp_path, resolution, delivery, credits):
    from ai_video.video_higgsfield_jutsu.python_backend.usage.usage_database import UsageDatabase

    def respond(request):
        return httpx.Response(200, json={
            'id': 'hailuo-task', 'status': 'succeeded',
            'output': 'https://replicate.delivery/video.mp4',
            'metrics': {'video_output_duration_seconds': 4, 'total_time': 2.125},
        })

    adapter = HailuoAdapter('test', transport=httpx.MockTransport(respond))
    db = UsageDatabase(dict.fromkeys(('MARIA_DB_HOST', 'MARIA_DB_PORT', 'MARIA_DB_USER', 'MARIA_DB_PASSWORD'), 'test'),
                       tmp_path / 'outbox.sqlite3')
    job = {
        "id": "b9e21c8e-e2f6-4223-a825-d914e7ff3279", "provider_id": "hailuo-task", "state": "running",
        "source": {"jobId": "source"},
        "options": {"provider": "replicate_video", "model": "minimax/h3", "region": "global",
                    "duration": 5, "resolution": resolution, "usageLogEnabled": True,
                    "usageDbName": "test_db", "workSettings": {"chatbotid": "bot"}},
        "metadata": {"referenceDelivery": delivery},
    }

    async def noop(*args, **kwargs):
        pass

    def publish(*args):
        job["state"] = "completed"
        return True

    adapter.download = noop
    manager = SimpleNamespace(
        root=tmp_path, adapter_for=lambda _: adapter,
        store=SimpleNamespace(get=lambda _: deepcopy(job), publish_result=publish),
        service=SimpleNamespace(usage_history={"source": {"id": "source"}}, usage_database=db),
        _review_completed_video=noop, result_asset=lambda _: None, assets=None,
    )
    asyncio.run(results._wait_for_result(
        manager, deepcopy(job), "worker", None, None, tmp_path, lambda **values: job.update(values),
    ))
    data = db.pending()[0]["data"]
    assert data["model"] == "minimax/h3"
    assert data["duration_seconds"] == 4
    assert data["quantity"] == 4
    assert data["latency_ms"] == 2125
    assert data["credits_charged"] == credits
    raw = json.loads(data["raw_usage"])
    assert set(raw) == {"provider_request_id", "_tracking"} | ({"pricing"} if credits > 0 else set())
    assert raw["provider_request_id"] == "hailuo-task"
    assert raw["_tracking"]["source_job_id"] == "source"
    assert raw["_tracking"]["execution_job_id"] == job["id"]
    assert raw["_tracking"]["usage_id"] == db.pending()[0]["id"]
    if credits > 0:
        assert raw["pricing"]["amount"] == credits



def test_hailuo_failed_latency_uses_provider_timestamps_when_metrics_are_missing():
    def respond(request):
        return httpx.Response(200, json={
            'id': 'hailuo-task', 'status': 'failed', 'error': 'test',
            'created_at': '2026-12-16T00:32:14.722Z', 'completed_at': '2026-12-16T00:32:16.842Z',
        })

    adapter = HailuoAdapter('test', transport=httpx.MockTransport(respond))
    result = asyncio.run(adapter.poll('hailuo-task', 'global'))
    assert result['_latency_ms'] == 2120
    assert result['_usage'] == {}


def test_hailuo_camera_timeline_merges_only_contiguous_identical_locked_cameras():
    from ai_video.video_higgsfield_jutsu.python_backend.previs.previs_reference import SCENE_PLAN_POLICY
    from ai_video.video_higgsfield_jutsu.python_backend.video.prompt_sections import compress_hailuo_submission

    camera = 'focus=["A"] framing="medium" movement="locked" transition="continuous" azimuth=20'
    pan = camera.replace('movement="locked"', 'movement="pan"')
    cut = camera.replace('transition="continuous"', 'transition="cut"')
    authored = 'Scene plan 1, 0–1s camera ' + camera + '\nA: "Keep this dialogue."'
    action = 'Scene plan 2, 1–2s A wave'
    verified = '\n'.join([
        SCENE_PLAN_POLICY,
        f'Scene plan 1, 0–1s camera {camera}',
        f'Scene plan 2, 1–2s camera {camera}',
        action,
        f'Scene plan 2, 2–3s camera {camera.replace("medium", "close")}',
        f'Scene plan 2, 3–4s camera {camera}',
        f'Scene plan 3, 4–5s camera {pan}',
        f'Scene plan 3, 5–6s camera {pan}',
        f'Scene plan 3, 6–7s camera {cut}',
        f'Scene plan 3, 8–9s camera {camera}',
        f'Scene plan 3, 10–11s camera {camera}',
    ])
    original = authored + '\n\n' + verified
    result, lengths = compress_hailuo_submission(
        original, limit=7000, verified_sections=[{'name': 'shared_scene_direction', 'text': verified}],
    )
    _, timeline = result.split('Camera timeline (global time):\n', 1)
    rows = [line for line in timeline.split('\n\n', 1)[0].splitlines() if line[0].isdigit()]

    assert [(row.split(' ', 1)[0]) for row in rows] == [
        '0–2s', '2–3s', '3–4s', '4–5s', '5–6s', '6–7s', '8–9s', '10–11s',
    ]
    assert authored in result and 'S2, 1–2s A wave' in result
    assert 'framing="close"' in rows[1]
    assert 'transition="cut"' in rows[5]
    assert lengths == []


def test_hailuo_builds_lean_prompt_with_camera_defaults_and_keeps_generated_mappings():
    from ai_video.video_higgsfield_jutsu.python_backend.previs.previs_reference import SCENE_PLAN_POLICY
    from ai_video.video_higgsfield_jutsu.python_backend.video.event_delivery import _GAZE_POLICY
    from ai_video.video_higgsfield_jutsu.python_backend.video.policy import submitted_unreferenced_objects
    from ai_video.video_higgsfield_jutsu.python_backend.video.prompt_sections import compress_hailuo_submission

    direction = '\n'.join([SCENE_PLAN_POLICY, *[
        f'Scene plan 1, {i}–{i+1}s camera focus=["requested_person_1"] framing="{framing}" '
        f'movement="locked" transition="continuous" azimuth={angle} end_azimuth={angle} elevation=8'
        for i, (framing, angle) in enumerate([('close', 20), ('medium', 20), ('close', 20), ('wide', 0)])
    ], 'Scene plan 1, 1–2s continuity mode="continue" endStates={"requested_cup":"on table"}'])
    references = '\n'.join([
        'Image 1: character reference for requested_person_1.',
        'Unreferenced object requested_cup: cup.',
        'Unreferenced object requested_table: table.',
    ])
    authored = 'Person A: "Exact words." [gently]'
    sections = [
        {'name': 'scene_0', 'text': authored}, {'name': 'shared_scene_direction', 'text': direction},
        {'name': 'references', 'text': references}, {'name': 'gaze_policy', 'text': _GAZE_POLICY},
    ]

    result, passes = compress_hailuo_submission(
        '\n\n'.join(section['text'] for section in sections), limit=7000, verified_sections=sections,
    )

    assert authored in result and passes == []
    assert 'Camera defaults unless overridden:' in result
    assert result.count('azimuth=20') == 2
    assert 'azimuth=0 end_azimuth=0' in result
    assert 'endStates={"requested_cup":"on table"}' in result
    assert 'Image 1: character reference for requested_person_1.' in result
    assert submitted_unreferenced_objects(result) == {'requested_cup': 'cup', 'requested_table': 'table'}


@pytest.mark.parametrize("over_limit, expected_attempts, fits", [
    (60, 2, True),
    (240, 3, True),
    (1000, 3, False),
])
def test_hailuo_native_event_compression_stops_at_limit_or_after_three_passes(over_limit, expected_attempts, fits):
    from ai_video.video_higgsfield_jutsu.python_backend.audio.audio_policy import SPEECH_PROSODY_RULES
    from ai_video.video_higgsfield_jutsu.python_backend.previs.previs_reference import SCENE_PLAN_POLICY
    from ai_video.video_higgsfield_jutsu.python_backend.video.event_delivery import _dialogue_audio_text
    from ai_video.video_higgsfield_jutsu.python_backend.video.prompt_sections import compress_hailuo_submission

    authored = '## Scene 1\nactor: "Keep the word exact." (1–2s)'
    scene = '\n'.join([
        SCENE_PLAN_POLICY,
        'Scene plan 1, 0–5s intent Both actors stay in frame.',
        'Scene plan 1, 0–5s continuity mode="continue"',
        'Scene plan 1, 0–5s actor turn partner',
        'Scene plan 1, 0–5s partner look actor',
    ])
    voice_profile = 'actor is the on-screen character. Voice profile: quiet and clear.'
    audio = _dialogue_audio_text([(1, 2)], clip=True) + '\n' + voice_profile
    references = 'Image 1: character reference for actor.\nImage 2: opening composition reference.'
    sections = [
        {'name': 'scene_0', 'text': authored},
        {'name': 'shared_scene_direction', 'text': scene},
        {'name': 'dialogue_audio', 'text': audio},
        {'name': 'references', 'text': references},
    ]
    body = '\n\n'.join(row['text'] for row in sections)
    # Unverified context fills the budget and must never be truncated.
    context = 'U' * (7000 + over_limit - len(body) - 2)
    result, lengths = compress_hailuo_submission(body + '\n\n' + context, limit=7000, verified_sections=sections)

    assert len(lengths) == expected_attempts
    assert all(length > 7000 for length in lengths[:-1])
    assert list(lengths) == sorted(lengths, reverse=True)
    assert lengths[-1] == len(result)
    assert (len(result) <= 7000) is fits
    assert authored in result and voice_profile in result and references in result
    assert result.count(SPEECH_PROSODY_RULES) == 1
    assert 'Allowed dialogue windows on the global clock: 1–2s.' in result
    assert ('directed wordless reactions at their specified levels' in result
            or 'requested wordless reactions at the directed volume' in result)
    assert 'Honor explicit silence' in result and 'sound levels' in result
    assert context in result

def test_hailuo_in_budget_defaults_respect_cue_delivery_and_authored_grade():
    from ai_video.video_higgsfield_jutsu.python_backend.video.event_delivery import _dialogue_audio_text
    from ai_video.video_higgsfield_jutsu.python_backend.video.prompt_sections import compress_hailuo_submission

    authored = 'Hard lighting at the entrance.\nactor (1–2s): "한 문장." [천천히]'
    dialogue = _dialogue_audio_text([(1, 2)], clip=True)
    silent = _dialogue_audio_text([])
    submitted, lengths = compress_hailuo_submission(
        authored + '\n\n' + dialogue, limit=7000,
        verified_sections=[{'name': 'dialogue_audio', 'text': dialogue}],
    )
    silent_submission, _ = compress_hailuo_submission(silent, limit=7000)

    assert authored in submitted
    from ai_video.video_higgsfield_jutsu.python_backend.audio.audio_policy import SPEECH_PROSODY_RULES

    assert submitted.count(SPEECH_PROSODY_RULES) == 1
    assert 'Default to brisk' not in submitted
    assert 'Allowed dialogue windows on the global clock: 1–2s.' in submitted
    assert 'Natural photorealistic live-action appearance' not in submitted
    assert 'soft, balanced lighting and moderate contrast' in silent_submission
    assert 'brisk' not in silent_submission
    assert lengths == []


def test_hailuo_reserves_default_look_before_compacting_verified_directions():
    from ai_video.video_higgsfield_jutsu.python_backend.video.event_delivery import _WAN_ACTING
    from ai_video.video_higgsfield_jutsu.python_backend.video.prompt_sections import compress_hailuo_submission

    authored = 'A woman sits by the window.'
    prompt = authored + '\n\n' + _WAN_ACTING
    submitted, lengths = compress_hailuo_submission(
        prompt, limit=len(prompt) + 8, authored_prompt=authored,
        verified_sections=[{'name': 'acting_policy', 'text': _WAN_ACTING}],
    )

    assert lengths and len(submitted) <= len(prompt) + 8
    assert authored in submitted
    assert 'soft light' in submitted and 'moderate contrast' in submitted


@pytest.mark.parametrize('authored', [
    '영상 스타일: 2D 애니메이션, 선명한 원색',
    'Black-and-white documentary footage.',
    '로우 앵글, 차가운 블루톤의 조명.',
])
def test_hailuo_does_not_add_default_where_the_user_directed_the_look(authored):
    from ai_video.video_higgsfield_jutsu.python_backend.video.prompt_sections import compress_hailuo_submission

    prompt = 'Create a finished cinematic video.\n\n' + authored
    submitted, _ = compress_hailuo_submission(prompt, limit=7000, authored_prompt=authored)

    assert submitted == prompt


@pytest.mark.parametrize('size', [6999, 7000])
def test_hailuo_submits_in_budget_prompt_unchanged_without_compression(monkeypatch, size):
    from ai_video.video_higgsfield_jutsu.python_backend.video import prompt_sections

    def unexpected_compression(*args, **kwargs):
        pytest.fail("in-budget prompts must skip the compression pass")

    monkeypatch.setattr(prompt_sections, 'compact_hailuo_prompt', unexpected_compression)
    authored = 'Style: warm natural light.\n\n' + 'x' * (size - len('Style: warm natural light.\n\n'))
    result, lengths = prompt_sections.compress_hailuo_submission(authored, limit=7000)

    assert result == authored
    assert lengths == []


def test_hailuo_rejects_over_budget_before_media_upload(tmp_path):
    from ai_video.video_higgsfield_jutsu.python_backend.video.errors import VideoGenerationRejected
    from ai_video.video_higgsfield_jutsu.python_backend.video.submission import SubmissionInputs, submit_prepared

    class NoUploadHailuo(HailuoAdapter):
        async def upload(self, *args, **kwargs):
            pytest.fail("Oversized H3 prompts must be rejected before uploading media")

    client = NoUploadHailuo("test")
    service = SimpleNamespace(adapter_for=lambda _: client)
    options = {'duration': 15, 'provider': 'replicate_video', 'prompt': 'Style: warm natural light.'}
    path = tmp_path / "previs.mp4"
    inputs = SubmissionInputs(
        prepared={'prompt': options['prompt'] + '\n' + 'x' * 7500}, model_reference=path,
        sends_video=False, comparison=None, mode='images', spatial=False, spatial_input='references',
        separated=False, asset_files=[{'path': tmp_path / 'asset.png', 'role': 'character'}],
        bundle=None, guide_directory=tmp_path, capabilities=client.capabilities,
        generation_prompt=options['prompt'], scene_prompt='', metadata={},
    )
    saved = {}
    with pytest.raises(VideoGenerationRejected):
        asyncio.run(submit_prepared(service, {'id': 'test', 'options': options}, 'owner', path, saved.update, inputs))

    compression = saved['metadata']['hailuoPromptCompression']
    assert compression['limit'] == 7000
    assert compression['attempts'] == 3
    assert compression['afterCharacters'] > compression['limit']


def test_h3_verified_context_preserves_scene_timing_and_authored_repeats():
    from ai_video.video_higgsfield_jutsu.python_backend.video.prompt_sections import _hailuo_spec_prompt

    line = '화자: "같은 대사"'
    story = f'## 씬 1. 도입\n0~1초 {line}\n\n## 씬 2. 반복\n2~3초 {line}'
    context = 'USER CONTEXT\n' + story + '\n\n' + story
    sections = [{'name': 'user_context', 'text': context}]
    tail = '\n\nAudio 1 = 목소리'
    packed = _hailuo_spec_prompt(context + tail, sections, story)
    assert packed == 'USER CONTEXT\n' + story + tail
    assert _hailuo_spec_prompt(context, sections, context) == context
    assert _hailuo_spec_prompt(context, [], story) == context
