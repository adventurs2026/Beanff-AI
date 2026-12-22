# Durable knowledge management

Approved in chat on 2026-10-18, including admin labeling, structured/code documents and migration.

Admin manages uploads and YouTube URLs through authenticated, CSRF-protected routes. An independent worker scans durable sources, recovers incomplete jobs and processes extraction, conservative cleaning, classification and indexing. Each completed extraction/chunk/index operation is checkpointed. Provider errors remain visible and retryable; they never become empty successful sources.

Portable source bundles live under data/sources/managed/<id>/. They contain immutable original revisions, the current editable source, metadata, extracted units and durable per-unit human annotations. JSON/JSONL corrections remain valid structured data; code is preserved verbatim. Human corrections update the canonical source as well as annotations. Annotated units carry content fingerprints so unrelated edits keep approvals while changed units require review. Annotations always override machine output and travel with sources; data/state contains only deployment progress/configuration, never the sole copy of human decisions.

Units carry brewing/tweaking topic labels and pending/approved/rejected review status. Machine uncertainty is visible to admin. Pending/rejected units are not assistant evidence. Admin can edit content, change topics and approve/reject. Source updates use revision checks to reject stale edits. Existing curated seed data remains usable.

YouTube acquisition tries transcript API, then subtitle extraction, then explicitly selected OpenRouter video model. The video model must actually process audiovisual content; failed acquisition is retried from the last durable stage. Text cleaning can use an explicitly selected model, with conservative local normalization available; structured/code units are never rewritten by that model.

Admin supports incremental retry, source reprocessing and full rebuild. Full rebuild populates a staging index including existing seed documents, waits for successful indexing then swaps indexes; an ambiguous swap is reconciled using a generation marker. Source changes during rebuild prevent publication. Embedding changes and index writes share coordination. Both sources and state are bind-mounted for API and worker. Migration requires copying data/sources; a new state directory causes reindexing without discarding human labels.

Tests cover structure preservation, write-back, migration, stale reviews, checkpoint recovery, protected routes, provider fallback and safe publication. Real provider calls are opt-in and require configured credentials/models.
