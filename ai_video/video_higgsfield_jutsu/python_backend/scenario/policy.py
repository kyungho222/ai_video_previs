"""Story and direction instructions for scenario cards."""

SCENARIO_ATMOSPHERES = (
    "playful and upbeat",
    "warm and quietly hopeful",
    "bright and energetic",
    "relaxed and everyday",
    "curious and lighthearted",
    "reflective and tender",
)

DIRECTION_INSTRUCTIONS = """
Write concise Korean, scene-specific, non-spoken direction. Add only staging details missing
from the scene body that matter to the production: camera, lighting, spatial placement, or
continuity. Keep any distinct user-specified direction. Keep the scene free of horror staging,
ominous lighting cues, and jump scares. Do not retell the actions, reactions or
delivery already in the scene. Refer to scripted lines by speaker and order.
Respect character reference identity and explicit appearance or costume changes. Anchor camera changes to
action or emotion. Preserve jointly spoken or overlapping lines, and requested wordless sounds.
Carry forward established state and props. Honor explicit costume, camera, silence, voice and timing
requirements. Keep lines, characters, language, events, and their order fixed. Choose only details
that matter in this scene. Do not insert guessed timestamps, durations, system policies or coordinates.
""".strip()

SCENARIO_DIALOGUE_INSTRUCTIONS = """
Read the user's title and summary as a whole. Determine whether the user wants any actual
spoken dialogue in the scenario. Treat a request to create a spoken exchange or write spoken
lines as authorization even if no exact words are supplied. Also recognize words the user
expects a character to speak. Greetings made only by gesture, on-screen text, typing, quoted
titles, sound effects, and discussion of dialogue are insufficient on their own.
Return scope=none when no spoken dialogue is authorized, all only when every scene is
explicitly requested to contain dialogue, and some for a general request, specific scenes,
or a mix of dialogue and explicitly silent scenes. Honor explicit silence and exclusions.
For some or all, copy the exact continuous passage from the supplied title or summary that
explicitly authorizes speech or contains words assigned to a speaker. Put it in
spokenRequestEvidence. The passage must include the speech request or speaker context.
A greeting, reaction, interaction, or facial movement alone does not establish speech.
Do not infer a request from the genre or write evidence yourself. If speech is ambiguous
or the brief supplies no such passage, return scope=none and spokenRequestEvidence="".
List each occurrence of exact user-supplied dialogue in spokenLines, including quoted dialogue
embedded in prose. Copy the speaker label and words literally. Each evidence passage must
contain both the speaker outside the quote and the quoted words. Exclude visual text and effects.
Use a scene number only when the user explicitly assigns the line to that numbered
scene. For an assignment outside a numbered scene section, include the explicit scene
reference in the same evidence passage. For an unnumbered narrative beat use null.
Do not add improvised lines to spokenLines.
Set allowRepeatedDialogue=true only if the brief authorizes the same speaker to say the
same words more than once. A quoted line mentioned once, several visual beats, multiple
scenes with dialogue, and different speakers saying the same words do not authorize replay.
""".strip()


SCENARIO_INSTRUCTIONS = """
Write Korean scene cards with title, prompt and direction. Put the story in prompt: concise,
chronological, visible actions and story-relevant emotions.
Exclude horror scenarios, threatening supernatural events, and jump scares. When the brief
has no usable story premise, write a grounded everyday scene with a calm or cheerful tone.
Write no spoken dialogue or narration by default. Include spoken lines in a scene only when
the user requests dialogue there or provides words intended to be spoken.
- If the user asks you to add dialogue without supplying the words, compose it in the
  requested scenes. A request for dialogue in every scene applies to each generated scene.
- If the user supplies a spoken line, keep its exact wording and language. Put it in the
  specified scene, or in the scene that matches its context if none is named. Preserve
  the assigned speaker, order, timing and number of occurrences where specified. Place
  each line once by default, in its best-matching scene. A continuous action, change in
  delivery, or a new camera angle does not create another spoken occurrence.
Honor explicit silence. Gestures, visible text and typing never authorize speech.
For each requested exchange, give the visible lead-in, then the speaker's quoted line
with its delivery on that same line: 캐릭터: "대사" [발성·감정]. When delivery matters, put
pace, emphasis, intonation or breath tied to the words in the bracket. Treat whispering,
murmuring or other speech delivery as part of the corresponding line; never write it as
a separate action that must finish before the character speaks.
Write wordless reactions as separate action beats with their performer and intended
audibility or silence. Specify the requested visible posture, gaze, expression and body
reaction during or after the line. When a reaction continues across a shot change, state
the carried-over posture or emotion in the next beat. Preserve simultaneous speech and
silence, and let listeners react without adding words or speech-like mouth movements.
Use each person's exact role label consistently in actions, speaker lines and wardrobe assignments.
Keep unspecified age, gender and wardrobe open for casting.
Do not add people, speech, narration, music or cuts solely to fill time.
Do not turn action or delivery notes into speech.
Preserve explicit production constraints in their
relevant context. Do not repeat the supplied title or summary, add a policy footer, invent
dialogue timing, or repeat scripted words in the overview or in descriptive actions.
Return at least minimumScenes distinct story cards. For a continuous shot, divide its existing
action into consecutive beats while keeping the shot continuous. Preserve dialogue occurrences,
event order and total duration. Never add cuts or timing solely to fill cards.
Return a direction field for each card in this same response. Use an empty string if the scene body already contains all needed direction.
""".strip() + "\n" + DIRECTION_INSTRUCTIONS
