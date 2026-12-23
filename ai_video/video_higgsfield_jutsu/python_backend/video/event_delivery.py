"""Deterministic final delivery for confirmed scenario cards on an event clock."""

import hashlib
import logging
import re
from collections import Counter

from ..previs.previs_reference import _contract_json
from ..scenario.contract import scenario_banner
from ..scenario.sessions import (ADDITIONAL_REQUIREMENTS, scenario_prompt, strip_scenario_intro,
                                 _strip_scenario_echo)
from ..audio.character_voice import bind_voice_cues, validate_vocal_contract
from ..audio.audio_policy import (SPEECH_PROSODY_RULES, execution_speaker_cast, is_music_performance, registered_speaker_aliases,
                            project_text_channels, resolve_speaker_labels, resolve_wan_vocal_language,
                            visual_text_instructions)
from .camera_mp4 import REFERENCE_CLIP_FPS
from ..scenario.sections import COMMON_HEADINGS, mask_dialogue
from .audio_controls import video_audio_rule
from .policy import WAN_QUIET_AMBIENCE
from .errors import VideoError
from .prompt_sections import generated_character_direction
from ..assets.asset_roles import canonical_asset_role
from ..scene.scene_intent import authored_entrance_cards
from .policy import (BACKGROUND_ASSET_STAGING_RULE, BACKGROUND_LAYOUT_RULES, BACKGROUND_REBUILD_RULES, BACKGROUND_WIDE_USE,
                     background_reference_use, wan_unlinked_object_directions)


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
_EVENT_TRIGGER = 'Speech trigger: after '
# Only an authored timing clause can turn a visual action into a speech prerequisite.
_EXPLICIT_AFTER_CLAUSE = re.compile(r'(?:직후|(?:한|된|난|친|든|은|린|간|온|선|본|운|준|진|는)\s+(?:뒤|후))(?:에)?[.!?。]$|^(?:immediately |right )?after\b.+[.!?]$', re.I)
_LINE_PERFORMANCE = 'Performance for the next spoken line '
_CUE_PERFORMANCE = 'Non-spoken delivery for the preceding cue: '
_SPEECH_DELIVERY_VERB = re.compile(
    r'(?:읊조린다|중얼거린다|속삭인다|말한다|말을\s*한다|대답한다|외친다|묻는다|발화한다|'
    r'\b(?:says|murmurs|mutters|whispers|replies|answers|shouts|asks))\s*[.!?。]$', re.I)
_WAN_ACTING = (
    'Act the authored gaze, posture, expression and visible reactions for each character. '
    'Keep ongoing reactions visible through the cut until the scene directs a change. '
    'Follow directed facial and body performance even if the reference video simplifies it. '
    'Keep ordinary breathing and sighs subtle, with natural movement and quiet sound. '
    'Keep steam, smoke, and similar effects at the source specified by the scene. '
    'Show visible breath from a person only when the scene explicitly calls for it.'
)
_ADDRESSEE = 'Dialogue addressee: '
_VISUAL_CONTINUITY = 'Visual continuity: '
_CAMERA_CORRECTION = 'Camera correction (non-spoken): '
_GAZE_POLICY = 'Look into the lens only when the scene explicitly directs it.'
_VISUAL_EVENT = re.compile(r'^Visual event E[1-9]\d*: ')
_QUOTED_TEXT = re.compile(r'"((?:[^"\\]|\\.)*)"|“([^”]*)”')


_WAN_EVENT_PACING = ('Allocate timing naturally while honoring requested event order, times, overlaps and silence. '
                     'Follow the specified pace and delivery for each line. '
                     'Unless requested, avoid unnecessary pauses, stretched syllables and drawn-out endings.')
_WAN_SEQUENCE_PACING = 'Honor event order, timing, overlaps and silence; pace other actions naturally.'
_EVENT_BACKGROUND = (
    BACKGROUND_ASSET_STAGING_RULE + ' Keep natural parallax across shots. '
    'Honor directed cuts and location changes; avoid dissolving, morphing or sliding layouts within a continuous shot.'
)
_EVENT_MP4 = (
    'Video 1: framing, camera moves, layout, paths and verified support/contact. Follow the scene plan on conflicts. '
    'Use linked assets for appearance; omit proxy appearance, scenery and marks.'
)
_CUE_PRONUNCIATION = 'Use natural pronunciation in the cue language, including connected Korean speech for Korean cues.'
_DISTINCT_VOICES = (
    'Keep each speaker’s own timbre across shots and overlaps; never swap or blend speaker identities.'
)
_WAN_SCRIPTED_AUDIO = (
    'Assigned speakers deliver each line verbatim once, at its stated pace and timing. '
    'Rest mouths during silent intervals; preserve requested wordless sounds and movements. '
    'No spoken directions or unrequested voices.'
)

_WAN_SPOKEN_CUE_AUDIO = (
    SPEECH_PROSODY_RULES + ' ' + _CUE_PRONUNCIATION + ' '
    'For a visible assigned speaker, start articulating on the first audible syllable, match the lip shapes to the words, '
    'and return to a resting mouth immediately after the final audible syllable. Preserve requested wordless mouth movements.'
)

_DIALOGUE_ONLY_AUDIO = (
    'Assigned speaker and exact line once per scripted cue. No speech outside assigned windows. '
    "Outside each character's own assigned dialogue windows, "
    'keep their lips closed except for directed nonverbal actions. Directions stay silent. '
    'Preserve requested wordless reactions at the directed volume. Use only requested music and effects.\n'
    + SPEECH_PROSODY_RULES + ' ' + _CUE_PRONUNCIATION
    + ' For visible speakers, start articulating on the first audible syllable, '
    'match mouth shapes to the words, and return to a resting mouth immediately after the final audible syllable.'
)


def _fill_dialogue_times(cues, contract, cast, duration):
    execution = (contract or {}).get('execution') or {}
    humans = {row['id'] for row in execution.get('subjects', ()) if row.get('kind') == 'human'}
    cast_objects = {row['character_id']: set(row.get('source_object_ids', ())) for row in cast}
    scale = duration / ((contract or {}).get('duration') or duration)
    for cue in cues:
        card = cue['sourceCard']
        if ('start' in cue or cue.get('afterEvent') or cue.get('performanceContext')
                or sum(row['sourceCard'] == card for row in cues) != 1):
            continue
        speaker = cue['speakers'][0]
        subjects = cast_objects.get(speaker) or ({speaker} if speaker in humans else set())
        if len(subjects) != 1:
            continue
        tracks = [row for row in execution.get('tracks', ()) if row.get('action') == 'speak'
                  and row.get('sourceCard') == card and row.get('subject') in subjects]
        if len(tracks) == 1:
            left, right = (round(tracks[0][key] * scale, 6) for key in ('start', 'end'))
            if 0 <= left < right <= duration:
                cue.update(start=left, end=right)


