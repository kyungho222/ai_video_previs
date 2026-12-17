import json
import logging

from ai_video.video_higgsfield_jutsu.python_backend.video.camera_mp4 import wan_reference_trace
from ai_video.video_higgsfield_jutsu.python_backend.video.submission_diagnostics import log_object_delivery
from ai_video.video_higgsfield_jutsu.python_backend.audio.voice_diagnostics import record_voice_trace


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
            'vocalCueContract': [{'speakers': ['registered'], 'text': '안녕', 'start': 1, 'end': 3,
                                  'mode': 'speech', 'language': 'ko'}],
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
    assert 'WAN 오디오 생성 켬 · 첨부 참조 음원 0개' in caplog.text
    assert '계약 1~3초 · woman · 대사 · 언어 ko · 텍스트 보이스 1/1' in caplog.text
    assert '안녕' not in caplog.text
    assert caplog.records[-1].getMessage().splitlines() == [
        '[video-object-delivery] 작업 job · WAN wan3.0-video · 오디오 생성 켬',
        '  woman',
        '    착용 이미지 1',
        '    외형 이미지 2 (얼굴 크롭 미사용)',
        '    의상 한복',
        '    보이스 설명 원문 확인',
        '    대사 1개 (1~3초)',
        '  mirror',
        '    연결 이미지 없음',
        '  이미지 3 Unlinked clothing · 첨부',
        '    프롬프트에서 객체 연결 미확인',
    ]


def test_wan_speech_log_distinguishes_attached_master_and_omits_other_segments(caplog):
    metadata = {
        'voiceMaster': {'hasMusic': False},
        'deliveryDirection': {'vocalCueContract': [
            {'text': 'later line', 'speakers': ['actor'], 'start': 16, 'end': 18, 'mode': 'speech'},
            {'text': 'earlier line', 'speakers': ['actor'], 'start': 2, 'end': 4, 'mode': 'speech'},
        ]},
    }
    with caplog.at_level(logging.INFO, logger='uvicorn.error'):
        log_object_delivery('job', 'wan', 'wan3.0-video', 'earlier line\nlater line', metadata, [],
                            native_audio=False, reference_audio_count=1,
                            segment={'index': 2, 'start': 15, 'end': 20})
    message = next(record.getMessage() for record in caplog.records
                   if record.getMessage().startswith('[wan-speech-delivery]'))
    assert '구간 2 · 별도 음원 합성 · 첨부 참조 음원 1개' in message
    assert '계약 16~18초' in message and '계약 2~4초' not in message


def test_wan_reference_summary_uses_korean_lines_without_raw_metadata(caplog):
    with caplog.at_level(logging.INFO, logger='uvicorn.error'):
        wan_reference_trace('job', {'jobId': 'previs'}, image_count=2,
                            segment={'index': 2, 'start': 15, 'end': 25})
    assert caplog.records[-1].getMessage().splitlines() == [
        '[wan-reference] 작업 job · 참조 영상 제출',
        '  원본 프리비즈 previs',
        '  카메라·배치 영상 · 구간 2 (15~25초)',
        '  참조 이미지 2장',
    ]


def test_submission_log_reports_contract_binding_missing_from_prompt(caplog):
    metadata = {'executionContract': {'assetBindings': [
        {'assetId': 'coat', 'objectId': 'woman', 'purpose': 'wear'},
    ]}}
    with caplog.at_level(logging.INFO, logger='uvicorn.error'):
        log_object_delivery('job', 'wan', 'wan3.0-video', 'Image 1: object reference for Coat.',
                            metadata, [{'id': 'coat', 'role': 'object', 'label': 'Coat'}],
                            native_audio=True, reference_audio_count=0)
    assert '내부 연결 woman(착용)\n    프롬프트에서 객체 연결 미확인' in caplog.text


