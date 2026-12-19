import pytest


def test_proxy_speech_is_diagnostic_only_and_keeps_mixed_visual_actions():
    from ai_video.video_higgsfield_jutsu.python_backend.video.event_delivery import (
        build_event_delivery, dialogue_gaps, verify_event_delivery,
    )
    opts = options()
    opts.update(prompt='', duration=12)
    opts['scenarioDirection']['scenes'] = [
        {'title': 'Exchange', 'prompt': 'A (1–4s): "Ready?"\nB (2–4s): "Yes."'},
        {'title': 'Pause', 'prompt': 'B breathes out. A looks down.'},
    ]
    contract = {'duration': 12, 'execution': {
        'scenes': [{'sourceCard': 0, 'sourceBeat': 0, 'start': 0, 'end': 6},
                   {'sourceCard': 1, 'sourceBeat': 1, 'start': 6, 'end': 12}],
        'tracks': [{'subject': 'actor_b', 'action': 'speak', 'sourceCard': 1, 'start': 7, 'end': 9}],
    }, 'sceneDirection': {'beats': [
        {'intent': 'B replies to A while closing the book. A lifts her hand.'},
        {'intent': 'B speaks about the plan; A averts her gaze.',
         'continuity': {'mode': 'continue', 'outcome': 'Conversation continues. B sighs.'},
         'actions': [{'subject': 'actor_b', 'action': 'speak'}]},
    ], 'requirements': [{'id': 'line_a', 'kind': 'dialogue', 'beats': [1], 'subjects': ['actor_a']}]}}
    cast = [
        {'character_id': 'cast_a', 'source_object_ids': ['actor_a'], 'label': 'A'},
        {'character_id': 'cast_b', 'source_object_ids': ['actor_b'], 'label': 'B'},
    ]
    delivery = build_event_delivery(opts, contract, provider='wan', mode='video', cast=cast)
    prompt = delivery['prompt']
    verify_event_delivery(contract, delivery, prompt)
    assert dialogue_gaps(delivery['dialogueAudioWindows'], 0, 12) == [[0, 1], [4, 12]]
    assert 'actor_a (1–4s): "Ready?"' in prompt and 'actor_b (2–4s): "Yes."' in prompt
    assert 'B: closing the book.' in prompt and 'A lifts her hand.' in prompt
    assert 'A averts her gaze.' in prompt and 'B sighs.' in prompt and 'B breathes out.' in prompt
    assert 'speaks about the plan' not in prompt and 'Conversation continues.' not in prompt
    assert [i['kind'] for i in delivery['diagnostics']['previsSpeechConflicts']] == [
        'speaker_mismatch', 'unlinked_proxy_speech',
    ]


def test_scene_membership_cannot_move_a_different_speakers_beat():
    from ai_video.video_higgsfield_jutsu.python_backend.scene.scene_intent import resolve_scene_membership

    request = '## 씬 1. 기다림\nB가 기다린다.\n\n## 씬 2. 응답\nA: "Ready."'
    direction = {
        'subjects': [{'id': 'actor_a', 'label': 'A', 'kind': 'human'},
                     {'id': 'actor_b', 'label': 'B', 'kind': 'human'}],
        'beats': [{'card': 0, 'actions': [{'action': 'speak', 'subject': 'actor_b'}]}],
        'requirements': [{'kind': 'dialogue', 'id': 'line_a', 'sourceQuote': 'Ready.',
                          'value': 'Ready.', 'beats': [0], 'subjects': ['actor_a']}],
    }
    resolved, changes = resolve_scene_membership(direction, request)
    assert resolved['beats'][0]['card'] == 0
    assert changes[0]['reason'] == 'dialogue_requirement_speaker_mismatch'
    direction['beats'][0]['actions'][0]['subject'] = 'actor_a'
    resolved, _ = resolve_scene_membership(direction, request)
    assert resolved['beats'][0]['card'] == 1

from ai_video.video_higgsfield_jutsu.python_backend.scenario.sessions import scenario_prompt
from ai_video.video_higgsfield_jutsu.python_backend.video import prompts, segments
from ai_video.video_higgsfield_jutsu.python_backend.previs.previs_reference import build_execution_contract
from ai_video.video_higgsfield_jutsu.python_backend.scene.scene_contract import execution_scene


def contract_fixture():
    design, _ = execution_scene(None, 4)
    return build_execution_contract({'id': 'test', 'duration': 4, 'sceneDesign': design},
                                    {'source': {'jobId': 'test'}})


def test_execution_contract_uses_only_scene_membership_changes(monkeypatch):
    from ai_video.video_higgsfield_jutsu.python_backend.scene import scene_intent

    design, _ = execution_scene(None, 4)
    design['scenes'][0].update(sourceBeat=0, sourceCard=0)
    changes = [
        {'beat': 0, 'reason': 'dialogue_requirement_speaker_mismatch', 'requirement': 'spoken_line'},
        {'reason': 'source_camera_requirement_beat', 'before': 1, 'after': 2},
        {'beat': 0, 'reason': 'source_section_membership', 'before': 0, 'after': 1},
    ]
    monkeypatch.setattr(scene_intent, 'resolve_scene_membership', lambda direction, request: (direction, changes))
    result = build_execution_contract({'id': 'test', 'duration': 4, 'sceneDesign': design},
                                      {'source': {'jobId': 'test'}})
    assert result['execution']['scenes'][0]['sourceCard'] == 1
    assert design['scenes'][0]['sourceCard'] == 0


def options():
    story = {
        'title': 'Duet', 'summary': 'The singers meet.',
        'scenes': [
            {'title': 'Greeting', 'prompt': 'A and B speak together.\nA: "hello"\nB: "bonjour"',
             'estimatedDuration': 9.123, 'direction': 'Keep both faces in focus.'},
            {'title': 'Exit', 'prompt': 'At 17s, B closes the door silently.',
             'direction': 'Cut after the latch clicks.'},
        ],
    }
    return {'scenarioDirection': story, 'timingMode': 'event', 'duration': 20,
            'prompt': scenario_prompt(story, include_direction=True) + '\n\n추가 요청사항:\nUse rain.'}


def test_event_delivery_links_catalog_prop_and_short_speaker_roles():
    from ai_video.video_higgsfield_jutsu.python_backend.video.event_delivery import build_event_delivery

    opts = options()
    opts.update(prompt='', duration=10)
    opts['scenarioDirection']['scenes'] = [
        {'title': '준비', 'prompt': '남: "준비됐어?"'},
        {'title': '확인', 'prompt': '여: "잘 나왔다!"'},
    ]
    cast = [{'character_id': role, 'source_object_ids': [f'requested_{role}_1'],
             'voice_profile_id': f'voice_{role}', 'voice_description': role, 'voice_language': 'ko'}
            for role in ('male', 'female')]
    subjects = [{'id': 'requested_phone', 'label': '휴대폰', 'kind': 'prop'},
                *({'id': row['source_object_ids'][0], 'kind': 'human'} for row in cast)]
    tracks = [{'subject': row['source_object_ids'][0], 'action': 'speak', 'sourceCard': i,
               'start': 5*i, 'end': 5*(i+1)} for i, row in enumerate(cast)]
    contract = {'duration': 10, 'execution': {'subjects': subjects, 'tracks': tracks}}
    assets = [{'id': 'phone_image', 'label': '스마트폰', 'role': 'object'}]
    result = build_event_delivery(opts, contract, provider='wan', mode='video', cast=cast, assets=assets)

    assert 'Image 1: object reference for requested_phone (prop).' in result['prompt']
    assert 'Unreferenced object requested_phone' not in result['prompt']
    assert [cue['speakers'] for cue in result['vocalCueContract']] == [['male'], ['female']]
    assert 'requested_male_1 (0–5s): "준비됐어?"' in result['prompt']
    assert 'requested_female_1 (5–10s): "잘 나왔다!"' in result['prompt']
    assert result['vocalVoiceBindings']['male']['voice_profile_id'] == 'voice_male'
    assert result['vocalVoiceBindings']['female']['voice_profile_id'] == 'voice_female'


def test_numbered_speaker_synonyms_use_bound_objects_and_voice_profiles(caplog):
    import logging
    from ai_video.video_higgsfield_jutsu.python_backend.video.event_delivery import build_event_delivery
    from ai_video.video_higgsfield_jutsu.python_backend.audio.voice_diagnostics import record_voice_trace

    cast = [{'character_id': f'cast{i}', 'source_object_ids': [f'requested_female_{i}'],
             'label': f'여성 {i}', 'voice_description': f'voice {i}', 'voice_profile_id': f'profile{i}',
             'voice_language': 'ko'} for i in (2, 1)]
    opts = options()
    opts['prompt'] = ''
    opts['scenarioDirection']['scenes'] = [{'title': '인사', 'prompt': '여자 1: "안녕."\n여자2: "반가워."'}]
    delivery = build_event_delivery(opts, provider='wan', mode='video', cast=cast)
    assert [cue['speakers'] for cue in delivery['vocalCueContract']] == [['cast1'], ['cast2']]
    for i in (1, 2):
        assert f'is the on-screen character requested_female_{i}. Voice profile: voice {i}' in delivery['prompt']
    with caplog.at_level(logging.INFO, logger='uvicorn.error'):
        record_voice_trace('job', opts, {'characterDirection': {'cast': cast}, 'deliveryDirection': delivery},
                           delivery['prompt'], stage='submission_boundary')
    assert '발화 전달 2/2' in caplog.text


