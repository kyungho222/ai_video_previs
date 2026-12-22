"""Single provider-neutral policy; video_prompt re-exports legacy names."""
import re

from ..assets.character_asset_policy import SINGLE_CHARACTER_RULE
from ..audio.audio_policy import CONVERSATIONAL_VOICE_RULES, VOICE_CONTENT_RULES, VOICE_PERFORMANCE_RULES

PREVIS_RULES = 'PREVIS: Preserve camera path, viewpoint, shot size, speed, timing, character root positions, routes, formation and major event order. Reconstruct detailed articulation naturally; proxy poses are not performance. Latest user edits win.'

CAMERA_GUIDE_RULES = 'Camera/staging markers define camera and body paths only. Rebuild complete characters and props from assets and scene text; never copy marker shapes or limb poses.'

INDEPENDENT_REACTION_RULES = 'Characters react independently and causally. Preserve explicit synchronization, stillness and event counts; never repeat an action without a request.'

BACKGROUND_USE = 'partial location reference for the depicted area, architecture and fixed objects'
BACKGROUND_WIDE_USE = 'expanded location reference'
BACKGROUND_FULL_USE = 'location layout authority for the depicted architecture and furniture arrangement'
BACKGROUND_ASSET_STAGING_RULE = (
    'Preserve the background asset’s visible architecture and furniture arrangement in world space. '
    'When previs positions conflict with that layout, reposition actors, separate story props and camera within the space. '
    'Keep authored actions, contacts, viewpoint intent and timing. Extend only newly revealed areas as the same connected space.'
)
BACKGROUND_LAYOUT_RULES = (
    'Keep visible architecture, landmarks and fixed furniture placement across shots. '
    'During camera movement, move the viewpoint through the same fixed room geometry with natural parallax. '
    'Honor directed cuts and location changes; avoid morphing or sliding layouts in a continuous shot.'
)


def background_reference_use(asset):
    return BACKGROUND_USE if asset.get('backgroundCoverage') == 'partial' else BACKGROUND_FULL_USE

BACKGROUND_EXPANSION_RULE = (
    'For partial location references, use the depicted area as one part of the location. Extend beyond the image edges into the same physical space '
    'and compose each shot from its requested camera viewpoint.'
)
BACKGROUND_REBUILD_RULES = (
    BACKGROUND_EXPANSION_RULE + ' ' + BACKGROUND_ASSET_STAGING_RULE + ' '
    'During camera movement, move the viewpoint through the same fixed room geometry and use natural parallax. '
    'Keep walls, windows, doors and furniture fixed in world space. Preserve requested cuts and location changes. '
    'Within an uninterrupted shot, avoid dissolving, morphing or sliding between different room layouts.'
)


def submitted_unreferenced_objects(prompt):
    objects = dict(re.findall(r'^Unreferenced object ([\w-]+): (.+)\.$', prompt, re.MULTILINE))
    for group in re.findall(r'^Props without image refs:\n((?:[\w-]+: [^\n]+\.(?:\n|$))+)', prompt, re.MULTILINE):
        objects.update(re.findall(r'^([\w-]+): (.+)\.$', group, re.MULTILINE))
    return objects


WAN_UNLINKED_OBJECT_RULE = (
    'The following objects have no dedicated asset. Reuse a matching object already in the background '
    'when it can serve the authored role and placement; otherwise create it from the story. '
    'Count reused objects toward the authored total. Never add a duplicate. '
    'Keep authored count, placement, visibility and timing; preserve all other assigned references.'
)
WAN_UNLINKED_OBJECT_COMPACT_RULE = (
    'Reuse a matching background object for each role and position; generate only what is missing. '
    'Count reused objects toward the authored total. Never add a duplicate. '
    'Preserve placement, visibility, timing and assigned references.'
)


def wan_unlinked_object_directions(subjects, linked, assets, bindings, *, compact=False):
    """Give only existing scene subjects without an assigned visual asset an authored appearance."""
    from ..assets.asset_roles import canonical_asset_role

    linked = set(linked)
    visuals = [a for a in assets if canonical_asset_role(a.get('role')) in ('character', 'object')]
    visual_ids = {a['id'] for a in visuals if a.get('id')}
    linked.update(b.get('objectId') for b in bindings if b.get('assetId') in visual_ids)
    for asset in visuals:
        linked.add(asset.get('sourceObjectId'))
        linked.update(asset.get('sourceObjectIds') or ())
    missing = [s for s in subjects if s.get('id') and s['id'] not in linked and s.get('kind') != 'human']
    if not missing:
        return []
    policy = WAN_UNLINKED_OBJECT_COMPACT_RULE if compact else WAN_UNLINKED_OBJECT_RULE
    return [policy, *(f"Unreferenced object {s['id']}: {s.get('label') or s['id']}." for s in missing)]


