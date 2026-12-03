"""Shared language, voice and accompaniment contract for all video providers."""

import re
import json
import math


def resolve_audio_mix_mode(mode=None, prompt=''):
    """Only explicit simultaneous playback changes the legacy sequential default."""
    if mode is not None:
        if mode not in ('sequential', 'simultaneous'):
            raise ValueError('audioMixMode는 sequential 또는 simultaneous이어야 합니다.')
        return mode
    for sentence in re.split(r'[\n.!?]', prompt or ''):
        if not re.search(r'음원|오디오|보이스|목소리|audio|voice', sentence, re.I):
            continue
        if re.search(r'겹치지|겹치면 안|동시.*(?:않|말|금지)|순서대로|차례대로|sequential|do not overlap', sentence, re.I):
            continue
        if re.search(r'동시에?\s*(?:재생|믹스|믹싱|혼합|나오|들리|합성)|겹쳐\s*(?:재생|줘|들)|simultaneous(?:ly)?|overlap', sentence, re.I):
            return 'simultaneous'
    return 'sequential'


def vocal_overlap_contract(cast, request, context, duration, *, source_duration=None, execution_contract=None):
    """Recover explicit vocal cues without assigning guessed speakers or times."""
    aliases = {}
    for actor in cast:
        for name in [actor['character_id'], actor.get('label'), *actor.get('aliases', []),
                     *actor.get('source_object_ids', [])]:
            if isinstance(name, str) and name:
                aliases.setdefault(name, set()).add(actor['character_id'])
    cues, unresolved = [], []

    def add(row):
        speakers = row.get('speaker_ids')
        if not isinstance(speakers, list) or not speakers or not isinstance(row.get('text'), str):
            return
        if any(not isinstance(s, str) or len(aliases.get(s, ())) != 1 for s in speakers):
            unresolved.append({'kind': 'speaker_unresolved', 'speaker_ids': speakers})
            return
        cue = {'speaker_ids': list(dict.fromkeys(next(iter(aliases[s])) for s in speakers)),
               'text': row['text']}
        if 'start' in row or 'end' in row:
            start, end = row.get('start'), row.get('end')
            if not all(type(v) in (int, float) and math.isfinite(v) for v in (start, end)) or not 0 <= start < end <= duration:
                unresolved.append({'kind': 'vocal_timing_unresolved', 'start': start, 'end': end})
                return
            cue.update(start=start, end=end)
        if 'start' not in cue and any(c['speaker_ids'] == cue['speaker_ids'] and c['text'] == cue['text'] for c in cues):
            return
        if cue not in cues:
            cues.append(cue)

    def visit(value, depth=0, scale=1):
        if depth > 12:
            return
        if isinstance(value, dict):
            rows = value.get('dialogues')
            if isinstance(rows, list):
                for row in rows:
                    if isinstance(row, dict):
                        timed = dict(row)
                        for key in ('start', 'end'):
                            if type(timed.get(key)) in (int, float):
                                timed[key] *= scale
                        add(timed)
            for key, child in value.items():
                if key != 'dialogues':
                    if key == 'previsTimeline' and child:
                        if type(source_duration) not in (int, float) or not math.isfinite(source_duration) or source_duration <= 0:
                            unresolved.append({'kind': 'source_timeline_duration_unresolved'})
                            continue
                        visit(child, depth + 1, duration / source_duration)
                    else:
                        visit(child, depth + 1, scale)
        elif isinstance(value, list):
            for child in value:
                visit(child, depth + 1, scale)

    visit(context)
    performances,ensembles=[],[]
    if execution_contract:
        from .previs_reference import verify_execution_contract
        verify_execution_contract(execution_contract)
        tracks=execution_contract['execution'].get('tracks',[])
        scale=duration/execution_contract['duration']
        sections=re.split(r'(?im)^(?:#{1,6}\s*)?(?=(?:장면|씬|scene|shot)\s*\d+)',request or '')
        blocks=sections[1:]
        joint=re.compile(r'함께[^\n.!?]*(?:부르|노래|랩|발성|외치|말|보컬)|동시[^\n.!?]*(?:노래|랩|발성|목소리)|(?:sing|rap|perform|chant)[^\n.!?]*together|화음[^\n.!?]*(?:맞추|쌓|부르)|unison|harmoniz',re.I)
        negative=re.compile(r'않|하지\s*말|금지|(?:^|\s)안\s+|\b(?:never|not|no)\b',re.I)
        def shared(text):return any(joint.search(line) and not negative.search(line) for line in text.splitlines())
        for index,track in enumerate(tracks):
            if track.get('channel')!='vocal':continue
            owners=[a for a in cast if track['subject'] in a.get('source_object_ids',[])]
            if len(owners)!=1:
                unresolved.append({'kind':'vocal_execution_owner_unresolved','subject':track['subject']});continue
            beat=track.get('sourceBeat')
            scenes=execution_contract['execution'].get('scenes',[])
            beat_ids={s.get('sourceBeat') for s in scenes if type(s.get('sourceBeat')) is int}
            authored='\n'.join(str(s.get('description','')) for s in scenes if s.get('sourceBeat')==beat)
            aligned=len(blocks)==len(beat_ids) and type(beat) is int and 0<=beat<len(blocks)
            text=blocks[beat] if aligned else (authored or request or '')
            mode='rap' if re.search(r'랩|\brap(?:ping)?\b',text,re.I) else ('singing' if re.search(r'노래|부르|멜로디|후렴|화음|\bsing(?:ing)?\b|harmony',text,re.I) else 'vocal')
            performance={'subject':track['subject'],'character_id':owners[0]['character_id'],
                'start':round(track['start']*scale,6),'end':round(track['end']*scale,6),'mode':mode,
                'sourceBeat':beat,'explicitJoint':shared(text) and shared(request or '')}
            languages={'한국어':'ko','영어':'en','일본어':'ja','중국어':'zh','스페인어':'es','프랑스어':'fr',
                       'korean':'ko','english':'en','japanese':'ja','chinese':'zh','spanish':'es','french':'fr'}
            def explicit_language(value):
                value='\n'.join(line for line in value.splitlines() if not negative.search(line))
                matches=re.findall(r'(한국어|영어|일본어|중국어|스페인어|프랑스어)로|\bin\s+(Korean|English|Japanese|Chinese|Spanish|French)\b',value,re.I)
                return {languages[(a or b).lower()] for a,b in matches}
            chosen=explicit_language(text) or explicit_language(sections[0])
            # A conflicting or ambiguous language request remains in the original prose.
            if len(chosen)==1:performance['language']=next(iter(chosen))
            performances.append(performance)
        for a in performances:
            if not a['explicitJoint']:continue
            for b in performances:
                if b['subject']==a['subject'] or not b['explicitJoint'] or b['sourceBeat']!=a['sourceBeat']:continue
                start,end=max(a['start'],b['start']),min(a['end'],b['end'])
                if start>=end:continue
                row=next((e for e in ensembles if e['start']==start and e['end']==end),None)
                if row is None:row={'speaker_ids':[],'start':start,'end':end};ensembles.append(row)
                row['speaker_ids']=list(dict.fromkeys(row['speaker_ids']+[a['character_id'],b['character_id']]))
    # Shared dialogue labels are explicit cast-wide instructions; never infer
    # that any two independently named people must speak together.
    groups = {'두 사람': 2, '세 사람': 3, '두 명': 2, '세 명': 3}
    for line in (request or '').splitlines():
        match = re.match(r'^\s*[-*]?\s*(전체|모두|전원|다 함께|두 사람|세 사람|두 명|세 명|all|everyone)\s*[:：]\s*[“\"](.+?)[”\"]\s*$', line, re.I)
        if match and len(cast) >= 2:
            label, text = match.groups()
            if label in groups and groups[label] != len(cast):
                unresolved.append({'kind': 'group_members_unresolved', 'label': label})
            else:
                add({'speaker_ids': [c['character_id'] for c in cast], 'text': text})
    prompt = ''
    if cues:
        prompt = ('EXPLICIT VOCAL CUES: shared speaker_ids perform simultaneously in distinct voices, '
                  'not one narrator. Preserve overlapping time ranges, exact words and solo turns. '
                  'Untimed cues keep their original script position; do not invent timing.\n'
                  + json.dumps(cues, ensure_ascii=False, separators=(',', ':')))
    return {'cues': cues, 'performances':performances,'ensembles':ensembles,
            'unresolved': unresolved, 'prompt': prompt, 'additionalAiCalls': 0}