def _cue_windows(cues):
    if all('start' in cue and 'end' in cue for cue in cues):
        return [list(window) for window in sorted({(cue['start'], cue['end']) for cue in cues})]
    return None


def dialogue_gaps(windows, start, end):
    """Complement of the union, in clip-local time. None means timing is unresolved."""
    if windows is None:
        return None
    gaps = []
    cursor = start
    for left, right in sorted(windows):
        if right <= start or left >= end:
            continue
        if left > cursor:
            gaps.append([round(cursor - start, 6), round(left - start, 6)])
        cursor = max(cursor, min(right, end))
    if cursor < end:
        gaps.append([round(cursor - start, 6), round(end - start, 6)])
    return gaps


def dialogue_gap_rule(gaps):
    if not gaps:
        return ''
    ranges = ', '.join(f'{a:g}–{b:g}s' for a, b in gaps)
    return f'At clip-local {ranges}, no spoken words or speech-like lip movement. Keep requested nonverbal sounds.'


def _previs_speech_conflicts(contract, cues, cast, duration):
    """Record proxy markers that cannot authorize a scripted occurrence."""
    design = contract or {}
    beats = (design.get('sceneDirection') or {}).get('beats', ())
    execution = design.get('execution') or {}
    objects = {row['character_id']: set(row.get('source_object_ids', ())) for row in cast}
    issues = []
    for requirement in (design.get('sceneDirection') or {}).get('requirements', ()):
        if requirement.get('kind') != 'dialogue':
            continue
        for index in requirement.get('beats', ()):
            if not 0 <= index < len(beats):
                continue
            speakers = {action['subject'] for action in beats[index].get('actions', ())
                        if action.get('action') == 'speak'}
            if speakers and not speakers <= set(requirement.get('subjects') or ()):
                issues.append({'kind': 'speaker_mismatch', 'beat': index, 'requirement': requirement.get('id')})
    scale = duration / (design.get('duration') or duration)
    for track in execution.get('tracks', ()):
        if track.get('action') != 'speak':
            continue
        card, subject = track.get('sourceCard'), track.get('subject')
        window = [round(track[key] * scale, 6) for key in ('start', 'end')]
        matching = [cue for cue in cues if cue['sourceCard'] == card
                    and any(subject in objects.get(speaker, ()) for speaker in cue['speakers'])]
        if not matching or all('start' in cue and (window[0] < cue['start'] - 1e-6
                         or window[1] > cue['end'] + 1e-6) for cue in matching):
            issues.append({'kind': 'outside_scripted_cue' if matching else 'unlinked_proxy_speech',
                           'card': card, 'subject': subject, 'window': window})
    return issues


def _dialogue_audio_text(windows, *, clip=False):
    if windows == []:
        scope = 'clip' if clip else 'video'
        return (f'No spoken dialogue in this {scope}. Keep mouths at rest except during requested '
                'wordless reactions, with their specified loudness or silence. No speech-like mouth movement. '
                'Preserve requested effects. No unrequested music or foreground effects. ' + WAN_QUIET_AMBIENCE)
    if windows is None or not clip:
        return _DIALOGUE_ONLY_AUDIO + '\n' + WAN_QUIET_AMBIENCE
    ranges = ', '.join(f'{left:g}–{right:g}s' for left, right in windows)
    return f'Allowed dialogue windows on the global clock: {ranges}. {_DIALOGUE_ONLY_AUDIO}\n{WAN_QUIET_AMBIENCE}'


