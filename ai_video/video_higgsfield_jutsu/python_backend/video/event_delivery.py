"""Deterministic final delivery for confirmed scenario cards on an event clock."""

import hashlib
import re

from ..previs_reference import _contract_json
from ..scenario.sessions import (ADDITIONAL_REQUIREMENTS, SCENARIO_INTRO, scenario_prompt,
                                 _strip_scenario_echo)
from ..character_voice import bind_voice_cues, validate_vocal_contract
from ..audio_policy import (SPEECH_PROSODY_RULES, is_music_performance, registered_speaker_aliases,
                            project_text_channels, resolve_speaker_labels, resolve_wan_vocal_language,
                            visual_text_instructions)
from .camera_mp4 import REFERENCE_CLIP_FPS
from ..scenario.sections import COMMON_HEADINGS, mask_dialogue
from .audio_controls import video_audio_rule
from .policy import WAN_QUIET_AMBIENCE
from .errors import VideoError
from ..asset_roles import canonical_asset_role
from ..scene_intent import authored_entrance_cards
from .policy import BACKGROUND_REBUILD_RULES, BACKGROUND_USE, wan_unlinked_object_directions


def is_event_job(options, provider):
    return options.get('timingMode') == 'event' and provider in ('wan', 'replicate_video')


# Speaker text is retained verbatim. Only a time written on the line is an
# authored window; an unambiguous execution track can supply unassigned times.
_SPEECH = re.compile(
    r'(?m)^[ \t]*(?:[-*][ \t]*)?(?:대사[ \t]*[:：][ \t]*)?'
    r'(?P<speaker>[^\r\n:："“]{1,100}?)(?:[ \t]*\((?P<start>\d+(?:\.\d+)?)\s*(?:초|s)?\s*'
    r'[~–—-]\s*(?P<end>\d+(?:\.\d+)?)\s*(?:초|s)?\))?[ \t]*[:：][ \t]*'
    r'(?:"(?P<plain>(?:[^"\\]|\\.)*)"|“(?P<curly>[^”]*)”)(?:[ \t]*\[(?P<delivery>[^\]\r\n]+)\])?')
_SHARED = re.compile(r'(?im)^#{2,3}[ \t]+(?:' + '|'.join(map(re.escape, COMMON_HEADINGS))
                     + r'|주요 (?:제작 )?조건|제작 조건)[ \t]*$')


_WAN_EVENT_PACING = ('Allocate timing naturally while honoring requested event order, times, overlaps and silence. '
                     'Follow the specified pace and delivery for each line. '
                     'Unless requested, avoid unnecessary pauses, stretched syllables and drawn-out endings.')
_WAN_SEQUENCE_PACING = 'Honor event order, timing, overlaps and silence; pace other actions naturally.'
_WAN_SCRIPTED_AUDIO = (
    'Assigned speakers deliver each line verbatim once, at its stated pace and timing. '
    'Rest mouths during silent intervals; preserve requested wordless sounds and movements. '
    'No spoken directions or unrequested voices.'
)

_DIALOGUE_ONLY_AUDIO = (
    'Assigned speaker and exact line once, with stated pace, delivery and lip sync. No speech outside assigned windows. '
    "Outside each character's own assigned dialogue windows, keep their lips closed except for requested "
    'nonverbal actions. No added speech or narration. Scene prose is silent. '
    'Use only requested music and foreground effects. ' + SPEECH_PROSODY_RULES
)


def _fill_dialogue_times(cues, contract, cast, duration):
    execution = (contract or {}).get('execution') or {}
    humans = {row['id'] for row in execution.get('subjects', ()) if row.get('kind') == 'human'}
    cast_objects = {row['character_id']: set(row.get('source_object_ids', ())) for row in cast}
    scale = duration / ((contract or {}).get('duration') or duration)
    for cue in cues:
        card = cue['sourceCard']
        if 'start' in cue or sum(row['sourceCard'] == card for row in cues) != 1:
            continue
        subjects = cast_objects.get(cue['speakers'][0]) or humans
        if len(subjects) != 1:
            continue
        tracks = [row for row in execution.get('tracks', ()) if row.get('action') == 'speak'
                  and row.get('sourceCard') == card and row.get('subject') in subjects]
        if len(tracks) == 1:
            left, right = (round(tracks[0][key] * scale, 6) for key in ('start', 'end'))
            if 0 <= left < right <= duration:
                cue.update(start=left, end=right)


def _dialogue_audio_text(windows, *, clip=False):
    if windows == []:
        scope = 'clip' if clip else 'video'
        return (f'No character voices in this {scope}. Keep every character’s lips closed throughout '
                'except for requested nonverbal actions. No speech-like mouth movement. '
                'Preserve requested effects. No unrequested music or foreground effects. ' + WAN_QUIET_AMBIENCE)
    if windows is None or not clip:
        return _DIALOGUE_ONLY_AUDIO + '\n' + WAN_QUIET_AMBIENCE
    ranges = ', '.join(f'{left:g}–{right:g}s' for left, right in windows)
    return f'Allowed dialogue windows on the global clock: {ranges}. {_DIALOGUE_ONLY_AUDIO}\n{WAN_QUIET_AMBIENCE}'


