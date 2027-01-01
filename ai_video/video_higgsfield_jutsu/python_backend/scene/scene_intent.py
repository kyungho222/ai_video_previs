"""Source-backed authoring defaults and bounded execution coverage, without AI calls."""
from copy import deepcopy
import math
import re


def source_quote_match(quote, request):
    """Accept line-ending/escaped-newline variants, never changed words."""
    if not isinstance(quote, str) or not quote.strip() or not isinstance(request, str):
        return None
    if quote in request:
        return 'exact'
    normalized = quote.replace('\\r\\n', '\n').replace('\\n', '\n').replace('\r\n', '\n').replace('\r', '\n')
    source = request.replace('\r\n', '\n').replace('\r', '\n')
    return 'newline_normalized' if normalized in source else None


def request_sources(request, history):
    """Keep historical evidence in order and the latest request exactly once."""
    latest = str(request or '').strip()
    sources = []
    seen = set()
    for item in history:
        if not isinstance(item, dict) or item.get('role') != 'user' or not isinstance(item.get('content'), str):
            continue
        text = item['content'].strip()
        if text and text != latest and text not in seen:
            sources.append(text)
            seen.add(text)
    if latest:
        sources.append(latest)
    return '\n'.join(sources)


def source_scene_sections(request):
    """Unambiguous numbered source blocks; never match an unrelated historical block."""
    text = str(request or '')
    unquoted = re.sub(r'"[^"\\]*(?:\\.[^"\\]*)*"|“[^”]*”',
                      lambda m: re.sub(r'[^\r\n]', ' ', m[0]), text)
    headings = list(re.finditer(r'(?im)^[ \t]*(?:#{1,6}[ \t]*)?(?:장면|씬|scene|shot)[ \t]*(\d+)[^\r\n]*', unquoted))
    from ..scenario.contract import COMMON_HEADINGS, GUIDE_HEADING, SCENE_TIME_LINE
    shared_headings = (*COMMON_HEADINGS, r'공통\s*설정', r'common\s+settings')
    footer = re.compile(r'(?im)^##[ \t]+(?:' + '|'.join(shared_headings) + r')[ \t]*\r?$')
    headings = [m for m in headings if not GUIDE_HEADING.fullmatch(re.sub(r'^\s*#+\s*', '', m[0]).strip())]
    if not headings:
        return []
    guide = re.search(r'(?m)^##[ \t]+(?:씬|장면)\s*\d+[.：:]?[ \t]+공통 연출 가이드[ \t]*\r?$', unquoted)
    end = guide.start() if guide and guide.start() > headings[-1].start() else len(text)
    tail = footer.search(unquoted, headings[-1].end(), end)
    if tail:
        end = tail.start()
        divider = re.search(r'(?m)^---[ \t]*\s*\Z', unquoted[headings[-1].end():end])
        if divider:
            end = headings[-1].end() + divider.start()
    numbers = [int(match[1]) for match in headings]
    if any(left >= right for left, right in zip(numbers, numbers[1:])):
        return []
    sections = []
    for index, heading in enumerate(headings):
        stop = headings[index + 1].start() if index + 1 < len(headings) else end
        body_start = heading.end()
        times = list(SCENE_TIME_LINE.finditer(unquoted[body_start:stop]))
        interval = _source_time_range(times[0][1]) if len(times) == 1 else None
        evidence = text[body_start + times[0].start():body_start + times[0].end()] if interval else heading[0]
        sections.append({'heading': text[heading.start():heading.end()].strip(),
                         'text': text[heading.start():stop],
                         'range': interval or _source_time_range(heading[0]),
                         'timingEvidence': evidence.strip()})
    return sections


def authored_entrance_cards(scene_texts, subjects, *, latest=''):
    """Return source card indices only for uniquely identifiable later entrances."""
    from ..assets.asset_object_bindings import character_role_terms
    from .scene_relations import object_reference_candidates
    from ..scenario.sections import mask_dialogue

    people = [subject for subject in subjects if subject.get('kind') == 'human']
    roles = {person['id']: character_role_terms(person['id'] + ' ' + (person.get('label') or ''))
             for person in people}
    entrance = re.compile(
        r'(?<![\w-])(?P<label>[\w-]+(?:[ \t]+\d+)?)(?:은|는|이|가)\s*'
        r'(?:(?:[가-힣]{1,9}(?:게|히|스레)|곧|막|이윽고)\s+){0,2}'
        r'(?:등장(?:한|하|해)|들어(?:와|오|온)|합류(?:한|하|해)|'
        r'다가(?:와|오|온)[^\r\n,.!?]{0,35}(?:나란히|합류|옆에))'
        r'|(?<![\w-])(?P<english>[\w-]+(?:[ \t]+\d+)?)\s+(?:enters|joins|walks in)\b',
        re.I)

    def resolve(label):
        exact = object_reference_candidates(people, label, kind='human')
        if exact:
            return exact
        terms = character_role_terms(label)
        return {ident for ident, value in roles.items() if terms and terms <= value}

    seen, result = set(), {}
    pieces = [mask_dialogue(re.sub(r'(?m)^#{1,6}[^\n]*', '', text)) for text in scene_texts]
    for index, text in enumerate(pieces):
        for match in entrance.finditer(text):
            clause = text[match.start():].split('\n', 1)[0].split('.', 1)[0]
            if re.search(r'않|말고|척|경우|\b(?:not|if)\b', clause, re.I):
                continue
            candidates = resolve(match['label'] or match['english'])
            if index and len(candidates) == 1:
                ident = next(iter(candidates))
                if ident not in seen:
                    result.setdefault(ident, index)
        for token in re.finditer(r'[\w-]+(?:[ \t]+\d+)?', text):
            word = token[0]
            stripped = re.sub(r'(?:에게|한테|은|는|이|가|을|를|의|와|과|도|만)$', '', word)
            seen.update(resolve(word) | (resolve(stripped) if stripped != word else set()))
        if (len(people) == 2 and re.search(r'두\s*(?:사람|인물)|남녀|\bboth\b', text, re.I)) or re.search(
                r'모든\s*(?:인물|사람|캐릭터)|\ball (?:actors|characters)\b', text, re.I):
            seen.update(roles)
    if re.search(r'처음|시작|첫\s*(?:씬|장면|프레임)|\b(?:start|opening|first scene)\b', latest, re.I):
        for word in re.findall(r'[\w-]+', mask_dialogue(latest)):
            for ident in resolve(word) | resolve(re.sub(r'(?:은|는|이|가|도|만)$', '', word)):
                result.pop(ident, None)
    return result


def _source_time_range(text):
    matches = list(re.finditer(r'(\d+(?:\.\d+)?)\s*(?:초|seconds?\b|secs?\b|s\b)?\s*(?:[~～–—-]|\bto\b)\s*'
                              r'(\d+(?:\.\d+)?)\s*(?:초|seconds?\b|secs?\b|s\b)', str(text or ''), re.I))
    if len(matches) != 1:return None
    a,b = map(float, matches[0].groups())
    return [a,b] if 0<=a<b else None


def source_timing_windows(sections, duration=None):
    """Preserve a complete contiguous source timeline at the selected length."""
    ranges = [section.get('range') for section in sections]
    if (not ranges or not all(ranges) or ranges[0][0] != 0
            or any(abs(a[1] - b[0]) > 1e-6 for a, b in zip(ranges, ranges[1:]))):
        return []
    scale = duration / ranges[-1][1] if type(duration) in (int, float) and math.isfinite(duration) and duration > 0 else 1
    return [{'sourceInterval': interval, 'interval': [time * scale for time in interval]} for interval in ranges]


def _rows(value):
    return value if isinstance(value, list) else []


def resolve_scene_membership(direction, request, *, evidence=None):
    """Recover card annotations from scene-local evidence, never shared policy."""
    result=deepcopy(direction);sections=source_scene_sections(request);votes={};changes=[]
    dialogue_cues = None
    for requirement in _rows(result.get('requirements')):
        if not isinstance(requirement,dict):continue
        indices=_rows(requirement.get('beats'))
        # A condition assigned to several beats is shared scope, not proof that
        # every one of those beats belongs to the scene containing its wording.
        if len(indices)!=1:continue
        matches=[i for i,s in enumerate(sections) if source_quote_match(requirement.get('sourceQuote'),s['text'])]
        if len(matches)!=1:continue
        priority=2 if requirement.get('kind') in ('action','dialogue') else 1 if requirement.get('kind')=='camera' else 0
        if not priority:continue
        index=indices[0]
        beats = _rows(result.get('beats'))
        value = requirement.get('value')
        if requirement.get('kind') == 'action' and isinstance(value, str):
            required = set(requirement.get('subjects') or ())
            candidates = []
            for slot, beat in enumerate(beats):
                if beat.get('card') != matches[0]:
                    continue
                performers = {action.get('subject') for action in _rows(beat.get('actions'))
                              if isinstance(action, dict) and action.get('action') == value}
                if performers and required <= performers:
                    candidates.append(slot)
            if len(candidates) == 1 and candidates[0] != index:
                changes.append({'reason': 'source_action_requirement_beat', 'before': index,
                                'after': candidates[0], 'requirement': requirement.get('id')})
                index = candidates[0]
                requirement['beats'] = [index]
            elif (type(index) is int and 0 <= index < len(beats)
                  and beats[index].get('card') != matches[0]
                  and any(a.get('eventIds') for a in _rows(beats[index].get('actions')) if isinstance(a, dict))):
                # The linked beat already implements source-bound actions in its own card.
                continue
        if requirement.get('kind') == 'dialogue' and type(index) is int and 0 <= index < len(beats):
            speakers = {row.get('subject') for row in _rows(beats[index].get('actions'))
                        if isinstance(row, dict) and row.get('action') == 'speak'}
            required = set(requirement.get('subjects') or ())
            if not required or not speakers or not speakers <= required:
                # A quote can locate its own card but cannot move another actor's turn.
                changes.append({'beat': index, 'reason': 'dialogue_requirement_speaker_mismatch',
                                'requirement': requirement.get('id')})
                continue
            if dialogue_cues is None:
                from ..audio.audio_policy import vocal_overlap_contract

                cast = [{'character_id': row['id'], 'label': row.get('label'),
                         'source_object_ids': [row['id']]}
                        for row in _rows(result.get('subjects'))
                        if row.get('kind') == 'human' and row.get('id')]
                duration = max((row['range'][1] for row in sections if row.get('range')), default=15)
                dialogue_cues = vocal_overlap_contract(cast, request, {}, duration, previs_script=True)['cues']
            quote = requirement.get('value') or requirement.get('sourceQuote')
            matches_cue = [cue for cue in dialogue_cues if cue.get('sourceScene') == matches[0]
                           and cue.get('text') == quote and set(cue['speaker_ids']) == required]
            if len(matches_cue) != 1:
                changes.append({'beat': index, 'reason': 'dialogue_requirement_occurrence_unverified',
                                'requirement': requirement.get('id')})
                continue
        if priority == 1 and type(index) is int and 0 <= index < len(beats):
            framing = requirement.get('value')
            if framing in ('wide', 'full', 'medium', 'close'):
                source_card = matches[0]
                focus = set(requirement.get('subjects') or [])
                candidates = [i for i, beat in enumerate(beats) if beat.get('card') == source_card
                              and (beat.get('camera') or {}).get('framing') == framing
                              and (not focus or focus == set((beat.get('camera') or {}).get('focus') or []))]
                if len(candidates) == 1 and index != candidates[0]:
                    changes.append({'reason': 'source_camera_requirement_beat', 'before': index,
                                    'after': candidates[0], 'sourceQuote': requirement['sourceQuote']})
                    index = candidates[0]
                    requirement['beats'] = [index]
                elif beats[index].get('card') != source_card:
                    # A card number alone does not select a shot in another card.
                    continue
        if type(index) is int:votes.setdefault(index,{}).setdefault(priority,set()).add(matches[0])
    for index, beat in enumerate(_rows(result.get('beats'))):
        intent = beat.get('intent') if isinstance(beat, dict) else None
        if isinstance(intent, str) and len(intent.strip()) >= 8:
            matches = [i for i, section in enumerate(sections) if source_quote_match(intent, section['text'])]
            if len(matches) == 1:
                votes.setdefault(index, {}).setdefault(2, set()).add(matches[0])
    for index,levels in votes.items():
        candidates=levels[max(levels)]
        if evidence is not None:evidence[index]=set(candidates)
        if len(candidates)!=1 or not 0<=index<len(result.get('beats',[])):continue
        card=next(iter(candidates));beat=result['beats'][index]
        if beat.get('card')!=card:
            changes.append({'beat':index,'reason':'source_section_membership','before':beat.get('card'),'after':card})
            beat['card']=card
    return result,changes


