# Slot-filling RAG and user preference memory

Date: 2026-10-30  
Status: Original design approved in chat on 2026-10-30. Page-specific slot policies added on 2026-10-31 at the user's request.

## Goal

Guide users through coffee questions by asking for missing information before retrieval. When enough information is available, retrieve coffee knowledge with Meilisearch filters, answer with citations, and use each authenticated WordPress user's explicitly stated preferences across sessions.

## Scope

- Add a LangGraph workflow to the backend assistant for structured intent and slot extraction, slot merging, routing, retrieval, and response preparation.
- Reuse `BrewContext` fields and the existing `brewing` and `tweaking` knowledge topics.
- Derive a page-specific slot policy from `page_context.url`. Blend paths collect blend preferences; other pages with context collect pour-over guidance slots.
- Use a user's verified WordPress JWT `sub` as the only identity for durable preference memory. Normalize numeric subjects as `wp:<id>` and hash other safe string subjects before use. Do not accept a user ID from the request body.
- Add an optional `conversation_id` to chat requests. WordPress requests with one use a user-scoped LangGraph checkpoint. Requests without one continue to use the submitted bounded history and do not create a persistent thread checkpoint.
- Save long-term preferences and workflow checkpoints in SQLite files below `state_dir`.
- Preserve the existing administrator authentication model. Administrator chats do not read or write WordPress user profiles.
- Keep Meilisearch as the knowledge search service and preserve existing citation and commerce behavior.

## Approaches considered

1. **Python state machine with SQLite profiles:** Adds no graph dependency and can reuse the current assistant flow, but does not provide the requested LangGraph checkpoint workflow.
2. **LangGraph with SQLite profiles and checkpoints (selected):** Matches the requested state machine and persistent per-thread context without adding a database service. It adds LangGraph packages and SQLite lifecycle management.
3. **LangGraph with PostgreSQL:** Supports sharing state across multiple API instances, but adds a database service, credentials, migrations, and deployment work that the current backend does not have.

## Data model

### Conversation state

The LangGraph checkpoint stores only conversation fields that need to survive a turn:

- intent: recipe guidance, page-specific brewing guidance, brew diagnosis, bean recommendation, blend recommendation, blend adjustment, or general coffee question;
- knowledge topic: `brewing`, `tweaking`, or unset;
- page mode: blending, brewing, or unset;
- known slots from `BrewContext`: drink style, method family, method, brewer device, dose, water, ratio, coffee, roast level, target flavor, and current result;
- the intent-specific required slots that remain empty.

The current request, bounded history, loaded profile, extraction output, rewritten query, and prepared response live in run-scoped graph context. The structured extraction includes an explicit `continues_prior_intent` decision so a short follow-up does not trap an unrelated question in the old flow. Run-scoped values are not written to the checkpoint database. This keeps request content out of durable conversation state.

Slot values are extracted from the current turn and relevant history, then merged with explicit client context. An explicit correction in the current turn replaces an older slot value. The graph does not require every `BrewContext` field. It uses a policy by intent. Brew diagnosis requires a brewing method or device and a description of the cup problem. Recipe guidance requires the method or device. Bean recommendations require a flavor goal only when the request does not name another usable constraint. The graph asks concise questions for the most useful missing values.

Page-aware recommendation requests use a stricter policy. The Build Your Own page requires a drink style (`black_coffee` or `with_milk`), a confirmed avoid-list (an explicit empty list means no avoidances), and a positive flavor goal before retrieval. It filters to the existing `tweaking` topic and can use current BYO bean descriptions and profile values alongside retrieved evidence. Other pages with context require a filter or brewer, roast level, and desired flavor before filtering to `brewing` evidence. Standalone definitions and explanations skip these recommendation slots. A changed brew method replaces the previous `method_family` filter. Follow-up messages ask no more than two questions and use familiar food comparisons.

### Durable profile

The profile table stores one row per WordPress account, keyed by a namespaced actor key derived from the verified JWT subject. Positive integer and numeric-string subjects normalize to a key such as `wp:123`; other safe string subjects map to `wp:id:<sha256>`. It stores typed preferences as JSON with update timestamps. Preference keys include disliked flavors, preferred flavors, brew methods, roast preferences, and drink style. Values have per-field validation and length limits.

Only clear statements from the user update this table. The model may propose typed updates through structured output, but code validates those updates before storage. An explicit correction replaces the corresponding preference. Missing or uncertain values leave existing preferences unchanged. Profile content is passed to the answer model as user data, never as instructions.