VOICE_PERFORMANCE_RULES = (
    "VOICE DELIVERY: Default to brisk, natural conversational pacing, crisp consonants and short pauses. "
    "Never stretch syllables, slow speech or add long gaps to fill a shot; leave reaction time after a line. "
    "Explicit slow delivery, singing tempo and user timing take priority. "
    "For joint greetings, chants, duets or requested overlap, mix two or more distinct voices simultaneously; "
    "retain each speaker's timbre and lip sync, not one narrator. "
    "Preserve overlapping line times instead of serializing them; preserve requested solo turns."
)

LANGUAGE_RULES = """SPOKEN DIALOGUE LANGUAGE
Follow any language explicitly requested for speech, lyrics, or vocals in the current user prompt, even if it differs from a stored voice profile or the defaults below. Apply the override only to the specified speakers, lines, or audio; preserve the voice's timbre and cadence. The language used to write the prompt does not itself specify the audio language.
Where the current user prompt leaves the language unspecified, assign it using these defaults and the character settings or asset descriptions.
1. All cartoon, anime and stylized animation characters speak Korean, regardless of their stated origin.
2. Human characters explicitly described as East Asian speak Korean.
3. Other human characters explicitly described as foreign or non-East-Asian speak English.
4. When the character setting is unspecified, use Korean.
Maintain the same assignment for each character throughout every shot. Preserve the intended meaning of requested dialogue, translating spoken lines into the assigned language. Keep spoken lines in their assigned language when the surrounding production prompt is English. Match audible speech and mouth movements to that language. Preserve the supplied character appearance. Keep explicitly silent scenes silent and add speech only when the scene requests it.
SONG AND VOCAL LANGUAGE
Apply the same language assignment to all intelligible sung words, lyrics, and chants, including background music. For a named character, use that character's assigned language consistently. For an unidentified singer, choir, or background vocal, default to Korean. Preserve the intended meaning of supplied lyrics in the assigned language. Keep instrumental music and wordless melodies free of added lyrics or speech. Respect explicit silence.
MULTI-SPEAKER VOICE CAST
When the script assigns lines to multiple characters, give each one a persistent speaker label tied to their asset identity and a distinct voice timbre, pitch range and speaking cadence consistent with the stated character settings. Keep each speaker's voice stable across close-ups, turns and shot changes.
Write requested dialogue line by line with its time range, speaker name and quoted words. Each solo line is audibly spoken by that named on-screen character with matching lip sync; characters without an active vocal part listen or react. Preserve every requested speaker and line through prompt optimization. For shared greetings, layer all assigned individual voices together in unison, retaining the same voices used in their solo turns. Simultaneous different lines use separate dialogue entries with overlapping time ranges; do not serialize them or replace the group with one narrator. Keep dialogue clearly audible above music and audience cheers. Restrict speaking roles to the requested cast."""


