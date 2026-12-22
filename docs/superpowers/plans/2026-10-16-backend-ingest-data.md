# Backend Ingest Data Organization Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [x]`) syntax for tracking.

**Goal:** Move current ingest sources under `backend/data`, make no-argument ingest use them, and persist deployment-local file hashes so unchanged sources are skipped while retained YouTube text sources can be indexed without downloading video again.

**Architecture:** Keep durable seed and YouTube text sources under `data/sources`, transient YouTube acquisition work under `data/tmp`, and an atomic file-hash ledger under `data/state`. Loaders return documents grouped by source file; the CLI compares each group’s SHA-256 with the ledger, upserts only changed/new source files, and records success after Meilisearch tasks complete. A rebuild ignores and refreshes the ledger.

**Tech Stack:** Python 3.12, pathlib, hashlib, JSON, Meilisearch Python SDK, Docker Compose.

## Global Constraints

- The CLI defaults to `backend/data/sources`; `--input-root` remains an optional override and points to a source root containing `seed/` and optionally `youtube/`.
- Ingest state is one deployment-local file, not partitioned by `APP_ENV`.
- The ledger is excluded from source control and the built image; a new deployment starts without it.
- YouTube `links.jsonl` is a durable URL backlog with required `source_id` and `url` fields; retained `source.md` is ingested directly.
- Do not implement YouTube video downloading, transcription, or extraction in this change.
- Stable document IDs remain the Meilisearch primary key.
- No new tests are included in this plan; the user has not requested a test run.

---

## File map

- Create `backend/data/sources/seed/` and copy the current JSONL, workbook, and Markdown source files there.
- Create `backend/data/sources/youtube/links.jsonl` as an empty line-delimited JSON backlog and reserve per-video folders for `metadata.json` and `source.md`.
- Create `backend/app/ingest/state.py` for ledger load/save/hash operations.
- Create `backend/app/ingest/sources.py` to return `SourceBatch` objects grouped by relative source path; each batch includes the input paths whose hashes determine that batch's freshness.
- Modify `backend/app/ingest/cli.py` for no-argument defaulting, per-file idempotency, rebuild semantics, and summary reporting.
- Modify `backend/app/ingest/jsonl.py` and `markdown.py` only as required to expose per-file documents and shared Markdown section parsing without changing normalization behavior.
- Modify `backend/.gitignore`, `backend/.dockerignore`, `backend/Dockerfile`, and `backend/docker-compose.yml` so sources ship in the image while generated state/tmp do not, and deployment state persists outside the image.
- Update `backend/README.md` with the no-argument command, data layout, link backlog example, state behavior, and YouTube text-source flow.

## Task 1: Move the current seed inputs and prepare the data layout

**Files:**
- Create: `backend/data/sources/seed/jsonl/recipes.jsonl`
- Create: `backend/data/sources/seed/jsonl/principles.jsonl`
- Create: `backend/data/sources/seed/jsonl/flavors.jsonl`
- Create: `backend/data/sources/seed/jsonl/sources.jsonl`
- Create: `backend/data/sources/seed/coffee_brewing_dataset_v0.1.xlsx`
- Create: `backend/data/sources/seed/数据集说明.md`
- Create: `backend/data/sources/seed/采集作战手册.md`
- Create: `backend/data/sources/youtube/links.jsonl`
- Modify: `backend/.gitignore`
- Modify: `backend/.dockerignore`

- [x] Copy each named source from the project root into its matching seed path without modifying file contents.
- [x] Create `backend/data/sources/youtube/links.jsonl` as an empty UTF-8 file; document future rows as `{"source_id":"youtube:<video-id>","url":"https://www.youtube.com/watch?v=<video-id>"}`.
- [x] Add `data/state/` and `data/tmp/` to `.gitignore` and `.dockerignore`; keep `data/sources/` included.
- [x] Compare the source names and byte sizes in root and seed locations to confirm all seven were copied intact.

## Task 2: Add a deployment-local atomic ingest ledger

**Files:**
- Create: `backend/app/ingest/state.py`

**Interfaces:**
- `sha256_file(path: Path) -> str`
- `load_manifest(path: Path) -> dict[str, str]`
- `save_manifest(path: Path, manifest: dict[str, str]) -> None`

- [x] Implement `sha256_file` by reading the file in binary chunks and returning the lowercase SHA-256 hex digest.
- [x] Implement `load_manifest` to return `{}` when the file does not exist, parse a JSON object mapping relative source paths to digest strings, and raise a clear `ValueError` for malformed JSON or invalid structure.
- [x] Implement `save_manifest` by creating the parent directory, writing JSON to a sibling temporary file, flushing and closing it, then atomically replacing the target file.
- [x] Key entries by source-root-relative POSIX paths so paths remain stable across Windows and Linux deployments.

