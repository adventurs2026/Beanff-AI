# Slot-filling RAG Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add an intent-aware LangGraph assistant that asks for required coffee context before Meilisearch retrieval and remembers explicit preferences for authenticated WordPress users across sessions.

**Architecture:** Keep request and response contracts in `schemas.py`, define extraction and slot policy in a focused service module, store profile preferences in SQLite, and compose the workflow with LangGraph plus its async SQLite checkpointer. The graph calls the existing citation-aware retrieval path with an expanded query and topic filter; the WordPress token subject supplies the profile and checkpoint namespace. Existing commerce shortcuts and administrator auth remain in place.

**Tech Stack:** Python 3.12, FastAPI, Pydantic 2, LiteLLM/OpenRouter tool calling, LangGraph 1.x, `langgraph-checkpoint-sqlite` 3.x `AsyncSqliteSaver`, SQLite, and Meilisearch.

## Global Constraints

- Only a verified WordPress JWT `sub` identifies a durable profile. Normalize positive numeric subjects to `wp:<id>` and hash other safe string subjects; never accept identity from request data.
- Durable profile preferences and WordPress checkpoints live below `state_dir`; administrator chats do not access WordPress profiles.
- `conversation_id` is optional and bounded. Requests without it continue to use supplied bounded history without a durable checkpoint.
- Reuse `brewing` and `tweaking`, `knowledge_topics`, and existing filterable metadata. Do not migrate knowledge labels.
- Do not change frontend/plugin files, commerce action validation, citation rules, or stream event names.
- Structured extraction failure must stop retrieval; do not fall back to an unfiltered query.
- SQLite checkpointing is for the current single-API/light-duty deployment. Moving to multiple API replicas requires shared PostgreSQL persistence.
- This workspace has no Git repository, so do not add commit steps or initialize Git.

---

## File map

- `app/schemas.py`: Add optional `conversation_id` to `ChatRequest` with a bounded safe character set.
- `app/services/assistant_slots.py`: Define typed intent, extracted slots, preference updates, extraction prompt/tool schema, intent-specific slot requirements, slot merge, missing-field selection, and query rewrite.
- `app/services/model_selection.py`: Return a generic safe unsupported-tools error that covers both structured extraction and storefront actions.
- `app/services/assistant_memory.py`: Create/version the profile SQLite schema and expose actor-scoped read and update functions.
- `app/services/assistant_checkpoints.py`: Own the async SQLite checkpointer lifecycle and compile/cache the graph against the opened saver.
- `app/services/assistant_workflow.py`: Define graph state and nodes for profile loading, extraction, merge, preference persistence, routing, and retrieval delegation.
- `app/services/assistant.py`: Integrate the workflow with `PreparedAnswer`, retaining direct product answers, blend explanations, commerce clarification, and the existing retrieval/answer behavior.
- `app/routers/assistant.py`: Pass the verified JWT actor and optional conversation ID into the workflow; reject malformed subjects before persistent access.
- `app/main.py`: Open and close the graph/checkpointer through FastAPI lifespan.
- `app/search/retriever.py`: Keep existing safe filter builders and extend retrieval options with resolved topic and any exact method/device constraints.
- `app/search/indexer.py`: Confirm all queried fields remain filterable; add a field only if it is absent from the existing filterable settings list.
- `pyproject.toml`, `uv.lock`: Add LangGraph and SQLite checkpointer dependencies through `uv` and lock resolved compatible versions.
- `tests/test_assistant_slots.py`: Cover Pydantic output validation, intent-specific requirements, merge precedence, preference quote checks, and deterministic query rewriting.
- `tests/test_assistant_memory.py`: Cover schema creation/versioning, preference upserts, actor isolation, explicit correction, and concurrent-safe SQLite access.
- `tests/test_assistant_workflow.py`: Cover follow-up routing, retrieval routing, user-scoped checkpoints, and extraction failure behavior with model/search calls mocked.
- `tests/test_openrouter.py`: Cover the structured extraction tool contract and fail-closed model compatibility.
- `tests/test_knowledge_meilisearch.py`: Cover topic/method/device filter composition and escaping.
- `README.md`: Document preference retention, WordPress identity source, SQLite files, optional `conversation_id`, and the one-API-instance checkpoint boundary.

## Interfaces

Define these interfaces before implementing graph nodes so tasks use one contract:

