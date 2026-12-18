import json
from unittest.mock import Mock

from ai_video.video_higgsfield_jutsu.python_backend.usage.usage_database import UsageDatabase
from ai_video.video_higgsfield_jutsu.python_backend.usage.usage_log import insert_usage_log


def test_usage_log_outbox_preserves_billing_and_ignores_duplicate_receipt(tmp_path):
    outbox = UsageDatabase(
        {'MARIA_DB_HOST': 'test', 'MARIA_DB_PORT': '3306', 'MARIA_DB_USER': 'test',
         'MARIA_DB_PASSWORD': 'test', 'AI_USAGE_TABLE_NAME': 'custom_usage_log'},
        tmp_path / 'outbox.sqlite3',
    )
    outbox.submit(
        {'id': 'receipt', 'provider': 'replicate_video', 'model': 'minimax/h3', 'modality': 'video',
         'call_status': 'completed', 'duration_seconds': 4, 'credits_charged': .32, 'latency_ms': 159062,
         'raw_usage': {'pricing': {'amount': .32}}},
        {'db_name': 'aniestkh', 'usageLogEnabled': True, 'usageLogOverride': True,
         'chatbotid': 'bot', 'request_id': 'request', 'execution_job_id': 'execution'},
    )
    [item] = outbox.pending()
    assert item['table'] == 'custom_usage_log'
    data = item['data']
    assert (data['duration_seconds'], data['credits_charged'], data['latency_ms']) == (4, .32, 159062)
    raw = json.loads(data['raw_usage'])
    assert raw['pricing']['amount'] == .32
    assert raw['_tracking']['execution_job_id'] == 'execution'

    data.update(session_id='legacy', raw_usage=json.dumps({**raw, 'session_id': 'legacy'}))
    cursor = Mock()
    cursor.fetchone.side_effect = [None, (1,)]
    assert insert_usage_log(cursor, item)
    assert not insert_usage_log(cursor, item)
    lookup, insert, replay_lookup = cursor.execute.call_args_list
    assert lookup == replay_lookup
    assert lookup.args[1] == ('request', 'receipt')
    assert insert.args[0].startswith('INSERT INTO `custom_usage_log`')
    values = dict(zip(data, insert.args[1]))
    assert values['session_id'] is None
    assert 'session_id' not in json.loads(values['raw_usage'])



def test_video_usage_waits_for_committed_completion_id(tmp_path, monkeypatch):
    from contextlib import closing
    from types import SimpleNamespace

    import pymysql
    import pytest

    outbox = UsageDatabase(
        {'MARIA_DB_HOST': 'test', 'MARIA_DB_PORT': '3306', 'MARIA_DB_USER': 'test',
         'MARIA_DB_PASSWORD': 'test'},
        tmp_path / 'outbox.sqlite3',
    )
    context = {'db_name': 'aniestkh', 'usageLogEnabled': True, 'chatbotid': 'bot',
               'job_id': 'production', 'execution_job_id': 'video-execution', 'job_type': 'shortform_video'}
    row = {'id': 'video-usage', 'modality': 'video', 'duration_seconds': 15, 'call_status': 'completed'}
    outbox.submit(row, context)
    outbox.enqueue('video-create:video-execution', 'aniestkh', 'chatbot_video_create_log',
                   {'chatbot_id': 'bot'}, False)
    usage, _ = outbox.pending()
    cursor = Mock()
    cursor.__enter__ = Mock(return_value=cursor)
    cursor.__exit__ = Mock(return_value=False)
    connection = SimpleNamespace(cursor=lambda: cursor, commit=Mock(), close=Mock())
    connect = Mock(return_value=connection)
    monkeypatch.setattr(pymysql, 'connect', connect)

    with closing(outbox._db()) as db, db:
        db.execute("UPDATE deliveries SET data=json_set(data,'$.videoLogId',17) "
                   "WHERE id='video-create:video-execution'")
    with pytest.raises(RuntimeError, match='video creation log is pending'):
        outbox._insert(usage)
    connect.assert_not_called()

    with closing(outbox._db()) as db, db:
        db.execute("UPDATE deliveries SET delivered=1 WHERE id='video-create:video-execution'")
    cursor.fetchone.side_effect = [(1,), None]
    outbox._insert(usage)
    args = next(call.args for call in cursor.execute.call_args_list if call.args[0].startswith('INSERT INTO'))
    values = dict(zip(usage['data'], args[1]))
    assert values['job_id'] == '17'
    assert values['duration_seconds'] == 15
    assert json.loads(values['raw_usage'])['_tracking'] == {
        'usage_id': 'video-usage', 'job_id': 'production', 'execution_job_id': 'video-execution',
    }
    connection.commit.assert_called_once()
    assert outbox._link_video_usage({**usage, 'database': 'other'})['data']['job_id'] == 'production'
    failed = {**usage, 'data': {**usage['data'], 'raw_usage': json.dumps({
        '_tracking': {'execution_job_id': 'failed-video'},
    })}}
    assert outbox._link_video_usage(failed)['data']['job_id'] == 'production'