def test_wan_visual_trace_reports_reference_bytes_and_unconfirmed_background(caplog):
    metadata = {'characterDirection': {'cast': [{'character_id': 'char', 'source_object_ids': ['man'],
                 'asset_refs': [{'asset_id': 'portrait'}]}]},
                'identityReferenceProjection': [{'assetId': 'portrait', 'status': 'unverified',
                                                 'reason': 'face_identity_ambiguous'}]}
    images = [{'id': 'room', 'role': 'background', 'sha256': 'a' * 64},
              {'id': 'portrait', 'role': 'character', 'sha256': 'b' * 64}]
    with caplog.at_level(logging.INFO, logger='uvicorn.error'):
        log_object_delivery('job', 'wan', 'wan3.0-video', 'Image 2: character reference for man.',
                            metadata, images, native_audio=True, reference_audio_count=0)
    assert '[wan-visual-reference]' in caplog.text
    assert '배경 이미지 [1] · 공간 참조 지시 미확인' in caplog.text
    assert 'assetId=portrait' in caplog.text and 'sha256=bbbbbbbbbbbb' in caplog.text
    assert '내부 외형 대상 man · 제출문 외형 대상 man' in caplog.text
    assert '얼굴 크롭 미적용(face_identity_ambiguous)' in caplog.text


def test_output_review_uses_actual_panel_order_for_face_and_resolved_clothes():
    from ai_video.video_higgsfield_jutsu.python_backend.video.validation import output_review_cast

    cast = {'cast': [{'character_id': 'profile', 'source_object_ids': ['man'],
                     'asset_refs': [{'asset_id': 'portrait', 'bbox': [0, 0, .5, 1]}],
                     'appearance': {'clothing': '교복', 'hair': '검은 머리'}}]}
    appearance = {'states': [{'object': 'man', 'appearance': {'clothing': '코트'}}]}
    images = [{'id': 'room', 'role': 'background'}, {'id': 'portrait', 'role': 'character'}]
    result = output_review_cast(cast, appearance, images)
    assert result[0]['registeredIdentityImages'] == [{'imageIndex': 2, 'panel': [0, 0, .5, 1]}]
    assert result[0]['appearance'] == {'hair': '검은 머리'}


def test_event_background_extends_the_depicted_region_even_with_an_object_binding(caplog):
    from ai_video.video_higgsfield_jutsu.python_backend.video.event_delivery import build_event_delivery
    from ai_video.video_higgsfield_jutsu.python_backend.video.policy import BACKGROUND_USE

    images = [{'id': 'room', 'role': 'background', 'label': 'living room'}]
    contract = {'assetBindings': [{'assetId': 'room', 'objectId': 'tree', 'purpose': 'environment'}]}
    opts = {'duration': 5, 'prompt': '', 'scenarioDirection': {'title': '인사', 'summary': '',
            'scenes': [{'title': '야외', 'prompt': '거리에서 손을 흔든다.'}]}}
    delivery = build_event_delivery(opts, contract, provider='wan', mode='video', assets=images)
    assert f'Image 1: {BACKGROUND_USE}.' in delivery['prompt']
    assert 'beyond the image edges into the same location' in delivery['prompt']
    assert 'reframe from the directed viewpoint' in delivery['prompt']
    assert 'fixed furniture in place with natural parallax' in delivery['prompt']
    assert 'reference for tree' not in delivery['prompt']
    with caplog.at_level(logging.INFO, logger='uvicorn.error'):
        log_object_delivery('job', 'wan', 'wan3.0-video', delivery['prompt'], {}, images,
                            native_audio=True, reference_audio_count=0)
    assert '이미지 1 living room · 첨부\n    공간 일부·확장 참조 지시' in caplog.text

    expanded = [{**images[0], 'locationWindow': [0, 5]}]
    result = build_event_delivery(opts, contract, provider='wan', mode='video', assets=expanded)
    assert 'Image 1: expanded location reference for 0–5s' in result['prompt']
    assert 'beyond the image edges into the same location' in result['prompt']
    assert 'Video 1: framing, camera moves' in result['prompt']
    with caplog.at_level(logging.INFO, logger='uvicorn.error'):
        log_object_delivery('expanded', 'wan', 'wan3.0-video', result['prompt'], {}, expanded,
                            native_audio=True, reference_audio_count=0)
    assert '공간 일부·확장 참조 이미지 [1]' in caplog.text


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
            assert 'Reuse a matching background object for each role and position' in delivery['prompt']
            assert 'Count reused objects toward the authored total. Never add a duplicate.' in delivery['prompt']
            assert '트리 (tree)\n    연결 이미지 없음\n    WAN 배경 내 동일 객체 우선 활용 · 필요 시 생성' in caplog.text
            entries = [row.getMessage() for row in caplog.records
                       if row.getMessage().startswith('[wan-unreferenced-object]')]
            assert len(entries) == 1
            assert '트리 (tree)' in entries[0]
            assert '배경 참조 이미지 3번' in entries[0]
            assert 'cup' not in entries[0]


