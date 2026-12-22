# Backend Chat UI Streaming Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make the standalone backend chat page render answer text as the backend generates it, while keeping secrets server-side and preserving the WordPress-protected stream route.

**Architecture:** Add a same-origin UI stream endpoint that shares the existing answer preparation, generation, normalization, and SSE event logic. Update the static page JavaScript to read SSE incrementally and finalize the turn only on `complete`; document the endpoint and its access level.

**Tech Stack:** Python 3.12+, FastAPI, Starlette `StreamingResponse`, vanilla browser JavaScript, Server-Sent Events.

## Global Constraints

- Preserve `POST /api/v1/assistant/chat` and its existing JSON contract.
- Preserve `POST /api/v1/assistant/chat/stream` and its WordPress-issued bearer-token requirement.
- Keep `AGENT_SHARED_SECRET`, model provider credentials, and signing tokens out of browser configuration and responses.
- The standalone backend UI stream endpoint has the same unauthenticated access level as the current standalone page and chat endpoint.
- Keep chat history in page memory only; append turns only after successful completion.
- Do not add or run tests unless the user asks for testing or verification.
- This workspace is not a Git repository; do not include commit commands.

---

### Task 1: Share streaming generation and add the backend UI stream route

**Files:**
- Modify: `backend/app/routers/assistant.py`

**Interfaces:**
- Consumes: `ChatRequest`, `prepare_brewing_answer()`, `stream_complete()`, and existing `_sse_event()`.
- Produces: `POST /api/v1/assistant/chat/ui/stream`, accepting `ChatRequest` and returning the same SSE event schema as the protected stream endpoint.

- [x] **Step 1: Extract the current SSE event generator**

Move the `events()` async generator body into a shared helper taking the prepared response and settings. Import `PreparedAnswer` from `app.services.assistant` and `Settings` from `app.settings` for the helper's parameter types:

```python
async def _stream_events(prepared: PreparedAnswer, settings: Settings) -> AsyncIterator[str]:
    try:
        if prepared.no_evidence is not None:
            yield _sse_event("delta", {"text": prepared.no_evidence.answer})
            yield _sse_event("complete", prepared.no_evidence.model_dump(mode="json"))
            return
        assert prepared.messages is not None
        chunks: list[str] = []
        async for text in stream_complete(prepared.messages, settings):
            chunks.append(text)
            yield _sse_event("delta", {"text": text})
        response = normalize_brewing_answer("".join(chunks), prepared.evidence_by_id)
        yield _sse_event("complete", response.model_dump(mode="json"))
    except LLMProviderError as exc:
        yield _sse_event("error", {"code": exc.code, "message": exc.message})
    except Exception:
        yield _sse_event("error", {
            "code": "internal_error",
            "message": "An unexpected server error occurred.",
        })
```

Keep the current event names and payloads unchanged. Preserve the current behavior where preparation errors return JSON before SSE starts and model errors after SSE begins become `error` events.

- [x] **Step 2: Keep the protected plugin endpoint on the shared generator**

Leave the `AGENT_SHARED_SECRET` configuration check and bearer-token verification in `chat_stream()`. After `prepare_brewing_answer()` succeeds, return `StreamingResponse(_stream_events(prepared, settings), ...)` with the existing `text/event-stream`, `Cache-Control: no-cache`, and `X-Accel-Buffering: no` headers.

- [x] **Step 3: Add a same-origin stream endpoint for the standalone page**

Add `chat_ui_stream()` at `/assistant/chat/ui/stream`. It accepts `ChatRequest`, uses `get_settings()` and `prepare_brewing_answer()`, converts preparation errors with the existing `api_error()` helper, and returns the shared generator with the same streaming headers. Do not read `AGENT_SHARED_SECRET`, accept a browser token, or alter the protected endpoint's authorization behavior in this handler.

### Task 2: Make the standalone page consume SSE

**Files:**
- Modify: `backend/app/ui/chat.js`

**Interfaces:**
- Consumes: `POST /api/v1/assistant/chat/ui/stream` and its `delta`, `complete`, and `error` SSE events.
- Produces: Progressively rendered assistant text and a final answer/citations using the existing message and citation rendering functions.

- [x] **Step 1: Replace the JSON fetch with the same-origin stream request**

Change `getAnswer(question)` to POST the existing `{ question, locale, history }` body to `/api/v1/assistant/chat/ui/stream`, request `text/event-stream`, and reject non-2xx responses using the existing JSON error payload shape when available.

- [x] **Step 2: Parse SSE frames incrementally**

Read `response.body` with a `ReadableStream` reader and `TextDecoder`. Parse LF and CRLF frame boundaries, collect `event` and `data` fields, and JSON-parse payloads only for `delta`, `complete`, and `error`. Treat malformed JSON, an invalid event payload, a stream `error`, and EOF before `complete` as failed turns. Do not rely on one network chunk equaling one SSE event.

- [x] **Step 3: Render partial text and finalize from `complete`**

Create the assistant message before reading events, append each `delta.text` through `textContent`, and scroll as chunks arrive. On `complete`, replace the draft text with `payload.answer`, attach citations through `renderCitations(payload.citations)`, and return the final payload for history updates. Do not render streamed text as HTML.

- [x] **Step 4: Preserve the current retry and history behavior**

On any failed or incomplete stream, remove the partial assistant bubble, show the existing retry UI for the original question, and leave prior successful history untouched. Add the user and assistant turns to `state.history` only after `complete`. Keep the existing busy-state and prompt-card behavior.

### Task 3: Document the standalone page stream route

**Files:**
- Modify: `backend/README.md`

**Interfaces:**
- Consumes: The implemented endpoint and UI access model from Tasks 1–2.
- Produces: Documentation that distinguishes the public standalone UI stream route from the WordPress-protected stream route.

- [x] **Step 1: Update the backend chat UI/API documentation**

Document that the standalone page uses `POST /api/v1/assistant/chat/ui/stream` on the same origin, receives SSE events, and does not receive a bearer token or signing secret. State that this endpoint is unauthenticated like the existing backend UI chat endpoint. Keep the WordPress integration documented as using the protected `POST /api/v1/assistant/chat/stream` route with a WordPress-issued token.

## Spec coverage

- Progressive backend-page answers and final citations: Tasks 1–2.
- In-memory successful-turn history, retry, and partial-stream failure handling: Task 2.
- Server-only secrets and unchanged WordPress stream authentication: Task 1.
- Existing JSON endpoint compatibility: Task 1.
- Public access model and deployment documentation: Tasks 1 and 3.
- Deployment-specific reachability or TLS diagnosis is outside this implementation plan.