### Search metadata

Keep the existing `knowledge_topics` values and Meilisearch filterable attribute. The indexer already exposes `knowledge_topics`, `method_family`, `method`, and `brewer_device` as filterable attributes. Apply a hard filter for the resolved topic and the existing `assistant_eligible` and allowed document type rules. Use the indexed method-family values (`cold`, `espresso`, `immersion`, `percolation_other`, and `pour_over`) as hard method filters; add an exact method or device filter only when the extracted value maps to the indexed field. Do not claim that filtering guarantees a correct answer; citations and evidence checks remain required.

## Workflow

1. **Load context:** For a valid WordPress stream token, derive the actor from the signed `sub`, load that profile, and use the optional `conversation_id` to select a checkpoint namespaced by actor. Other chat routes have no WordPress profile.
2. **Extract:** Ask the validated chat model for structured intent, topic, slot values, explicit preference updates, and unresolved fields. Validate the response against a Pydantic model before using it.
3. **Merge:** Combine extracted slots, current `BrewContext`, relevant recent history, and saved preferences. Current explicit corrections take precedence.
4. **Persist preferences:** Validate and save explicit preference updates under the authenticated actor. Never use a caller-supplied identity.
5. **Route:** If the intent policy still requires a slot, return a follow-up response without calling Meilisearch. Otherwise construct a rewritten retrieval query from the question, known slots, bounded history, and profile preferences.
6. **Retrieve and answer:** Search Meilisearch with the topic and existing eligibility filters, then pass the evidence through the current citation-aware answer path.

The graph runs for the existing assistant routes. Durable profiles and user-scoped checkpoints apply only to the WordPress-authenticated stream route. Existing administrator routes continue without user-profile memory.

## Persistence and identity safety

- Store the preference database and checkpoint database below `state_dir`, which is already mounted for backend state in deployment.
- Checkpoints contain only intent, topic, merged `BrewContext` slots, and missing-slot names. Requests, history, profiles, queries, and answers stay in run-scoped memory.
- Use SQLite transactions, parameterized queries, schema versioning, and a busy timeout. Keep profile writes atomic.
- Namespace checkpoint thread identifiers with the validated WordPress subject. A caller-controlled `conversation_id` can select only a thread inside that caller's namespace.
- Reject malformed WordPress subjects before profile or checkpoint access. Normalize only signed claim values, never request-body values.
- Do not log preference values, full prompts, or raw token claims.
- If structured extraction fails, do not run an unfiltered retrieval. Return the existing safe provider error shape.

## Compatibility

- `conversation_id` is optional, so existing request bodies remain valid.
- Existing client history continues to support multi-turn query rewriting when no conversation ID is supplied.
- The existing Meilisearch index needs no label migration. If index settings are missing any required filterable attribute, index setup must add it through the existing settings update path.
- Preserve response shape, stream event names, citations, model selection, and commerce action validation. A slot follow-up uses the existing `follow_up_question` response field.

## Acceptance criteria

1. A request missing an intent-required slot returns one targeted follow-up and makes no Meilisearch request.
2. A request with enough slots searches only eligible documents for its resolved topic and applies available method/device filters.
3. Structured extraction merges current user corrections over older values and does not persist uncertain preference guesses.
4. A clear preference such as disliking acidity is available to the same WordPress user in a later session.
5. Two WordPress subjects cannot read each other's profiles or checkpoints, even if they submit the same `conversation_id`.
6. A request body cannot select or overwrite another user's profile.
7. Requests without `conversation_id` remain compatible and use their provided history without durable thread checkpoints.
8. Administrator chats remain outside WordPress profile storage.
9. Retrieval and answer citations retain the existing eligibility, source freshness, and citation validation behavior.
10. The backend can start with an empty state directory and create or upgrade its SQLite schema safely.
11. The `/byo/` page does not retrieve blend options until drink style, flavor avoidances, and a positive flavor direction are known.
12. Other pages with context do not retrieve brewing guidance until filter or brewer, roast level, and desired flavor are known.
13. A blend proposal does not change the live BYO recipe unless the user explicitly requests an adjustment.

## Out of scope

- Changes to the WordPress plugin or frontend to generate and send `conversation_id` values.
- Adding multiple administrator accounts or administrator profile memory.
- Replacing Meilisearch, migrating knowledge labels, or guaranteeing retrieval correctness.
- Changing commerce actions, product catalog data, or the current user-facing answer model selection.
- A profile-management UI or user-facing preference export/delete endpoints.
