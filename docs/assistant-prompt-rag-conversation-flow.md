# BeanFF assistant prompt, RAG, and conversation flow

This report maps the prompt the backend currently uses, how it retrieves coffee evidence with RAG, and how it moves each conversation turn through the assistant workflow.

## Overview

The backend prepares each turn in a LangGraph workflow. It extracts intent and coffee details, loads saved preferences for authenticated users, optionally searches the BeanFF site for a named product or guide, and either asks a focused follow-up or retrieves evidence from Meilisearch.

Retrieval uses keyword search by default. When an embedding provider and model are configured, Meilisearch runs hybrid search using its named embedder. The backend submits source documents and queries. Meilisearch generates vectors and ranks results.

The workflow ends before normal answer generation and commerce action validation. The client supplies conversation history and current page or cart state. The backend returns an answer or validated action proposals for the client to execute.

## Prompt library and routing

The LangGraph workflow remains the top-level router. It resolves intent and progress, then decides whether to ask a direct follow-up or retrieve evidence. It does not make another model call to choose a prompt.

`app/services/prompt_library/` owns prompt selection and the instruction modules. `select_prompts()` receives a typed route and returns ordered system instructions. The answer route includes the resolved intent, page mode, page or product context, commerce state, and saved preferences. It combines the shared answer rules with only the applicable recipe, product, blend, page, commerce, and memory instructions.

| Route | Prompt selected | When it runs |
|---|---|---|
| `ExtractRoute` | Structured slot and intent extraction | The workflow classifies a new turn or follow-up. |
| `AnswerRoute` | Shared rules plus applicable answer sub-prompts | Retrieval found context and no deterministic answer branch handled the turn. |
| `RatioActionRoute` | Blend ratio execution instructions | `required_ratio_tool()` authorized a live blend change. |
| `RepairRoute` | Tool repair instructions with validation errors | The first proposed action failed validation. |

Missing-slot follow-ups and deterministic product answers still bypass answer generation. The library does not authorize actions or build user, history, commerce, or evidence messages. Those remain in the workflow and `assistant.py`. `PreparedAnswer.messages` still feeds both normal and streaming responses.

## How a conversation turn flows

~~~mermaid
flowchart TD
    A[Authenticated request and client history] --> B[Validate model and check direct-answer branches]
    B -->|Direct response| Z[Prepared response]
    B -->|Continue| C[Load saved profile]
    C --> D[Extract intent and slots]
    D --> E[Research named website product or guide]
    E --> F[Merge slots and preferences]
    F --> G[Save explicit durable preferences]
    G --> H{Need clarification?}
    H -->|Yes| I[Ask one focused follow-up]
    H -->|No| J[Retrieve evidence]
    I --> Z
    J --> Z
    Z --> K{Fixed answer?}
    K -->|Yes| L[Return response]
    K -->|No, normal chat| M[Generate grounded answer]
    K -->|No, commerce| N[Generate and validate action proposal]
    N --> O[Client executes proposal]
~~~

The graph has eight nodes: load profile, extract, research site, merge, save preferences, route, follow-up, and retrieve. The route chooses a terminal follow-up or retrieval branch. The graph itself does not generate the ordinary answer or execute a commerce action.

The backend persists graph state only when a verified user identity and conversation ID are both present. It stores structured state such as intent and brewing slots. The client must keep sending transcript history because the checkpoint does not store messages or answers.

When required slots or site clarification are missing, the workflow returns a fixed follow-up. Otherwise it retrieves evidence and builds the answer prompt. Some product facts and guide limitations can return direct answers without RAG.

## Embeddings and retrieval

The corpus enters through curated imports and a managed knowledge worker. The worker extracts document units, cleans and classifies text, requires review when classification is uncertain, and indexes approved content as eligible evidence. Managed text is divided into 6,000-character chunks. Meilisearch stores the documents and handles embeddings.

Each query combines the current question, rewritten query, resolved brewing details, relevant preferences, and recent turns. It may also include selected page text or current BYO bean names. Search filters for eligible recipes, principles, flavor terms, and handbook sections. When a workflow topic exists, it also filters by topic and method family.

The code defaults to keyword-only search because no embedding provider or model is set by default. If both are configured, retrieval requests hybrid search using the selected embedder and semantic ratio. The default semantic ratio is 0.5. The candidate pool is up to four times the evidence count, with a minimum of 20 and maximum of 100. The default final evidence count is six.

The assistant checks managed-source hits against current source revisions and approval state after search. Since it fetches a bounded candidate pool before this check, stale hits can leave fewer than six usable evidence records. Website product and guide results are a separate source of context and may be added alongside indexed evidence.

The prompt presents each evidence item with its document ID, title, type, confidence, contested flag, topic, source URL, and content. Citation normalization only accepts IDs from the evidence supplied to that request. It does not verify that a cited document supports the model's claim.

## Gotchas

- Topic and method metadata may filter out useful documents. Managed records populate topic metadata but not method-family metadata. Legacy catalog records can contain method-family metadata while leaving topic metadata empty. A topic-scoped query adds both filters. This is a structural risk in the current data shape; a live search was not run to measure deployed impact.
- The base prompt is only one part of the runtime prompt. The selected page, commerce state, saved preferences, history, resolved slots, and retrieved evidence change the final messages.
- A fixed follow-up can still require a model call because structured slot extraction happens before the workflow decides which clarification to ask.
- Source defaults do not establish live deployment settings. The active embedding mode and model were not inspected.

## Review scope

This report describes the checked-in backend behavior. No tests, model calls, provider requests, or data mutations were performed.