BACKGROUND_REFERENCE_RULES = 'BACKGROUND REFERENCE: ' + BACKGROUND_LAYOUT_RULES

ASSET_AUTHORITY_RULES = 'CHARACTER REFERENCES: Linked assets define face, apparent age, gender and other physical traits over story labels and previs proxies. Apply resolved styling at their stated times. Default personas yield to the requested role and acting. Unbound roles follow prompt appearance. Follow user direction for actions, speech, timing, props and camera. Preserve current appearance across cuts.' + ' ' + BACKGROUND_REFERENCE_RULES

NON_CHARACTER_ASSET_PRIORITY_RULES = (
    'Non-character assets take priority where an assigned asset and the brief specify the same attribute. '
    'Use matching prop or other non-character assets for their type, appearance and materials. '
    + BACKGROUND_LAYOUT_RULES + ' '
    'Use the brief for unassigned objects, actions, camera and timing. Preserve the image composition only '
    'when explicitly requested.'
)
ASSET_DELIVERY_AUTHORITY_RULES = ASSET_AUTHORITY_RULES.replace(BACKGROUND_REFERENCE_RULES, NON_CHARACTER_ASSET_PRIORITY_RULES)

ASSET_REBUILD_BASE_RULES = 'Replace proxy characters and props completely with their matching assets. Keep identity, object count and resolved appearance through all viewpoints; no mixed proxy shapes.'
ASSET_REBUILD_RULES = ASSET_REBUILD_BASE_RULES
ASSET_REBUILD_RULES += ' '+SINGLE_CHARACTER_RULE
ASSET_REBUILD_RULES += ' '+ASSET_AUTHORITY_RULES

CONTINUITY_RULES = 'Maintain connected space, persistent objects, contact states, travel direction and camera momentum across action beats. Reach the final composition through continuous motion, not a pose reset or abrupt snap. Honor explicit cuts/time jumps.'

SCREEN_TEXT_RULE = ('No subtitles, captions or dialogue overlays unless explicitly requested. '
                    'Preserve requested text and existing in-scene signage.')
MOTION_RULES = 'GENERATION: Latest permitted user requirements win. Use asset-defined identity, materials and style; preserve explicit animation styles. Keep every body connected with consistent limb count, anatomy and proportions. Coordinate head, torso, pelvis and limbs during turns and occlusion. Generate natural weight transfer, foot support, hand/object contact, anticipation and follow-through around the established root paths. Preserve required actions, targets, facing, event counts and timing. Do not invent people, objects, plot events or text. Reference sheets are not scene objects. ' + SCREEN_TEXT_RULE

SPEECH_LANGUAGE_BASE_RULES = "VOICE/AUDIO: Generate only requested voices; singing alone does not authorize backing music. Add music/effects only when requested; preserve silence and supplied audio. Explicit speaker language wins; otherwise cartoon/stylized and explicitly East Asian characters use Korean, explicitly foreign/non-East-Asian humans English, unspecified Korean. Never infer nationality from appearance. Assign persistent distinct voices and lip sync to named speakers. Preserve user-specified dialogue and lyrics verbatim, with their speakers, timing and order. Translate only under applicable language instructions when compatible with wording constraints; conflicting exact-wording and translation requests remain unresolved, never silently rewrite them. Requested music defaults to fitting Korean style unless specified otherwise."
SPEECH_LANGUAGE_RULES = "\n".join((SPEECH_LANGUAGE_BASE_RULES, VOICE_CONTENT_RULES,
                                   VOICE_PERFORMANCE_RULES, CONVERSATIONAL_VOICE_RULES))

PREVIS_VIDEO_EDIT_RULES = (
    'Edit the supplied reference_video into the finished video. Preserve its existing shot sequence, '
    'actor/object count, identity bindings, root paths, event timing, contacts and camera motion/cuts. '
    'Replace blocking-proxy appearance using the registered assets; improve expression, fine articulation, '
    'lighting and requested audio. Do not generate a new storyboard or replace the confirmed staging.'
)