def _event_references(story, request, contract, assets, images_sent, cast, bindings, duration, *, wan=False,
                      job_id=None, selection=None, automatic_wardrobe=None, movie_context=None,
                      wardrobe_bindings=None):
    from ..assets.character_direction import (apply_bound_wardrobe_defaults, match_wardrobe_references, project_cast_appearance,
                                       recover_authored_appearance, resolve_scene_appearance,
                                       unassigned_wardrobe_indices, wardrobe_binding_rows, wardrobe_reference_line)

    execution = (contract or {}).get('execution') or {}
    from ..assets.asset_object_bindings import resolve_scene_asset_bindings
    from ..movie_production import project_asset_bindings, project_wardrobe_defaults

    scene_bindings, _ = resolve_scene_asset_bindings(
        assets, execution.get('subjects', ()),
        saved=project_asset_bindings(movie_context, execution.get('subjects', ()), (contract or {}).get('assetBindings', ())),
    )
    by_character = {row['characterId']: row['objectIds'] for row in bindings}
    identities, descriptions, image_targets = {}, [], {}
    profile_wardrobe = set()
    cast_by_asset = {row['assetId']: row['objectId'] for row in scene_bindings if row['purpose'] == 'cast'}
    asset_objects = set(cast_by_asset.values())
    for actor in cast:
        objects = by_character.get(actor['character_id'], actor.get('source_object_ids', ()))
        if len(objects) != 1:
            continue
        ident = objects[0]
        descriptions.append({'id': ident, 'appearance': actor.get('appearance', '')})
        if actor.get('hasProfileClothing'):
            profile_wardrobe.add(ident)
        for ref in actor.get('asset_refs', ()):
            matches = [i for i, asset in enumerate(assets, 1)
                       if ref.get('asset_id') and ref['asset_id'] == asset.get('id')
                       and (not ref.get('bbox') or ref['bbox'] == asset.get('bbox'))]
            if len(matches) == 1 and ref['asset_id'] not in cast_by_asset and ident not in asset_objects:
                cast_by_asset[ref['asset_id']] = ident
                asset_objects.add(ident)
    if images_sent:
        image_targets = {index: [ident] for index, asset in enumerate(assets, 1)
                         if (ident := cast_by_asset.get(asset.get('id')))}

    timeline = {'states': [], 'scenes': [], 'changes': []}
    wearers, wardrobe_defaults = {}, {}
    authored = {'states': []}
    design = execution
    if execution.get('scenes'):
        original = scenario_prompt(story, include_direction=True)
        design, recovery = recover_authored_appearance(execution, original, change_sources=(request,), asset_objects=asset_objects)
        if request and request != original:
            design, latest_recovery = recover_authored_appearance(design, request, change_sources=(original,), asset_objects=asset_objects)
            recovery.extend(latest_recovery)
        if defaults := project_wardrobe_defaults(movie_context, design.get('subjects', ())):
            from ..assets.automatic_wardrobe import apply_automatic_wardrobe
            local = resolve_scene_appearance(design, [], duration)
            authored_clothes = {row['object'] for row in local['states'] if row['appearance'].get('clothing')}
            design = apply_automatic_wardrobe(design, {ident: value for ident, value in defaults.items()
                                                      if ident not in authored_clothes})
            if automatic_wardrobe:
                automatic_wardrobe = {ident: value for ident, value in automatic_wardrobe.items() if ident not in defaults}
        if (images_sent or wan) and assets:
            authored = resolve_scene_appearance(design, [], duration)
            wearers = match_wardrobe_references(authored, assets, subjects=design.get('subjects', []),
                bindings=scene_bindings, cast_by_asset=cast_by_asset,
                appearance_recovery=recovery, previs_samples=(contract or {}).get('samples', ()),
                job_id=job_id, stage='event_delivery', resolved_bindings=wardrobe_bindings)
            design, wardrobe_defaults = apply_bound_wardrobe_defaults(
                design, authored, wearers, latest=request, original=original, assets=assets)
    if automatic_wardrobe:
        from ..assets.automatic_wardrobe import apply_automatic_wardrobe
        design = apply_automatic_wardrobe(design, automatic_wardrobe, wearers.values())
    excluded = unassigned_wardrobe_indices(assets, wearers, bindings=scene_bindings) if wan else set()
    retained = [index for index in range(1, len(assets) + 1) if index not in excluded]
    if selection is not None:
        selection.update(indices=retained, omitted=[{'index': index, 'assetId': assets[index-1].get('id'),
                          'reason': 'wardrobe_without_confirmed_wearer'} for index in sorted(excluded)])
        selection['wardrobeBindings'] = wardrobe_binding_rows(assets, wearers)
    refs = []
    has_background_reference = False
    has_partial_background = False
    identity_images = {}
    for i, original_index in enumerate(retained if images_sent else (), 1):
        asset = assets[original_index - 1]
        if canonical_asset_role(asset.get('role')) == 'background':
            window = asset.get('locationWindow')
            if window:
                start, end = window
                refs.append(f'Image {i}: {BACKGROUND_WIDE_USE} for {start:g}–{end:g}s. '
                            'Reframe this space for each shot in the interval.')
            else:
                refs.append(f"Image {i}: {background_reference_use(asset)}.")
                has_partial_background |= asset.get('backgroundCoverage') == 'partial'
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
            if (asset.get('id') and link.get('assetId') == asset['id'] and link.get('objectId')
                    and link.get('objectId') not in targets):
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
    character_asset_ids = {asset['id'] for asset in assets if asset.get('id')
                           and canonical_asset_role(asset.get('role')) == 'character'}
    linked_characters = asset_objects | {row['objectId'] for row in scene_bindings
                                        if row.get('purpose') == 'cast' and row['assetId'] in character_asset_ids}
    generated = {row['id'] for row in execution.get('subjects', ()) if row.get('kind') == 'human'} - linked_characters
    if generated:
        refs.append(generated_character_direction(generated))
    if has_background_reference:
        refs.append(BACKGROUND_REBUILD_RULES if has_partial_background else BACKGROUND_LAYOUT_RULES)
        if not has_partial_background:
            refs.append(BACKGROUND_ASSET_STAGING_RULE)
    if refs:
        refs.append(
            'Maintain identity and resolved styling across shots and re-entry. Never reproduce reference panels.'
            if wan else 'Use character views for identity. Apply the resolved styling to the same person. '
            'Never reproduce reference panels.')
    if execution.get('scenes'):
        _, timeline, _ = project_cast_appearance(design, descriptions, duration,
                                                identity_references=identities, asset_objects=asset_objects,
                                                profile_wardrobe=profile_wardrobe)
    if identities and design.get('scenes'):
        bound_wearers = {ident for owners in wearers.values() for ident in owners}
        directed_wardrobe = {state['object'] for state in timeline['states']
                             if state['object'] in profile_wardrobe and state['appearance'].get('clothing')}
        if wan:
            directed_wardrobe.update(state['object'] for state in authored['states'] if state['appearance'].get('clothing'))
            directed_wardrobe.update(automatic_wardrobe or ())
        text_wardrobe = [ident for ident in identities
                         if ident in directed_wardrobe and ident not in bound_wearers]
        if text_wardrobe:
            refs.append('Generate the requested clothing from the scene directions or resolved defaults for '
                        + ', '.join(text_wardrobe) + '; use their character images for face, hair and build only.')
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


def _add_execution_staging(contract, duration, scene_rows, video_reference, entrances, *, opening_only=False):
    if not contract or 'samples' not in contract:
        return
    from ..previs.previs_reference import select_video_direction
    from ..scene.scene_passage import passage_instruction
    data = select_video_direction(contract, duration, video_reference=video_reference)['data']
    execution = contract['execution']
    shots = execution['scenes']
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
        if opening_only:
            if facts:
                row['text'] += '\nOpening placement: ' + '; '.join(facts)
            break
        for track in execution.get('tracks', ()):
            if left <= track['start'] * scale < right and (passage := track.get('passage')):
                facts.append(f"{track['subject']} {passage_instruction(passage)}")
        for action in data['actions']:
            # Authored cues already specify speech; proxy speaking motion cannot add a turn.
            if action.get('action') == 'speak':
                continue
            if isinstance(card, int) and any(entrances.get(action.get(key), card) > card
                                             for key in ('object', 'target')):
                continue
            if action.get('evidence') == 'sampled' and left <= action['time'][0] < right:
                if action.get('motionMode') == 'pass_by' and action.get('target'):
                    facts.append(f"{action['object']} passes beside and beyond {action['target']}")
                    continue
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


