# Remaining pipeline optimization implementation plan

> Execute inline with TDD, using the existing local checkout and preserving prior changes. User approved continuing all remaining optimization, with a real local video test after each stage.

**Goal:** Reuse unchanged preparation evidence, store duplicate prompt text once, and remove redundant local conversions without losing compatibility or safety checks.
**Architecture:** Extend existing guide manifest, VideoJobs repository and preparation functions. No new product modules or cache tables. Public/internal decoded job structures stay compatible. Raw execution data, final policies, source/submit integrity checks and uncertain validation states remain intact.
**Spec:** Preceding pipeline review, partial completion report and user's instruction to continue remaining items.

## Review focus
- Changed image bytes, reference video, model, policy, source, appearance or prompt must invalidate reuse.
- Semantic guide failures, missing/tampered files and explicit repair requests cannot be reused as successful evidence.
- Storage dedup must never replace distinct historical prompt variants or modify caller-owned metadata.
- Restart/resume and old database rows must retain the same decoded job fields.
- Local conversion cleanup must preserve execution binding checks and independently measured evidence.

## Stages
- [x] 6. Add existing-source guide manifest reuse and exact-input review-result reuse through VideoJobs. Test cache hits/misses, tampering, failed checks, model/reference changes, then actual local final video.
- [x] 7. Deduplicate exact equal prompt copies only at repository JSON serialization; keep submittedPrompt plus explicit versioned references, restore copies on decode, accept legacy rows. Test SQLite raw size, round-trip/update/publish/restart, distinct variants, then actual local final video.
- [x] 8. Reuse already resolved source and validated execution core for binding attachment; remove normal selected-path unused camera/budget conversions where no consumer exists. Preserve preflight and submission guards. Regression and actual local final video.

## Boundaries
- No production deployment, no restart of unowned local server 9000, no mass migration/deletion, no unsupported provider parameters.
- Use owned test server 9003 and existing 15s fixture/source/assets for comparison.
- Generated MP4 and direction compliance are separate outcomes. Audio semantics stay unverified unless actually listened to.
- Log actual calls, prompt characters, selected/reused evidence and storage size. Do not claim global token savings from one nondeterministic generation.

## Ledger
- Initial inspection: guides across prior stages 1/3/4/5 have identical input fingerprint 067f52bad4fadce9e615d793e6f2fc2923e55d3391040e550790dc6b0ae74163, but each regenerated images and mapping. Existing input-review fingerprint includes images but omits model and reference-video bytes. Fix these before cross-job reuse.
- Stage 6 RED: 8 failures; GREEN: 139 related tests passed. Guide reuse requires same source/input fingerprint, implementation/presentation policy signature, unchanged file hashes and all six semantic checks true. Unverified geometry stays unverified. Existing manifest schemas remain readable; old manifests without policy evidence are excluded from cross-job reuse. Input review reuse is exact-context only and now includes model/reference bytes. Cache DB/file errors fall back to normal preparation.
- Stage 6 live fb38c107-eb71-488a-b97d-36671bf4b0f5 completed, input review passed. Current policy cache warmed. Manual frames show an unrequested subtitle around 6s and late handshake; output AI evidence unavailable. No final-quality-pass claim.
- Stage 7 RED: 3 failures after normalizing JSON encoding for fair size comparison. GREEN: 15 focused tests passed. Metadata encodes only exact duplicate copies of submittedPrompt into versioned digest-checked references; decode restores existing fields. Distinct older variants and old rows remain unchanged. New fixture metadata: 248,343 -> 185,323 UTF-8 bytes (63,020 bytes saved), exact round-trip equality.
- Cache reuse also checks registration metadata (label/appearance/intro/object linkage/crop/layout), because identical image bytes do not establish unchanged registration facts.
- Stage 7 first live be038439-01c7-46d7-89ce-b552a1b45740 failed before WAN: missing Path import on the first real cache hit. Reproduced in an integration test and fixed. Retry a7b3f0be-5042-4ba2-b1ab-6c59c41fe277 completed: guide and input-review reused from stage 6; no image generation/mapping/guide verification/input review calls. Model usage is admission + WAN + one output review only. Actual SQLite metadata 173,499 vs expanded 236,519 UTF-8 bytes; decoded prompt compatibility verified.
- Stage 8 RED 3 failures then GREEN 26 focused tests. Binding projection uses validated execution IDs without rebuilding all samples; selected preparation uses one source snapshot and avoids unused legacy camera serialization/budget calculations. Source/contract verification at submission remains fresh.
- Stage 8 live 22349dee-4b40-44ea-8c84-3c8953ed8a94 completed. Reuse preserved. Broad regression: 477 passed, 108 failed, 1 skipped; exact failure names equal the pre-existing baseline (no new failure names).
- Ruling: Investigate repeated output-review ValueError with the existing single call, captured by the QA host without changing its payload. Actual stage 8 returned six valid categories (missing cast) plus six observations; current all-or-nothing validation discarded them. Add one corrective stage 9: missing/malformed/duplicate categories become unknown, valid failures and observations survive, and no extra AI repair call is added. Keep output cache version separate from input review so its successful cache remains reusable.
- [x] 9. Partial output-review recovery: red/green tests for recorded missing cast and duplicate/invalid rows, one real final video test, preserve unknown/violated outcomes rather than false passing.
- Stage 9 RED 2 failures then GREEN 18 focused checks; final relevant regression 156 passed. Stored stage 8 AI response replayed against actual MP4/previs with Python metrics/sampling, no external calls: 7 checks retained, cast=unknown, 6 observations preserved, issues_found/violated, no ValueError. Missing/duplicate/invalid categories never become pass; valid issue findings survive. Final output cache has its own version so the input-review cache is not invalidated.
- Stage 9 live a49d518b-261e-4e88-9eba-f738d643dab7 submitted with both preparation caches hit; result pending. No extra AI repair/reanalysis call was introduced.

- Stage 9 live completed: a49d518b-261e-4e88-9eba-f738d643dab7. Output review now issues_found, 7 checks retained, staging and camera findings recorded rather than discarded as unavailable. Preparation cache hits retained; no extra repair AI calls.
- Final evidence: 156 focused tests passed. Broad run 479 passed / 108 existing failures / 1 skipped; no new failure names compared with original baseline. Four new MP4s decode successfully. One failed cache-hit attempt before WAN was fixed and retested.
- Same-input measured repeat: Gemma input 37,998 -> 13,152 tokens (65.4% reduction), image generation 2 -> 0 calls. This is an exact reuse case, not a guarantee for novel requests.
- Result artifacts: review-artifacts/sequential-optimization/results-remaining.json and stage9-final.mp4. Old rows unchanged, new writes compact prompt copies, legacy decoded API fields preserved. Final video quality remains violated/unverified where appropriate; no audio listening claim.
