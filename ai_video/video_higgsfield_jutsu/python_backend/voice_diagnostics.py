"""Concise, non-blocking diagnostics for generated speech and audio."""
import re
import hashlib
import json
import logging
from copy import deepcopy

_AUDIO = re.compile(r'음성|목소리|대사|발화|발음|한국어|영어|음악|노래|노래방|효과음|말한|말하|외치|랩|목청|voice|speech|speak|spoken|dialogue|audio|vocal|sing|singing|music|lyrics|sound|korean', re.I)


def _audio_fragments(value):
    if not isinstance(value, str):
        return []
    chunks = re.split(r'(?<=[.!?])\s+|\n+', value)
    return [part.strip() for part in chunks if part.strip() and (_AUDIO.search(part) or re.search(r'[\"“][^\"”]+[\"”]', part))]


def build_voice_diagnostics(job_id, options, direction, final_prompt):
    plan = direction.get('plan') if isinstance(direction, dict) else None
    plan = plan if isinstance(plan, dict) else {}
    profiles = plan.get('characters') if isinstance(plan.get('characters'), list) else []
    dialogues = plan.get('dialogues') if isinstance(plan.get('dialogues'), list) else []
    return {
        'jobId': job_id,
        'provider': options.get('provider'),
        'model': options.get('model'),
        'audioMode': options.get('audioMode') or 'unknown',
        'audioAssetCount': len(options.get('audioAssets') or []),
        'directionStatus': direction.get('status') if isinstance(direction, dict) else None,
        'userAudioInstructions': _audio_fragments(options.get('prompt', '')),
        'scenarioAudioInstructions': _audio_fragments(options.get('scenePrompt', '')),
        'voiceProfiles': [{k: p.get(k) for k in ('character_id', 'voice_language', 'voice_description')}
                          for p in profiles if isinstance(p, dict)],
        'dialogues': [{k: d.get(k) for k in ('dialogue_id', 'speaker_ids', 'text', 'delivery', 'start', 'end')}
                      for d in dialogues if isinstance(d, dict)],
        'submittedAudioInstructions': _audio_fragments(final_prompt),
        'fullSubmittedPromptLocation': 'metadata.submittedPrompt',
    }