def _camera_orbit_quote(request):
    # Require camera context in the same sentence; circular actor motion is not
    # evidence for a camera orbit. Preserve the model's path, not guessed angles.
    for sentence in re.split(r'[.!?\n]', str(request or '')):
        if (re.search(r'카메라|camera', sentence, re.I)
                and re.search(r'원형|공전|주위를?\s*(?:돌|회전)|orbit|circular', sentence, re.I)
                and not re.search(r'금지|하지\s*(?:않|말)|no\s+orbit|do\s+not', sentence, re.I)):
            return sentence.strip()
    return None


def _faces_camera(text):
    if re.search(r'(?:do\s+not|don.t|never)\s+(?:face|look)|(?:바라보|응시)지\s*(?:않|말)', str(text or ''), re.I):
        return False
    return bool(re.search(r'(?:카메라|렌즈)(?:를|을)?\s*(?:정면으로\s*)?(?:바라|응시|향해\s*(?:나란히\s*)?(?:몸을\s*)?(?:돌|서|선))|'
                          r'fac(?:e|es|ing)\s+(?:the\s+)?camera|look\w*\s+(?:at|toward)\s+(?:the\s+)?camera',
                          str(text or ''), re.I))


_LENS_GAZE = re.compile(
    r'(?:카메라|렌즈)(?:를|을)?\s*(?:(?:정면으로|직접|똑바로|곧장|가만히|계속)\s*)*'
    r'(?:바라(?:보|본|볼|봤|봐)|응시|쳐다(?:보|본|볼|봤|봐)|(?:향해\s*)?시선을\s*(?:맞추|고정))'
    r'|\b(?:look\w*|gaz\w*|star\w*)\s+(?:directly\s+)?(?:at|into|towards?)\s+(?:the\s+)?(?:camera|lens)\b',
    re.I,
)
_LENS_NEGATION = re.compile(
    r'(?:바라보|응시(?:하)?|쳐다보)지\s*(?:않|말)|(?:응시|시선)[^.!?\n]{0,8}금지'
    r"|\b(?:never|do\s+not|does\s+not|don't|doesn't|avoid\w*)\s+(?:look\w*|gaz\w*|star\w*)",
    re.I,
)


def restore_camera_gaze_relations(direction, source):
    """Recover literal lens cues represented as invalid physical relationships."""
    relations = direction.get('relations')
    if not isinstance(relations, list):
        return []
    from .scene_contract import action_channel
    from .scene_relations import object_reference_candidates

    subjects = [row for row in _rows(direction.get('subjects')) if isinstance(row, dict)]
    humans = {row['id']: row for row in subjects
              if row.get('kind') in ('human', 'person') and isinstance(row.get('id'), str)}
    beats = [(index, beat) for index, beat in enumerate(_rows(direction.get('beats')))
             if isinstance(beat, dict) and isinstance(beat.get('actions'), list)]
    # Dialogue can mention the camera without instructing the actor to look at it.
    visual_source = re.sub(r'"[^"\n]*"|“[^”]*”', lambda match: ' ' * len(match[0]), str(source or ''))
    sections = source_scene_sections(visual_source)

    kept, changes = [], []
    for index, relation in enumerate(relations):
        if (not isinstance(relation, dict) or not isinstance(relation.get('target'), str)
                or relation['target'].strip().casefold() != 'camera'
                or relation.get('kind') not in ('unsupported', 'gaze', 'gaze_at', 'looks_at', 'look_at', 'facing')):
            kept.append(relation)
            continue
        quote = relation.get('evidence')
        if not source_quote_match(quote, visual_source) or not _LENS_GAZE.search(quote):
            kept.append(relation)
            continue
        # Check the full clause so a truncated quote cannot drop a negation.
        clauses = [clause for clause in re.split(r'(?<=[.!?。])\s+|\n', visual_source) if quote in clause]
        if not clauses or any(_LENS_NEGATION.search(clause) for clause in clauses):
            kept.append(relation)
            continue
        actor = relation.get('subject')
        if not isinstance(actor, str):
            kept.append(relation)
            continue
        if actor not in humans:
            matches = object_reference_candidates(subjects, actor, kind='human')
            actor = next(iter(matches)) if len(matches) == 1 else None
        cards = [card for card, section in enumerate(sections) if source_quote_match(quote, section['text'])]
        scoped = [(number, beat) for number, beat in beats if not sections
                  or len(cards) == 1 and beat.get('card') == cards[0]]
        if actor not in humans or not scoped:
            kept.append(relation)
            continue
        exact = [(number, beat) for number, beat in scoped if source_quote_match(quote, beat.get('intent'))]
        lens_beats = [(number, beat) for number, beat in scoped if _LENS_GAZE.search(str(beat.get('intent') or ''))]
        found = exact or lens_beats or scoped
        if len(found) > 1 and relation.get('scope') != 'initial':
            kept.append(relation)
            continue
        beat_index, beat = found[0]
        actions = beat['actions']
        actor_actions = [row for row in actions if isinstance(row, dict) and row.get('subject') == actor]
        gaze = [row for row in actor_actions if action_channel(row.get('action'), row.get('bodyPart')) == 'gaze']
        if gaze and not any(row.get('target') == 'camera' and row.get('bodyPart') == 'head'
                            and row.get('action') != 'avert_gaze' for row in gaze):
            # A competing authored gaze requires a timed source distinction before it can move.
            kept.append(relation)
            continue
        change = {'path': f'relations[{index}]', 'beat': beat_index, 'subject': actor,
                  'target': 'camera', 'sourceQuote': quote}
        if not gaze:
            anchor = next((row for row in actor_actions if 'position' in row and 'yaw' in row), humans[actor])
            actions.append({'subject': actor, 'action': 'turn', 'bodyPart': 'head', 'target': 'camera',
                            'tracking': 'continuous', 'role': 'performer',
                            'position': deepcopy(anchor.get('position')), 'yaw': anchor.get('yaw')})
            change.update(reason='source_camera_gaze_restored', targetPath=f'beats[{beat_index}].actions[{len(actions)-1}]')
        else:
            change['reason'] = 'duplicate_camera_gaze_relation_removed'
        changes.append(change)
    if changes:
        direction['relations'] = kept
    return changes


def _source_transition(text):
    text=str(text or '')
    no_cut=bool(re.search(r'컷\s*없이|without\s+(?:a\s+)?cut|no\s+cut',text,re.I))
    if not no_cut and re.search(r'컷|\bcut\b|교차\s*편집',text,re.I):return 'cut'
    if (no_cut or re.search(r'끊김\s*없이|\b(?:continuous|seamless)\b',text,re.I)
            or re.search(r'자연스럽|\bsmooth\b',text,re.I) and re.search(r'전환|연결|transition',text,re.I)):
        return 'continuous'
    return None


def source_camera_transition(request,card, *, subjects=()):
    """A source scene heading is not permission to invent an editorial cut."""
    from ..scenario.contract import scene_directive
    sections=source_scene_sections(request)
    if not str(request or '').strip():return None
    if sections and (type(card) is not int or not 0<=card<len(sections)):return None
    prefix=str(request)[:str(request).find(sections[0]['text'])] if sections else ''
    local=sections[card]['text'] if sections else str(request)
    def camera_lines(scope):
        return '\n'.join(line for line in scope.splitlines()
            if (scene_directive(line) or (None,))[0]=='camera' or
            (not re.search(r'[:：]\s*["“]',line) and re.search(
                r'컷\s*(?:전환|편집|없이)|교차\s*편집|연속\s*촬영|\b(?:camera|shot|continuous|seamless)\b|'
                r'\b(?:no|without|use)\b[^.\n]*\bcut\b|\bcut\s+(?:at|to|between)\b',line,re.I)))
    local_camera = _camera_source_lines(local)
    if len(local_camera) == 1:
        # A cut inside a camera instruction starts the next phase, not the
        # preceding card's opening shot.
        first_phase = _CAMERA_PHASE_BOUNDARY.split(local_camera[0], maxsplit=1)[0]
        local_transition = _source_transition(first_phase)
    else:
        local_transition = _source_transition(camera_lines(local))
    from ..scenario.contract import scenario_sections
    shared_camera = '\n'.join(body for heading, body in scenario_sections(str(request)) if heading == '공통 카메라')
    explicit = local_transition or _source_transition(shared_camera) or _source_transition(camera_lines(prefix))
    if explicit:
        return explicit
    if subjects and sections and card > 0 and len(local_camera) == 1:
        previous = sections[card-1]['text']
        previous_camera = _camera_source_lines(previous)
        if len(previous_camera) == 1 and all(
                _source_camera_framing(line) and _source_camera_movement(line) in (None, 'locked')
                for line in (previous_camera[0], local_camera[0])):
            old = _source_camera_focus(previous_camera[0], previous, subjects)
            new = _source_camera_focus(local_camera[0], local, subjects)
            if len(old) == len(new) == 1 and old != new:
                return 'cut'
    return 'continuous'



_CAMERA_FRAMINGS = (
    (r'클로즈업|클로즈\s*샷|close[- ]?up', 'close'),
    (r'미디엄|미들\s*샷|medium|바스트\s*샷', 'medium'),
    (r'와이드|롱\s*샷|wide|long\s+shot', 'wide'),
    (r'풀\s*샷|전신|full\s*shot', 'full'),
)
_CAMERA_PHASE_BOUNDARY = re.compile(
    r'\s*(?:→|->|[,，]?\s*(?:그다음|그\s*후|이어서|이후|다음에|then\b))\s*'
    r'|(?:에서|으로|로)\s*시작(?:하여|해서|한\s*뒤|해|하고)\s*'
    r'|(?<=클로즈업)(?:한|하는)\s*뒤\s*'
    r'|(?<=클로즈업)하고\s*(?=[^.!?]+(?:전환|컷))'
    r'|(?<=[샷업])(?:에서|부터)\s*'
    r'|(?<=클로즈업)하(?:며|고)\s*(?=(?:서서히\s*)?(?:뒤로\s*물러|멀어|줌\s*아웃))'
    r'|(?:잡고|담고|비추고|촬영하고|잡은\s*뒤|담은\s*뒤|비춘\s*뒤|촬영한\s*뒤)[,，]\s*', re.I)
_CAMERA_ALTERNATION = re.compile(r'교차(?:\s*편집|한다|하며)?|\balternat(?:e|es|ing)\b', re.I)
_CAMERA_ALTERNATE_PAIR = re.compile(r'(?<=[샷업])(?:과|와)\s*|\s+and\s+', re.I)
_CAMERA_VIEW = re.compile(r'정면|옆모습|측면|후면|뒷모습|front\s+view|side\s+view|rear\s+view|profile', re.I)
_CAMERA_GROUP = re.compile(r'전체|(?:두|세|네|다섯|여섯|\d+)\s*(?:사람|명)|투\s*샷|그룹|모두|\bboth\b|\bgroup\b|two[- ]shot', re.I)
_TWO_SHOT = re.compile(r'투\s*샷|\btwo[- ]shot\b', re.I)