def test_wan_dialogue_only_uses_the_single_matching_previs_speech_track():
    from ai_video.video_higgsfield_jutsu.python_backend.video.event_delivery import build_event_delivery
    opts = options()
    opts.update(prompt='', duration=15)
    opts['scenarioDirection']['scenes'] = [
        {'title': 'Preparation', 'prompt': 'The speaker breathes and waits.'},
        {'title': 'Greeting', 'prompt': 'A: "hello"'},
    ]
    contract = {'sha256': 'sample', 'duration': 15, 'execution': {
        'subjects': [{'id': 'actor', 'kind': 'human'}],
        'scenes': [{'sourceCard': 0, 'start': 0, 'end': 5}, {'sourceCard': 1, 'start': 5, 'end': 15}],
        'tracks': [{'subject': 'actor', 'action': 'speak', 'sourceCard': 1, 'start': 7.5, 'end': 11.25}],
    }}
    cast = [{'character_id': 'cast-a', 'source_object_ids': ['actor'], 'label': 'A',
             'voice_description': 'Clear and calm', 'voice_profile_id': 'voice-a'}]
    direction = build_event_delivery(opts, contract, provider='wan', mode='video', cast=cast)
    assert direction['dialogueAudioWindows'] == [[7.5, 11.25]]
    assert direction['prompt'].count('actor (7.5–11.25s): "hello"') == 1
    assert direction['prompt'].count('7.5–11.25s') == 1
    assert 'Assigned speaker and exact line once' in direction['prompt']
    assert 'Only assigned scripted dialogue may be spoken' not in direction['prompt']
    assert '7.5–11.25s' in direction['prompt']
    assert 'No speech outside assigned windows' in direction['prompt']
    assert direction['prompt'].count("Outside each character's own assigned dialogue windows") == 1
    assert 'keep their lips closed' in direction['prompt']
    assert 'slightly brisk only when the cue gives no pace, emotion, or breathing direction' in direction['prompt']
    assert 'start articulating on the first audible syllable' in direction['prompt']
    assert 'return to a resting mouth immediately after the final audible syllable' in direction['prompt']
    assert len(next(row['text'] for row in direction['sections'] if row['name'] == 'dialogue_audio').splitlines()[0]) < 360
    assert 'The speaker breathes and waits.' in direction['prompt']
    silent = segments.segment_prompt(direction, direction['prompt'], 0, 5, 15,
                                     execution=contract, windows=[(0, 5), (5, 15)])
    assert 'No spoken dialogue in this clip' in silent
    assert 'quiet ambience matching the setting' in silent
    assert 'Keep mouths at rest except during requested' in silent
    assert 'first audible syllable' not in silent
    assert 'Outside each character' not in silent
    assert '"hello"' not in silent
    assert 'Voice profile:' not in silent
    spoken = segments.segment_prompt(direction, direction['prompt'], 5, 15, 15,
                                     execution=contract, windows=[(0, 5), (5, 15)])
    assert spoken.count('Voice profile: Clear and calm') == 1


def test_wan_unresolved_dialogue_time_is_not_guessed_or_cut():
    from ai_video.video_higgsfield_jutsu.python_backend.video.event_delivery import build_event_delivery
    delivery = build_event_delivery(options(), provider='wan', mode='text')
    assert 'dialogueAudioWindows' not in delivery
    assert 'No speech outside assigned windows' in delivery['prompt']


def test_wan_event_anchor_and_submission_voice_check_survive_visual_additions():
    import asyncio
    import hashlib
    from ai_video.video_higgsfield_jutsu.python_backend.video.wan_boundary import review_boundary
    from ai_video.video_higgsfield_jutsu.python_backend.video.event_delivery import (
        build_event_delivery, check_event_speech, verify_event_delivery,
    )

    opts = options()
    opts.update(prompt='', duration=5)
    opts['scenarioDirection']['scenes'] = [
        {'title': '골', 'prompt': '공이 골망을 흔든 직후.\nA: "골!"\nA가 두 팔을 든다.'},
    ]
    contract = {'duration': 5, 'execution': {
        'subjects': [{'id': 'actor', 'kind': 'human'}],
        'scenes': [{'sourceCard': 0, 'start': 0, 'end': 5}],
        'tracks': [{'subject': 'actor', 'sourceCard': 0, 'action': 'speak', 'start': 0, 'end': 5}],
    }}
    cast = [{'character_id': 'cast-a', 'source_object_ids': ['actor'], 'label': 'A'}]
    record = build_event_delivery(opts, contract, provider='wan', mode='video', cast=cast)
    cue = record['vocalCueContract'][0]
    assert cue['afterEvent'] == '공이 골망을 흔든 직후.' and 'start' not in cue
    assert cue['afterEventId'] == 'E1'
    assert 'Visual event E1: 공이 골망을 흔든 직후.\nSpeech trigger: after event E1\nactor: "골!"' in record['prompt']
    assert record['prompt'].count(cue['afterEvent']) == 1
    assert record['sceneBlocks'][0]['story'] == opts['scenarioDirection']['scenes'][0]['prompt']
    assert 'dialogueAudioWindows' not in record
    prompt = record['prompt'] + '\nKeep actors in frame.'
    assert verify_event_delivery(contract, record, prompt, submission=True)['status'] == 'passed'
    for malformed in (
        prompt.replace('Visual event E1: ', ''),
        prompt.replace('after event E1', 'after «공이 골망을 흔든 직후.»'),
        prompt + '\nRepeat the line "골!" as a reaction.',
    ):
        with pytest.raises(ValueError):
            verify_event_delivery(contract, record, malformed, submission=True)
    broken = prompt.replace('actor: "골!"', 'other: "골!"') + '\nother: "골!"'
    assert check_event_speech(record['prompt'], broken, repair=True) == (prompt, True)
    final, report = asyncio.run(review_boundary(None, {'id': 'job', 'options': opts},
        {'deliveryDirection': record, 'executionContract': contract}, broken, [], [], 16000,
        checkpoint=lambda: None))
    assert final == prompt
    assert report['speechControl']['status'] == 'repaired'
    assert report['promptSha256'] == hashlib.sha256(final.encode()).hexdigest()


def test_event_model_input_retains_confirmed_order_overlap_and_user_time():
    from ai_video.video_higgsfield_jutsu.python_backend.video.event_delivery import build_event_delivery
    contract = contract_fixture()
    result = build_event_delivery(options(), contract, provider='wan', mode='images',
                                  assets=[{'label':'A', 'role':'character'}])
    prompt = result['prompt']
    assert prompt.count('Keep both faces in focus.') == prompt.count('A: "hello"') == 1
    assert prompt.index('speak together') < prompt.index('At 17s')
    assert '9.123' not in prompt and '3.5' not in prompt and 'Video 1' not in prompt
    assert 'Image 1' in prompt and 'Use rain.' in prompt
    prompts.verify_delivery_prompt(contract, result, prompt)
    with pytest.raises(ValueError):
        prompts.verify_delivery_prompt(contract, result, prompt.replace('bonjour', 'bye'))


def test_clip_speaks_each_scene_once_and_retains_global_clock_for_authored_times():
    from ai_video.video_higgsfield_jutsu.python_backend.video.event_delivery import build_event_delivery
    opts = options()
    contract = {'sha256':'sample', 'duration':20, 'execution':{'scenes':[
        {'sourceCard':0,'start':0,'end':11}, {'sourceCard':1,'start':11,'end':20}]}}
    result = build_event_delivery(opts, contract, provider='wan', mode='video')
    windows = [(0,11),(11,20)]
    parts = [segments.segment_prompt(result, result['prompt'], left, right, 20, execution=contract,
                                    windows=windows) for left,right in windows]
    assert 'bonjour' in parts[0] and 'bonjour' not in parts[1]
    assert 'At 17s' in parts[1] and '11s' in parts[1]
    assert all('Use rain.' in part for part in parts)


def test_explicit_voice_window_and_feasibility_are_checked_without_an_inferred_window():
    from ai_video.video_higgsfield_jutsu.python_backend.video.event_delivery import build_event_delivery
    from ai_video.video_higgsfield_jutsu.python_backend.video.errors import VideoError
    opts = options()
    opts['prompt'] = ''
    row = opts['scenarioDirection']['scenes'][0]
    row['prompt'] = 'A (1~3초): "네"\nB (1~3초): "네"\nA: "좋아요"'
    delivery = build_event_delivery(opts, provider='wan', mode='text')
    first, second, third = delivery['vocalCueContract']
    assert first['start'] == second['start'] == 1
    assert first['end'] == second['end'] == 3
    assert 'start' not in third and 'sceneInterval' not in third and first['voiceRefs'] != second['voiceRefs']
    row['prompt'] = 'A (15~21초): "네"'
    with pytest.raises(VideoError):
        build_event_delivery(opts, provider='wan', mode='text')
    row['prompt'] = 'A: "' + '가' * 300 + '"'
    result = build_event_delivery(opts, provider='wan', mode='text')
    assert result['diagnostics']['timingWarnings'][0]['availableSeconds'] == 20


def test_edit_to_flattened_prompt_replaces_only_edited_text():
    from ai_video.video_higgsfield_jutsu.python_backend.video.event_delivery import build_event_delivery
    opts = options()
    opts['prompt'] = opts['prompt'].replace('bonjour', 'salut')
    result = build_event_delivery(opts, provider='replicate_video', mode='video')
    assert 'bonjour' not in result['prompt'] and result['prompt'].count('salut') == 1
    assert result['prompt'].count('after the latch clicks') == 1
    assert [c['text'] for c in result['vocalCueContract']] == ['hello', 'salut']


