# Common physical defaults

Base: current residual camera/validation changes on 80e88b9. No final-video, authentication, model API, or diagnostic transport changes.

- [x] Confirm prior physics was opt-in via collision_free requirements and could not establish closed-volume containment.
- [x] Reproduce overlapping geometry without such requirements and verify missing default validation.
- [x] Keep default pairs implicit in Python; reuse evaluated meshes, BVH, supports, parent/seat/grip/contact contracts.
- [x] Check every actual frame, including initially overlapping objects, motion and terminal states. Use real mesh occupancy, not screen occlusion or AABB overlap alone.
- [x] Separate authored contacts/interior relations, explicit pair/time-scoped exceptions, physical mismatch and insufficient geometry.
- [x] Preserve placement and action purposes where a safe correction cannot be justified; emit warnings instead of arbitrary movement.
- [x] Complete generic geometry and archived scene regressions, payload/hash checks and document limitations.

No new rigid-body simulation. Between-frame swept bounds raise unverified only; no continuous collision guarantee. Solid proxy geometry cannot establish an authored free interior, so this remains unverified rather than a false collision or a false pass. Existing deterministic support/relative-motion correction stays in place.

Artifacts: review-artifacts/2026-12-02-physics/. No extra model calls or remote runs.