WAN_LEGACY_MP4_STAGING_USE = 'spatial_camera_video_edit'
WAN_CAMERA_ONLY_MP4_USE = 'camera_reference_with_loose_staging'
WAN_CAMERA_ACTION_MP4_USE = 'camera_and_action_reference_with_loose_staging'
WAN_CONTEXTUAL_MP4_USE = 'contextual_previs_reference'
WAN_MP4_STAGING_USE = 'camera_layout_paths_reference'
_WAN_MP4_STAGING_RULE_V1 = (
    'Use Video 1 only for camera angles, framing, movement, cuts and cut timing, spatial layout, actor and prop '
    'positions, and travel paths. Follow the text for actions, posture, gestures, interactions, expressions and '
    'action timing. Explicit user directions override conflicting reference details and supply camera direction '
    'missing from the video. Never copy proxy joint motion or mannequin appearance.'
)
WAN_MP4_REFERENCE_POLICY_VERSION = 5
_WAN_MP4_STAGING_RULE_V2 = (
    'Use Video 1 as the primary reference for camera angles, framing, camera distance, moves, zooms, cuts and '
    'cut timing; relative positions, directions and distances; and actor and object routes, including start and '
    'end points. Use it as secondary evidence for basic posture, posture transitions and physical relationships '
    'such as support, contact and possession. Follow the text for acting, intended transitions, interactions, '
    'gestures, expression, gaze, vocal performance, action timing, effects and style. Use linked visual assets '
    'for appearance, wardrobe, environment, object design and materials. Explicit user directions override '
    'conflicting reference details and supply camera direction missing from the video. Do not copy proxy joint '
    'motion, voices or appearance.'
)


_WAN_MP4_STAGING_RULE_V3 = (
    'Follow the latest user request as the primary direction for the entire video, including camera, staging, '
    'actions and timing. Use Video 1 only as an optional visual reference for rough framing, spatial layout '
    'and travel direction where consistent with the request. Reconstruct missing or conflicting shots, '
    'movement, poses, contacts and props from the text with natural continuity. Use linked assets for '
    'appearance and style. Respect assigned dialogue and audio rules. Do not copy proxy motion, voices or appearance.'
)


_WAN_MP4_STAGING_RULE_V4 = (
    'Video 1: framing, camera moves, layout, paths and verified support/contact. '
    'Follow verified major actions, their order and simultaneous reactions. '
    'Use the authored scene for missing or conflicting details and natural performance. '
    'Use linked assets for appearance. Omit proxy appearance, scenery and marks.'
)


WAN_MP4_STAGING_RULE = (
    'Video 1: framing, camera moves, layout, paths and verified support/contact. '
    'Use it to stage camera and movement within the scene plan. Follow authored intent, event order, '
    'simultaneous reactions and state continuity across shots. Use linked assets for appearance. '
    'Omit proxy appearance, scenery and marks.'
)


WAN_CAMERA_STAGING_CAST_RULE = (
    'Video 1 may show scenery without performers. Use the written staging, timing and '
    'cast references to place and move each performer. Keep the scene populated as requested.'
)
WAN_SHOT_BOUNDARY_RULE = (
    'Only requested performers may appear on stage; do not add a band, backing singers or extras. '
    'Honor each requested framing change at its scene boundary. When the shot continues, ease from '
    'the preceding framing without a sudden zoom jump; preserve explicit cuts.'
)


def wan_mp4_reference_rule(delivery):
    version = delivery.get('referencePolicyVersion', 1)
    if version == 1:
        return _WAN_MP4_STAGING_RULE_V1
    if version == 2:
        return _WAN_MP4_STAGING_RULE_V2
    if version == 3:
        return _WAN_MP4_STAGING_RULE_V3
    if version == 4:
        return _WAN_MP4_STAGING_RULE_V4
    if version == WAN_MP4_REFERENCE_POLICY_VERSION:
        return WAN_MP4_STAGING_RULE
    raise ValueError('지원하지 않는 WAN 참조 정책 버전입니다.')


