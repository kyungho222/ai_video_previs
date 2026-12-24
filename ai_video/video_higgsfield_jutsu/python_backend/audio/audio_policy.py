"""Shared language, voice and accompaniment contract for all video providers."""

import re
import json
import math
import unicodedata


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


def is_music_performance(prompt):
    """Identify music-video or sung performance requests for audio assembly."""
    return any(
        re.search(
            r'뮤직\s*비디오|\bmusic[ -]video\b|(?:노래|듀엣곡?|곡|후렴|소절)[을를]?\s*부(?:르|른|를|름)'
            r'|(?:노래|랩)(?:를|을)?\s*(?:한다|하고|하며|하기)|\bsing(?:s|ing)?\s+(?:a|the|their|his|her)\b',
            clause, re.I
        ) and not re.search(
            r'(?:부르지\s*않|부르지\s*말|노래(?:를)?\s*(?:하지\s*않|금지)|'
            r'뮤직\s*비디오(?:를|는)?\s*(?:아닌|제외|금지)|\b(?:no|never|without|do not)\s+(?:singing|sing|music[ -]video)\b)',
            clause, re.I
        )
        for clause in re.split(r'[\n.!?;]+', prompt or '')
    )


def resolve_wan_vocal_language(text, registered=None):
    """Recognize distinct scripts, then use the registered language for ambiguous words."""
    text = text or ''
    if re.search(r'[가-힣ᄀ-ᇿㄱ-ㆎ]', text):
        return 'ko'
    if re.search(r'[ぁ-ゖァ-ヺ]', text):
        return 'ja'
    if re.search(r'[㐀-䶿一-鿿]', text):
        return 'ja' if registered == 'ja' else 'zh'
    if re.search(r'[¿¡ñ]', text, re.I):
        return 'es'
    if re.search(r'[œç]', text, re.I):
        return 'fr'
    if re.search(r'\b[A-Za-z]{2,}\b', text) and registered in (None, '', 'none', 'unresolved', 'ko', 'ja', 'zh'):
        return 'en'
    return registered if registered not in (None, '', 'none', 'unresolved') else 'ko'


def _mark_timed_vocal_overlap(cues, scene_index):
    """Group explicit overlapping windows, preserving each cue and its own timing."""
    timed = [row for row in cues if 'start' in row and 'end' in row]
    groups = []
    for index, cue in enumerate(timed):
        speakers = set(cue['speaker_ids'])
        peers = {other for other, row in enumerate(timed[:index])
                 if cue['start'] < row['end'] and row['start'] < cue['end']
                 and len(speakers | set(row['speaker_ids'])) > 1}
        if not peers:
            continue
        connected = [group for group in groups if group & peers]
        groups = [group for group in groups if group not in connected]
        groups.append({index, *peers}.union(*connected))
    for group in groups:
        group_id = f"scene_{scene_index}_timed_{min(timed[i]['order'] for i in group)}"
        for index in group:
            cue = timed[index]
            cue.update(delivery='simultaneous' if len(cue['speaker_ids']) > 1 else 'overlap',
                       overlapGroup=group_id)


SCENARIO_SPEAKER_PLACEHOLDER = 'CAST LABEL'


def _is_scenario_speaker_placeholder(label):
    return ' '.join(label.split()).casefold() == SCENARIO_SPEAKER_PLACEHOLDER.casefold()


def resolve_speaker_labels(label, aliases):
    """Resolve a literal label or a list of distinct, uniquely registered speakers."""
    def numbered_name(value):
        value = unicodedata.normalize('NFKC', value).casefold()
        match = re.fullmatch(r'([^\d()]+?)\s*(\d+)\s*(?:\(([^()]+)\))?', value)
        return (re.sub(r'\s+', '', match[1]), match[2], (match[3] or '').strip()) if match else None

    def resolve_one(name):
        if name in aliases:
            return name if len(aliases[name]) == 1 else None
        if _is_scenario_speaker_placeholder(name) and len(aliases.get(SCENARIO_SPEAKER_PLACEHOLDER, ())) == 1:
            return SCENARIO_SPEAKER_PLACEHOLDER
        key = numbered_name(name)
        if key:
            candidates = []
            for alias in aliases:
                candidate = numbered_name(alias)
                if candidate and candidate[:2] == key[:2] and (not key[2] or key[2] == candidate[2]):
                    candidates.append(alias)
            identities = set().union(*(aliases[alias] for alias in candidates))
            if len(identities) == 1:
                return candidates[0]
        return None

    label = label.strip()
    if alias := resolve_one(label):
        return [alias]
    if label in aliases:
        return []
    pieces = re.split(r'\s*(?:[·ㆍ・,，&＆+＋]|(?:및|과|와)\s+|\band\b)\s*', label, flags=re.I)
    names = [resolve_one(piece) for piece in pieces]
    if len(names) < 2 or any(name is None for name in names):
        return []
    identities = {next(iter(aliases[name])) for name in names}
    return names if len(identities) == len(names) and '__narrator__' not in identities else []


def execution_speaker_cast(subjects, cast, bindings):
    """Use existing unbound human roles for authored cues without registering an asset or a voice."""
    claimed = {object_id for actor in cast for object_id in actor.get('source_object_ids', ())}
    claimed.update(object_id for binding in bindings for object_id in binding.get('objectIds', ()))
    claimed.update(actor['character_id'] for actor in cast)
    return [{'character_id': row['id'], 'source_object_ids': [row['id']],
             'label': row.get('label') or row['id']}
            for row in subjects if row.get('kind') == 'human' and row['id'] not in claimed]


def registered_speaker_aliases(cast):
    """Collect labels by identity while retaining ambiguity within each priority tier."""
    # Resolve against registered identities before deriving broad role synonyms.
    # Sets deliberately preserve ambiguity for duplicate names and sheet assets.
    tiers = [{}, {}, {}, {}]  # IDs, declared names, filenames, inferred roles
    def register(tier, name, ident):
        if isinstance(name, str) and name.strip():
            tiers[tier].setdefault(name.strip(), set()).add(ident)
    from ..assets.asset_object_bindings import character_role_terms
    from ..scene.object_union import lettered_person_alias
    roles=('남성','남자','여성','여자','male','female','man','woman','boy','girl',
           '선생님','교사','학생','남학생','여학생','teacher','student')
    for actor in cast:
        ident = actor['character_id']
        for name in [ident, *actor.get('source_object_ids', [])]:
            register(0, name, ident)
        for object_id in actor.get('source_object_ids', ()):
            numbered = re.fullmatch(r'requested_(female|male)_(\d+)', object_id)
            if numbered:
                terms = ('여성', '여자') if numbered[1] == 'female' else ('남성', '남자')
                for term in terms:
                    register(3, f'{term} {numbered[2]}', ident)
        for name in [actor.get('label'), *actor.get('aliases', [])]:
            register(1, name, ident)
            register(1, lettered_person_alias(name), ident)
        for ref in actor.get('asset_refs', []):
            register(0, ref.get('asset_id'), ident)
            if 'bbox' not in ref and ref.get('source_name'):
                filename = str(ref['source_name']).replace('\\', '/').rsplit('/', 1)[-1]
                register(2, filename, ident)
                register(2, filename.rsplit('.', 1)[0] if '.' in filename else filename, ident)
        actor_roles = character_role_terms(str(actor.get('label',''))+' '+
            ' '.join(actor.get('source_object_ids',[]))+' '+str(actor.get('identity_description','')))
        for abbreviation, role in (('남', 'male'), ('여', 'female')):
            if role in actor_roles:
                register(3, abbreviation, ident)
        for name in roles:
            role = character_role_terms(name)
            if role and role <= actor_roles:
                register(3, name, ident)
    aliases = {}
    for tier in tiers:
        for name, members in tier.items():
            if name not in aliases:
                aliases[name] = members
    # Preserve exact registered names and ambiguous role aliases.
    for role in ('남자', '여자', '남성', '여성'):
        particle = '가' if role.endswith('자') else '이'
        if role in aliases:
            aliases.setdefault(role + particle, aliases[role])
    for name in ('내레이션', '나레이션', '해설', 'narration', 'narrator'):
        aliases[name] = {'__narrator__'}
    # Older scenario instructions leaked this literal speaker slot into cards.
    # An otherwise unnamed line has a deterministic owner only with a sole cast member.
    if len(cast) == 1:
        aliases.setdefault(SCENARIO_SPEAKER_PLACEHOLDER, {cast[0]['character_id']})
        aliases.setdefault('배역1', {cast[0]['character_id']})
    return aliases


_VISUAL_TEXT_KINDS = {'typed_text', 'screen_text', 'text_unresolved'}


