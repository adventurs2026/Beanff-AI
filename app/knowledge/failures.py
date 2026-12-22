"""Actionable failure summaries without provider bodies, URLs or source text."""
from datetime import timezone
from email.utils import parsedate_to_datetime
import math

import httpx
from meilisearch.errors import MeilisearchApiError, MeilisearchCommunicationError, MeilisearchTimeoutError
from pydantic import ValidationError
from requests.exceptions import ConnectionError as RequestsConnectionError, InvalidSchema, Timeout as RequestsTimeout


def validation_summary(exc):
    fields = {'content', 'topics', 'classification_confident', 'knowledge_confident', 'reason'}
    issues = []
    for error in exc.errors(include_input=False, include_context=False, include_url=False)[:5]:
        field = error['loc'][0] if error['loc'] and error['loc'][0] in fields else 'response'
        issues.append(f"{field}: {error['type']}")
    return '; '.join(dict.fromkeys(issues))


def failure_message(exc):
    if isinstance(exc, httpx.HTTPStatusError):
        status = exc.response.status_code
        guidance = {
            400: 'Request rejected. Check the selected model and its supported parameters.',
            401: 'API key rejected. Check the configured provider key and retry after updating it.',
            402: 'Insufficient credits or key spending limit. Check the provider account balance and limits.',
            403: 'Access denied. Check model access and account or provider restrictions.',
            404: 'Model or provider endpoint unavailable. Refresh the model list and select an available model.',
            408: 'Provider request timed out. Retry later.',
            422: 'Request validation failed. Check model compatibility.',
            429: 'Rate limit reached. Wait for the scheduled retry or check account/model limits.',
        }.get(status, 'Provider unavailable. Retry later.' if status >= 500 else 'Upstream request failed. Check provider availability.')
        provider = 'OpenRouter' if exc.request.url.host == 'openrouter.ai' else 'Upstream'
        return f'{provider} HTTP {status}: {guidance}'
    if isinstance(exc, ValidationError):
        return f'Response validation failed ({validation_summary(exc)}). Review the source or select a compatible model.'
    if isinstance(exc, httpx.TimeoutException):
        return 'Provider request timed out. Completed chunks are retained; retry later.'
    if isinstance(exc, httpx.RequestError):
        return 'Provider connection failed. Check outbound network access and retry.'
    # These are local validation/conflict messages, never HTTP exception strings.
    if isinstance(exc, ValueError):
        return str(exc)[:400]
    return f'{type(exc).__name__}: processing failed; check worker logs and retry.'


def is_transient(exc):
    if isinstance(exc, (httpx.HTTPStatusError, MeilisearchApiError)):
        status = exc.response.status_code if isinstance(exc, httpx.HTTPStatusError) else exc.status_code
        return status in {408, 429} or 500 <= status < 600
    if isinstance(exc, MeilisearchCommunicationError):
        return not isinstance(exc.__cause__, InvalidSchema)
    return isinstance(exc, (httpx.RequestError, TimeoutError, ConnectionError,
                            RequestsConnectionError, RequestsTimeout, MeilisearchTimeoutError))


def retry_after_deadline(exc, now):
    """Keep an explicit provider deadline distinct from our own retry backoff."""
    if not isinstance(exc, httpx.HTTPStatusError) or not is_transient(exc):
        return None
    value = exc.response.headers.get('Retry-After', '')
    try:
        seconds = float(value)
    except ValueError:
        try:
            when = parsedate_to_datetime(value)
            seconds = when.replace(tzinfo=when.tzinfo or timezone.utc).timestamp() - now
        except (ValueError, TypeError, OverflowError):
            return None
    return now + max(0, min(86400, seconds)) if math.isfinite(seconds) else None


def retry_delay(exc, now, fallback):
    deadline = retry_after_deadline(exc, now)
    return max(fallback, deadline - now) if deadline is not None else fallback
