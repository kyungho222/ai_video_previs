# Preserve confirmed previs direction through final generation

User-approved scope: implement the detailed consistency specification in chat, with no scenario-specific keywords, extra interpretation AI call or additional guide images. Work on top of the uncommitted domain refactor; preserve it. External generation remains disabled for this development session.

## Implementation

- [x] Extend existing `previs_reference.py` with a validated/hash-pinned execution contract from stored execution design and evaluated Blender samples, separate measured facts, sampled action state and deferred user intent; preserve IDs and exact numeric/time conventions.
- [x] Enrich existing runtime composition samples at action/camera boundaries with measured transforms and joints; improve common sampler state/heading continuity without inventing actions.
- [x] Route native previs timelines and final prompt through that execution contract regardless of reference delivery mode. Reuse existing asset mapping, preserve confirmed bindings, and keep contract text outside AI rewriting/compaction.
- [x] Audit actual provider media payloads. Retain one-start-image policy; record that Wan first-frame and reference-video modes are mutually exclusive, rather than implying both were sent. Recheck hashes/IDs before paid submission.
- [x] Reuse the existing final review call for identity/semantic observations. Compare structured timed observations in Python against the execution contract; record generation outcome and direction compliance separately. Missing measurements/empty checks must be unverified.
- [x] Add local failure/regression fixtures for first visibility, solo framing, identity/order drift, cuts, state continuity, concurrency, payload guards and no-extra-AI behavior. Use synthetic local MP4s where useful; no remote paid requests.

## Provider evidence

Verified 2026-12-01: https://www.alibabacloud.com/help/en/model-studio/wan3-video-generation-api-reference/ material combinations: first_frame/last_frame cannot be combined with reference_image/reference_video/reference_audio/file/link. Reference video is a generative reference, not a guaranteed deterministic camera/animation controller.

## Verification constraints

No invented original 3D IDs for uploaded MP4s; absent native execution data is explicitly unverified. Projected presence is not proof of visibility or contact. Image-only review cannot prove audio/lip sync. Native source mutation after confirmation must be rejected before submission, not repaired by guessing. Existing generated artifacts remain untouched.

## Completed local verification

- Selected related regressions: **180 passed, 3 deselected in 16.24s**. The three exclusions assert historical identical function bodies for guide preparation, output review and submission extraction; these bodies intentionally changed. Their behavior is covered by the new consistency tests. This is not a claim that the entire repository suite passed.
- Remote Python assembly compiled successfully: basic 222,508 bytes, archived execution 226,264 bytes; both below 256 KiB. This is a syntax/size check, not a Blender rendering run.
- `git diff --check` passed. External AI/video generation, server restart and Git commit/push were not performed.
- Implementation details and remaining runtime limits: `docs/previs_direction_consistency.md`.