def project_text_channels(source, requirements):
    """Mask only source-backed word occurrences when parsing them as speech."""
    source = (source or '').replace('\r\n', '\n')
    spans = []
    directions = []
    explicit_speech = []
    for row in requirements:
        kind, quote, words = row.get('kind'), row.get('sourceQuote'), row.get('value')
        if kind not in _VISUAL_TEXT_KINDS | {'dialogue'} or not all(
                isinstance(value, str) and value.strip() for value in (quote, words)):
            continue
        quote = quote.replace('\r\n', '\n')
        if source.count(quote) != 1 or quote.count(words) != 1:
            continue
        start = source.index(quote) + quote.index(words)
        end = start + len(words)
        spans.append((start, end, kind))
        if kind == 'dialogue':
            line = source[source.rfind('\n', 0, start) + 1:source.find('\n', end)
                          if '\n' in source[end:] else len(source)]
            explicit_speech.append((line, row))
        elif row not in directions:
            directions.append(row)
    audible = {(start, end) for start, end, kind in spans if kind == 'dialogue'}
    chars = list(source)
    for start, end, kind in spans:
        if kind == 'dialogue' or (start, end) in audible:
            continue
        if start and end < len(source) and (source[start - 1], source[end]) in (
                ('"', '"'), ('\u201c', '\u201d'), ("'", "'"), ('\u2018', '\u2019')):
            start, end = start - 1, end + 1
        suffix = re.match(r'[ \t]*(?:\([^()\r\n]*\)|\[[^\]\r\n]*\])[.!?]?[ \t]*(?=\n|$)',
                          source[end:])
        if suffix:
            end += suffix.end()
        chars[start:end] = [char if char in '\r\n' else ' ' for char in chars[start:end]]
    return ''.join(chars), directions, explicit_speech


def scene_text_requirements(source):
    direction = source.get('sceneDirection') or {}
    direct_plan = (source.get('directBlenderAnalysis') or {}).get('plan') or {}
    return direction.get('requirements') or direct_plan.get('textRequirements') or ()


def visual_text_instructions(directions):
    instructions = {
        'typed_text': 'Show the typing or text entry of',
        'screen_text': 'Display the exact in-scene text',
        'text_unresolved': 'Preserve as text context without inventing a voice for',
    }
    return '\n'.join(dict.fromkeys(
        f"{instructions[row['kind']]} {json.dumps(row['value'], ensure_ascii=False)}"
        + (f" (objects {', '.join(row['subjects'])})" if row.get('subjects') else '')
        + '. This visual instruction does not authorize speech.'
        for row in directions
    ))