def _event_references(story, request, contract, assets, images_sent, cast, bindings, duration, *, wan=False,
                      job_id=None, selection=None):
    from ..character_direction import (apply_bound_wardrobe_defaults, match_wardrobe_references, project_cast_appearance,
                                       recover_authored_appearance, resolve_scene_appearance,
                                       unassigned_wardrobe_indices, wardrobe_reference_line)

    execution = (contract or {}).get('execution') or {}
    from ..asset_object_bindings import resolve_scene_asset_bindings

    scene_bindings = (contract or {}).get('assetBindings') or ()
    resolved_bindings, _ = resolve_scene_asset_bindings(assets, execution.get('subjects', ()), saved=scene_bindings)
    assigned_assets = {row['assetId'] for row in scene_bindings}
    assigned_objects = {row['objectId'] for row in scene_bindings}
    scene_bindings = [*scene_bindings, *(row for row in resolved_bindings
                      if row['assetId'] not in assigned_assets and row['objectId'] not in assigned_objects)]
    by_character = {row['characterId']: row['objectIds'] for row in bindings}
    identities, descriptions, image_targets = {}, [], {}
    asset_objects = set()
    for actor in cast:
        objects = by_character.get(actor['character_id'], actor.get('source_object_ids', ()))
        if len(objects) != 1:
            continue
        ident = objects[0]
        descriptions.append({'id': ident, 'appearance': actor.get('appearance', '')})
        for ref in actor.get('asset_refs', ()):
            matches = [i for i, asset in enumerate(assets, 1)
                       if ref.get('asset_id') and ref['asset_id'] == asset.get('id')
                       and (not ref.get('bbox') or ref['bbox'] == asset.get('bbox'))]
            if len(matches) == 1:
                asset_objects.add(ident)
                if images_sent:
                    image_targets.setdefault(matches[0], []).append(ident)

    timeline = {'states': [], 'scenes': [], 'changes': []}
    wearers, wardrobe_defaults = {}, {}
    design = execution
    if execution.get('scenes'):
        original = scenario_prompt(story, include_direction=True)
        design, recovery = recover_authored_appearance(execution, original, change_sources=(request,), asset_objects=asset_objects)
        if request and request != original:
            design, latest_recovery = recover_authored_appearance(design, request, change_sources=(original,), asset_objects=asset_objects)
            recovery.extend(latest_recovery)
        if (images_sent or wan) and assets:
            authored = resolve_scene_appearance(design, [], duration)
            wearers = match_wardrobe_references(authored, assets, subjects=design.get('subjects', []),
                bindings=scene_bindings, appearance_recovery=recovery, previs_samples=(contract or {}).get('samples', ()),
                job_id=job_id, stage='event_delivery')
            design, wardrobe_defaults = apply_bound_wardrobe_defaults(
                design, authored, wearers, latest=request, original=original, assets=assets)
    excluded = unassigned_wardrobe_indices(assets, wearers, bindings=scene_bindings) if wan else set()
    retained = [index for index in range(1, len(assets) + 1) if index not in excluded]
    if selection is not None:
        selection.update(indices=retained, omitted=[{'index': index, 'assetId': assets[index-1].get('id'),
                          'reason': 'wardrobe_without_confirmed_wearer'} for index in sorted(excluded)])
    refs = []
    has_background_reference = False
    identity_images = {}
    for i, original_index in enumerate(retained if images_sent else (), 1):
        asset = assets[original_index - 1]
        if canonical_asset_role(asset.get('role')) == 'background':
            window = asset.get('locationWindow')
            if window:
                start, end = window
                refs.append(f'Image {i}: shared wide environment for {start:g}–{end:g}s. '
                            'Reframe the same space throughout this interval. Keep landmarks, boundaries '
                            'and large structures fixed through cuts. Video 1 supplies the camera and staging.')
            else:
                refs.append(f"Image {i}: {BACKGROUND_USE}.")
            has_background_reference = True
            continue
        if original_index in wearers:
            refs.append(wardrobe_reference_line(
                i, wearers[original_index], full_sequence=wardrobe_defaults, asset=asset))
            continue
        targets = list(image_targets.get(original_index, ()))
        for ident in targets:
            identities[ident] = f'Image {i}'
        for link in scene_bindings:
            if asset.get('id') and link.get('assetId') == asset['id'] and link.get('objectId'):
                targets.append(f"{link['objectId']} ({link.get('purpose', 'reference')})")
        name = ', '.join(dict.fromkeys(targets)) or asset.get('label') or asset.get('name') or ''
        role = asset.get('role', 'visual')
        refs.append(f"Image {i}: {role} reference for {name}.")
        if role == 'character':
            for ident in image_targets.get(original_index, ()):
                identity_images.setdefault(ident, set()).add(f'Image {i}')
    unique_identity = {ident: next(iter(indices)) for ident, indices in identity_images.items()
                       if len(indices) == 1 and identities[ident] in indices}
    if selection is not None and wan:
        selection['linkedIdentity'] = unique_identity
    if has_background_reference:
        refs.append(BACKGROUND_REBUILD_RULES)
    if refs:
        refs.append(
            'Maintain identity and resolved styling across shots and re-entry. Never reproduce reference panels.'
            if wan else 'Use character views for identity and unchanged styling. Apply directed styling to the same person. '
            'Never reproduce reference panels.')
    if execution.get('scenes'):
        _, timeline, _ = project_cast_appearance(design, descriptions, duration,
                                                identity_references=identities, asset_objects=asset_objects)
    if wan and identities and design.get('scenes'):
        bound_wearers = {ident for owners in wearers.values() for ident in owners}
        text_wardrobe = list(dict.fromkeys(
            state['object'] for state in authored['states']
            if state['object'] in identities and state['object'] not in bound_wearers
            and state['appearance'].get('clothing')
        ))
        if text_wardrobe:
            refs.append('Generate the requested clothing from the scene directions for '
                        + ', '.join(text_wardrobe) + '; character images provide identity and unchanged features.')
    if wan and images_sent and wearers:
        refs.append('Character images define face, age, hair and build. For each scene, follow the resolved clothing; '
                    'use character-image clothing only when the scene has no wardrobe direction.')
    for i, original_index in enumerate(retained, 1):
        for owner in wearers.get(original_index, ()):
            asset_objects.add(owner)
            if images_sent and owner in identities and (not wan or owner not in unique_identity):
                refs.append(
                    f"For {owner}, use {identities[owner]} for face, age, hair and build; Image {i} for clothing only."
                    if wan else f"For {owner}, preserve the face, apparent age, hair and build from "
                    f"{identities[owner]}; replace its clothing with the outfit from Image {i}. "
                    "Use the outfit image for clothing only.")
    if wan:
        refs.extend(wan_unlinked_object_directions(execution.get('subjects', ()), asset_objects,
                    [assets[index-1] for index in retained], scene_bindings, compact=True))
    return refs, timeline