def _camera_source_lines(section):
    from ..scenario.contract import scene_directive
    lines = []
    headed = False
    direction_block = False
    for line in section.splitlines():
        if re.match(r'^\s*#{1,6}\s+카메라\s*$', line):
            headed = True
            continue
        if line.lstrip().startswith('#'):
            headed = False
        clean = re.sub(r'^\s*[-*]\s+', '', line).strip()
        scene_direction = re.fullmatch(r'(?:씬|장면)\s*연출\s*[:：]\s*(.*)', clean)
        if scene_direction:
            direction_block = True
            clean = scene_direction[1]
            if not clean:
                continue
        elif not clean or clean.startswith('#'):
            direction_block = False
        directive = scene_directive(clean)
        if directive and directive[0] == 'camera' and directive[1]:
            lines.append(directive[1])
        elif direction_block and not directive and (_source_camera_framing(clean)
                or _source_camera_movement(clean) or _CAMERA_ALTERNATION.search(clean)
                or re.search(r'카메라|\bcamera\b', clean, re.I)):
            lines.append(clean)
        elif headed and clean:
            if directive:
                headed = False
            else:
                lines.append(clean)
    return lines


def _source_camera_framing(text, *, inferred_two_shot=False):
    values = {value for pattern, value in _CAMERA_FRAMINGS if re.search(pattern, text, re.I)}
    if not values and inferred_two_shot and _TWO_SHOT.search(text):
        return 'medium'
    if not values and inferred_two_shot:
        movement = _source_camera_movement(text)
        if re.search(r'얼굴|\bfaces?\b', text, re.I) and movement in (None, 'push'):
            return 'close'
        if movement == 'pull' and re.search(r'상반신|\bupper body\b', text, re.I):
            return 'medium'
        if movement == 'pull' and re.search(r'(?:무대|공간|장소)\s*전체|\b(?:entire|whole)\s+(?:stage|space)\b', text, re.I):
            return 'wide'
    return next(iter(values)) if len(values) == 1 else None


def _source_camera_focus(phase, section, subjects):
    from .scene_execution_links import _mentions_entity
    # Keep intentional exclusions separate from the remaining named targets.
    matched = [s for s in subjects
               if _mentions_entity(phase, {**s, 'label': s['label'].split('/')[0].strip()})]
    excluded = {s['id'] for s in matched
                if re.search(re.escape(s['label']) + r'(?:을|를|은|는)?\s*(?:제외|빼고|말고)', phase)}
    targets = [s['id'] for s in matched if s['id'] not in excluded]
    from ..assets.asset_object_bindings import character_role_terms

    for role in sorted(character_role_terms(phase) & {'male', 'female'}):
        candidates = [s['id'] for s in subjects if s['kind'] == 'human'
                      and role in character_role_terms(s['id'] + ' ' + s['label'])]
        if len(candidates) > 1:
            authored = [s['id'] for s in subjects if s['id'] in candidates
                        and role in character_role_terms(s['label'].split('/')[0])]
            registered_role = [s['id'] for s in subjects if s['id'] in candidates
                               and role in character_role_terms(s['id'])]
            if len(authored) == 1:
                candidates = authored
            elif not authored and len(registered_role) == 1:
                candidates = registered_role
        if len(candidates) == 1 and candidates[0] not in excluded and candidates[0] not in targets:
            targets.append(candidates[0])
    if _CAMERA_GROUP.search(phase) and not re.search(r'중에서|단독|한\s*사람|\bonly\b', phase, re.I):
        group = [s for s in subjects if s['kind'] == 'human' and s['id'] not in excluded]
        local = [s for s in group if _mentions_entity(section, s)]
        candidates = local or group
        count = re.search(r'(두|세|네|다섯|여섯|\d+)\s*(?:사람|명)', phase)
        number = {'두':2, '세':3, '네':4, '다섯':5, '여섯':6}.get(count[1], 0) if count else 0
        if count and count[1].isdigit():
            number = int(count[1])
        if not number and (_TWO_SHOT.search(phase) or re.search(r'\bboth\b', phase, re.I)):
            number = 2
        if len(candidates) >= 2 and (not number or number == len(candidates)):
            return list(dict.fromkeys([s['id'] for s in candidates] + targets))
    return targets


def source_pan_reframe(section, subjects):
    from ..assets.asset_object_bindings import character_role_terms
    from ..scenario.sections import mask_dialogue

    def endpoint(phrase):
        candidates = _source_camera_focus(phrase, section, subjects)
        if not candidates:
            role = character_role_terms(phrase) & {'male', 'female'}
            if len(role) == 1:
                candidates = [subject['id'] for subject in subjects if subject['kind'] == 'human'
                              and role <= character_role_terms(subject['id'] + ' ' + subject['label'])]
        return candidates[0] if len(candidates) == 1 else None

    for clause in re.split(r'[.!?。\n]', mask_dialogue(section)):
        if (_source_transition(clause) == 'cut'
                or re.search(r'고정|하지\s*(?:않|말)|움직이지|\b(?:locked|never|not)\b', clause, re.I)):
            continue
        match = (re.search(r'카메라(?:가|는)?\s*[:：]?\s*(.+?)(?:에서|부터)\s*'
                           r'(.+?)(?:으로|로|까지)\s*(?:\S+\s+){0,4}(?:이동|팬|패닝|옮겨|전환)', clause)
                 or re.search(r'\bcamera\s+(?:pans?|moves?|shifts?)\s+from\s+(.+?)\s+to\s+(.+)', clause, re.I))
        if match:
            first, last = map(endpoint, match.groups())
            if first and last and first != last:
                return first, last, clause.strip()
    return None


def _source_camera_movement(text):
    if re.search(r'하지\s*(?:말|않)|금지|do\s+not|never', text, re.I) and not re.search(r'고정|움직이지\s*않|\blocked\b|\bstatic\b', text, re.I):
        return None
    for value, pattern in (
        ('orbit', r'오빗|공전|\borbit\b|주위를?\s*돈'),
        ('pan', r'\bpan\b|패닝|팬\s*(?:\(|하|한|해|했|할|을|으)'),
        ('zoom_in', r'줌\s*인|\bzoom(?:s|ing)?[- ]+in\b'),
        ('zoom_out', r'줌\s*아웃|\bzoom(?:s|ing)?[- ]+out\b'),
        ('locked', r'고정|움직이지\s*않|\blocked\b|\bstatic\b'),
        ('pull', r'멀어|뒤로\s*(?:이동|물러)|돌리\s*아웃|pull[- ]?back|dolly[- ]?out'),
        ('push', r'접근|다가|돌리\s*인|push[- ]?in|dolly[- ]?in'),
        ('track', r'추적|트래킹|따라(?:가|간|갈|갔|오|온)|따라\s*이동|tracking'),
        ('handheld', r'핸드\s*헬드|\bhand[ -]?held\b|(?:카메라|camera)[^.!?\n]{0,32}(?:흔들|shak\w*)'),
    ):
        if re.search(pattern, text, re.I):
            return value
    return None


def _apply_source_camera(result, request, changes, *, sections=None):
    """Compile explicit source camera phases without splitting performance tracks."""
    from .shot_policy import source_shot_constraints

    if sections is None:
        sections = source_scene_sections(request)
    beats = _rows(result.get('beats'))
    if not sections and len(beats) == 1:
        sections = [{'text': str(request or '')}]
    subjects = [row for row in _rows(result.get('subjects')) if isinstance(row, dict)
                and row.get('id') and row.get('label')]
    by_card = {}
    for index, beat in enumerate(beats):
        if not isinstance(beat, dict) or not isinstance(beat.get('camera'), dict):
            continue
        card = beat.get('card')
        if type(card) is not int or not 0 <= card < len(sections):
            card = index if len(sections) == len(beats) else None
        if card is not None:
            by_card.setdefault(card, []).append(index)
    for card, indices in by_card.items():
        section = sections[card]['text']
        lines = _camera_source_lines(section)
        constraints = source_shot_constraints({'story': section, 'cast': subjects}).get(0, {})
        observers = list(dict.fromkeys(action['subject'] for index in indices
                         for action in beats[index].get('actions', ())
                         if action.get('role') == 'observer' and action.get('action') == 'turn'
                         and action.get('target') and action.get('subject')))
        alternation = constraints.get('alternatingFocus')
        if alternation and len(lines) <= 1:
            targets, line = alternation
            existing = [beats[i]['camera'].get('focus') for i in indices]
            first = next(((position, focus[0]) for position, focus in enumerate(existing)
                          if focus and len(focus) == 1 and focus[0] in targets), (0, targets[0]))
            offset = (targets.index(first[1]) - first[0]) % len(targets)
            framing = _source_camera_framing(line) or 'close'
            movement = _source_camera_movement(line) or 'locked'
            setups = []
            for position in range(max(len(indices), len(targets))):
                camera = deepcopy(beats[indices[min(position, len(indices) - 1)]]['camera'])
                camera.update(focus=[targets[(position + offset) % len(targets)]], framing=framing,
                              movement=movement, directionEvidence=line,
                              transition='cut' if position else camera.get('transition', 'continuous'))
                setups.append(camera)
            if len(indices) == 1:
                beats[indices[0]].update(camera=setups[0], cameraShots=[
                    {'camera': setup, 'weight': 1} for setup in setups])
            else:
                for index, setup in zip(indices, setups):
                    beats[index]['camera'] = setup
            if observers:
                beat = beats[indices[0]]
                opening = {**setups[0], 'focus': list(dict.fromkeys([*targets, *observers])),
                           'framing': 'medium', 'movement': 'locked', 'scope': 'all'}
                shots = beat.get('cameraShots') or [{'camera': setups[0], 'weight': 1}]
                first_close = {**shots[0], 'camera': {**shots[0]['camera'], 'transition': 'cut'}}
                beat.update(camera=opening, cameraShots=[
                    {'camera': opening, 'weight': .25}, first_close, *shots[1:]])
            changes.append({'card': card, 'reason': 'source_camera_alternating_focus', 'sourceQuote': line})
            continue
        framing = constraints.get('framing', (None,))[0] or _source_camera_framing(section)
        if observers and framing in ('medium', 'wide'):
            camera = beats[indices[0]]['camera']
            focus = camera.get('focus') or ()
            if len(focus) != 1 and len(constraints.get('focus', ((),))[0]) != 1:
                camera.update(focus=list(dict.fromkeys([*focus, *observers])), scope='all')
        reaction_targets = []
        alternating = False
        if len(lines) == 1:
            line = lines[0]
            phases = [phase.strip(' ,.') for phase in _CAMERA_PHASE_BOUNDARY.split(line) if phase.strip(' ,.')]
            if len(phases) == 1 and _CAMERA_ALTERNATION.search(line):
                pair = _CAMERA_ALTERNATE_PAIR.split(line, maxsplit=1)
                if len(pair) == 2 and all(_source_camera_framing(phase, inferred_two_shot=True) for phase in pair):
                    phases = pair
                    alternating = True
            reaction = re.match(r'^([^.!?]+?)\s*(?:의\s*)?얼굴(?:에서|부터)\s*([^.!?]+?)\s*(?:의\s*)?얼굴(?:로|까지)\s*(?:이어지\w*\s*)?(?:리액션|반응)\s*샷', line)
            if reaction:
                pair = [_source_camera_focus(phrase, section, subjects) for phrase in reaction.groups()]
                if all(len(focus)==1 for focus in pair) and pair[0]!=pair[1]:
                    phases = list(reaction.groups())
                    reaction_targets = pair
            named_reframe = (len(phases) == 2
                             and _source_camera_movement(phases[1]) in ('pan', 'track')
                             and all(_source_camera_focus(phase, section, subjects) for phase in phases))
            if not reaction_targets and not named_reframe and not (2 <= len(phases) <= 4 and all(
                    _source_camera_framing(phase, inferred_two_shot=True) for phase in phases)):
                phases = [line]
        elif 2 <= len(lines) <= 4 and all(
                re.match(r'^(?:시작|초반|중간|중반|후반|마무리|종료|끝|start|end)[ \t]*[:：]', line, re.I)
                and _source_camera_framing(line) for line in lines):
            line, phases = '\n'.join(lines), lines
        else:
            continue
        if len(phases) > 1 and len(indices) not in (1, len(phases)):
            continue
        setups = []
        for phase_index, phase in enumerate(phases):
            index = indices[min(phase_index, len(indices) - 1)]
            setup = deepcopy(beats[index]['camera'])
            framing = 'close' if reaction_targets else _source_camera_framing(phase, inferred_two_shot=len(phases) > 1)
            focus = reaction_targets[phase_index] if reaction_targets else _source_camera_focus(phase, section, subjects)
            movement = _source_camera_movement(phase)
            if framing:
                setup['framing'] = framing
            if focus:
                if (phase_index and framing == 'wide' and movement in ('pull', 'zoom_out')
                        and not re.search(r'제외|빼고|말고|without|only', phase, re.I)):
                    focus = list(dict.fromkeys([*setups[-1]['focus'], *focus]))
                setup['focus'] = focus
            if re.search(r'조수석\s*(?:방향|쪽|측)|\bpassenger[- ]side\b', phase, re.I):
                names = {s['id'] for s in subjects if s['kind']=='human'}
                driver_focus = [ident for ident in focus if ident in names]
                if len(driver_focus) == 1 and _CAMERA_VIEW.search(phase):
                    setup['focus'] = driver_focus
                    if setup.get('movement') == 'pan' and movement is None:
                        setup['movement'] = 'locked'
            if len(phases) > 1:
                # Continuous framing changes already interpolate camera bounds.
                # Explicit optical phases still need their own lens animation.
                setup['movement'] = movement if movement in (
                    'orbit', 'pan', 'tilt', 'track', 'handheld', 'zoom_in', 'zoom_out'
                ) else 'locked'
                if phase_index and framing=='close' and movement=='push' and any(
                    action.get('subject') in setup.get('focus', [])
                    and action.get('action') in ('walk','run','move')
                    for action in beats[index].get('actions', [])
                ):
                    setup['movement'] = 'track'
                if movement is None and framing == 'close' and any(
                        action.get('subject') in setup.get('focus', [])
                        and action.get('action') in ('stand_up', 'sit', 'sit_up', 'kneel', 'crouch')
                        for action in beats[index].get('actions', [])):
                    # Fit the moving head, not the union of seated and upright poses.
                    setup['movement'] = 'track'
                if phase_index:
                    explicit = _source_transition(phase)
                    distinct_focus = bool(focus and setups[-1].get('focus')
                                          and set(focus).isdisjoint(setups[-1]['focus']))
                    target_switch = distinct_focus and not movement and re.search(
                        r'전환|\b(?:cut|switch)\s+to', phase, re.I)
                    setup['transition'] = explicit or ('cut' if reaction_targets or alternating or target_switch
                                                      else 'continuous')
            elif movement:
                setup['movement'] = movement
            if (len(phases) > 1 or framing or focus or movement or _CAMERA_VIEW.search(phase)):
                evidence = line if reaction_targets else phase if _CAMERA_VIEW.search(phase) or len(phases) == 1 else phases[0]
                setup['directionEvidence'] = evidence
            setups.append(setup)
        if len(phases) > 1 and len(indices) == 1:
            index = indices[0]
            beat = beats[index]
            if any(not setup.get('focus') for setup in setups):
                continue
            shots = [{'camera': setup, 'weight': 1} for setup in setups]
            if beat.get('cameraShots') != shots:
                beat['camera'] = setups[0]
                beat['cameraShots'] = shots
                changes.append({'beat':index,'reason':'source_camera_phases','sourceQuote':line,'count':len(shots)})
            continue
        for index, setup in zip(indices, setups):
            if beats[index]['camera'] != setup:
                beats[index]['camera'] = setup
                changes.append({'beat':index,'reason':'source_camera_direction','sourceQuote':line})


