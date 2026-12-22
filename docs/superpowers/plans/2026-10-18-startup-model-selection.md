# Start the website before ingestion

Start API and Meilisearch first. Create or update the index attributes without
selecting an embedding, so a fresh deployment can save a model from the admin UI.
Poll the existing durable settings coordinator until a saved embedding is active
or keyword-only mode is explicitly selected, then run the existing incremental
ingestion and health check. Existing configured models skip the wait; pending and
failed changes cannot release it. Closing the browser does not stop reconciliation.
Interrupting the launcher leaves services available; rerunning uses saved state.

Verification: launcher ordering/failure tests; real temporary runtime files for
initial keyword selection and restart; pending/failed/success polling; existing
environment settings; index setup failure; ingestion and settings regressions.
