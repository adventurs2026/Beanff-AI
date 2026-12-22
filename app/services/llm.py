import asyncio
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from time import perf_counter
from typing import Any

from litellm import acompletion

from app.errors import LLMProviderError
from app.settings import Settings
from app.services.model_selection import OPENROUTER_API_BASE, validate_model
from app.services.usage import UsageCall

logger = logging.getLogger(__name__)


def _log_extra(request_id: str | None) -> dict[str, str]:
    return {"request_id": request_id or "-"}


def _upstream_status(exc: Exception) -> int | str:
    status = getattr(exc, 'status_code', None)
    if status is None:
        status = getattr(getattr(exc, 'response', None), 'status_code', None)
    return status if type(status) is int and 400 <= status <= 599 else 'unknown'


def _field(value: Any, key: str) -> Any:
    return value.get(key) if isinstance(value, dict) else getattr(value, key, None)


def _tool_response_diagnostics(response: Any) -> tuple[str, int | str, int | str]:
    choices = _field(response, 'choices')
    finish_reason = _field(choices[0], 'finish_reason') if isinstance(choices, list) and choices else None
    if finish_reason not in {'stop', 'length', 'tool_calls', 'content_filter'}:
        finish_reason = 'unknown'
    usage = _field(response, 'usage')
    completion_tokens = _field(usage, 'completion_tokens')
    reasoning_tokens = _field(_field(usage, 'completion_tokens_details'), 'reasoning_tokens')
    counts = tuple(value if type(value) is int and value >= 0 else 'unknown' for value in (completion_tokens, reasoning_tokens))
    return finish_reason, counts[0], counts[1]


async def _completion_kwargs(messages, settings: Settings, model: str, *, require_tools: bool = False) -> dict[str, Any]:
    metadata = await validate_model(model, settings, require_tools=require_tools)
    kwargs = {
        "model": f"openrouter/{model}",
        "messages": messages,
        "timeout": settings.chat_timeout_seconds,
        "api_base": OPENROUTER_API_BASE,
        "api_key": settings.openrouter_api_key,
        "num_retries": 0,
        "drop_params": False,
        "extra_body": {"provider": {"allow_fallbacks": False, "require_parameters": True}},
    }
    if "temperature" in (metadata.get("supported_parameters") or []):
        kwargs["temperature"] = settings.chat_temperature
    reasoning = metadata.get("reasoning")
    if require_tools and isinstance(reasoning, dict) and reasoning.get("supports_max_tokens") is True:
        # Thinking counts against the 4,096-token tool response budget. Leave
        # enough room for an actual answer or native tool call.
        kwargs["extra_body"]["reasoning"] = {"max_tokens": 512}
    return kwargs


def _provider_error(exc: Exception) -> LLMProviderError:
    label = (type(exc).__name__ + " " + str(exc)).casefold()
    if _upstream_status(exc) == 402:
        return LLMProviderError("model_budget_exhausted", "Chat service has reached a credit or spending limit. Please contact customer service.", 503)
    if getattr(exc, "status_code", None) == 429 or "ratelimiterror" in type(exc).__name__.casefold():
        return LLMProviderError("model_rate_limited", "The selected chat model is temporarily rate limited. Please try again later or contact customer service for help.", 429)
    if "timeout" in label:
        return LLMProviderError("model_timeout", "The selected chat model timed out. Please contact customer service.", 504)
    if "auth" in label or "api_key" in label or "unauthorized" in label:
        return LLMProviderError("model_auth_failed", "Chat service authentication failed. Please contact customer service.", 502)
    return LLMProviderError("model_unavailable", "The selected chat model is unavailable. Please contact customer service.", 503)


def _response_message(response):
    choices = getattr(response, "choices", None)
    if isinstance(choices, list) and choices:
        message = getattr(choices[0], "message", None)
        if message is not None:
            return message
    raise LLMProviderError("invalid_model_response", "The selected chat model returned an invalid response. Please contact customer service.", 502)


