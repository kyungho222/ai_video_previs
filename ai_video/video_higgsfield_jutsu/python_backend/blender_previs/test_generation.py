import asyncio
import json
from unittest.mock import AsyncMock

import pytest

from . import generation


def make_job():
    return {
        'id': 'test', 'request': 'A person sits on a bench, then stands.',
        'duration': 5, 'aspect': '16:9', 'chatModel': 'gemma',
        'objectRegistry': {'objects': []},
    }


def make_analysis():
    return {
        'setting': 'A bench on level ground.',
        'continuity': 'Keep the actor and bench in the same scene.',
        'unresolved': [],
        'phases': [{
            'firstFrame': 1, 'lastFrame': 120, 'sourceSection': 0,
            'staging': 'The actor starts seated on the bench.',
            'action': 'Put both feet on the ground, then stand.',
            'camera': 'Fixed full shot with the feet visible.',
            'verification': 'Check seat contact before standing.',
        }],
    }


def test_code_and_repair_consume_one_validated_analysis():
    job = make_job()
    calls = []

    async def request(path, body, *, stage_label):
        calls.append((stage_label, json.loads(body['input'][0]['content'])))
        if len(calls) == 1:
            return {'status': 'completed', 'output_text': json.dumps(make_analysis())}
        return {'output_text': 'import bpy\nresult = ' + str(len(calls))}

    async def run():
        await generation.generate_script(request, job, lambda *_: None)
        await generation.generate_script(request, job, lambda *_: None, repair='Correct the pose.')

    asyncio.run(run())
    assert [stage for stage, _ in calls] == [generation.ANALYSIS_STAGE, generation.STAGE, generation.STAGE]
    assert calls[1][1]['sceneAnalysis'] == calls[2][1]['sceneAnalysis'] == make_analysis()


@pytest.mark.parametrize('invalid', ['frame_gap', 'unresolved', 'truncated'])
def test_incomplete_analysis_continues_to_code(invalid):
    job = make_job()
    analysis = make_analysis()
    if invalid == 'frame_gap':
        analysis['phases'][0]['lastFrame'] = 90
    elif invalid == 'unresolved':
        analysis['unresolved'] = ['The actor placement is unresolved.']
    incomplete = {
        'status': 'incomplete' if invalid == 'truncated' else 'completed',
        'output_text': json.dumps(analysis),
    }
    request = AsyncMock(side_effect=[incomplete, incomplete, {'output_text': 'import bpy\n'}])
    asyncio.run(generation.generate_script(request, job, lambda *_: None))
    assert [call.kwargs['stage_label'] for call in request.await_args_list] == [
        generation.ANALYSIS_STAGE, generation.ANALYSIS_STAGE, generation.STAGE,
    ]
    assert job['directBlenderAnalysis']['status'] == 'incomplete'
    code_request = json.loads(request.await_args.args[1]['input'][0]['content'])
    assert code_request['analysisIssue'] == job['directBlenderAnalysis']['issue']
    assert code_request['scenario'] == job['request']
    if invalid != 'truncated':
        assert code_request['analysisDraft'] == analysis
    assert job['blenderScript']['code'] == 'import bpy\n'


def test_user_revision_combines_previous_script_and_new_request():
    job = make_job()
    job.update(request='Keep the camera fixed.', scenePrompt='A seated person stands. Keep the camera fixed.')
    job['baseSnapshot'] = {'blenderScript': {'code': 'import bpy\nresult = {}\n'},
                           'directBlenderAnalysis': {'status': 'completed', 'plan': make_analysis()}}
    request = AsyncMock(side_effect=[
        {'output_text': json.dumps(make_analysis())},
        {'output_text': 'import bpy\nresult = {"fixed": True}\n'},
    ])
    asyncio.run(generation.generate_script(request, job, lambda *_: None))
    first, second = [json.loads(call.args[1]['input'][0]['content']) for call in request.await_args_list]
    assert first['scenario'] == job['scenePrompt']
    assert first['latestRevision'] == job['request']
    assert first['previousAnalysis'] == make_analysis()
    assert second['previousScript'] == job['baseSnapshot']['blenderScript']['code']
    assert second['latestRevision'] == job['request']


def test_analysis_call_failure_can_still_generate_code():
    job = make_job()
    request = AsyncMock(side_effect=[
        RuntimeError('Analysis request failed'), {'output_text': 'import bpy\n'},
    ])
    asyncio.run(generation.generate_script(request, job, lambda *_: None))
    assert job['directBlenderAnalysis']['status'] == 'incomplete'
    assert request.await_args.kwargs['stage_label'] == generation.STAGE