def vocal_overlap_contract(cast, request, context, duration, *, source_duration=None, execution_contract=None,
                           source_prompt=None, dialogue_field_only=False, previs_script=False, preserve_source_overlap=False,
                           wan_language=False, text_requirements=()):
    """Recover explicit vocal cues without assigning guessed speakers or times."""
    from ..scenario.sessions import deduplicate_scenario_echo
    from .character_voice import character_delivery_defaults
    request = deduplicate_scenario_echo(request) if isinstance(request, str) else request
    source_prompt = deduplicate_scenario_echo(source_prompt) if isinstance(source_prompt, str) else source_prompt
    from ..scene.scene_intent import source_scene_sections, source_timing_windows, _source_time_range

    authored_request = (request or '').replace('\r\n', '\n')
    original_sections = source_scene_sections(authored_request)
    request, text_directions, explicit_speech = project_text_channels(authored_request, text_requirements)
    text_directions = [
        {**row, 'sourceCards': [index for index, section in enumerate(original_sections)
                                if row['sourceQuote'].replace('\r\n', '\n') in section['text']]}
        for row in text_directions
    ]
    if source_prompt is not None:
        source_prompt, _, _ = project_text_channels(source_prompt, text_requirements)
    aliases = registered_speaker_aliases(cast)
    delivery_defaults,delivery_defaults_diagnostics=character_delivery_defaults(cast,request,aliases)
    cues, unresolved = [], []
    silent_scenes = []

    def add(row):
        speakers = row.get('speaker_ids')
        if not isinstance(speakers, list) or not speakers or not isinstance(row.get('text'), str):
            return
        if any(not isinstance(s, str) or len(aliases.get(s, ())) != 1 for s in speakers):
            unresolved.append({'kind': 'speaker_unresolved', 'speaker_ids': speakers,'text':row['text'],
                               **({'sourceScene':row.get('sourceScene')} if previs_script else {})})
            return
        cue = {'speaker_ids': list(dict.fromkeys(next(iter(aliases[s])) for s in speakers)),
               'text': row['text']}
        if row.get('mode') == 'narration' and row.get('authorizedNarration'):
            cue['authorizedNarration'] = True
        cue.update({k:row[k] for k in ('sceneInterval','sourceScene','order','mode','language','delivery','deliveryContext','overlapGroup') if k in row})
        if 'start' in row or 'end' in row:
            start, end = row.get('start'), row.get('end')
            if not all(type(v) in (int, float) and math.isfinite(v) for v in (start, end)) or not 0 <= start < end <= duration:
                unresolved.append({'kind': 'vocal_timing_unresolved', 'start': start, 'end': end})
                return
            cue.update(start=start, end=end)
        if 'order' in row:
            window=row.get('sceneInterval')
            matching=[c for c in cues if c['speaker_ids']==cue['speaker_ids'] and c['text']==cue['text']
                      and 'start' in c and 'order' not in c
                      and (not window or window[0]<=c['start']<c['end']<=window[1])]
            if len(matching)==1:
                matching[0].update({k:v for k,v in cue.items() if k not in ('start','end')})
                return
        if 'start' not in cue and 'order' not in cue and any(c['speaker_ids'] == cue['speaker_ids'] and c['text'] == cue['text'] for c in cues):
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
                        card = row.get('sourceScene')
                        words = row.get('text')
                        visual_only = any(words == direction['value'] and card in direction['sourceCards']
                                          for direction in text_directions)
                        also_spoken = any(words == required['value'] and type(card) is int
                                          and 0 <= card < len(original_sections)
                                          and required['sourceQuote'].replace('\r\n', '\n') in
                                              original_sections[card]['text']
                                          for _, required in explicit_speech)
                        if not visual_only or also_spoken:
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

    if not dialogue_field_only and not previs_script:
        visit(context)
    from ..scenario.contract import DIALOGUE_SPEAKER_PREFIX, scene_directive, scenario_sections
    source_sections=source_scene_sections(request)
    def normalized_source(value):
        return (value or '').replace('\r\n', '\n').strip()

    same_source = (isinstance(source_prompt, str) and bool(source_prompt.strip())
                   and normalized_source(source_prompt) == normalized_source(request))
    verified_vocal_tracks = []
    confirmed_source_cards = {}
    if execution_contract:
        from ..previs.previs_reference import verify_execution_contract
        verify_execution_contract(execution_contract)
        if dialogue_field_only and same_source:
            verified_vocal_tracks = [
                track for track in execution_contract['execution'].get('tracks', [])
                if track.get('channel') == 'vocal' and track.get('action') == 'speak'
            ]
            for scene in execution_contract['execution'].get('scenes', []):
                card = scene.get('sourceCard')
                if type(card) is int:
                    confirmed_source_cards.setdefault(card, []).append(scene)
    def mask_dialogue(value):
        return re.sub(r'"[^"\\]*(?:\\.[^"\\]*)*"|“[^”]*”',
                      lambda match: re.sub(r'[^\r\n]', ' ', match[0]), value)
    source = request or ''
    local_end = max((source.rfind(row['text']) + len(row['text']) for row in source_sections), default=0)
    local_start = source.find(source_sections[0]['text']) if source_sections else len(source)
    common_conditions = [source[match.start(1):match.end(1)] for match in re.finditer(
        r'(?im)^[ \t]*#{1,2}[ \t]*(?:음성 및 연출 조건|공통[^\r\n]*|전체 영상 조건|global[^\r\n]*|common[^\r\n]*)[ \t]*\r?\n'
        r'([\s\S]*?)(?=^[ \t]*#{1,2}[ \t]+|\Z)', mask_dialogue(source)) if not local_start <= match.start() < local_end]
    if source_sections:
        # Legacy cards append common setup and policy after the last timed scene.
        last = source_sections[-1]
        footer = re.search(r'(?im)^[ \t]*#{1,2}[ \t]+(?:기본 설정|캐릭터 및 보이스|공통 카메라|음성 및 연출 조건)[ \t]*\r?$',
                           mask_dialogue(last['text']))
        if footer:
            last['text'] = last['text'][:footer.start()]
    authored_end=max((s['range'][1] for s in source_sections if s.get('range')),default=None)
    # A partial scene range (e.g. 4..7 in a 10-second execution) is not the
    # complete source duration. Later explicit ranges may still extend it.
    known_span=(execution_contract or {}).get('duration') or source_duration or duration
    source_span=max(authored_end or 0,known_span)
    confirmed_authored_span = None
    if confirmed_source_cards:
        # Older scripts retain their authored clock even when previs was rendered
        # at a different length. Accept that clock only if all saved card windows
        # confirm the complete proportional mapping.
        windows = source_timing_windows(source_sections, known_span)
        if windows and len(windows) == len(confirmed_source_cards) and all(
            (scenes := confirmed_source_cards.get(card))
            and abs(scenes[0]['start'] - window['interval'][0]) <= 1e-6
            and abs(scenes[-1]['end'] - window['interval'][1]) <= 1e-6
            and all(abs(left['end'] - right['start']) <= 1e-6 for left, right in zip(scenes, scenes[1:]))
            for card, window in enumerate(windows)
        ):
            confirmed_authored_span = windows[-1]['sourceInterval'][1]
            source_span = confirmed_authored_span
    if source_span!=duration:
        unresolved.append({'kind':'vocal_duration_mismatch','sourceDuration':source_span,
                           'outputDuration':duration,'timingPolicy':'existing_proportional_scaling',
                           'dialogueFeasibility':'not_assessed','action':'retain_selected_duration_and_exact_words'})
    preamble=(request or '').split(source_sections[0]['heading'],1)[0] if source_sections else ''
    timed_prose = re.sub(r'‘[^’\n]*’', '', mask_dialogue(preamble))
    if preserve_source_overlap:
        timed_prose += '\n' + '\n'.join(re.findall(
            r'(?im)^[ \t]*(?:개요|overview)[ \t]*[:：][ \t]*(.+)$', mask_dialogue(source)))
    timed_clauses = [(interval, clause) for clause in re.split(r'\n|[.!?;](?=\s|$)',timed_prose)
                     if (interval := _source_time_range(clause))]
    shared_audio = [body for name, body in scenario_sections(source) if name in ('기본 설정', '음악')]
    preamble+='\n'+'\n'.join((*common_conditions, *shared_audio))
    def scoped(text,ident):
        rows=[]
        for clause in re.split(r'\n|(?<=[.!?;])\s+|(?<=하고)\s+|(?<=하며)\s+|\band\b',text,flags=re.I):
            named=[]
            for name,members in aliases.items():
                if re.search(r'(?<![a-z])'+re.escape(name)+r'\s*(?:은|는|이|가|대사|\s+(?:rap|sing|speak|is|talk))',clause,re.I):named.extend(members)
            if not named or ident in named:rows.append(clause)
        return '\n'.join(rows)
    languages={'한국어':'ko','영어':'en','일본어':'ja','중국어':'zh','스페인어':'es','프랑스어':'fr',
               'korean':'ko','english':'en','japanese':'ja','chinese':'zh','spanish':'es','french':'fr'}
    music_performance = is_music_performance(request)

    def explicit_language(value):
        value=re.sub(r'“[^”]*”|"[^"\n]*"','',value)
        value='\n'.join(line for line in value.splitlines() if not VOCAL_NEGATIVE.search(line))
        matches=re.findall(r'(한국어|영어|일본어|중국어|스페인어|프랑스어)로|\bin\s+(Korean|English|Japanese|Chinese|Spanish|French)\b'
                           r'|(?:발화 언어|가사 언어|보컬 언어|노래 언어|speech language|lyric language|vocal language)[ \t]*[:：][ \t]*(한국어|영어|일본어|중국어|스페인어|프랑스어|Korean|English|Japanese|Chinese|Spanish|French)(?=[ \t.,。\r\n]|$)',value,re.I)
        return {languages[(a or b or c).lower()] for a,b,c in matches}
    # The existing source section parser owns timing. Preserve scene windows and
    # textual order; do not invent word-level or equal-duration subdivisions.
    inline_pattern = re.compile(
        r'^\s*[-*]?\s*'+DIALOGUE_SPEAKER_PREFIX+r'([^:：\n]+)[:：]\s*[“"]([^”"]*)[”"]'
        r'\s*(?:\((?P<delivery_ascii>[^()（）\r\n]{1,240})\)|（(?P<delivery_full>[^()（）\r\n]{1,240})）'
        r'|\[(?P<delivery_bracket>[^\[\]\r\n]{1,240})\])?\s*[.。]?\s*$', re.S|re.I)
    delivery_marker = re.compile(r'(?:발성|말투|delivery)\s*[:：]', re.I)
    named_delivery_pattern = re.compile(r'([^:："“”\n]+)[:：]\s*([^"“”\n]+)')
    voice_style = re.compile(r'목소리|음성|말투|어조|톤|속도|\b(?:voice|tone|pace|pitch)\b', re.I)
    spoken_intro = re.compile(
        r'([^.!?。:："“”]{1,160}(?:목소리|음성|어조|말투|톤)\s*(?:으로|로))\s*'
        r'(?:말|인사|질문|대답|속삭|외치|발화|이야기)[가-힣]*[.!。]?\s*$')
    for section_index,section in enumerate(source_sections or [{'text':request or '', 'range':None}]):
        active=None;order=0;in_dialogue=False;joint_members=set();joint_group=None
        delivery_context=None;context_speakers=set();pending_delivery=None
        delivery_block = False
        dialogue_start = 1
        dialogue_payload = False
        dialogue_words_found = False
        pending_speaker = None
        lyrics_block = False
        last_spoken=[]
        lines=re.sub(r'([”"])[ \t]+(?=[^:："“”\n]{1,80}[:：]\s*[“"])',r'\1\n',section['text'])
        # Logical lines retain embedded line breaks inside a quoted performance.
        logical = [re.sub(r'\*\*([^\n]*?)\*\*', r'\1', line).strip()
                   for line in re.findall(r'[^\n“"]*(?:“[^”]*”|"[^"]*")[^\n]*|[^\n]+', lines)]
        directives = [re.sub(r'^[-*]\s+', '', line) for line in logical]
        legacy_window = section.get('range')
        # Old cards may carry dialogue as a speaker row followed by a named
        # vocal direction, even when the silent previs has no vocal track.
        legacy_allowed = bool(execution_contract and dialogue_field_only and same_source and legacy_window and not re.search(
            r'(?im)^[ \t]*(?:[-*][ \t]+)?(?:대사|가사|dialogue|lyrics)[ \t]*[:：]',
            mask_dialogue(section['text'])))
        legacy_speakers = set()
        legacy_delivery_rows = set()
        if legacy_allowed:
            source_start, source_end = (t * execution_contract['duration'] / source_span for t in legacy_window)
            scenes = confirmed_source_cards.get(section_index, [])
            if (scenes and abs(scenes[0]['start'] - source_start) <= 1e-6
                    and abs(scenes[-1]['end'] - source_end) <= 1e-6
                    and all(abs(left['end'] - right['start']) <= 1e-6 for left, right in zip(scenes, scenes[1:]))):
                pending = []
                for line_index, directive_line in enumerate(directives):
                    if delivery_marker.fullmatch(directive_line):
                        following = []
                        for line in directives[line_index + 1:]:
                            row = named_delivery_pattern.fullmatch(line)
                            if not row or scene_directive(line):
                                break
                            if voice_style.search(row[2]) and not VOCAL_NEGATIVE.search(row[2]):
                                following.append(row[1].strip())
                        for quote_index, label in pending:
                            if label in following or (aliases.get(label) and any(
                                    aliases[label] == aliases.get(name) for name in following)):
                                legacy_delivery_rows.add(quote_index)
                    named_quote = inline_pattern.fullmatch(logical[line_index])
                    if named_quote and re.match(r'^[-*]\s+', logical[line_index]):
                        pending.append((line_index, named_quote[1].strip()))
                    else:
                        pending.clear()
            for track in verified_vocal_tracks:
                if (track['start'] < source_start - 1e-6 or track['end'] > source_end + 1e-6
                        or track.get('sourceCard', section_index) != section_index):
                    continue
                owners = [actor['character_id'] for actor in cast if track['subject'] in actor.get('source_object_ids', [])]
                if len(owners) == 1:
                    legacy_speakers.add(owners[0])
        def described(value):
            lead=re.split(r'말|이야기|질문|답|외치|소리|따라|반박|노래|랩|부르|says|speaks|sings',value,maxsplit=1,flags=re.I)[0]
            count_words={'두':2,'세':3,'네':4,'다섯':5,'여섯':6,'two':2,'three':3,'both':2}
            group=re.search(r'(?<![a-z가-힣])(두|세|네|다섯|여섯|\d+)\s*(사람|명|학생|선생님|교사|남자|여자)',lead,re.I)
            english=re.search(r'\b(both|two|three)(?:\s+(people|students|teachers|men|women))?\b',lead,re.I)
            if group or english:
                number,role=(group[1],group[2]) if group else (english[1].lower(),english[2] or 'people')
                count=int(number) if number.isdigit() else count_words[number]
                role={'students':'student','teachers':'teacher','men':'man','women':'woman'}.get(role,role)
                members=({a['character_id'] for a in cast} if role in ('사람','명','people') else aliases.get(role,set()))
                return sorted(members) if count>=2 and len(members)==count else []
            if re.search(r'(?<![a-z가-힣])(?:모두|전원|전체|다\s*함께|all|everyone)(?=[\s이가은는,:：]|$)',lead,re.I):
                return [a['character_id'] for a in cast] if len(cast)>=2 else []
            if re.search(r'남녀(?=[\s이가은는,:：]|$)',lead):
                male,female=aliases.get('남자',set()),aliases.get('여자',set())
                return sorted(male|female) if len(male)==len(female)==1 and male!=female else []
            hits=[];matches=[];covered=[]
            for name,members in aliases.items():
                for match in re.finditer(r'(?<![a-z가-힣])'+re.escape(name)+r'(?=\s|[은는이가와과,:：(（\[]|$)',lead,re.I):
                    matches.append((match.start(),match.end(),members))
            for start,end,members in sorted(matches,key=lambda row:row[1]-row[0],reverse=True):
                if any(start<right and end>left for left,right in covered):continue
                if len(members)!=1:return []
                covered.append((start,end));hits.extend(members)
            return list(dict.fromkeys(hits))
        simultaneous=re.compile(r'동시|함께|겹쳐|겹치|입을\s*맞|simultaneous|unison|overlap',re.I)
        interrupt=re.compile(r'끼어|가로채|끝나기\s*전|interrupt',re.I)
        cue_start = len(cues)
        source_silence = False
        source_joint_groups = set()
        verify_source_vocals = previs_script or bool(legacy_speakers or legacy_delivery_rows)
        if (verify_source_vocals or preserve_source_overlap) and legacy_window:
            for window, prose in timed_clauses:
                if (list(legacy_window)==window and simultaneous.search(prose)
                        and not VOCAL_NEGATIVE.search(prose)
                        and not re.search(r'순서대로|차례대로|번갈아|sequential|in\s+turn',prose,re.I)
                        and any(re.search(pattern,prose,re.I) for pattern in VOCAL_KINDS.values())):
                    members=described(prose)
                    if len(members)>=2:
                        source_joint_groups.add(frozenset(members))
        for line_index, line in enumerate(logical):
            directive_line = directives[line_index]
            # A speaker field applies only to the following explicit utterance.
            speaker = re.fullmatch(r'(?:발화자|화자|speaker)\s*[:：]\s*(.+)', directive_line, re.I)
            if speaker:
                pending_speaker = speaker[1].strip()
                delivery_block = False
                last_spoken = []
                continue
            field_speaker, pending_speaker = pending_speaker, None
            if verify_source_vocals:
                source_silence |= bool(re.fullmatch(
                    r'(?:발성|발화|대사|말투|dialogue|speech|delivery)\s*[:：]\s*(?:없음|없다|대사\s*없음|무발화|none|no\s+speech)[.。]?',
                    directive_line, re.I))
                prose = mask_dialogue(directive_line)
                if (simultaneous.search(prose) and not VOCAL_NEGATIVE.search(prose)
                        and any(re.search(pattern, prose, re.I) for pattern in VOCAL_KINDS.values())):
                    members = described(prose)
                    if len(members) >= 2:
                        source_joint_groups.add(frozenset(members))
            if delivery_marker.fullmatch(directive_line):
                legacy_allowed = False
                delivery_block = True
                last_spoken = []
                active = None
                in_dialogue = False
                continue
            if delivery_block:
                named_delivery = named_delivery_pattern.fullmatch(directive_line)
                speakers = {next(iter(aliases[name])) for name in
                            resolve_speaker_labels(named_delivery[1], aliases)} if named_delivery else set()
                if len(speakers) == 1:
                    matches = [c for c in cues if c.get('sourceScene') == section_index
                               and c.get('order', 0) >= dialogue_start and set(c['speaker_ids']) == speakers]
                    body = named_delivery[2].strip()
                    for cue in matches:
                        cue['deliveryContext'] = '\n'.join(dict.fromkeys(filter(None, (cue.get('deliveryContext'), body))))
                    continue
                if (previs_script or (wan_language and dialogue_field_only)) and re.fullmatch(r'[^:：\n]+[:：]\s*[“"].*[”"]', directive_line, re.S):
                    continue
                delivery_block = False
            # Sectioned scenarios place delivery AFTER quoted words. Bind only
            # the immediately preceding utterance in this scene, by its actual
            # speaker identity; never turn this metadata into another cue.
            following_delivery=re.match(r'^(?:발성|말투|delivery)\s*[:：]\s*(.+)$',directive_line,re.I)
            if following_delivery and last_spoken:
                body=following_delivery[1].strip()
                named=set(described(body))
                previous=last_spoken[0]
                # A nameless direction immediately following one confirmed
                # speaker is unambiguous; an explicitly different name is not.
                mentions=[name for name in aliases if name and re.search(
                    r'(?<![a-z가-힣])'+re.escape(name)+r'(?=\s|[은는이가,:：]|$)',body,re.I)]
                unknown_subject=bool(re.match(r'^\S+(?:은|는|이|가)\s',body))
                if (named and named==set(previous['speaker_ids'])) or (
                        not named and not mentions and not unknown_subject and len(previous['speaker_ids'])==1):
                    existing=previous.get('deliveryContext')
                    previous['deliveryContext']=body if not existing or existing==body else existing+'\n'+body
                else:
                    unresolved.append({'kind':'delivery_context_unresolved','sourceScene':section_index,
                                       'order':previous.get('order'),'reason':'preceding_speaker_not_confirmed'})
                last_spoken=[];active=None;in_dialogue=False
                delivery_context=None;context_speakers=set();pending_delivery=None
                continue
            last_spoken=[]
            directive=scene_directive(directive_line)
            if directive:
                kind,body=directive
                if kind != 'action':
                    legacy_allowed = False
                explicit_field = (dialogue_field_only or field_speaker) and re.match(
                    r'^(?:대사|dialogue)\s*[:：]', directive_line, re.I)
                if kind=='delivery' and not dialogue_field_only and not explicit_field:
                    line='대사: '+body
                    pending_delivery=body
                elif not explicit_field:
                    active=None;in_dialogue=False;joint_members=set();joint_group=None
                    delivery_context=None;context_speakers=set();pending_delivery=None
                    continue
            marker = re.fullmatch(r'(대사|가사|dialogue|lyrics)\s*[:：]\s*(.*)', directive_line, re.S | re.I)
            if marker:
                if not in_dialogue:
                    dialogue_start = order + 1
                lyrics_block = marker[1].casefold() in ('가사', 'lyrics')
                in_dialogue=True;active=None;joint_members=set();joint_group=None
                delivery_context=None;context_speakers=set()
                line=marker[2].strip()
                if dialogue_field_only and re.fullmatch(
                        r'(?:없음|없다|대사\s*없음|무발화|none|no\s+(?:speech|dialogue))[.。]?', line, re.I):
                    in_dialogue = False
                    continue
                dialogue_payload |= bool(line)
                if dialogue_field_only and len(cast) == 1:
                    active = [cast[0]['character_id']]
                if not line:
                    pending_speaker = field_speaker
                    continue
            elif re.match(r'^(?:#{1,6}\s*)?(?:카메라|음향|행동 및 상황|camera|sound)\s*[:：]',line,re.I):
                active=None;in_dialogue=False;joint_members=set();joint_group=None
                delivery_context=None;context_speakers=set();continue
            if field_speaker and in_dialogue and line.startswith(('“', '"')):
                line = f'{field_speaker}: {line}'
            inline = inline_pattern.fullmatch(line)
            analyzed = [
                row for source_line, row in explicit_speech
                if source_line.strip() == line.strip()
                and row['sourceQuote'].replace('\r\n', '\n') in (
                    original_sections[section_index]['text'] if section_index < len(original_sections)
                    else authored_request or '').replace('\r\n', '\n')
                and len(row.get('subjects') or ()) == 1
                and len(aliases.get(row['subjects'][0], ())) == 1
            ]
            analyzed_cue = analyzed[0] if len(analyzed) == 1 else None
            if not inline and analyzed_cue:
                inline = inline_pattern.fullmatch(f"{analyzed_cue['subjects'][0]}: "
                                                  f"\u201c{analyzed_cue['value']}\u201d")
            if not inline and in_dialogue and lyrics_block:
                # A generated lyrics field may contain an unquoted speaker row.
                # Keep prose and stage directions outside the vocal contract.
                lyric = named_delivery_pattern.fullmatch(re.sub(r'^[-*]\s+', '', line))
                if lyric and resolve_speaker_labels(lyric[1], aliases):
                    inline = lyric
            cue_interval = None
            speaker_label = inline[1].strip() if inline else ''
            timed_label = False
            authored_mode = None
            timing_qualifier = None
            if inline and (previs_script or wan_language or preserve_source_overlap):
                timed = re.fullmatch(
                    r'\s*\(([^()]+)\)\s*(.+)|\s*(.+?)\s*\(([^()]+)\)\s*'
                    r'|\s*(\d+(?:\.\d+)?\s*초?\s*[~～–—-]\s*\d+(?:\.\d+)?\s*초?)\s*[,，]\s*(.+)',
                    speaker_label,
                )
                if timed and re.match(r'\s*\d', timed[1] or timed[4] or timed[5]):
                    bare_speaker = (timed[2] or timed[3] or timed[6]).strip()
                    if previs_script or dialogue_field_only or resolve_speaker_labels(bare_speaker, aliases):
                        timing_label = timed[1] or timed[4] or timed[5]
                        cue_interval = _source_time_range(timing_label)
                        qualifier = re.split(r'[,，·]', timing_label, maxsplit=1)
                        if len(qualifier) == 2:
                            timing_qualifier = qualifier[1].strip()
                            # A simultaneous partner's mode does not describe this row's speaker.
                            own_direction = re.split(
                                r'(?:과|와)\s*동시에?\s*', timing_qualifier, maxsplit=1)[-1]
                            own_direction = re.split(
                                r'\b(?:alongside|simultaneously with)\b', own_direction, maxsplit=1, flags=re.I)[0]
                            mode, issues = vocal_kind(own_direction.replace('가창', '노래'))
                            if mode == 'vocal' and own_direction != timing_qualifier:
                                mode, issues = vocal_kind(timing_qualifier.replace('가창', '노래'))
                            if (mode == 'vocal' and not issues and music_performance
                                    and not VOCAL_NEGATIVE.search(timing_qualifier)
                                    and re.search(r'고음|저음|음역|비브라토|\b(?:high|low)\s+(?:note|register)|\bvibrato\b',
                                                  timing_qualifier, re.I)):
                                mode = 'singing'
                            if mode in VOCAL_KINDS:
                                authored_mode = mode
                        speaker_label = bare_speaker
                        timed_label = True
            # A qualified speaker row is explicit even without Markdown bullets.
            standalone_timed = bool(dialogue_field_only and wan_language and timed_label)
            placeholder_speaker = bool(inline and _is_scenario_speaker_placeholder(speaker_label))
            standalone_named = bool(dialogue_field_only and wan_language and inline and section.get('range')
                                    and re.match(r'^[-*]\s+', line)
                                    and (placeholder_speaker or resolve_speaker_labels(speaker_label, aliases)))
            legacy_named_line = (legacy_allowed and inline and re.match(r'^[-*]\s+', line)
                                 and (line_index in legacy_delivery_rows or (
                                     len(members := aliases.get(inline[1].strip(), ())) == 1
                                     and set(members) <= legacy_speakers)))
            if dialogue_field_only and ((not in_dialogue and not legacy_named_line and not standalone_timed
                                         and not standalone_named and not analyzed_cue) or re.match(r'^\s*#{1,6}\s', line)):
                in_dialogue = False
                active = None
                continue
            dialogue_payload |= dialogue_field_only and in_dialogue and bool(line)
            heading=re.match(r'^\s*(?:#{1,6}\s*)?(.+?)\s+(?:대사|가사|dialogue|lyrics)\s*[:：]?\s*$',line,re.I)
            quoted=re.match(r'^\s*[“"](.*)[”"]\s*$',line,re.S)
            if heading:
                active=[heading[1].strip()];in_dialogue=True
                delivery_context=None;context_speakers=set();continue
            suffix = ((inline['delivery_ascii'] or inline['delivery_full'] or inline['delivery_bracket'] or '').strip()
                      if inline and inline.re is inline_pattern else '')
            inline_context=None
            line_language=None
            if inline:
                label, words = speaker_label, inline[2]
                if analyzed_cue and words == analyzed_cue['value']:
                    label = analyzed_cue['subjects'][0]
                if timed_label and not cue_interval:
                    unresolved.append({'kind': 'vocal_timing_unresolved', 'sourceScene': section_index})
                    continue
                resolved_labels = resolve_speaker_labels(label, aliases)
                if (standalone_timed or placeholder_speaker) and not resolved_labels:
                    unresolved.append({'kind': 'speaker_unresolved', 'speaker_ids': [label], 'text': words})
                    continue
                if wan_language:
                    tagged = re.fullmatch(r'(.+?)\s*[(（]([^()（）]+)[)）]\s*', label)
                    if tagged and tagged[1].strip() in aliases:
                        qualifier = re.sub(r'로$', '', tagged[2].strip())
                        line_language = languages.get(qualifier.lower())
                        if line_language:
                            label = tagged[1]
                if resolved_labels:
                    label = resolved_labels if len(resolved_labels) > 1 else resolved_labels[0]
                    inline_context = timing_qualifier
                elif not previs_script and len(aliases.get(label.strip(),()))!=1:
                    named=described(label)
                    if len(named)==1:
                        inline_context=label.strip();label=named
            elif quoted:label,words=active or [],quoted[1]
            else:
                # New scenario cards put vocal acting in prose before dialogue.
                # Reuse exact actor resolution, accepting only fully covered
                # voice-only sentences; never consume mixed visual actions.
                if not in_dialogue and len(described(line))==1:
                    from .character_voice import voice_only_direction
                    if voice_only_direction(line,aliases):in_dialogue=True
                if (not in_dialogue and simultaneous.search(line) and not VOCAL_NEGATIVE.search(line)
                        and any(re.search(pattern,line,re.I) for pattern in VOCAL_KINDS.values())
                        and len(described(line))>=2):
                    in_dialogue=True
                if in_dialogue:
                    active=described(line)
                    # Preserve the source description, not inferred emotion/pitch labels.
                    # Bound a single cue's context; long prose remains in USER CONTEXT.
                    delivery_context=line if active and line not in aliases and len(line)<=600 else None
                    context_speakers=set(active) if delivery_context else set()
                    if simultaneous.search(line) and not VOCAL_NEGATIVE.search(line) and len(active)>=2:
                        joint_members=set(active);joint_group=f'scene_{section_index}_overlap_{order+1}'
                    elif (interrupt.search(line) and not VOCAL_NEGATIVE.search(line) and active and cues
                          and (not previs_script or cues[-1].get('sourceScene')==section_index)):
                        previous=cues[-1]
                        joint_members=set(active+previous['speaker_ids']);joint_group=f'scene_{section_index}_overlap_{order}'
                        previous.update(delivery='overlap',overlapGroup=joint_group)
                    else:
                        joint_members=set();joint_group=None
                        if len(active)>1:active=None
                if re.match(r'^\s*#{1,6}\s',line):
                    active=None;in_dialogue=False;delivery_context=None;context_speakers=set()
                continue
            order+=1
            speakers=label if isinstance(label,list) else [label.strip()]
            label=label.strip() if isinstance(label,str) else ''
            dialogue_words_found |= bool(words.strip())
            if re.fullmatch(r'전체|모두|전원|다 함께|두 사람|세 사람|두 명|세 명|all|everyone',label,re.I):
                count={'두 사람':2,'두 명':2,'세 사람':3,'세 명':3}.get(label,len(cast))
                if len(cast)<2 or count!=len(cast):
                    unresolved.append({'kind':'group_members_unresolved','label':label});continue
                speakers=[a['character_id'] for a in cast]
            if not speakers:
                unresolved.append({'kind':'speaker_unresolved','text':words,'order':order,
                                   'sourceScene':section_index});continue
            identities={next(iter(aliases[s])) for s in speakers if len(aliases.get(s,()))==1}
            if inline_context:
                delivery_context=inline_context if len(inline_context)<=600 else None
                context_speakers=identities if delivery_context else set()
            elif pending_delivery:
                delivery_context=pending_delivery;context_speakers=joint_members or identities;pending_delivery=None
            elif identities!=context_speakers and not (joint_group and identities<=context_speakers):
                delivery_context=None;context_speakers=set()
            if joint_group and (not identities or not identities<=joint_members):
                joint_group=None;joint_members=set()
            identity=next(iter(aliases.get(speakers[0],[])),'?')
            actor_text=scoped(section['text'],identity)
            if authored_mode or (lyrics_block and in_dialogue):
                mode = authored_mode or 'singing'
            else:
                mode, issues = vocal_kind(actor_text, scoped(preamble, identity),
                                          inherit_performance=len(cast) == 1)
                unresolved.extend(issues)
            language=next((a.get('voice_language') for a in cast if aliases.get(speakers[0])=={a['character_id']}),None)
            chosen = ({line_language} if line_language else
                      (explicit_language(' '.join(filter(None, (inline_context, suffix)))) if wan_language else set())
                      or explicit_language(actor_text) or explicit_language(scoped(preamble,identity)))
            if len(chosen)==1:language=next(iter(chosen))
            elif len(chosen)>1:
                language='unresolved';unresolved.append({'kind':'speaker_language_conflict','speaker_ids':[label]})
            elif wan_language:
                language=resolve_wan_vocal_language(words, language)
            row={'speaker_ids':speakers,'text':words,'order':order,'sourceScene':section_index,'mode':mode if mode!='vocal' else 'speech',
                 'delivery':'simultaneous' if len(speakers)>1 or joint_group else 'sequential'}
            if delivery_context and (identities==context_speakers or joint_group and identities<=context_speakers):
                row['deliveryContext']=delivery_context
            intro = ''
            if previs_script and inline and len(identities) == 1 and line_index:
                preceding = directives[line_index - 1]
                phrase = spoken_intro.search(preceding)
                if phrase and not VOCAL_NEGATIVE.search(preceding) and set(described(preceding)) == identities:
                    intro = re.split(r'(?:으며|면서|며)\s+', phrase[1])[-1].strip()
            if intro or suffix:
                row['deliveryContext'] = '\n'.join(dict.fromkeys(filter(None, (
                    row.get('deliveryContext'), intro, suffix,
                ))))
            if joint_group:row['overlapGroup']=joint_group
            if identities == {'__narrator__'}:
                row.update(mode='narration', authorizedNarration=True, language=language or 'ko')
            elif language:row['language']=language
            if section['range']:
                scale=duration/source_span
                row['sceneInterval']=[round(t*scale,6) for t in section['range']]
            if cue_interval:
                row['start'],row['end']=(round(t*duration/source_span,6) for t in cue_interval)
            add(row)
            last_spoken=[c for c in cues if c.get('sourceScene')==section_index and c.get('order')==order
                         and c['text']==words and set(c['speaker_ids'])==identities]
            if len(last_spoken)!=1:last_spoken=[]
            if inline:active=speakers
        if dialogue_field_only and dialogue_payload and not dialogue_words_found and len(cues) == cue_start:
            unresolved.append({'kind': 'source_dialogue_unresolved', 'sourceScene': section_index,
                               'reason': 'explicit_dialogue_field_has_no_extracted_utterance'})
        placed = cues[cue_start:]
        _mark_timed_vocal_overlap(placed, section_index)
        if verify_source_vocals or preserve_source_overlap:
            if previs_script and source_silence:
                silent_scenes.append(section_index)
            if source_silence and placed:
                del cues[cue_start:]
                unresolved.append({'kind': 'previs_dialogue_silence_conflict', 'sourceScene': section_index})
            elif placed and source_joint_groups and not any(c.get('overlapGroup') for c in placed):
                speakers = [speaker for cue in placed for speaker in cue['speaker_ids']]
                if len(speakers) == len(set(speakers)) and source_joint_groups == {frozenset(speakers)}:
                    for cue in placed:
                        cue.update(delivery='simultaneous', overlapGroup=f'scene_{section_index}_joint')
                elif verify_source_vocals:
                    unresolved.append({'kind': 'previs_dialogue_overlap_unresolved', 'sourceScene': section_index})
    performances,ensembles,suppressed=[],[],[]
    if execution_contract:
        tracks=execution_contract['execution'].get('tracks',[])
        scale=duration/execution_contract['duration']
        confirmed_scenes=execution_contract['execution'].get('scenes',[])
        # Source beats are execution indices, not arbitrary card positions. An
        # unchanged source plus a complete one-to-one sequence establishes the
        # mapping even when the compiler used generic shot titles.
        one_to_one=(bool(source_sections) and len(confirmed_scenes)==len(source_sections)
            and all(s.get('sourceBeat')==i for i,s in enumerate(confirmed_scenes))
            and abs(confirmed_scenes[0]['start'])<1e-6
            and abs(confirmed_scenes[-1]['end']-execution_contract['duration'])<1e-6
            and all(abs(a['end']-b['start'])<1e-6 for a,b in zip(confirmed_scenes,confirmed_scenes[1:])))
        aligned_scenes=(one_to_one and (same_source or source_prompt is None and all(isinstance(s.get('title'),str)
            and s['title'].strip() and s['title'].strip().casefold() in source_sections[i]['heading'].casefold()
            for i,s in enumerate(confirmed_scenes))))
        card_windows={}
        cards=[s.get('sourceCard') for s in confirmed_scenes]
        if (same_source and confirmed_scenes and all(type(i) is int for i in cards)
                and cards==sorted(cards) and set(cards)==set(range(len(source_sections)))
                and abs(confirmed_scenes[0]['start'])<1e-6
                and abs(confirmed_scenes[-1]['end']-execution_contract['duration'])<1e-6
                and all(abs(a['end']-b['start'])<1e-6 for a,b in zip(confirmed_scenes,confirmed_scenes[1:]))):
            for card in sorted(set(cards)):
                group=[s for s in confirmed_scenes if s['sourceCard']==card]
                card_windows[card]=[group[0]['start'],group[-1]['end']]
        if aligned_scenes:
            for cue in cues:
                index=cue.get('sourceScene')
                if (not cue.get('sceneInterval') and 'start' not in cue and 'end' not in cue
                        and type(index) is int and 0<=index<len(confirmed_scenes)):
                    scene=confirmed_scenes[index]
                    cue['sceneInterval']=[round(scene['start']*scale,6),round(scene['end']*scale,6)]
                    cue['timingSource']='confirmed_execution_scene'
        for cue in cues:
            window=card_windows.get(cue.get('sourceScene'))
            if window and not cue.get('sceneInterval') and 'start' not in cue and 'end' not in cue:
                cue['sceneInterval']=[round(v*scale,6) for v in window]
                cue['timingSource']='confirmed_source_card_window'
        for cue in cues:
            if 'sceneInterval' not in cue and 'start' not in cue:
                unresolved.append({'kind':'vocal_scene_timing_unresolved','sourceScene':cue.get('sourceScene'),
                    'order':cue.get('order'),'reason':'source_to_execution_scene_mapping_unconfirmed'})
        blocks=[section['text'] for section in source_sections]
        joint=re.compile(r'함께[^\n.!?]*(?:부르|노래|랩|발성|외치|말|보컬)|동시[^\n.!?]*(?:노래|랩|발성|목소리|말|외치|소리)|(?:sing|rap|perform|chant)[^\n.!?]*together|화음[^\n.!?]*(?:맞추|쌓|부르)|unison|harmoniz',re.I)
        negative=VOCAL_NEGATIVE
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
            timed=[s for s in source_sections if s['range'] and s['range'][0]*duration/source_span<=track['start']*scale+1e-6
                   and s['range'][1]*duration/source_span>=track['end']*scale-1e-6]
            text=timed[0]['text'] if len(timed)==1 else blocks[beat] if aligned else (authored if source_sections else request or authored or '')
            actor_text=scoped(text,owners[0]['character_id'])
            global_text=scoped(preamble,owners[0]['character_id'])
            mode,mode_issues=vocal_kind(actor_text,global_text,inherit_performance=len(cast)==1)
            if not dialogue_field_only:
                unresolved.extend({**issue,'subject':track['subject'],'sourceBeat':beat} for issue in mode_issues)
                if mode=='none':unresolved.append({'kind':'forbidden_vocal_track','subject':track['subject'],'sourceBeat':beat})
            performance={'subject':track['subject'],'character_id':owners[0]['character_id'],
                'start':round(track['start']*scale,6),'end':round(track['end']*scale,6),'mode':mode,
                'sourceBeat':beat,'explicitJoint':shared(text) and shared(request or '')}
            matching_cues=[c for c in cues if owners[0]['character_id'] in c['speaker_ids']
                           and (c['sceneInterval'][0]<performance['end'] and c['sceneInterval'][1]>performance['start']
                                if c.get('sceneInterval') else c['start']<performance['end'] and c['end']>performance['start']
                                if 'start' in c and 'end' in c else c.get('sourceScene')==beat)]
            # A resolved quoted dialogue section owns its speaking roles.
            # Keep ambiguous sources and non-dialogue singing/rap performances.
            scene_cues=[c for c in cues if c.get('sceneInterval')
                and c['sceneInterval'][0]<=performance['start']+1e-6
                and performance['end']<=c['sceneInterval'][1]+1e-6]
            unquoted=re.sub(r'“[^”]*”|"[^"\n]*"','',text)
            owner_names=[re.escape(name) for name,members in aliases.items() if members=={owners[0]['character_id']}]
            named_vocal=bool(owner_names) and any(
                re.match(r'^\s*(?:대사\s*[:：]\s*)?(?:'+ '|'.join(owner_names)+r')(?:은|는|이|가)\s*',line,re.I)
                and vocal_kind(line)[0] not in ('vocal','none')
                for line in re.split(r'[\n.!?]',unquoted))
            if (mode=='speech' and track.get('action')=='speak' and scene_cues
                    and not matching_cues and not named_vocal and not any(i.get('kind') in
                        ('speaker_unresolved','group_members_unresolved','vocal_mode_conflict',
                         'vocal_mode_sequence_unresolved') for i in unresolved)):
                suppressed.append({**performance,'reason':'resolved_source_dialogue_assigns_other_speakers'})
                continue
            if matching_cues:
                performance['explicitJoint']=any(c.get('delivery') in ('simultaneous','overlap') for c in matching_cues)
            elif (dialogue_field_only and mode != 'humming'
                  and not (music_performance and mode in ('singing', 'rap', 'chanting'))):
                suppressed.append({**performance, 'reason': 'no_authored_dialogue_for_track'})
                continue
            chosen=explicit_language(actor_text) or explicit_language(global_text)
            # A conflicting or ambiguous language request remains in the original prose.
            if len(chosen)==1:performance['language']=next(iter(chosen))
            elif wan_language and mode != 'humming':
                if len(chosen) > 1:
                    unresolved.append({'kind':'speaker_language_conflict','speaker_ids':[owners[0]['character_id']]})
                else:
                    song_vocal = mode in ('singing', 'rap', 'chanting') or (
                        music_performance and mode in ('vocal', 'unresolved'))
                    registered = 'ko' if song_vocal else owners[0].get('voice_language')
                    performance['language'] = resolve_wan_vocal_language('', registered)
            performances.append(performance)
        for cue in cues:
            window=cue.get('sceneInterval')
            for speaker in cue['speaker_ids']:
                if speaker == '__narrator__':continue
                if window and not any(p['character_id']==speaker and p['start']<window[1] and p['end']>window[0] for p in performances):
                    unresolved.append({'kind':'source_dialogue_missing_vocal_track','speaker':speaker,'sceneInterval':window,'order':cue.get('order')})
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
    for line in (() if dialogue_field_only or previs_script else (request or '').splitlines()):
        match = re.match(r'^\s*[-*]?\s*(전체|모두|전원|다 함께|두 사람|세 사람|두 명|세 명|all|everyone)\s*[:：]\s*[“\"](.+?)[”\"]\s*$', line, re.I)
        if match and len(cast) >= 2:
            label, text = match.groups()
            if label in groups and groups[label] != len(cast):
                unresolved.append({'kind': 'group_members_unresolved', 'label': label})
            else:
                add({'speaker_ids': [c['character_id'] for c in cast], 'text': text})
    prompt = ''
    if cues:
        prompt = ('EXPLICIT VOCAL CUES: shared speaker_ids or explicit overlapGroup retain simultaneous distinct voices; '
                  'other single speakers retain sequential order within their sceneInterval, not simultaneous by window alone. '
                  'Preserve exact words and solo turns. '
                  'Untimed cues keep their original script position; do not invent timing.\n'
                  + json.dumps(cues, ensure_ascii=False, separators=(',', ':')))
    timing_diagnostics=[{'sourceScene':c.get('sourceScene'),'order':c.get('order'),
        'source':c.get('timingSource','explicit_source_interval'),
        'characters':len(c['text']),'availableSeconds':round(c['sceneInterval'][1]-c['sceneInterval'][0],6),
        'assessment':'scene_availability_only_not_verified_speech_duration'} for c in cues if c.get('sceneInterval')]
    # Conservative textual feasibility warning, never measured audio or a
    # command to stretch/rush speech. Explicit singing/overlap is not serial speech.
    speech=[c for c in cues if c.get('mode')=='speech']
    if speech and len(speech)==len(cues) and not ensembles and not any(
            len(c.get('speaker_ids',[]))>1 or c.get('overlapGroup') for c in speech):
        words=[c['text'] for c in speech]
        words += [u['text'] for u in unresolved if u.get('kind')=='speaker_unresolved' and u.get('text')]
        syllables=sum(len(re.findall(r'[가-힣]',w)) for w in words)
        minimum=syllables/7
        timing_diagnostics.append({'kind':'speech_text_feasibility','koreanSyllables':syllables,
            'availableSeconds':duration,'estimatedMinimumSeconds':round(minimum,3),
            'assumedUpperSyllablesPerSecond':7,'assessment':'text_estimate_not_audio_measurement'})
        if minimum>duration:
            unresolved.append({'kind':'dialogue_time_budget_exceeded','koreanSyllables':syllables,
                'estimatedMinimumSeconds':round(minimum,3),'availableSeconds':duration,
                'action':'preserve_requested_duration_and_words_record_unresolved'})
    return {'cues': cues, 'performances':performances,'ensembles':ensembles,'suppressedPerformances':suppressed,'timingDiagnostics':timing_diagnostics,
            **({'dialogueFieldOnly': True} if dialogue_field_only else {}),
            **({'confirmedAuthoredDuration': confirmed_authored_span} if confirmed_authored_span else {}),
            **({'silentSourceScenes': silent_scenes} if previs_script else {}),
            'unresolved': unresolved, 'prompt': prompt, 'additionalAiCalls': 0,
            **({'textDirections': text_directions} if text_directions else {}),
            'deliveryDefaults':delivery_defaults,'deliveryDefaultsDiagnostics':delivery_defaults_diagnostics}

