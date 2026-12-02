# Design sheet asset picker implementation plan

**Goal:** Add DB-backed background, object and character selection below the existing video asset controls.

**Architecture:** Read active shared design sheets from the fixed `chatty.stylesheet` table. Resolve the account from `dbname`/`db_name`; `dev_user` uses php8 and `testchatbot1` uses test. General accounts have a configured path but stay disabled. Listing returns metadata only. Selection queues metadata only. Final video submission accepts a category array and imports bounded original FTP images into the existing asset store before guide preparation. Existing uploaded UUIDs remain supported.

**Tech stack:** FastAPI, PyMySQL, Python ftplib, existing VideoAssets, browser ES modules and responsive CSS.

- [x] Add isolated catalog/FTP service with fixed scope, parameterized SQL, read-only transactions, bounded transfers and safe errors.
- [x] Expose metadata list and selected-ID import endpoints through the existing video router.
- [x] Add a reusable frontend picker with dbname input, three categories, pagination, selection feedback and existing asset preview integration.
- [x] Update both console pages and module cache versions, preserving existing layout changes.
- [x] Verify alias/scoping, disabled general accounts, unavailable rows, path traversal, transfer limits, existing asset validation and frontend request/selection flow.
- [x] Perform one authorized real metadata lookup and ID 13 FTP import without generating a paid video or writing usage records.

Account paths:
- dev_user: `/home/php8.han.kr/www/ai/uploaded_files/stylesheet`
- testchatbot1: `/home/test.han.kr/www/ai/uploaded_files/stylesheet`
- other: `/home/aniestkh.han.kr/www/ai/uploaded_files/stylesheet` (not enabled)

No image prefetch during listing, no AI call, no DB writes. Credentials stay in server environment. DB names select a predefined scope, never an SQL schema or arbitrary FTP path. Only `user_id=0` shared entries are exposed until authenticated member scoping is available.

Verification: 22 Python checks passed; original images imported for php8 sheet 13 (1448×1086, 2,019,607 bytes) and test sheet 10 (693×410). Actual browser UI with mocked API passed 320/390/760/1440px and confirmed UUID submission alongside manual uploads. No paid generation, DB writes, server restart, commit or deployment performed.

Follow-up: deferred downloads to the final video generation submission; normalized category type/stylesheetid entries, preflight scope/type checks and persisted IDs for accepted-request retries. Server restart remains prohibited.

Superseding host policy: stylesheet requests no longer use dbname/db_name. Read each row host from chatty.stylesheet and resolve its fixed php8/test/general FTP directory independently. Remove the picker database field; preserve unrelated usage/work-settings db_name. Mixed php8 ID 13 and test ID 10 imports verified on real FTP. General host routes remain disabled. 41 checks and final-button browser test passed.

Final path policy: admin.chatty.kr -> /home/chatty.kr/admin/ai/uploaded_files/stylesheet; every other valid stored host -> /home/{host}/www/ai/uploaded_files/stylesheet. General accounts are enabled; unavailable directories produce an access error without fallback. No server restart.
