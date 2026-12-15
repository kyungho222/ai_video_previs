import asyncio
import json

import httpx

from ai_video.video_higgsfield_jutsu.python_backend.video.camera_mp4 import uses_camera_staging
from ai_video.video_higgsfield_jutsu.python_backend.video.models import resolve_video_model, video_adapters, video_model_adapters
from ai_video.video_higgsfield_jutsu.python_backend.video.preparation import selected_delivery_preflight
from ai_video.video_higgsfield_jutsu.python_backend.video.replicate import HailuoAdapter
from ai_video.video_higgsfield_jutsu.python_backend.video.seedance_assembly import uses_seedance_user_template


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
    adapter, selection = resolve_video_model(models, adapters['wan'], 'replicate_video', 'minimax/h3')
    assert selection['fallbackReason'] is None
    public_adapter, public_selection = resolve_video_model(models, adapters['wan'], None, 'hailuo-03')
    assert public_adapter is adapter
    assert public_selection['requestedModel'] == 'hailuo-03'
    assert public_selection['fallbackReason'] is None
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
