# Previs residual execution fixes

Base: 80e88b9. Scope: existing common camera and measured validation, with no model calls, final-video changes, object relocation or timing redesign.

## Evidence and implementation

- [x] Reproduce camera candidate/final visibility disagreement using saved vehicle/dog response.
- [x] Isolate animated lens leakage across sampled frames; set the shot lens before candidate fit and every candidate ray evaluation.
- [x] Evaluate all fixed-shot frames; supply alternative angles for groups without human actors. Keep explicit world/relative direction and deliberate occlusion.
- [x] Reproduce false visibility pass for two in-focus boxes; ignore only the tested object's own geometry during ray traversal.
- [x] Retain actual occlusion measurements separately from intentional-occlusion failure policy.
- [x] Add failing tests for missing seat, preparation, partial ground/object measurements; distinguish unverified from matched.
- [x] Preserve existing timing, pointing/grip/contact and recovery receipt behavior; run the prior regression suite.
- [x] Complete final Blender measurements, compare unchanged execution plans and dependent transforms, and refresh the review from those exact measurements.

Final runtime validation already replaces the previous run's result in previs/execution.py and invokes audit_execution_measurements on that run. No production structure change is needed for this path. Old local audit files were review artifacts, not the production final verdict.

Artifacts: review-artifacts/2026-12-02-residual/. No restart, deployment, commit or push is part of this change.