WAN_ASSET_RULE = (
    'Each character image shows views of one person for appearance only. Use its face, apparent age and body; '
    'when CAST ASSETS or APPEARANCE TIMELINE resolves different styling, use that styling over the image. '
    'Keep the same resolved garment across shots until explicitly changed. Never reproduce reference images, layouts, split panels, '
    'headless bodies or mannequins.'
)
WAN_QUIET_AMBIENCE = ('Use quiet ambience matching the setting throughout, including scenes with no dialogue. '
                      'Honor explicit silence and requested sound levels.')
WAN_AUDIO_SCOPE = ('Preserve requested or supplied music, ambience and effects. ' + WAN_QUIET_AMBIENCE
                   + ' Add no unrequested voices, music or foreground effects.')


WAN_ASSIGNED_VOICE_AUDIO = (
    'Audio: generate only assigned character voices and preserve requested environmental effects. '
    + WAN_QUIET_AMBIENCE + ' Do not add music or unrequested foreground effects.'
)


def wan_silent_audio(duration):
    return (f'0–{duration:g}s: No character voices, speech, narration or singing. '
            'Never read prompt text aloud. ' + WAN_AUDIO_SCOPE)


def wan_spoken_language(languages):
    if set(languages) == {'ko'}:
        return ('SPOKEN LANGUAGE / 발화 언어: Korean only. Speak the exact Hangul dialogue with natural native Korean '
                'pronunciation. 한국어 대사 원문을 그대로 발화한다. 중국어와 기타 언어 발화, 번역·음역·대체를 금지한다.')
    return ('SPOKEN LANGUAGE: Each cue uses only its assigned language and exact wording. '
            'Use natural native pronunciation. Do not translate, transliterate, substitute or add languages. '
            'CAST voice descriptions define voice identity only.')


WAN_ASSIGNED_WORD_RULE = (
    'Only assigned words and vocal performances. Keep exact dialogue and lyrics, speaker, language, '
    'time, order and repetitions. Only quoted cue words are spoken; acting notes and speaker labels stay silent.'
)


def wan_voice_rules(modes, *, multiple=False, overlap=False, languages=None):
    rules = [WAN_ASSIGNED_WORD_RULE, WAN_AUDIO_SCOPE]
    if not modes:
        return '\n'.join(rules)
    rules.append(DELIVERY_LANGUAGE_DEFAULTS if languages is None else wan_spoken_language(languages))
    if modes - {'narration'}:
        rules.append('Match visible lip movements to the assigned voice.')
    if multiple:
        rules.append('Keep each speaker’s distinct CAST voice throughout.')
    if overlap:
        rules.append('Layer the assigned voices during explicit overlaps; keep solo lines separate.')
    if 'speech' in modes:
        rules.append(CONVERSATIONAL_VOICE_RULES)
    if modes & {'sing', 'singing', 'song', 'chorus', 'chant', 'humming', 'hum'}:
        rules.append('Follow the specified melody, musical phrasing and rhythm. Singing alone adds no accompaniment.')
    if modes & {'rap', 'rapping'}:
        rules.append('Follow the specified beat, cadence and lyrical phrasing for rap.')
    if 'narration' in modes:
        rules.append('Use only assigned narration, off-screen. Never replace character dialogue with a narrator.')
    return '\n'.join(rules)


_WAN_SCENE_SCOPE = (
    'Honor the latest explicit directions, event order and timing. Add no unrequested people, objects or events. '
    + SCREEN_TEXT_RULE + ' Keep dialogue audio-only; omit imitation subtitle glyphs unless captions are requested.'
)
_WAN_ACTION_CONTINUITY = (
    'Preserve positions, supports, contact, ownership and appearance across cuts until explicitly changed. '
    'Keep natural motion, weight transfer and continuity; honor deliberate cuts, stillness and time jumps.'
)
_WAN_BACKGROUND_CAST = (
    'For requested background people without assigned assets, vary top colors and styles, bottoms, outerwear, '
    'and hairstyles (length, parting, and tied or loose). Avoid repeated outfit combinations and keep each '
    'person visually distinct in wide shots. Honor any explicitly requested uniform or matching look.'
)
_WAN_ANATOMY = 'Keep consistent anatomy, proportions and connected limbs through turns and occlusion.'