def _appearance_lines(assignment, states):
    for entry in assignment['objects']:
        attrs = states[entry['state']]['appearance']
        details = ', '.join(f'{key}={value}' for key, value in attrs.items()
                            if key != 'identityReference' and str(value).strip())
        if details:
            yield f"{entry['object']} appearance: {details}"


def _sequence_appearance(timeline, duration, *, start=0, end=None, compact=False,
                         stable=None, linked_identity=None):
    """Use absolute sequence time even when rendering a single clip."""
    states = {state['id']: state['appearance'] for state in timeline['states']}
    intervals = {}
    for scene in timeline['scenes']:
        left, right = scene['time']
        for entry in scene['objects']:
            runs = intervals.setdefault(entry['object'], [])
            attrs = states[entry['state']]
            if runs and runs[-1][1] == left and runs[-1][2] == attrs:
                runs[-1] = (runs[-1][0], right, attrs)
            else:
                runs.append((left, right, attrs))
    lines = []
    linked_identity = linked_identity or {}
    for ident, runs in intervals.items():
        full_sequence = len(runs) == 1 and runs[0][:2] == (0, duration)
        if stable is not None and stable != full_sequence:
            continue
        for left, right, attrs in runs:
            if right <= start or (end is not None and left >= end):
                continue
            details = ', '.join(f'{key}={value}' for key, value in attrs.items() if value
                                and (key != 'identityReference' or value != linked_identity.get(ident)))
            if details:
                period = '' if stable else f' [{left:g}-{right:g}s]'
                lines.append(f'{ident}{period}: {details}')
    if stable or not lines:
        return '\n'.join(lines)
    if compact:
        return ('Appearance, global time. Keep the resolved look across cuts, close-ups and re-entry '
                'unless a change is specified.\n' + '\n'.join(lines))
    return (f'Character appearance for the entire {duration:g}s video (global clock). '
            'Use the assigned identity and resolved look whenever the character is visible, '
            'including after cuts, close-ups and re-entry. Only the specified styling changes apply.\n'
            + '\n'.join(lines))


def _add_execution_staging(contract, duration, scene_rows, video_reference, entrances):
    if not contract or 'samples' not in contract:
        return
    from ..previs_reference import select_video_direction
    data = select_video_direction(contract, duration, video_reference=video_reference)['data']
    shots = contract['execution']['scenes']
    scale = duration / contract['duration']
    for index, shot in enumerate(shots):
        card = shot.get('sourceCard', index if len(shots) == len(scene_rows) else None)
        row = scene_rows.get(f'scene_{card}')
        if row is None:
            continue
        left, right = shot['start'] * scale, shot['end'] * scale
        facts = []
        if index == 0:
            for obj in data['opening']:
                if obj.get('evidence') == 'measured' and obj['id'] not in entrances:
                    facts.append('opening ' + ' '.join(str(obj[k]) for k in
                        ('id', 'presence', 'screen', 'posture') if obj.get(k)))
        for action in data['actions']:
            # Authored cues already specify speech; proxy speaking motion cannot add a turn.
            if action.get('action') == 'speak':
                continue
            if isinstance(card, int) and any(entrances.get(action.get(key), card) > card
                                             for key in ('object', 'target')):
                continue
            if action.get('evidence') == 'sampled' and left <= action['time'][0] < right:
                facts.append(' '.join(str(action[k]) for k in ('object', 'action', 'target', 'travel')
                                      if action.get(k)))
        for change in data['changes']:
            state = change.get('state', {})
            owners = state.get('ownership') or []
            if (isinstance(card, int) and any(entrances.get(ident, card) > card
                                              for ident in (change.get('object'), *owners))):
                continue
            if 'ownership' in state and left <= change['time'] < right:
                owners = ', '.join(state['ownership']) or 'released'
                facts.append(f"{change['object']} ownership: {owners}")
        if not video_reference and index < len(data['camera']):
            camera = data['camera'][index]
            facts.append('camera ' + ' '.join(str(camera[k]) for k in ('framing', 'movement', 'transition')
                                               if camera.get(k)))
        if facts:
            row['text'] += '\nPrevis staging where consistent with the scene direction: ' + '; '.join(dict.fromkeys(facts))


def _event_prompt(sections):
    return '\n\n'.join(row['text'] for row in sections)


