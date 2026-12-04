"""Single provider-neutral policy; video_prompt re-exports legacy names."""
from ..character_asset_policy import SINGLE_CHARACTER_RULE
from ..audio_policy import VOICE_PERFORMANCE_RULES

PREVIS_RULES = 'PREVIS: Preserve camera path, viewpoint, shot size, speed, timing, character root positions, routes, formation and major event order. Reconstruct detailed articulation naturally; proxy poses are not performance. Latest user edits win.'

CAMERA_GUIDE_RULES = 'Camera/staging markers define camera and body paths only. Rebuild complete characters and props from assets and scene text; never copy marker shapes or limb poses.'

INDEPENDENT_REACTION_RULES = 'Characters react independently and causally. Preserve explicit synchronization, stillness and event counts; never repeat an action without a request.'

BACKGROUND_REFERENCE_RULES = 'BACKGROUND REFERENCE: Background assets guide setting character, time of day, lighting, palette and atmosphere, unless the user explicitly requests exact reproduction. Explicit user location and spatial requirements take priority. Reconstruct a coherent environment around the established staging; do not copy the reference camera, flat photo composition, incidental vehicles, signs or exact layout. Match perspective, human scale, support surfaces, contact and lighting; keep the reconstructed environment continuous across shots.'

ASSET_AUTHORITY_RULES = 'ASSET PRIORITY: Assigned uploaded assets are authoritative for character identity, appearance and props. If scene text, an older concept or inferred descriptions conflict with an assigned asset, use that asset for those attributes. Preserve actions, dialogue, timing, camera geometry and explicit scene transitions; apply each asset only to its assigned role and scene, without guessing unverified identity details.' + ' ' + BACKGROUND_REFERENCE_RULES

ASSET_REBUILD_RULES = 'Replace proxy characters and props completely with their matching assets. Keep identity, anatomy, wardrobe, style and object count through all viewpoints; no mixed proxy shapes.'
ASSET_REBUILD_RULES += ' '+SINGLE_CHARACTER_RULE
ASSET_REBUILD_RULES += ' '+ASSET_AUTHORITY_RULES

CONTINUITY_RULES = 'Maintain connected space, persistent objects, contact states, travel direction and camera momentum across action beats. Reach the final composition through continuous motion, not a pose reset or abrupt snap. Honor explicit cuts/time jumps.'

MOTION_RULES = 'GENERATION: Latest permitted user requirements win. Use asset-defined identity, materials and style; preserve explicit animation styles. Keep every body connected with consistent limb count, anatomy and proportions. Coordinate head, torso, pelvis and limbs during turns and occlusion. Generate natural weight transfer, foot support, hand/object contact, anticipation and follow-through around the established root paths. Preserve required actions, targets, facing, event counts and timing. Do not invent people, objects, plot events or text. Reference sheets are not scene objects.'

SPEECH_LANGUAGE_RULES = "VOICE/AUDIO: Generate only requested voices; singing alone does not authorize backing music. Add music/effects only when requested; preserve silence and supplied audio. Explicit speaker language wins; otherwise cartoon/stylized and explicitly East Asian characters use Korean, explicitly foreign/non-East-Asian humans English, unspecified Korean. Never infer nationality from appearance. Assign persistent distinct voices and lip sync to named speakers. Preserve user-specified dialogue and lyrics verbatim, with their speakers, timing and order. Translate only under applicable language instructions when compatible with wording constraints; conflicting exact-wording and translation requests remain unresolved, never silently rewrite them. Requested music defaults to fitting Korean style unless specified otherwise."
SPEECH_LANGUAGE_RULES += "\n" + VOICE_PERFORMANCE_RULES

PREVIS_VIDEO_EDIT_RULES = (
    'Edit the supplied reference_video into the finished video. Preserve its existing shot sequence, '
    'actor/object count, identity bindings, root paths, event timing, contacts and camera motion/cuts. '
    'Replace blocking-proxy appearance using the registered assets; improve expression, fine articulation, '
    'lighting and requested audio. Do not generate a new storyboard or replace the confirmed staging.'
)