def wan_common_policies(*, human_count, asset_roles, presentation, audio_rule, owns_audio):
    from ..policy.creative_policy import KOREAN_ATMOSPHERE_RULE

    rules = [_WAN_SCENE_SCOPE, _WAN_ACTION_CONTINUITY, _WAN_BACKGROUND_CAST]
    if human_count:
        rules.append(_WAN_ANATOMY)
    if human_count > 1:
        rules.append(INDEPENDENT_REACTION_RULES)
    if asset_roles - {'character', 'audio', 'composition', 'continuity', 'other'}:
        rules.append(NON_CHARACTER_ASSET_PRIORITY_RULES)
    rules.extend((KOREAN_ATMOSPHERE_RULE, presentation))
    if audio_rule and (not owns_audio or not audio_rule.startswith('Audio: generate only the requested voices,')):
        rules.append(audio_rule)
    return [rule for rule in rules if rule]


# Compact delivery-only policy; legacy prompt exports keep their original wording.
DELIVERY_LANGUAGE_DEFAULTS = (
    'Explicit speaker language wins; otherwise cartoon/stylized and explicitly East Asian roles '
    'use Korean, explicitly foreign/non-East-Asian humans English, unspecified Korean. '
    'Never infer nationality from appearance.'
)
DELIVERY_SPEECH_LANGUAGE_RULES = (
    'VOICE/AUDIO: Only requested audio; singing alone adds no backing music. '
    'Preserve supplied audio and explicit silence. ' + DELIVERY_LANGUAGE_DEFAULTS + ' '
    'Keep distinct persistent speaker voices and lip sync. Preserve exact dialogue/lyrics, '
    'speakers, order and timing. Translate only when compatible with explicit wording constraints; '
    'record conflicts without silently rewriting. Requested music defaults to fitting Korean style '
    'unless specified otherwise.'
)


def delivery_voice_rules(*, has_speech=False, speech_only=False, assigned_only=False):
    """One owner for model-facing speech rules; legacy policy exports stay intact."""
    exact_cues = (
        'Speak only assigned cue text verbatim, once per cue, with the assigned speaker, language and time. '
        'Names, time labels and all other prompt sections are silent instructions. '
        'Add no unassigned speech, humming or narration. Show dialogue on screen only if requested.'
    )
    if speech_only:
        return '\n'.join((
            'Speak each assigned line as natural conversation, without sung or chanted delivery. ' + (
                exact_cues if assigned_only else
                'Keep the exact words, speakers, language, timing, order and repetitions. Show dialogue on screen only if requested.'
            ),
            'SCENE FLOW/STATE CONTINUITY/USER CONTEXT and PERFORMANCE NOTES are non-spoken. '
            'Use each assigned CAST voice with matching lip sync. Keep the speaker’s timbre while following line-specific acting. '
            'Do not add narration or dialogue. No background music unless explicitly requested or supplied.',
            DELIVERY_LANGUAGE_DEFAULTS + ' Preserve supplied audio and explicit silence.',
            CONVERSATIONAL_VOICE_RULES,
        ))
    rules = [
        exact_cues if assigned_only else 'Speak only assigned cue text verbatim; preserve speakers/order/repeats. '
        'Dialogue/lyrics stay offscreen unless display is requested.',
        VOICE_CONTENT_RULES,
        'SCENE FLOW/STATE CONTINUITY/USER CONTEXT are non-spoken. '
        "voiceRefs uses each speaker's CAST voice, in order. Never narrate the brief. "
        'Speak only in cue windows; explicit narration/vocals remain separate.',
        DELIVERY_SPEECH_LANGUAGE_RULES,
        VOICE_PERFORMANCE_RULES,
    ]
    if has_speech:
        rules.append(CONVERSATIONAL_VOICE_RULES)
        rules.append('Named speakers use lip sync; never substitute a narrator.')
    return '\n'.join(rules)


def delivery_common_policies(*, asset_rules, presentation='', audio_rule='', reference_edit=False):
    """Assemble visual policy once; audio_mode remains the request-specific scope."""
    from ..policy.creative_policy import KOREAN_ATMOSPHERE_RULE
    rules = [MOTION_RULES, INDEPENDENT_REACTION_RULES, CONTINUITY_RULES,
             asset_rules, KOREAN_ATMOSPHERE_RULE, presentation, audio_rule]
    if reference_edit:
        rules.insert(0, PREVIS_VIDEO_EDIT_RULES)
    # Deduplicate exact policy blocks only, never summarize user wording.
    seen = set()
    result = []
    for rule in rules:
        key = ' '.join(rule.split()) if rule else ''
        if key and key not in seen:
            seen.add(key)
            result.append(rule)
    return result


