# Python Scene Finalization Implementation Plan

**Goal:** Treat model output as a candidate; finish deterministic ownership, identity, action and timing invariants in Python before rendering and delivery.

**Approved design:** User approved the preceding six-part correction proposal and requested two local end-to-end video tests, plus one test per discovered problem. Keep existing modules, policies, assets and provider adapters; no production deployment.

**Architecture:** Reuse authored-direction normalization, initial ownership, execution links, channel sampling, bounded partial completion, and delivery diagnostics. Never guess ambiguous identities or delete unmet requirements. Preserve raw responses and record repairs. Normal calls do not gain another AI stage.

## Tasks
- [x] Reproduce 35170b72: human parented to held prop freezes root; bow becomes crouch; student role/name linkage absent; 15-to-5-second mismatch.
- [x] Repair ownership/attachment conflicts using source-backed ownership, including cached execution links; preserve valid rider/vehicle relationships. Verify actual sampled movement after repair.
- [x] Reuse subject label/role evidence for explicit identity aliases; retain uncertainty for ambiguous matches. Keep action target independent of camera focus.
- [x] Connect transient posture intent to existing motion and recovery functions; preserve ongoing seated/crouched states when explicitly requested.
- [x] Consolidate remaining recoverable semantic problems within the existing bounded repair path. Keep unresolved results visible and separate media completion from request compliance.
- [x] Check duration feasibility and preserve explicit duration overrides; expose timing conflicts without silently dropping dialogue.
- [x] Run focused regressions, then start local server and generate two complete previs-to-final-video tests with supplied assets and supported settings. Add one test after each discovered defect. Inspect actual frames and diagnostics; mark audio unverified unless listened to.
- [x] Report changed files, AI calls, results, and remaining limitations. No production restart/deploy or unrelated changes.

## Verified outcome

203 local regressions passed. Actual WAN outputs B, F and G2 were generated; F/G2 remain direction-compliance violations, not quality passes. See review-artifacts/python-finalize-e2e/검증결과.md for exact jobs, manual-frame findings, and unresolved limitations. Audio was not listened to. No production deployment.
