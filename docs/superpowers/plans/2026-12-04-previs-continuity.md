# Previs continuity repair implementation plan

Goal: Repair the archived argument execution using existing scene and guide paths, without another model call or paid render.

- [ ] Add failing regressions for missing relative move targets, root-preserving turns, and initial-facing turn deltas.
- [ ] Repair existing relative destination resolver and shared motion sampler; preserve explicit absolute movement.
- [ ] Connect explicit prop release to its declared support destination and preserve initial grips until release completes.
- [ ] Strengthen existing guide comparison with measured current-frame geometry, preserving the existing verification call budget.
- [ ] Retain requested camera retreat through existing camera movements and verify focus/state after correction.
- [ ] Replay archived response, run relevant local regressions, check remote bundle size, and report limitations without regeneration.
