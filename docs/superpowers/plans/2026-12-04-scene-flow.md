# Continuous scene flow implementation plan

**Goal:** Treat shots as intervals of one evolving situation, preserving state and explicit outcomes across camera cuts.

**Architecture:** Extend existing authored direction with global context and sparse source-backed endpoint conditions. Reuse root tracks and sampling. Preserve explicit destinations, posture/support/ownership and legacy inputs. Unresolved or unmeasured goals never count as success. No new product module or AI stage.

- [x] Test legacy invariance, chained endpoints, missing locomotion, camera cuts, explicit destination conflicts, cycles and insufficient measurements.
- [x] Add sparse flow fields to existing schema and planning example/policy.
- [x] Resolve endpoint dependencies in existing state/compiler paths and after layout correction.
- [x] Link measurements to existing audit and forward context/outcomes to final delivery and review.
- [x] Run local regressions; no remote AI, paid rendering, deployment or restart.

Local verification: see pytest results and review-artifacts/scene-flow/local-replay.json. No remote AI or MP4 regeneration performed. Existing jobs without structured endpoints remain unchanged.
