# Authentication module refactor

Move implementations, preserve behavior and all public/legacy imports.
storage.py owns SQLite credentials, expiry, audit and cross-process locks.
client.py owns MCP session, discovery, queue and reconnection.
oauth_flow.py owns authorization redirect/state/callback wait only.
call_wait.py owns connection wait and separate tool/auth wait budgets.
jutsu_auth.py becomes a compatibility facade; __init__ imports canonical modules.
Existing manager/provider/routes/browser modules retain their roles.

1. Strengthen boundary tests to assert implementation ownership and import direction;
   run red baseline (currently missing oauth_flow and call_wait).
2. Extract code without changing constants, API, database path/schema or policy.
3. Run auth, SDK, cross-process locking and previs regressions; AST/diff checks.
No external authentication, paid calls, credentials migration or server restart.