```python
class CoffeeIntent(StrEnum):
    RECIPE_GUIDANCE = "recipe_guidance"
    BREWING_GUIDANCE = "brewing_guidance"
    BREW_DIAGNOSIS = "brew_diagnosis"
    BEAN_RECOMMENDATION = "bean_recommendation"
    BLEND_RECOMMENDATION = "blend_recommendation"
    BLEND_ADJUSTMENT = "blend_adjustment"
    GENERAL = "general"

class PreferenceUpdate(BaseModel):
    key: Literal["disliked_flavors", "preferred_flavors", "brew_methods", "roast_preferences", "consumption_style"]
    values: list[str]
    source_quote: str

class SlotExtraction(BaseModel):
    intent: CoffeeIntent
    continues_prior_intent: bool
    topic: Literal["brewing", "tweaking"] | None
    history_slots: BrewContext
    turn_slots: BrewContext
    preference_updates: list[PreferenceUpdate]
    rewritten_query: str

def merge_slots(previous: BrewContext, history_slots: BrewContext, request_context: BrewContext, turn_slots: BrewContext) -> BrewContext: ...
def missing_slots(intent: CoffeeIntent, slots: BrewContext) -> list[str]: ...
def verified_actor_id(claims: dict[str, object]) -> str: ...
async def get_profile(actor_id: str, settings: Settings) -> UserProfile: ...
async def update_profile(actor_id: str, updates: list[PreferenceUpdate], user_texts: list[str], settings: Settings) -> UserProfile: ...
async def run_assistant_workflow(request: ChatRequest, settings: Settings, request_id: str | None, actor_id: str | None) -> PreparedAnswer: ...
```

Use `AssistantState` for checkpointed intent, topic, merged slots, missing-slot names, and page mode. Pass the request, actor ID, profile, extraction, rewritten query, and prepared answer in run-scoped `AssistantContext`, so raw request data never enters checkpoints. The structured extraction marks whether a turn continues an active follow-up or starts a standalone request. Keep extracted slot strings within the corresponding `BrewContext` length limits. `BrewContext.method_family` uses the indexed values `cold`, `espresso`, `immersion`, `percolation_other`, and `pour_over`. Validate `source_quote` against actual recent user-authored messages before accepting a preference update.

Only recommendation intents use page-specific required slots. General definitions and explanations answer without restarting setup questions. When the user changes brewing methods, update the canonical method-family slot before building Meilisearch filters.

Derive `CoffeePageMode` from `page_context.url`. Blend paths such as `/byo/` require drink style, a confirmed flavor avoid-list, and a positive flavor goal. Other pages with context require filter or brewer, roast level, and desired flavor. Keep follow-ups to two questions maximum. Do not retrieve blend options before the required slots are complete, and do not apply a proposed ratio without explicit user authorization.

## Task 1: Define and validate structured slot extraction

**Files:**
- Modify: `app/schemas.py`
- Create: `app/services/assistant_slots.py`
- Modify: `app/services/model_selection.py`
- Create: `tests/test_assistant_slots.py`
- Modify: `tests/test_openrouter.py`

**Interfaces:**
- Consumes: `BrewContext`, `ChatRequest`, `Settings`, and `complete_with_tools`.
- Produces: `CoffeeIntent`, `PreferenceUpdate`, `SlotExtraction`, `merge_slots`, `missing_slots`, `build_retrieval_query`, and `extract_slots` for the graph and service integration.

- [ ] **Step 1: Add failing model and slot-policy tests.** Cover all `BrewContext` fields, unknown intent/topic rejection, diagnosis requiring method/device plus current result, recipe guidance requiring method/device, and a recommendation with a usable stated constraint requiring no flavor follow-up.
- [ ] **Step 2: Run the focused tests.** Run `uv run python -m unittest discover -s tests -p "test_assistant_slots.py" -v`. Expected: the new tests fail because the types and helpers do not exist.
- [ ] **Step 3: Implement strict Pydantic extraction types and policy tables.** Keep required slots in one `dict[CoffeeIntent, tuple[tuple[str, ...], ...]]`; each inner tuple is one acceptable alternative group, so a method or device satisfies the same requirement without duplicated branch logic.
- [ ] **Step 4: Add slot merging and deterministic query construction.** Extract `history_slots` only from earlier user messages and `turn_slots` only from the latest user message. Overlay values in this order: history slots, prior checkpoint slots, current request `BrewContext`, then latest-turn slots. This makes the current turn win over stale client context while allowing clients without a conversation ID to reconstruct values from bounded history. Include the newest question, resolved slots, bounded relevant history, and allowed profile preferences in the retrieval query.
- [ ] **Step 5: Implement structured extraction with the existing LiteLLM tool-call path.** `extract_slots(request, settings, request_id) -> SlotExtraction` invokes `complete_with_tools` with a single required tool whose JSON schema mirrors `SlotExtraction`; parse arguments with `SlotExtraction.model_validate_json`. Use the requested model. If the model lacks `tools` and `tool_choice`, raise the safe existing generic model error and do not retrieve. Update `model_selection.py` so the error no longer incorrectly says the model cannot perform storefront actions when the caller needs structured extraction.
- [ ] **Step 6: Verify slot tests and OpenRouter request contract.** Run the focused slot suite and `uv run python -m unittest discover -s tests -p "test_openrouter.py" -v`. Confirm the tool name is fixed, model routing remains exact, malformed output fails closed, and no raw provider detail reaches the caller.