def test_gateway_metering_records_each_routed_attempt(monkeypatch):
    import asyncio
    from types import SimpleNamespace

    import httpx
    from ai_video.model_gateway import routing
    from ai_video.video_higgsfield_jutsu.python_backend.integrations import model_client

    gemma = "google/gemma-4-26B-A4B-it"
    responses = iter([("incomplete", 42), ("incomplete", 43), ("completed", 18)])
    receipts = []

    def resolve(model, **kwargs):
        return SimpleNamespace(model=model, provider="gemma" if model == gemma else "openai")

    async def post(http, key, path, body, *, config, route):
        status, tokens = next(responses)
        return httpx.Response(200, json={"status": status, "usage": {"total_tokens": tokens}},
                              extensions={"model_route": vars(route)})

    monkeypatch.setattr(routing, "resolve_model", resolve)
    monkeypatch.setattr(routing, "_post_once", post)
    monkeypatch.setattr(model_client, "openai_routing_options", lambda: {})
    asyncio.run(model_client.request_openai(
        None, "mock", "responses", {"model": gemma, "text": {"format": {"name": "previs_scene_design"}}},
        lambda *_: None, usage_sink=receipts.append,
    ))
    assert [(row["provider"], row["total_tokens"], row["call_status"]) for row in receipts] == [
        ("gemma", 42, "incomplete"), ("gemma", 43, "incomplete"), ("openai", 18, "completed"),
    ]
    assert all(row["raw_usage"]["call_stage"] == "previs_scene_design" for row in receipts)


def test_video_usage_ids_are_stable_per_provider_task():
    from ai_video.video_higgsfield_jutsu.python_backend.usage.ai_usage import usage_row
    from ai_video.video_higgsfield_jutsu.python_backend.usage.stage_usage import aggregate_stage_usage

    def segment(task, duration):
        return usage_row("dashscope", "wan3.0-video", {"usage": {"output_video_duration": duration}},
                         job_id="video", video_task_id=task, status="succeeded")

    rows = [segment("wan-a", 10), segment("wan-b", 13), segment("wan-c", 7), segment("wan-c", 7)]
    [total] = aggregate_stage_usage(rows, {"job_id": "video", "job_type": "shortform_video"}, state="completed")
    assert total["duration_seconds"] == 30
    assert total["raw_usage"]["call_count"] == 3



def test_rejected_admission_records_classifier_and_moderation(tmp_path):
    import asyncio
    from types import SimpleNamespace

    import httpx
    import pytest
    from ai_video.video_higgsfield_jutsu.python_backend.policy.prompt_filter import (
        PromptFilterError, filter_user_prompts,
    )
    from ai_video.video_higgsfield_jutsu.python_backend.usage.usage_registration import record_request_usage

    def respond(request):
        payload = json.loads(request.content)
        assert request.url.path.endswith("/chat/completions")
        assert payload["model"] == "google/gemma-4-26B-A4B-it"
        if "Independently classify" in json.dumps(payload["messages"]):
            decision = {"sexual": False, "sexual_minors": False, "graphic_violence": False}
            request_id, tokens = "moderation", 30
        else:
            decision = {"injection": True, "category": "instruction_override", "sexual_level": 0,
                        "violence_level": 0, "sexual_reason": "", "violence_reason": ""}
            request_id, tokens = "inspection", 25
        return httpx.Response(200, json={"id": request_id,
                                        "choices": [{"message": {"content": json.dumps(decision)}, "finish_reason": "stop"}],
                                        "usage": {"total_tokens": tokens}})

    receipts = []
    with pytest.raises(PromptFilterError) as error:
        asyncio.run(filter_user_prompts(
            "A fictional shot",
            transport=httpx.MockTransport(respond), usage_sink=receipts.append,
        ))
    assert error.value.status_code < 500

    outbox = UsageDatabase(
        dict.fromkeys(("MARIA_DB_HOST", "MARIA_DB_PORT", "MARIA_DB_USER", "MARIA_DB_PASSWORD"), "test"),
        tmp_path / "outbox.sqlite3",
    )
    record_request_usage(SimpleNamespace(usage_database=outbox), receipts,
                         {"db_name": "test_db", "chatbotid": "bot", "usageLogEnabled": True},
                         request_id="rejected-request", job_type="shortform_previs", state="failed")

    records = {item["data"]["model"]: item["data"] for item in outbox.pending()}
    model = "google/gemma-4-26B-A4B-it"
    assert set(records) == {model}
    assert records[model]["provider"] == "gemma"
    assert records[model]["total_tokens"] == 55
    assert all(row["job_id"] == "rejected-request" for row in records.values())
    usage = json.loads(records[model]["raw_usage"])
    assert usage["stages"] == {
        "scene_admission": {"calls": 1, "tokens": 25},
        "content_moderation_admission": {"calls": 1, "tokens": 30},
    }