async def complete(messages: list[dict[str, str]], settings: Settings, request_id: str | None = None, *, model: str) -> str:
    kwargs = await _completion_kwargs(messages, settings, model)
    started = perf_counter()
    logger.info("model_request_started mode=complete model=%s", model, extra=_log_extra(request_id))
    usage = UsageCall(model)
    try:
        response = await acompletion(**kwargs)
        usage.report(getattr(response, 'usage', None))
    except Exception as exc:
        logger.warning(
            "model_request_failed mode=complete error_type=%s upstream_status=%s elapsed_ms=%.1f",
            type(exc).__name__, _upstream_status(exc), (perf_counter() - started) * 1000,
            extra=_log_extra(request_id),
        )
        raise _provider_error(exc) from exc
    finally:
        usage.finish()
    content = getattr(_response_message(response), "content", None)
    answer = ""
    if isinstance(content, str):
        answer = content.strip()
    elif isinstance(content, list):
        answer = "\n".join(part["text"] for part in content if isinstance(part, dict) and isinstance(part.get("text"), str)).strip()
    if answer:
        logger.info("model_request_completed mode=complete answer_chars=%d elapsed_ms=%.1f", len(answer), (perf_counter() - started) * 1000, extra=_log_extra(request_id))
        return answer
    logger.warning("model_request_invalid_response mode=complete elapsed_ms=%.1f", (perf_counter() - started) * 1000, extra=_log_extra(request_id))
    raise LLMProviderError("invalid_model_response", "The selected chat model returned no text. Please contact customer service.", 502)


async def stream_complete(messages: list[dict[str, str]], settings: Settings, request_id: str | None = None, *, model: str) -> AsyncIterator[str]:
    kwargs = await _completion_kwargs(messages, settings, model)
    kwargs.update({
        "stream": True,
        "stream_options": {"include_usage": True},
    })
    started = perf_counter()
    received_text = False
    received_non_whitespace = False
    chunk_count = 0
    answer_chars = 0
    logger.info("model_request_started mode=stream model=%s", model, extra=_log_extra(request_id))
    usage = UsageCall(model)
    try:
        async with asyncio.timeout(settings.chat_timeout_seconds):
            response = await acompletion(**kwargs)
            async for chunk in response:
                usage.report(chunk.get('usage') if isinstance(chunk, dict) else getattr(chunk, 'usage', None))
                choices = chunk.get("choices", []) if isinstance(chunk, dict) else getattr(chunk, "choices", [])
                if not choices:
                    continue
                choice = choices[0]
                delta = choice.get("delta") if isinstance(choice, dict) else getattr(choice, "delta", None)
                content = delta.get("content") if isinstance(delta, dict) else getattr(delta, "content", None)
                if isinstance(content, str) and content:
                    if not received_text:
                        logger.info("model_first_output elapsed_ms=%.1f", (perf_counter() - started) * 1000, extra=_log_extra(request_id))
                    received_text = True
                    received_non_whitespace = received_non_whitespace or bool(content.strip())
                    chunk_count += 1
                    answer_chars += len(content)
                    yield content
    except Exception as exc:
        logger.warning(
            "model_request_failed mode=stream error_type=%s upstream_status=%s output_started=%s chunks=%d answer_chars=%d elapsed_ms=%.1f",
            type(exc).__name__, _upstream_status(exc), received_text, chunk_count, answer_chars,
            (perf_counter() - started) * 1000,
            extra=_log_extra(request_id),
        )
        raise _provider_error(exc) from exc
    finally:
        usage.finish()
    if not received_non_whitespace:
        logger.warning("model_request_empty mode=stream elapsed_ms=%.1f", (perf_counter() - started) * 1000, extra=_log_extra(request_id))
        raise LLMProviderError("invalid_model_response", "The selected chat model returned no text. Please contact customer service.", 502)
    logger.info(
        "model_request_completed mode=stream chunks=%d answer_chars=%d elapsed_ms=%.1f",
        chunk_count, answer_chars, (perf_counter() - started) * 1000,
        extra=_log_extra(request_id),
    )


async def complete_with_tools(
    messages,
    settings: Settings,
    tools,
    request_id: str | None = None,
    tool_choice='auto',
    *,
    model: str,
    on_text: Callable[[str], Awaitable[None]] | None = None,
):
    """One native completion; tool calls remain unexecuted pending proposals."""
    kwargs = await _completion_kwargs(messages, settings, model, require_tools=True)
    kwargs.update(tools=tools, tool_choice=tool_choice, max_tokens=4096)
    if on_text is not None:
        return await _stream_tool_completion(kwargs, model, request_id, on_text)
    usage = UsageCall(model)
    started = perf_counter()
    response = None
    logger.info('model_request_started mode=tools model=%s', model, extra=_log_extra(request_id))
    try:
        response = await acompletion(**kwargs)
        usage.report(getattr(response, 'usage', None))
        message = _response_message(response)
        content = getattr(message, 'content', None)
        calls = getattr(message, 'tool_calls', None) or []
        if content is not None and not isinstance(content, str):
            raise LLMProviderError('invalid_model_response', 'The selected chat model returned invalid text. Please contact customer service.', 502)
        if not (content or '').strip() and not calls:
            raise LLMProviderError('invalid_model_response', 'The selected chat model returned no text. Please contact customer service.', 502)
        logger.info('model_request_completed mode=tools answer_chars=%d tool_calls=%d elapsed_ms=%.1f',
                    len(content or ''), len(calls), (perf_counter() - started) * 1000, extra=_log_extra(request_id))
        return (content or '').strip()[:12000], calls
    except LLMProviderError:
        finish_reason, completion_tokens, reasoning_tokens = _tool_response_diagnostics(response)
        logger.warning('model_request_invalid_response mode=tools finish_reason=%s completion_tokens=%s reasoning_tokens=%s elapsed_ms=%.1f',
                       finish_reason, completion_tokens, reasoning_tokens, (perf_counter() - started) * 1000,
                       extra=_log_extra(request_id))
        raise
    except Exception as exc:
        logger.warning('model_request_failed mode=tools error_type=%s upstream_status=%s',
                       type(exc).__name__, _upstream_status(exc), extra=_log_extra(request_id))
        raise _provider_error(exc) from exc
    finally:
        usage.finish()