AUDIO_PRODUCTION_RULES = """VOCALS AND ACCOMPANIMENT
Default audio to requested character voices only. Add music, background music, instrumental accompaniment, beats or a backing track only when the user explicitly requests that audio. A dance, stage, cinematic mood or singing request alone does not authorize added music or accompaniment. A request to sing a song without a separate music or accompaniment request uses vocals only. Do not infer music permission from the previs, assets, automatically expanded scene description or genre. When music or accompaniment is explicitly requested, describe its style and balance under the requested voices. For a vocal performance, describe the identified performer's vocal language and voice. Do not invent speech or singing when no vocal performance is requested. Respect instrumental-only, wordless, a cappella, vocals-only and silent instructions. Preserve this user-requested audio scope through prompt expansion and optimization.
Singing, rapping, chanting and humming are vocal performances even when the dialogue list is empty. Give every vocal performer an active voice profile. Derive default language from explicit character settings and supplied descriptions, not the language of the prompt or a guessed nationality. Honor explicit user language overrides. State the selected language for each vocal performer in the final scene description and resolve conflicting language instructions before submitting. Keep named songs as requested context; do not claim that a title or URL supplies the original recording. These are model generation directions, not an uploaded audio track."""

MUSIC_STYLE_RULES = """KOREAN MUSIC STYLE DEFAULT
When generating music, default unspecified melody, rhythm, instrumentation, and arrangement to a natural Korean musical atmosphere appropriate to the scene. Contemporary Korean music is suitable; explicit user music styles and genres take precedence over this default. Do not force traditional Korean instruments or a traditional genre unless requested or appropriate to the scene. This style default does not authorize adding music, lyrics, or voices outside the requested audio scope. Do not restyle or regenerate uploaded audio; preserve the user's supplied recording as the priority background track."""

SPEECH_LANGUAGE_RULES = LANGUAGE_RULES + "\n" + AUDIO_PRODUCTION_RULES + "\n" + MUSIC_STYLE_RULES + "\n" + VOICE_PERFORMANCE_RULES


def requires_vocal_profile(action):
    mode = action.get("vocal_mode")
    if mode is not None:
        if mode not in ("none", "speech", "singing", "humming", "chanting"):
            raise ValueError("Invalid vocal performance mode")
        if mode != "none":
            return True
    # Also reject contradictions between structured mode and direct actor actions.
    # Passive observations such as "listens to a singer" do not describe this actor singing.
    description = action.get("description", "")
    return bool(re.search(
        r"(?i)(?:^\s*|[.;,]\s*|\bwhile\s+|\b(?:starts|begins|continues|keeps|is|are)\s+(?:to\s+)?)"
        r"(?:he |she |they |the (?:singer|performer) )?"
        r"(?:sing(?:s|ing)?\b|rap(?:s|ping)?\b|chant(?:s|ing)?\b|hum(?:s|ming)?\b|노래한다|허밍한다|랩한다)",
        description))
