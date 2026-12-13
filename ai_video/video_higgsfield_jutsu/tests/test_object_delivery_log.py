import json
import logging

from ai_video.video_higgsfield_jutsu.python_backend.video.camera_mp4 import wan_reference_trace
from ai_video.video_higgsfield_jutsu.python_backend.video.submission_diagnostics import log_object_delivery
from ai_video.video_higgsfield_jutsu.python_backend.voice_diagnostics import record_voice_trace


def test_failed_cues_log_prompt_evidence_and_mismatch_without_dialogue(caplog):
    metadata = {'characterDirection': {'cast': [{'character_id': 'char', 'source_object_ids': ['actor'],
                 'voice_profile_id': 'profile'}]},
                'vocalOverlap': {'cues': [{'speaker_ids': ['char'], 'text': text, 'start': 1}
                                          for text in ('안녕.', '반가워.')]}}
    prompt = 'ASSIGNED CUES\n' + json.dumps([{'text': '안녕.', 'speakers': ['actor'],
                                            'voiceRefs': ['different'], 'start': 2}], ensure_ascii=False)
    with caplog.at_level(logging.INFO, logger='uvicorn.error'):
        record_voice_trace('job', {}, metadata, prompt, stage='submission_boundary')
    assert '발화 전달 0/2' in caplog.text and '큐 파싱 parsed' in caplog.text
    assert '대사 1 · 기대 화자 actor · 제출문 원문 있음' in caplog.text
    assert '보이스 참조 actor 불일치' in caplog.text and 'start 불일치' in caplog.text
    assert '대사 2 · 기대 화자 actor · 제출문 원문 미확인 · 파싱된 동일 대사 후보 없음' in caplog.text
    assert '안녕.' not in caplog.text and '반가워.' not in caplog.text


def test_submission_log_distinguishes_sent_wardrobe_from_a_generic_reference(caplog):
    metadata = {
        'executionContract': {'execution': {'subjects': [
            {'id': 'woman', 'kind': 'human'}, {'id': 'mirror', 'kind': 'prop'},
        ]}},
        'characterDirection': {'cast': [{
            'character_id': 'registered', 'source_object_ids': ['woman'],
            'voice_description': 'Bright voice', 'voice_profile_id': 'profile',
            'asset_refs': [{'asset_id': 'portrait'}],
        }]},
        'deliveryDirection': {
            'appearanceTimeline': {'states': [{'id': 1, 'object': 'woman',
                                              'appearance': {'clothing': '한복'}}]},
            'vocalVoiceBindings': {'registered': {'voice_description': 'Bright voice'}},
            'vocalCueContract': [{'speakers': ['registered'], 'text': '안녕', 'start': 1, 'end': 3}],
        },
    }
    images = [{'id': 'wardrobe', 'role': 'object'}, {'id': 'portrait', 'role': 'character'},
              {'id': 'unused', 'role': 'object', 'label': 'Unlinked clothing'}]
    prompt = ('woman [0–5s]: clothing=한복\n'
              'Image 1: clothing worn by woman throughout; do not stage it separately.\n'
              'Image 2: character reference for woman.\nImage 3: object reference for Unlinked clothing.\n'
              'A is the on-screen character woman. Voice profile: Bright voice\nA: "안녕"')
    with caplog.at_level(logging.INFO, logger='uvicorn.error'):
        log_object_delivery('job', 'wan', 'wan3.0-video', prompt, metadata, images,
                            native_audio=True, reference_audio_count=0)
    assert caplog.records[-1].getMessage().splitlines() == [
        '[video-object-delivery] 작업 job · WAN wan3.0-video · 오디오 생성 켬',
        '  woman · 착용 이미지 1 · 외형 이미지 2 (얼굴 크롭 미사용) · 의상 한복 · 보이스 설명 원문 확인 · 대사 1개 (1~3초)',
        '  mirror · 연결 이미지 없음',
        '  이미지 3 Unlinked clothing · 첨부 · 프롬프트에서 객체 연결 미확인',
    ]


