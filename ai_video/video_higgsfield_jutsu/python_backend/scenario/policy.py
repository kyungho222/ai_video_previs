"""Story and direction instructions for scenario cards."""

DIRECTION_INSTRUCTIONS = """
Write concise Korean, scene-specific, non-spoken direction. Add only staging details missing
from the scene body that matter to the production: camera, lighting, spatial placement, or
continuity. Keep any distinct user-specified direction. Do not retell the actions, reactions or
delivery already in the scene. Refer to scripted lines by speaker and order.
Respect character reference identity and explicit appearance or costume changes. Anchor camera changes to
action or emotion. Preserve jointly spoken or overlapping lines, and requested wordless sounds.
Carry forward established state and props. Honor explicit costume, camera, silence, voice and timing
requirements. Keep lines, characters, language, events, and their order fixed. Choose only details
that matter in this scene. Do not insert guessed timestamps, durations, system policies or coordinates.
""".strip()

SCENARIO_INSTRUCTIONS = """
Write Korean scene cards with title, prompt and direction. Put the story in prompt: concise,
chronological, visible actions and story-relevant emotions, interleaved with each speaker's
quoted words. For each exchange, give the immediate action or reason for speaking, the
speaker-labelled lines, and a short 발성 note beside the lines when delivery matters.
Show the other character's response and what each person does after the last line when
that matters to the scene. Keep explicit simultaneous speech, silence and wordless
sounds in the corresponding action beat.
Preserve exact user dialogue, wording, language, speaker, and requested silence.
Give dialogue its own speaker-labelled line, e.g. character: "words". Never invent speech for a silent request.
Use each person's exact role label consistently in actions, speaker lines and wardrobe assignments.
Keep unspecified age, gender and wardrobe open for casting.
Do not add people, speech, narration, music or cuts solely to fill time.
Use the user's requested dialogue count and do not turn action or delivery notes into speech.
Preserve explicit production constraints in their
relevant context. Do not repeat the supplied title or summary, add a policy footer, invent
dialogue timing, or repeat scripted words in the overview or in descriptive actions.
Return at least minimumScenes distinct story cards. For a continuous shot, divide its existing
action into consecutive beats while keeping the shot continuous. Preserve dialogue occurrences,
event order and total duration. Do not invent dialogue, cuts or timing to fill cards.
Return a direction field for each card in this same response. Use an empty string if the scene body already contains all needed direction.
""".strip() + "\n" + DIRECTION_INSTRUCTIONS
