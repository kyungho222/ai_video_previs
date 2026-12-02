# Generation pipeline module refactor

**Goal:** Implement the scenario/previs/video structure approved in chat without changing generation behavior.

**Architecture:** Domain routes own HTTP validation, workflows own ordering and persistence, and focused modules own generation/execution/submission. Flat legacy modules delegate to canonical owners; no duplicate implementations. Shared storage, authentication, model gateway and resource files stay in place.

**Constraints:** Same endpoints, schemas, prompts, budgets, API calls, retries, receipts, IDs, media paths and paid-submission guards. Local mocks only; no external generation or server restart. Work in the user's current workspace. No automatic commit/push. Existing ignored tests remain ignored.

## Tasks

- [x] Capture pre-refactor prompts, public routes, source function bodies and compile output; add failing module ownership tests.
- [x] Scenario: routes/workflow/generation/contract/policy/admission/sessions, preserving admission reuse and usage finalization.
- [x] Previs: routes/workflow/planning/policy/adaptation/execution/compiler/projects/rendering/diagnostics; extract service job lifecycle from app composition.
- [x] Video: routes/manager/workflow/preparation/guides/prompts/submission/results/models/policy/media, retaining single-start-image policy and submission lease guard.
- [x] Replace cross-pipeline agent utility imports with actual shared owners; retain flat import compatibility.
- [x] Run behavioral, route, source-equivalence and local regression tests, document owners and limits.

## Verification

New tests: `tests/test_generation_modules_local.py`; existing auth, diagnostics, duration and voice-overlap suites. Baseline expectations are captured under ignored `ai_video/runtime/generation-refactor/` before implementation. Compare AST of moved implementations ignoring imports/docstrings, exact policy constants, generated Python and provider prompt output. Exercise successful/failed scenario work, previs execution boundary, provider resume/cancellation, lease rejection and one-time submit using mocks.

## Execution record

- User approved displayed structure with “적용”. No extra design approval needed.
- Existing nested folders contain only bytecode, no Python implementation; stale nested-package tests describe a different architecture and are not treated as a passing baseline.
- Baseline commit: cbfdd22. Working tree clean at start.
- New boundary tests first failed: 20 failures before extraction. Existing local regression baseline remained green after extraction.
- Separated `previs/jobs.py` from the AI workflow to keep service-task archival and leases independent from model orchestration; added video errors/validation modules as actual existing owners.
- Found and corrected an extraction regression: save failures must not become provider HTTP 502; a failing route test demonstrated the difference, and the final suite confirms original HTTP scope.
- Final selected local suite: 148 passed in 10.94s. Full OpenAPI equality, exact compiler output, policy values and submission boundary preservation verified.
- Documentation: `docs/generation_modules.md`. No external generation, server restart, commit or push.