def schedule_scene_dialogue(cues, source, silence_intervals):
    """Assign model-facing cue times only where Korean sequential speech fits."""
    scene_windows = {cue['sourceScene']: tuple(cue['sceneInterval'])
                     for cue in source.get('cues', [])
                     if type(cue.get('sourceScene')) is int and cue.get('sceneInterval')}
    diagnostics = []
    for scene, window in scene_windows.items():
        rows = [cue for cue in cues if cue.get('sourceScene') == scene]
        if not rows or any(cue.get('mode') != 'speech' or cue.get('language') != 'ko'
                or cue.get('delivery') != 'sequential' or len(cue.get('speakers', [])) != 1
                or cue.get('overlapGroup') or type(cue.get('order')) is not int
                or tuple(cue.get('sceneInterval') or ()) != window for cue in rows):
            continue
        if len({cue['order'] for cue in rows}) != len(rows):
            continue
        start, end = window
        if any(a < end and start < b for a, b in silence_intervals):
            continue
        if any(cue.get('sourceScene') != scene and 'start' in cue and 'end' in cue
               and cue['start'] < end and start < cue['end'] for cue in cues):
            continue
        if any(p['start'] < end and start < p['end'] and (p.get('explicitJoint') or
                p.get('mode') in ('singing', 'rapping', 'humming', 'chanting', 'rap'))
                for p in source.get('performances', [])):
            continue
        rows.sort(key=lambda cue: cue['order'])
        syllables = [len(re.findall(r'[가-힣]', cue['text'])) for cue in rows]
        if not all(syllables):
            continue
        pause = .15
        minimum = sum(syllables) / 7 + pause * (len(rows) - 1)
        detail = {'sourceScene': scene, 'sceneInterval': list(window), 'koreanSyllables': sum(syllables),
                  'requiredSeconds': round(minimum, 3), 'availableSeconds': round(end - start, 3),
                  'assessment': 'text_estimate_not_audio_measurement'}
        previous = None
        for cue, count in zip(rows, syllables):
            if 'start' not in cue or 'end' not in cue:
                previous = None
                continue
            available = round(cue['end'] - cue['start'], 6)
            if count / 7 > available:
                diagnostics.append({'kind': 'dialogue_cue_time_budget_exceeded', 'order': cue['order'],
                                    'availableSeconds': available, 'koreanSyllables': count})
            if previous and previous['speakers'] != cue['speakers']:
                gap = round(cue['start'] - previous['end'], 6)
                if gap < pause:
                    diagnostics.append({'kind': 'dialogue_speaker_gap_short', 'order': cue['order'],
                                        'availableSeconds': gap})
            previous = cue
        if minimum > end - start + 1e-6:
            diagnostics.append({'kind': 'dialogue_scene_time_budget_exceeded', **detail})
            continue
        # Do not move an authored time or make up a numeric pace for explicit delivery.
        if any('start' in cue or 'end' in cue or re.search(
                r'천천히|느리게|빠르게|(?:느린|빠른)\s*속도|속도로|초당|'
                r'\b(?:slowly|quickly|pace|tempo|(?:slow|fast|brisk)\s+(?:speech|delivery))\b',
                cue.get('deliveryContext') or '', re.I) for cue in rows):
            continue
        intervals = []
        for cue in rows:
            speaker = cue['speakers'][0]
            matches = {(max(start, p['start']), min(end, p['end']))
                       for p in source.get('performances', []) if p.get('subject') == speaker
                       and p.get('mode') in ('speech', 'vocal') and p['start'] < end and start < p['end']}
            if len(matches) > 1:
                break  # Several execution beats cannot be assigned to a line by guesswork.
            intervals.append(next(iter(matches), window))
        if len(intervals) != len(rows):
            continue
        for rate in (6, 7):
            planned = []
            cursor = start
            for (left, right), count in zip(intervals, syllables):
                begin = max(left, cursor)
                finish = begin + count / rate
                if finish > right + 1e-6:
                    break
                planned.append([round(begin, 6), round(min(finish, right), 6)])
                cursor = finish + pause
            if len(planned) == len(rows):
                for cue, (begin, finish) in zip(rows, planned):
                    cue.update(start=begin, end=finish)
                diagnostics.append({'kind': 'dialogue_scene_times_assigned', **detail, 'cueIntervals': planned})
                break
        else:
            diagnostics.append({'kind': 'dialogue_scene_vocal_window_unresolved', **detail})
    return diagnostics


