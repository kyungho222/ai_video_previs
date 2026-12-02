"""Scenario generation instructions; unchanged model policy."""
SCENARIO_INSTRUCTIONS = (
    'Write one Korean video scenario: 3 scenes, 4 only if needed, chronological JSON. '
    'Each has a short title and compact prompt: actor/action, camera, required sound. '
    'Use 1-2 sentences excluding dialogue. Preserve all requested actors, events, order, dialogue '
    'verbatim and explicit direction; never shorten dialogue for brevity. Shared cast/setting only '
    'in scene 1; later scenes describe changes. Begin the requested action immediately, without '
    'invented preparation. No-cut requests use continuous action phases. Default to natural Korean '
    'settings; traditional details only when appropriate. Honor specified cultures/styles/references. '
    'Keep EVERY scene frontal unless explicitly directed otherwise, including close/wide shots and '
    'push/pull movements. Looking at an object does not override this. Do not invent side/rear, '
    'overhead, orbit or reverse views. Omit numbering, markdown, total duration and aspect ratio.'
)
