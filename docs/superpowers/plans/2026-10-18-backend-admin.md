# Backend administration implementation plan

**Goal:** Add standalone password-and-authenticator administration, live settings,
an OpenRouter embedding selector, and an admin-only chat demo without a database.

**Architecture:** Persist private JSON files in the existing `data/state` volume.
Cache environment defaults and overlay committed runtime settings per request.
Prepare a named Meilisearch embedder before atomically activating its settings.

**Constraints:** Existing WordPress chat tokens remain scoped to storefront chat.
OpenRouter credentials remain server-side. Existing source documents and ingestion
ledgers must survive model changes. Production admin cookies require HTTPS.

## Authentication

- Implement `state_files.py` for locked JSON reads and atomic mode-600 writes.
- Add `services/admin_auth.py` and `admin_setup.py` with scrypt password hashing,
  TOTP verification, persisted failed-attempt limits and revocable hashed sessions.
- Add `admin_access.require_admin` to both demo chat endpoints and all admin APIs.
- Require exact configured Origin and session CSRF token on authenticated writes.
- Test TOTP vectors, replay, throttling, session expiry, logout, origin checks,
  unauthorized route access and static HTML bypasses.

## Runtime settings

- Add validated `runtime_config.py`, embedding catalog/probe service and settings
  coordinator; reject unrecognized fields and stale revisions.
- Expose model, keyword mode, semantic ratio, evidence count, temperature and timeout.
- Persist a pending Meilisearch task before accepting a model change, and activate
  only after explicit task success. Failure preserves the previous configuration.
- Pass one settings snapshot through search and generation; honor active embedder
  names during both retrieval and later CLI imports.
- Test real temporary JSON storage and mock provider/network boundaries.

## Interface and deployment

- Add `/admin/login`, `/admin`, `/admin/chat` with existing BeanFF styling.
- Load current catalog into a labeled select; preserve deliberate model choices.
- Show pending/failed/active states and provider-cost implications of re-embedding.
- Add private session checks, CSRF headers and logout to the demo.
- Integrate optional first-run enrollment into `start-server.sh` and document
  enrollment, HTTPS origin, recovery and persistent-state backups.
- Run Python regression tests, JavaScript syntax checks and browser checks against
  an isolated local test server with synthetic credentials and provider fixtures.

## Verification record

- Implemented standalone password + TOTP; the earlier WordPress-admin proposal is superseded.
- Authentication and runtime storage verified on Windows and in a network-isolated Linux container.
- Real Meilisearch 1.54.2 tests preserve old vectors/documents on success and failure.
- Integrated headless browser verification exercised real local authentication,
  saved runtime values, staged model activation, authenticated chat, logout and
  TOTP replay rejection. Provider calls used synthetic fixtures.
- Desktop and 390px mobile layouts were inspected; no JavaScript errors observed.
- Final regression: 108 backend tests passed; 36 auth/settings checks also passed
  in Linux. JavaScript and Bash syntax checks passed. The widget's two mocked
  integration tests passed; its optional paid-provider test remained skipped.