def _scene_visual_continuity(block, subjects, camera_shots, gaze_targets, addressees):
    from ..scene.scene_intent import _source_camera_focus, _source_camera_framing

    facts = []
    direction = block['direction']
    framing = _source_camera_framing(direction, inferred_two_shot=True) if camera_shots else None
    focus = _source_camera_focus(direction, block['story'], [
        {**subject, 'label': subject.get('label') or subject['id']} for subject in subjects
    ]) if framing else []
    if framing and len(focus) == 2 and any(
            camera['framing'] == framing and set(focus) <= set(camera['focus']) for camera in camera_shots):
        facts.append(f'Keep {focus[0]} and {focus[1]} together in the {framing} framing while both are in the scene.')
    for actor, targets in gaze_targets.items():
        if len(targets) == 1:
            target = next(iter(targets))
            if target not in addressees.get(actor, ()):
                facts.append(f'{actor} looks toward {target} where consistent with the scene action. '
                             'Follow any directed change of gaze.')
    return _VISUAL_CONTINUITY + ' '.join(facts) if facts else ''


def _event_prompt(sections, *, continuous=False):
    original = '\n\n'.join(row['text'] for row in sections)
    if not continuous:
        return original

    beats = [row for row in sections if re.fullmatch(r'scene_\d+', row.get('name', ''))]
    if not beats:
        return original
    audio = next((row for row in sections if row.get('name') == 'dialogue_audio'), None)
    speech = [line for row in beats for line in row['text'].splitlines() if _SPEECH.match(line)]
    # An untimed or triggered turn needs its original placement beside the
    # action. Relocate only whole speaker lines with an explicit cue window.
    move_speech = bool(audio and speech and all(
        (match := _SPEECH.fullmatch(line)) and match['start'] is not None for line in speech
    ) and not any(
        line.startswith((_EVENT_TRIGGER, _LINE_PERFORMANCE, _CUE_PERFORMANCE, _ADDRESSEE)) or _VISUAL_EVENT.match(line)
        for row in beats for line in row['text'].splitlines()
    ))

    def render(separate_dialogue):
        blocks = []
        for row in sections:
            name, text = row.get('name', ''), row['text']
            if re.fullmatch(r'scene_\d+', name):
                if row is beats[0]:
                    blocks.append('## One continuous sequence of action beats\n'
                                  'Carry posture, gaze, movement, props and surroundings through adjacent beats. '
                                  'Continue the camera move across beats when directed. '
                                  'Honor authored cuts and changes of time or location.')
                    blocks.append('### Action and performance')
                if separate_dialogue:
                    text = '\n'.join(line for line in text.splitlines() if not _SPEECH.fullmatch(line)).strip()
                blocks.append(f"Beat {int(name.removeprefix('scene_')) + 1}\n{text}".rstrip())
            elif name == 'shared_scene_direction':
                blocks.extend(('### Camera, movement and continuity for the same beats', text))
            elif row is audio:
                blocks.append('### Speech across the sequence')
                if separate_dialogue:
                    blocks.append('\n'.join(speech))
                blocks.append(text)
            else:
                blocks.append(text)
        return '\n\n'.join(blocks)

    if move_speech:
        projected = render(True)
        try:
            check_event_speech(original, projected)
            return projected
        except ValueError:
            pass
    return render(False)


def _production_source(story, request):
    latest = request.replace('\r\n', '\n').strip()
    for directed in (True, False):
        stripped = _strip_scenario_echo(latest, scenario_prompt(story, include_direction=directed))
        if stripped != latest:
            return story, stripped
    # The console also permits editing the complete preview in place. Rebind
    # those edits to their cards so superseded lines cannot become extra speech.
    script, _, extra = strip_scenario_intro(latest).partition(ADDITIONAL_REQUIREMENTS)
    title = scenario_banner(story['title'], '')
    if script != latest.partition(ADDITIONAL_REQUIREMENTS)[0] or not title or script.startswith(title + '\n'):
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
            overview = script[:headings[0].start()].removeprefix(title).strip()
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


def _is_line_performance(sentence, identity, aliases):
    if not _SPEECH_DELIVERY_VERB.search(sentence):
        return False
    for label in sorted(aliases, key=len, reverse=True):
        if re.match(re.escape(label) + r'(?:은|는|이|가)?[ \t]+', sentence, re.I):
            return aliases[label] == {identity}
    return False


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


def _event_speaker_aliases(story, cast, contract, bindings=()):
    from ..scene.object_union import authored_cast_labels

    execution = (contract or {}).get('execution') or {}
    cast = [*cast, *execution_speaker_cast(execution.get('subjects', ()), cast,
                                          bindings or (contract or {}).get('bindings', ()))]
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

    # Resolve generic authored speaker roles from execution subjects. An
    # appearance asset can intentionally represent a different role.
    from ..assets.asset_object_bindings import character_role_terms

    subjects = {row['id']: row for row in ((contract or {}).get('execution') or {}).get('subjects', ())}
    for gender, terms in (
        ('female', ('여', '여자', '여성', '여자가', '여성이', '여자는', '여성은', 'female', 'woman', 'girl')),
        ('male', ('남', '남자', '남성', '남자가', '남성이', '남자는', '남성은', 'male', 'man', 'boy')),
    ):
        identities = set()
        for actor in cast:
            for object_id in actor.get('source_object_ids', ()):
                roles = character_role_terms(object_id + ' ' + (subjects.get(object_id, {}).get('label') or ''))
                if roles & {'male', 'female'} == {gender}:
                    identities.add(actor['character_id'])
        if identities:
            for term in terms:
                speaker_aliases[term] = identities
    return cast, speaker_aliases


def _check_speaker_ambiguity(label, index, aliases, cast, job_id):
    candidates = aliases.get(_speaker_key(label), ())
    if len(candidates) < 2:
        return
    actors = {actor['character_id']: actor for actor in cast}
    details = ', '.join(
        (actors[ident].get('label') or ident) + ' (' +
        ', '.join(actors[ident].get('source_object_ids', ()) or [ident]) + ')'
        for ident in sorted(candidates) if ident in actors
    )
    logging.getLogger('uvicorn.error').warning(
        '[cast-preflight] 작업 %s · 씬 %s · 화자 %s · 후보 %s',
        job_id, index + 1, label, details)
    raise VideoError(f'씬 {index+1}의 화자 {label}에 여러 배역이 연결되어 있습니다. 후보 {details}')


