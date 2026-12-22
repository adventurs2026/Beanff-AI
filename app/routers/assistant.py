import json
import asyncio
from contextlib import suppress
import logging
from time import perf_counter
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any

from fastapi import APIRouter, Depends, Header, Request
from fastapi.responses import StreamingResponse

from app.errors import MODEL_INVALID_MESSAGE, api_error
from app.schemas import ChatRequest, ChatResponse
from app.services.agent_token import verify_agent_token_with_reason
from app.services.assistant import (
    CITATION_MARKER,
    PreparedAnswer,
    answer_commerce_prepared,
    answer_brewing_question,
    normalize_brewing_answer,
    prepare_brewing_answer,
)
from app.services.llm import LLMProviderError, stream_complete
from app.services.assistant_memory import verified_actor_id
from app.settings import Settings, get_settings
from app.admin_access import require_admin
from app.services.usage import UsageCollector, usage_scope

router = APIRouter(tags=["assistant"])
logger = logging.getLogger(__name__)


def _request_log_context(request: Request) -> dict[str, str]:
    return {"request_id": request.state.request_id}


def _log_chat_received(request: Request, chat_request: ChatRequest, endpoint: str) -> None:
    logger.info(
        "chat_received endpoint=%s question_chars=%d history_messages=%d has_brew_context=%s has_page_context=%s has_commerce_context=%s has_byo=%s",
        endpoint,
        len(chat_request.question),
        len(chat_request.history),
        chat_request.brew_context is not None,
        chat_request.page_context is not None,
        chat_request.commerce_context is not None,
        chat_request.commerce_context is not None and chat_request.commerce_context.byo is not None,
        extra=_request_log_context(request),
    )


@router.post("/assistant/chat", response_model=ChatResponse, dependencies=[Depends(require_admin)])
async def chat(request: ChatRequest, http_request: Request):
    _log_chat_received(http_request, request, "json")
    try:
        usage = UsageCollector()
        with usage_scope(usage):
            answer = await answer_brewing_question(request, request_id=http_request.state.request_id)
        answer.usage = usage.records
        logger.info("chat_completed endpoint=json answer_chars=%d citations=%d", len(answer.answer), len(answer.citations), extra=_request_log_context(http_request))
        return answer
    except LLMProviderError as exc:
        logger.warning("chat_failed endpoint=json error_code=%s status=%d", exc.code, exc.status_code, extra=_request_log_context(http_request))
        return api_error(exc.code, exc.message, exc.status_code)


def _sse_event(event: str, payload: dict[str, Any]) -> str:
    return f"event: {event}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"


async def _stream_events(prepared: PreparedAnswer, settings: Settings, request_id: str) -> AsyncIterator[str]:
    # Usage callbacks arrive independently of text (including tool repair calls).
    # Forward them immediately; do not wait for the final answer to update stats.
    queue = asyncio.Queue()
    collector = UsageCollector(lambda record: queue.put_nowait(_sse_event('usage', {'usage': record.model_dump()})))

    async def produce():
        try:
            with usage_scope(collector):
                async def publish_delta(text: str) -> None:
                    await queue.put(_sse_event('delta', {'text': text}))

                async for event in _answer_events(
                    prepared, settings, request_id, collector, publish_delta=publish_delta,
                ):
                    await queue.put(event)
        finally:
            await queue.put(None)

    task = asyncio.create_task(produce())
    try:
        while (event := await queue.get()) is not None:
            yield event
        await task
    finally:
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task