def test_unreferenced_submission_groups_positions_and_common_policy(caplog):
    from ai_video.video_higgsfield_jutsu.python_backend.video.policy import BACKGROUND_USE

    prompt = ('Previs staging: opening keyboard in_frame right/middle; opening mouse in_frame center/middle\n'
              'Unreferenced object keyboard: 키보드 1.\nUnreferenced object mouse: 마우스 1.\n'
              f'Image 1: {BACKGROUND_USE}.')
    with caplog.at_level(logging.INFO, logger='uvicorn.error'):
        log_object_delivery('job', 'wan', 'wan3.0-video', prompt, {},
                            [{'id': 'office', 'role': 'background'}], native_audio=False,
                            reference_audio_count=0, segment={'index': 2, 'start': 5, 'end': 10})

    entries = [row.getMessage().splitlines() for row in caplog.records
               if row.getMessage().startswith('[wan-unreferenced-object]')]
    assert entries == [[
        '[wan-unreferenced-object] 작업 job · 구간 2 · 제출 · 전용 에셋 없는 객체 2개',
        '  배경 참조 이미지 1번 · 대응 객체 우선 활용, 없으면 생성',
        '  키보드 1 (keyboard) · 시작 화면 안, 오른쪽 중단',
        '  마우스 1 (mouse) · 시작 화면 안, 중앙 중단',
    ]]


def test_unreferenced_result_groups_findings_and_uses_exact_object_ids(caplog):
    from ai_video.video_higgsfield_jutsu.python_backend.video.submission_diagnostics import (
        log_unreferenced_object_review,
    )

    prompt = 'Unreferenced object candidate_2: 키보드 2.\nUnreferenced object candidate_20: 마우스 2.'
    checks = [
        {'category': 'staging', 'status': 'issue', 'detail': 'candidate_20 moved.', 'times': [5]},
        {'category': 'identity', 'status': 'pass', 'detail': 'candidate_2 matches.', 'times': [0]},
    ]
    with caplog.at_level(logging.INFO, logger='uvicorn.error'):
        log_unreferenced_object_review('job', prompt, checks)
    assert [record.getMessage().splitlines() for record in caplog.records] == [[
        '[wan-unreferenced-object] 작업 job · 결과 검수 · 전용 에셋 없는 객체 2개',
        '  마우스 2 (candidate_20) · 공간·배치 5초',
        '  객체 ID가 명시된 개별 문제 기록 없음 1개',
    ]]

def test_wan_mp4_log_shows_guide_without_missing_first_frame_notice(caplog):
    with caplog.at_level(logging.INFO, logger='uvicorn.error'):
        wan_reference_trace('job', {'jobId': 'previs'}, image_count=3,
                            guide_image_index=3, guide_status='unverified')
    assert '시작 프레임 미지정' not in caplog.text
    assert '공간가이드 Image 3 · reference_image · 첫 장면 구도 참조 · 검증 미확정' in caplog.text


def test_wan_first_frame_log_identifies_explicit_opening_input(caplog):
    with caplog.at_level(logging.INFO, logger='uvicorn.error'):
        wan_reference_trace('job', {}, image_count=0, first_frame_count=1, has_video=False)
    assert '시작 프레임 지정 · first_frame 1장' in caplog.text
    assert 'MP4 참조와 first_frame 동시 제출 불가' not in caplog.text
def test_object_delivery_labels_replicate_models_by_model_family(caplog):
    with caplog.at_level("INFO"):
        for model in ("minimax/h3", "bytedance/seedance-2.0"):
            log_object_delivery("job", "replicate_video", model, "", {}, [],
                                native_audio=True, reference_audio_count=0)

    assert "· minimax/h3 · 오디오 생성 켬" in caplog.text
    assert "시댄스 minimax/h3" not in caplog.text
    assert "· 시댄스 bytedance/seedance-2.0 · 오디오 생성 켬" in caplog.text
