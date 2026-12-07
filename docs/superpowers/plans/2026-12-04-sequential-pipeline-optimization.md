# Sequential pipeline optimization implementation plan

> Execute inline using executing-plans and test-driven-development. User explicitly approved sequential improvement followed by real video generation before the next improvement.

**Goal:** Remove proven duplication without losing user direction or execution verification.
**Architecture:** Change existing functions only. Preserve current dirty workspace changes. Each stage requires offline regressions and a locally submitted final video before advancing.
**Tech Stack:** Python, pytest, FastAPI, Higgsfield, WAN.
**Spec:** User-approved findings in the preceding pipeline review and sequential execution instruction.

## Constraints
- No production deployment, mass deletion, broad rollback or silent requirement removal.
- Use existing source assets and settings; log actual submitted payload and outcome.
- Preserve exact speech and explicit timing. No new product modules.
- Work in the current dev-KH checkout because the accepted implementation spans existing uncommitted local changes; a clean worktree would omit them.
- Do not commit unrelated changes or run parallel product edits.

## Review focus
- Duplicate current request must not break numbered scene extraction.
- Distinct revision history must remain available in chronological order.
- Mapping instructions must agree with the actual assetMappings schema.
- Admission consolidation must preserve all checks and explicit disable behavior.
- Reused review results must match unchanged image, policy and appearance inputs.

## Stages / ledger
- [x] 1. source deduplication: reproduce request_sources/current-history scene parsing failure; preserve distinct historical requests, append latest once; regression; generate previs and final video, inspect saved artifacts.
- [x] 2. mapping contract: remove superseded entities/assetIndices output instructions, preserve asset identity and coordinate obligations; regressions; final video test.
- [x] 3. admission: use existing combined review in final video request; verify route/cache behavior and all safety decisions; final video test.
- [x] 4. review responsibilities: reuse proven guide results only for unchanged facts, retain prompt/media consistency checks and repair rechecks; regression; final video test. Reassess scope from actual stage 1–3 results before editing.
- [x] 5. residual assembly/storage: remove diagnostic-only legacy assembly and unreachable length callback; preserve historical resume compatibility for stored prompt fields; regression; final video test. Avoid storage schema changes without evidence.

## Verification
For each stage record red/green tests, submitted job IDs, code snapshot fingerprints, AI usage, prompt length and measured/sample compliance. A generated MP4 alone is not a quality pass. On a blocked generation, stop before the next product improvement and report the exact blocker.

## Execution record
- Stage 1 RED: 3 source-dedup regression assertions failed against original code.
- Stage 1 GREEN: 26 focused tests passed after modifying only request_sources. Distinct history stays chronological; only whole-message outer whitespace is normalized; internal dialogue whitespace is preserved.
- Stage 1 live previs: 0eea0ac5-68a4-4d79-a77d-ed0c99b14905, completed; cards [0,1,2], partial-completion AI 0. Existing keep/file requirement representation warning remains.
- Stage 1 live final: 9ed4f6fe-23e5-4f16-bb66-71d567a88860, submitted once on owned port 9003 with current module hashes printed at launch. Same existing 15-second greeting/prop fixture and assets.
- Stage 1 final completed: 13,886 characters, linked cast 2/2, input review passed. Output review flags offscreen file non-observation in the reaction closeup; actual loss not established from sampled frames. Audio not assessed.
- Stage 2 mapping wire: regression RED then GREEN. 50 related tests passed, 1 known v2/v3 guide-gate policy mismatch deselected. Old entities/assetIndices output obligations replaced by assetMappings slots; Python-owned indices and yxyx conversion unchanged.
- Stage 2 final 431c9503-068c-49b8-8a45-c9d387e6fd0d failed before WAN submission. Input AI incorrectly emitted file ownership/location as appearance imageCorrections; strict existing appearance resolver could not match these to appearance states. Cast links remain 2/2.
- Ruling: Move the planned review-responsibility stage ahead of admission consolidation because the live test exposed an actual blocker. Limit imageCorrections schema to current appearance object IDs/attributes/values and composition images; retain ownership/staging findings in issues and existing exact-target repair guards. Do not force unverified images or alter user instructions. Two regression tests observed failing first, now pass. Existing v3 guide-gate expectation test remains unrelated.
- Stage 3 (review scope) final: 52c0cd9b-cad2-442f-bcab-8532502d5903 completed; input review passed, invalid ownership-as-appearance corrections absent. 13,855 characters. Manual sampled frames show two identities, handshake, female closeup and return group shot. Output AI returned invalid evidence (ValueError); final compliance stays unverified, not passed. No audio listening performed.
- Stage 4 admission: default combined=True reuses existing combined classifier (explicit combined=False remains supported). Tests RED 3 failures then GREEN 33 passed including injection/content rejection and content-filter-disabled behavior. Separate moderation retained. No new AI stage.
- Stage 4 final 96d0e086-d2db-48a8-8a58-006d739b1ea8 accepted; actual admission semantic calls decreased from 2 (872+909=1781 input tokens) to 1 (913 input tokens), about 49% less admission input. Same fixture prompt/source/assets; independently regenerated guides vary, so total video-quality changes cannot be causally attributed to prompt cleanup alone.
- Ruling: Saved metadata/API prompt duplicates retain compatibility for now. Remove only avoidable normal-path legacy diagnostic assembly and dead length callback in the final cleanup stage; do not change historical storage schemas or consumers during this optimization.
- Whole-repository pytest: blocked collecting historical runtime temp directories (WinError 5). tests/ collection: 68 errors from old module paths/interfaces. Root collection: 2 incompatible files (test_scenario_level3_local.py, test_stage_retry_local.py).
- Available root run: 435 passed, 122 failed, 1 skipped. Prior request_sources behavior replay in test process: 446 passed, 108 failed, 1 skipped. New-only 14 failures all in shared_asset_lifecycle, caused by Windows long temporary paths; same 14 tests standalone pass. This is not a green full suite. Full logs retained under review-artifacts/sequential-optimization.
- Shorter .tmp/p1 run also fails creating its temp base (missing parent); do not classify these environment errors as product regressions.
- Ruling: Preserve current dev-KH checkout and its prior edits; no worktree/commit or deployment. User asked to optimize the current local pipeline, so tests must include existing uncommitted changes.

- Stage 5 cleanup RED 2 failures then GREEN. Final focused regression: 131 passed; 7 existing voice failures separately confirmed in original-behavior baseline. Product modules compile, diff whitespace check passes.
- Stage 4 completed with unverified output AI result (ValueError); sampled frames show late handshake relative to the requested closeup interval. This optimization does not establish final-model direction compliance.
- Stage 5 final 431ba3f2-6362-4bc1-a10e-8933327d6a0b completed. 13,910 characters, input review passed, cast linked 2/2, legacy_replay_skipped observed. Output AI evidence unavailable (ValueError), compliance unverified.
- Live tests total: 1 new previs completed, 5 final requests, 4 completed MP4s, 1 pre-WAN failure corrected in the following stage. All 4 MP4s decode successfully. Current code retained on owned local test server port 9003. Main local 9000 and production were not restarted/deployed.
- Detailed results: review-artifacts/sequential-optimization/results.json. No all-quality-pass claim; no audio semantic verification.