def test_long_card_assigns_complete_authored_actions_and_joint_exchange_once():
    from ai_video.video_higgsfield_jutsu.python_backend.video.event_delivery import build_event_delivery
    opts = options()
    opts.update(prompt='', scenarioDirection={'title':'Hall', 'summary':'', 'scenes':[
        {'title':'Meeting', 'prompt':'The visitors enter.\n\nA and B speak together.\nA: "yes"\nB: "oui"\n\nThey leave.',
         'direction':'Maintain the wide shot.'}]})
    contract = {'sha256':'sample', 'duration':20, 'execution':{'scenes':[{'sourceCard':0,'start':0,'end':20}]}}
    direction = build_event_delivery(opts, contract, provider='wan', mode='video')
    parts = [segments.segment_prompt(direction, direction['prompt'], l,r,20,execution=contract,
                                     windows=[(0,15),(15,20)]) for l,r in [(0,15),(15,20)]]
    assert sum('visitors enter' in p for p in parts) == sum('They leave' in p for p in parts) == 1
    assert any('"yes"' in p and '"oui"' in p for p in parts)
    assert all('Maintain the wide shot' in p for p in parts)


def test_seedance_submission_verifies_combined_event_prompt_before_upload():
    import asyncio
    from dataclasses import replace
    from pathlib import Path
    from types import SimpleNamespace
    from ai_video.video_higgsfield_jutsu.python_backend.video.event_delivery import build_event_delivery
    from ai_video.video_higgsfield_jutsu.python_backend.video.errors import PromptLengthError, VideoError
    from ai_video.video_higgsfield_jutsu.python_backend.video.replicate import SeedanceAdapter
    from ai_video.video_higgsfield_jutsu.python_backend.video.submission import SubmissionInputs, submit_prepared

    opts = {**options(), 'prompt': 'Use rain.'}
    delivery = build_event_delivery(opts, provider='replicate_video', mode='video')
    caps = replace(SeedanceAdapter.capabilities, prompt_limit=len(delivery['prompt'])-1)
    path = Path('never-uploaded.mp4')
    inputs = SubmissionInputs(prepared={'prompt': delivery['prompt']}, model_reference=path,
        sends_video=True, comparison=None, mode='video', spatial=False, spatial_input='references',
        separated=False, asset_files=[], bundle=None, guide_directory=path.parent, capabilities=caps,
        generation_prompt=opts['prompt'], scene_prompt='', metadata={'deliveryDirection': delivery})
    adapter = SimpleNamespace(adapter_for=lambda _: object())
    def submit():
        asyncio.run(submit_prepared(adapter, {'id':'test', 'options':opts}, 'owner', path, lambda **_:None, inputs))
    with pytest.raises(PromptLengthError):
        submit()
    inputs.prepared['prompt'] = opts['prompt']
    with pytest.raises(VideoError):
        submit()


def test_author_selected_audio_supplies_timing_only_for_its_speaker():
    from ai_video.video_higgsfield_jutsu.python_backend.video.event_delivery import build_event_delivery
    opts = options()
    opts['voiceEnabled'] = True
    opts['voiceClips'] = [{'speaker':'B','start':1,'end':4}, {'speaker':'A','start':2,'end':5}]
    output = build_event_delivery(opts, provider='wan', mode='video')
    assert [(cue['speakers'],cue['start'],cue['end']) for cue in output['vocalCueContract']] == [
        (['A'],2,5), (['B'],1,4)]
    assert 'Audio 1' in output['prompt']


def test_unquoted_dialogue_for_known_speaker_preserves_the_registered_voice():
    from ai_video.video_higgsfield_jutsu.python_backend.video.event_delivery import build_event_delivery
    opts = options()
    opts['prompt'] = ''
    opts['scenarioDirection']['scenes'][0]['prompt'] = '민아: 잘 다녀와.\n카메라: 눈높이를 유지한다.'
    cast = [{'character_id':'actor_1','label':'민아','voice_language':'ko','voice_description':'부드러운 목소리'}]
    result = build_event_delivery(opts, provider='wan', mode='text', cast=cast)
    assert [(c['text'], c['voiceRefs']) for c in result['vocalCueContract']] == [('잘 다녀와.', ['actor_1'])]


@pytest.mark.parametrize('provider', ['wan', 'replicate_video'])
@pytest.mark.parametrize('label', ['여자', '배역1'])
def test_generic_event_speaker_uses_linked_object_and_registered_voice(provider, label):
    from ai_video.video_higgsfield_jutsu.python_backend.video.event_delivery import build_event_delivery
    from ai_video.video_higgsfield_jutsu.python_backend.audio.voice_diagnostics import record_voice_trace
    opts = options()
    opts['prompt'] = ''
    opts['scenarioDirection']['scenes'][0]['prompt'] = f'{label}: "새해 복 많이 받으세요"'
    cast = [{'character_id': 'actor_1', 'label': 'registered-portrait.png',
             'source_object_ids': ['requested_female_1'], 'voice_language': 'ko',
             'voice_description': '부드러운 목소리'}]
    result = build_event_delivery(opts, provider=provider, mode='video', cast=cast)
    assert result['vocalCueContract'][0]['speakers'] == ['actor_1']
    assert result['vocalCueContract'][0]['voiceRefs'] == ['actor_1']
    assert f'{label} is the on-screen character requested_female_1' in result['prompt']
    assert '부드러운 목소리' in result['prompt']
    assert result['prompt'].count('새해 복 많이 받으세요') == 1
    metadata = {'deliveryDirection': result, 'characterDirection': {'cast': cast}}
    record_voice_trace('job', {'provider': provider}, metadata, result['prompt'], stage='submission_boundary')
    trace = metadata['voiceDiagnostics']['trace']
    assert trace['assignedCueParseStatus'] == 'verified_event_delivery'
    assert trace['cueChecks'][0]['assignmentCandidates'][0]['speakerMatch']


def test_ambiguous_event_speaker_does_not_take_either_registered_voice():
    from ai_video.video_higgsfield_jutsu.python_backend.video.errors import VideoError
    from ai_video.video_higgsfield_jutsu.python_backend.video.event_delivery import build_event_delivery
    opts = options()
    opts['prompt'] = ''
    opts['scenarioDirection']['scenes'][0]['prompt'] = '여자: "안녕"'
    cast = [{'character_id': f'actor_{i}', 'source_object_ids': [f'requested_female_{i}'],
             'voice_description': f'voice {i}', 'voice_language': 'ko'} for i in (1, 2)]
    with pytest.raises(VideoError, match='여자'):
        build_event_delivery(opts, provider='wan', mode='video', cast=cast)

def test_sequence_appearance_uses_global_time_across_cuts_and_segments():
    from ai_video.video_higgsfield_jutsu.python_backend.video.event_delivery import _sequence_appearance
    timeline = {'states': [
        {'id': 1, 'appearance': {'clothing': 'coat', 'identityReference': 'Image 1'}},
        {'id': 2, 'appearance': {'clothing': 'shirt', 'identityReference': 'Image 1'}},
        {'id': 3, 'appearance': {'clothing': 'suit', 'identityReference': 'Image 2'}},
    ], 'scenes': [
        {'time': [left, right], 'objects': [{'object': 'a', 'state': state}, {'object': 'b', 'state': 3}]}
        for left, right, state in [(0, 5, 1), (5, 10, 1), (10, 15, 2)]
    ]}
    whole = _sequence_appearance(timeline, 15)
    assert 'a [0-10s]: clothing=coat' in whole and 'a [10-15s]: clothing=shirt' in whole
    assert whole.count('clothing=suit') == 1 and 'b [0-15s]' in whole
    last = _sequence_appearance(timeline, 15, start=10, end=15)
    assert 'coat' not in last and 'shirt' in last and 'b [0-15s]' in last

def test_wan_event_camera_fallback_uses_existing_first_frame_mode():
    from types import SimpleNamespace
    from ai_video.video_higgsfield_jutsu.python_backend.video.preparation import wan_opening_fallback_job

    job = {'options': {'referenceMode': 'video', 'timingMode': 'event'}}
    caps = SimpleNamespace(provider='wan', reference_modes=('video', 'spatial'),
                           spatial_inputs=('references', 'first_frame'))
    assets = [{'role': 'character'}, {'role': 'object'}]
    effective = wan_opening_fallback_job(job, caps, assets, confirmed=True)
    assert effective['options']['referenceMode'] == 'spatial'
    assert effective['options']['spatialInput'] == 'first_frame'
    assert job['options']['referenceMode'] == 'video'
    assert wan_opening_fallback_job(job, caps, assets[:1], confirmed=True) is None
    assert wan_opening_fallback_job(job, caps, assets, confirmed=False) is None
    for extra in ({'duration': 30}, {'audioAssets': ['audio']}, {'voiceClips': ['clip']}):
        other = {'options': {**job['options'], **extra}}
        assert wan_opening_fallback_job(other, caps, assets, confirmed=True) is None
    caps.spatial_inputs = ('references',)
    assert wan_opening_fallback_job(job, caps, assets, confirmed=True) is None

def test_wan_scene_direction_drops_only_literal_echoes_and_keeps_script_occurrences():
    from ai_video.video_higgsfield_jutsu.python_backend.video.event_delivery import build_event_delivery

    opts = options()
    opts['prompt'] = ''
    scene = opts['scenarioDirection']['scenes'][0]
    scene['prompt'] = 'She raises her cup.\nA: "hello"\nA: "hello"\n발성: 밝고 빠르게'
    scene['direction'] = 'She raises her cup. Keep the window in frame.\n카메라: 정면'
    r = build_event_delivery(opts, provider='wan', mode='images')
    assert r['prompt'].count('She raises her cup.') == 1
    assert r['prompt'].count('A: "hello"') == 2
    assert len(r['vocalCueContract']) == 2
    assert 'Keep the window in frame.\n카메라: 정면' in r['prompt']
    assert '발성: 밝고 빠르게' in r['prompt']
    assert scene['direction'].startswith('She raises her cup.')
