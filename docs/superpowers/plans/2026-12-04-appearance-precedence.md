# Scene appearance precedence implementation plan

**Goal:** Resolve object appearance in Python: global defaults, scene defaults, persistent explicit changes, current explicit changes.

**Architecture:** Reuse authored direction and execution scene schemas, character direction helpers, delivery prompt sections and existing output review. Appearance is final presentation intent, not measured Blender geometry. Keep legacy scenes valid and never change identity/voice/staging through appearance records.

**Tech stack:** Python, existing JSON schema, pytest.

- [x] Add regression tests for partial override, default fallback, persistence, explicit reset, multiple objects, immutable input and actual authored-to-delivery propagation.
- [x] Add optional sparse appearance records to existing schemas; carry them through direction compilation. Existing planning call emits empty arrays when unspecified. Changes require original source evidence.
- [x] Resolve attributes by stable object ID in existing character direction module, with explicit scene/time bindings. Deduplicate identical complete states; do not ask the model to merge variables.
- [x] Add protected appearance timeline to existing delivery prompt and feed the same timeline to existing visual identity review. Preserve exact change evidence and single time scaling.
- [x] Run focused and existing regression tests, report limits without making external generation calls.

No new product modules, AI stages, deployment, restarts or paid regeneration. Generic attributes apply to characters and props. Empty values never erase defaults; an explicit textual value can represent removal. Unknown IDs and conflicting duplicate attributes are errors rather than guessed bindings.

Validation: 126 local regression tests passed. Recorded 52f9e2ea replay: two appearance states, three scenes, zero explicit changes; woman state unchanged across all scenes. No external model calls or regeneration. Original missing tied-hair analysis and the previous output-review GuideError remain outside this change.