def test_gemma_moderation_can_block_and_console_off_keeps_injection_check():
    import asyncio
    import pytest
    from ai_video.video_higgsfield_jutsu.python_backend.policy.prompt_filter import (
        PROMPT_FILTER_MODEL, PromptFilterError, filter_user_prompts,
    )

    stages = []

    async def request(path, payload):
        assert path == "responses"
        assert payload["model"] == PROMPT_FILTER_MODEL
        stage = payload["text"]["format"]["name"]
        stages.append(stage)
        decision = {
            "scene_admission": {"injection": False, "category": "none", "sexual_level": 0,
                                "violence_level": 0, "sexual_reason": "", "violence_reason": ""},
            "prompt_injection_admission": {"injection": False, "category": "none"},
            "content_moderation_admission": {"sexual": False, "sexual_minors": False, "graphic_violence": True},
        }[stage]
        return {"status": "completed", "output": [{"type": "message", "content": [
            {"type": "output_text", "text": json.dumps(decision)},
        ]}]}

    with pytest.raises(PromptFilterError, match="잔혹"):
        asyncio.run(filter_user_prompts("A fictional shot", request=request))
    assert set(stages) == {"scene_admission", "content_moderation_admission"}
    stages.clear()
    result = asyncio.run(filter_user_prompts("A fictional shot", request=request, content_filter_enabled=False))
    assert stages == ["prompt_injection_admission"]
    assert result["injectionModel"] == PROMPT_FILTER_MODEL
    assert result["moderationModel"] is None


def test_invalid_worn_style_image_retains_usage():
    import asyncio

    import httpx
    import pytest
    from ai_video.video_higgsfield_jutsu.python_backend.spatial.spatial_guide_generation import (
        GuideError, OpenAIGuideImageEditor,
    )
    from ai_video.video_higgsfield_jutsu.python_backend.usage.stage_usage import STAGE_USAGE_SINK

    editor = OpenAIGuideImageEditor(
        "mock", usage_stage="worn_style_image",
        transport=httpx.MockTransport(lambda req: httpx.Response(
            200, headers={"x-request-id": "image-1"}, json={"data": [], "usage": {"total_tokens": 60}},
        )),
    )
    receipts = []

    async def run():
        token = STAGE_USAGE_SINK.set(receipts.append)
        try:
            await editor({"prompt": "A wardrobe reference"})
        finally:
            STAGE_USAGE_SINK.reset(token)

    with pytest.raises(GuideError):
        asyncio.run(run())

    [row] = receipts
    assert row["modality"] == "image"
    assert row["raw_usage"]["call_stage"] == "worn_style_image"
    assert (row["total_tokens"], row["provider_request_id"], row["call_status"]) == (60, "image-1", "failed")


def test_guide_image_auth_failure_surfaces_status_without_provider_body():
    import asyncio

    import httpx
    import pytest
    from ai_video.video_higgsfield_jutsu.python_backend.spatial.guide_gate import (
        guide_decision, guide_failure_summary, guide_gate_diagnostic,
    )
    from ai_video.video_higgsfield_jutsu.python_backend.spatial.spatial_guide_generation import (
        GuideImageRequestError, OpenAIGuideImageEditor,
    )

    transport = httpx.MockTransport(lambda request: httpx.Response(
        401, json={'error': {'message': 'sensitive example supplied by provider'}},
    ))
    editor = OpenAIGuideImageEditor('mock', transport=transport)
    with pytest.raises(GuideImageRequestError) as failure:
        asyncio.run(editor({'prompt': 'A room'}))
    guide = {'index': 0, 'status': 'unknown', 'generationHttpStatus': failure.value.provider_status}
    decision = guide_decision(guide, image_available=False, force=True)
    report = guide_gate_diagnostic(guide, decision, image_available=False)
    assert decision == {'action': 'block', 'reason': 'guide_image_unavailable'}
    assert report['generationHttpStatus'] == 401
    assert '인증이 거부' in guide_failure_summary(guide, decision['reason'])
    assert 'sensitive example' not in str(failure.value)


def test_malformed_chat_response_retains_provider_metering(monkeypatch):
    import asyncio
    from types import SimpleNamespace

    import httpx
    from ai_video.model_gateway import routing
    from ai_video.video_higgsfield_jutsu.python_backend.usage.ai_usage import model_attempt_meter

    route = SimpleNamespace(model="gemma-test", provider="gemma", api_key="mock",
                            base_url="https://test.example", options={})
    monkeypatch.setattr(routing, "resolve_model", lambda *args, **kwargs: route)
    receipts = []

    async def run():
        transport = httpx.MockTransport(lambda req: httpx.Response(
            200, json={"id": "chat-1", "choices": [], "usage": {"prompt_tokens": 20, "total_tokens": 43}},
        ))
        async with httpx.AsyncClient(transport=transport) as client:
            body = {"model": "gemma-test", "input": "mock"}
            response = await routing.routed_post(client, None, "responses", body, config={},
                                                 allow_fallback=False,
                                                 on_attempt=model_attempt_meter("responses", body, receipts.append))
        return response

    assert asyncio.run(run()).status_code == 502
    [row] = receipts
    assert (row["provider_request_id"], row["input_tokens"], row["total_tokens"]) == ("chat-1", 20, 43)
