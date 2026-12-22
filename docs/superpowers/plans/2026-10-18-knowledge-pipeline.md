# Knowledge pipeline implementation plan

> **For agentic workers:** Use superpowers:subagent-driven-development for isolated implementation and review tasks. Execute continuously; user approved implementation.

**Goal:** Deliver admin source management, portable labeling and a resumable RAG worker.

**Architecture:** Portable per-source bundles are authoritative. An independent polling worker holds a process lock, persists checkpoints per unit, and serializes index publication. FastAPI exposes authenticated management routes and a small admin knowledge page.

**Tech Stack:** Python 3.12+, FastAPI, Pydantic, Meilisearch, existing atomic JSON utilities, OpenRouter, youtube-transcript-api, yt-dlp, pypdf, python-docx.

## Global constraints

- Human annotations belong in data/sources, never only data/state or Meilisearch.
- JSON and code remain valid and are never executed. Preserve raw attachments/revisions.
- No default provider model, no silent fallback model, no successful empty extraction.
- Resume at committed stage/unit boundaries. Replayed index writes must be idempotent.
- Existing admin session/origin/CSRF checks protect every mutation.
- No Git repository exists at backend or its parent: edit in place; no commits/worktree creation possible.

## Tasks and verification

### 1. Portable source store and format-aware extraction
Files: app/knowledge/{store,formats,acquisition}.py; tests/test_knowledge_{store,formats,acquisition}.py.
Interfaces: extract_file(path)->list[dict] with key/content/kind; replace_unit(path,key,content)->None; acquire_youtube(url,directory,config,settings)->list[dict]. Store owns atomic bundle writes and revisions. Keys identify JSON pointers, records, code blocks or text sections. Human labels include input hash, corrected content, topics, status and note.
- [x] Write failing tests for JSON preservation, invalid edits, source write-back, migration with a fresh state directory, unchanged-unit review preservation and URL normalization.
- [x] Run focused unittest discovery; implement store and extraction until tests pass.

### 2. Resumable worker and safe index publication
Files: app/knowledge/{processing,worker,indexing}.py; tests/test_knowledge_worker.py.
Interfaces: Store(root); Worker(base_settings, store, sink, processor).run_once(); sink publishes SearchDocument records and reconciles asynchronous tasks. Worker checkpoints extraction and each processed unit, uses source revisions to avoid applying stale results.
- [x] Write tests that interrupt after extraction, between cleaned units and after index submission; reconstruct worker and assert completed external work is reused.
- [x] Implement bounded retries, restart recovery, retained source documents, safe full rebuild and annotation precedence.
- [x] Extend SearchDocument, retrieval filters and CLI to include managed records. Test existing seed compatibility and exclusion of pending/rejected content.

### 3. Admin API and knowledge UI
Files: app/routers/knowledge_admin.py; app/ui/knowledge.{html,js,css}; app/main.py; tests/test_knowledge_routes.py.
Interfaces: GET/POST /api/v1/admin/knowledge/sources; GET/PUT /sources/{id}; PUT /sources/{id}/labels/{key}; POST /sources/{id}/retry; POST /rebuild; GET/PUT /config. Upload uses multipart; file replacement uses PUT /sources/{id}/file. GET source detail includes units with labels and revision for optimistic concurrency.
- [x] Add route tests for auth/CSRF, upload limits, invalid structure, traversal prevention, stale revisions and label persistence.
- [x] Implement source list, uploads/URLs, progress/errors, unit editor, topic/review controls, settings and retry/rebuild actions using safe DOM text rendering.
- [x] Check JavaScript syntax and exercise actual UI with a local isolated fixture server.

### 4. Deployment, documentation and review
Files: pyproject.toml, uv.lock, docker-compose.yml, README.md, .env.example.
- [x] Persist sources alongside state; add independently restartable worker service and CLI command.
- [x] Run full unittest discovery and targeted UI checks; review data loss/concurrency/restart edges and fix findings.
- [x] Document supported formats, model setup, migration/backup, labeling and rebuild semantics with honest provider limitations.

## Completion evidence

- Full Python suite: 196 tests passed (data/tmp/knowledge-final-tests.log).
- Frontend behavioral tests: 4 passed; JavaScript syntax and uv lock validation passed.
- Real browser/API smoke: JSON upload, manual correction/approval, canonical download, reload persistence, desktop/mobile layout, no JavaScript errors.
- Isolated real Meilisearch v1.54.2: publication, pagination cleanup, retained-state index recovery, staging rebuild and swap markers passed without provider calls.
- Review findings resolved: raw correction/provenance retention, JSONL/text locator changes, numeric-line preservation, URL identity handling, completed-index audits, persistent per-row backlog errors and retirement of legacy YouTube duplicates.
- Existing test isolation fixed: LiteLLM loads local environment values; startup test fixtures now explicitly request blank embedding configuration.
- Backend is not a Git repository, so no commit, worktree or PR was created. No production deployment or paid provider validation was performed.
