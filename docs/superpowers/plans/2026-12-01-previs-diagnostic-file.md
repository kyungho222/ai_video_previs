# Previs terminal diagnostic JSON

Save one sanitized UTF-8 JSON per previs request immediately before publishing success,
failure or cancellation. Reuse existing job fields and AI exchange events; never call AI.
Four ordered areas: AI meaning, Python execution, asset mapping, final video input.
Evidence availability is distinct from validation success. Downstream stages not run at
previs completion are not_started. Preserve raw responses and normalization audits.
Use unique temporary files and atomic replacement in runtime/archive; a write failure
is logged and exposed without replacing the original generation outcome.

1. Add diagnostic builder/writer and tests for evidence, missing stages, redaction,
   token counts, failed output budgets and atomic file persistence.
2. Hook api/service.py before each store.finish, including cancellation. Test actual
   lifecycle ordering with a local fake agent and no network.
3. Run focused regression tests and report storage location and scope limitations.
