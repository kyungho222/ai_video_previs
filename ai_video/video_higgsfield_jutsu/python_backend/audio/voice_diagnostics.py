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


def _non_spoken_repetition(options, prompt, sections, assigned):
    """Locate repeated direction literally present in the final prompt."""
    from ..scenario.contract import scene_directive

    def directions(text):
        for line in text.splitlines():
            line = re.sub(r'^\s*[-*]\s+', '', line).strip()
            if re.match(r'^(?:대사|dialogue)\s*[:：]', line, re.I):
                continue
            directive = scene_directive(line)
            if directive and directive[0] in ('action', 'camera', 'sound', 'delivery'):
                yield directive[1]

    candidates = set(directions(options.get('prompt') or ''))
    candidates.update(directions(options.get('scenePrompt') or ''))
    scanned = [row for row in sections if row['present']]
    context_sources = {
        'LATEST USER REQUEST': 'latest_request',
        'UNIQUE ORIGINAL CONTEXT': 'original_scenario',
        'VISUAL COMPLETION DETAILS': 'previs_completion',
    }
    context_ranges = []
    for row in scanned:
        body = prompt[row['start']:row['end']].partition('\n')[2]
        candidates.update(directions(body))
        if row['name'] == 'user_context':
            section_text = prompt[row['start']:row['end']]
            headings = list(re.finditer(r'(?m)^(' + '|'.join(context_sources) + r')[ \t]*$', section_text))
            starts = [row['start'] + heading.start() for heading in headings]
            context_ranges = [(left, right, source) for left, right, source in zip(
                [row['start'], *starts], [*starts, row['end']],
                ['unattributed', *(context_sources[heading[1]] for heading in headings)],
            )]
        if row['name'] != 'state_continuity':
            continue
        try:
            state = json.loads(body)
        except ValueError:
            continue
        unresolved = state.get('unresolvedCore', []) if isinstance(state, dict) else []
        if isinstance(unresolved, dict):
            unresolved = unresolved.get('records', [])
        for finding in unresolved or []:
            detail = finding.get('detail') if isinstance(finding, dict) else None
            if isinstance(detail, str):
                if '\n' in detail:
                    candidates.update(directions(detail))
                else:
                    candidates.add(detail.strip())

    spoken = {row.get('text') for row in assigned if isinstance(row, dict) and isinstance(row.get('text'), str)}
    repeated = []
    for text in candidates - spoken:
        if not text:
            continue
        # A JSON section can contain the same literal in escaped form.
        variants = sorted({text, json.dumps(text, ensure_ascii=False)[1:-1]}, key=len, reverse=True)
        pattern = re.compile('|'.join(re.escape(variant) for variant in variants))
        locations = []
        for row in scanned:
            offsets = [match.start() for match in pattern.finditer(prompt, row['start'], row['end'])]
            if offsets:
                location = {'section': row['name'], 'count': len(offsets), 'offsets': offsets}
                if row['name'] == 'user_context':
                    sources = []
                    for start, end, source in context_ranges:
                        hits = [offset for offset in offsets if start <= offset < end]
                        if hits:
                            sources.append({'source': source, 'count': len(hits), 'offsets': hits})
                    location['sources'] = sources
                locations.append(location)
        count = sum(location['count'] for location in locations)
        if count > 1:
            repeated.append({'text': text, 'totalOccurrences': count, 'locations': locations})
    repeated.sort(key=lambda row: (-row['totalOccurrences'], row['text']))
    return {'method': 'literal_prompt_match',
            'sectionsScanned': [row['name'] for row in scanned],
            'repeatedTextCount': len(repeated), 'repeated': repeated[:20],
            'outputAudioAssessment': 'not_assessed'}