def test_wan_event_resolves_entrance_and_filters_unassigned_costumes_at_reference_boundary():
    from ai_video.video_higgsfield_jutsu.python_backend.video.event_delivery import build_event_delivery, event_segment_prompt

    male, female = 'requested_male_1', 'requested_female_1'
    options = {'duration': 10, 'scenarioDirection': {'title': '인사', 'summary': '', 'scenes': [
        {'title': '인사', 'prompt': '거실, 루돌프 옷을 입은 남자가 손을 흔든다.'},
        {'title': '합류', 'prompt': '남자의 옆으로 여자가 다가와 나란히 선다.'},
    ]}}
    subjects = [{'id': male, 'kind': 'human', 'label': '남성 1'},
                {'id': female, 'kind': 'human', 'label': '여성 1'}]
    contract = {'execution': {'subjects': subjects, 'scenes': [
        {'start': 0, 'end': 5, 'sourceCard': 0}, {'start': 5, 'end': 10, 'sourceCard': 1},
    ]}, 'duration': 10}
    cast = [{'character_id': ident, 'source_object_ids': [ident], 'asset_refs': [{'asset_id': ident}]}
            for ident in (male, female)]
    assets = [{'id': 'rudolph', 'role': 'object', 'name': '루돌프.png'},
              {'id': 'santa', 'role': 'object', 'name': '산타복_여성.png'},
              *({'id': ident, 'role': 'character'} for ident in (male, female)),
              {'id': 'gift', 'role': 'object', 'name': '선물상자.png'}]
    result = build_event_delivery(options, contract, provider='wan', mode='video', assets=assets, cast=cast)
    assert result['referenceAssetIndices'] == [1, 3, 4, 5]
    assert result['diagnostics']['authoredEntranceCards'] == {female: 1}
    prompt = result['prompt']
    assert 'Keep requested_female_1 offscreen until the entrance described in scene 2' in prompt
    assert 'Image 1: clothing worn by requested_male_1' in prompt
    assert 'Image 2: character reference for requested_male_1.' in prompt
    assert 'Image 3: character reference for requested_female_1.' in prompt
    assert 'Image 4: object reference for 선물상자.png.' in prompt
    assert '산타복_여성.png' not in prompt
    windows = [(0, 5), (5, 10)]
    earlier = event_segment_prompt(result, contract, windows, 0, 5, 10)
    entrance = event_segment_prompt(result, contract, windows, 5, 10, 10)
    assert f'Keep {female} offscreen throughout this clip.' in earlier
    assert f'Keep {female} offscreen until the entrance described in scene 2.' in entrance


def test_explicit_wardrobe_filename_binds_to_single_registered_character():
    from ai_video.video_higgsfield_jutsu.python_backend.video.event_delivery import build_event_delivery

    person = 'requested_person_1'
    opts = {'duration': 10, 'scenarioDirection': {'title': '카페', 'summary': '', 'scenes': [
        {'title': '독서', 'prompt': '주인공이 카페에서 책을 읽는다.'},
        {'title': '휴식', 'prompt': '주인공이 창밖을 바라본다.'},
    ]}}
    contract = {'duration': 10, 'execution': {
        'subjects': [{'id': person, 'kind': 'human', 'label': '주인공 1'}],
        'scenes': [{'start': 0, 'end': 5}, {'start': 5, 'end': 10}],
    }}
    cast = [{'character_id': 'actor', 'source_object_ids': [person],
             'asset_refs': [{'asset_id': 'face'}], 'appearance': {'clothing': '반바지'}}]
    assets = [
        {'id': 'face', 'role': 'character', 'label': '20대초 여자'},
        {'id': 'outfit', 'role': 'object', 'name': '의상_$@#$.png', 'label': '여성후드패션',
         'appearance': '분홍 후드 집업과 아이보리 티셔츠'},
    ]
    for garment in (assets[1], {**assets[1], 'name': 'random.png'}, {**assets[1], 'label': '편한 일상'}):
        result = build_event_delivery(opts, contract, provider='wan', mode='video',
                                      assets=[assets[0], garment], cast=cast)
        assert result['referenceAssetIndices'] == [1, 2]
        assert f'Image 2: clothing worn by {person} throughout' in result['prompt']
        assert 'clothing=분홍 후드 집업과 아이보리 티셔츠' in result['prompt']
        assert 'clothing=반바지' not in result['prompt']

    conflicting = build_event_delivery(opts, contract, provider='wan', mode='video',
        assets=[{**assets[0], 'label': '20대 남자'}, assets[1]], cast=cast)
    assert conflicting['referenceAssetIndices'] == [1]


def test_wardrobe_identity_sheet_prefers_dominant_closeup_over_small_detection():
    from ai_video.video_higgsfield_jutsu.python_backend.assets.character_direction import _identity_sheet_closeup

    boundaries = [0, 639, 1279, 1920]
    closeup = [1397, 239, 443, 443]
    assert _identity_sheet_closeup([[[371, 520, 58, 58]], [closeup]], boundaries) == closeup
    assert _identity_sheet_closeup([[[150, 230, 380, 380]], [closeup]], boundaries) is None
    assert _identity_sheet_closeup([[[1310, 520, 58, 58]], [closeup]], boundaries) is None


def test_wardrobe_gender_aliases_bind_the_same_garment_to_each_part():
    from ai_video.video_higgsfield_jutsu.python_backend.assets.character_direction import match_wardrobe_references

    subjects = [
        {'id': 'requested_male_1', 'kind': 'human', 'label': '남자 1'},
        {'id': 'requested_female_1', 'kind': 'human', 'label': '여자 1'},
    ]
    assets = [
        {'id': 'male-suit', 'role': 'object', 'label': '의상_남성세미정장'},
        {'id': 'female-suit', 'role': 'object', 'label': '의상_여세미정장'},
    ]
    for male, female in [('남', '여'), ('남성', '여성'), ('남자', '여자')]:
        timeline = {'states': [
            {'object': subject['id'], 'appearance': {'clothing': prefix + '세미정장'}}
            for subject, prefix in zip(subjects, (male, female))
        ]}
        assert match_wardrobe_references(timeline, assets, subjects=subjects) == {
            1: ('requested_male_1',), 2: ('requested_female_1',),
        }


def test_entrance_projection_keeps_an_actor_already_established_in_an_earlier_card():
    from ai_video.video_higgsfield_jutsu.python_backend.scene.scene_intent import authored_entrance_cards

    cast = [{'id': 'requested_male_1', 'kind': 'human'}, {'id': 'requested_female_1', 'kind': 'human'}]
    later = '남자의 옆으로 여자가 천천히 다가와 나란히 선다.'
    assert authored_entrance_cards(['남자가 손을 흔든다.', later], cast) == {'requested_female_1': 1}
    assert authored_entrance_cards(['두 사람이 나란히 서 있다.', later], cast) == {}
    assert authored_entrance_cards(['여자가 커피를 마신다.', later], cast) == {}


def test_wan_silent_event_omits_unused_voice_policy_but_retains_visual_direction():
    from ai_video.video_higgsfield_jutsu.python_backend.video.event_delivery import build_event_delivery

    opts = options()
    opts['prompt'] = ''
    opts['scenarioDirection']['scenes'] = [
        {'title': 'Opening', 'prompt': 'The pianist smiles and raises both hands in silence.'},
    ]
    result = build_event_delivery(opts, provider='wan', mode='video')
    assert result['dialogueAudioWindows'] == []
    prompt = result['prompt']
    assert 'specified pace and delivery for each line' not in prompt
    assert 'Only assigned scripted dialogue' not in prompt
    assert 'Keep mouths at rest except during requested' in prompt
    assert 'The pianist smiles and raises both hands in silence.' in prompt
    assert 'Video 1: framing, camera moves, layout, paths and verified support/contact.' in prompt
    from ai_video.video_higgsfield_jutsu.python_backend.video.event_delivery import verify_event_delivery
    assert verify_event_delivery(None, result, prompt)['status'] == 'passed'


def test_wan_event_delivers_voice_and_audio_policy_in_one_section():
    from ai_video.video_higgsfield_jutsu.python_backend.video.event_delivery import build_event_delivery

    opts = options()
    opts['prompt'] = ''
    opts['scenarioDirection']['scenes'] = [{'title': 'Greeting', 'prompt': 'A (1~3초): "hello"'}]
    cast = [{'character_id': 'cast-a', 'source_object_ids': ['actor-a'], 'label': 'A',
             'voice_description': 'Clear and calm', 'voice_profile_id': 'voice-a'}]
    delivery = build_event_delivery(opts, provider='wan', mode='text', cast=cast)
    audio = [row for row in delivery['sections'] if row['name'] in
             ('voices', 'audio', 'reference_audio', 'dialogue_audio')]
    assert [row['name'] for row in audio] == ['dialogue_audio']
    assert 'A is the on-screen character actor-a. Voice profile: Clear and calm' in audio[0]['text']
    assert delivery['prompt'].count('actor-a (1–3s): "hello"') == 1
    assert delivery['vocalCueContract'][0]['speakers'] == ['cast-a']
    assert delivery['dialogueAudioWindows'] == [[1, 3]]
    assert 'voices' not in next(row['text'] for row in delivery['sections'] if row['name'] == 'output_policy')