## Task 2: Add the WordPress user preference database

**Files:**
- Create: `app/services/assistant_memory.py`
- Create: `tests/test_assistant_memory.py`

**Interfaces:**
- Consumes: validated actor ID and `PreferenceUpdate` records.
- Produces: `UserProfile`, `get_profile`, `update_profile`, and `verified_actor_id` for graph and route integration.

- [ ] **Step 1: Write failing profile persistence tests.** Cover empty profile defaults, explicit preference insertion, correction replacing the same key, a second actor receiving an empty profile, invalid subject rejection, quote mismatch rejection, idempotent repeated updates, and concurrent reads/writes to distinct actor rows.
- [ ] **Step 2: Run the focused memory tests.** Run `uv run python -m unittest discover -s tests -p "test_assistant_memory.py" -v`. Expected: imports fail until the store exists.
- [ ] **Step 3: Implement SQLite schema and version initialization.** Use `state_dir/assistant-profiles.sqlite3`, `PRAGMA user_version`, a `profiles(actor_id TEXT PRIMARY KEY, preferences_json TEXT NOT NULL, updated_at INTEGER NOT NULL)` table, parameterized SQL, a bounded busy timeout, and short-lived connections inside `asyncio.to_thread` calls.
- [ ] **Step 4: Validate actor and preference input at the boundary.** Accept positive integer or bounded safe-string JWT subjects. Normalize positive numeric subjects as `wp:<subject>`; hash other safe strings into `wp:id:<sha256>`. Limit each preference value to 80 characters and each update to 10 values. Save a proposed update only when its non-empty `source_quote` appears verbatim in one of the actual recent user messages. Use an upsert transaction so retrying an identical update produces the same row state.
- [ ] **Step 5: Verify profile tests.** Run the focused memory suite. Inspect the temporary database to confirm it contains no token, prompt, conversation history, or profile values for other actors.

## Task 3: Add an async SQLite LangGraph checkpointer

**Files:**
- Modify: `pyproject.toml`
- Modify: `uv.lock`
- Create: `app/services/assistant_checkpoints.py`
- Create: `tests/test_assistant_checkpoints.py`
- Modify: `app/main.py`

**Interfaces:**
- Consumes: `state_dir`, the graph builder from Task 4, and WordPress thread keys from Task 5.
- Produces: lifespan-managed `open_assistant_graph(settings)` and `close_assistant_graph()` accessors.

- [ ] **Step 1: Add failing checkpoint lifecycle tests.** Use a temporary `state_dir` to verify graph compilation against a real async saver, checkpoint persistence after closing and reopening, isolation of two thread IDs, no checkpoint when `conversation_id` is absent, and clean connection shutdown.
- [ ] **Step 2: Add compatible dependencies.** Run `uv add "langgraph>=1,<2" "langgraph-checkpoint-sqlite>=3,<4"`. Inspect `uv.lock` to confirm the resolver selected compatible versions and Python 3.12 wheels.
- [ ] **Step 3: Implement saver lifecycle.** Use `AsyncSqliteSaver` at `state_dir/assistant-checkpoints.sqlite3` with an application-lifetime `aiosqlite` connection. Cache the compiled graph for the application lifespan. Call `setup` before serving requests and close the connection on shutdown. Enable strict checkpoint deserialization with an explicit MsgPack class allowlist.
- [ ] **Step 4: Add FastAPI lifespan wiring.** Replace the bare app initialization in `app/main.py` with a lifespan context that opens and closes the assistant graph, without changing middleware, routes, or health-check behavior.
- [ ] **Step 5: Verify checkpoint lifecycle tests.** Run `uv run python -m unittest discover -s tests -p "test_assistant_checkpoints.py" -v` and the existing import/startup tests. Expected: the same state directory reopens prior checkpoints, and separate thread keys return separate state.

