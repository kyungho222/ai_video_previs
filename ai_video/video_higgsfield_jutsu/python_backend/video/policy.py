"""Single provider-neutral policy; video_prompt re-exports legacy names."""
from ..character_asset_policy import SINGLE_CHARACTER_RULE
from ..audio_policy import CONVERSATIONAL_VOICE_RULES, VOICE_CONTENT_RULES, VOICE_PERFORMANCE_RULES

PREVIS_RULES = 'PREVIS: Preserve camera path, viewpoint, shot size, speed, timing, character root positions, routes, formation and major event order. Reconstruct detailed articulation naturally; proxy poses are not performance. Latest user edits win.'

CAMERA_GUIDE_RULES = 'Camera/staging markers define camera and body paths only. Rebuild complete characters and props from assets and scene text; never copy marker shapes or limb poses.'

INDEPENDENT_REACTION_RULES = 'Characters react independently and causally. Preserve explicit synchronization, stillness and event counts; never repeat an action without a request.'

BACKGROUND_REFERENCE_RULES = 'BACKGROUND REFERENCE: Background assets guide setting character, time of day, lighting, palette and atmosphere, unless the user explicitly requests exact reproduction. Explicit user location and spatial requirements take priority. Reconstruct a coherent environment around the established staging; do not copy the reference camera, flat photo composition, incidental vehicles, signs or exact layout. Match perspective, human scale, support surfaces, contact and lighting; keep the reconstructed environment continuous across shots.'

ASSET_AUTHORITY_RULES = 'CHARACTER REFERENCES: Preserve each linked asset’s face. Apply the resolved wardrobe and hairstyle at their stated times; use the asset for other appearance. Default personas yield to the requested role and acting. Unbound roles follow prompt appearance. Follow user direction for actions, speech, timing, props and camera. Keep identities and current appearance across cuts.' + ' ' + BACKGROUND_REFERENCE_RULES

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
    from ..creative_policy import KOREAN_ATMOSPHERE_RULE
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


def compact_delivery_policy(section, body):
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
        ASSET_REBUILD_RULES: "Replace proxies fully with matching assets. Each sheet shows one character across views. Keep asset faces and resolved wardrobe and hairstyle across shots; use assets for other appearance. Default personas yield to requested roles and acting. Unbound roles follow prompt appearance. "
            "Background assets guide atmosphere, lighting and setting; rebuild coherent perspective, scale and support around staging unless exact reproduction is requested.",
    }
    common[ASSET_REBUILD_BASE_RULES + ' ' + ASSET_AUTHORITY_RULES] = common[ASSET_REBUILD_RULES].replace(
        'Each sheet shows one character across views. ', '')
    voice.update({
        'Named speakers use lip sync; never substitute a narrator.': '',
    })
    replacements = voice if section == 'voice_dialogue' else common
    policy, separator, cues = body.partition('ASSIGNED CUES\n') if section == 'voice_dialogue' else (body, '', '')
    return '\n'.join(replacements.get(line, line) for line in policy.split('\n')) + separator + cues