def test_wan_folds_only_full_sequence_appearance_into_references():
    from ai_video.video_higgsfield_jutsu.python_backend.video.event_delivery import _sequence_appearance

    timeline = {'states': [
        {'id': 1, 'appearance': {'clothing': 'coat', 'identityReference': 'Image 1'}},
        {'id': 2, 'appearance': {'clothing': 'jacket', 'identityReference': 'Image 1'}},
        {'id': 3, 'appearance': {'clothing': 'suit', 'identityReference': 'Image 2'}},
        {'id': 4, 'appearance': {'clothing': 'shirt', 'identityReference': 'Image 3'}},
    ], 'scenes': [
        {'time': [0, 5], 'objects': [{'object': 'a', 'state': 1}, {'object': 'b', 'state': 3}]},
        {'time': [5, 10], 'objects': [{'object': 'a', 'state': 2}, {'object': 'b', 'state': 3},
                                     {'object': 'c', 'state': 4}]},
    ]}
    stable = _sequence_appearance(timeline, 10, stable=True, linked_identity={'b': 'Image 2'})
    assert stable == 'b: clothing=suit'
    dynamic = _sequence_appearance(timeline, 10, stable=False, compact=True, start=5, end=10)
    assert 'a [5-10s]: clothing=jacket, identityReference=Image 1' in dynamic
    assert 'c [5-10s]: clothing=shirt, identityReference=Image 3' in dynamic
    assert 'clothing=coat' not in dynamic and 'clothing=suit' not in dynamic


def test_wan_reference_section_keeps_wearer_binding_without_repeating_identity_reference():
    from ai_video.video_higgsfield_jutsu.python_backend.video.event_delivery import build_event_delivery

    actor = {'id': 'requested_female_1', 'kind': 'human', 'label': '여성 1'}
    contract = {'duration': 5, 'execution': {'subjects': [actor],
                                           'scenes': [{'sourceCard': 0, 'start': 0, 'end': 5}]}}
    request = '의상: 산타복'
    opts = {'prompt': request, 'duration': 5,
            'scenarioDirection': {'title': '인사', 'summary': '',
                                  'scenes': [{'title': '인사', 'prompt': '여성이 손을 흔든다.'}]}}
    cast = [{'character_id': 'actor', 'source_object_ids': [actor['id']], 'label': '여성 1',
             'asset_refs': [{'asset_id': 'portrait'}], 'appearance': {'description': '긴 검은 머리'}}]
    assets = [{'id': 'outfit', 'role': 'object', 'name': '산타복.png'},
              {'id': 'portrait', 'role': 'character'}]
    result = build_event_delivery(opts, contract, provider='wan', mode='video', assets=assets, cast=cast)
    ref = next(row['text'] for row in result['sections'] if row['name'] == 'references')
    assert 'Image 1: clothing worn by requested_female_1 throughout; do not stage it separately.' in ref
    assert 'Image 2: character reference for requested_female_1.' in ref
    assert ref.count('Image 2') == 1
    assert 'requested_female_1: description=긴 검은 머리., clothing=산타복' in ref
    assert not any(row['name'] == 'sequence_appearance' for row in result['sections'])
    assert request in result['prompt']
    assert result['appearanceTimeline']['states'][0]['appearance']['identityReference'] == 'Image 2'

def test_ai_text_modes_keep_typed_and_displayed_words_out_of_vocal_cues():
    from ai_video.video_higgsfield_jutsu.python_backend.audio.audio_policy import vocal_overlap_contract

    request = (
        '## 씬 1. 창\n남자가 창에 입력한다.\n남자: "테스트 문장"\n'
        '모니터에 답이 표시된다.\n남자: "화면 답변"\n'
        '## 씬 2. 인사\n남자가 소리 내어 말한다.\n남자: "테스트 문장"'
    )
    requirements = [
        {'kind': 'typed_text', 'sourceQuote': '남자가 창에 입력한다.\n남자: "테스트 문장"',
         'value': '테스트 문장', 'subjects': ['man']},
        {'kind': 'screen_text', 'sourceQuote': '모니터에 답이 표시된다.\n남자: "화면 답변"',
         'value': '화면 답변', 'subjects': ['monitor']},
    ]
    cast = [{'character_id': 'man', 'label': '남자', 'source_object_ids': ['man']}]
    result = vocal_overlap_contract(cast, request, {}, 10, previs_script=True,
                                    text_requirements=requirements)
    assert [(cue['sourceScene'], cue['text']) for cue in result['cues']] == [(1, '테스트 문장')]
    assert [(item['kind'], item['value']) for item in result['textDirections']] == [
        ('typed_text', '테스트 문장'), ('screen_text', '화면 답변')]

def test_wan_event_delivery_distinguishes_typing_screen_text_and_audible_speech():
    from ai_video.video_higgsfield_jutsu.python_backend.video.event_delivery import build_event_delivery

    data = options()
    data['duration'] = 10
    data['scenarioDirection'] = {'title': 'Desk', 'summary': '', 'scenes': [
        {'title': 'Entry', 'prompt': 'A types into the chat.\nA: "Same words"\n'
         'The monitor shows the reply.\nA: "Screen reply"'},
        {'title': 'Speech', 'prompt': 'A says "Same words" aloud.'},
    ]}
    data['prompt'] = scenario_prompt(data['scenarioDirection'], include_direction=True)
    cast = [{'character_id': 'man', 'label': 'A', 'source_object_ids': ['man'], 'voice_language': 'en',
             'voice_description': 'An even voice'}]
    requirements = [
        {'kind': 'typed_text', 'value': 'Same words', 'subjects': ['man'],
         'sourceQuote': 'A types into the chat.\nA: "Same words"'},
        {'kind': 'screen_text', 'value': 'Screen reply', 'subjects': ['monitor'],
         'sourceQuote': 'The monitor shows the reply.\nA: "Screen reply"'},
        {'kind': 'dialogue', 'value': 'Same words', 'subjects': ['man'],
         'sourceQuote': 'A says "Same words" aloud.'},
    ]
    delivery = build_event_delivery(data, provider='wan', mode='images', cast=cast,
                                    text_requirements=requirements)
    assert [(row['text'], row['sourceCard']) for row in delivery['vocalCueContract']] == [('Same words', 1)]
    assert 'Show the typing or text entry of "Same words"' in delivery['prompt']
    assert 'Display the exact in-scene text "Screen reply"' in delivery['prompt']


def test_explicit_same_occurrence_can_be_typed_and_spoken():
    from ai_video.video_higgsfield_jutsu.python_backend.audio.audio_policy import vocal_overlap_contract

    line = 'A types and says "Exactly this." aloud.'
    request = '## Scene 1. Chat\n' + line
    requirements = [{'kind': kind, 'value': 'Exactly this.', 'sourceQuote': line, 'subjects': ['a']}
                    for kind in ('typed_text', 'dialogue')]
    cast = [{'character_id': 'a', 'label': 'A', 'source_object_ids': ['a']}]
    result = vocal_overlap_contract(cast, request, {}, 5, dialogue_field_only=True,
                                    text_requirements=requirements)
    assert [(cue['speaker_ids'], cue['text']) for cue in result['cues']] == [(['a'], 'Exactly this.')]
    assert result['textDirections'][0]['kind'] == 'typed_text'

@pytest.mark.parametrize('dialogue_field_only', [False, True])
def test_separate_speaker_fields_bind_dialogue_and_delivery_in_order(dialogue_field_only):
    from ai_video.video_higgsfield_jutsu.python_backend.audio.audio_policy import vocal_overlap_contract

    cast = [{'character_id': 'a', 'label': '남성', 'appearance': {'gender': 'male'}},
            {'character_id': 'b', 'label': '여성', 'appearance': {'gender': 'female'}}]
    request = (
        '## 씬 1. 대화\n**발화 1:**\n- 발화자: 남자\n- 대사: "잠깐만!"\n- 발성: 분노에 찬 고함.\n'
        '여자는 발화하지 않는다.\n**발화 2:**\n- 화자: 여자\n- 대사:\n“괜찮아.”\n- 발성: 차분한 목소리.'
    )
    result = vocal_overlap_contract(cast, request, {}, 5, dialogue_field_only=dialogue_field_only)
    assert not result['unresolved']
    assert [(cue['speaker_ids'], cue['text'], cue['deliveryContext'], cue['order'])
            for cue in result['cues']] == [
                (['a'], '잠깐만!', '분노에 찬 고함.', 1), (['b'], '괜찮아.', '차분한 목소리.', 2),
            ]


@pytest.mark.parametrize('speaker', ['미등록 화자', '여자'])
def test_separate_speaker_fields_do_not_guess_missing_or_ambiguous_cast(speaker):
    from ai_video.video_higgsfield_jutsu.python_backend.audio.audio_policy import vocal_overlap_contract

    cast = [{'character_id': 'a', 'label': '여성 1', 'appearance': {'gender': 'female'}},
            {'character_id': 'b', 'label': '여성 2', 'appearance': {'gender': 'female'}}]
    request = f'## 씬 1. 대화\n- 발화자: {speaker}\n- 대사: "잠깐만!"'
    result = vocal_overlap_contract(cast, request, {}, 5, dialogue_field_only=True, wan_language=True)
    assert not result['cues']
    assert [(issue['kind'], issue['text']) for issue in result['unresolved']] == [
        ('speaker_unresolved', '잠깐만!'),
    ]