def record_voice_trace(job_id, options, metadata, final_prompt, *, stage, media_types=None):
    """Observe existing facts only; never change the prompt or vocal contract."""
    logger=logging.getLogger('uvicorn.error')
    try:
        from .audio_policy import VOICE_CONTENT_RULES
        from .store import redact
        direction=metadata.get('characterDirection') or {}
        vocal=metadata.get('vocalOverlap') or {}
        contract=metadata.get('executionContract') or {}
        previous=metadata.get('voiceDiagnostics') or {}
        result=build_voice_diagnostics(job_id,options,direction,final_prompt)
        if 'directionTransfer' in previous:result['directionTransfer']=deepcopy(previous['directionTransfer'])
        def fingerprint(text):
            return {'characters':len(text),'utf8Bytes':len(text.encode('utf-8')),
                    'sha256':hashlib.sha256(text.encode('utf-8')).hexdigest()}
        assigned=[];parse_status='absent'
        marker='ASSIGNED CUES\n'
        if marker in final_prompt:
            try:
                parsed,_=json.JSONDecoder().raw_decode(final_prompt.split(marker,1)[1])
                if isinstance(parsed,list):assigned=parsed;parse_status='parsed'
                else:parse_status='invalid_shape'
            except (ValueError,TypeError):parse_status='invalid_json'
        sections=[]
        cues=vocal.get('cues') or []
        for section in (metadata.get('deliveryDirection') or {}).get('sections',[]):
            if section.get('name')=='voice_dialogue':continue
            text=section.get('text') or '';start=final_prompt.find(text) if text else -1
            sections.append({'name':section.get('name'),'role':'non_spoken_direction',
                'present':start>=0,'start':start if start>=0 else None,
                'end':start+len(text) if start>=0 else None,**fingerprint(text),
                'cueTextOccurrences':[{'cueIndex':i,'count':max(text.count(row['text']),
                    text.count(json.dumps(row['text'],ensure_ascii=False)[1:-1]))}
                    for i,row in enumerate(cues) if row.get('text') and
                    (row['text'] in text or json.dumps(row['text'],ensure_ascii=False)[1:-1] in text)],
                'originalLocation':'metadata.deliveryDirection.sections'})
        cast_map={actor.get('character_id'):actor.get('source_object_ids') or [] for actor in direction.get('cast',[])}
        cue_checks=[]
        for index,row in enumerate(cues):
            mapped=[cast_map.get(ident,[]) for ident in row.get('speaker_ids',[])]
            speakers=[ids[0] for ids in mapped] if mapped and all(len(ids)==1 for ids in mapped) else None
            matches=[]
            for assigned_index,item in enumerate(assigned):
                if not isinstance(item,dict) or item.get('text')!=row.get('text'):continue
                actual=item.get('speakers',[])
                voice_refs=dict(zip(actual,item.get('voiceRefs',[])))
                expected_refs={ident:((metadata.get('deliveryDirection') or {}).get('vocalVoiceBindings',{}).get(ident,{})
                    .get('profileId') or actor.get('voice_profile_id') or actor.get('character_id'))
                    for actor in direction.get('cast',[]) for ident in actor.get('source_object_ids',[])
                    if ident in (speakers or [])}
                matches.append({'assignedIndex':assigned_index,'actualSpeakers':actual,
                    'actualVoiceRefs':item.get('voiceRefs'),
                    'voiceProfileChecks':{ident:('missing' if ident not in voice_refs else
                        'matched' if voice_refs[ident]==profile else 'different') for ident,profile in expected_refs.items()},
                    'speakerMatch':(set(speakers)<=set(actual) if row.get('delivery')=='simultaneous'
                        else sorted(speakers)==sorted(actual)) if speakers is not None else None,
                    'fieldMatches':{key:('missing' if key not in item else 'matched' if item[key]==row[key] else 'different')
                        for key in ('sceneInterval','start','end','sourceScene','order','mode','language','delivery','overlapGroup')
                        if key in row and not (key=='order' and row.get('delivery')=='simultaneous')}})
            cue_checks.append({'index':index,'speakerIds':row.get('speaker_ids',[]),'expectedObjects':speakers,
                'sceneInterval':row.get('sceneInterval'),'start':row.get('start'),'end':row.get('end'),
                'textSha256':fingerprint(row.get('text') or '')['sha256'],
                'textPresent':bool(matches),'assignmentCandidates':matches})
        trace={'version':'voice-trace-v1','stage':stage,'prompt':fingerprint(final_prompt),
            'sourceTexts':{key:fingerprint(options.get(key) or '') for key in ('prompt','scenePrompt')},
            'narrationSourceCandidates':[{'source':key,'text':line,'classification':'not_inferred'}
                for key in ('prompt','scenePrompt') for line in (options.get(key) or '').splitlines()
                if re.search(r'내레이션|나레이션|narrat',line,re.I)],
            'contractSha256':contract.get('sha256'),
            'characterLinks':[{k:deepcopy(actor[k]) for k in
                ('character_id','label','source_object_ids','asset_refs','voice_profile_id','voice_language') if k in actor}
                for actor in direction.get('cast',[])],
            'cues':deepcopy(cues),'performances':deepcopy(vocal.get('performances',[])),
            'voiceBindings':deepcopy((metadata.get('deliveryDirection') or {}).get('vocalVoiceBindings',{})),
            'ensembles':deepcopy(vocal.get('ensembles',[])),
            'unresolved':deepcopy(vocal.get('unresolved',[])),
            'vocalTracks':[deepcopy(row) for row in (contract.get('execution') or {}).get('tracks',[])
                if row.get('channel')=='vocal'],
            'assignedCues':assigned,'assignedCueParseStatus':parse_status,
            'cueChecks':cue_checks,
            'nonSpokenSections':sections,
            'policyPresence':{'nonSpokenScope':VOICE_CONTENT_RULES in final_prompt,
                'assignedOnly':'Speak only assigned cue text verbatim' in final_prompt,
                'noSituationReading':VOICE_CONTENT_RULES in final_prompt or 'Never vocalize actions, camera, situation' in final_prompt},
            'mediaTypes':list(media_types or []),'outputAudioAssessment':'not_assessed',
            'evidenceLimit':'input transfer only; not proof of generated audio compliance',
            'fullSubmittedPromptLocation':'metadata.submittedPrompt'}
        summary={'stage':stage,'promptSha256':trace['prompt']['sha256'],
            'promptCharacters':len(final_prompt),'cueCount':len(cues),'assignedCueCount':len(assigned),
            'vocalTrackCount':len(trace['vocalTracks']),'unresolvedCount':len(trace['unresolved']),
            'assignedCueParseStatus':parse_status,'policyPresence':trace['policyPresence'],
            'mediaTypes':trace['mediaTypes'],'detailLocation':'metadata.voiceDiagnostics.trace'}
        history=deepcopy(previous.get('traceHistory',[]))
        if summary not in history:history.append(summary)
        result.update(trace=trace,traceHistory=history[-8:])
        metadata['voiceDiagnostics']=result
        if stage == 'submission_boundary':
            cast = direction.get('cast', [])
            roots = [root for actor in cast for root in actor.get('source_object_ids') or []]
            linked = sum(len(ids) == 1 and roots.count(ids[0]) == 1
                         for actor in cast if (ids := actor.get('source_object_ids')))
            profiles = sum(bool(actor.get('voice_profile_id') and actor.get('voice_description')
                                and actor.get('voice_language') not in (None, '', 'none', 'unresolved'))
                           for actor in cast)
            transferred = sum(any(match['speakerMatch'] is True and match['voiceProfileChecks']
                                  and all(value == 'matched' for value in match['voiceProfileChecks'].values())
                                  and all(value == 'matched' for value in match['fieldMatches'].values())
                                  for match in check['assignmentCandidates']) for check in cue_checks)
            cue_summary = f'발화 전달 {transferred}/{len(cues)}' if cues else '발화 큐 없음'
            logger.info('[voice-trace] job=%s stage=%s · 객체 연결 %d/%d · 보이스 %d/%d · %s · 미확정 %d',
                        job_id, stage, linked, len(cast), profiles, len(cast), cue_summary, len(trace['unresolved']))
        if logger.isEnabledFor(logging.DEBUG):
            logger.debug('[voice-trace-details] job=%s %s', job_id, json.dumps(redact(trace), ensure_ascii=False))
        return result
    except Exception as error:
        logger.warning('[voice-trace] job=%s stage=%s diagnostic_failed=%s',job_id,stage,type(error).__name__)
        return metadata.get('voiceDiagnostics') or {}