## Task 4: Build the LangGraph slot-filling workflow

**Files:**
- Create: `app/services/assistant_workflow.py`
- Create: `tests/test_assistant_workflow.py`
- Modify: `app/services/assistant_checkpoints.py`

**Interfaces:**
- Consumes: Task 1 extraction/policy helpers, Task 2 profile API, Task 3 checkpointer, and a retrieval callback.
- Produces: `build_assistant_graph(checkpointer)`, a typed checkpoint `AssistantState`, run-scoped `AssistantContext`, and graph nodes `load_profile`, `extract`, `merge`, `save_preferences`, `route`, `follow_up`, and `retrieve`.

- [ ] **Step 1: Write failing graph behavior tests with node dependencies mocked.** Assert that incomplete diagnosis produces one follow-up and never invokes retrieval; complete brewing context invokes retrieval once with topic and rewritten query; an explicit correction reaches the retrieval query; preference writes use only the actor from state; and extraction failure never routes to retrieval.
- [ ] **Step 2: Implement typed state and graph nodes.** Use `StateGraph(AssistantState, context_schema=AssistantContext)`. Keep only conversation intent, topic, slots, and missing-slot names in checkpoint state. Carry request data, profile, extraction, query, and response in run-scoped context. Load a profile only when `actor_id` exists. Extract against the current request plus bounded history while extracting slot values only from the latest user message. Merge prior checkpoint slots, request context, and turn slots in that order. Persist only quote-verified preference updates. Route on `missing_slots`. The follow-up node returns a `PreparedAnswer` whose `no_evidence` field contains a `ChatResponse` with `follow_up_question`; the retrieve node calls the existing assistant retrieval function with the rewritten query and resolved context.
- [ ] **Step 3: Implement conditional edges.** Wire `START -> load_profile -> extract -> merge -> save_preferences -> route`; route to `follow_up` or `retrieve`, then `END`. Keep one route decision based on the typed `route` field.
- [ ] **Step 4: Scope checkpoint keys.** For an actor and conversation ID, construct a stable `wp:<subject>:<sha256(conversation_id)>` thread key. Bound and validate conversation ID in `ChatRequest`; never use a caller-provided thread key directly. Invoke without `configurable.thread_id` when no conversation ID is present.
- [ ] **Step 5: Verify mocked graph tests.** Run the focused workflow suite. Confirm the incomplete-slot test observes zero retrieval calls and the complete-slot test observes exactly one.

## Task 5: Integrate the graph with the assistant and Meilisearch

**Files:**
- Modify: `app/services/assistant.py`
- Modify: `app/services/assistant_workflow.py`
- Modify: `app/search/retriever.py`
- Modify: `app/search/indexer.py` only if an existing filterable field is missing
- Modify: `tests/test_knowledge_meilisearch.py`
- Modify: `tests/test_openrouter.py`

**Interfaces:**
- Consumes: Task 4 graph and the existing `PreparedAnswer`, current evidence filtering, citation normalization, and Meilisearch query functions.
- Produces: `prepare_brewing_answer(request, request_id, settings, actor_id=None)` as the route-facing assistant preparation function, with existing response type.

- [ ] **Step 1: Add retrieval filter tests.** Assert topic adds `knowledge_topics = "brewing"` or `"tweaking"`, canonical `method_family` values are safely filtered, exact mapped `method` and `brewer_device` values are safely quoted, absent values add no filter, and the existing allowed-type and `assistant_eligible` filters remain required.
- [ ] **Step 2: Extract the current retrieval block into a retrieval callback.** Move only retrieval preparation from `prepare_brewing_answer` into a helper that accepts `query`, `topic`, resolved slots, and profile preferences. Preserve current model validation, evidence freshness, evidence limits, citation payload, and no-evidence behavior.
- [ ] **Step 3: Connect the graph through the callback.** Keep direct product answers, blend explanations, pending cart clarification, and authorized ratio-tool routing ahead of the general knowledge workflow. Send ordinary coffee questions through the graph. Preserve the same final `PreparedAnswer` contract for JSON and streaming answer handlers.
- [ ] **Step 4: Add topic and slot filters.** Compose the resolved topic and canonical method-family filters with existing type and assistant eligibility conditions through the existing `build_filters` helper. The current extraction maps `method_family` to the indexed schema; exact `method` and `brewer_device` filters remain out until the code has a canonical mapping for those free-form values.
- [ ] **Step 5: Verify retrieval and assistant behavior suites.** Run focused Meilisearch, commerce, action-execution, and assistant tests. Expected: slot follow-ups avoid search; normal retrieval keeps citations and source freshness; commerce actions use the previous validation path.