async def _stream_tool_completion(
    kwargs,
    model: str,
    request_id: str | None,
    on_text: Callable[[str], Awaitable[None]],
):
    """Stream prose while keeping fragmented tool calls private until complete."""
    kwargs.update(stream=True, stream_options={"include_usage": True})
    usage = UsageCall(model)
    started = perf_counter()
    answer_parts = []
    tool_calls = {}
    chunk_count = 0
    answer_chars = 0
    received_non_whitespace = False
    logger.info('model_request_started mode=tools_stream model=%s', model, extra=_log_extra(request_id))
    try:
        stream = await acompletion(**kwargs)
        async for chunk in stream:
            usage.report(_field(chunk, 'usage'))
            choices = _field(chunk, 'choices') or []
            if not choices:
                continue
            delta = _field(choices[0], 'delta')
            content = _field(delta, 'content')
            if content is not None:
                if not isinstance(content, str):
                    raise LLMProviderError('invalid_model_response', 'The selected chat model returned invalid text. Please contact customer service.', 502)
                if content:
                    answer_chars += len(content)
                    if answer_chars > 12000:
                        raise LLMProviderError('invalid_model_response', 'The selected chat model returned too much text. Please contact customer service.', 502)
                    answer_parts.append(content)
                    received_non_whitespace = received_non_whitespace or bool(content.strip())
                    chunk_count += 1
                    await on_text(content)

            for call in _field(delta, 'tool_calls') or []:
                index = _field(call, 'index')
                if type(index) is not int or index < 0:
                    raise LLMProviderError('invalid_model_response', 'The selected chat model returned invalid actions. Please contact customer service.', 502)
                pending = tool_calls.setdefault(index, {
                    'id': '', 'type': 'function', 'function': {'name': '', 'arguments': ''},
                })
                identifier = _field(call, 'id')
                if isinstance(identifier, str):
                    pending['id'] += identifier
                function = _field(call, 'function')
                name = _field(function, 'name')
                arguments = _field(function, 'arguments')
                if isinstance(name, str):
                    pending['function']['name'] += name
                if isinstance(arguments, str):
                    pending['function']['arguments'] += arguments

        calls = [tool_calls[index] for index in sorted(tool_calls)]
        answer = ''.join(answer_parts).strip()
        if not answer and not calls:
            raise LLMProviderError('invalid_model_response', 'The selected chat model returned no text. Please contact customer service.', 502)
        logger.info('model_request_completed mode=tools_stream answer_chars=%d tool_calls=%d chunks=%d elapsed_ms=%.1f',
                    len(answer), len(calls), chunk_count, (perf_counter() - started) * 1000, extra=_log_extra(request_id))
        return answer, calls
    except LLMProviderError:
        logger.warning('model_request_invalid_response mode=tools_stream output_started=%s chunks=%d answer_chars=%d elapsed_ms=%.1f',
                       received_non_whitespace, chunk_count, answer_chars, (perf_counter() - started) * 1000,
                       extra=_log_extra(request_id))
        raise
    except Exception as exc:
        logger.warning('model_request_failed mode=tools_stream error_type=%s upstream_status=%s output_started=%s chunks=%d answer_chars=%d elapsed_ms=%.1f',
                       type(exc).__name__, _upstream_status(exc), received_non_whitespace, chunk_count,
                       answer_chars, (perf_counter() - started) * 1000, extra=_log_extra(request_id))
        raise _provider_error(exc) from exc
    finally:
        usage.finish()
