import asyncio
import json
import logging

import httpx
import pytest

from ai_video.model_gateway.routing import FALLBACK_MODEL, routed_post


@pytest.mark.parametrize(('outcome', 'expected_calls', 'expected_warnings'), [
    ('retry_succeeds', 2, 0),
    ('fallback_succeeds', 3, 0),
    ('fallback_times_out', 3, 1),
    ('no_fallback', 1, 1),
])
def test_read_timeout_logs_warn_only_on_final_failure(
    caplog, outcome, expected_calls, expected_warnings,
):
    attempted = []
    metered = []
    model = 'google/gemma-4-26B-A4B-it'

    def respond(request):
        attempted.append(json.loads(request.content)['model'])
        if outcome == 'retry_succeeds' and len(attempted) == 2:
            return httpx.Response(200, json={
                'model': model, 'choices': [{'message': {'content': '{}'}, 'finish_reason': 'stop'}],
            })
        if outcome == 'fallback_succeeds' and attempted[-1] == FALLBACK_MODEL:
            return httpx.Response(200, json={'model': FALLBACK_MODEL, 'status': 'completed', 'output': []})
        raise httpx.ReadTimeout('test', request=request)

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond), timeout=180) as client:
            return await routed_post(
                client, 'test', 'responses',
                {'model': model, 'input': 'scene', 'max_output_tokens': 20000,
                 'text': {'format': {'type': 'json_schema', 'name': 'previs_scene_design', 'schema': {}}}},
                config={}, allow_fallback=outcome != 'no_fallback',
                on_attempt=lambda provider, name, response, failure, latency_ms: metered.append(failure),
            )

    with caplog.at_level(logging.DEBUG, logger='uvicorn.error'):
        if expected_warnings:
            with pytest.raises(httpx.ReadTimeout):
                asyncio.run(run())
        else:
            assert asyncio.run(run()).is_success

    assert len(attempted) == len(metered) == expected_calls
    assert metered[0] == 'ReadTimeout'
    logs = [record for record in caplog.records if '[model-routing]' in record.getMessage()]
    warnings = [record.getMessage() for record in logs if record.levelno >= logging.WARNING]
    assert len(warnings) == expected_warnings
    timeout = next(record.getMessage() for record in logs if 'code=ReadTimeout' in record.getMessage())
    assert 'stage=previs_scene_design' in timeout
    assert '읽기 제한 180초' in timeout
    assert '출력 토큰 상한 20000' in timeout


def test_previs_design_outer_retry_also_suppresses_recovered_warning(caplog, monkeypatch):
    from ai_video.video_higgsfield_jutsu.python_backend.integrations import model_client

    monkeypatch.setattr(model_client, 'openai_routing_options', dict)
    model = 'google/gemma-4-26B-A4B-it'
    attempts = []

    def respond(request):
        attempts.append(request)
        if len(attempts) == 1:
            raise httpx.ReadTimeout('test', request=request)
        return httpx.Response(200, json={
            'model': model, 'choices': [{'message': {'content': '{}'}, 'finish_reason': 'stop'}],
        })

    async def no_sleep(delay):
        pass

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond), timeout=180) as client:
            return await model_client.request_openai(
                client, 'test', 'responses',
                {'model': model, 'input': 'scene',
                 'text': {'format': {'type': 'json_schema', 'name': 'previs_scene_design', 'schema': {}}}},
                lambda *args: None, allow_fallback=False, sleep=no_sleep,
            )

    with caplog.at_level(logging.DEBUG, logger='uvicorn.error'):
        assert asyncio.run(run())['status'] == 'completed'

    assert len(attempts) == 2
    assert not [record for record in caplog.records
                if '[model-routing]' in record.getMessage() and record.levelno >= logging.WARNING]


@pytest.mark.parametrize(('failure', 'allow_fallback', 'expected'), [
    (httpx.ReadTimeout, True, [('gemma', 90), ('luna', 180)]),
    (httpx.ConnectError, True, [('gemma', 90), ('gemma', 90), ('luna', 180)]),
    (httpx.ReadTimeout, False, [('gemma', 180)]),
])
def test_initial_gemma_read_deadline_only_speeds_up_read_timeout_fallback(
    failure, allow_fallback, expected,
):
    model = 'google/gemma-4-26B-A4B-it'
    calls = []

    def respond(request):
        requested = json.loads(request.content)['model']
        timeout = request.extensions['timeout']
        assert timeout['connect'] == 15
        calls.append(('gemma' if requested == model else 'luna', timeout['read']))
        if requested == model:
            raise failure('test', request=request)
        return httpx.Response(200, json={'model': FALLBACK_MODEL, 'status': 'completed', 'output': []})

    async def run():
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(respond), timeout=httpx.Timeout(180, connect=15),
        ) as client:
            return await routed_post(
                client, 'test', 'responses', {'model': model, 'input': 'scene'}, config={},
                allow_fallback=allow_fallback, gemma_fallback_read_timeout=90,
            )

    if allow_fallback:
        result = asyncio.run(run())
        assert result.extensions['model_route']['model'] == FALLBACK_MODEL
    else:
        with pytest.raises(failure):
            asyncio.run(run())
    assert calls == expected


def test_openai_unauthorized_stops_same_key_retry_and_redacts_provider_detail(caplog):
    model = 'gpt-6.1-terra'
    attempts = []

    def respond(request):
        attempts.append(json.loads(request.content)['model'])
        return httpx.Response(401, headers={'x-request-id': 'req_test'}, json={
            'error': {'code': 'invalid_api_key', 'message': 'Incorrect API key provided: sk-proj-****TAIL'},
        })

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            return await routed_post(client, 'test', 'responses', {
                'model': model, 'input': 'scene',
                'text': {'format': {'name': 'scenario_dialogue_intent'}},
            }, config={})

    with caplog.at_level(logging.DEBUG, logger='uvicorn.error'):
        assert asyncio.run(run()).status_code == 401

    assert attempts == [model]
    assert 'code=invalid_api_key' in caplog.text
    assert 'provider_request_id=req_test' in caplog.text
    assert 'selected=none' in caplog.text
    assert 'TAIL' not in caplog.text