## Task 3: Load documents grouped by source file

**Files:**
- Create: `backend/app/ingest/sources.py`
- Modify: `backend/app/ingest/jsonl.py`
- Modify: `backend/app/ingest/workbook.py`
- Modify: `backend/app/ingest/markdown.py`
- Modify: `backend/app/search/documents.py`

**Interface:**
- `SourceBatch(input_paths: tuple[Path, ...], documents: list[SearchDocument])`
- `load_source_documents(source_root: Path) -> dict[str, SourceBatch]`

- [x] Load the four required JSONL files from `source_root/seed/jsonl` as separate groups keyed by `seed/jsonl/<filename>`.
- [x] Load the workbook from `source_root/seed/coffee_brewing_dataset_v0.1.xlsx` as one group keyed by that relative path.
- [x] Load each required seed Markdown handbook separately as its own group so changing one file does not re-upload the other.
- [x] Walk `source_root/youtube/<video-id>/source.md`; parse sibling `metadata.json`, require its `source_url` or `url` to be HTTP(S), split Markdown using the shared heading parser, and create one `handbook_section` per non-empty section. Hash both files as one source batch so metadata changes also refresh citations.
- [x] Assign stable YouTube section IDs as `youtube:<video-id>:<section-number>`, set `source_url` to the metadata URL, set `assistant_eligible=True`, and retain source path/video ID/heading path in metadata.
- [x] Ignore `links.jsonl` during RAG indexing because it is a backlog of URLs, not text evidence.
- [x] Preserve the existing requirement that all four JSONL files, workbook, and two seed handbooks exist and validate before any rebuild deletes the index.

## Task 4: Make CLI default and skip unchanged files

**Files:**
- Modify: `backend/app/ingest/cli.py`

- [x] Resolve the default source root from the nearest project root containing `pyproject.toml` and `app/`, with the installed package location as fallback, so the default is `backend/data/sources`.
- [x] Make `--input-root` optional; when passed, use that root and derive the ledger location as `input_root.parent / "state" / "ingested-files.json"`.
- [x] For each source group, hash all paths in its `SourceBatch`; skip the group when the saved digest matches, otherwise upsert only that group’s documents and wait for Meilisearch completion.
- [x] Save that group’s new digest only after its Meilisearch task succeeds, preserving earlier successful groups if a later group fails.
- [x] For `--rebuild`, delete/recreate the selected index, clear the old ledger after the deletion succeeds, and force all source groups through ingestion.
- [x] Report `read_count`, `uploaded_count`, `skipped_count`, and `error_count`; count a matching source group’s documents as skipped and a successful changed group’s documents as uploaded.

## Task 5: Package sources and persist local deployment state

**Files:**
- Modify: `backend/Dockerfile`
- Modify: `backend/docker-compose.yml`
- Modify: `backend/.dockerignore`

- [x] Copy `data/sources` into `/srv/beanff/data/sources` in the Docker image.
- [x] Ensure `.dockerignore` excludes `data/state/` and `data/tmp/` from the build context.
- [x] Mount `./data/state` at `/srv/beanff/data/state` in Compose so state survives container recreation at the same deployment location and remains outside the image.
- [x] Do not key the mount or ledger path using `APP_ENV`; a new deployment gets fresh state unless its operator explicitly moves the deployment-local state directory.

## Task 6: Document operator workflow

**Files:**
- Modify: `backend/README.md`

- [x] Replace the required `--input-root D:\Projects\Beanff` example with `uv run beanff-ingest` from `backend/`.
- [x] Document `--input-root` as an optional override with the same `seed/` and optional `youtube/` structure.
- [x] Show the full data layout and an example `links.jsonl` row.
- [x] Explain that `links.jsonl` tracks URLs awaiting text transformation, while `youtube/<video-id>/source.md` is the durable RAG input and needs no video re-download.
- [x] Explain that `data/state/ingested-files.json` skips unchanged files on the same deployment, and a new deployment gets a fresh ledger and ingests retained text sources.
- [x] Explain `--rebuild` forces all source files through the new index.

## Plan self-review

- Spec coverage: current source copy/layout (Task 1); per-deployment state and atomic success (Tasks 2, 4, 5); source grouping and retained YouTube text ingestion (Task 3); default CLI and rebuild semantics (Task 4); image/deployment persistence (Task 5); operator guidance (Task 6).
- Placeholder scan: no TBD/TODO placeholders or undefined functions remain; the link row is concrete.
- Type consistency: the CLI consumes `dict[str, SourceBatch]`; each batch's source paths and its stable relative group key determine its digest; `save_manifest` stores source digests only.