def _production_source(story, request):
    latest = request.replace('\r\n', '\n').strip()
    for directed in (True, False):
        stripped = _strip_scenario_echo(latest, scenario_prompt(story, include_direction=directed))
        if stripped != latest:
            return story, stripped
    # The console also permits editing the complete preview in place. Rebind
    # those edits to their cards so superseded lines cannot become extra speech.
    if latest.startswith(SCENARIO_INTRO):
        script, _, extra = latest.partition(ADDITIONAL_REQUIREMENTS)
        headings = list(re.finditer(r'(?im)^(?:#{1,6}[ \t]*)?(?:장면|씬|scene|shot)\s*(\d+)\b[^\r\n]*',
                                    mask_dialogue(script)))
        if [int(h[1]) for h in headings] == list(range(1, len(story['scenes'])+1)):
            cards = []
            for i, (heading, original) in enumerate(zip(headings, story['scenes'])):
                stop = headings[i+1].start() if i+1 < len(headings) else len(script)
                chunk = script[heading.start():stop].strip()
                body, marker, direction = chunk.partition('\n\n씬 연출:\n')
                cards.append({**original, 'prompt': body,
                              'direction': direction if marker else original.get('direction', '')})
            overview = script[len(SCENARIO_INTRO):headings[0].start()].strip()
            return {**story, 'summary': overview, 'scenes': cards}, extra.strip()
    return story, latest


def event_opening_entrances(story, latest, contract):
    return authored_entrance_cards(
        [row['prompt'] for row in story['scenes']], ((contract or {}).get('execution') or {}).get('subjects', ()),
        latest=latest)


def _entrance_direction(ident, card):
    return (f"Keep {ident} offscreen until the entrance described in scene {card+1}. "
            "Do not reveal that character early from a video or image reference.")


def _speaker_key(label):
    return re.sub(r'(?<=[가-힣])[ \t]+(?=[가-힣])', '', label.strip())


def _marked_speech(body, aliases):
    # Separate inline labels after completed narration on the parser copy.
    masked = mask_dialogue(body)
    def split_label(match):
        name = re.sub(r'\s*\([^()]*\)\s*$', '', match['name'])
        if resolve_speaker_labels(_speaker_key(name), aliases) and masked[match.start()-1] in '.!?。！？':
            return '\n'
        return match[0]
    body = re.sub(r'(?<=[.!?。！？])[ \t]+(?=(?P<name>[^\r\n:：!?。！？]{1,100}?)[:：][ \t]*["“])',
                  split_label, body)
    # A manually edited unquoted line with an identified speaker is still a cue.
    # Apply quote delimiters only to a parser copy. The submitted text stays verbatim.
    def delimit(match):
        name = re.sub(r'\s*\([^()]*\)\s*$', '', match['label']).strip()
        key = _speaker_key(name)
        if (key not in aliases and not resolve_speaker_labels(key, aliases)
                and not match['marked']) or match['words'].startswith(('"', '“')):
            return match[0]
        return f"{match['label']}: “{match['words']}”"
    parsed = re.sub(r'(?m)^[ \t]*(?:[-*][ \t]*)?(?P<marked>(?:대사|dialogue)[ \t]*[:：][ \t]*)?'
                    r'(?P<label>[^:：\r\n]{1,100}?)[ \t]*[:：][ \t]*(?P<words>[^\s\r\n][^\r\n]*)$',
                    delimit, body)
    return _SPEECH.finditer(parsed)


def _apply_audio_clip_times(cues, clips, duration):
    by_speaker = {}
    for clip in sorted(clips, key=lambda c: c['start']):
        by_speaker.setdefault(clip['speaker'], []).append(clip)
    for cue in cues:
        speaker = cue['speakers'][0]
        available = by_speaker.get(speaker, [])
        if not available:
            raise VideoError(f'화자 {speaker}의 발화 수와 지정한 음원 수가 다릅니다.')
        clip = available.pop(0)
        start, end = clip['start'], clip['end']
        if not 0 <= start < end <= duration or ('start' in cue and (cue['start'], cue['end']) != (start, end)):
            raise VideoError(f'화자 {speaker}의 지정 발화 시간과 음원 구간이 다릅니다.')
        cue.update(start=start, end=end)
    if any(by_speaker.values()):
        raise VideoError('연결된 발화가 없는 화자 음원이 있습니다.')


def _voice_contract(cues, cast, duration):
    actors = {actor['character_id']: actor for actor in cast}
    spoken = []
    totals = {}
    warnings = []
    for i, cue in enumerate(cues):
        speaker = cue['speakers'][0]
        actor = actors.get(speaker, {})
        language = resolve_wan_vocal_language(cue['text'], actor.get('voice_language'))
        spoken.append({**cue, 'speaker_ids': [speaker], 'order': i + 1,
                       'sourceScene': cue['sourceCard'], 'language': language})
        # A single speaker cannot deliver more than the whole output duration.
        # Different speakers may overlap. This estimate never changes the script.
        syllables = len(re.findall(r'[가-힣]', cue['text']))
        totals[speaker] = totals.get(speaker, 0) + syllables
        if 'start' in cue and syllables / 7 > cue['end'] - cue['start']:
            warnings.append({'speaker': speaker, 'availableSeconds': cue['end']-cue['start'],
                             'kind': 'explicit_speech_window_feasibility', 'order': i+1})
    for speaker, count in totals.items():
        if count / 7 > duration:
            warnings.append({'speaker': speaker, 'availableSeconds': duration,
                             'kind': 'speech_text_feasibility', 'estimatedMinimumSeconds': round(count/7, 3)})
    rows = [{'id': speaker, 'voice': {key: actors[speaker][key]
                                     for key in ('voice_description', 'voice_language', 'voice_profile_id')
                                     if key in actors.get(speaker, {})}}
            for speaker in totals]
    links = bind_voice_cues(rows, {}, set(totals), vocal_cues={'cues': spoken})
    for row in rows:
        row['voice'] = {k: v for k, v in links['bindings'][row['id']].items() if k != 'profileId'}
    validate_vocal_contract(rows, links)
    for cue, event in zip(cues, links['cues'], strict=True):
        cue.update(voiceRefs=event['voiceRefs'], language=event['language'])
    return rows, links['bindings'], warnings