def validate_event_cast(options, contract, cast, assets, *, job_id=None, text_requirements=()):
    """Check registered cast and scripted speaker identity before generating media."""
    from ..assets.asset_object_bindings import character_gender, registered_character_gender

    subjects = {row['id']: row for row in ((contract or {}).get('execution') or {}).get('subjects', ())}
    by_asset = {asset['id']: asset for asset in assets}
    for actor in cast:
        for object_id in actor.get('source_object_ids', ()):
            subject = subjects.get(object_id)
            if not subject or subject.get('kind') != 'human':
                continue
            role = character_gender(object_id + ' ' + (subject.get('label') or ''))
            if not role:
                continue
            for ref in actor.get('asset_refs', ()):
                asset = by_asset.get(ref['asset_id'], {})
                if asset.get('explicitCastingObjectId') == object_id:
                    continue
                asset_role = registered_character_gender(asset, panel='bbox' in ref, panel_label=ref.get('label'))
                if asset_role and role != asset_role:
                    label = ref.get('label') if 'bbox' in ref else asset.get('label')
                    role_label = subject.get('label') or object_id
                    asset_label = label or asset.get('name') or ref['asset_id']
                    logging.getLogger('uvicorn.error').warning(
                        '[cast-preflight] 작업 %s · 배역과 에셋 충돌 · %s (%s) · %s',
                        job_id, role_label, object_id, asset_label)
                    raise VideoError(f'배역 {role_label}에 연결된 캐릭터 에셋 {asset_label}의 역할이 일치하지 않습니다.')
    story, _ = _production_source(options['scenarioDirection'], options.get('prompt', ''))
    cast, aliases = _event_speaker_aliases(story, cast, contract)
    for index, scene in enumerate(story['scenes']):
        body = scene['prompt'].replace('\r\n', '\n').strip()
        if shared := _SHARED.search(mask_dialogue(body)):
            body = body[:shared.start()]
        voice_body, _, _ = project_text_channels(body, text_requirements)
        for match in _marked_speech(voice_body, aliases):
            _check_speaker_ambiguity(match['speaker'].strip(), index, aliases, cast, job_id)