VOICE_CONTENT_RULES = (
    "Never read scene descriptions, actions, camera directions, labels or IDs aloud; they are non-spoken instructions. "
    "Narration requires an explicit user request; only then may explicitly designated narration text be read. "
    "Otherwise use only requested character dialogue or vocal performances. "
    "Voice profiles do not authorize speech. No requested vocal part means no speech, not muted requested ambience/effects."
)

VOICE_PERFORMANCE_RULES = (
    "VOICE DELIVERY: Keep each CAST voice recognizable with stable timbre and baseline range. "
    "Honor explicit voice age, delivery, pace and timing; PERFORMANCE NOTES guide expression only. "
    "For singing and rap, preserve the requested tempo, rhythm and vocal arrangement. "
    "Preserve solo turns and layer distinct voices for prescribed unison or overlapping lines."
)

SPEECH_PROSODY_RULES = (
    "For each spoken cue, keep natural conversational delivery, slightly brisk only when the cue gives no pace, "
    "emotion, or breathing direction. Follow the line's directions and preserve its meaningful pauses and intonation."
)


CONVERSATIONAL_VOICE_RULES = (
    "ORDINARY DIALOGUE: Perform like actors speaking to each other on a film set. "
    "React to the other person's words and expression; carry the emotion through each turn and shot. "
    "Use everyday Korean intonation and connected pronunciation for Korean lines. " + SPEECH_PROSODY_RULES + " "
    "Avoid scripted recitation, evenly timed syllables and repetitive endings. Keep each voice, exact words and cue timing."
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

SPEECH_LANGUAGE_RULES = "\n".join((LANGUAGE_RULES, AUDIO_PRODUCTION_RULES, MUSIC_STYLE_RULES,
                                   VOICE_CONTENT_RULES, VOICE_PERFORMANCE_RULES, CONVERSATIONAL_VOICE_RULES))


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


VOCAL_NEGATIVE = re.compile(r'않|하지\s*말|금지|없이|없는|없음|없다|(?:^|\s)안\s+|\b(?:never|not|no|without)\b',re.I)


VOCAL_KINDS = {'rap':r'랩|\brap(?:s|ping)?\b',
    'singing':r'노래|부르|멜로디|후렴|화음|\bsing(?:s|ing)?\b|harmony',
    'chanting':r'구호|외치|\bchant(?:s|ing)?\b', 'humming':r'허밍|\bhum(?:s|ming)?\b',
    'speech':r'대화|대사|말(?:한|하|을)|\bspeak(?:s|ing)?\b|\btalk(?:s|ing)?\b|\bdialogue\b'}


def vocal_kind(text, global_text='', *, inherit_performance=False):
    """Bounded source meaning, not a priority list of isolated music keywords."""
    positive,blocked=set(),set()
    def observe(value, global_only=False):
        value=re.sub(r'“[^”]*”|"[^"\n]*"','',value or '')
        for clause in re.split(r'[\n.!?;]',value or ''):
            term='(?:'+'|'.join(VOCAL_KINDS.values())+r'|배경\s*음악|음악|내레이션|\bbgm\b|\bnarration\b|\bbackground\s+music\b)'
            listing=re.fullmatch(r'\s*[-*]?\s*((?:'+term+r'\s*(?:,|및|또는|과|와|or|and)\s*)+'+term+
                r')\s*(?:의\s*박자에\s*맞춘\s*발화)?\s*(?:을|를)?\s*(?:(?:사용|생성|발성)?하지\s*(?:않\w*|말\w*)|쓰지\s*않\w*|넣지\s*않\w*|금지\w*)\s*',clause,re.I)
            if listing:
                blocked.update(kind for kind,pattern in VOCAL_KINDS.items() if re.search(pattern,listing[1],re.I))
                continue
            for kind,pattern in VOCAL_KINDS.items():
                for match in re.finditer(pattern,clause,re.I):
                    tail=clause[match.end():match.end()+28]
                    head=clause[max(0,match.start()-16):match.start()]
                    if re.match(r'\s*(?:가|는|를)?\s*(?:없는|하지\s*않는)\s*(?:인물|사람|캐릭터|멤버|상대)',tail):continue
                    if re.match(r'\s*(?:이|가|을|를)?\s*(?:끝나|끝난|마친|종료|ended|finished)',tail,re.I):continue
                    other=[m.start() for p in VOCAL_KINDS.values() for m in re.finditer(p,tail,re.I) if m.start()>0]
                    local_tail=tail[:min(other)] if other else tail
                    if re.fullmatch(r'\s*(?:나|와|과|또는|및|,|or|and)\s*',local_tail,re.I):
                        endings=[m.end() for p in VOCAL_KINDS.values() for m in re.finditer(p,tail,re.I)]
                        local_tail=tail[max(endings):] if endings else tail
                    # Negation must qualify the performance, not a later predicate
                    # such as music "not disturbing dialogue".
                    neg=bool(re.match(r'^[\s을를은는이가도]*(?:없이|없는|없음|없다|금지|(?:사용|추가|생성|발성|진행)?하지\s*(?:않|말)|넣지\s*않|부르지\s*않|안\s*(?:하|해|부르|말)|(?:is\s+|are\s+)?(?:not|forbidden|prohibited)\b)',local_tail,re.I)
                             or re.search(r'\b(?:no|not|never|without)\s*$',head,re.I))
                    if neg:blocked.add(kind)
                    elif not global_only:positive.add(kind)
    observe(text);observe(global_text,True)
    if not positive and inherit_performance and 'speech' not in blocked:
        unquoted = re.sub(r'“[^”]*”|"[^"\n]*"', '', global_text or '')
        explicit_song = re.search(r'노래\s*(?:를\s*부(?:르|른|릅)|한다|하며|하고)|\b(?:sings|is singing|will sing)\b',
                                  unquoted, re.I)
        if explicit_song and vocal_kind(unquoted)[0] == 'singing' and 'singing' not in blocked:
            positive.add('singing')
    if positive & blocked:return 'unresolved',[{'kind':'vocal_mode_conflict','modes':sorted(positive & blocked)}]
    if len(positive)>1:return 'unresolved',[{'kind':'vocal_mode_sequence_unresolved','modes':sorted(positive)}]
    return (next(iter(positive)) if positive else 'none' if 'speech' in blocked else 'vocal'),[]


def generated_audio_rule(mode, prompt=''):
    """Generation capability is not permission to invent accompaniment."""
    if mode=='bgm':
        from .bgm import VOICE_ONLY
        return VOICE_ONLY
    if not mode:return ''
    return ('Audio: generate only the requested voices, music, ambience and effects; '
            'honor explicit silence and prohibitions. Generated audio does not imply background music. '
            'Keep the requested voices intelligible.')


VOICE_PROFILE_RULES = (
    "VOICE PROFILE: Explicit user language instructions override stored profiles and defaults only for the specified "
    "speakers or performances; the prompt's writing language is not an audio-language instruction. "
    "Otherwise cartoon, anime and stylized characters use Korean; humans explicitly described as East Asian use Korean, "
    "those explicitly described as foreign or non-East-Asian use English, and unspecified characters use Korean. "
    "Never infer nationality from visual appearance. Unidentified vocals default to Korean. "
    "Describe stable vocal identity only: distinct timbre, resonance, texture and baseline vocal range. "
    "Use supplied explicit voice_age and explicit speaker-age instructions for age-appropriate vocal maturity and texture; "
    "do not infer age from appearance or equate age with fixed pitch. Latest explicit speaker-age instructions override "
    "asset defaults. Do not invent an age when evidence is absent or conflicting. "
    "Momentary emotions, line-specific delivery and pace belong to the performance, not the persistent profile. "
    "Silence uses voice_language=none; singing, rapping, chanting and humming need active voices even without dialogue. "
    "Return only the requested profile fields for the listed character IDs; do not redesign the performance."
)
