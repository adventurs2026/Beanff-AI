# Private model processing, VPN administration and restart recovery

User-authorized scope: knowledge processing may use OpenRouter or a manually
configured OpenAI-compatible API; Admin configures the base URL and uploads an
OpenVPN profile to connect; failed jobs resume on restart without per-source clicks.

## Design and contract

- Preserve existing OpenRouter behavior by default. Extend processing config with
  `provider` (`openrouter` or `openai_compatible`), `base_url`, `response_format`
  (`json_schema`, `json_object`, `text`), `max_output_tokens` (default 8000), and
  `vpn_enabled` (default false). Text/video model IDs may be manual for compatible
  APIs. No public-provider fallback for a private endpoint.
- API keys are write-only (`api_key`, omitted means keep; `clear_api_key` explicitly
  clears). Store separately from portable source bundles and never include keys in
  public config, jobs or chunk fingerprints. Changing endpoint clears saved keys.
  Public config adds `api_key_set`. GET /models uses saved provider settings;
  POST /connection tests saved configuration without generation requests.
- Admin-managed VPN uses a dedicated optional gateway container. Only custom model
  requests configured with `vpn_enabled` use its authenticated HTTP proxy. The
  gateway accepts only the saved model origin and only while VPN is connected.
  API and search retain their existing networks and published ports.
- VPN control files live under `data/state/knowledge-vpn`. Uploaded profiles are
  bounded and reject executable hooks, plugins, nested configs and arbitrary file
  references. Allow embedded CA/cert/key material; optional username/password are
  write-only. Connect/disconnect/status actions are authenticated and CSRF-protected.
  Never expose profile contents, private keys, passwords or raw OpenVPN logs.
- On worker startup, recover each failed job once, preserving processing caches
  and pending index task identities. Preserve explicit provider Retry-After deadlines.
  Temporary network/provider failures keep retrying with capped backoff; permanent
  failures retain bounded attempts until configuration changes or restart.

## Tasks and verification

1. Provider/configuration implementation with mock HTTP tests: custom URLs and
   model IDs, optional credentials, missing catalog/manual model support, safe key
   persistence, no OpenRouter credentials or provider parameters sent privately.
2. Restart recovery and transient network retry tests, including exhausted jobs,
   complete sources, indexing task checkpoints and provider retry deadlines.
3. VPN profile validator, gateway supervisor/proxy and protected admin endpoints;
   tests for command injection/file references, authentication, destination limits,
   disconnected state, malformed profiles and credential redaction.
4. Admin controls for provider settings/manual models/pricing and VPN lifecycle;
   behavioral and browser checks. Document initial gateway deployment, TUN support,
   routes/DNS and migration of private configuration separately from source labels.
5. Integrated regression tests, Docker gateway build/smoke, review and local rollout.
   A live VPN connection requires the administrator's real profile; do not fabricate
   or claim live network validation without it.

## Verification completed

- Full backend suite: 257 tests passed; focused VPN/proxy/route suite: 11 passed.
- Admin JavaScript: 15 behavioral tests passed.
- Browser smoke: custom endpoint/manual model persistence, write-only key,
  VPN profile upload/disconnect, document labeling/write-back and mobile layout passed.
- API/worker and VPN images built successfully. An isolated network-none container
  exercised actual OpenVPN up/route-up/down hooks, DNS state and proxy denial.
- Independent review fixed OpenVPN's sanitized hook environment and increased
  upstream response timeout while retaining the shorter connection timeout.
- Local API, worker and idle VPN gateway restarted. Health is OK, index has
  535 documents, three local managed sources remain complete, API address retained.
- Remote deployment and actual private VPN/model connectivity require the user's
  real server/profile; no remote connection or paid generation was used for these checks.