def log_scenario_voice_trace(request_id, raw_scenes, scenes):
    """Record quoted candidates, not guessed speakers or new dialogue."""
    try:
        rows=[]
        quote=re.compile(r'"([^"\n]*)"|“([^”]*)”')
        for index,(raw,scene) in enumerate(zip(raw_scenes,scenes)):
            before=raw.get('prompt','');after=scene.get('prompt','')
            candidates=[next(g for g in match.groups() if g is not None) for match in quote.finditer(before)]
            rows.append({'scene':index,'rawCharacters':len(before),'formattedCharacters':len(after),
                'rawSha256':hashlib.sha256(before.encode('utf-8')).hexdigest(),
                'formattedSha256':hashlib.sha256(after.encode('utf-8')).hexdigest(),
                'quotedTextCandidates':candidates,
                'quotedTextChecks':[{'text':text,'preserved':text in after} for text in candidates]})
        logger = logging.getLogger('uvicorn.error')
        candidates = sum(len(row['quotedTextCandidates']) for row in rows)
        missing = sum(not check['preserved'] for row in rows for check in row['quotedTextChecks'])
        logger.info('[scenario-voice-trace] request=%s · 장면 %d · 인용문 후보 %d · 원문 누락 %d · 객체·보이스=후속 단계',
                    request_id, len(scenes), candidates, missing)
        if logger.isEnabledFor(logging.DEBUG):
            from .store import redact
            logger.debug('[scenario-voice-trace-details] request=%s %s', request_id,
                         json.dumps(redact({'version': 'voice-trace-v1', 'scenes': rows}), ensure_ascii=False))
    except Exception as error:
        logging.getLogger('uvicorn.error').warning('[scenario-voice-trace] request=%s diagnostic_failed=%s',
            request_id,type(error).__name__)