def restore_source_camera_phases(design, request, *, sections=None):
    """Recover explicit shot phases in partial designs, keeping authored action windows."""
    from ..scenario.sessions import deduplicate_scenario_echo
    from .scene_contract import SCENE_SCHEMA
    from .scene_direction import compile_camera_phases

    request = deduplicate_scenario_echo(request)
    if sections is None:
        sections = source_scene_sections(request)
    if not sections:
        return design, []
    grouped = {}
    for scene in design['scenes']:
        grouped.setdefault(scene.get('sourceCard'), []).append(scene)
    actions_by_card = {}
    for track in design.get('tracks', []):
        actions_by_card.setdefault(track.get('sourceCard'), []).append(track)
    draft = {'subjects': design['subjects'], 'beats': [
        {'card': card, 'camera': deepcopy(rows[0]['camera']), 'actions': actions_by_card.get(card, [])}
        for card, rows in grouped.items()
        if type(card) is int and 0 <= card < len(sections) and len(rows) == 1
    ]}
    _apply_source_camera(draft, request, [], sections=sections)
    shot_sets = {beat['card']: beat['cameraShots'] for beat in draft['beats'] if beat.get('cameraShots')}
    handheld = {beat['card']: beat['camera'] for beat in draft['beats'] if not beat.get('cameraShots')
                and beat['camera'].get('movement') == 'handheld'
                and grouped[beat['card']][0]['camera'].get('movement') != 'handheld'}
    if not shot_sets and not handheld:
        return design, []
    maximum = SCENE_SCHEMA['properties']['scenes']['maxItems']
    compiled, changes = [], []
    shot_count = len(design['scenes'])
    for scene in design['scenes']:
        card = scene.get('sourceCard')
        shots = shot_sets.get(card) or []
        if card in handheld:
            camera = {**scene['camera'], 'movement': 'handheld', 'end_azimuth': scene['camera']['azimuth']}
            if 'directionPolicy' in camera:
                camera['directionPolicy'] = {key: value for key, value in camera['directionPolicy'].items()
                                             if key not in ('panTarget', 'panSettleEarly', 'lockPosition')}
            compiled.append({**scene, 'camera': camera})
            changes.append({'reason': 'restored_source_handheld', 'sourceCard': card})
            continue
        if not shots or shot_count + len(shots) - 1 > maximum:
            compiled.append(scene)
            continue
        start, end = scene['start'], scene['end']
        total = sum(shot['weight'] for shot in shots)
        if min((end - start) * shot['weight'] / total for shot in shots) < 1 / 24 - 1e-9:
            compiled.append(scene)
            continue
        compiled.extend(compile_camera_phases(scene, shots))
        shot_count += len(shots) - 1
        changes.append({'reason': 'restored_source_camera_phases', 'sourceCard': card,
                        'interval': [start, end], 'count': len(shots)})
    return ({**design, 'scenes': compiled}, changes) if changes else (design, [])


def normalize_initial_facing_references(subjects):
    """Reuse reference normalization before registry gating and adaptation."""
    changes=[]
    from .scene_relations import object_reference_candidates
    for index,subject in enumerate(subjects):
        initial=subject.get('initialState')
        if not isinstance(initial,dict) or not isinstance(initial.get('facingTarget'),str):continue
        original=initial['facingTarget'];matches=object_reference_candidates(subjects,original)
        resolved=next(iter(matches)) if len(matches)==1 else None
        if resolved==subject.get('id'):resolved=None
        if resolved!=original:
            initial['facingTarget']=resolved
            changes.append({'path':f'subjects[{index}].initialState.facingTarget','before':original,'after':resolved,
                'reason':'unique_registered_reference' if resolved else 'initial_facing_reference_unresolved',
                'status':'resolved' if resolved else 'unverified',
                'allowedObjectIds':[s['id'] for s in subjects], 'candidates':sorted(matches)})
    return changes


def _repair_door_operator(action, source, subjects):
    from ..scenario.sections import mask_dialogue
    from ..resources.scene_props import scene_prop_key
    from .scene_relations import object_reference_candidates

    opening = {'open_door': r'(?:열(?:고|어|며|기|었|자|다)|연다)', 'close_door': r'닫(?:고|아|으며|기|았|자|는다)'}
    verb = opening.get(action.get('action'))
    door = next((row for row in subjects if row.get('id') == action.get('target')), None)
    if not verb or not door or action.get('subject') != door['id'] or door.get('kind') != 'prop':
        return None
    if scene_prop_key(door.get('label')) not in ('door', 'fridge'):
        return None
    noun = re.escape(door['label'])
    found = {}
    manner = r'(?:(?:벌컥|쾅|살짝|활짝|세게|힘껏|급히|갑자기|천천히|조심스럽게|빠르게|부드럽게)\s+)*'
    masked = mask_dialogue(source)
    for chunk in re.finditer(r'[^.!?\n,]+', masked):
        clause = chunk[0]
        if re.search(r'열지|닫지|않|말고|금지', clause):
            continue
        match = re.search(rf'(?<![\w])(?:{noun}|문)(?:을|를)\s*{manner}{verb}', clause)
        if not match:
            continue
        actors = list(re.finditer(
            r'(?<![\w])([\w-]+(?:[ \t]+[A-Z0-9]+)?)(?:은|는|이|가)\s+', clause[:match.start()]))
        if actors:
            ids = object_reference_candidates(subjects, actors[-1][1], kind='human')
            if len(ids) == 1:
                found[next(iter(ids))] = source[chunk.start():chunk.end()].strip()
    if len(found) == 1:
        ident, quote = next(iter(found.items()))
        actor = next(row for row in subjects if row['id'] == ident)
        if isinstance(actor.get('position'), list):
            return actor, quote
    return None


def _restore_requirement_quotes(direction, sections, request):
    beats = _rows(direction.get('beats'))
    changes = []
    for row in _rows(direction.get('requirements')):
        quote = row.get('sourceQuote')
        if row.get('kind') != 'camera' or not isinstance(quote, str) or source_quote_match(quote, request):
            continue
        parts = [part.strip() for part in re.split(r'\.{3}|…', quote)]
        if len(parts) < 2 or not all(parts):
            continue
        indices = row.get('beats') or []
        if not indices or any(type(i) is not int or not 0 <= i < len(beats) for i in indices):
            continue
        cards = {beats[i].get('card') for i in indices}
        if len(cards) != 1:
            continue
        card = next(iter(cards))
        if type(card) is not int or not 0 <= card < len(sections):
            continue
        section = sections[card]['text']
        if any(section.count(part) != 1 for part in parts):
            continue
        starts = [section.index(part) for part in parts]
        if any(left + len(part) > right for left, right, part in zip(starts, starts[1:], parts)):
            continue
        restored = section[starts[0]:starts[-1] + len(parts[-1])]
        if not source_quote_match(restored, request):
            continue
        row['sourceQuote'] = restored
        if row.get('value') in ('close', 'medium', 'full', 'wide'):
            row['value'] = _source_camera_framing(restored) or row['value']
        changes.append({'reason': 'source_requirement_quote_restored', 'id': row.get('id'),
                        'sourceCard': card, 'before': quote, 'after': restored})
    return changes


PREVIS_HAND_DETAIL_ACTIONS = ('hand_heart',)
_PREVIS_CONTROL_ACTIONS = ('press_button', 'zoom_phone')
_CONTROL = r'(?:버튼|스위치|다이얼|조작부|키패드|레버|buttons?|switch(?:es)?|dials?|keypads?|levers?|controls?)'
_FINE_OPERATION = re.compile(
    rf'{_CONTROL}[^.!?\n]{{0,30}}(?:누르|누른|누름|눌러|돌리|돌린|조작|당기|밀어)|'
    rf'(?:press(?:es|ing)?|push(?:es|ing)?|turn(?:s|ing)?|flip(?:s|ping)?|tap(?:s|ping)?)'
    rf'\s+(?:[\w-]+\s+){{0,5}}{_CONTROL}\b|'
    r'(?:손가락|엄지)[^.!?\n]{0,25}(?:누르|누른|누름|눌러|벌려)|'
    r'\b(?:pinch(?:es|ing)? to zoom|finger tap(?:s|ping)?)\b', re.I)
