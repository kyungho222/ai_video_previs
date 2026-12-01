# Scene diagnostics transport

JSON artifact publication is unsupported by Higgsfield (only JPEG, PNG, MP4).
The scene exporter now saves complete JSON in a named Blender Text datablock,
with a fake user to preserve it in the committed blend. The execution response
contains only name, character/byte counts, SHA-256 and a small validation summary.

The backend reads 8,192-character slices via query_python, verifies revision,
ordering, lengths and the final hash, and atomically saves the UTF-8 JSON under
runtime/diagnostics/scene-results/<jobId>/previs-diagnostics-<jobId suffix>.json.
A verified local cache avoids repeated queries. Existing inline/legacy artifact
results remain readable. Camera and mapping consumers receive the full original
dictionary. Render guards are refreshed after diagnostic queries. No extra AI,
scene redesign, input-code splitting or validation removal.

Validation: 47 focused tests passed, including large Korean/emoji payloads,
small query results, exact reconstruction, cache reuse and stale revision
rejection. Actual Higgsfield get_project verification was blocked by
PROJECT_AUTHORIZATION_CONFIGURATION_INVALID (503). Remote text persistence and
end-to-end rendering remain unverified; no live scene mutation was performed.
