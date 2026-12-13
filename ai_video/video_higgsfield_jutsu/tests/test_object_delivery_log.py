import logging

from ai_video.video_higgsfield_jutsu.python_backend.video.camera_mp4 import wan_reference_trace
from ai_video.video_higgsfield_jutsu.python_backend.video.submission_diagnostics import log_object_delivery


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
        '  woman · 착용 이미지 1 · 외형 이미지 2 · 의상 한복 · 보이스 전달 · 대사 1개 (1~3초)',
        '  mirror · 연결 이미지 없음',
        '  이미지 3 Unlinked clothing · 대상 미연결',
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
