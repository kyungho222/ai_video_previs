# Authentication stability audit and bounded repairs

Keep OAuthClientProvider, existing public client/storage, HTTP routes and API key
authentication. Reproduce before modifying. Never contact live OAuth or submit video.

Confirmed baseline: local reauthentication tests fail; no saved absolute token expiry,
no cross-client refresh lock; SDK clears tokens even on refresh 503; callback queries
reach access logs; close leaves a connected status; mid-call OAuth cannot restore
connected and queued calls fail instead of waiting. Auto-approval ON without profile.

Implement bounded additions: private persistent metadata/events and host-shared lock;
SDK subclass for expiry restoration, token rotation, transient-failure distinction;
client wait/reconnect state with no mutation replay; recover read-only operation by
existing project/operation IDs only; safe callback/SDK logs and status/probe separation.
Use existing tests plus current flat-backend tests. Do not implement a new login system
or guess ownership from sessionId. Report missing ingress/job ownership, Windows ACL,
multi-host limitations and unknown submission outcomes explicitly.

Validation: MockTransport with real installed MCP OAuth SDK; fake MCP sessions for
disconnect/reauth; cross-process file-lock test; key-error and existing scene tests.
No commits, live browser approval, production ACL changes or server restart.
