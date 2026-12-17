import asyncio
from array import array

import cv2
import numpy as np

from ai_video.video_higgsfield_jutsu.python_backend.audio.bgm import audio_activity_windows
from ai_video.video_higgsfield_jutsu.python_backend.video import results, validation


def test_audio_energy_distinguishes_early_signal_from_allowed_window():
    sample_rate = 800
    pcm = array('h')
    for sample in range(sample_rate * 12):
        second = sample / sample_rate
        value = 3500 if 3 <= second < 3.5 or 7.54 <= second < 10.5 else 0
        pcm.extend((value, -value))
    evidence = audio_activity_windows(pcm.tobytes(), [[7.5, 11.25]], sample_rate=sample_rate)
    assert evidence['firstActivity'] == 3
    assert evidence['activityWindows'] == [[3, 3.5], [7.54, 10.5]]
    assert evidence['outsideDialogueWindows'] == [[3, 3.5]]
    assert evidence['scope'] == 'audio_energy_only'


def test_native_audio_outside_dialogue_windows_is_retained(monkeypatch, caplog):
    caplog.set_level("INFO", logger="uvicorn.error")
    async def inspect_track(_candidate):
        return True

    async def measure(_candidate, _windows):
        return {'status': 'measured', 'firstActivity': 3, 'outsideDialogueCount': 1}

    async def remove(_candidate):
        raise AssertionError('native ambience was removed')

    monkeypatch.setattr(results, 'inspect_native_audio', inspect_track)
    monkeypatch.setattr(results, 'inspect_audio_activity', measure)
    monkeypatch.setattr(results, 'remove_native_audio', remove)
    for windows in ([[7.5, 11.25]], []):
        evidence = asyncio.run(results.finish_video_audio('video.mp4', None, {'voiceEnabled': True},
                                dialogue_windows=windows, job_id='job'))
        assert evidence['audioTimingEvidence']['muteAction'] == 'none'
        assert evidence['audioTimingEvidence']['after']['firstActivity'] == 3
        assert not evidence['nativeAudioRemoved']
        assert evidence['lipSync'] == 'not_assessed'

    messages = [record.getMessage() for record in caplog.records]
    assert len(messages) == 2
    assert all('구간 밖 소리 1건' in message and 'outsideDialogueCount' not in message
               for message in messages)


def test_missing_requested_voice_track_keeps_warning_detail(monkeypatch, caplog):
    async def inspect_track(_candidate):
        return False

    monkeypatch.setattr(results, 'inspect_native_audio', inspect_track)
    evidence = asyncio.run(results.finish_video_audio('video.mp4', None, {'voiceEnabled': True},
                            voice_expected=True, dialogue_windows=[[0, 5]], job_id='job'))
    assert evidence['issues'] == ['voice_track_missing']
    assert '원본 오디오 트랙 누락' in caplog.text
    assert '"allowedWindows": [[0, 5]]' in caplog.text


def test_repeated_seam_requires_layout_review_and_retains_requested_split(monkeypatch):
    split = np.full((256, 240), 215, dtype=np.uint8)
    split[132:, :] = 52
    normal = np.tile(np.arange(256, dtype=np.uint8)[:, None], (1, 240))
    images = {'open': split, 'middle': split, 'later': normal}
    monkeypatch.setattr(cv2, 'imread', lambda name, _mode: images[name])
    candidates = validation.frame_layout_candidates([
        {'path': 'open', 'time': 0}, {'path': 'middle', 'time': 5}, {'path': 'later', 'time': 10},
    ])
    assert [(row['axis'], row['position'], row['strongTimes']) for row in candidates] == [
        ('horizontal', .516, [0, 5])]
    assert validation.explicit_split_layout_request('상하 화면 분할로 두 화면을 보여 준다')
    assert not validation.explicit_split_layout_request('화면 분할 없이 단일 구도로 촬영한다')

    check = {'category': 'frame_layout', 'status': 'pass', 'detail': '한 화면', 'times': [0, 5]}
    assert validation.ground_frame_layout_check([check], [0, 5, 10], candidates, split_requested=True) is None
    assert validation.ground_frame_layout_check([check], [0, 5, 10], candidates, split_requested=False)
    assert check['status'] == 'unknown'
    assert check['times'] == [0, 5]


def test_layout_issue_requires_a_real_result_timestamp():
    check = {'category': 'frame_layout', 'status': 'issue', 'detail': '상하 분할이 관찰됨', 'times': [5]}
    assert validation.ground_frame_layout_check([check], [0, 5], [], split_requested=False) is None
    assert check['status'] == 'issue'
    assert validation.ground_frame_layout_check([check], [0], [], split_requested=False)
    assert check['status'] == 'unknown'


def test_missing_evidence_cannot_pass_cast_or_layout():
    checks = [{'category': key, 'status': 'pass', 'detail': 'review passed', 'times': []}
              for key in ('cast', 'frame_layout')]
    assert validation.ground_cast_checks(checks, [0, 3])
    assert validation.ground_frame_layout_check(checks, [0, 3], [], split_requested=False)
    assert all(row['status'] == 'unknown' for row in checks)


def test_framing_jump_inside_persistent_split_is_not_confirmed():
    checks = [{'category': 'camera', 'status': 'pass', 'detail': '', 'times': []}]
    findings = [{'pairIndex': 0, 'kind': 'framing_jump', 'detail': 'Abrupt new framing.'}]
    pairs = [{'before': 2.8, 'after': 3.0}]
    result = validation.ground_event_continuity(
        checks, pairs, findings, layout_candidates=[{'times': [0, 2.8, 3.0, 3.2]}])
    assert not result['findings']
    assert result['rejected'][0]['reason'] == 'persistent_split_on_both_frames'
    probes = validation.layout_boundary_probe_indices(
        [{'time': 3.2}, {'time': 3.7333}], [{'times': [2.8, 3.0, 3.2]}],
        {'status': 'measured', 'fps': 30, 'frames': 450})
    assert probes[0] == 99



def test_event_boundary_review_compares_exact_join_and_reports_missing_evidence():
    contract = {'duration': 30, 'execution': {'scenes': [
        {'start': 0, 'end': 8.1818},
        {'start': 8.1818, 'end': 19.0909, 'camera': {'transition': 'continuous'}},
        {'start': 19.0909, 'end': 30, 'camera': {'transition': 'continuous'}},
    ]}}
    assert [pair['time'] for pair in validation.continuity_boundaries(contract)] == [8.1818, 19.0909]
    pairs = validation.continuity_boundaries(contract, segment_starts=[8.166667, 19.1])
    assert [pair['time'] for pair in pairs] == [8.166667, 19.1]
    assert all(pair['before'] < pair['time'] < pair['after'] < min(pair['following']) for pair in pairs)
    schema = validation.execution_review_schema(None, boundary_pairs=pairs)
    assert 'continuityChecks' in schema['required']
    assert 'observations' not in schema['required']
    finding = {'time': 19.1, 'status': 'issue', 'changedFeatures': ['object_count'],
               'detail': '추가 인물이 나타났습니다.'}
    samples = [time for pair in pairs for time in (pair['before'], pair['after'], *pair['following'])]
    assert validation.assess_continuity_checks(pairs, [], samples)['status'] == 'unverified'
    assert validation.assess_continuity_checks(pairs, [finding], samples[:-1])['status'] == 'unverified'
    reviewed = validation.assess_continuity_checks(pairs, [finding], samples)
    assert reviewed['status'] == 'violated'
    assert reviewed['issues'][0]['time'] == 19.1
