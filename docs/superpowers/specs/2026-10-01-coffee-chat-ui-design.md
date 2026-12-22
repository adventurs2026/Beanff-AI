# BeanFF Coffee Chat UI Design

Date: 2026-10-01  
Status: Visual refresh approved; awaiting updated written spec review

## Goal

Add a polished, standalone coffee-brewing chat page to the existing API-first backend. Users can ask questions in a custom BeanFF interface, start from suggested prompts, and read evidence citations returned by the existing assistant API.

## Scope

- Serve the chat page from the same FastAPI service at `GET /`.
- Keep the existing REST API and `/docs` route available without changes to their contracts.
- Provide four clickable starter prompts covering a beginner pour-over recipe, correcting sourness, bloom science, and recommendations based on available equipment.
- Use the existing `POST /api/v1/assistant/chat` endpoint.
- Keep messages only in page memory. Reloading the page starts a new conversation; no backend chat history or browser storage is added.
- Do not add a WordPress plugin or modify the WordPress theme in this phase.

## Approaches considered

1. **FastAPI-served static page (selected):** one service serves the page and API, avoiding a separate frontend runtime and cross-origin setup.
2. **Independent React application:** improves component reuse for a later WordPress integration but adds a build and deployment pipeline before one is needed.

## User experience

- Opening `http://localhost:8080/` shows the custom BeanFF brewing chat. `/docs` remains the API reference.
- The welcome view explains what the brewing coach can help with and presents four suggested questions as usable prompt buttons.
- Selecting a suggestion sends it immediately. Typing a question and pressing Enter sends it; Shift+Enter inserts a newline. The send control remains available to pointer and touch users.
- Submitted user messages and assistant answers appear as a conversation. Assistant responses show returned citations with title, source URL when available, confidence, and contested status.
- The interface distinguishes waiting, empty, and error states. Errors explain that the chat service could not answer and allow the user to retry without losing the current in-memory conversation.
- A clear/new-chat action returns to the welcome state. A small note explains that conversations are not saved.
- Remove the wide desktop brand rail. Use a compact header and a staggered welcome layout with the welcome copy on the left and an original coffee-bed bloom illustration on the right.
- Present the four suggestions as a tasting-card set with small, distinct line icons. Once a conversation starts, keep responses in a narrow reading column and keep the composer at the bottom.
- On mobile, use a compact single-column layout, reduce the bloom illustration, and keep the composer usable at the viewport bottom.

## Visual direction

Use a coffee-tasting field-note direction, tied to BeanFF's existing colors: oat paper (`#F6F1E7`), espresso (`#392A22`), roast brown (`#A36847`), sage (`#8B9B79`), and pale terracotta (`#E8D4C1`). Use Georgia for the display headline, Segoe UI for reading text, and Consolas for compact brewing labels. The recognizable signature is an original top-down coffee-bed bloom illustration drawn with concentric pour ripples. The suggestion cards form a tasting flight beneath the welcome copy; the rest of the page stays quiet and readable.

Use accessible contrast, semantic buttons and form controls, visible keyboard focus, responsive spacing, and reduced-motion support. Do not depend on remote images or external assets for the chat to function.

## Architecture and data flow

- Add a small UI module under `app/ui/` containing static HTML, CSS, and JavaScript.
- FastAPI serves the page and static assets. The browser calls the same-origin versioned assistant endpoint, so no extra frontend server or cross-origin browser configuration is required.
- For each turn, send `question`, `locale`, `history`, and optional `brew_context` using the existing `ChatRequest` schema. Keep the latest bounded conversation only in the page's JavaScript memory.
- Render answer text as text, not trusted HTML. Render citations from the API's structured `citations` array; source links must use HTTP or HTTPS and open safely in a new tab.
- Keep secrets and model configuration on the backend. The page never calls Meilisearch or an LLM provider directly.

## Errors and safety

- Disable duplicate sends while a request is in progress and show a clear waiting state.
- Handle network failures, non-success API responses, invalid JSON, and empty answers without losing prior turns.
- Keep content safe from HTML/script injection by using DOM text APIs. Validate citation URLs before making links.
- The assistant remains responsible for evidence retrieval and no-evidence messaging; the UI must not invent answers or citations.
- The UI does not persist user messages, call analytics, or expose provider keys.

## Acceptance criteria

1. `GET /` serves the chat interface and existing `GET /docs` remains available.
2. Each suggested prompt can start a chat request; typed prompts can be sent with Enter, and Shift+Enter inserts a newline.
3. The request uses the existing assistant API schema and preserves the current conversation context in memory.
4. Assistant answers and structured citations are shown; safe source URLs can be opened by the user.
5. Loading and failure states are understandable, retry works, and a new-chat action clears the visible in-memory conversation.
6. The page is usable at desktop and mobile sizes with keyboard focus and reduced-motion support.
7. Refreshing the page clears the conversation; no user messages are stored by the UI.

## Out of scope

- WordPress theme or plugin integration.
- User accounts, persistent conversations, conversation export, ratings, or analytics.
- Streaming responses, voice input, image uploads, and model/provider configuration in the browser.
- Changes to retrieval, the chat model contract, or the Meilisearch index.

## Review note

This specification defines the approved UI design. Automated tests and runtime checks are not part of this design approval step; implementation verification will follow the user's explicit request if requested.