_DETAIL_FRAMING = re.compile(r'클로즈\s*업|극근접|접사|\b(?:close[\s-]*up|macro shot|insert shot)\b', re.I)
_ATTACHED_CONTROL = re.compile(
    rf'(?P<host>[가-힣A-Za-z0-9_-]+)의[ \t]+(?:[가-힣]+[ \t]+)?(?P<part>{_CONTROL})(?=[가-힣\W]|$)|'
    rf'\b(?P<english>{_CONTROL})\s+(?:on|of)\s+(?:the\s+|a\s+)?[A-Za-z][\w-]*', re.I)


def operation_closeup_requested(source):
    from ..scenario.sections import mask_dialogue

    return any(_DETAIL_FRAMING.search(clause) and _FINE_OPERATION.search(clause)
               for clause in re.split(r'[.!?;\n]+', mask_dialogue(str(source or ''))))


def attached_control_offsets(source):
    """Inventory excludes built-in controls unless their operation is filmed in detail."""
    sections = source_scene_sections(source)
    if not sections:
        sections = [{'text': source}]
    end = 0
    for section in sections:
        local = section['text']
        start = source.find(local, end)
        end = start + len(local)
        if not operation_closeup_requested(local):
            for match in _ATTACHED_CONTROL.finditer(local):
                yield start + match.start('part' if match['part'] else 'english')


def non_owning_hand_action(quote):
    text = str(quote or '')
    if re.search(r'꺼내|집어|쥐|소지|들고|든\s*채|들어\s*올|지닌|손에\s*쥐|잡(?:고|은|는다|아)|'
                 r'\b(?:holds?|held|holding|pick\w* up|take\w* hold|grip\w*|carr\w*|lift\w*|grasp\w*)\b', text, re.I):
        return None
    if re.search(r'만지|만져|만진|쓰다듬|어루만|\b(?:touch\w*|stroke\w*|brush\w* against)\b', text, re.I):
        return 'touch'
    if operation_only_measurement('retain', text) or re.search(
        r'(?:걸(?:린|려\s*있)|붙(?:은|어\s*있)|달(?:린|려\s*있))[^.!?\n]{0,80}'
        r'(?:정리|조정|고치|바로잡)|'
        r'\b(?:adjust|straighten|reposition)\w*\b[^.!?\n]{0,80}\b(?:attached|mounted|hanging)\b',
        text, re.I
    ):
        return 'manipulate'
    if re.search(r'손(?:을)?\s*뻗|팔(?:을)?\s*뻗|\breach\w*\s+(?:for|toward|out)\b', text, re.I):
        return 'reach'
    return None


def operation_only_measurement(value, quote):
    """Operating a control does not establish acquisition or ongoing possession."""
    return (value in ('acquire', 'initial_hold', 'retain') and _FINE_OPERATION.search(str(quote or ''))
            and not re.search(r'꺼내|집어|쥐|소지|들고|손에|잡은|\b(?:holds?|held|holding|pick\w* up|tak\w*|grip\w*|carr\w*)\b',
                              str(quote), re.I))


_DISPLAY_EFFECT = re.compile(
    r'전환|바뀌|바뀐|켜지|켜진|꺼지|꺼진|나타나|나타난|재생|'
    r'\b(?:changes?|switch(?:es)?|turns? (?:on|off)|appears?|lights? up|starts? playing)\b', re.I)
_DISPLAY_NOUN = re.compile(r'화면|스크린|모니터|텔레비전|전광판|\b(?:screen|display|monitor|television|tv)\b', re.I)
_DISPLAY_NEGATED = re.compile(r'않|그대로|\b(?:not|unchanged)\b', re.I)
_CONTROL_USE = re.compile(
    r'(?<![\w])(?P<prop>[가-힣A-Za-z0-9_-]+)(?:을|를)\s*(?:누른|누르|눌러|조작하)|'
    r'\b(?:press(?:es|ing)?|operate(?:s|d)?|operating)\s+(?:the\s+|a\s+)?'
    r'(?P<english>[\w-]+(?:[ \t]+[\w-]+){0,3})(?=[.,;!?]|$)', re.I)
_POSSESSION_CHANGE = re.compile(
    r'꺼내|집어|줍|주워|건네|받아|내려놓|놓여|놓인|올려져|얹혀|손에서|'
    r'\b(?:pick\w* up|take\w* out|hands? over|receives?|sets? down|rests? on|on the table)\b', re.I)


def previs_display_changes(direction, execution, source):
    """Time a visible display change from a linked beat or a unique authored display."""
    from ..resources.scene_props import scene_prop_key
    from ..scenario.sections import mask_dialogue
    from .scene_execution_links import _mentions_entity

    displays = {row['id']: row for row in execution.get('subjects', ()) if row.get('kind') == 'prop'
                and scene_prop_key(row.get('label')) in ('display', 'monitor', 'blackboard', 'tv', 'phone', 'laptop')}
    if not displays:
        return []
    shots = {}
    cards = {}
    for shot in execution.get('scenes', ()):
        if type(shot.get('sourceBeat')) is int:
            shots.setdefault(shot['sourceBeat'], shot)
        cards.setdefault(shot.get('sourceCard', 0), shot)
    linked = set()
    changes = set()
    beat_transitions = {}
    for index, beat in enumerate((direction or {}).get('beats', ())):
        if index not in shots:
            continue
        outcome = str((beat.get('continuity') or {}).get('outcome') or '')
        intent = str(beat.get('intent') or '')
        if (_DISPLAY_NOUN.search(intent + ' ' + outcome)
                and (_DISPLAY_EFFECT.search(intent + ' ' + outcome)
                     or re.search(r'is (?:displayed|played|shown)', outcome, re.I))
                and not _DISPLAY_NEGATED.search(intent + ' ' + outcome)):
            shot = shots[index]
            beat_transitions.setdefault(shot.get('sourceCard', 0), []).append(shot)
    for requirement in (direction or {}).get('requirements', ()):
        quote = requirement.get('sourceQuote') or ''
        if (requirement.get('kind') not in ('action', 'screen_text') or not source_quote_match(quote, source)
                or not _DISPLAY_EFFECT.search(quote) or _DISPLAY_NEGATED.search(quote)):
            continue
        # The subject ID supplies the display reference even when the quote only mentions the result.
        referenced = displays.keys() & set(requirement.get('subjects') or ())
        linked_shots = [shots[index] for index in requirement.get('beats', ()) if index in shots]
        if len(referenced) == 1 and linked_shots:
            shot = min(linked_shots, key=lambda item: item['start'])
            ident = next(iter(referenced))
            linked.add((shot.get('sourceCard', 0), ident))
            changes.add((shot['start'], ident))
    for card, section in enumerate(source_scene_sections(source)):
        if card not in cards:
            continue
        body = section['text'].partition('\n')[2]
        for clause in re.split(r'[.!?;\n]+', mask_dialogue(body)):
            if not (_DISPLAY_NOUN.search(clause) and _DISPLAY_EFFECT.search(clause)) or _DISPLAY_NEGATED.search(clause):
                continue
            # Camera cuts and shooting directions are independent of what the physical display shows.
            if re.search(r'카메라|씬 연출|클로즈업|(?:\b(?:camera|shot|close-up)\b)', clause, re.I):
                continue
            named = {ident for ident, row in displays.items() if _mentions_entity(clause, row)}
            visible = named or displays.keys()
            if len(visible) == 1:
                ident = next(iter(visible))
                if (card, ident) not in linked:
                    alternatives = beat_transitions.get(card, ())
                    # A unique designed display event takes precedence over the first shot of the card.
                    timed_shot = alternatives[0] if len(alternatives) == 1 else cards[card]
                    changes.add((timed_shot['start'], ident))
    return [{'time': time, 'subject': subject} for time, subject in sorted(changes)]


def previs_control_holds(direction, execution, source):
    """Approximate a small prop already in hand at its first use when no pickup is authored."""
    from ..resources.scene_props import scene_local_prop_parts, scene_part_bounds
    from ..scenario.sections import mask_dialogue
    from .scene_execution_links import _mentions_entity
    from .scene_relations import object_reference_candidates

    subjects = execution.get('subjects', ())
    people = [row for row in subjects if row.get('kind') == 'human']
    props = {row['id']: row for row in subjects if row.get('kind') == 'prop'
             and not re.fullmatch(_CONTROL, row.get('label', '').strip(), re.I)}
    handles = {row['prop'] for row in execution.get('initialOwnership', ())}
    blocked = {row.get('target') for row in execution.get('tracks', ())
               if row.get('ownership') in ('transfer', 'release') or row.get('pickupSupport')}
    blocked.update(row.get('subject') for row in (direction or {}).get('relations', ())
                   if row.get('kind') in ('supported_by', 'on_top_of') and row.get('scope') == 'initial')
    tracks = execution.get('tracks', ())
    changes = []
    sections = source_scene_sections(source) or [{'text': source}]
    for card, section in enumerate(sections):
        shots = [shot for shot in execution.get('scenes', ()) if shot.get('sourceCard', 0) == card]
        if not shots:
            continue
        for clause in re.split(r'[.!?;\n]+', mask_dialogue(section['text'])):
            operation = _CONTROL_USE.search(clause)
            if _DISPLAY_NEGATED.search(clause):
                continue
            candidates = (object_reference_candidates(list(props.values()), operation['prop'] or operation['english'], kind='prop')
                          if operation else set())
            if not candidates and _FINE_OPERATION.search(clause):
                attachment = _ATTACHED_CONTROL.search(clause)
                candidates = (object_reference_candidates(list(props.values()), attachment['host'], kind='prop')
                              if attachment and attachment['host'] else
                              {ident for ident, row in props.items() if _mentions_entity(clause, row)})
            if len(candidates) != 1:
                continue
            prop = candidates.pop()
            if prop in handles or prop in blocked or any(
                    _mentions_entity(line, props[prop]) and _POSSESSION_CHANGE.search(line)
                    for line in re.split(r'[.!?;\n]+', mask_dialogue(source))):
                continue
            item = props[prop]
            low, high = scene_part_bounds(scene_local_prop_parts(item))
            if max((high[i] - low[i]) * item['size'][i] for i in range(3)) > .45:
                continue
            authored = [row for row in tracks if row.get('sourceCard', 0) == card and row.get('target') == prop
                        and row.get('action') in ('hold', 'reach', *_PREVIS_CONTROL_ACTIONS)]
            actors = {row['id'] for row in people if _mentions_entity(clause, row)}
            actors = actors or {row['subject'] for row in authored} or {row['id'] for row in people}
            if len(actors) != 1:
                continue
            owner = actors.pop()
            authored = [row for row in authored if row['subject'] == owner]
            explicit = set(re.findall(r'왼손|오른손|left hand|right hand', clause, re.I))
            hands = ({'left' if hand.casefold() in ('왼손', 'left hand') else 'right' for hand in explicit}
                     or {row['hand'] for row in authored if row.get('hand') in ('left', 'right')})
            if len(hands) > 1:
                continue
            beats = {row.get('sourceBeat') for row in authored}
            timed = [shot for shot in shots if shot.get('sourceBeat') in beats] or shots
            # A linked display result in this card pins the operation when the model omitted a hand track.
            if not authored:
                display_times = {row['time'] for row in previs_display_changes(direction, execution, source)}
                timed = [shot for shot in shots if shot['start'] in display_times] or timed
            time = min(shot['start'] for shot in timed)
            changes.append({'prop': prop, 'owner': owner, 'hand': next(iter(hands), None),
                            'time': time, 'sourceQuote': clause.strip()})
            handles.add(prop)
    return sorted(changes, key=lambda row: row['time'])


