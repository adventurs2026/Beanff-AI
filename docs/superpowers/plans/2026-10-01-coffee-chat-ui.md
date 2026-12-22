# BeanFF Coffee Chat UI Implementation Plan

Status: Visual refresh complete; the page was reloaded and reviewed in the browser. No automated tests or chat requests were run.

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Serve a custom BeanFF coffee chat page from the existing FastAPI backend, with suggested prompts and cited assistant replies.

**Architecture:** Add a small static UI bundle under `app/ui/`, serve it at `/` and its assets from `/ui-assets/` using FastAPI. The page calls the same-origin `/api/v1/assistant/chat` route; the browser keeps only bounded successful turns in memory.

**Tech Stack:** Python 3.12, FastAPI, semantic HTML, CSS, browser JavaScript, existing chat API.

## Global Constraints

- “Opening `http://localhost:8080/` shows the custom BeanFF brewing chat. `/docs` remains the API reference.”
- “Keep messages only in page memory. Reloading the page starts a new conversation; no backend chat history or browser storage is added.”
- “Render answer text as text, not trusted HTML.”
- “Render citations from the API's structured `citations` array; source links must use HTTP or HTTPS and open safely in a new tab.”
- “Keep secrets and model configuration on the backend. The page never calls Meilisearch or an LLM provider directly.”
- “Do not add a WordPress plugin or modify the WordPress theme in this phase.”
- Do not create or run automated tests unless the user asks for testing or verification.

---

## File Structure

- `app/ui/index.html`: semantic tasting-journal chat layout, compact header, bloom illustration, suggestion buttons, conversation region, composer, and live status.
- `app/ui/chat.css`: responsive field-note visual system, illustration, tasting-card prompts, message/citation styles, focus states, and reduced-motion behavior.
- `app/ui/chat.js`: four icon-bearing suggestions, request handling, in-memory history, rendering, errors, retry, clear-chat, and keyboard behavior.
- `app/main.py`: mount static assets at `/ui-assets/` and serve `index.html` from `/` without changing API routes.
- `README.md`: document the UI URL, prerequisites, and same-origin API behavior.

## Task 1: Build the static chat page

**Files:** Create `app/ui/index.html`, `app/ui/chat.css`, `app/ui/chat.js`.

**Interfaces:**
- Browser request: `POST /api/v1/assistant/chat` with `{ question, locale, history }`.
- Successful browser history items use `{ role: "user" | "assistant", content: string }`.
- `chat.js` exports no module API; it binds controls declared by stable element IDs in `index.html`.

- [x] **Step 1: Create the semantic page shell**

Add an English BeanFF chat page with a compact brand rail, main heading and welcome text, four prompt buttons, an initially empty conversation log (`aria-live="polite"`), status element, textarea, send button, new-chat button, and a visible note that chats are not saved. Link `/ui-assets/chat.css` and `/ui-assets/chat.js`.

- [x] **Step 2: Style desktop and mobile layouts**

Use CSS tokens based on `#734A32`, `#A36847`, `#FAF6EC`, warm white, and muted sage. Desktop uses a narrow left rail and centered conversation column; below 720px collapse to one column and pin the composer to the viewport bottom. Add visible `:focus-visible` styles and a `prefers-reduced-motion: reduce` rule.

- [x] **Step 3: Wire prompt selection, sending, and keyboard behavior**

Define four suggestion records in `chat.js`, each with label and complete question. A suggestion submits immediately. Enter submits a non-empty question, Shift+Enter preserves a newline, and button/touch submission uses the same handler. Disable duplicate submission while awaiting a response.

- [x] **Step 4: Implement in-memory request history and retry**

Send the user question, `navigator.language`, and current successful `history` to `/api/v1/assistant/chat`. On success, add user and answer turns to the bounded in-memory history. On failure, retain existing successful turns, show the failed question and a retry control, and do not append that failed turn to the API history until success. Never use localStorage/sessionStorage.

- [x] **Step 5: Render messages, citations, and errors safely**

Build dynamic UI with `document.createElement` and `textContent`. Render citations from response objects with title, confidence, contested label, and an optional source link only when `new URL(source_url).protocol` is `http:` or `https:`; set `target="_blank"` and `rel="noopener noreferrer"`. Handle HTTP failures, network errors, invalid JSON, and missing/empty answer with a clear retryable message.

- [x] **Step 6: Implement new-chat behavior**

The new-chat control clears in-memory history, retry state, visible messages, and status; it restores the welcome suggestions and returns focus to the question field.

## Task 2: Serve the page from FastAPI

**Files:** Modify `app/main.py`.

**Interfaces:**
- `GET /` serves `app/ui/index.html` as `text/html` and is omitted from OpenAPI schema.
- `GET /ui-assets/chat.css` and `/ui-assets/chat.js` are served from `app/ui/`.
- Existing `/health`, `/docs`, and `/api/v1/*` routes retain their paths and behavior.

- [x] **Step 1: Mount UI assets using an absolute package-relative directory**

Use `Path(__file__).parent / "ui"` as the static directory; mount it with `StaticFiles(directory=..., check_dir=True)` at `/ui-assets` before the root route. Avoid paths relative to the process working directory.

- [x] **Step 2: Add the root page route**

Add an `@app.get("/", include_in_schema=False)` handler returning `FileResponse(UI_DIR / "index.html")`. Keep existing routers and exception handlers unchanged.

## Task 3: Document and hand off the interface

**Files:** Modify `README.md`.

- [x] **Step 1: Add the chat UI entry point and requirements**

Document `http://localhost:8080/`, note that `/docs` remains available, and state the knowledge index and `CHAT_MODEL` must be configured for answers. Describe four suggestion prompts, in-memory-only conversations, and citations. Do not imply runtime verification has been performed.

## Task 4: Apply the approved tasting-journal visual refresh

**Files:** Modify `app/ui/index.html`, `app/ui/chat.css`, `app/ui/chat.js`.

- [x] **Step 1: Replace the tall brand rail with an editorial header and split welcome panel**

Keep the existing element IDs used by `chat.js`. Present a compact BeanFF lockup and status in the header; add a welcome hero, a static inline top-down coffee-bed bloom illustration, the four suggestion cards, and the existing conversation/composer containers.

- [x] **Step 2: Apply the approved visual tokens and responsive layout**

Use oat `#F6F1E7`, espresso `#392A22`, roast `#A36847`, sage `#8B9B79`, and pale terracotta `#E8D4C1`; use Georgia display text, Segoe UI body copy, and Consolas labels. Remove the existing full-height rail, balance the welcome copy with the brew illustration on desktop, and stack those elements on mobile.

- [x] **Step 3: Give each suggested question its own line icon and helper copy**

Keep the four existing question strings. Render inline SVG icons through `document.createElementNS`, add one sentence of helper text per card, and preserve button labels and click-to-send behavior.

- [x] **Step 4: Keep conversation presentation, accessibility, and mobile composer intact**

Preserve visible focus styles, reduced-motion rules, live status, readable citations, in-memory chat behavior, and the responsive bottom composer while restyling both welcome and conversation states.

## Plan Self-Review

- Every acceptance criterion maps to Task 1 (interaction, citations, errors, responsive/accessibility, and memory lifetime) or Task 2 (route and asset delivery); Task 3 covers user setup.
- Dynamic text and citation links have explicit injection and URL-scheme constraints.
- All browser request and history property names match the existing `ChatRequest` model.
- No dependency, new backend service, WordPress edit, persistent storage, automated test, or runtime verification is added to scope.


