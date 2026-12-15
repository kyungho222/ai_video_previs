import pytest

from ai_video.video_higgsfield_jutsu.python_backend.scenario.sessions import scenario_prompt
from ai_video.video_higgsfield_jutsu.python_backend.video import prompts, segments
from ai_video.video_higgsfield_jutsu.python_backend.previs_reference import build_execution_contract
from ai_video.video_higgsfield_jutsu.python_backend.scene_contract import execution_scene


def contract_fixture():
    design, _ = execution_scene(None, 4)
    return build_execution_contract({'id': 'test', 'duration': 4, 'sceneDesign': design},
                                    {'source': {'jobId': 'test'}})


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
    from ai_video.video_higgsfield_jutsu.python_backend.voice_diagnostics import record_voice_trace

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
    assert len(next(row['text'] for row in direction['sections'] if row['name'] == 'dialogue_audio').splitlines()[0]) < 360
    assert 'The speaker breathes and waits.' in direction['prompt']
    silent = segments.segment_prompt(direction, direction['prompt'], 0, 5, 15,
                                     execution=contract, windows=[(0, 5), (5, 15)])
    assert 'No character voices in this clip' in silent
    assert 'quiet ambience matching the setting' in silent
    assert 'Keep every character’s lips closed throughout' in silent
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
    from ai_video.video_higgsfield_jutsu.python_backend.voice_diagnostics import record_voice_trace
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


def test_entrance_projection_keeps_an_actor_already_established_in_an_earlier_card():
    from ai_video.video_higgsfield_jutsu.python_backend.scene_intent import authored_entrance_cards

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
    assert 'Keep every character’s lips closed throughout' in prompt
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
    from ai_video.video_higgsfield_jutsu.python_backend.audio_policy import vocal_overlap_contract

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
    from ai_video.video_higgsfield_jutsu.python_backend.audio_policy import vocal_overlap_contract

    line = 'A types and says "Exactly this." aloud.'
    request = '## Scene 1. Chat\n' + line
    requirements = [{'kind': kind, 'value': 'Exactly this.', 'sourceQuote': line, 'subjects': ['a']}
                    for kind in ('typed_text', 'dialogue')]
    cast = [{'character_id': 'a', 'label': 'A', 'source_object_ids': ['a']}]
    result = vocal_overlap_contract(cast, request, {}, 5, dialogue_field_only=True,
                                    text_requirements=requirements)
    assert [(cue['speaker_ids'], cue['text']) for cue in result['cues']] == [(['a'], 'Exactly this.')]
    assert result['textDirections'][0]['kind'] == 'typed_text'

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

    first = 'woman_1 (0–4s): "Merry Christmas!" (brightly)'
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