## Task 6: Bind WordPress identity to profiles and checkpoints

**Files:**
- Modify: `app/routers/assistant.py`
- Modify: `tests/test_openrouter.py`
- Modify: `tests/test_action_execution.py`
- Create or modify: `tests/test_assistant_identity.py`

**Interfaces:**
- Consumes: verified JWT claims, `ChatRequest.conversation_id`, and `prepare_brewing_answer(..., actor_id=...)`.
- Produces: authenticated WordPress route calls with an actor ID derived only from validated token claims.

- [ ] **Step 1: Write failing route identity tests.** Cover invalid or non-positive `sub` rejection, a positive subject reaching the workflow as `wp:<subject>`, a body field named `user_id` having no effect, invalid model-claim handling unchanged, and one user unable to address another user's checkpoint with a shared conversation ID.
- [ ] **Step 2: Add `conversation_id` validation to `ChatRequest`.** Accept optional strings up to 128 characters matching `[A-Za-z0-9_-]+`; preserve all existing bodies that omit it. Update test token fixtures from string subjects to positive integer WordPress subjects.
- [ ] **Step 3: Derive identity only after token verification.** In `chat_stream`, validate `claims["sub"]` as a positive integer and pass the namespaced actor ID to assistant preparation. Reject invalid claims with the same safe unauthorized response. Do not add an identity field to `ChatRequest`.
- [ ] **Step 4: Keep administrator endpoints outside profile memory.** Call assistant preparation with `actor_id=None` from the JSON and admin UI stream routes. Keep admin dependencies and CSRF checks unchanged.
- [ ] **Step 5: Verify route and action tests.** Run focused identity, token, streaming, and action execution tests. Confirm bad tokens cannot create profile/checkpoint rows and commerce action contracts remain unchanged.

## Task 7: Document deployment behavior and run integrated verification

**Files:**
- Modify: `README.md`
- Modify: tests touched by Tasks 1-6 only if an integration gap is found

**Interfaces:**
- Consumes: final API and SQLite lifecycle contracts from Tasks 1-6.
- Produces: deployment/operator documentation and an integrated verified backend change.

- [ ] **Step 1: Document the feature and operating limits.** Explain the two SQLite files under `data/state`, WordPress `sub` as the only profile identity, optional `conversation_id`, explicit-preference-only writes, the one API instance limit for SQLite checkpoints, safe state backup, and that existing `brewing`/`tweaking` labels need no migration.
- [ ] **Step 2: Run all backend unit tests.** Run `uv run python -m unittest discover -s tests -v`. Expected: existing behavior plus the new slot, profile, checkpoint, routing, and filter cases pass.
- [ ] **Step 3: Run syntax and startup checks.** Run `uv run python -m compileall -q app tests` and the existing FastAPI import/startup test. Confirm an empty `state_dir` starts, creates versioned databases, and shuts down without an open SQLite connection.
- [ ] **Step 4: Review the final diff and documentation.** Check for a token, profile, or conversation ID in logs; request-controlled identity; unfiltered retrieval on extraction failure; changes to frontend files; and accidental changes to citation, commerce, or SSE contracts. Since this workspace has no Git metadata, review changed paths directly and do not attempt a commit.

## Documentation references

- [LangGraph persistence and checkpoints](https://docs.langchain.com/oss/python/langgraph/persistence)
- [LangGraph SQLite checkpoint package and async saver](https://reference.langchain.com/python/langgraph.checkpoint.sqlite)

`AsyncSqliteSaver` supports asynchronous use through `langgraph-checkpoint-sqlite`; LangChain documents SQLite as a lightweight option and recommends a production database for higher-write workloads. This plan keeps the approved SQLite choice within the current single-API deployment boundary.