def control_shot_actor_focus(direction, execution, source, holds):
    shots = {shot['start']: shot for shot in execution.get('scenes', ())}
    for hold in holds:
        shot = shots.get(hold['time'])
        if not shot or hold['owner'] in shot['camera']['focus']:
            continue
        requirements = [row for row in (direction or {}).get('requirements', ())
                        if row.get('kind') == 'camera' and shot.get('sourceBeat') in (row.get('beats') or ())
                        and source_quote_match(row.get('sourceQuote'), source) and row.get('subjects')]
        # Only an agreed source-backed camera focus can authorize this correction.
        if requirements and all(hold['owner'] in row['subjects'] for row in requirements):
            shot['camera']['focus'] = [hold['owner'], *shot['camera']['focus']]


def omit_previs_hand_details(direction, request=''):
    from .scene_contract import action_channel

    changes = []
    if not isinstance(direction, dict):
        return changes
    sections = source_scene_sections(request)
    for i, beat in enumerate(_rows(direction.get('beats'))):
        if not isinstance(beat, dict) or not isinstance(beat.get('actions'), list):
            continue
        card = beat.get('card', 0)
        local = sections[card]['text'] if type(card) is int and 0 <= card < len(sections) else (
            request if not sections else '')
        detail_closeup = operation_closeup_requested(local)
        occupied_arms = {
            action.get('subject') for action in beat['actions']
            if isinstance(action, dict) and action.get('action') not in ('gesture', *PREVIS_HAND_DETAIL_ACTIONS)
            and (action.get('action') not in _PREVIS_CONTROL_ACTIONS or detail_closeup)
            and action_channel(action.get('action'), action.get('bodyPart')) == 'gesture'
        }
        retained = []
        for n, action in enumerate(beat['actions']):
            if isinstance(action, dict) and (action.get('action') in PREVIS_HAND_DETAIL_ACTIONS
                    or action.get('action') in _PREVIS_CONTROL_ACTIONS and not detail_closeup
                    or action.get('action') == 'gesture' and action.get('subject') in occupied_arms):
                changes.append({'path': f'beats[{i}].actions[{n}]', 'before': deepcopy(action),
                                'after': None, 'reason': 'hand_detail_delegated_to_video'})
            else:
                retained.append(action)
        beat['actions'] = retained
    return changes


def _normalize_simple_toasts(beat, source, index, changes):
    actions = _rows(beat.get('actions'))
    if not any(isinstance(action, dict) and action.get('action') == 'toast' for action in actions):
        return
    simple_toast = re.search(r'건배|(?:잔|컵)(?:을|를)?\s*(?:높이\s*)?들|\btoast\b|rais\w* (?:a |the |their )?(?:glass|cup)',
                             source, re.I)
    cup_contact = re.search(r'맞대|부딪|부딫|짠\s*(?:하고|한다)|\b(?:clink\w*)\b|'
                            r'(?:glass(?:es)?|cups?)\s+(?:touch|meet)', source, re.I)
    for row, action in enumerate(actions):
        if (isinstance(action, dict) and action.get('action') == 'toast' and simple_toast and not cup_contact
                and action.get('ownership') in (None, 'keep')):
            before = deepcopy(action)
            action.update(action='raise_hand', interactionTarget=None, handPosition=None)
            changes.append({'path': f'beats[{index}].actions[{row}]', 'before': before, 'after': deepcopy(action),
                            'reason': 'simple_toast_raises_cup_hand'})


def source_floor_seat_evidence(source, subjects):
    """Recognize a source-backed lowered seat pose without promoting a wall to a seat."""
    from ..assets.asset_object_bindings import character_role_terms
    from .scene_execution_audit import source_blocking_requirements

    aliases = {'male': '남성 남자', 'female': '여성 여자'}
    named = []
    for subject in subjects:
        roles = character_role_terms(subject['id']) if subject.get('kind') == 'human' else set()
        alias = next((aliases[role] for role in aliases if role in roles), None)
        named.append({**subject, 'label': subject.get('label', '') + ' ' + alias} if alias else subject)
    # The source reader expects a numbered card for actor-to-action binding.
    local = source if source_scene_sections(source) else '## 씬 1\n' + source
    return {row['subject']: row['sourceQuote'] for row in source_blocking_requirements(local, named)
            if row['action'] == 'sit' and re.search(
                r'주저\s*앉|바닥(?:에|으로)[^.!?]{0,28}앉|\b(?:sits?|sinks?|slumps?)\s+(?:down\s+)?'
                r'(?:on|onto|to)\s+(?:the\s+)?(?:floor|ground)\b', row['sourceQuote'], re.I)}


def normalize_ground_seats(direction, source):
    from ..resources.scene_props import scene_environment_type

    subjects = direction.get('subjects') or []
    objects = {item['id']: item for item in subjects if isinstance(item, dict) and 'id' in item}
    cards = source_scene_sections(source)
    changes = []
    floor_evidence = {}
    for section in cards:
        floor_evidence.update(source_floor_seat_evidence(section['text'], subjects))
    relations = direction.get('relations') or []
    kept = [row for row in relations if not (
        row.get('kind') == 'supported_by' and row.get('subject') in floor_evidence
        and scene_environment_type(objects.get(row.get('target'), {}).get('label')) == 'wall'
        and (source_quote_match(row.get('evidence'), floor_evidence[row['subject']])
             or source_quote_match(floor_evidence[row['subject']], row.get('evidence')))
    )]
    if kept != relations:
        direction['relations'] = kept
        changes.extend({'subject': row['subject'], 'reason': 'wall_removed_from_load_bearing_support'}
                       for row in relations if row not in kept)
    for index, beat in enumerate(direction.get('beats') or ()):
        card = beat.get('card', 0)
        if type(card) is not int or not 0 <= card < len(cards):
            continue
        evidence = source_floor_seat_evidence(cards[card]['text'], subjects)
        for action in beat.get('actions') or ():
            actor, target = action.get('subject'), action.get('target')
            if actor not in evidence or action.get('action') != 'sit':
                continue
            if target is not None:
                if target not in objects or scene_environment_type(objects[target].get('label')) != 'wall':
                    continue
                action['target'] = None
                for state in (beat.get('continuity') or {}).get('endStates') or ():
                    if state.get('subject') == actor and state.get('target') == target:
                        state['target'] = None
                changes.append({'beat': index, 'subject': actor, 'before': target, 'after': None,
                                'reason': 'wall_is_back_reference_for_floor_seat', 'sourceQuote': evidence[actor]})
    return changes