def test_fixed_delivery_binds_two_previs_speakers_without_registered_assets():
    from ai_video.video_higgsfield_jutsu.python_backend.previs.previs_reference import build_execution_contract
    from ai_video.video_higgsfield_jutsu.python_backend.scene.scene_recovery import recover_scene
    from ai_video.video_higgsfield_jutsu.python_backend.video.preparation import _assemble_fixed_delivery
    from ai_video.video_higgsfield_jutsu.python_backend.video.replicate import HailuoAdapter

    woman, man = 'requested_female_1', 'requested_male_1'
    request = ('## 씬 1. 대화\n- 발화자: 여자\n- 대사: "준비됐어?"\n'
               '- 발화자: 남자\n- 대사: "응, 가자!"')
    raw = {'subjects': [
        {'id': actor, 'label': label, 'kind': 'human', 'position': [index * 2, 0, 0], 'size': [1, 1, 1]}
        for index, (actor, label) in enumerate(((woman, '여성 1'), (man, '남성 1')))
    ], 'beats': [{'card': 0, 'intent': '두 사람이 대화한다.', 'seconds': 5,
                  'camera': {'focus': [woman, man], 'framing': 'medium', 'movement': 'locked'}}]}
    scene = {'request': request, 'sceneDesign': recover_scene(raw, source=request, duration=5)['execution']}
    contract = build_execution_contract(scene, {})
    metadata = {'executionAssetBindings': []}
    direction = {'cast': [], 'plan': None}
    delivery, diagnostics = _assemble_fixed_delivery(
        {'id': 'test', 'options': {'prompt': request, 'duration': 5}}, lambda **fields: None,
        metadata=metadata, contract=contract, direction=direction, asset_files=[], bundle=None,
        mode='video', spatial=False, spatial_input='references', model_reference=None, reference=None,
        scene_prompt=request, generation_prompt=request, character_context={}, presentation='',
        client=HailuoAdapter('test-key'), source_scene=scene,
    )
    assert [(cue['speakers'], cue['text']) for cue in delivery['vocalCueContract']] == [
        ([woman], '준비됐어?'), ([man], '응, 가자!'),
    ]
    assert all(delivery['prompt'].count(cue['text']) == 1 for cue in delivery['vocalCueContract'])
    assert diagnostics['vocalContractValidation']['videoModelGeneratedVoices'] == [woman, man]
    assert diagnostics['castNormalization']['registeredCharacters'] == 0
    assert 'Create a distinct cast identity for each: requested_female_1, requested_male_1.' in delivery['prompt']
    assert direction['cast'] == metadata['executionAssetBindings'] == []


def test_event_delivery_generates_only_the_role_without_a_registered_reference():
    from ai_video.video_higgsfield_jutsu.python_backend.video.event_delivery import build_event_delivery

    woman, man = 'requested_female_1', 'requested_male_1'
    opts = {'duration': 5, 'scenarioDirection': {'title': '대화', 'summary': '', 'scenes': [
        {'title': '인사', 'prompt': '여자: "안녕!"\n남자: "반가워!"'},
    ]}}
    contract = {'duration': 5, 'execution': {'subjects': [
        {'id': woman, 'label': '여성 1', 'kind': 'human'},
        {'id': man, 'label': '남성 1', 'kind': 'human'},
    ], 'scenes': [{'sourceCard': 0, 'start': 0, 'end': 5}]}}
    cast = [{'character_id': 'registered', 'label': '여성 1', 'source_object_ids': [woman],
             'asset_refs': [{'asset_id': 'portrait'}]}]
    assets = [{'id': 'portrait', 'role': 'character'}]

    delivery = build_event_delivery(opts, contract, provider='wan', mode='video', assets=assets, cast=cast)
    references = next(row['text'] for row in delivery['sections'] if row['name'] == 'references')
    assert f'Image 1: character reference for {woman}.' in references
    assert f'Create a distinct cast identity for each: {man}.' in references
    cues = delivery['vocalCueContract']
    assert [(cue['speakers'], cue['text']) for cue in cues] == [
        (['registered'], '안녕!'), ([man], '반가워!'),
    ]


def test_wan_generates_shared_text_wardrobe_without_outfit_asset():
    from ai_video.video_higgsfield_jutsu.python_backend.video.event_delivery import build_event_delivery

    actors = [{'id': f'requested_female_{index}', 'kind': 'human', 'label': f'여성 {index}'}
              for index in (1, 2)]
    assets = [{'id': actor['id'], 'role': 'character'} for actor in actors]
    cast = [{'character_id': actor['id'], 'source_object_ids': [actor['id']],
             'label': actor['label'], 'asset_refs': [{'asset_id': actor['id']}],
             'appearance': {'description': '검은 머리', 'clothing': '파란 스웨터'}} for actor in actors]
    opts = {'duration': 5, 'scenarioDirection': {'title': '인사', 'summary': '',
            'scenes': [{'title': '시작', 'prompt': '산타 복장을 한 두 여성이 나란히 선다.'}]}}
    contract = {'duration': 5, 'execution': {'subjects': actors,
                                           'scenes': [{'sourceCard': 0, 'start': 0, 'end': 5}]}}
    result = build_event_delivery(opts, contract, provider='wan', mode='video', assets=assets, cast=cast)

    assert '파란 스웨터' not in result['prompt']
    assert all(state['appearance']['clothing'] == '산타 복장' for state in result['appearanceTimeline']['states'])
    assert len(result['appearanceTimeline']['states']) == 2
    assert 'Generate the requested clothing from the scene directions' in result['prompt']
    assert 'Image 1: character reference for requested_female_1.' in result['prompt']
    assert cast[0]['appearance']['clothing'] == '파란 스웨터'

@pytest.mark.parametrize('source_evidence', [False, True])
def test_wan_places_bound_speaker_and_clock_on_each_repeated_line(source_evidence):
    from ai_video.video_higgsfield_jutsu.python_backend.video.event_delivery import build_event_delivery

    opts = options()
    opts.update(prompt='', duration=15)
    opts['scenarioDirection']['scenes'] = [
        {'title': 'First', 'prompt': 'A: "Merry Christmas!" (brightly)'},
        {'title': 'Second', 'prompt': 'B: "Merry Christmas!" [gently]'},
        {'title': 'Close', 'prompt': 'Both smile and wave.'},
    ]
    cast = [{'character_id': ident + '_cast', 'label': ident if source_evidence else label,
             'source_object_ids': [ident]} for label, ident in (('A', 'woman_1'), ('B', 'woman_2'))]
    requirements = [
        {'kind': 'dialogue', 'sourceQuote': f'{label}: "Merry Christmas!"',
         'subjects': [f'woman_{index}'], 'value': 'Merry Christmas!'}
        for index, label in enumerate(('A', 'B'), 1)
    ] if source_evidence else []
    scenes = [{'sourceCard': index, 'start': start, 'end': end}
              for index, (start, end) in enumerate([(0, 4), (4, 7.5), (7.5, 15)])]
    tracks = [{**scene, 'subject': f'woman_{index + 1}', 'action': 'speak'}
              for index, scene in enumerate(scenes[:2])]
    contract = {'duration': 15, 'execution': {'scenes': scenes, 'tracks': tracks}}
    result = build_event_delivery(opts, contract, provider='wan', mode='video', cast=cast,
                                  text_requirements=requirements)

    first = 'woman_1 (0–4s): "Merry Christmas!"\n(brightly)'
    second = 'woman_2 (4–7.5s): "Merry Christmas!" [gently]'
    prompt = result['prompt']
    assert first in prompt and second in prompt
    assert prompt.count('"Merry Christmas!"') == 2
    assert 'Dialogue timing, global clock: line' not in prompt
    assert result['sceneBlocks'][0]['story'] == opts['scenarioDirection']['scenes'][0]['prompt']
    from ai_video.video_higgsfield_jutsu.python_backend.video.event_delivery import verify_event_delivery
    verify_event_delivery(contract, result, prompt)

    windows = [(0, 4), (4, 15)]
    opening = segments.segment_prompt(result, prompt, *windows[0], 15, execution=contract, windows=windows)
    ending = segments.segment_prompt(result, prompt, *windows[1], 15, execution=contract, windows=windows)
    assert first in opening and 'Merry Christmas!' not in opening.replace(first, '')
    assert second in ending and 'Merry Christmas!' not in ending.replace(second, '')


def test_cast_preflight_rejects_role_conflict_and_preserves_explicit_binding():
    from ai_video.video_higgsfield_jutsu.python_backend.video.event_delivery import validate_event_cast
    from ai_video.video_higgsfield_jutsu.python_backend.video.errors import VideoError

    opts = options()
    opts['scenarioDirection']['scenes'] = [{'title': 'Dialogue', 'prompt': '남자: "먼저 갈게."\n여자: "알겠어."'}]
    opts['prompt'] = ''
    subjects = [
        {'id': 'requested_male_1', 'label': '남성 1', 'kind': 'human'},
        {'id': 'requested_female_1', 'label': '여성 1', 'kind': 'human'},
    ]
    contract = {'duration': 20, 'execution': {'subjects': subjects}}
    assets = [
        {'id': 'one', 'label': '10대 여자'},
        {'id': 'two', 'label': '20대초 여자'},
    ]
    cast = [
        {'character_id': 'one', 'label': '10대 여자', 'source_object_ids': ['requested_female_1'],
         'asset_refs': [{'asset_id': 'one'}]},
        {'character_id': 'two', 'label': '20대초 여자', 'source_object_ids': ['requested_male_1'],
         'asset_refs': [{'asset_id': 'two'}]},
    ]
    with pytest.raises(VideoError, match='남성 1.*20대초 여자'):
        validate_event_cast(opts, contract, cast, assets)
    assets[1]['explicitCastingObjectId'] = 'requested_male_1'
    validate_event_cast(opts, contract, cast, assets)


def test_cast_preflight_rejects_unnumbered_speaker_for_two_matching_roles():
    from ai_video.video_higgsfield_jutsu.python_backend.video.event_delivery import validate_event_cast
    from ai_video.video_higgsfield_jutsu.python_backend.video.errors import VideoError

    opts = options()
    opts['scenarioDirection']['scenes'] = [{'title': 'Dialogue', 'prompt': '여자: "알겠어."'}]
    opts['prompt'] = ''
    cast = [{'character_id': str(i), 'label': f'여성 {i}',
             'source_object_ids': [f'requested_female_{i}']} for i in (1, 2)]
    with pytest.raises(VideoError, match='씬 1.*여자.*여성 1.*여성 2'):
        validate_event_cast(opts, None, cast, [])
    opts['scenarioDirection']['scenes'][0]['prompt'] = '여자 2: "알겠어."'
    validate_event_cast(opts, None, cast, [])