def test_wan_reference_summary_uses_korean_lines_without_raw_metadata(caplog):
    with caplog.at_level(logging.INFO, logger='uvicorn.error'):
        wan_reference_trace('job', {'jobId': 'previs'}, image_count=2, first_frame_count=1,
                            segment={'index': 2, 'start': 15, 'end': 25})
    assert caplog.records[-1].getMessage().splitlines() == [
        '[wan-reference] 작업 job · 참조 영상 제출',
        '  원본 프리비즈 previs',
        '  카메라·배치 영상 · 구간 2 (15~25초)',
        '  참조 이미지 2장 · 시작 이미지 1장',
    ]


def test_event_background_is_scene_wide_even_with_an_object_binding(caplog):
    from ai_video.video_higgsfield_jutsu.python_backend.video.event_delivery import build_event_delivery
    from ai_video.video_higgsfield_jutsu.python_backend.video.policy import BACKGROUND_USE

    images = [{'id': 'room', 'role': 'background', 'label': 'living room'}]
    contract = {'assetBindings': [{'assetId': 'room', 'objectId': 'tree', 'purpose': 'environment'}]}
    opts = {'duration': 5, 'prompt': '', 'scenarioDirection': {'title': '인사', 'summary': '',
            'scenes': [{'title': '야외', 'prompt': '거리에서 손을 흔든다.'}]}}
    delivery = build_event_delivery(opts, contract, provider='wan', mode='video', assets=images)
    assert f'Image 1: {BACKGROUND_USE}.' in delivery['prompt']
    assert 'reference for tree' not in delivery['prompt']
    with caplog.at_level(logging.INFO, logger='uvicorn.error'):
        log_object_delivery('job', 'wan', 'wan3.0-video', delivery['prompt'], {}, images,
                            native_audio=True, reference_audio_count=0)
    assert '이미지 1 living room · 첨부 · 장면 전체 배경 우선 적용 지시' in caplog.text


def test_wan_generates_only_the_unreferenced_scene_object(caplog):
    from ai_video.video_higgsfield_jutsu.python_backend.video.event_delivery import build_event_delivery
    subjects = [{'id': 'woman1', 'kind': 'human'}, {'id': 'woman2', 'kind': 'human'},
                {'id': 'tree', 'kind': 'prop', 'label': '트리'}, {'id': 'cup', 'kind': 'prop'}]
    contract = {'execution': {'subjects': subjects}, 'assetBindings': [
        {'assetId': 'room', 'objectId': 'tree', 'purpose': 'environment'},
        {'assetId': 'cup-photo', 'objectId': 'cup', 'purpose': 'prop'}]}
    cast = [{'character_id': ident, 'source_object_ids': [ident],
             'asset_refs': [{'asset_id': ident}]} for ident in ('woman1', 'woman2')]
    images = [{'role': 'character', 'id': actor['character_id']} for actor in cast]
    images.extend([{'role': 'background', 'id': 'room'}, {'role': 'object', 'id': 'cup-photo'}])
    opts = {'duration': 5, 'prompt': '', 'scenarioDirection': {'title': '인사', 'summary': '',
            'scenes': [{'title': '거실', 'prompt': '트리 옆에 선다.'}]}}
    for provider in ('wan', 'replicate_video'):
        delivery = build_event_delivery(opts, contract, provider=provider, mode='video', assets=images, cast=cast)
        lines = [line for line in delivery['prompt'].splitlines() if line.startswith('Unreferenced object ')]
        assert lines == (['Unreferenced object tree: 트리.'] if provider == 'wan' else [])
        if provider == 'wan':
            with caplog.at_level(logging.INFO, logger='uvicorn.error'):
                log_object_delivery('job', provider, 'wan3.0-video', delivery['prompt'],
                                    {'executionContract': contract}, images, native_audio=True, reference_audio_count=0)
            assert 'Reuse a matching object already in the background' in delivery['prompt']
            assert 'Count reused objects toward the authored total. Never add a duplicate.' in delivery['prompt']
            assert '트리 (tree) · 연결 이미지 없음 · WAN 배경 내 동일 객체 우선 활용 · 필요 시 생성' in caplog.text
            assert 'job=job stage=submission object=tree label=트리' in caplog.text
            assert 'asset=none policy=background_match_or_generate backgroundImages=[3]' in caplog.text
            assert 'stage=submission object=cup' not in caplog.text