def _distinct_scene_direction(body, direction):
    """Remove literal echoes of scene prose without guessing semantic equivalence."""
    # Keep each direction clause whole when its layout may carry meaning (e.g.
    # a speaker-labelled line or a timed stage instruction).
    normalize = lambda text: ' '.join(text.split())
    clauses = re.compile(r'(?<=[.!?。])\s+|\n+')
    existing = {normalize(line) for line in clauses.split(body) if line.strip()}
    kept = []
    for line in direction.splitlines():
        if any(c in line for c in ('"', '“', '”')) or ':' in line or '：' in line:
            if normalize(line) not in existing:
                kept.append(line)
            continue
        parts = clauses.split(line)
        remaining = ' '.join(part for part in parts if normalize(part) not in existing).strip()
        if remaining:
            kept.append(remaining)
    return '\n'.join(kept).strip()


def build_event_delivery(options, contract=None, *, provider, mode, spatial_input='references',
                         assets=(), guides=(), cast=(), presentation='', asset_bindings=(), job_id=None, text_requirements=()):
    story, latest = _production_source(options['scenarioDirection'], options.get('prompt', ''))
    from ..object_union import authored_cast_labels

    scenario_labels = authored_cast_labels(scenario_prompt(story, include_direction=True))
    labels_by_object = {f'requested_{gender}_{ordinal}': label for (gender, ordinal), label in scenario_labels.items()}
    # Bilingual execution labels also identify the authored speaker by their
    # localized full label. Preserve ambiguity checks across cast members.
    cast = [{**actor, 'aliases': [*actor.get('aliases', ()), *(
        labels_by_object[ident] for ident in actor.get('source_object_ids', ()) if ident in labels_by_object
    ), *(
        label.partition('(')[0].strip() for label in actor.get('aliases', ())
        if isinstance(label, str) and re.fullmatch(r'[^()]+\s+\([^()]+\)', label)
    )]} for actor in cast]
    speaker_aliases = {}
    for label, identities in registered_speaker_aliases(cast).items():
        speaker_aliases.setdefault(_speaker_key(label), set()).update(identities)
    cast_by_id = {actor['character_id']: actor for actor in cast}
    spoken_labels = {}
    duration = options['duration']
    sections = []
    cues = []
    conditions = []
    scene_blocks = []
    speech_spans = {}
    def add(name, text):
        if text.strip():
            sections.append({'name': name, 'text': text.strip(), 'protected': True})

    dialogue_only = (provider == 'wan' and options.get('voiceEnabled', True)
                     and not (options.get('musicEnabled') or options.get('audioMode') == 'bgm'
                              or options.get('voiceClips') or options.get('audioAssets')
                              or is_music_performance(options.get('prompt', ''))))
    if provider == 'wan':
        add('timing', f'Output {duration:g}s. ' + _WAN_SEQUENCE_PACING)
        add('output_policy', 'No unrequested captions.')
    else:
        add('timing', f'Output {duration:g}s. Pace actions, speech and camera transitions naturally. '
            'Honor explicitly requested times, overlaps, silences and event order.')
        add('output_policy', 'Only scripted words may be voiced, once per scripted occurrence, by their assigned speaker. '
            'All direction is non-spoken. Preserve requested wordless sounds. No unrequested captions, music or voices.')
    overview = story.get('summary', '')
    overview_index = len(sections)
    confirmed_lines = set()
    for index, scene in enumerate(story['scenes']):
        body = scene['prompt'].replace('\r\n', '\n').strip()
        shared = _SHARED.search(mask_dialogue(body))
        if shared:
            conditions.append(body[shared.start():])
            body = re.sub(r'\n---\s*$', '', body[:shared.start()]).strip()
        voice_body, text_directions, explicit_speech = project_text_channels(body, text_requirements)
        source_body = voice_body
        evidenced_speakers = {}
        for source_line, row in explicit_speech:
            subjects = row.get('subjects') or ()
            if len(subjects) != 1 or len(speaker_aliases.get(_speaker_key(subjects[0]), ())) != 1:
                continue
            parsed = list(_marked_speech(source_line, speaker_aliases))
            if any(resolve_speaker_labels(_speaker_key(match['speaker']), speaker_aliases)
                   for match in parsed):
                continue
            if voice_body.count(source_line) != 1:
                continue
            if (provider == 'wan' and len(parsed) == 1 and row['value'] == (parsed[0]['plain'] or parsed[0]['curly'])
                    and voice_body.count(parsed[0][0].lstrip()) == 1):
                # Bind the quoted turn in place, preserving the source suffix.
                evidenced_speakers.setdefault(parsed[0][0].lstrip(), set()).update(
                    speaker_aliases[_speaker_key(subjects[0])])
            else:
                voice_body = voice_body.replace(source_line, f"{subjects[0]}: \u201c{row['value']}\u201d", 1)
        search_start = 0
        for match in _marked_speech(voice_body, speaker_aliases):
            label = match['speaker'].strip()
            key = _speaker_key(label)
            if len(speaker_aliases.get(key, ())) > 1:
                raise VideoError(f'씬 {index+1}의 화자 {label}에 여러 목소리가 연결되어 있습니다.')
            aliases = resolve_speaker_labels(key, speaker_aliases)
            matched = speaker_aliases[aliases[0]] if len(aliases) == 1 else evidenced_speakers.get(match[0].lstrip(), ())
            identity = next(iter(matched)) if len(matched) == 1 else None
            who = identity if identity in cast_by_id else label
            cue = {'text': match['plain'] if match['plain'] is not None else match['curly'],
                   'speakers': [who], 'sourceCard': index}
            if identity in cast_by_id:
                spoken_labels.setdefault(who, {}).setdefault(label, None)
                confirmed_lines.add((_speaker_key(label), cue['text']))
            if match['delivery']:
                cue['delivery'] = match['delivery']
            if match['start'] is not None:
                start, end = float(match['start']), float(match['end'])
                if not 0 <= start < end <= duration:
                    raise VideoError(f'씬 {index+1}의 지정 발화 시간이 전체 영상 길이를 벗어납니다.')
                cue.update(start=start, end=end)
            cues.append(cue)
            if provider != 'wan':
                continue
            # Find the same occurrence on the source copy (visual-only text
            # stays masked here). The parser may add quotes to unquoted lines.
            raw = match[0].lstrip()
            words_group = 'plain' if match['plain'] is not None else 'curly'
            opening_quote = len(raw) - (match.end() - match.start(words_group)) - 1
            spoken = raw[opening_quote:]
            offset = source_body.find(raw, search_start)
            if offset < 0 and words_group == 'curly' and not match['delivery']:
                raw = raw[:opening_quote] + cue['text']
                offset = source_body.find(raw, search_start)
            if offset >= 0:
                search_start = offset + len(raw)
                objects = cast_by_id.get(identity, {}).get('source_object_ids', ())
                if len(objects) == 1:
                    speech_spans.setdefault(index, []).append((offset, search_start, cue, objects[0], spoken))
        direction = scene.get('direction', '').strip()
        if provider == 'wan' and direction:
            direction = _distinct_scene_direction(body, direction)
        if text_direction := visual_text_instructions(text_directions):
            direction = '\n'.join(filter(None, (direction, text_direction)))
        scene_blocks.append({'story': body, 'direction': direction})
        if not re.match(r'^#{1,3}\s+', body):
            body = f"{scene['title']}\n{body}"
        if direction and direction not in body:
            body += '\n' + direction
        add(f'scene_{index}', body)
    kept = []
    for line in overview.splitlines():
        field = re.fullmatch(r'\s*[-*]?\s*(.+?)\s+대사\s*[:：]\s*(.+?)\s*', line)
        if not field or (_speaker_key(field[1]), field[2]) not in confirmed_lines:
            kept.append(line)
    overview = '\n'.join(kept).strip()
    if overview:
        sections.insert(overview_index, {'name': 'overview', 'text': overview, 'protected': True})
    add('conditions', '\n'.join(dict.fromkeys(conditions)))
    if latest and latest not in [row['text'] for row in sections]:
        add('latest_request', 'Additional user direction (takes precedence):\n' + latest)
    images_sent = mode not in ('spatial', 'spatial_motion') or spatial_input == 'references'
    selection = {}
    refs, appearance = _event_references(story, latest or scenario_prompt(story, include_direction=True),
        contract, assets, images_sent, cast, asset_bindings or (contract or {}).get('bindings', ()), duration,
        wan=provider == 'wan', job_id=job_id, selection=selection)
    entrances = event_opening_entrances(story, latest, contract) if provider == 'wan' else {}
    if mode in ('video', 'spatial_motion'):
        if provider == 'wan':
            if any(BACKGROUND_USE in line for line in refs):
                refs.append('Video 1: framing, camera moves, relative actor placement, paths and verified support/contact. '
                            'The setting image defines the room and its fixed furniture.')
            else:
                refs.append('Video 1: framing, camera moves, layout, paths and verified support/contact.')
                refs.append('Keep the authored setting and layout until a requested change.')
            refs.append('Use scene actions, expressions and cast timing even if absent in MP4. '
                        'Shadows guide placement only; omit proxy scenery and marks.')
        else:
            refs.append('Video 1 guides framing, camera moves, spatial layout, paths and verified support/contact. '
                        'Follow authored action and expression. Render every requested character at their specified '
                        'times even when the video has no visible performers. Rebuild the setting from the background '
                        'image or authored setting. Use temporary floor shadows for placement only; exclude proxy scenery and markings.')
    wan = provider == 'wan'
    steady_appearance = _sequence_appearance(
        appearance, duration, stable=True, linked_identity=selection.get('linkedIdentity')) if wan else ''
    add('sequence_appearance', _sequence_appearance(appearance, duration, compact=wan, stable=False if wan else None))
    scene_rows = {row['name']: row for row in sections}
    _add_execution_staging(contract, duration,
                           {key: row for key, row in scene_rows.items() if key.startswith('scene_')},
                           mode in ('video', 'spatial_motion'), entrances)
    if guides and spatial_input == 'first_frame':
        refs.append('Start from the supplied composition and retain the resolved identity and wardrobe for each scene.'
                    if wan else 'Begin with the supplied first frame. Keep each person and their assigned clothing '
                    'from that frame consistent throughout the video, subject to explicit timed changes.')
    elif guides:
        if provider == 'wan' and images_sent:
            opening_index = len(selection['indices']) + 1
            refs.append(f'Image {opening_index}: opening composition reference for visibility, placement and framing only. Use the resolved wardrobe for clothing.')
            if mode not in ('video', 'spatial_motion') and not any(BACKGROUND_USE in line for line in refs):
                refs.append('Keep the opening setting until a requested change.')
        else:
            refs.append('Use the supplied guide frame(s) for their composition and framing.')
    if steady_appearance:
        refs.append('Appearance throughout:\n' + steady_appearance)
    add('references', '\n'.join(refs))
    add('cast_entrance', '\n'.join(_entrance_direction(ident, card) for ident, card in entrances.items()))
    voices = {}
    for identity, labels in spoken_labels.items():
        actor = cast_by_id[identity]
        objects = actor.get('source_object_ids', ())
        voice = actor.get('voice_description')
        if len(objects) == 1:
            owners = '; '.join(f'{label} is the on-screen character {objects[0]}' for label in labels)
            voices[identity] = owners + (f'. Voice profile: {voice}' if voice else '.')
        elif voice:
            voices[identity] = f"{', '.join(labels)}: {voice}"
    if provider != 'wan':
        add('voices', '\n'.join(voices.values()))
    if provider == 'wan' and options.get('voiceClips'):
        _apply_audio_clip_times(cues, options['voiceClips'], duration)
    dialogue_windows = None
    if dialogue_only:
        _fill_dialogue_times(cues, contract, cast, duration)
        if all('start' in cue and 'end' in cue for cue in cues):
            dialogue_windows = [list(window) for window in sorted({(cue['start'], cue['end']) for cue in cues})]
        add('dialogue_audio', '\n'.join([_dialogue_audio_text(dialogue_windows), *voices.values()]))
    elif provider == 'wan':
        audio = [video_audio_rule(provider, options), *voices.values()]
        if options.get('audioMode') != 'bgm' and options.get('audioAssets') and not (
                options.get('musicEnabled') or options.get('voiceClips')):
            audio.append('Use supplied reference audio for the assigned voices.')
        if cues and options.get('voiceEnabled', True) and not options.get('voiceClips'):
            audio.append(_WAN_SCRIPTED_AUDIO)
            if not is_music_performance(options.get('prompt', '')):
                audio.append(SPEECH_PROSODY_RULES)
        add('audio', '\n'.join(audio))
    else:
        add('audio', video_audio_rule(provider, options))
    if wan and options.get('voiceEnabled', True):
        for card, block in enumerate(scene_blocks):
            source = block['story']
            rendered = source
            projected = set()
            for left, right, cue, subject, spoken in reversed(speech_spans.get(card, ())):
                if 'start' in cue:
                    left_sec, right_sec = (str(cue[key]).removesuffix('.0') for key in ('start', 'end'))
                    subject += f' ({left_sec}–{right_sec}s)'
                rendered = rendered[:left] + f'{subject}: {spoken}' + rendered[right:]
                projected.add(id(cue))
            row = scene_rows[f'scene_{card}']
            if rendered != source:
                block['deliveryStory'] = rendered
                row['text'] = row['text'].replace(source, rendered, 1)
            if dialogue_only:
                numbered = enumerate((cue for cue in cues if cue['sourceCard'] == card), 1)
                times = [f"line {index} at {cue['start']:g}–{cue['end']:g}s"
                         for index, cue in numbered if 'start' in cue and id(cue) not in projected]
                if times:
                    row['text'] += '\nDialogue timing, global clock: ' + '; '.join(times) + '.'
    add('presentation', presentation)
    voice_cast, bindings, warnings = _voice_contract(cues, cast, duration)
    record = {'sceneBlocks': scene_blocks, 'eventVoiceCast': voice_cast, 'vocalVoiceBindings': bindings, 'timingMode': 'event', 'sourceContractSha256': (contract or {}).get('sha256'),
              'referenceAssetIndices': selection['indices'],
              'appearanceTimeline': appearance, 'sections': sections, 'prompt': _event_prompt(sections), 'vocalCueContract': cues,
              'diagnostics': {'timingWarnings': warnings, 'timingMode': 'event', 'requiredSceneCount': len(story['scenes']),
                              **({'wanCompact': True, 'wanReferenceAppearance': True} if wan else {}),
                              'authoredEntranceCards': entrances, 'omittedReferenceAssets': selection['omitted'],
                              'sectionCharacters': {r['name']: len(r['text']) for r in sections}}}
    if text_requirements:
        record['textRequirements'] = list(text_requirements)
    if dialogue_only:
        record['eventVoiceLines'] = voices
    if dialogue_windows is not None:
        record['dialogueAudioWindows'] = dialogue_windows
    record['sha256'] = hashlib.sha256(_contract_json(record).encode()).hexdigest()
    return record