def test_spatial_builder_validates_mapped_cast_before_requesting_any_image(monkeypatch, tmp_path):
    import asyncio
    from ai_video.video_higgsfield_jutsu.python_backend.spatial import spatial_guides
    from ai_video.video_higgsfield_jutsu.python_backend.video.errors import VideoError

    bundle = {}
    calls = []

    async def bundle_ready(*args, **kwargs):
        return bundle, {}, tmp_path / 'manifest.json'

    async def frames_ready(*args, **kwargs):
        return []

    async def mapping_ready(self, *, assets, **kwargs):
        calls.append('mapped')
        bundle['mapping'] = {'entities': []}
        return assets

    async def generate(*args, **kwargs):
        calls.append('generated')

    def reject(mapped_bundle):
        assert mapped_bundle['mapping'] == {'entities': []}
        calls.append('validated')
        raise VideoError('cast conflict')

    monkeypatch.setattr(spatial_guides, 'prepare_guide_bundle', bundle_ready)
    monkeypatch.setattr(spatial_guides, 'prepare_guide_frames', frames_ready)
    monkeypatch.setattr(spatial_guides, 'save_guide_bundle', lambda *args, **kwargs: None)
    monkeypatch.setattr(spatial_guides, 'generate_guide_frames', generate)
    monkeypatch.setattr(spatial_guides.SpatialGuideBuilder, '_prepare_guide_mapping', mapping_ready)
    with pytest.raises(VideoError, match='cast conflict'):
        asyncio.run(spatial_guides.SpatialGuideBuilder(None, None).build(
            None, [{'role': 'character'}], tmp_path, validate_cast=reject))
    assert calls == ['mapped', 'validated']


def test_wan_carries_spoken_acting_into_the_line_and_preserves_wordless_reactions():
    from ai_video.video_higgsfield_jutsu.python_backend.video.event_delivery import (
        build_event_delivery, check_event_speech,
    )

    opts = options()
    opts['prompt'] = ''
    opts['scenarioDirection']['scenes'] = [
        {'title': 'Pause', 'prompt': '여자가 고개를 숙인 채 소리 죽여 운다.\n'
         '남자가 창밖을 보고 한숨을 쉰다.\n'
         '남자가 힘없이 읊조린다.\n남자: "이제 끝났어." [허망하게]'},
        {'title': 'Silence', 'prompt': '여자가 고개를 숙인 채 소리 죽여 운다.'},
    ]
    cast = [{'character_id': role, 'label': label, 'source_object_ids': [f'requested_{role}_1']}
            for role, label in (('male', '남성 1'), ('female', '여성 1'))]
    delivery = build_event_delivery(opts, provider='wan', mode='video', cast=cast)
    prompt = delivery['prompt']
    acting = 'Performance for the next spoken line (requested_male_1): 남자가 힘없이 읊조린다.'
    assert acting + '\nrequested_male_1: "이제 끝났어." [허망하게]' in prompt
    assert 'Speech trigger: after event' not in prompt
    assert '여자가 고개를 숙인 채 소리 죽여 운다.' in prompt
    assert '남자가 창밖을 보고 한숨을 쉰다.' in prompt
    assert 'requested wordless reactions' in prompt
    assert 'visible through the cut' in prompt
    assert len(delivery['vocalCueContract']) == 1
    assert 'afterEvent' not in delivery['vocalCueContract'][0]
    with pytest.raises(ValueError, match='확정 큐'):
        check_event_speech(prompt, prompt.replace(acting + '\n', ''))


def test_wan_adjacent_action_by_other_actor_does_not_trigger_speech():
    from ai_video.video_higgsfield_jutsu.python_backend.video.event_delivery import build_event_delivery

    opts = options()
    opts['prompt'] = ''
    body = '남자는 답답한 듯 머리를 쓸어 넘긴다.\n여자: "내 말을 들어." [흐느끼며]'
    opts['scenarioDirection']['scenes'] = [{'title': '말다툼', 'prompt': body}]
    cast = [{'character_id': role, 'label': label, 'source_object_ids': [f'requested_{role}_1']}
            for role, label in (('male', '남성 1'), ('female', '여성 1'))]
    record = build_event_delivery(opts, provider='wan', mode='video', cast=cast)
    assert 'afterEvent' not in record['vocalCueContract'][0]
    assert 'Speech trigger:' not in record['prompt']
    assert record['prompt'].count('남자는 답답한 듯 머리를 쓸어 넘긴다.') == 1
    assert 'requested_female_1: "내 말을 들어." [흐느끼며]' in record['prompt']


def test_shared_scene_plan_keeps_unsampled_intent_and_scopes_continuing_tracks():
    from ai_video.video_higgsfield_jutsu.python_backend.previs.previs_reference import shared_scene_direction
    contract = {'duration': 10, 'samples': [], 'sceneDirection': {'beats': [
        {'intent': 'B passes A while A watches', 'actions': [
            {'subject': 'a', 'action': 'look_at', 'target': 'b'}]}]},
        'execution': {'scenes': [{'sourceCard': 0, 'sourceBeat': 0, 'start': 0, 'end': 10,
                                  'camera': {'focus': ['a', 'b'], 'movement': 'pan'}}],
                      'tracks': [{'subject': 'b', 'target': 'a', 'action': 'walk', 'sourceBeat': 0,
                                  'motion': {'mode': 'pass_by'}, 'start': 0, 'end': 6},
                                 {'subject': 'b', 'action': 'touch_head', 'sourceBeat': 0,
                                  'start': 6, 'end': 10}]}}
    first = shared_scene_direction(contract, 10, 0, 5, local=True)
    second = shared_scene_direction(contract, 10, 5, 10, local=True)
    assert 'passes beside and beyond a' in first and 'touch_head' not in first
    assert 'continue passes beside and beyond a' in second and '1–5s b touch_head' in second
    assert all('look_at' in text and 'pan' in text for text in (first, second))

@pytest.mark.parametrize('authored, expected', [
    ('부부가 차를 타고 해안 도로를 달린다.', True),
    ('차량이 도로를 주행하다 차선을 변경한다.', False),
    ('차량이 도로를 주행하다가 정차한다.', False),
    ('여성이 해안 도로를 바라본다.', False),
])
def test_wan_lane_direction_is_scoped_to_ordinary_driving(authored, expected):
    from ai_video.video_higgsfield_jutsu.python_backend.video.event_delivery import build_event_delivery

    opts = options()
    opts.update(prompt='', duration=5)
    opts['scenarioDirection']['scenes'] = [{'title': 'Scene', 'prompt': authored}]
    delivery = build_event_delivery(opts, contract_fixture(), provider='wan', mode='spatial_motion')
    assert ('centered in its travel lane' in delivery['prompt']) is expected


def test_straight_vehicle_motion_stays_inside_road_and_leaves_curves_to_authored_tracks():
    from copy import deepcopy
    from ai_video.video_higgsfield_jutsu.python_backend.layout.vehicle_motion import restore_straight_vehicle_motion

    plan = {
        'subjects': [
            {'id': 'vehicle', 'kind': 'prop', 'label': 'car', 'position': [-1.5, -4., 0.],
             'yaw': 0., 'size': [2., 4., 1.5]},
            {'id': 'road', 'kind': 'prop', 'label': 'roadway', 'position': [0., 0., 0.],
             'yaw': 0., 'size': [8., 12., .1]},
        ],
        'tracks': [],
        'scenes': [{'start': 0., 'end': 10., 'sourceCard': 0}],
    }
    support = [{'subject': 'vehicle', 'target': 'road', 'kind': 'supported_by'}]
    curved = deepcopy(plan)
    assert not restore_straight_vehicle_motion(curved, 'The car drives on a curved road.', support)
    assert not curved['tracks']
    assert restore_straight_vehicle_motion(plan, 'The car drives along the road.', support)
    track, = plan['tracks']
    assert track['position'] == [-1.5, 4., 0.]
    assert track['yaw'] == 0.
    assert not restore_straight_vehicle_motion(plan, 'The car drives along the road.', support)


def test_wan_authored_pan_replaces_proxy_camera_for_only_affected_card():
    from ai_video.video_higgsfield_jutsu.python_backend.video.event_delivery import build_event_delivery

    opts = options()
    opts['prompt'] = ''
    opts['scenarioDirection']['scenes'] = [
        {'title': 'Entrance', 'prompt': 'Open the door.', 'direction': 'Pan continuously from the door.'},
        {'title': 'Reaction', 'prompt': 'A waits.', 'direction': 'Hold a close shot.'},
    ]
    contract = {'duration': 20, 'deferred': [
        {'sourceCard': 0, 'reason': 'pan_motion_unobserved', 'time': [0, 10]},
    ], 'execution': {'scenes': [
        {'start': 0, 'end': 5, 'sourceCard': 0, 'camera': {'movement': 'locked'}},
        {'start': 5, 'end': 10, 'sourceCard': 0, 'camera': {'framing': 'close', 'movement': 'pan'}},
        {'start': 10, 'end': 20, 'sourceCard': 1, 'camera': {'framing': 'close', 'movement': 'locked'}},
    ]}}

    prompt = build_event_delivery(opts, contract, provider='wan', mode='video')['prompt']

    assert 'Scene plan 1, 0–5s camera' not in prompt
    assert 'Scene plan 1, 5–10s camera' not in prompt
    assert 'Scene plan 2, 10–20s camera framing="close" movement="locked"' in prompt
    assert 'Keep a single continuous shot through the pan' in prompt
    assert 'Pan continuously from the door.' in prompt