def record_voice_trace(job_id, options, metadata, final_prompt, *, stage, media_types=None):
    """Observe existing facts only; never change the prompt or vocal contract."""
    logger=logging.getLogger('uvicorn.error')
    try:
        from .audio_policy import VOICE_CONTENT_RULES
        from .character_voice import WAN_NATURAL_DIALOGUE, verified_spoken_cue_rows
        from ..storage.store import redact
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
        delivery = metadata.get('deliveryDirection') or {}
        cast_map={actor.get('character_id'):actor.get('source_object_ids') or [] for actor in direction.get('cast',[])}
        marker='ASSIGNED CUES\n'
        event_delivery = delivery.get('timingMode') == 'event'
        if event_delivery:
            try:
                from ..video.event_delivery import verify_event_delivery
                verify_event_delivery(contract or None, delivery, final_prompt, submission=stage == 'submission_boundary')
                for cue in delivery['vocalCueContract']:
                    objects = [cast_map.get(ident, ()) for ident in cue['speakers']]
                    speakers = [ids[0] if len(ids) == 1 else ident
                                for ident, ids in zip(cue['speakers'], objects, strict=True)]
                    assigned.append({**cue, 'speakers': speakers})
                parse_status = 'verified_event_delivery'
            except (ValueError, TypeError, KeyError):
                assigned = []
                parse_status = 'unverified_event_delivery'
        elif marker in final_prompt:
            try:
                from ..video.prompt_sections import WAN_OPENING_TEXT_REVISION
                projection = delivery.get('budgetProjection') or {}
                if projection.get('revision') == WAN_OPENING_TEXT_REVISION:
                    from ..video.prompts import verify_delivery_prompt
                    verify_delivery_prompt(contract, delivery, final_prompt)
                    source_voice = next(row['text'] for row in projection['sourceSections']
                                        if row['name'] == 'voice_dialogue')
                    parsed = verified_spoken_cue_rows(source_voice, delivery)
                elif delivery.get('wanTimedDialogue'):
                    parsed = verified_spoken_cue_rows(final_prompt, delivery)
                else:
                    parsed,_=json.JSONDecoder().raw_decode(final_prompt.split(marker,1)[1])
                if isinstance(parsed,list):assigned=parsed;parse_status='parsed'
                else:parse_status='invalid_shape'
            except (ValueError,TypeError,KeyError):
                parse_status='invalid_timed_dialogue' if delivery.get('wanTimedDialogue') else 'invalid_json'
        natural_cue_verified = (delivery.get('wanTimedDialogue') == WAN_NATURAL_DIALOGUE and parse_status == 'parsed')
        sections=[]
        cues=([dict(cue, speaker_ids=cue['speakers']) for cue in delivery.get('vocalCueContract', ())]
              if event_delivery else vocal.get('cues') or [])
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
        cue_checks=[]
        for index,row in enumerate(cues):
            mapped=[cast_map.get(ident,[]) for ident in row.get('speaker_ids',[])]
            speakers=[ids[0] for ids in mapped] if mapped and all(len(ids)==1 for ids in mapped) else None
            matches=[]
            for assigned_index,item in enumerate(assigned):
                if not isinstance(item,dict) or item.get('text')!=row.get('text'):continue
                actual=item.get('speakers',[])
                voice_refs=dict(zip(actual,item.get('voiceRefs',[])))
                expected_refs={ident:(actor['character_id'] if event_delivery else
                    (delivery.get('vocalVoiceBindings',{}).get(ident,{})
                    .get('profileId') or actor.get('voice_profile_id') or actor.get('character_id')))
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
            'policyPresence':{'nonSpokenScope':natural_cue_verified or VOICE_CONTENT_RULES in final_prompt,
                'assignedOnly':natural_cue_verified or 'Speak only assigned cue text verbatim' in final_prompt,
                'noSituationReading':natural_cue_verified or VOICE_CONTENT_RULES in final_prompt or 'Never vocalize actions, camera, situation' in final_prompt},
            'mediaTypes':list(media_types or []),'outputAudioAssessment':'not_assessed',
            'evidenceLimit':'input transfer only; not proof of generated audio compliance',
            'fullSubmittedPromptLocation':'metadata.submittedPrompt'}
        repetition_count = 0
        if stage == 'submission_boundary' and options.get('provider') == 'wan':
            repetition = _non_spoken_repetition(options, final_prompt, sections, assigned)
            trace['nonSpokenRepetition'] = repetition
            repetition_count = repetition['repeatedTextCount']
        summary={'stage':stage,'promptSha256':trace['prompt']['sha256'],
            'promptCharacters':len(final_prompt),'cueCount':len(cues),'assignedCueCount':len(assigned),
            'vocalTrackCount':len(trace['vocalTracks']),'unresolvedCount':len(trace['unresolved']),
            'assignedCueParseStatus':parse_status,'policyPresence':trace['policyPresence'],
            'mediaTypes':trace['mediaTypes'],'detailLocation':'metadata.voiceDiagnostics.trace'}
        if 'nonSpokenRepetition' in trace:
            summary['repeatedNonSpokenTexts'] = repetition_count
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
            failures = []
            for cue, check in zip(cues, cue_checks):
                reasons = []
                for match in check['assignmentCandidates']:
                    fields = []
                    if match['speakerMatch'] is not True:
                        fields.append('화자 미확인' if match['speakerMatch'] is None else '화자 불일치')
                    profiles_checked = match['voiceProfileChecks']
                    if not profiles_checked:
                        fields.append('보이스 참조 미확인')
                    for ident, status in profiles_checked.items():
                        if status != 'matched':
                            fields.append(f"보이스 참조 {ident} {'누락' if status == 'missing' else '불일치'}")
                    for field, status in match['fieldMatches'].items():
                        if status != 'matched':
                            fields.append(f"{field} {'누락' if status == 'missing' else '불일치'}")
                    if not fields:
                        break
                    reasons.append(f"후보 {match['assignedIndex'] + 1} " + ', '.join(fields))
                else:
                    text = cue.get('text') or ''
                    present = text and (text in final_prompt or json.dumps(text, ensure_ascii=False)[1:-1] in final_prompt)
                    speakers = ', '.join(check['expectedObjects'] or check['speakerIds']) or '미확정'
                    failures.append(f"대사 {check['index'] + 1} · 기대 화자 {speakers} · 제출문 원문 "
                                    f"{'있음' if present else '미확인'} · " + (' / '.join(reasons) or '파싱된 동일 대사 후보 없음'))
            transferred = len(cues) - len(failures)
            cue_summary = f'발화 전달 {transferred}/{len(cues)}' if cues else '발화 큐 없음'
            lines = [f'작업 {job_id} · 발화 제출',
                     f'캐릭터 연결 {linked}/{len(cast)} · 보이스 {profiles}/{len(cast)}',
                     f"{cue_summary} · 미확정 {len(trace['unresolved'])} · 큐 파싱 {parse_status}", *failures]
            if repetition_count:
                lines.append(f'비발화 반복 {repetition_count}건')
            logger.info('[voice-trace] %s', '\n  '.join(lines))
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
            from ..storage.store import redact
            logger.debug('[scenario-voice-trace-details] request=%s %s', request_id,
                         json.dumps(redact({'version': 'voice-trace-v1', 'scenes': rows}), ensure_ascii=False))
    except Exception as error:
        logging.getLogger('uvicorn.error').warning('[scenario-voice-trace] request=%s diagnostic_failed=%s',
            request_id,type(error).__name__)
