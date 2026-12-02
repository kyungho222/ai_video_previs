# Scenario / previs / final-video module ownership

Subsequent functional changes and their current verification scope are recorded in
[`previs_direction_consistency.md`](previs_direction_consistency.md). The verification
below records the earlier pure module-refactor milestone.

Implemented the structure approved on 2026-12-01. All paths below are relative to
`ai_video/video_higgsfield_jutsu/python_backend`.

## Entry points and responsibilities

| Stage | Module | Responsibility |
| --- | --- | --- |
| Composition | `app.py` | Service configuration, shared resources, lifespans, router wiring, usage-history API and console serving |
| Scenario | `scenario/routes.py` | HTTP input validation, scene edits and model-error HTTP translation |
| Scenario | `scenario/workflow.py` | Generate within execution slot, finish usage on success/failure, persist session and job IDs |
| Scenario | `scenario/generation.py` | Existing admission-cache integration and scenario AI request |
| Scenario | `scenario/contract.py` | Request/response schemas and output text normalization |
| Scenario | `scenario/policy.py` | Unchanged scenario instructions |
| Scenario | `scenario/admission.py` | Bounded admission cache and admission contract |
| Scenario | `scenario/sessions.py` | Existing session storage format and scenario prompt projection |
| Previs | `previs/routes.py` | Generation, revision, status and previs-media APIs |
| Previs | `previs/agent.py` | Stable agent entry, authentication readiness and workflow instruction loading |
| Previs | `previs/workflow.py` | Admission → planning → execution ordering and public pipeline entry points |
| Previs | `previs/jobs.py` | Service task heartbeat, events, archival, completion/failure and usage finalization |
| Previs | `previs/planning.py` | Existing authored-direction request and bounded local recovery |
| Previs | `previs/policy.py` | Unchanged design prompt and one-design-attempt budget |
| Previs | `previs/adaptation.py` | Existing common adapter boundary, execution correction and state preparation |
| Previs | `previs/projects.py` | Tool invocation and uncertain project-creation reconciliation without duplicate creation |
| Previs | `previs/compiler.py` | Assemble trusted Blender resources; resource directory remains unchanged |
| Previs | `previs/execution.py` | Guarded scene mutation, execution receipts, runtime validation and measured-result retention |
| Previs | `previs/rendering.py` | Existing rendering, bounded review and artifact finalization |
| Previs | `previs/diagnostics.py` | Read-only diagnostics restoration and integrity checks |
| Video | `video/routes.py` | Provider-neutral input, asset, status and result HTTP endpoints |
| Video | `video/manager.py` | Source resolution, public records, scheduling and workflow delegation |
| Video | `video/workflow.py` | Heartbeat, execution slot, existing provider-task resume, cancellation and finalization |
| Video | `video/preparation.py` | Resolve previs execution, assets, character direction, audio and final prompt |
| Video | `video/guides.py` | Existing starting-guide generation, verification and accepted-input selection |
| Video | `video/prompts.py` | Prompt composition, optimization and provider length budget |
| Video | `video/submission.py` | Prepared-media upload and paid submission after persistent lease/phase guard |
| Video | `video/results.py` | Poll existing tasks, download, review and publish results; usage receipts |
| Video | `video/models.py` | Provider capabilities, registry and input validation |
| Video | `video/policy.py` | Unchanged final-video policy, including language and voice rules |
| Video | `video/media.py` | Existing upload, media inspection and public-network validation |
| Video | `video/validation.py` | Existing request/output review implementations |
| Video | `video/errors.py` | Shared video exception and input-limit definitions |

The three domain `__init__.py` files are intentionally lightweight. Importing a
domain does not start OAuth, generation or a background worker.

## Data flow