def test_location_background_without_clean_input_skips_generation(monkeypatch, tmp_path):
    import asyncio
    from types import SimpleNamespace

    from ai_video.video_higgsfield_jutsu.python_backend.video.location_background import (
        openai_accounts, prepare_location_backgrounds,
    )

    async def unexpected_key(*args):
        pytest.fail('background edit should be skipped when there is no clean reference')

    monkeypatch.setattr(openai_accounts, 'resolve_openai_key', unexpected_key)
    contract = {'duration': 10, 'execution': {'scenes': [
        {'start': 0, 'end': 5}, {'start': 5, 'end': 10},
    ]}}
    assert asyncio.run(prepare_location_backgrounds(
        SimpleNamespace(config={}), None, tmp_path, contract, [], output_duration=10,
        image_capacity=3, presentation='', check_owner=None,
    )) == []


def test_wan_continuous_sequence_keeps_beats_and_projects_only_scoped_timed_dialogue():
    import asyncio
    from ai_video.video_higgsfield_jutsu.python_backend.video.event_delivery import (
        build_event_delivery, verify_event_delivery,
    )
    from ai_video.video_higgsfield_jutsu.python_backend.video.wan_boundary import review_boundary

    opts = options()
    opts.update(prompt='', duration=15)
    opts['scenarioDirection']['scenes'] = [
        {'title': 'Bow', 'prompt': 'A kneels and bows.'},
        {'title': 'Nod', 'prompt': 'A straightens and gives a slight nod.'},
        {'title': 'Greeting', 'prompt': 'A smiles and waves.\nA (9–11s): "Happy New Year!"\nA (12–14s): "Stay healthy!"'},
    ]
    shots = [{'sourceCard': i, 'start': start, 'end': end,
              'camera': {'movement': move, 'transition': transition}}
             for i, (start, end, move, transition) in enumerate([
                 (0, 4, 'down', 'continuous'), (4, 7, 'locked', 'continuous'), (7, 15, 'locked', 'cut')])]
    contract = {'duration': 15, 'execution': {'scenes': shots}}
    cast = [{'character_id': 'cast-a', 'source_object_ids': ['actor'], 'label': 'A'}]
    record = build_event_delivery(opts, contract, provider='wan', mode='video', cast=cast,
                                  continuous_sequence=True)
    prompt = record['prompt']
    assert prompt.count('## One continuous sequence of action beats') == 1
    assert prompt.index('A kneels and bows.') < prompt.index('A straightens') < prompt.index('A smiles')
    assert prompt.index('### Camera, movement and continuity for the same beats') < prompt.index('### Speech across the sequence')
    assert 'transition="cut"' in prompt
    assert 'Happy New Year!' not in prompt.split('### Speech across the sequence')[0]
    assert prompt.count('actor (9–11s): "Happy New Year!"') == 1
    assert prompt.count('actor (12–14s): "Stay healthy!"') == 1
    assert record['dialogueAudioWindows'] == [[9, 11], [12, 14]]
    assert verify_event_delivery(contract, record, prompt)['status'] == 'passed'
    final, report = asyncio.run(review_boundary(None, {'id': 'job', 'options': opts},
        {'deliveryDirection': record, 'executionContract': contract}, prompt, [], [], 20000,
        checkpoint=lambda: None))
    assert final.count('actor (9–11s): "Happy New Year!"') == 1
    assert report['speechControl']['silentWindows'] == [[0, 9], [11, 12], [14, 15]]

    windows = [(0, 7), (7, 15)]
    opening, ending = [segments.segment_prompt(record, prompt, *window, 15, execution=contract,
                                                windows=windows) for window in windows]
    assert 'Beat 1' in opening and 'Beat 3' not in opening
    assert 'No spoken dialogue in this clip' in opening and 'Happy New Year!' not in opening
    assert 'Beat 3' in ending and 'A kneels and bows.' not in ending
    assert ending.count('actor (9–11s): "Happy New Year!"') == 1

    original = build_event_delivery(opts, contract, provider='wan', mode='video', cast=cast)
    assert 'One continuous sequence of action beats' not in original['prompt']
    assert original['vocalCueContract'] == record['vocalCueContract']



def test_wan_continuous_delivery_keeps_readable_lines_and_protects_anchored_performance():
    from ai_video.video_higgsfield_jutsu.python_backend.video.event_delivery import (
        build_event_delivery, check_event_speech, verify_event_delivery,
    )

    opts = options()
    opts.update(prompt='', duration=15)
    opts['scenarioDirection']['scenes'] = [
        {'title': 'Opening', 'prompt': 'A looks away.'},
        {'title': 'Reply', 'prompt': 'A takes a breath.\nA (5.5–7s): "Enough." [Low, with a pause]\n'
                                   'A (8–9s): "Listen." [Breathy, stress the first syllable]'},
        {'title': 'Ending', 'prompt': 'A steps back.'},
    ]
    contract = {'duration': 15, 'execution': {'scenes': [
        {'sourceCard': i, 'start': i * 5, 'end': (i + 1) * 5} for i in range(3)
    ]}}
    cast = [{'character_id': 'cast-a', 'source_object_ids': ['actor'], 'label': 'A'}]
    common = dict(provider='wan', mode='video', cast=cast)
    record = build_event_delivery(opts, contract, continuous_sequence=True, **common)
    prompt = record['prompt']
    spoken = 'actor (5.5–7s): "Enough."'
    note = 'Non-spoken delivery for the preceding cue: Low, with a pause'
    assert f'{spoken}\n{note}' in prompt
    assert prompt.count('"Enough."') == 1 and '[Low, with a pause]' not in prompt
    assert 'actor (8–9s): "Listen."\nNon-spoken delivery for the preceding cue: Breathy, stress' in prompt
    assert record['dialogueAudioWindows'] == [[5.5, 7], [8, 9]]
    assert verify_event_delivery(contract, record, prompt, submission=True)['status'] == 'passed'
    with pytest.raises(ValueError):
        check_event_speech(prompt, prompt.replace(f'{spoken}\n{note}', f'{spoken}\nA pauses.\n{note}'))
    windows = [(0, 5), (5, 15)]
    opening, ending = [segments.segment_prompt(record, prompt, *window, 15, execution=contract,
                                                windows=windows) for window in windows]
    assert note not in opening and f'{spoken}\n{note}' in ending
    legacy = build_event_delivery(opts, contract, **common)
    assert f'{spoken} [Low, with a pause]' in legacy['prompt']
    assert legacy['vocalCueContract'] == record['vocalCueContract']


def test_wan_separates_inline_story_actions_from_dialogue_and_voice_profile():
    from ai_video.video_higgsfield_jutsu.python_backend.video.event_delivery import (
        build_event_delivery, verify_event_delivery,
    )

    opts = options()
    opts.update(prompt='', duration=15)
    opts['scenarioDirection']['scenes'] = [
        {'title': '시작', 'prompt': '남자가 손을 든다. 남자는 (0–3초): "잠깐만요." [낮게]. 여자는 고개를 든다.'},
        {'title': '응답', 'prompt': '여자가 손을 내린다. 여자는: "알겠어요." [또렷하게]. 남자는 미소 짓는다.'},
        {'title': '마무리', 'prompt': '두 사람이 서로 마주 본다.'},
    ]
    contract = {'duration': 15, 'execution': {'scenes': [
        {'sourceCard': i, 'start': i * 5, 'end': (i + 1) * 5} for i in range(3)
    ]}}
    cast = [
        {'character_id': f'cast-{i}', 'source_object_ids': [f'requested_{gender}_1'],
         'voice_description': voice}
        for i, gender, voice in [(1, 'male', '차분한 중음'), (2, 'female', '맑은 중음')]
    ]
    record = build_event_delivery(opts, contract, provider='wan', mode='video', cast=cast,
                                  continuous_sequence=True)
    prompt = record['prompt']
    expected = [
        ('남자가 손을 든다.', 'requested_male_1 (0–3s): "잠깐만요."', '낮게', '여자는 고개를 든다.'),
        ('여자가 손을 내린다.', 'requested_female_1: "알겠어요."', '또렷하게', '남자는 미소 짓는다.'),
    ]
    for before, line, delivery, after in expected:
        assert f'{line}\nNon-spoken delivery for the preceding cue: {delivery}\n{after}' in prompt
        assert prompt.index(before) < prompt.index(line)
        assert prompt.count(before) == 1
    assert record['eventVoiceLines'] == {
        'cast-1': 'requested_male_1 voice: 차분한 중음',
        'cast-2': 'requested_female_1 voice: 맑은 중음',
    }
    assert verify_event_delivery(contract, record, prompt, submission=True)['status'] == 'passed'



def test_event_reference_does_not_extend_a_bound_face_to_another_player():
    from ai_video.video_higgsfield_jutsu.python_backend.video.event_delivery import _event_references

    subjects = [{'id': f'player_{i:02}', 'label': f'선수 {i}', 'kind': 'human'} for i in range(1, 11)]
    assets = [{'id': 'face_a', 'role': 'character'}, {'id': 'face_b', 'role': 'character'}]
    confirmed = [
        {'assetId': 'face_a', 'objectId': 'player_01', 'purpose': 'cast'},
        {'assetId': 'face_a', 'objectId': 'player_03', 'purpose': 'cast'},
        {'assetId': 'face_b', 'objectId': 'player_02', 'purpose': 'cast'},
    ]
    cast = [{'character_id': 'duplicate', 'source_object_ids': ['player_03'], 'asset_refs': [{'asset_id': 'face_a'}]}]
    refs, _ = _event_references(
        {}, '', {'execution': {'subjects': subjects}, 'assetBindings': confirmed}, assets, True, cast, [], 15,
    )

    assert refs[:2] == [
        'Image 1: character reference for player_01.', 'Image 2: character reference for player_02.',
    ]
    assert refs[2].startswith('Create a distinct cast identity for each: ' +
                              ', '.join(f'player_{i:02}' for i in range(3, 11)) + '.')