def prepare_authored_direction(value, request, *, duration=None):
    result, changes = deepcopy(value), []
    if not isinstance(result, dict):
        return result, changes
    from ..assets.asset_object_bindings import source_identity_subjects
    if isinstance(result.get('subjects'),list):
        result['subjects'],identity_changes=source_identity_subjects(result['subjects'],request)
        changes.extend(identity_changes)
    from .scene_relations import object_reference_candidates
    subjects=_rows(result.get('subjects'))
    changes.extend(omit_previs_hand_details(result, request))
    changes.extend(normalize_initial_facing_references(subjects))
    source_sections = source_scene_sections(request)
    changes.extend(_restore_requirement_quotes(result, source_sections, request))
    # Reuse an unambiguous source-linked camera requirement when the optional focus is omitted.
    # Explicit camera choices are never replaced by action subjects or requirement conflicts.
    beats = _rows(result.get('beats'))
    for i,beat in enumerate(beats):
        card = beat.get('card')
        local = source_sections[card]['text'] if type(card) is int and 0 <= card < len(source_sections) else request
        floor_seats = {}
        for goal in _rows((beat.get('continuity') or {}).get('endStates')):
            quote = goal.get('sourceQuote')
            if (goal.get('target') is None and source_quote_match(quote, local)
                    and re.search(r'바닥(?:에|으로)\s*(?:힘없이\s*)?주저\s*앉', quote)
                    and not re.search(r'않|말고|금지|넘어(?:지|져)|쓰러|밀치|부딪|맞고', quote)):
                floor_seats[goal.get('subject')] = quote
        for n,action in enumerate(_rows(beat.get('actions'))):
            for field in ('subject','target'):
                original=action.get(field)
                if original in (None,'camera'):continue
                matches=object_reference_candidates(subjects,original)
                if len(matches)==1:
                    resolved=next(iter(matches))
                    if resolved!=original:
                        action[field]=resolved;changes.append({'path':f'beats[{i}].actions[{n}].{field}',
                            'before':original,'after':resolved,'reason':'unique_registered_reference'})
            if action.get('action') == 'fall' and action.get('target') is None and not action.get('motion'):
                if evidence := floor_seats.get(action.get('subject')):
                    action['action'] = 'sit'
                    changes.append({'path': f'beats[{i}].actions[{n}].action', 'before': 'fall', 'after': 'sit',
                                    'reason': 'source_floor_sitting', 'sourceQuote': evidence})
            if operator := _repair_door_operator(action, local, subjects):
                actor, evidence = operator
                before = action['subject']
                action.update(subject=actor['id'], position=actor['position'][:], yaw=actor.get('yaw', action.get('yaw', 0)))
                changes.append({'path': f'beats[{i}].actions[{n}].subject', 'before': before,
                                'after': actor['id'], 'reason': 'source_door_operator', 'sourceQuote': evidence})
        _normalize_simple_toasts(beat, str(local or ''), i, changes)
        camera=beat.get('camera') or {}
        for n,original in enumerate(camera.get('focus') or []):
            matches=object_reference_candidates(subjects,original)
            if len(matches)==1:
                resolved=next(iter(matches))
                if resolved!=original:
                    camera['focus'][n]=resolved;changes.append({'path':f'beats[{i}].camera.focus[{n}]',
                        'before':original,'after':resolved,'reason':'unique_registered_reference'})
    changes.extend(normalize_ground_seats(result, request))
    for index,beat in enumerate(beats):
        if not isinstance(beat,dict):continue
        intent=str(beat.get('intent') or '')
        # Only an explicit source-backed bow may replace a crouch. An intent
        # alone, a greeting without a bow, or an intentional low pose is not evidence.
        sections=source_scene_sections(request)
        card=beat.get('card')
        source=sections[card]['text'] if type(card) is int and 0<=card<len(sections) else request
        explicit_bow=next((line.strip() for line in str(source).splitlines()
            if re.search(r'\bbows?\b|허리(?:를)?\s*숙',line,re.I)
            and not re.search(r'하지\s*않|하지\s*말|do\s+not|never',line,re.I)),None)
        if not (source_quote_match(intent,request) or explicit_bow):continue
        if (not re.search(r'\bbows?\b|허리(?:를)?\s*숙|고개(?:를)?\s*숙여\s*인사',intent,re.I)
                or re.search(r'\bcrouch|\bsquat|쪼그|웅크|무릎',intent,re.I)):continue
        for action in _rows(beat.get('actions')):
            if isinstance(action,dict) and action.get('action')=='crouch':
                action['action']='bow'
                changes.append({'beat':index,'subject':action.get('subject'),'before':'crouch','after':'bow',
                                'reason':'transient_bow_not_crouching','sourceQuote':explicit_bow or intent})
    for index, beat in enumerate(beats):
        if not isinstance(beat, dict): continue
        continuity=beat.get('continuity')
        if isinstance(continuity,dict):
            if continuity.get('mode')!='continue' and not source_quote_match(continuity.get('sourceQuote'), request):
                changes.append({'beat':index,'reason':'scene_discontinuity_evidence_unconfirmed',
                                'unresolved':deepcopy(continuity)})
                continuity['mode']='continue'
            goals=[]
            for goal in _rows(continuity.get('endStates')):
                if isinstance(goal,dict) and source_quote_match(goal.get('sourceQuote'), request):
                    if goal.get('target') is None and isinstance(goal.get('position'),list) and goal.get('offset')==[0,0,0]:
                        goal['offset']=None
                        changes.append({'beat':index,'subject':goal.get('subject'),
                            'reason':'unused_offset_with_absolute_endpoint','before':[0,0,0],'after':None})
                    goals.append(goal)
                else:changes.append({'beat':index,'reason':'flow_end_state_evidence_unconfirmed','unresolved':deepcopy(goal)})
            continuity['endStates']=goals
        retained = []
        for change in _rows(beat.get('appearanceChanges')):
            if isinstance(change, dict) and source_quote_match(change.get('sourceQuote'), request):
                retained.append(change)
            else:
                changes.append({'beat':index, 'reason':'appearance_change_evidence_unconfirmed',
                                'unresolved':deepcopy(change)})
        if 'appearanceChanges' in beat: beat['appearanceChanges'] = retained
    section_evidence={}
    result,membership_changes=resolve_scene_membership(result,request,evidence=section_evidence)
    changes.extend(membership_changes);beats=result.get('beats',[])
    sections=source_scene_sections(request)
    ids = {s.get('id') for s in _rows(result.get('subjects')) if isinstance(s,dict)}
    for requirement in _rows(result.get('requirements')):
        if not isinstance(requirement,dict) or requirement.get('kind')!='camera' or requirement.get('value')!='close':
            continue
        requirement_subjects = requirement.get('subjects')
        if (not isinstance(requirement_subjects,list) or len(requirement_subjects)!=1
                or not isinstance(requirement_subjects[0],str) or requirement_subjects[0] not in ids
                or not source_quote_match(requirement.get('sourceQuote'),request)):
            continue
        for index in _rows(requirement.get('beats')):
            if type(index) is int and 0<=index<len(beats) and isinstance(beats[index],dict):
                camera=beats[index].get('camera')
                if isinstance(camera,dict) and camera.get('focus') is None:
                    camera['focus']=requirement_subjects[:]
                    changes.append({'beat':index,'reason':'source_camera_subjects','source':'user',
                        'sourceQuote':requirement['sourceQuote'],'after':requirement_subjects[:]})
    # Recover source-linked incidental motion without inventing root travel.
    positions = {s['id']:s.get('position') for s in _rows(result.get('subjects')) if isinstance(s,dict)}
    for index,beat in enumerate(beats):
        card=beat.get('card'); section=sections[card]['text'] if type(card) is int and 0<=card<len(sections) else ''
        body='\n'.join(line for line in section.splitlines() if not re.search(r'카메라|camera',line,re.I))
        incidental=bool(re.search(r'몸짓|손동작|제자리|살짝\s*움직|\bin.place\b|\bgestures?\b',body,re.I))
        locomotion=bool(re.search(r'이동|걸어|걷|다가|전진|후진|물러|\b(?:walk|run|approach|travel|step)\b|'
                                 r'앞으로|뒤로|옆으로|왼쪽으로|오른쪽으로|\b(?:forward|backward|sideways)\b|'
                                 r'\bmove\w*\s+(?:forward|backward|toward|away)|\d+(?:\.\d+)?\s*(?:미터|m\b)',body,re.I))
        actions=[a for a in _rows(beat.get('actions')) if isinstance(a,dict)]
        travelling={a.get('subject') for a in actions if a.get('action') in ('walk','run','move','fly','jump','step_side','step_back')}
        for action in actions:
            ident=action.get('subject'); before=positions.get(ident); motion=action.get('motion') or {}
            if (incidental and not locomotion and ident not in travelling and isinstance(before,list)
                    and action.get('position')!=before and motion.get('reference')!='target'
                    and (not motion or source_quote_match(motion.get('evidence'),body))):
                changes.append({'beat':index,'subject':ident,'reason':'incidental_motion_keeps_root',
                    'before':deepcopy(action),'sourceQuote':body,'afterPosition':before[:]})
                action['position']=before[:]; action['motion']=None
        for action in actions:
            if isinstance(action.get('position'),list):positions[action['subject']]=action['position'][:]
    headings = {s['id']: s.get('yaw', 0) for s in _rows(result.get('subjects'))
                if isinstance(s, dict) and isinstance(s.get('id'), str)}
    from .shot_policy import inherit_view, resolve_relative_view, source_shot_constraints
    camera_requirements = source_shot_constraints({"story": request, "cast": subjects})
    previous_camera = {}
    for i, beat in enumerate(_rows(result.get('beats'))):
        if not isinstance(beat, dict):
            continue
        quote = beat.get('timingEvidence')
        seconds = beat.get('seconds')
        numbers = re.findall(r'(\d+(?:\.\d+)?)\s*(?:초|seconds?\b|secs?\b|s\b)', quote if isinstance(quote, str) else '', re.I)
        interval = _source_time_range(quote)
        supported_seconds = [interval[1] - interval[0]] if interval else [float(number) for number in numbers]
        verified = bool(source_quote_match(quote, request)) and any(
            type(seconds) in (int, float) and math.isfinite(seconds) and math.isclose(expected, seconds)
            for expected in supported_seconds)
        source_backed = bool(source_quote_match(quote, request))
        if beat.get('purpose') == 'wait' and not source_backed:
            beat['purpose'] = 'introduction'
            changes.append({'beat': i, 'reason': 'unverified_wait_removed', 'source': 'model'})
        if seconds is not None and not verified:
            beat['seconds'] = None
            changes.append({'beat': i, 'reason': 'unverified_timing_to_relative', 'before': seconds,
                            'source': 'model', 'after': None})
        camera = beat.get('camera')
        if isinstance(camera, dict):
            camera.setdefault('transition', 'continuous')
            if camera.get('movement')=='cut':
                camera.update(movement='locked',transition='cut')
                changes.append({'beat':i,'reason':'cut_is_transition_not_camera_movement'})
            sections=source_scene_sections(request)
            card=beat.get('card')
            section=sections[card]['text'] if type(card) is int and 0<=card<len(sections) else ''
            matching=[n for n,s in enumerate(sections) if source_quote_match(camera.get('directionEvidence'),s['text'])]
            camera_card=matching[0] if len(matching)==1 else card
            if len(matching)==1:section=sections[camera_card]['text']
            requirements = camera_requirements.get(camera_card, {})
            requested_transition = (requirements.get('transition', (None, None))[0]
                                    or source_camera_transition(request, camera_card))
            if requested_transition and camera.get('transition')!=requested_transition:
                before=camera.get('transition');camera['transition']=requested_transition
                changes.append({'beat':i,'reason':'source_camera_transition_policy','before':before,
                    'after':requested_transition,'source':'user' if requested_transition=='cut' else 'continuous_default'})
            retreat=next((line.strip() for line in section.splitlines()
                if re.search(r'카메라|camera',line,re.I)
                and re.search(r'멀어|뒤로\s*(?:이동|물러)|pull[ -]?back|dolly[ -]?out',line,re.I)
                and not re.search(r'않|말|금지|never|do not',line,re.I)),None)
            if retreat and camera.get('movement')=='locked':
                camera['movement']='pull'
                changes.append({'beat':i,'reason':'source_camera_retreat','sourceQuote':retreat})
            evidence = camera.get('directionEvidence')
            orbit_quote = _camera_orbit_quote(request) if camera.get('movement') == 'orbit' else None
            if orbit_quote and not source_quote_match(evidence, request):
                camera['directionEvidence'] = orbit_quote
                changes.append({'beat': i, 'reason': 'source_camera_movement', 'source': 'user', 'sourceQuote': orbit_quote})
            if not source_quote_match(camera.get('directionEvidence'), request):
                camera['directionEvidence'] = None
            for field in ('framing', 'movement', 'focus'):
                if field in requirements:
                    selected, quote = requirements[field]
                    if field == 'focus':
                        selected = list(selected)
                    if camera.get(field) != selected:
                        changes.append({'beat': i, 'field': field, 'reason': 'source_camera_direction',
                                        'before': camera.get(field), 'after': selected, 'sourceQuote': quote})
                        camera[field] = selected
                elif camera.get(field) is None and field in previous_camera and field != 'movement':
                    camera[field] = deepcopy(previous_camera[field])
            if camera.get('movement') is None:
                camera['movement'] = 'locked'
            if camera.get('framing') is None:
                camera['framing'] = 'medium'
            camera['azimuth'], camera['end_azimuth'], camera['elevation'] = inherit_view(
                camera.get('azimuth'), camera.get('end_azimuth'), camera.get('elevation'), previous_camera)
            focus = camera.get('focus') or ()
            if (view := requirements.get('relativeView')) and len(focus) == 1 and focus[0] in headings:
                desired, quote = view
                planned = (camera['azimuth'], camera['end_azimuth'])
                resolved = resolve_relative_view(planned, desired, headings[focus[0]])
                if resolved != planned:
                    camera['azimuth'], camera['end_azimuth'] = resolved
                    changes.append({'beat': i, 'field': 'azimuth', 'reason': 'source_camera_direction',
                                    'before': list(planned), 'after': list(resolved), 'sourceQuote': quote})
                if not camera.get('directionEvidence'):
                    camera['directionEvidence'] = quote
            if reframe := source_pan_reframe(section, subjects) if camera.get('movement') == 'pan' else None:
                if camera.get('focus') in (None, [], [reframe[1]]):
                    camera['focus'] = [reframe[0]]
                    changes.append({'beat': i, 'reason': 'source_pan_reframe', 'sourceQuote': reframe[2],
                                    'from': reframe[0], 'to': reframe[1]})
            previous_camera = camera
        turns = [a for a in _rows(beat.get('actions')) if isinstance(a, dict)
                 and a.get('action') == 'turn' and a.get('bodyPart')!='head'
                 and a.get('role') in ('performer', 'speaker')]
        for action in _rows(beat.get('actions')):
            if isinstance(action, dict) and isinstance(action.get('subject'), str):
                # A fixed world yaw cannot express facing a moving camera.
                # Only bind the named turn/performer, never every observer.
                requested_facing=action.pop('faceCamera', None) is True
                scoped=sections[beat['card']]['text'] if type(beat.get('card')) is int and 0<=beat['card']<len(sections) else request
                collective=(len(turns)==2 and bool(re.search(r'두\s*사람|남녀|\bboth\b',scoped,re.I)) or
                    bool(re.search(r'모두|\ball\b|everyone',scoped,re.I)))
                if (_faces_camera(scoped) and (_faces_camera(beat.get('intent')) or requested_facing)
                        and action in turns and (len(turns) == 1 or action.get('target') == 'camera' or collective)):
                    action['faceCamera'] = True
                    changes.append({'beat': i, 'subject': action['subject'], 'reason': 'camera_relative_facing', 'source': 'user'})
                if action.get('bodyPart')!='head':
                    headings[action['subject']] = action.get('yaw', headings.get(action['subject'], 0))
    cards=[b.get('card') for b in beats]
    windows = source_timing_windows(sections, duration)
    if (beats and windows
            and all(type(c) is int for c in cards) and cards==sorted(cards)
            and set(cards)==set(range(len(sections)))
            and all(section_evidence.get(i, {card})=={card} for i,card in enumerate(cards))):
        # A complete ordered source card schedule remains authoritative even
        # when the AI paraphrases scene evidence or omits its timing fields.
        for card, window in enumerate(windows):
            interval = window['interval']
            group=[b for b in beats if b['card']==card]
            weights=[b.get('weight',1) for b in group]
            if not all(type(w) in (int,float) and math.isfinite(w) and w>0 for w in weights):continue
            for beat,weight in zip(group,weights):
                beat['seconds']=(interval[1]-interval[0])*weight/sum(weights)
                beat['timingEvidence']=sections[card]['timingEvidence']
            changes.append({'reason':'source_timing_constraint','card':card,**window,'beats':len(group)})
    # Source-linked constraints take precedence over generated defaults. Conflicting
    # explicit constraints remain visible in the later report rather than disappearing.
    beats = _rows(result.get('beats'))
    for requirement in _rows(result.get('requirements')):
        if not isinstance(requirement, dict) or requirement.get('kind') != 'camera':
            continue
        quote, value = requirement.get('sourceQuote'), requirement.get('value')
        if not source_quote_match(quote, request):
            continue
        key = 'transition' if value in ('cut', 'continuous') else 'framing' if value in ('wide', 'full', 'medium', 'close') else None
        if key=='transition' and _source_transition(quote) not in (None,value):
            before=value;value=_source_transition(quote);requirement['value']=value
            changes.append({'requirement':requirement.get('id'),'reason':'source_transition_over_inferred_requirement',
                            'sourceQuote':quote,'before':before,'after':value})
        if key is None:
            continue
        for index in _rows(requirement.get('beats')):
            if type(index) is not int or not 0 <= index < len(beats) or not isinstance(beats[index], dict):
                continue
            camera = beats[index].get('camera')
            if isinstance(camera, dict) and camera.get(key) != value:
                before = camera.get(key)
                camera[key] = value
                changes.append({'beat': index, 'reason': 'source_camera_constraint', 'source': 'user',
                                'sourceQuote': quote, 'field': key, 'before': before, 'after': value})
    _apply_source_camera(result, request, changes)
    from ..assets.character_direction import recover_authored_appearance
    result,appearance_changes=recover_authored_appearance(result,request)
    changes.extend(appearance_changes)
    return result, changes