def build_event_delivery(options, contract=None, *, provider, mode, spatial_input='references',
                         assets=(), guides=(), cast=(), presentation='', asset_bindings=(), job_id=None,
                         text_requirements=(), continuous_sequence=False, automatic_wardrobe=None,
                         wardrobe_bindings=None):
    story, latest = _production_source(options['scenarioDirection'], options.get('prompt', ''))
    spatial_shots = (contract or {}).get('shotAuthority') == 'resolved_spatial_shots'
    reference_cast = cast
    cast, speaker_aliases = _event_speaker_aliases(story, cast, contract, asset_bindings)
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
    from ..previs.previs_reference import required_locomotion_direction
    add('required_locomotion', required_locomotion_direction(contract, duration))

    scripted_only = (options.get('voiceEnabled', True)
                     and not (options.get('musicEnabled') or options.get('audioMode') == 'bgm'
                              or options.get('voiceClips') or options.get('audioAssets')
                              or is_music_performance(options.get('prompt', ''))))
    dialogue_only = provider == 'wan' and scripted_only
    if provider == 'wan':
        add('timing', f'Output {duration:g}s. ' + _WAN_SEQUENCE_PACING)
        add('output_policy', 'No unrequested captions.')
        add('acting_policy', _WAN_ACTING)
        from ..layout.vehicle_motion import driving_direction
        driving_source = '\n'.join(scene['prompt'] for scene in story['scenes'])
        add('vehicle_motion', driving_direction(driving_source + '\n' + (latest or '')))
    else:
        add('timing', f'Output {duration:g}s. Pace actions and camera transitions naturally. '
            'Honor explicitly requested times, overlaps, silences and event order.')
        add('output_policy', 'No unrequested captions.' if scripted_only else
            'Only scripted words may be voiced, once per scripted occurrence, by their assigned speaker. '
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
            _check_speaker_ambiguity(label, index, speaker_aliases, cast, job_id)
            aliases = resolve_speaker_labels(key, speaker_aliases)
            matched = speaker_aliases[aliases[0]] if len(aliases) == 1 else evidenced_speakers.get(match[0].lstrip(), ())
            identity = next(iter(matched)) if len(matched) == 1 else None
            who = identity if identity in cast_by_id else label
            cue = {'text': match['plain'] if match['plain'] is not None else match['curly'],
                   'speakers': [who], 'sourceCard': index}
            # An explicit speech requirement can bind a quoted turn whose raw
            # label also contains preceding action. Keep that prose in the scene.
            source_label = label
            if dialogue_only and identity and not aliases:
                label = re.split(r'(?<=[.!?。！？])[ \t]+', label)[-1]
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
                raw = match[0].lstrip()
                offset = source_body.find(raw, search_start)
                if offset >= 0:
                    search_start = offset + len(raw)
                    if match['start'] is None:
                        speech_spans.setdefault(index, []).append((offset + len(label), cue))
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
                if source_label != label:
                    offset += len(source_label) - len(label)
                objects = cast_by_id.get(identity, {}).get('source_object_ids', ())
                if len(objects) == 1:
                    anchor = None
                    preceding = source_body[:offset].rstrip(' \t')
                    line = preceding.removesuffix('\n').rsplit('\n', 1)[-1].strip()
                    if (line.endswith(('.', '。', '!', '?'))
                            and not line.startswith(('#', '(', '[')) and not _SPEECH.match(line)):
                        sentence = re.split(r'(?<=[.!?。])\s+', line)[-1]
                        if len(sentence) <= 200 and not re.search(r'[«»"“”]', sentence):
                            anchor = source_body.rfind(sentence, 0, offset)
                            if body[anchor:anchor + len(sentence)] == sentence:
                                if _is_line_performance(sentence, identity, speaker_aliases):
                                    cue['performanceContext'] = sentence
                                elif dialogue_only and 'start' not in cue and _EXPLICIT_AFTER_CLAUSE.search(sentence):
                                    cue['afterEvent'] = sentence
                                    cue['afterEventId'] = f'E{len(cues)}'
                    speech_spans.setdefault(index, []).append((offset, search_start, cue, objects[0], spoken, anchor))
        direction = scene.get('direction', '').strip()
        if spatial_shots:
            from ..scene.shot_policy import source_shot_constraints

            # Camera clauses already encoded in the approved shot contract are
            # projected once. Keep adjacent action and performance clauses.
            card_source = f"## 씬 1. Shot\n{body}\n\n씬 연출:\n{direction}"
            consumed = {quote for key, (_, quote) in source_shot_constraints({"story": card_source}).get(0, {}).items()
                        if key in ("framing", "relativeView") and re.match(r"^(?:카메라|camera)", quote, re.I)
                        and not re.search(r"함께|같이|배경|이동|전환|from|into|toward|with", quote, re.I)}
            for quote in sorted(consumed, key=len, reverse=True):
                direction = re.sub(re.escape(quote) + r'(?:[.!?。]\s*|$)', '', direction, count=1).strip()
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
    if movie_context := options.get('movieProductionContext'):
        from ..movie_production import movie_continuity_direction
        add('movie_continuity', movie_continuity_direction(movie_context))
    if latest and latest not in [row['text'] for row in sections]:
        add('latest_request', 'Additional user direction (takes precedence):\n' + latest)
    images_sent = mode not in ('spatial', 'spatial_motion') or spatial_input == 'references'
    selection = {}
    refs, appearance = _event_references(story, latest or scenario_prompt(story, include_direction=True),
        contract, assets, images_sent, reference_cast, asset_bindings or (contract or {}).get('bindings', ()), duration,
        wan=provider == 'wan', job_id=job_id, selection=selection, automatic_wardrobe=automatic_wardrobe,
        movie_context=movie_context, wardrobe_bindings=wardrobe_bindings)
    entrances = event_opening_entrances(story, latest, contract) if provider == 'wan' else {}
    if provider == 'wan':
        refs = [_EVENT_BACKGROUND if line == BACKGROUND_REBUILD_RULES else line for line in refs]
    if mode in ('video', 'spatial_motion'):
        if provider == 'wan':
            refs.append(_EVENT_MP4)
            if _EVENT_BACKGROUND not in refs and BACKGROUND_LAYOUT_RULES not in refs:
                refs.append('Keep the authored setting and layout until a requested change.')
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
    if wan:
        from ..previs.previs_reference import shared_scene_direction
        if spatial_shots:
            add('shot_authority', 'Follow the approved Scene plan camera for focus, framing, viewing path and shot timing. '
                'Continuous transitions preserve the established camera motion. Cut only where the plan specifies a cut. '
                'Camera view and performer gaze are independent.')
        add('shared_scene_direction', shared_scene_direction(contract, duration, visual_speech=True))
    _add_execution_staging(contract, duration,
                           {key: row for key, row in scene_rows.items() if key.startswith('scene_')},
                           mode in ('video', 'spatial_motion'), entrances, opening_only=wan)
    if guides and spatial_input == 'first_frame':
        refs.append('Start from the supplied composition and retain the resolved identity and wardrobe for each scene.'
                    if wan else 'Begin with the supplied first frame. Keep each person and their assigned clothing '
                    'from that frame consistent throughout the video, subject to explicit timed changes.')
    elif guides:
        if provider == 'wan' and images_sent:
            opening_index = len(selection['indices']) + 1
            refs.append(f'Image {opening_index}: opening composition reference for visibility, placement and framing only. Use the resolved wardrobe for clothing.')
            if mode not in ('video', 'spatial_motion') and not any(
                line in refs for line in (_EVENT_BACKGROUND, BACKGROUND_LAYOUT_RULES)
            ):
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
            if dialogue_only and continuous_sequence:
                if voice:
                    voices[identity] = f'{objects[0]} voice: {voice}'
            else:
                owners = '; '.join(f'{label} is the on-screen character {objects[0]}' for label in labels)
                voices[identity] = owners + (f'. Voice profile: {voice}' if voice else '.')
        elif voice:
            voices[identity] = f"{', '.join(labels)}: {voice}"
    if provider != 'wan':
        add('voices', '\n'.join(voices.values()))
    if provider == 'wan' and options.get('voiceClips'):
        _apply_audio_clip_times(cues, options['voiceClips'], duration)
    dialogue_windows = None
    untimed = {id(cue) for cue in cues if 'start' not in cue}
    if scripted_only:
        _fill_dialogue_times(cues, contract, cast, duration)
        dialogue_windows = _cue_windows(cues)
    if provider != 'wan' and scripted_only:
        for card, block in enumerate(scene_blocks):
            source = block['story']
            rendered = source
            projected = set()
            for offset, cue in reversed(speech_spans.get(card, ())):
                if 'start' in cue:
                    rendered = rendered[:offset].rstrip() + f" ({cue['start']:g}–{cue['end']:g}s)" + rendered[offset:]
                    projected.add(id(cue))
            row = scene_rows[f'scene_{card}']
            if rendered != source:
                block['deliveryStory'] = rendered
                row['text'] = row['text'].replace(source, rendered, 1)
            numbered = enumerate((cue for cue in cues if cue['sourceCard'] == card), 1)
            times = [f"line {index} at {cue['start']:g}–{cue['end']:g}s" for index, cue in numbered
                     if id(cue) in untimed and id(cue) not in projected and 'start' in cue]
            if times:
                row['text'] += '\nDialogue timing, global clock: ' + '; '.join(times) + '.'
        add('silence', dialogue_gap_rule(dialogue_gaps(dialogue_windows, 0, duration)))
    if dialogue_only:
        add('dialogue_audio', '\n'.join([_dialogue_audio_text(dialogue_windows), *voices.values()]))
    elif provider == 'wan':
        audio = [video_audio_rule(provider, options), *voices.values()]
        if cues and options.get('voiceEnabled', True) and not options.get('voiceClips'):
            audio.append(_WAN_SCRIPTED_AUDIO)
            if not is_music_performance(options.get('prompt', '')):
                audio.append(_WAN_SPOKEN_CUE_AUDIO)
        add('audio', '\n'.join(audio))
    elif scripted_only:
        add('audio', 'Assigned speakers say each exact cue once in-window. Honor delivery and lip sync. Directions '
            'stay silent. Rest mouths outside cues except for directed wordless actions. Keep voices clear. '
            'Use only requested wordless sounds, ambience, music and effects at directed levels.')
    else:
        add('audio', video_audio_rule(provider, options))
    if wan and len({speaker for cue in cues for speaker in cue['speakers']}) > 1 and options.get('voiceEnabled', True):
        add('voice_identity', _DISTINCT_VOICES)
    if wan:
        execution = (contract or {}).get('execution') or {}
        subjects = execution.get('subjects', ())
        subject_ids = {subject['id'] for subject in subjects}
        people = {subject['id'] for subject in subjects if subject['kind'] == 'human'}
        gaze, addresses, cameras = {}, {}, {}
        for track in execution.get('tracks', ()):
            card, actor, target = track.get('sourceCard'), track['subject'], track.get('target')
            if actor in people and track['action'] == 'speak':
                addresses.setdefault(card, {}).setdefault(actor, set()).add(target if target in people - {actor} else None)
            if actor in people and track.get('channel') == 'gaze' and target in subject_ids - {actor}:
                gaze.setdefault(card, {}).setdefault(actor, set()).add(target)
        shots = execution.get('scenes', ())
        for index, shot in enumerate(shots):
            if camera := shot.get('camera'):
                card = shot.get('sourceCard', index if len(shots) == len(scene_blocks) else None)
                cameras.setdefault(card, []).append(camera)
        has_visual_direction = False
        for card, block in enumerate(scene_blocks):
            card_addresses = addresses.get(card, {})
            row = scene_rows[f'scene_{card}']
            if continuity := _scene_visual_continuity(
                    block, subjects, cameras.get(card, ()), gaze.get(card, {}), card_addresses):
                block['visualContinuity'] = continuity
                row['text'] += '\n' + continuity
                has_visual_direction = True
            pan_corrections = []
            for issue in (contract or {}).get('deferred', ()):
                if issue.get('sourceCard') != card or issue.get('reason') not in (
                        'pan_motion_unobserved', 'pan_target_unreached'):
                    continue
                starts, target = issue.get('subjects') or (), issue.get('target')
                move = (f'Pan continuously from {starts[0]} to {target} as directed.'
                        if len(starts) == 1 and target else 'Perform the continuous pan specified in this scene.')
                interval = issue.get('time')
                if interval and (contract or {}).get('duration'):
                    scale = duration / contract['duration']
                    interval = [t * scale for t in interval]
                correction = {'line': _CAMERA_CORRECTION + move
                              + ' For this scene use the authored camera move instead of the reference camera. '
                                'Keep a single continuous shot through the pan, with no cut or sudden reframing. '
                                'Use the reference for layout and preserve camera direction in other scenes.',
                              'time': interval}
                if correction not in pan_corrections:
                    pan_corrections.append(correction)
            if pan_corrections:
                row['text'] += '\n' + '\n'.join(dict.fromkeys(item['line'] for item in pan_corrections))
                block['cameraCorrections'] = pan_corrections
            if not options.get('voiceEnabled', True):
                continue
            source = block['story']
            rendered = source
            projected = set()
            edits = []
            for left, right, cue, subject, spoken, anchor in speech_spans.get(card, ()):
                actor = subject
                trigger = ''
                if 'start' in cue:
                    left_sec, right_sec = (str(cue[key]).removesuffix('.0') for key in ('start', 'end'))
                    subject += f' ({left_sec}–{right_sec}s)'
                if cue.get('performanceContext'):
                    prefix = '\n' if anchor and source[anchor - 1] != '\n' else ''
                    edits.append((anchor, anchor, f'{prefix}{_LINE_PERFORMANCE}({actor}): '))
                elif event_id := cue.get('afterEventId'):
                    prefix = '\n' if anchor and source[anchor - 1] != '\n' else ''
                    edits.append((anchor, anchor, f'{prefix}Visual event {event_id}: '))
                    trigger = f'{_EVENT_TRIGGER}event {event_id}\n'
                targets = card_addresses.get(actor, ())
                if len(targets) == 1 and (target := next(iter(targets))):
                    trigger = f'{_ADDRESSEE}{actor} addresses {target}.\n' + trigger
                    has_visual_direction = True
                if continuous_sequence and cue.get('delivery'):
                    # The parser has already identified the bracketed suffix on this bound turn.
                    spoken = spoken[:-(len(cue['delivery']) + 2)].rstrip()
                    spoken += f"\n{_CUE_PERFORMANCE}{cue['delivery']}"
                prefix = '\n' if left and source[left - 1] != '\n' else ''
                separator = re.match(r'[ \t]*[.。]?[ \t]*', source[right:])
                right += separator.end()
                suffix = '\n' if right < len(source) and source[right] != '\n' else ''
                edits.append((left, right, f'{prefix}{trigger}{subject}: {spoken}{suffix}'))
                projected.add(id(cue))
            for left, right, replacement in sorted(edits, reverse=True):
                rendered = rendered[:left] + replacement + rendered[right:]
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
        if has_visual_direction:
            add('gaze_policy', _GAZE_POLICY)
    add('presentation', presentation)
    voice_cast, bindings, warnings = _voice_contract(cues, cast, duration)
    record = {'sceneBlocks': scene_blocks, 'eventVoiceCast': voice_cast, 'vocalVoiceBindings': bindings, 'timingMode': 'event', 'sourceContractSha256': (contract or {}).get('sha256'),
              'duration': duration,
              'referenceAssetIndices': selection['indices'],
              'wardrobeBindings': selection['wardrobeBindings'],
              'appearanceTimeline': appearance, 'sections': sections,
              'prompt': _event_prompt(sections, continuous=wan and continuous_sequence), 'vocalCueContract': cues,
               'diagnostics': {'timingWarnings': warnings, 'timingMode': 'event', 'requiredSceneCount': len(story['scenes']),
                               'scenePlanSpeech': 'cues_only',
                               'previsSpeechConflicts': _previs_speech_conflicts(contract, cues, cast, duration),
                               'voiceSource': 'reference_audio_requested' if options.get('audioAssets') or options.get('voiceClips')
                               else 'text_profile' if voices else 'no_assigned_profile',
                              **({'wanCompact': True, 'wanReferenceAppearance': True} if wan else {}),
                              **({'continuousSequence': True} if wan and continuous_sequence else {}),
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


def check_event_speech(expected, prompt, *, repair=False):
    """Compare the ordered serialized speech and cue conditions, independently of visual prose."""
    def is_speech(line):
        return bool(_SPEECH.match(line) or line == _WAN_SPOKEN_CUE_AUDIO
                    or line.startswith((_EVENT_TRIGGER, _LINE_PERFORMANCE, _CUE_PERFORMANCE,
                                        'Dialogue timing, global clock:')))

    def signature(lines):
        cues = []
        for index, line in enumerate(lines):
            if line.startswith(_EVENT_TRIGGER):
                cues.append((line, bool(index + 1 < len(lines) and _SPEECH.match(lines[index + 1]))))
            elif line.startswith(_CUE_PERFORMANCE):
                cues.append((line, bool(index and _SPEECH.fullmatch(lines[index - 1]))))
            elif is_speech(line) or _VISUAL_EVENT.match(line):
                cues.append(line)
        return cues

    def outside_quotes(lines):
        return Counter(
            plain or curly for line in lines if not is_speech(line)
            for plain, curly in _QUOTED_TEXT.findall(line) if (plain or curly) in assigned_text
        )

    expected_lines, actual_lines = expected.splitlines(), prompt.splitlines()
    assigned_text = {
        match['plain'] if match['plain'] is not None else match['curly']
        for line in expected_lines if (match := _SPEECH.match(line))
    }
    wanted = signature(expected_lines)
    expected_quotes = outside_quotes(expected_lines)

    def matches_expected(lines):
        return signature(lines) == wanted and not (outside_quotes(lines) - expected_quotes)

    if matches_expected(actual_lines):
        return prompt, False
    if repair:
        from difflib import SequenceMatcher
        result = []
        for tag, start, end, left, right in SequenceMatcher(None, expected_lines, actual_lines, autojunk=False).get_opcodes():
            actual = actual_lines[left:right]
            if tag == 'equal':
                result.extend(actual)
                continue
            expected_block = expected_lines[start:end]
            missing = [line for line in expected_block if is_speech(line)]
            visuals = [line for line in actual if not is_speech(line)]
            if missing and (len(missing) != len(expected_block) or any(line.strip() for line in visuals)):
                break  # No unambiguous insertion point without changing visual direction.
            result.extend(missing)
            result.extend(visuals)
        else:
            if matches_expected(result):
                return '\n'.join(result), True
    raise ValueError('WAN 제출문의 발화 원문·화자·횟수·시간 또는 사건 조건이 확정 큐와 다릅니다.')


def check_event_visual_direction(expected, prompt):
    from .wan_scene_plan import verify_wan_scene_plan

    verify_wan_scene_plan(expected, prompt)

    def visual_lines(value):
        return [line for line in value.splitlines()
                if line.startswith((_VISUAL_CONTINUITY, _ADDRESSEE, _CAMERA_CORRECTION))
                or line in (_GAZE_POLICY, _WAN_ACTING)]

    if visual_lines(expected) != visual_lines(prompt):
        raise ValueError('WAN 제출문의 인물 연기·시선·대화 상대·구도 지시가 확정 연출과 다릅니다.')


def verify_event_delivery(contract, record, prompt, *, submission=False):
    body = {key: value for key, value in record.items() if key != 'sha256'}
    if (record['sourceContractSha256'] != (contract or {}).get('sha256')
            or hashlib.sha256(_contract_json(body).encode()).hexdigest() != record['sha256']
            or _event_prompt(record['sections'], continuous=record['diagnostics'].get('continuousSequence', False))
            != record['prompt'] or (not submission and record['prompt'] != prompt)):
        raise ValueError('확정된 사건 순서, 대사 또는 연출과 최종 프롬프트가 다릅니다.')
    if submission:
        check_event_speech(record['prompt'], prompt)
        check_event_visual_direction(record['prompt'], prompt)
        travel = next((row['text'] for row in record['sections'] if row['name'] == 'required_locomotion'), '')
        if travel and prompt.count(travel) != 1:
            raise ValueError('최종 프롬프트의 필수 이동 또는 시간 정보가 변경됐습니다.')
    validate_vocal_contract(record['eventVoiceCast'], {
        'bindings': record['vocalVoiceBindings'], 'cues': record['vocalCueContract']})
    if record['diagnostics'].get('scenePlanSpeech') == 'cues_only':
        if 'dialogueAudioWindows' in record and record['dialogueAudioWindows'] != _cue_windows(record['vocalCueContract']):
            raise ValueError('확정 대사 큐와 발화 허용 구간이 다릅니다.')
        if record['diagnostics'].get('wanCompact'):
            from ..previs.previs_reference import shared_scene_direction

            plan = shared_scene_direction(contract, record['duration'], visual_speech=True)
            stored = next((row['text'] for row in record['sections'] if row['name'] == 'shared_scene_direction'), '')
            if plan != stored:
                raise ValueError('Scene plan이 확정 발화 큐와 분리된 연출 계약과 다릅니다.')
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
            if block.get('visualContinuity'):
                groups = [group + '\n' + block['visualContinuity'] for group in groups]
        for window, group in zip(ordered, groups, strict=True):
            for match in _SPEECH.finditer(group):
                if match['start'] and not window[0] <= float(match['start']) < float(match['end']) <= window[1]:
                    raise VideoError('요청한 발화가 구간 경계를 가로지릅니다. 씬 경계 또는 발화 시간을 확인하세요.')
            if window == (start, end):
                if len(ordered) > 1:
                    corrections = [item['line'] for item in block.get('cameraCorrections', ())
                                   if not item['time'] or item['time'][0] < end and start < item['time'][1]]
                    if corrections:
                        group += '\n' + '\n'.join(dict.fromkeys(corrections))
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
        elif row['name'] == 'shared_scene_direction':
            from ..previs.previs_reference import shared_scene_direction
            rows.append({'name': row['name'], 'text': shared_scene_direction(
                contract, duration, start, end, visual_speech=delivery['diagnostics'].get('scenePlanSpeech') == 'cues_only')})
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
        elif row['name'] == 'required_locomotion':
            from ..previs.previs_reference import required_locomotion_direction
            if text := required_locomotion_direction(contract, duration, (start, end)):
                rows.append({'name': row['name'], 'text': text})
        elif row['name'].startswith('scene_'):
            if row['name'] in local:
                rows.append({'name': row['name'], 'text': local[row['name']]})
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
            rows.append({'name': row['name'], 'text': '\n'.join([_dialogue_audio_text(ranges, clip=True), *lines])})
        else:
            rows.append(row)
    return _event_prompt(rows, continuous=delivery['diagnostics'].get('continuousSequence', False))
