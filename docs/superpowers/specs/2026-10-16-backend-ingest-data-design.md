# Backend Ingest Data Layout Design

Date: 2026-10-16

## Goal

Keep the current ingest inputs together under the backend, make that folder the CLI default, and prepare a clear path for future YouTube acquisition, text transformation, and RAG ingestion. Repeated imports on one deployment should skip unchanged files. A new deployment should have fresh ingest state and index retained text sources without downloading their videos again.

## Approved layout

```text
backend/data/
  sources/
    seed/
      jsonl/                         # current recipes, principles, flavors, sources
      coffee_brewing_dataset_v0.1.xlsx
      数据集说明.md
      采集作战手册.md
    youtube/
      links.jsonl                    # durable backlog/catalog; one URL record per line
      <video-id>/
        metadata.json                # original URL and transformation metadata
        source.md                    # retained text source for RAG
  tmp/
    youtube/<job-id>/                # transient download and transformation files
  state/
    ingested-files.json              # deployment-local RAG ingest ledger
```

The downloaded video is temporary. Once transformed, the durable source is the text artifact plus metadata. The URL list is retained with source data so another deployment can use existing text artifacts. If a text artifact is absent, a future acquisition workflow may download and transform the link; if it exists, the RAG workflow uses it directly.

## Ingest behavior

- The CLI defaults to `backend/data/sources`; `--input-root` remains an optional override and points to a source root containing `seed/` and optionally `youtube/`.
- Current root-level JSONL, workbook, and Markdown inputs are copied into `sources/seed/` and become the inputs used by default.
- The ingest ledger records each successfully indexed source file and its content hash. Unchanged files are skipped on subsequent runs on that deployment. Changed files are processed again. YouTube `source.md` files are split on Markdown headings into stable `handbook_section` documents with the original YouTube URL and `assistant_eligible=true`.
- The ledger is one deployment-local file, not partitioned by `APP_ENV`. It is excluded from source control and the built image. A new deployment starts with an empty ledger; persisted text sources can be indexed without reacquiring the video.
- Ledger updates happen only after the corresponding documents are indexed successfully, and are written atomically to avoid recording partial work.
- Stable document IDs remain the index key. The ledger suppresses repeated file ingestion; it does not replace stable IDs.
- `--rebuild` recreates the configured index and must ingest all sources regardless of the existing ledger, then refresh the ledger.

## Boundaries

This change prepares directories and ingestion for text artifacts but does not implement YouTube downloading, transcription, or extraction. `links.jsonl` defines the backlog/catalog format: one JSON object per line with `source_id` and `url` as required fields, plus optional descriptive metadata. It records URLs that still need a text source; the corresponding `source.md` is the retained source to index. The link list is not the deployment ingest ledger. `source.md` is the retained source format to index. The deployment is responsible for persisting its own `state/` directory across restarts. Source data can be copied into a new deployment independently of that state.

## Acceptance criteria

1. All seven current source inputs exist under `backend/data/sources/seed/`.
2. Running the ingest command without `--input-root` reads the seed corpus and any retained YouTube text sources from `backend/data/sources`.
3. Re-importing unchanged sources on one deployment skips them; changed source files are eligible for import.
4. Ingest state is not keyed by environment name and is not packaged as source/image content.
5. The documented YouTube path separates the URL backlog, temporary acquisition files, retained text sources, and local RAG ingest status.
6. A fresh deployment can ingest existing YouTube text sources without downloading the corresponding videos again.