def assess_intent(direction, design, runtime, request, *, corrections=(), measurement_audit=None,
                  dialogue_changes=(), coarse_previs=False, execution_baseline=None,
                  measured_actions=()):
    """Coverage checks prove executable representation, never full text/video equivalence."""
    from .scene_direction import direction_candidate
    issues, requirements = [], []
    direction = direction if isinstance(direction, dict) else {}
    beats = _rows(direction.get('beats'))
    tracks, scenes = design.get('tracks', []), design.get('scenes', [])
    duration = max((s.get('end', 0) for s in scenes), default=0)
    expected = direction_candidate(direction, duration,source_text=request) if beats else {'tracks': [], 'scenes': []}
    if beats:
        from .scene_adapter_completion import reserve_source_scene_windows
        expected=reserve_source_scene_windows({'direction':direction,'execution':expected,'adjustments':[]},request,duration)['execution']
    from .scene_execution_audit import (
        apply_dialogue_plan_changes, audit_action_plan, audit_source_evidence, audit_execution_measurements,
    )
    expected=apply_dialogue_plan_changes(expected,dialogue_changes)
    authored_expected = expected
    if execution_baseline is not None:
        expected = execution_baseline
    def detail_action(action):
        from .scene_contract import action_channel
        return action in PREVIS_HAND_DETAIL_ACTIONS or (
            coarse_previs and action_channel(action) in ('expression', 'gaze'))

    expected = {**expected, 'tracks': [track for track in expected['tracks'] if not detail_action(track['action'])]}
    action_audit=audit_action_plan(expected,design,corrections)
    issues.extend(action_audit['issues'])
    # sourceBeat and verified correction history disambiguate legitimate partial changes.
    for track in expected['tracks']:
        if track.get('action') in ('idle','speak'):
            continue
        actor, motion = track.get('subject'), track.get('action')
        matching = [t for t in tracks if t.get('subject') == actor and t.get('action') == motion
                    and (track.get('sourceBeat') is None or t.get('sourceBeat')==track['sourceBeat'])
                    and t['start']<track['end'] and t['end']>track['start']]
        if not matching:
            continue
        covered = sum(max(0, min(track['end'], s['end']) - max(track['start'], s['start']))
                      for s in scenes if actor in s.get('camera', {}).get('focus', []))
        expected_coverage = sum(max(0, min(track['end'], s['end']) - max(track['start'], s['start']))
                                for s in expected['scenes'] if actor in s.get('camera',{}).get('focus',[]))
        if covered < expected_coverage - 1 / 24:
            issues.append({'kind': 'action_off_camera', 'subject': actor,
                           'start': track['start'], 'end': track['end']})
    for i, shot in enumerate(expected['scenes']):
        actual = next((s for s in scenes if abs(s['start'] - shot['start']) < 1e-6
                       and abs(s['end'] - shot['end']) < 1e-6), None)
        for key in ('focus', 'framing', 'transition', 'movement', 'azimuth', 'end_azimuth', 'elevation'):
            default = 'continuous' if key == 'transition' else None
            if actual is None or actual['camera'].get(key, default) != shot['camera'].get(key, default):
                issues.append({'kind': 'camera_instruction_changed', 'shot': i, 'field': key})
    actual_ids = {s['id'] for s in design.get('subjects', [])}
    for subject in _rows(direction.get('subjects')):
        if isinstance(subject, dict) and isinstance(subject.get('id'), str) and subject['id'] not in actual_ids:
            issues.append({'kind': 'subject_missing', 'subject': subject['id']})
    coverage_failed = bool(issues)
    for row in _rows(direction.get('requirements')):
        if not isinstance(row, dict):
            continue
        if row.get('kind') == 'action' and detail_action(row.get('value')):
            continue
        quote, indices = row.get('sourceQuote'), row.get('beats', [])
        quote_match = source_quote_match(quote, request)
        value = row.get('value')
        actors = row.get('subjects') or []
        linked_cards = {shot.get('sourceCard') for shot in authored_expected['scenes']
                        if shot.get('sourceBeat') in (indices or ())}
        proof = [item for item in measured_actions if item['subject'] in actors
                 and item['action'] == value and source_quote_match(item['sourceQuote'], request)
                 and (item['sourceCard'] in linked_cards or not indices and
                      quote_match and source_quote_match(quote, item['sourceQuote']))]
        if len(proof) == 1 and len(actors) == 1:
            requirements.append({**row, 'status': 'matched', 'representation': 'measured_execution',
                                 'verifiedSourceQuote': proof[0]['sourceQuote']})
            continue
        valid = bool(quote_match)
        valid_links = isinstance(indices, list) and all(type(i) is int and 0 <= i < len(beats) for i in indices)
        subjects = row.get('subjects', [])
        subjects_valid = isinstance(subjects, list) and all(isinstance(v, str) for v in subjects)
        status = 'unknown'
        if not subjects_valid:
            status = 'mismatch'
            subjects = []
            issues.append({'kind': 'invalid_requirement_subjects', 'id': row.get('id')})
        if row.get('kind') in ('camera', 'action') and not indices:
            status = 'mismatch'
            issues.append({'kind': 'requirement_not_represented', 'id': row.get('id')})
        if not valid or not valid_links:
            status = 'mismatch'
            issues.append({'kind': 'invalid_source_quote' if not valid else 'invalid_requirement_link', 'id': row.get('id')})
        if status != 'mismatch' and row.get('value') and valid_links and indices:
            value = row['value']
            windows = [s for s in authored_expected['scenes'] if s.get('sourceBeat') in indices]
            selected = [s for s in scenes if any(
                s.get('sourceCard') == w.get('sourceCard') and s.get('sourceBeat') == w.get('sourceBeat')
                if execution_baseline is not None else
                abs(s['start'] - w['start']) < 1e-6 and abs(s['end'] - w['end']) < 1e-6
                for w in windows)]
            key = 'framing' if value in ('close', 'medium', 'full', 'wide') else 'transition' if value in ('cut', 'continuous') else None
            if key:
                represented = bool(selected) and all(s['camera'].get(key, 'continuous' if key == 'transition' else None) == value for s in selected)
                represented = represented and all(any(subject in s['camera'].get('focus', []) for s in selected) for subject in subjects)
                if value == 'close' and len(subjects) == 1:
                    represented = represented and all(s['camera'].get('focus') == subjects for s in selected)
                if not represented:
                    status = 'mismatch'
                    issues.append({'kind': 'requirement_not_represented', 'id': row.get('id'), 'value': value, 'subjects': subjects})
                else:
                    # Only a measured camera can confirm camera requirements; other semantic claims stay unknown.
                    measured = runtime.get('cameraQuality') or {}
                    status = 'matched' if measured.get('status') == 'matched' else 'unknown'
            elif row.get('kind') == 'action' and isinstance(value,str) and value.startswith('forbid:'):
                from ..resources.scene_motion import MUTUAL_PAIR_ACTIONS
                action=value[7:]
                present=any(t['action']==action and
                    (not subjects or t['subject'] in subjects or
                     action in MUTUAL_PAIR_ACTIONS and t.get('target') in subjects)
                    and any(t['start']<window['end'] and t['end']>window['start'] for window in selected)
                    for t in tracks)
                if present:
                    status='mismatch'
                    issues.append({'kind':'prohibited_action_present','id':row.get('id'),'value':value,'subjects':subjects})
                elif selected:
                    status='matched'
            elif row.get('kind') == 'action':
                represented = all(any((t['action'] == value
                                        or value == 'approach' and t.get('target')
                                        and t['action'] in ('walk', 'run', 'move')
                                        and (t.get('motion') or {}).get('mode') == 'approach'
                                        or value in ('look', 'gaze')
                                        and t.get('channel') == 'gaze' and t.get('bodyPart') == 'head'
                                        and t.get('target') and t['action'] == 'turn')
                                       and t['subject'] == subject for t in tracks
                                     if any(t['start'] < s['end'] and t['end'] > s['start'] for s in selected)) for subject in subjects)
                if not represented:
                    status = 'mismatch'
                    issues.append({'kind': 'requirement_not_represented', 'id': row.get('id'), 'value': value, 'subjects': subjects})
        requirements.append({**row, 'subjects': subjects, 'status': status, 'sourceQuoteMatch': quote_match,
                             'representation': 'linked' if valid_links and indices else 'unlinked'})
    source_audit=audit_source_evidence(request,design)
    if measurement_audit is None:measurement_audit=audit_execution_measurements(design,runtime)
    issues.extend(source_audit['issues'])
    issues.extend({**row, 'stage': 'previs_runtime_validation'} for row in measurement_audit['issues'])
    measured = runtime.get('cameraQuality') or {}
    issues.extend({**row, 'stage': 'previs_runtime_validation'} for row in measured.get('issues', []))
    projection = [row for row in runtime.get('projectionWarnings') or []
                  if row.get('phase') != 'transition' or any(issue != 'too_small' for issue in row.get('issues', []))]
    if projection and not measured.get('issues'):
        issues.append({'kind': 'framing', 'frames': len(projection), 'details': projection,
                       'stage': 'previs_runtime_validation'})
    if not requirements:
        requirements.append({'id': 'request', 'status': 'unknown', 'reason': 'No source-linked requirements available'})
    status='mismatch' if any(i.get('status')!='unverified' for i in issues) else 'unverified' if issues else 'unknown'
    return {'status': status, 'issues': issues, 'requirements': requirements,
            'actionPlanAudit':action_audit,'sourceEvidenceAudit':source_audit,'measurementAudit':measurement_audit,
            'coverage': {'status': 'mismatch' if coverage_failed else ('matched' if expected['scenes'] else 'unknown')},
            'camera': measured or {'status': 'unknown'},
            'semanticStatus': 'unknown', 'reason': 'Geometry checks do not validate dialogue, appearance or setting semantics'}


AT_TABLE = re.compile(
    r'(?:테이블|탁자|식탁|책상)(?:에|\s*(?:앞|옆|가|주변)(?:에)?)\s*[^.!?\n]{0,22}앉'
    r'|\b(?:sit(?:s|ting)?|sat|seated)\s+(?:at|around|beside)\b[^.!?\n]{0,40}\b(?:table|desk)\b', re.I)
NEGATED = re.compile(r'앉지|앉을\s*수\s*없|의자\s*없이|\b(?:without|no) (?:a |any )?(?:seat|chair)\b', re.I)


def implicit_chair_evidence(quote):
    seat_area = re.search(r'(?:창가|테이블|탁자|식탁|책상)(?:\s*쪽)?\s*자리에[^.!?\n]{0,22}앉'
                          r'|\b(?:sit\w*|sat|seated)\s+(?:in|at)\s+(?:a |the )?window\s+seat\b', quote, re.I)
    floor = re.search(r'바닥|맨바닥|돗자리|floor|ground', quote, re.I)
    return bool((AT_TABLE.search(quote) or seat_area) and not (NEGATED.search(quote) or floor))