async def _answer_events(
    prepared: PreparedAnswer,
    settings: Settings,
    request_id: str,
    collector: UsageCollector,
    *,
    publish_delta: Callable[[str], Awaitable[None]] | None = None,
) -> AsyncIterator[str]:
    started = perf_counter()
    try:
        if prepared.no_evidence is not None:
            yield _sse_event("delta", {"text": prepared.no_evidence.answer})
            yield _sse_event("complete", prepared.no_evidence.model_dump(mode="json"))
            logger.info("stream_completed outcome=no_evidence elapsed_ms=%.1f", (perf_counter() - started) * 1000, extra={"request_id": request_id})
            return
        assert prepared.messages is not None
        if prepared.commerce_context is not None:
            streamed_text = False
            pending = ''

            async def publish_safe_text(text: str) -> None:
                nonlocal pending, streamed_text
                pending += text
                last_open = pending.rfind('[')
                if last_open >= 0 and pending.find(']', last_open) < 0:
                    safe, pending = pending[:last_open], pending[last_open:]
                else:
                    safe, pending = pending, ''
                safe = CITATION_MARKER.sub('', safe)
                if safe and publish_delta is not None:
                    streamed_text = True
                    await publish_delta(safe)

            response = await answer_commerce_prepared(
                prepared, settings, request_id, on_text=publish_safe_text,
            )
            if pending and publish_delta is not None:
                last_open = pending.rfind('[')
                if last_open >= 0 and pending.find(']', last_open) < 0:
                    pending = pending[:last_open]
                safe = CITATION_MARKER.sub('', pending)
                if safe:
                    streamed_text = True
                    await publish_delta(safe)
            response.usage = collector.records
            if not streamed_text:
                yield _sse_event("delta", {"text": response.answer})
            yield _sse_event("complete", response.model_dump(mode="json"))
            return
        chunks: list[str] = []
        pending = ""
        async for text in stream_complete(prepared.messages, settings, request_id=request_id, model=prepared.model):
            chunks.append(text)
            pending += text
            last_open = pending.rfind("[")
            if last_open >= 0 and pending.find("]", last_open) < 0:
                safe, pending = pending[:last_open], pending[last_open:]
            else:
                safe, pending = pending, ""
            safe = CITATION_MARKER.sub("", safe)
            if safe:
                yield _sse_event("delta", {"text": safe})
        response = normalize_brewing_answer("".join(chunks), prepared.evidence_by_id)
        if pending:
            safe = CITATION_MARKER.sub("", pending)
            if safe:
                yield _sse_event("delta", {"text": safe})
        response.usage = collector.records
        yield _sse_event("complete", response.model_dump(mode="json"))
        logger.info("stream_completed outcome=success answer_chars=%d elapsed_ms=%.1f", len(response.answer), (perf_counter() - started) * 1000, extra={"request_id": request_id})
    except LLMProviderError as exc:
        logger.warning("stream_failed error_code=%s status=%d elapsed_ms=%.1f", exc.code, exc.status_code, (perf_counter() - started) * 1000, extra={"request_id": request_id})
        yield _sse_event("error", {"code": exc.code, "message": exc.message})
    except Exception as exc:
        logger.error("stream_failed error_type=%s elapsed_ms=%.1f", type(exc).__name__, (perf_counter() - started) * 1000, extra={"request_id": request_id})
        yield _sse_event("error", {
            "code": "internal_error",
            "message": "An unexpected server error occurred.",
        })


def _streaming_response(prepared: PreparedAnswer, settings: Settings, request_id: str) -> StreamingResponse:
    return StreamingResponse(
        _stream_events(prepared, settings, request_id),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.post("/assistant/chat/stream")
async def chat_stream(request: ChatRequest, http_request: Request, authorization: str | None = Header(default=None)):
    _log_chat_received(http_request, request, "agent_stream")
    settings = get_settings()
    if not settings.agent_shared_secret:
        logger.warning("chat_rejected endpoint=agent_stream reason=not_configured", extra=_request_log_context(http_request))
        return api_error("agent_not_configured", "The streaming assistant is not configured.", 503)
    scheme, _, token = (authorization or "").partition(" ")
    claims = None
    if scheme.casefold() != "bearer":
        reject_reason = "authorization_header_missing_or_invalid_scheme"
    else:
        claims, reject_reason = verify_agent_token_with_reason(
            token.strip(), settings, expected_audience="beanff-agent-chat"
        )
    if reject_reason is not None:
        logger.warning("chat_rejected endpoint=agent_stream reason=%s", reject_reason, extra=_request_log_context(http_request))
        return api_error("unauthorized", "A valid assistant token is required.", 401)

    if claims is None or claims.get("model") != request.model:
        logger.warning("chat_rejected endpoint=agent_stream reason=model_claim_mismatch", extra=_request_log_context(http_request))
        return api_error("model_invalid", MODEL_INVALID_MESSAGE, 422)

    try:
        actor_id = verified_actor_id(claims)
    except ValueError:
        logger.warning("chat_rejected endpoint=agent_stream reason=invalid_subject", extra=_request_log_context(http_request))
        return api_error("unauthorized", "A valid assistant token is required.", 401)

    try:
        prepared = await prepare_brewing_answer(
            request,
            request_id=http_request.state.request_id,
            settings=settings,
            actor_id=actor_id,
        )
    except LLMProviderError as exc:
        logger.warning("chat_failed endpoint=agent_stream error_code=%s status=%d", exc.code, exc.status_code, extra=_request_log_context(http_request))
        return api_error(exc.code, exc.message, exc.status_code)

    logger.info("stream_response_ready endpoint=agent_stream will_call_model=%s", prepared.no_evidence is None, extra=_request_log_context(http_request))
    return _streaming_response(prepared, settings, http_request.state.request_id)


@router.post("/assistant/chat/ui/stream", dependencies=[Depends(require_admin)])
async def chat_ui_stream(request: ChatRequest, http_request: Request):
    _log_chat_received(http_request, request, "ui_stream")
    settings = get_settings()
    try:
        prepared = await prepare_brewing_answer(request, request_id=http_request.state.request_id, settings=settings)
    except LLMProviderError as exc:
        logger.warning("chat_failed endpoint=ui_stream error_code=%s status=%d", exc.code, exc.status_code, extra=_request_log_context(http_request))
        return api_error(exc.code, exc.message, exc.status_code)

    logger.info("stream_response_ready endpoint=ui_stream will_call_model=%s", prepared.no_evidence is None, extra=_request_log_context(http_request))
    return _streaming_response(prepared, settings, http_request.state.request_id)