def verify_event_delivery(contract, record, prompt):
    body = {key: value for key, value in record.items() if key != 'sha256'}
    if (record['sourceContractSha256'] != (contract or {}).get('sha256')
            or hashlib.sha256(_contract_json(body).encode()).hexdigest() != record['sha256']
            or _event_prompt(record['sections']) != prompt or record['prompt'] != prompt):
        raise ValueError('확정된 사건 순서, 대사 또는 연출과 최종 프롬프트가 다릅니다.')
    validate_vocal_contract(record['eventVoiceCast'], {
        'bindings': record['vocalVoiceBindings'], 'cues': record['vocalCueContract']})
    return {'status': 'passed', 'scope': 'authored_event_delivery', 'voiceScope': 'identified_speaker_lines',
            'unstructuredSpeech': 'preserved_in_authored_text',
            'utterances': len(record['vocalCueContract']), 'outputAudio': 'not_assessed'}


def event_segment_prompt(delivery, contract, windows, start, end, duration):
    shots = contract['execution']['scenes']
    scene_sections = [row for row in delivery['sections'] if row['name'].startswith('scene_')]
    ownership = {}
    scale = duration / contract['duration']
    for i, shot in enumerate(shots):
        card = shot.get('sourceCard')
        if card is None:
            card = 0 if len(scene_sections) == 1 else i if len(shots) == len(scene_sections) else None
        if card is None:
            raise VideoError('분할 영상의 씬과 프리비즈 샷 연결을 확인하세요.')
        left = round(shot['start'] * scale * REFERENCE_CLIP_FPS) / REFERENCE_CLIP_FPS
        right = round(shot['end'] * scale * REFERENCE_CLIP_FPS) / REFERENCE_CLIP_FPS
        ownership.setdefault(card, set()).update(w for w in windows if w[0] < right and left < w[1])
    if set(ownership) != set(range(len(scene_sections))):
        raise VideoError('분할 영상의 씬과 프리비즈 샷 연결을 확인하세요.')
    reference_appearance = delivery['diagnostics'].get('wanReferenceAppearance', False)
    sequence_appearance = reference_appearance or any(row['name'] == 'sequence_appearance' for row in delivery['sections'])
    local = {}
    for card, owners in ownership.items():
        ordered = sorted(owners)
        if len(ordered) == 1:
            groups = [scene_sections[card]['text']]
        else:
            block = delivery['sceneBlocks'][card]
            # Paragraph breaks are authored event boundaries. Keep adjacent
            # speaker lines, actions and notes inside each paragraph together.
            paragraphs = re.split(r'\n\s*\n', block.get('deliveryStory', block['story']))
            if len(paragraphs) < len(ordered):
                raise VideoError(f'씬 {card+1}의 사건을 자르지 않고 분할할 수 없습니다. 완료되는 사건 사이에 문단을 나눠 주세요.')
            # Pick whole paragraphs proportionally to the technical clip lengths.
            # This allocates content once, without setting any event's timestamp.
            spans = [r-l for l,r in ordered]
            cuts = [0]
            for n in range(1,len(spans)):
                target = round(len(paragraphs)*sum(spans[:n])/sum(spans))
                cuts.append(min(len(paragraphs)-len(spans)+n, max(cuts[-1]+1, target)))
            cuts.append(len(paragraphs))
            groups = ['\n\n'.join(paragraphs[l:r]) for l,r in zip(cuts,cuts[1:])]
            if block['direction']:
                groups = [group+'\nScene direction for the assigned events: '+block['direction'] for group in groups]
        for window, group in zip(ordered, groups, strict=True):
            for match in _SPEECH.finditer(group):
                if match['start'] and not window[0] <= float(match['start']) < float(match['end']) <= window[1]:
                    raise VideoError('요청한 발화가 구간 경계를 가로지릅니다. 씬 경계 또는 발화 시간을 확인하세요.')
            if window == (start, end):
                if len(ordered) > 1 and not sequence_appearance:
                    timeline = delivery['appearanceTimeline']
                    states = {state['id']: state for state in timeline['states']}
                    lines = []
                    for shot, assignment in zip(shots, timeline['scenes']):
                        if shot.get('sourceCard', card) == card and assignment['time'][0] < end and start < assignment['time'][1]:
                            lines.extend(_appearance_lines(assignment, states))
                    if lines:
                        group += '\n' + '\n'.join(dict.fromkeys(lines))
                local[f'scene_{card}'] = group
    local_cards = {card for card, owners in ownership.items() if (start, end) in owners}
    rows = []
    compact = delivery['diagnostics'].get('wanCompact', False)
    for row in delivery['sections']:
        if row['name'] == 'timing':
            pacing = (_WAN_SEQUENCE_PACING if compact and row['text'].endswith(_WAN_SEQUENCE_PACING)
                      else _WAN_EVENT_PACING if row['text'].endswith(_WAN_EVENT_PACING)
                      else 'Pace events naturally. Preserve overlap and silence.')
            rows.append({'text': f'Generate part {windows.index((start,end))+1}/{len(windows)}, '
                f'{end-start:g}s of the {duration:g}s sequence. Global clock at clip opening: {start:g}s. '
                'Any authored times use the global clock. ' + pacing})
        elif row['name'] == 'sequence_appearance':
            text = _sequence_appearance(delivery['appearanceTimeline'], duration, start=start, end=end,
                                        compact=compact, stable=False if reference_appearance else None)
            if text:
                rows.append({'text': text})
        elif row['name'] == 'overview':
            rows.append({'text': 'Whole-story context only; perform only the assigned scenes:\n'+row['text']})
        elif row['name'] == 'cast_entrance':
            directions = []
            for ident, card in delivery['diagnostics'].get('authoredEntranceCards', {}).items():
                if local_cards and max(local_cards) < card:
                    directions.append(f"Keep {ident} offscreen throughout this clip.")
                elif card in local_cards:
                    if len(ownership[card]) == 1:
                        directions.append(_entrance_direction(ident, card))
                    else:
                        directions.append(f"Show {ident} at the first assigned entrance only. If a preceding clip "
                                          "already showed the entrance, retain that state without replaying it.")
            if directions:
                rows.append({'text': '\n'.join(directions)})
        elif row['name'].startswith('scene_'):
            if row['name'] in local:
                rows.append({'text': local[row['name']]})
        elif row['name'] == 'dialogue_audio' and ('dialogueAudioWindows' in delivery or 'eventVoiceLines' in delivery):
            windows_for_audio = delivery.get('dialogueAudioWindows')
            ranges = (None if windows_for_audio is None else
                      [[max(left, start), min(right, end)] for left, right in windows_for_audio
                       if left < end and right > start])
            local_voices = {speaker for cue in delivery['vocalCueContract'] if cue['sourceCard'] in local_cards
                            and (cue.get('start', start) < end and cue.get('end', end) > start)
                            for speaker in cue['speakers']}
            lines = [line for speaker, line in delivery.get('eventVoiceLines', {}).items()
                     if speaker in local_voices]
            rows.append({'text': '\n'.join([_dialogue_audio_text(ranges, clip=True), *lines])})
        else:
            rows.append(row)
    return _event_prompt(rows)