def compact_delivery_policy(section, body, *, concise=False):
    """Short forms for known fixed policies. Keep all job-specific lines verbatim."""
    voice = {
        "Speak only assigned cue text verbatim; preserve speakers/order/repeats. Dialogue/lyrics stay offscreen unless display is requested.":
            "Use exact assigned words, speaker order and repeats; display words only if requested.",
        VOICE_CONTENT_RULES:
            "Read no directions or labels. Narrate only assigned narration. Voice profiles never authorize speech. Preserve supplied audio and silence.",
        "SCENE FLOW/STATE CONTINUITY/USER CONTEXT are non-spoken. voiceRefs uses each speaker's CAST voice, in order. Never narrate the brief. Speak only in cue windows; explicit narration/vocals remain separate.":
            "Use the ordered CAST voices in voiceRefs within cue windows. Keep narration and vocals separate.",
        DELIVERY_SPEECH_LANGUAGE_RULES:
            "Explicit language wins; otherwise Korean for East Asian, stylized or unspecified roles, English for explicitly foreign roles. "
            "Do not infer nationality. Keep exact wording, distinct voices and lip sync.",
    }
    common = {
        MOTION_RULES: ("Honor latest permitted requests. Preserve events, counts, timing, targets and facing. "
                       "Keep coherent anatomy, grounded motion, weight transfer and contact. "
                       "Add no unrequested entities, events or text. " + SCREEN_TEXT_RULE),
        CONTINUITY_RULES: "Keep spatial, object, contact and camera continuity. Reach final framing through motion; honor explicit cuts/time jumps.",
        INDEPENDENT_REACTION_RULES: "React independently and causally; honor synchronization and stillness. Avoid unrequested repeats.",
        ASSET_REBUILD_RULES: "Replace proxies fully with matching assets. Each sheet shows one character across views. Asset face, age and gender override story labels. Keep other asset traits and resolved styling across shots. Default personas yield to requested roles and acting. Unbound roles follow prompt appearance. "
            + BACKGROUND_LAYOUT_RULES + " Match perspective, scale and support.",
    }
    common[ASSET_REBUILD_BASE_RULES + ' ' + ASSET_AUTHORITY_RULES] = common[ASSET_REBUILD_RULES].replace(
        'Each sheet shows one character across views. ', '')
    if concise:
        from ..policy.creative_policy import KOREAN_ATMOSPHERE_RULE

        common[MOTION_RULES] = (
            'Honor latest permitted requests. Preserve event order, counts, timing, targets and facing. '
            'Animate coherent anatomy, support, weight and contact. Add no unrequested entities or events. '
            + SCREEN_TEXT_RULE
        )
        asset = (
            'Replace each proxy with its matching asset. Asset face, age, gender and other traits govern; '
            'keep resolved styling across shots. Use requested roles and acting. Unbound roles follow the prompt. '
            + BACKGROUND_LAYOUT_RULES + ' Match perspective, scale and support.'
        )
        common[ASSET_REBUILD_RULES] = asset + ' A sheet depicts one character across views.'
        common[ASSET_REBUILD_BASE_RULES + ' ' + ASSET_AUTHORITY_RULES] = asset
        common[KOREAN_ATMOSPHERE_RULE] = (
            'Default to natural Korean setting, decor and props. Honor specified places, eras, cultures, '
            'styles and references. Use traditional elements only where they fit.'
        )
        common['Audio: generate only the requested voices, music, ambience and effects; honor explicit silence '
               'and prohibitions. Generated audio does not imply background music. Keep the requested voices intelligible.'] = (
            'Generate only requested voices, music, ambience and effects. Honor silence and prohibitions. '
            'Add no implied music. Keep requested voices intelligible.'
        )
    voice.update({
        'Named speakers use lip sync; never substitute a narrator.': '',
    })
    replacements = voice if section == 'voice_dialogue' else common
    policy, separator, cues = body.partition('ASSIGNED CUES\n') if section == 'voice_dialogue' else (body, '', '')
    return '\n'.join(replacements.get(line, line) for line in policy.split('\n')) + separator + cues


