"""Regression coverage for the provider-bound prompt cleanup."""
import json

from .video.prompt_sections import finalize_submission_prompt


def test_cleanup_preserves_visual_actions_and_repeated_authorized_cues():
    cues = [
        {"text": "안녕하세요!", "speakers": ["actor"], "start": 0, "end": 1},
        {"text": "안녕하세요!", "speakers": ["actor"], "start": 2, "end": 3},
    ]
    voice = 'VOICE DIALOGUE\nASSIGNED CUES\n[Cue 1] "안녕하세요!"\n[Cue 2] "안녕하세요!"'
    actions = [
        {"action": "speak", "object": "actor", "channel": "vocal", "time": [0, 1]},
        {"action": "speak", "object": "actor", "channel": "vocal", "time": [1, 2]},
        {"action": "wave", "object": "actor", "time": [2, 3]},
    ]
    prompt = voice + "\n\nKEY ACTIONS\n" + json.dumps(actions) + (
        "\n\nUSER CONTEXT\n안녕하세요! 안녕하세요!\n- Camera: medium shot."
        "\n\nCOMMON POLICIES\nPreserve timing."
    )
    final, report = finalize_submission_prompt(prompt, cues)
    assert voice in final
    assert "안녕하세요! 안녕하세요!" not in final
    assert "- Camera: medium shot." in final
    assert json.loads(final.split("KEY ACTIONS\n")[1].split("\n\n")[0]) == actions[1:]
    assert report["removedSpeechActions"] == 1
    assert report["removedDialogueLines"] == 1
    assert finalize_submission_prompt(final, cues)[0] == final


def test_skips_ambiguous_source_and_preserves_clip_audio_and_template():
    cues = [{"text": "가요!", "speakers": ["actor"], "start": 7, "end": 8}]
    prompt = "USER CONTEXT\n가요!\n행동: 가요!라고 외치며 걷는다.\n\nCLIP AUDIO\nNo dialogue."
    final, report = finalize_submission_prompt(prompt, cues, segmented=True)
    assert "USER CONTEXT\n가요!" not in final
    assert "행동: 가요!라고 외치며 걷는다." in final
    assert final.endswith("CLIP AUDIO\nNo dialogue.")
    assert report["removedDialogueLines"] == 1
    assert finalize_submission_prompt(prompt, cues, user_template=True)[0] == prompt

def test_single_wan_shares_only_identical_explicit_scene_settings():
    prompt = ('USER CONTEXT\n씬 1. 시작\n- 행동: 손을 든다.\n- 배경: 공원\n'
              '씬 2. 끝\n- 행동: 손을 내린다.\n- 배경: 공원\n\nCOMMON POLICIES\nKeep timing.')
    result, stats = finalize_submission_prompt(prompt, wan_single=True)
    assert result.count('- 배경: 공원') == 1 and stats['sharedBackgroundDuplicates'] == 1
    assert '손을 든다.' in result and '손을 내린다.' in result
    assert finalize_submission_prompt(result, wan_single=True)[0] == result
    for original in [prompt.replace('배경: 공원', '배경: 집', 1), prompt.replace('- 배경: 공원\n', '', 1)]:
        assert finalize_submission_prompt(original, wan_single=True)[0] == original
    assert finalize_submission_prompt(prompt)[0] == prompt


def test_inline_dialogue_requires_exact_speaker_words_and_time():
    cues = [{'text':'안녕', 'speakers':['actor'], 'start':1, 'end':3}]
    line = '- 대사: actor (1~3초): "안녕"'
    prompt = 'VOICE DIALOGUE\nASSIGNED CUES\nactor: "안녕"\n\nUSER CONTEXT\n' + line + '\n'
    assert line not in finalize_submission_prompt(prompt, cues, wan_single=True)[0]
    for different in [line.replace('actor','other'), line.replace('1~3','2~3'), line + ' 하고 웃는다.']:
        assert different in finalize_submission_prompt(prompt.replace(line,different), cues, wan_single=True)[0]

