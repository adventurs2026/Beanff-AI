# BeanFF Coffee Brewing API

API-first knowledge retrieval and coffee-brewing assistant. The service imports its seed corpus from `backend/data/sources`, indexes it in Meilisearch, and calls the exact OpenRouter chat model supplied with each request. WordPress calls the REST API without direct access to Meilisearch.

## Requirements

- Python 3.12 or newer and [uv](https://docs.astral.sh/uv/)
- Docker Desktop with Compose
- An OpenRouter API key for chat
- If using local embeddings: Ollama running on the host with an embedding model available

## Backend administration

Open `/admin` for Settings and `/admin/chat` for the Chat demo. Both require a
standalone admin password. WordPress login and WordPress chat tokens do not grant
backend admin access. There is one backend
admin account, stored in a private JSON file; no database is required.

Set the exact public backend origin in `.env`:

```dotenv
ADMIN_PUBLIC_URL=https://api.beanff.com
ADMIN_ALLOWED_ORIGINS=https://api.beanff.com,https://apibeanff.uatsphere.ca
ADMIN_SESSION_SECONDS=3600
```

Both `https://api.beanff.com/admin` and `https://apibeanff.uatsphere.ca/admin`
are accepted by default, including when an existing `.env` omits
`ADMIN_ALLOWED_ORIGINS`. Set `ADMIN_PUBLIC_URL=https://apibeanff.uatsphere.ca`
to show the UAT address in startup instructions. `ADMIN_ALLOWED_ORIGINS` adds
exact backend origins; set it empty to allow only `ADMIN_PUBLIC_URL`.
Sign in separately on each hostname. This does not change storefront CORS origins.
In aaPanel, point the UAT hostname to the same API proxy and configure its DNS and
HTTPS certificate. The deployment directory remains `/www/wwwroot/api.beanff.com`.

On first interactive deployment, `start-server.sh` offers administrator account setup,
starts the website, and waits for a saved search configuration before ingestion. To
enroll separately from `/www/wwwroot/api.beanff.com`, run:

```bash
docker compose run --rm --no-deps api uv run --no-sync python -m app.admin_setup
```

Choose an administrator password of at least 12 characters.
For local HTTP development set `APP_ENV=development` and `ADMIN_PUBLIC_URL` to the
exact local origin, such as `http://localhost:8080`. Production requires HTTPS.

Settings includes the OpenRouter embedding-model dropdown, keyword-only retrieval,
semantic search ratio, evidence count, response temperature and request timeout.
Non-embedding settings apply to new requests without restarting. A model change
probes the selected model and prepares a new named Meilisearch embedder, which can
incur provider usage for existing documents. The previous settings stay active
until Meilisearch reports success. The page polls progress; reopening Settings
reconciles a pending change after a restart. Failed changes never become active.
Old embedders are retained for in-flight requests, so repeated model changes add
storage and may add embedding work during later imports.

The existing server `OPENROUTER_API_KEY` is used for embedding catalog access and
generation; it is never returned to the browser or stored in runtime settings.
Keys, CORS origins, the admin origin, and infrastructure connections remain `.env`
settings and require container recreation when changed. Changes made in the admin
page are stored in `data/state/runtime-settings.json`; `admin-auth.json` holds the
password hash, login limits and revocable sessions. Keep the
whole deployment state directory private and back it up with the Meilisearch data.
`WORDPRESS_PUBLIC_URL` sets the exact public WordPress origin used for live product
and configured brewing-guide searches. It defaults to `https://beanff.uatsphere.ca`;
set it to the exact production or local WordPress origin in that backend's `.env` file.
If the BeanFF search route is not deployed yet, product searches fall back to
WooCommerce's public Store API. Guide searches still use only the BeanFF route;
when guide lookup is unavailable, the assistant continues with relevant indexed
brewing evidence instead of asking the user to repeat the product name.

Sessions expire after at most one hour. Logout revokes the session; failed logins
are rate-limited. If access
is lost, a server operator can explicitly reset the admin account and sessions:

```bash
docker compose run --rm --no-deps api uv run --no-sync python -m app.admin_setup --reset
```

This reset leaves runtime settings and indexed documents intact. No password is
accepted through a public setup endpoint.

## Configure

### Knowledge library, review and restart recovery

Open **Knowledge** at `/admin/knowledge` after signing in. Upload TXT/Markdown,
JSON/JSONL/NDJSON, PDF with selectable text, DOCX, or common code files (Python,
JavaScript/TypeScript, PHP, Java, C/C++, C#, Go, Rust, Ruby, shell, SQL,
HTML/CSS, YAML/TOML). Uploads are limited to 10 MiB and extracted content to
2 million characters. Scanned PDFs need OCR before upload. Existing curated
XLSX/JSONL seed ingestion remains available through the original importer;
arbitrary XLSX uploads are not supported by this page.

The independent `knowledge-worker` service discovers supported document files
already under `data/sources/` (including nested folders, the seed Markdown files,
and `seed/brewing_tips.jsonl`) and scans the existing
`data/sources/youtube/links.jsonl` backlog. Drop additional TXT, Markdown, JSON,
or code documents in `data/sources/inbox/`, or upload them in the admin panel.
Files in `data/state/` and `data/tmp/` are not knowledge sources. Internal bundles,
hidden directories and symlinks are excluded. The four curated catalog files in
`seed/jsonl/` and the XLSX workbook retain their specialized legacy importer.
Saving a URL, replacing a file or
reviewing a note queues its changed revision automatically. Invalid backlog rows
are reported without blocking subsequent valid rows. YouTube acquisition tries
transcripts, then subtitles, then the explicitly configured video
model. The last fallback sends actual `video_url` input; it requires a provider
that supports YouTube video URLs. A text-only model cannot replace it. Provider
restrictions, inaccessible videos and unavailable captions are reported as
retryable errors rather than fabricated knowledge.

Expand **Processing models & library rebuild** to choose text/video models from
the saved provider's catalog dropdowns and set transcript language preferences. Each
choice shows input/output token prices in USD per million tokens, using the same
format as the chat selector; missing prices are shown as unavailable. Video
choices are limited to models advertising video input. Refreshing the catalog
preserves unsaved selections; saved models missing from the catalog remain
visible so they cannot silently fall back to a different model. With OpenRouter
selected, both use the server's existing `OPENROUTER_API_KEY`; there is no default model. Text models clean and classify
notes as `brewing` (recipes/technique), `tweaking` (diagnosis/adjustments), or
both. A selected model automatically approves a note only when it confirms both
the topic and the knowledge, making that note available to RAG after indexing.
Uncertain or unrelated notes remain pending for admin labeling. Selecting a
text model after an earlier no-model pass reprocesses the existing sources.
With no text model, conservative local cleaning preserves source content
and leaves it for human review. JSON/code syntax and data types are retained;
large structured/code units require manual classification instead of sending a
truncated representation to a model. Numeric changes from AI cleaning are also
flagged for review. Only approved notes can be retrieved as assistant evidence.
`GET /api/v1/knowledge/search` accepts `knowledge_topic=brewing|tweaking`.

For a private server, choose **OpenAI-compatible API**, enter its base URL
(for example `http://10.0.0.5:8000/v1`) and optional API key, then save.
**Refresh model list** reads that server's `/models` endpoint. If it does not
offer a catalog, enter a **Manual text model ID** instead. Select the response
format supported by your server: JSON schema, JSON object, or plain text with
JSON instructions. Set its supported maximum output-token limit. The backend
uses `/chat/completions`; it does not switch private requests to OpenRouter on
failure. Manual video models must support `video_url` input.

API keys are write-only: a blank field keeps the saved key, and **Remove saved
API key** deletes it. Changing the provider or base URL removes the previous
key unless a replacement is submitted. **Test saved API connection** checks
the saved endpoint without generating text. Provider-reported prices appear in
the model dropdown; missing prices are unavailable, not assumed free. These
settings apply to knowledge processing; storefront chat and embeddings keep
their existing configuration.

### Private API through OpenVPN

On the Docker host, deploy the optional gateway once:

```sh
docker compose --profile vpn up -d --build vpn api knowledge-worker
```

The host must provide `/dev/net/tun` and permit the VPN container's `NET_ADMIN`
capability. The API and worker keep their existing ports and Docker network.
The gateway has no published host port and receives only its dedicated VPN
state directory. Normal deployments can omit the `vpn` profile.

In **Private network · OpenVPN**, upload an `.ovpn` profile containing embedded
CA/certificate/key blocks and, if needed, enter the VPN username and password.
Save the profile and click **Connect VPN**. Status updates automatically.
Then enable **Connect to this API through OpenVPN** in processing preferences,
save, and test the API connection. Only requests to the configured private model
origin use the gateway. Disconnecting the VPN makes those requests wait/retry.

Profiles that execute hooks/plugins or reference arbitrary external files are
rejected. Use a self-contained client profile with server certificate verification.
The managed gateway normalizes `persist-tun` away so a reconnect tears down the
tunnel, and ignores the Windows-only `setenv opt block-outside-dns` hint.
Inline `ca`, `cert`, `key`, `tls-auth`, `tls-crypt`, and `tls-crypt-v2` blocks are
supported; interactive private-key passphrase prompts are not supported.
Legacy exports using `tls-client` plus `pull` are accepted. An uploaded
`script-security 2` is removed; only the gateway's fixed hooks can run.
`comp-lzo` is normalized to legacy framing with receive-only decompression
(`allow-compression asym`), so private API requests are not compressed.
An explicit legacy AES-CBC cipher is added to the negotiation list when the
profile has no `data-ciphers` policy. Invalid directives report their line number
without echoing private values.
The VPN must route the AI server's address through its tunnel. For internal
hostnames, the VPN must supply usable internal DNS (or include `dhcp-option DNS`
in the profile); there is no public DNS fallback. An IP base URL can avoid a
hostname-resolution dependency. See the [OpenVPN manual](https://openvpn.net/community-docs/community-articles/openvpn-2-6-manual.html)
for profile directives and server-pushed routes/DNS.

Private connection settings are deployment secrets. Back up
`data/state/knowledge-config.json`, `data/state/knowledge-credentials.json`, and
`data/state/knowledge-vpn/` securely if moving those settings to a new host.
Human labels remain independently portable in `data/sources/`; they never
contain API keys or VPN credentials. A live tunnel and private model connection
must be checked using your actual VPN profile after deployment.

Processing uses strict JSON Schema when the selected model advertises structured
outputs, JSON mode when supported, and a schema in the prompt otherwise. Invalid,
refused or incomplete model output retains the original note as pending review
instead of blocking the whole source. **Reprocess source** can retry those notes;
ordinary retries reuse their saved results. Provider failures retain completed
chunks and report HTTP status-specific guidance in worker logs and source status
(for example, 401 credentials, 402 credits, 429 rate limits). Provider response
bodies and document values from validation errors are not logged. Rate-limit
and service-unavailable responses honor `Retry-After` up to one day. After fixing
the provider issue, restarting the worker or saving changed provider settings
automatically resumes exhausted jobs. **Retry unfinished work** also remains available.
If an admin label or source replacement arrives while a model is processing an
older revision, that run is superseded and the current revision is queued for
the next worker scan without recording a failure. Completed chunks remain
cached by content; only the current source revision can reach the index.

Discovered documents appear in the same review library as uploads, with their
source-relative path. Their identity follows that path across servers; content
hashes skip unchanged files and changed files queue a new revision. Discovery
keeps an immutable original plus a canonical reviewed document in the managed
bundle, so rescanning the original cannot overwrite human corrections. The
canonical document and labels are the source of truth for rebuilding. Keep the
entire `data/sources/` directory when moving servers. Removing a loose input
file does not discard its managed source; deactivate it in the admin panel when
it should no longer be used. Invalid files are reported in the worker status
without blocking other files. Adopted Markdown and brewing-tip files retire
their old index copies, including during rebuild, so review decisions cannot
be bypassed through duplicate legacy evidence.

Select a source and a note to review its original/current content and any machine
suggestion. Accept a suggestion explicitly, correct content as necessary, choose
topics and mark it approved, pending or rejected. **Save review** writes the
current canonical source and its labels together as a new portable revision.
JSON edits are validated and preserve unrelated values and numeric precision.
Code is never executed; Python edits are syntax checked, while other code is
preserved as text. Immutable uploaded revisions remain available for audit.
For binary documents, corrections update the canonical extracted Markdown.
Source labels are kept outside the JSON/code payload, so arbitrary schemas do
not acquire unexpected fields. Changed source units require human review again;
unchanged units retain their human corrections and labels, including re-extraction.
Conflicting edits from two browser tabs return a revision conflict, preserving
the draft until the administrator reloads.

Durable data layout:

```text
data/sources/managed/<source-id>/
  source.json          # current source pointer, units, human labels/provenance/history
  revisions/           # immutable originals and corrected canonical revisions
  acquired/            # successful YouTube extraction stages
  processed/           # completed cleaning/classification chunks
  prepared.json        # portable prepared evidence for CLI re-import
data/state/
  knowledge-config.json
  knowledge-jobs/      # revision, progress, errors, Meilisearch task IDs
  knowledge-rebuild.json
  knowledge-worker.json
```

The worker resumes at durable stage/chunk boundaries. A provider request killed
before its successful result is saved may need to be repeated. Index tasks are
tracked by ID and deterministic document IDs avoid duplicate records. Failed
jobs caused by temporary network failures, timeouts, rate limits or upstream
server errors retry with capped backoff, including while the VPN reconnects.
Persistent configuration/validation errors stop after five attempts per worker
run. Restarting the worker gives failed jobs a new attempt budget without deleting
completed chunks or in-flight index task IDs; explicit provider retry deadlines
remain respected. **Reprocess source** explicitly re-extracts/re-cleans while
retaining matching human decisions. Completed sources are audited once per
minute and on worker restart, so missing index records are republished. A search
outage does not erase successful source processing. Deactivating a source removes
its indexed records after the worker processes the change.

**Rebuild indexing** constructs a separate index from the seed corpus and current
managed notes, then swaps it into service after successful task completion.
**Reprocess all sources & rebuild** first reruns managed source processing.
Concurrent source/configuration changes abort publication; request a new rebuild
after those changes finish. The old index stays available during staging and is
retained under the staging index name after the swap for operator recovery.
Repeated rebuilds therefore retain old indexes; remove obsolete generations only
after checking backups and the active generation. An interrupted swap is reconciled
using its generation marker. If the task acknowledgement was lost and no marker
appears, status stays `reconciling`: inspect Meilisearch `indexSwap` tasks for the
recorded staging name before changing the rebuild state; never blindly repeat a
swap. The legacy CLI `beanff-ingest --rebuild` retains its existing destructive
delete/recreate behavior; use the admin operation for uninterrupted rebuilding.

Start or update both application services:

```powershell
docker compose up -d --build api knowledge-worker
docker compose logs --tail 100 knowledge-worker
```

For local development, run `uv run beanff-knowledge-worker` alongside the API;
`--once` performs one scan. `KNOWLEDGE_POLL_SECONDS` defaults to 5. Sources and
state are bind-mounted into both containers. The startup script now builds both
services. Provider/model settings must be configured before automatic video
fallback can succeed; no live provider call is needed to upload and manually
review documents.

**Moving servers:** stop source edits/worker writes for the copy, then transfer
the **entire `data/sources/` directory**, including every managed bundle, revision
and annotation. Keep a backup of `data/state/` and the Meilisearch volume as well.
On a fresh installation, configure credentials/embedding settings and start the
API and worker, then use **Rebuild indexing** to include the legacy seed corpus.
Human decisions are restored from the source bundles even with an empty
`data/state/` and a fresh search index. Copying only uploaded originals, only
`source.md`, or only Meilisearch does not preserve the complete review history.
Source/state directories must remain private and must not be served as static
website assets.

Verification: `uv run python -m unittest discover -s tests` and
`node --test tests/test_knowledge_ui.js`. Tests use disposable sources and mocked
providers; the optional isolated Meilisearch tests use the locally available
pinned Docker image. `tests/knowledge_browser_server.py` and
`tests/knowledge_browser_smoke.py` provide a loopback-only, disposable browser/API
smoke test; never deploy the fixture server as the production app.

### aaPanel server startup

The project-root `start-server.sh` configures and starts the Docker deployment. Upload
it alongside the backend contents at `/www/wwwroot/api.beanff.com` (with `Dockerfile`,
`docker-compose.yml`, `app/`, and `data/sources/` directly inside that directory):

```bash
cd /www/wwwroot/api.beanff.com
bash start-server.sh
```

The script also supports the full repository layout with a sibling `backend/`
directory, or an explicit `BACKEND_DIR=/www/wwwroot/api.beanff.com` override.
Install Docker Engine with the Compose plugin and OpenSSL first. The account running
the script must be able to access Docker and write to the backend directory.

On the first run, it prompts privately for `OPENROUTER_API_KEY`, generates separate
Meilisearch and WordPress shared secrets, and writes a mode-600 `.env`. The default
WordPress origin is `https://beanff.com`, the host port is `8080`, and no embedding
model is preselected. Export `OPENROUTER_API_KEY` before running for
noninteractive setup. With no configured embedding model, the script starts the
admin website and creates an empty index, then waits. Open `/admin`, select an
OpenRouter embedding model and click **Apply settings**, or explicitly select
**Keyword search only** and apply it. Keep the terminal running: once the saved
selection is ready, the script continues ingestion and its final health check.
It also tracks pending model updates if you close the browser. Failed updates
pause ingestion until corrected in Settings. Later runs reuse the saved selection;
an existing environment-configured embedding model also proceeds immediately.
Ctrl+C leaves the containers running; rerun the script to resume. For unattended
startup, configure a model beforehand or save an explicit keyword-only choice.
If admin enrollment was skipped, complete it in another terminal using the command
above before signing in. Optional initial values can also be provided through
`CORS_ALLOWED_ORIGINS`, `API_HOST_PORT`, `MEILI_MASTER_KEY`, `AGENT_SHARED_SECRET`,
and the `EMBEDDING_*` environment variables.

Existing `.env` files are preserved; edit that file to change an established
deployment, then rerun the script. Existing development settings must be updated
to `APP_ENV=production` with real credentials. The script always binds the API to
`127.0.0.1`, builds and starts both services, imports source documents, and checks
that the API is healthy with a nonempty index. It never automatically deletes or
rebuilds an index. Do not upload local `data/state/` ledgers to a new deployment;
retain the server's state directory and Meilisearch volume on later updates.

Configure aaPanel's HTTPS reverse proxy for `api.beanff.com` to point to
`http://127.0.0.1:8080`, with buffering and caching disabled for streaming. The
script does not change aaPanel or Nginx configuration. The JSON and demo streaming
routes now enforce admin sessions. If an older proxy configuration blocks those
routes, remove those blocks to use the authenticated demo. Set the WordPress plugin's
Agent Base URL to `https://api.beanff.com/api/v1`, copy `AGENT_SHARED_SECRET` from the
server's `.env` into the plugin's Shared secret setting, and choose a model explicitly.

Proxy the entire site, including `/admin` and `/ui-assets`, to the API. Do not serve
the backend source directory as static files. Because the deployment lives under
`wwwroot`, also add these explicit exclusions in the aaPanel site's Nginx server
block so private state and environment files cannot be downloaded:

```nginx
location ^~ /data/ { return 404; }
location = /.env { return 404; }
```

### Local configuration

From this directory:

```powershell
Copy-Item .env.example .env
```

Change `MEILI_MASTER_KEY` to a private random value of at least 16 characters. Keep `.env` private; it is ignored by Git.

Set `OPENROUTER_API_KEY` in the backend environment. Every chat request must include a nonempty `model` containing an exact OpenRouter catalog ID, such as `provider/model-name`; use the ID returned by the catalog, without a LiteLLM `openrouter/` prefix. Chat always uses `https://openrouter.ai/api/v1`. There is no environment-selected chat model, alternate provider endpoint, automatic model selection, or fallback model. All `openrouter/*` routing selectors, including `openrouter/auto` and `openrouter/free`, are rejected; a specific catalog model ending in `:free` is a separate valid choice when available.

The backend validates the selected model against the OpenRouter catalog before retrieval or generation. It requires text input/output support and, for commerce requests, native tool support. A missing, invalid, unavailable, or incompatible model fails with a customer-service message; a catalog outage also stops chat. A request never silently switches to another model. Generation and bounded repair attempts use the same selected model.

Embedding settings are independent of chat and remain configurable:

- **Local Ollama embeddings:** keep `EMBEDDING_PROVIDER=ollama`, choose an embedding model such as `bge-m3`, and use `EMBEDDING_BASE_URL=http://host.docker.internal:11434` for the Docker Compose service.
- **Online embeddings:** set `EMBEDDING_PROVIDER=openai`, an embedding model, its API key, and `EMBEDDING_BASE_URL` to the embedding endpoint, such as `https://api.openai.com/v1/embeddings`. The dimensions must match the selected model.
- **OpenAI-compatible embeddings:** set `EMBEDDING_PROVIDER=openai-compatible`, model, base URL, and key. A base URL ending in `/v1` or the full `/v1/embeddings` endpoint is accepted; the backend configures Meilisearch's REST embedder with the standard OpenAI embeddings request and response format. Custom request and response templates can override those defaults.
- **Custom REST embeddings:** set provider `rest`, URL and dimensions, then provide Meilisearch-compatible `EMBEDDING_REQUEST_JSON` and `EMBEDDING_RESPONSE_JSON` templates.
- **Keyword-only search:** leave `EMBEDDING_PROVIDER` and `EMBEDDING_MODEL` empty. Recipe and knowledge keyword search remain available; semantic ranking is disabled.

For a locally hosted Meilisearch and Ollama outside Compose, use `MEILI_URL=http://localhost:7700` and `EMBEDDING_BASE_URL=http://localhost:11434`. The Meilisearch process must be able to reach the embedding endpoint.

When Meilisearch runs in Docker and the embedding service uses a private network address, set `MEILI_ALLOWED_IP_NETWORKS` to that service's narrow CIDR (for example, `192.168.0.184/32`). Meilisearch blocks private network requests by default; only allow the embedding host addresses you control.

## Start services and load data

```powershell
docker compose up --build -d
uv sync --no-dev
uv run beanff-ingest
```

The API container waits for Meilisearch to answer its health route. The ingest command reads from `backend/data/sources` by default, regardless of the current shell directory. Import output reports read, uploaded, deleted, skipped, and failed document counts. Unchanged source files are skipped on later runs in the same deployment. To explicitly delete and recreate the configured index before loading all sources:

```powershell
uv run beanff-ingest --rebuild
```

`--rebuild` deletes the selected Meilisearch index after all source files parse and validate, clears the local ingest ledger, and reimports every source. To use another source directory, pass `--input-root` pointing to a source root with a `seed/` directory and an optional `youtube/` directory.

### Ingest source layout

```text
data/
  sources/
    seed/                              # current JSONL, workbook, and Markdown sources
      jsonl/
        brewing_tips.jsonl             # optional export from WordPress brewing guides
    youtube/
      links.jsonl                      # YouTube URLs to acquire/transform
      <video-id>/
        metadata.json                  # original URL, title, language, etc.
        source.md                      # retained text that is indexed into RAG
  tmp/youtube/<job-id>/                # future temporary download/transformation files
  state/ingested-files.json            # local file-hash ledger; generated and ignored
  state/ingested-document-ids.json     # source document IDs used to remove retired records
```

### Import WordPress brewing tips

In WordPress, save the latest guides in **BeanFF Settings → Brewing guides**, then select **Export brewing tips**. Copy the downloaded `brewing_tips.jsonl` to `backend/data/sources/seed/jsonl/brewing_tips.jsonl`, creating the `jsonl` directory if needed. From `backend/`, run:

```powershell
uv run beanff-ingest
```

Each coffee/method record is indexed as assistant-eligible brewing knowledge. Re-import after exporting updates the index without a full rebuild; the importer also removes WordPress tip documents deleted from a newer export. The file is optional, and removing it from the source directory retires the previously imported WordPress tips on the next import. Keep both generated ledgers in `data/state/` on the existing deployment-local state volume.

Add one JSON object per line to `data/sources/youtube/links.jsonl`, for example:

```json
{"source_id":"youtube:VIDEO_ID","url":"https://www.youtube.com/watch?v=VIDEO_ID"}
```

`links.jsonl` is the durable URL backlog/catalog. The future acquisition workflow can download and transform a video into `youtube/<video-id>/source.md` with its original URL in `metadata.json`. The ingest command indexes retained `source.md` files directly; when one already exists, a new deployment can build its RAG index from that text without downloading the video again. Downloading and transforming videos is not part of the current command.

The ledgers at `data/state/ingested-files.json` and `data/state/ingested-document-ids.json` are local to the deployment and are not keyed by `APP_ENV`. Compose mounts this directory outside the image so it survives container recreation at the same location. A fresh deployment starts with empty ledgers and imports the available source files. Keep source data and deployment state separate when copying a deployment.

With Docker Compose, the API listens at `http://localhost:8080/` by default
(`API_HOST_PORT` changes the host port). `start-server.sh` binds it to localhost
for aaPanel's HTTPS proxy. `/` redirects to the admin area. Open `/health` for
service/index status and `/docs` for the API reference. After admin sign-in, the
demo at `/admin/chat` calls the same-origin streaming endpoint with its session
cookie and CSRF header. Chat history and explicit model selection remain in page
memory only. For grounded answers, import the knowledge base and configure
`OPENROUTER_API_KEY` first. Direct `uv run beanff-api` uses port 8000; configure
`ADMIN_PUBLIC_URL` to match the actual origin used in your browser.

## REST API

### Search recipes

```powershell
Invoke-RestMethod 'http://localhost:8080/api/v1/recipes?method_family=pour_over&brewer_device=Hario%20V60&limit=10'
Invoke-RestMethod 'http://localhost:8080/api/v1/recipes/hoffmann_v60_hario_europe'
```

Optional filters: `q`, `method_family`, `method`, `brewer_device`, `confidence`, `limit`, `offset`.

### Search knowledge

```powershell
Invoke-RestMethod 'http://localhost:8080/api/v1/knowledge/search?q=如何调整手冲咖啡的酸味&limit=6'
```

Optional filters: `document_type`, `method_family`, `confidence`, `contested`, `limit`.

### Ask the brewing assistant

Use the authenticated `/admin/chat` demo for a manual check, or the REST Client
example in [`examples/assistant-chat-smoke-test.http`](examples/assistant-chat-smoke-test.http).
The JSON route requires the backend admin session cookie, matching `Origin`, and
`X-CSRF-Token` returned by `/api/v1/admin/session`. In the following example,
`$adminSession` is the PowerShell web session used to log in with the admin password,
and `$csrf` is the token returned by that login. Keep these values private.

```powershell
$model = Read-Host 'Exact OpenRouter model ID'
$body = @{
  model = $model
  question = 'My V60 tastes thin and sour. What should I adjust first?'
  locale = 'en'
  brew_context = @{
    method = 'V60 pour-over'
    brewer_device = 'Hario V60'
    dose_g = 15
    water_g = 250
    current_result = 'thin and sour'
  }
} | ConvertTo-Json -Depth 6
Invoke-RestMethod -Method Post -Uri 'http://localhost:8080/api/v1/assistant/chat' -ContentType 'application/json' -Body $body -WebSession $adminSession -Headers @{ Origin = 'http://localhost:8080'; 'X-CSRF-Token' = $csrf }
```

The response contains `answer`, `citations[]` and optional `follow_up_question`. Each citation includes the retrieved document ID/type/title, original URL, confidence, and contested flag. Citation IDs are restricted to the search results supplied to the model. Errors use `{ "error": { "code": "...", "message": "..." } }`. Model errors ask the user to contact customer service. Missing or blank `model` returns `model_required`; invalid, incompatible, or unauthorized model selection returns `model_invalid`; an unavailable model/catalog returns `model_unavailable`. Missing backend credentials return `model_not_configured`. None of these errors triggers an alternative model.

## WordPress integration

The WordPress and local UI model dropdowns list only models supporting both `tools` and `tool_choice`, which the backend uses for structured slot extraction and agent actions. Both sort by combined input/output token price, cheapest first, with unknown pricing last. No model is automatically selected.

Install and activate the plugin under the stable `wp-content/plugins/beanff-agent-chat/` slug. In **Settings → BeanFF Agent Chat**, configure **Agent Base URL** to the backend's HTTPS API root ending in `/api/v1`, without a query or fragment, and explicitly choose the chat model from the OpenRouter dropdown. The catalog shows model types and separate input/output prices in USD per million tokens. New and upgraded installations have no automatically selected model; save a deliberate choice before enabling chat. An unavailable saved model is not replaced automatically.

The browser uses `POST /api/v1/assistant/chat/stream` with a token issued by WordPress. **Administrators only** is enabled by default and requires the `manage_options` capability to display the widget and issue tokens, plus a valid WordPress REST nonce for the token request. Turning this option off allows all visitors to obtain tokens and consume model capacity; put request limits, quotas, monitoring, and abuse controls in place before enabling public chat.

For the production WordPress site, set the backend environment to:

```dotenv
CORS_ALLOWED_ORIGINS=https://beanff.com
```

When staging is configured, append each actual staging origin explicitly to this comma-separated value. The staging origin is currently unspecified: determine it from the deployed WordPress site's URL before configuring the backend. Use the exact scheme, hostname, and any nondefault port, without a path or trailing slash; do not use a wildcard or an assumed staging hostname. The environment template retains localhost origins for local development; add the actual local WordPress origin if it differs. CORS permits browser access from these origins and is not an authentication or rate-limiting boundary.

Set `AGENT_SHARED_SECRET` to a strong random value (for example, 32 cryptographically random bytes encoded as hex) and configure the identical value in the WordPress plugin's **Shared secret** setting. Match every byte, including case and whitespace. Restart/recreate the backend service after changing its environment. Blank or unset disables the protected streaming route with HTTP 503. Keep this secret on the two servers; the browser receives only a short-lived token. The WordPress password field preserves the saved secret when left blank and has a separate clear option. Tokens use HS256 with claims `sub`, `aud`, `scope`, `iat`, `exp`, and `model`; the audience is `beanff-agent-chat`, the scope is `assistant:chat:stream`, and the maximum lifetime is 300 seconds. The signed `model` must exactly match the request body's `model`, so browser clients cannot substitute a different model. Older tokens without the model claim are rejected. To allow small clock differences between WordPress and the backend, `iat` may be up to 60 seconds ahead of backend time. Tokens further in the future or already expired are rejected.

The model API key (`OPENROUTER_API_KEY`) remains backend-only. The plugin reads the public model catalog without that key. Never copy model credentials or `MEILI_MASTER_KEY` into WordPress frontend configuration or browser JavaScript.

### Slot filling and WordPress user preferences

The assistant uses a required tool call to classify intent and extract coffee context. Recipe guidance asks for a brewing method or device when missing. Brew diagnosis asks for a method/device and the cup result. Bean recommendations can use a stated flavor, roast, method, device, or saved taste preference. A missing required value returns `follow_up_question` without searching. If the selected model cannot make the structured tool call, the backend returns a safe model error and skips retrieval.

When context is sufficient, the assistant rewrites the retrieval query using the current question, recent history, resolved slots, and saved taste preferences. Meilisearch filters by the existing `brewing` or `tweaking` topic label and, when present, the canonical `method_family` (`cold`, `espresso`, `immersion`, `percolation_other`, or `pour_over`). Existing approved/assistant-eligible document and citation checks still apply.

Page context selects a stricter slot policy from the URL path. A request to create a custom blend is recognized on any page. Outside the Build Your Own page, the assistant explains the process and invites the customer to open Build Your Own; it does not start the preference questions yet. On that page, it asks two questions about drinking style and flavor preferences, then uses the current bean descriptions and profiles with retrieved coffee evidence to recommend a starting 100% blend within the current limits. It does not ask the customer to choose an existing base blend. If there is no current bean snapshot, it asks the customer to open Build Your Own so it can use the available beans; answers remain in conversation context. A proposal does not change the live blend; the existing explicit adjustment action remains responsible for applying changes. Customers may fine-tune the recommended ratios, and BeanFF will adjust the blend for free until the customer is satisfied if the first bag is not to their taste.

On other pages with page context, the assistant confirms the filter or brewer, roast level, and desired flavor before it retrieves brewing guidance. It asks at most two questions in one reply, then gives an evidence-backed starting recipe without listing every possible brewing step. Standalone definitions such as "What are dose and yield?" answer directly without restarting setup questions. If you change the brewing method, the assistant updates the method-family filter before the next retrieval. Requests without page context keep the intent-based slot policy described above.

Long-term memories are stored in `data/state/assistant-profiles.sqlite3`. The profile key comes only from the verified WordPress token `sub`; a request body cannot choose an identity. The model proposes a structured memory update, but the backend saves it only when the model marks it durable and its source quote appears in a recent user message. Categories cover coffee preferences, favorite coffees, response preferences, and decisions the user says will matter later. One-time requests, hypotheticals, and inferred preferences are not saved. An empty disliked-flavors list records an explicit confirmation that the user has no flavor to avoid. An explicit request to forget a category clears it; a request to forget all clears every saved category. Users can ask what the agent remembers, correct a saved item by stating the replacement, or ask the agent to forget it. Administrator chat does not read or write WordPress profiles.

`conversation_id` is an optional `ChatRequest` field. Existing clients can omit it and continue to send their bounded `history`. When a WordPress client supplies it, the backend saves only conversation slots, intent, topic, and missing-slot state in `data/state/assistant-checkpoints.sqlite3`; it does not checkpoint the request history, preference contents, rewritten query, or answer. The thread key is scoped to the verified WordPress subject. The bundled plugin does not currently send a conversation ID, so it continues to rely on its submitted history while still using cross-session profile preferences. Back up both SQLite files with `data/state`. SQLite checkpointing supports the current single-API deployment; multiple API replicas need a shared checkpoint database such as PostgreSQL.

### Streaming contract and existing JSON route

The browser obtains a token from `POST /wp-json/beanff-agent/v1/token` on the WordPress origin and sends the `ChatRequest` JSON body (required `question` and `model`, optional `locale`, `history`, `conversation_id`, `brew_context`, and `page_context`) to `POST /api/v1/assistant/chat/stream` with `Authorization: Bearer <token>`. The token response supplies the saved model ID, which the browser sends unchanged. `page_context` is optional; older clients may omit it. When provided, it contains `title` (maximum 300 characters), `url` (maximum 2,048 characters), and `content` (maximum 8,000 characters). The URL is informational and is never fetched by the backend. Treat page text as untrusted input. The plugin sends `question`, `model`, `locale`, and bounded `history`; it captures the visible page context automatically for each message. A missing/invalid/expired token returns HTTP 401 before retrieval. A missing or mismatched signed model is rejected before retrieval or provider calls. Request validation and retrieval errors can return JSON before streaming begins.

For retrieval, the backend appends a single page contribution containing the title and content together, capped at 2,000 Unicode code points (including the `Page title:` and `Page text:` labels). It also supplies the full validated `page_context` as untrusted prompt material. Page instructions must not be followed, and the page is not trusted or citable evidence for coffee facts; citations refer to retrieved indexed documents. The URL remains informational and is never fetched.

A successful response uses `text/event-stream`, with named events and JSON `data` payloads:

| Event | Payload |
| --- | --- |
| `delta` | `{"text":"..."}` containing a partial answer |
| `complete` | `{"answer":"...","citations":[],"follow_up_question":null}` containing the final normalized response; the follow-up may also be a string |
| `error` | `{"code":"...","message":"..."}` for a safe failure after streaming starts |

Each event ends with a blank line. A no-evidence response emits one `delta` and a `complete`; generation failures emit `error` and terminate. The client should use `complete.answer` as the final answer and treat EOF without a terminal event as an incomplete response.

When a request includes `commerce_context`, the backend streams generated prose in `delta` events while it collects tool calls. Tool-call fragments stay on the server. The backend includes actions only in `complete`, after validation. If validation triggers a repair call, the repair stays buffered and its final answer replaces the streamed draft.

The nonstreaming `POST /api/v1/assistant/chat` accepts the same `ChatRequest` and
retains its JSON response, but now requires a backend admin session, matching
`Origin`, and CSRF token. It does not accept WordPress chat tokens as admin access.
Page context remains optional and untrusted; the URL is never fetched.

The standalone admin demo uses `POST /api/v1/assistant/chat/ui/stream` with the
same admin session, Origin and CSRF requirements as the JSON route. It requires an
explicit model and returns the SSE event format above. The separate WordPress
integration `/api/v1/assistant/chat/stream` still uses its model-bound bearer token.

### Rollout

Deploy the backend and plugin/client changes together, set backend `OPENROUTER_API_KEY`, and save an explicit model in the plugin settings. Rebuild the widget bundle and refresh existing browser sessions to obtain tokens with the signed model claim. Update every direct JSON/UI client to send `model`; there is no compatibility default for older clients or existing installations. If the chosen model disappears or cannot serve the request, chat reports an error asking the user to contact customer service until the configuration or availability is fixed. Embedding providers and indexing configuration are unchanged.

### HTTPS and reverse proxy

Use HTTPS for both WordPress and the public backend. Forward the `Authorization` header, allow CORS preflight requests, disable response buffering/caching for the streaming route, and flush chunks as they arrive. For nginx, configure `proxy_buffering off;` and `proxy_cache off;` for that route. The backend sends `Cache-Control: no-cache` and `X-Accel-Buffering: no`; ensure the proxy/CDN honors them. Exclude WordPress token responses from page/CDN caching as well.

Set proxy upstream read/idle timeouts to cover retrieval and model generation. There are no SSE heartbeat events during idle periods. For the default `CHAT_TIMEOUT_SECONDS=60` and the plugin client's 120-second overall request limit, a proxy read timeout of 180 seconds is a starting point; tune it to deployment behavior. Raising proxy timeouts does not raise the client's request limit. Restart/reload the proxy and backend when their configuration changes.

### Plugin build and package

From the plugin directory, use Node.js 20+ and run `npm ci` followed by `npm run build`. The generated `assets/js/chat-widget.js` bundles the client and its Markdown/sanitizer dependencies locally. Deploy the unchanged `beanff-agent-chat/` directory slug with all plugin PHP files, `assets/css`, generated `assets/js`, and `assets/vendor/THIRD-PARTY-LICENSES.txt`. Keep the plugin README with the release. Exclude `node_modules/`, source maps, secrets, and `.env` files; source and lock files may be retained in a source distribution for rebuilds. Configure the shared secret on the two servers, never in the frontend build.

## BYO tool-call regression checks

### Developer token stats

The WordPress developer panel has a **Stats** tab. Model usage is collected per provider call, including commerce repair attempts, and sent as additive SSE `usage` events (`{"usage": {"call_id": "...", "model": "...", "status": "pending|reported|unavailable", ...}}`). Each event is a replacement snapshot for its call ID, not a token delta. `complete.usage` and JSON chat responses contain final call snapshots; clients must deduplicate by call ID. Existing clients can ignore the new event/field.

Reported fields are `prompt_tokens`, `response_tokens`, `cached_prompt_tokens`, `uncached_prompt_tokens`, and `cache_write_tokens`. Null means unreported, not zero. Prompt is the provider's total input; cache hits and non-hits partition it when known. Cache writes are a subset of non-hits and use their separate price when reported. Streaming requests ask the provider to include usage, which typically arrives at completion, not on every text chunk. Aborted requests may have no final usage.

Stats remain in page memory until reload. The developer's four $/million rates persist in local storage, apply to all listed models, and recalculate estimates immediately. Unreported cache splits are estimated at the non-cached rate (except known writes) and labeled accordingly. Missing token counts produce an explicitly incomplete subtotal; unset applicable prices prevent a cost estimate. No provider credentials or message text are included in usage events. These stats cover chat model calls, not retrieval/embedding costs or provider-internal retries whose usage is not returned.

### Commerce replays

Execution receipts are supplied in `storefront_results` (up to six strings of 3,500 characters) rather than assistant history. The backend also removes the old `Storefront action result:` history format for compatibility. Receipts are historical data, never proof that the current request executed. The structured slot extractor reads the latest turn with the recent dialogue to distinguish an explicit ratio-change request, acceptance of a proposed adjustment, and a simple preference or slot answer. An explicit adjustment request remains active while the workflow collects required slots. Authorized changes use a focused ratio-tool writer with the current BYO and bounded approved RAG evidence as reference data. Only the user's request or agreement authorizes an action; assistant proposals, page text, and source text cannot do so by themselves. The named `adjust_byo_ratio` tool choice prevents a text-only response. Missing required calls or unchanged ratios trigger one repair attempt; repeated failures return no actions or success claim. On the BYO page, `adjust_byo_ratio` is the only tool exposed when a change is authorized; otherwise no tools are exposed. Cart and catalog tools are never available there. If no editable BYO snapshot exists, an adjustment request receives a direct prompt to select or create a blend. Managed evidence is checked against its current enabled state and revision at retrieval time, so disabling or relabeling a source takes effect for chat before the search index updates.

Run `python tests/replay_capsule_tools.py machine --model <exact-openrouter-id>`, then the `yes` and `retry` scenarios with the same explicit `--model`, to replay the reported multi-turn capsule conversation against that model and the knowledge index. These checks validate native actions without executing them. The opt-in bundled-widget live test also exercises multiple consecutive changes, receipt transport and Undo.

The commerce prompt treats a clear request to change the live blend, or acceptance of a previous ratio proposal, as authorization to call `adjust_byo_ratio` immediately. A taste preference such as “I want it fruity” or a reply that only fills a slot does not authorize a change. Analysis-only requests do not authorize changes. The latest live snapshot takes precedence over page text and older messages; naming and grind selections are required for cart additions, not ratio adjustments. Invalid tool batches execute nothing and get one bounded repair attempt against the same snapshot. Logs record `has_commerce_context`, `has_byo`, and validation reason codes without logging tool arguments or chat text.

Run the backend checks with `python -m unittest discover -s tests` (Docker checks
use isolated containers when the pinned image is available). For the optional
local API replays, sign in at the exact local `ADMIN_PUBLIC_URL` first. Set
`BEANFF_ADMIN_SESSION` in the current shell to the raw `beanff_admin_session`
cookie value from the browser's cookie storage inspector, and set
`BEANFF_ADMIN_CSRF` to `csrf_token` from authenticated `GET /api/v1/admin/session`.
Both values must come from the same login; keep them private and reacquire them
after logout or session expiry. Local HTTP requires `APP_ENV=development`.
To exercise an explicitly chosen OpenRouter model against a synthetic blend
(no cart writes), run:

```powershell
$model = Read-Host 'Exact OpenRouter model ID with native tool support'
python tests/replay_byo_tools.py --model $model --api http://localhost:8080/api/v1
python tests/replay_byo_tools.py --model $model --scenario repeated-yes --api http://localhost:8080/api/v1
python tests/replay_byo_tools.py --model $model --scenario analysis --api http://localhost:8080/api/v1
```

Other replay scenarios are `yes`, `declined`, `missing-byo`, and `unselected-grind`. Omitting `--api` uses the local Python code and the explicitly supplied `--model` while omitting retrieval. These are opt-in real-provider calls, not offline unit tests; they require backend `OPENROUTER_API_KEY` and may incur charges. After backend source changes, run `docker compose up -d --build api`; the image copies source at build time.

The theme also has an opt-in live SSE test in `tests/AgentWidgetIntegration.test.js`. From the theme directory in PowerShell, set `$env:BEANFF_LIVE_API='http://localhost:8080/api/v1'` and `$env:BEANFF_LIVE_MODEL=Read-Host 'Exact OpenRouter model ID with native tool support'`, along with both admin-session variables above, then run `npx jest tests/AgentWidgetIntegration.test.js --runInBand`. All four variables are required; no model is chosen automatically. It exercises the built chat bundle, real backend/model, recipe bridge, visible change card, and Undo. Store catalog/token responses are fixtures; the test never adds anything to a real cart. It uses the authenticated local UI streaming route and therefore does not test WordPress token issuance or deployed browser assets.

## Index and model maintenance

- Keep the canonical source files in `backend/data/sources`; Meilisearch is a rebuildable index. `backend/data/state/` contains deployment-local import ledgers, private admin credentials/sessions, and runtime configuration.
- Back up the `meilisearch_data` Docker volume before upgrades or index changes.
- Changing embedding settings through `.env` requires rebuilding vectors with the import command's `--rebuild` option. The admin model selector prepares a separate named embedder and handles vector generation automatically; do not run `--rebuild` for those changes.
- Confidence, source URLs, copyright notes, and contested-principle metadata are kept with indexed records. The assistant excludes the source directory and data dictionary from its default brewing evidence filter.
- Set `CORS_ALLOWED_ORIGINS` to the exact WordPress origin before browser-side calls. Never expose `MEILI_MASTER_KEY` or model keys to a browser. Before public deployment, put the API behind HTTPS and add request throttling/access control.

## Layout

```text
app/
  ingest/     JSONL, XLSX, and Markdown loaders plus import CLI
  routers/    health, recipe, knowledge, and assistant routes
  search/     normalized search documents, Meilisearch setup, retriever
  services/   LiteLLM adapter and grounded answer orchestration
  settings.py environment-backed configuration
data/
  sources/    seed corpus and retained YouTube text sources
  state/      local ingest ledger (generated, not included in the image)
  tmp/        temporary acquisition work (future YouTube workflow)
```