def compact_hailuo_common_policy(body):
    """Shorten generated common rules while passing request-specific lines through."""
    from ..policy.creative_policy import KOREAN_ATMOSPHERE_RULE

    replacements = {
        _WAN_SCENE_SCOPE: ('Follow latest directions, event order and timing. Add no unrequested people, '
                           'objects, events or subtitles. Preserve requested text and signs.'),
        _WAN_ACTION_CONTINUITY: ('Keep natural weight and motion; carry position, support, contact, ownership '
                                 'and appearance across cuts. Honor changes, stillness and time jumps.'),
        _WAN_BACKGROUND_CAST: 'Give unassigned extras distinct clothes and hair. Honor requested matching outfits.',
        _WAN_ANATOMY: 'Keep anatomy, proportions and limbs consistent through turns and occlusion.',
        INDEPENDENT_REACTION_RULES: 'React independently and causally. Honor synchronized actions and counts; avoid repeats.',
        NON_CHARACTER_ASSET_PRIORITY_RULES: (
            'Use linked props for form and materials. Extend background references into one stable space with '
            'natural parallax, fixed landmarks and furniture. Follow requested framing, cuts and location changes; '
            'match reference framing only when requested.'
        ),
        KOREAN_ATMOSPHERE_RULE: 'Default to a natural Korean setting; honor specified places, eras, cultures and styles.',
        WAN_ASSIGNED_VOICE_AUDIO: ('Use assigned voices and requested effects with quiet ambience. Honor silence and levels. '
                                   'No music or extra foreground effects.'),
    }
    shortened = '\n'.join(replacements.get(line, line) for line in body.split('\n'))
    return compact_delivery_policy('common_policies', shortened, concise=True)


def compact_seedance_policy(section, original, compact):
    """Short fixed policies; never rewrite job-specific instructions or vocal cues."""
    from ..policy.creative_policy import KOREAN_ATMOSPHERE_RULE

    if section == 'voice_dialogue':
        base = (
            '지정 대사·가사만 원문대로 발화. 화자·횟수·순서·타이밍·음색·립싱크 유지. 지시문은 발화 금지. '
            '지정 언어 우선, 기본 한국어(명시적 외국인은 영어). 제공 음원·무음·연기·겹침 유지. 미요청 음향 금지.'
        )
        long_rules = set(delivery_voice_rules().splitlines()) | {
            'Named speakers use lip sync; never substitute a narrator.',
        }
        policy, separator, cues = original.partition('ASSIGNED CUES\n')
        lines = [base]
        for line in policy.splitlines():
            if line in long_rules:
                continue
            if line == 'Keep all characters silent during these intervals; preserve requested ambience and effects.':
                continue  # The following NO SPEECH INTERVALS already specifies silence.
            lines.append(line)
        return '\n'.join(lines) + ('\n' + separator + cues if separator else '')
    if section == 'common_policies':
        replacements = {
            MOTION_RULES: '최신 허용 요청 우선. 사건·수량·시간·방향·스타일 유지. 자연스러운 관절·접지·접촉. 인물·사건·텍스트 임의 추가 금지. 지정 문구와 현장 표지 유지, 자막은 요청 시만.',
            CONTINUITY_RULES: '공간·소품·동작·카메라 연속성 유지. 명시된 컷·시간 전환 적용.',
            INDEPENDENT_REACTION_RULES: '인물별 독립 반응. 지정된 동시 동작과 정지 유지, 임의 반복 금지.',
            ASSET_REBUILD_RULES: '대역은 대응 에셋으로 교체. 시트는 한 인물의 여러 시점. 배역 설명보다 에셋 얼굴·나이·성별 우선. 적용 의상·헤어 유지. 배경 에셋에 보이는 공간을 일부로 유지하고, 카메라 구도에 맞춰 같은 장소의 주변을 확장.',
            KOREAN_ATMOSPHERE_RULE: '미지정 배경은 한국적 분위기. 지정한 장소·시대·문화·스타일 우선.',
        }
        replacements[ASSET_REBUILD_BASE_RULES + ' ' + ASSET_AUTHORITY_RULES] = replacements[ASSET_REBUILD_RULES]
        replacements[PREVIS_VIDEO_EDIT_RULES] = '참조 영상의 컷·수량·동선·접촉·타이밍·카메라 유지. 외형 교체 및 세부 연기 개선.'
        return '\n'.join(replacements.get(line, line) for line in original.split('\n'))
    return compact