```text
scenario/routes → workflow → generation → shared model client
                       └── sessions + existing usage registration

previs/routes → Service.execute → workflow.execute_job (jobs)
                                      └── agent → workflow.run
                                                     ├── planning → adaptation
                                                     └── execution → compiler/projects
                                                                      └── rendering/diagnostics

video/routes → manager → workflow
                          ├── no provider ID: preparation → guides/prompts
                          │                                  └── submission
                          └── existing provider ID: results (poll only)
```

`SubmissionInputs` is an explicit Python data handoff, not another AI payload.
It carries the prepared prompt, unchanged execution/media facts and metadata
into submission. It performs no additional model call or interpretation.

## Compatibility and removed duplication

The following original filenames now contain only a six-line import alias:

```text
shortform_scenario → scenario.generation
shortform_routes → scenario.routes
scenario_admission → scenario.admission
scenario_session → scenario.sessions
agent → previs.agent
scene_pipeline → previs.workflow
scene_compiler → previs.compiler
scene_diagnostics → previs.diagnostics
previs_finalization → previs.rendering
video_generation → video.manager
video_preparation → video.preparation
video_routes → video.routes
video_results → video.results
video_prompt → video.prompts
video_validation → video.validation
video_models → video.models
video_policy → video.policy
video_media → video.media
video_errors → video.errors
```

Old and new imports resolve to the same canonical module object, including
exception types, registries, classes and compatibility exports. Implementations
are not copied between the old filenames and the new packages. Symbols split
into separate owners remain importable through relevant compatibility exports;
patches/tests targeting their dependencies should target the new owner module.

`camera_reference.py` and the video manager now import remote-tool/model helpers
from their actual owners instead of importing the previs agent as a utility hub.
Shared adapters, repositories, authentication and `resources/` were reused rather
than moved or rewritten. The console HTML/JS was not changed.

## Verification

Local combined suite: **148 passed**. This is the selected regression suite, not
a claim that every historical test in the repository passes.

- Original/new complete OpenAPI documents are equal.
- 123 service route/method/status entries match the captured baseline.
- Nine policy/budget values and a representative final prompt match exactly.
- Fourteen moved function bodies preserve original control flow after import relocation.
- The preparation/submission split preserves every original statement on each side of its boundary.
- Compiled remote Python matches the original compiler byte-for-byte; it also compiles locally.
- Actual scenario-generation and previs-planning/execution functions run with mocked external boundaries, preserving call counts, object/project/operation IDs and guards.
- Submission tests cover video, images, spatial and spatial-motion references, one starting image, and zero paid submissions when the lease guard rejects the operation.
- Provider-task resume bypasses preparation/submission; cancellation releases the lease and finalizes usage.
- Scenario completion/failure finishes usage; storage failures remain distinct from model failures.
- Existing authentication, diagnostics, duration, audio-overlap and model-error regression tests pass.
- All 35 domain modules parse/import successfully and pass a global-symbol check.

Command used:

```powershell
C:/Python314/python.exe -B -m pytest tests/test_generation_modules_local.py tests/test_auth_current_pipeline.py tests/test_auth_stabilization.py tests/test_jutsu_reauthentication.py tests/test_jutsu_module_boundaries.py tests/test_scene_diagnostics_artifact_local.py tests/test_scene_diagnostics_chunks_local.py tests/test_previs_duration_local.py tests/test_voice_overlap_local.py tests/shared/test_model_error_logging.py -q -p no:cacheprovider --tb=short --basetemp=ai_video/runtime/generation-final1
```

Baseline source/policy/route fixtures are local development artifacts under
`ai_video/runtime/generation-refactor/`; tests and runtime remain excluded by the
repository's existing Git ignore rules. Historical nested-package tests refer
to an older architecture that was absent before this refactor; they were not
rewritten to hide failures or counted in the passing suite.

No paid AI/image/video request, live OAuth flow, real MP4 generation or server
restart was performed. Generation quality and production provider behavior
still require normal runtime observation after deployment/restart. API formats,
storage formats, model budgets, language rules, retry limits and the existing
single-start-image policy were preserved. No commit or push was performed.
