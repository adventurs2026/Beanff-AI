# Backend Chat UI Streaming Design

Date: 2026-10-16  
Status: Approved for specification review

## Goal

Update the standalone chat page served by the backend so assistant answers appear as they are generated. Keep the signing secret and model credentials on the server, and preserve the existing WordPress plugin stream authentication.

## Scope

- Change the standalone backend page at `GET /` to use a same-origin streaming endpoint.
- Preserve the existing nonstreaming `POST /api/v1/assistant/chat` contract for existing callers.
- Preserve the existing protected `POST /api/v1/assistant/chat/stream` route and its WordPress-issued bearer-token requirement.
- Keep conversation history in page memory only, adding a turn only after a successful completion.
- Keep the backend page's current access model: the page and its nonstreaming chat endpoint are currently available without authentication. The new page streaming route will have the same access level.
- Do not send `AGENT_SHARED_SECRET`, model provider credentials, or a signing token to the browser.

## Approaches considered

1. **Same-origin backend UI stream route (selected):** Add a UI-specific stream route that calls shared server-side answer preparation and generation logic. The page reads its SSE response directly from the same origin. This keeps secrets private and avoids coupling the backend UI to WordPress token issuance.
2. **Browser token issuance:** Add a token issuer for the backend page and reuse the existing protected route. This exposes a short-lived token to browser code and adds an issuer whose public access would not meaningfully restrict the already-public backend UI.
3. **Keep the JSON route:** Diagnose the existing backend page failure without adding streaming. This would not provide progressive answers.

## User experience

- Typed questions and suggestion cards continue to submit through the existing chat interface.
- The assistant message appears with answer text appended as `delta` events arrive.
- A `complete` event replaces the draft with the normalized final answer and structured citations, including any follow-up question supported by the current response schema.
- The page adds the user and assistant turns to in-memory history only after successful completion.
- On a network failure, HTTP error, malformed event, explicit stream error, or incomplete stream, discard the partial assistant response, show the existing retry affordance, and preserve earlier successful history.
- While a request is active, prevent duplicate sends as today. Aborting a stream when starting a new conversation is not required because the current UI disables that action while busy.

## Architecture and data flow

- Add a same-origin UI route, `POST /api/v1/assistant/chat/ui/stream`, for the standalone page. It accepts the same `ChatRequest` JSON as the existing chat route.
- The route reuses the assistant's preparation, LLM streaming, answer normalization, and SSE event formatting logic. Factor shared stream generation as needed so the existing protected route retains its current token verification and response behavior.
- The UI route returns `text/event-stream` with `delta`, `complete`, and `error` events. It uses no-cache and proxy-buffering headers like the existing protected route.
- The browser calls only the same-origin UI route. It does not receive or construct a bearer token and does not know the shared signing secret.
- Keep retrieval and request validation errors as ordinary HTTP JSON errors when they happen before streaming starts. Failures after streaming starts use an `error` event.
- Update the backend page's JavaScript to parse SSE incrementally, safely render accumulated answer text as text, and render citations from the final structured payload using the existing URL validation behavior.

## Errors and safety

- The UI-specific stream route is public to the same extent as the current backend chat page and nonstreaming chat endpoint. It must not weaken or alter authentication on the WordPress-facing protected route.
- Never return secrets or raw provider exception details in UI route responses. Use the existing safe API and SSE error shapes.
- Do not insert streamed model text as HTML. Preserve safe citation URL validation and `noopener noreferrer` link behavior.
- Do not persist chat history to browser storage or the backend.

## Acceptance criteria

1. The standalone page uses the UI-specific same-origin stream route and displays partial answer text before completion when the backend emits `delta` events.
2. The final answer and citations come from the `complete` payload and appear once, without duplicate text.
3. Successful turns update the bounded in-memory history; failed or incomplete turns do not.
4. Retry, loading state, prompt suggestions, and new-chat behavior remain usable.
5. The page never receives the signing secret, model credentials, or a bearer token.
6. The existing nonstreaming endpoint remains compatible, and the WordPress-protected stream route still rejects absent or invalid tokens.
7. The UI stream response disables intermediary caching and buffering as configured for the existing stream route.

## Out of scope

- Changing how the WordPress plugin reaches the backend.
- Making the standalone backend UI private or adding user accounts, session auth, rate limits, or quotas.
- Removing the existing nonstreaming chat endpoint.
- Persisting conversation state or changing retrieval/model behavior.
- Investigating deployment-specific DNS, TLS, proxy, or service availability issues beyond the route behavior needed for the UI stream.
