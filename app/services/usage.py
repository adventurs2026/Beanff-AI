"""Request-scoped provider usage; missing values are never estimated as zero."""
from contextlib import contextmanager
from contextvars import ContextVar
from uuid import uuid4

from app.schemas import ModelUsage

_collector = ContextVar('model_usage', default=None)


def field(value, key):
    return value.get(key) if isinstance(value, dict) else getattr(value, key, None)


def count(value):
    return value if type(value) is int and 0 <= value <= 2**53 - 1 else None


class UsageCollector:
    def __init__(self, on_update=None):
        self.records = []
        self.on_update = on_update

    def publish(self, record):
        if self.on_update:
            self.on_update(record.model_copy())

    def begin(self, model):
        record = ModelUsage(call_id=str(uuid4()), model=model)
        self.records.append(record)
        self.publish(record)
        return record


@contextmanager
def usage_scope(collector):
    token = _collector.set(collector)
    try:
        yield collector
    finally:
        _collector.reset(token)


class UsageCall:
    def __init__(self, model):
        self.collector = _collector.get()
        self.record = self.collector.begin(model) if self.collector else None

    def report(self, raw):
        if self.record is None or raw is None:
            return
        prompt = count(field(raw, 'prompt_tokens'))
        response = count(field(raw, 'completion_tokens'))
        details = field(raw, 'prompt_tokens_details')
        cached = count(field(details, 'cached_tokens'))
        if cached is None:
            cached = count(field(raw, 'prompt_cache_hit_tokens'))
        if cached is None:
            cached = count(field(raw, 'cache_read_input_tokens'))
        written = count(field(details, 'cache_write_tokens'))
        if written is None:
            written = count(field(details, 'cache_creation_tokens'))
        if written is None:
            written = count(field(raw, 'cache_creation_input_tokens'))
        # LiteLLM normalizes prompt_tokens to the total input, including cache.
        if prompt is not None and (cached or 0) + (written or 0) > prompt:
            cached = written = None
        uncached = prompt - cached if prompt is not None and cached is not None else None
        self.record.prompt_tokens = prompt
        self.record.response_tokens = response
        self.record.cached_prompt_tokens = cached
        self.record.uncached_prompt_tokens = uncached
        self.record.cache_write_tokens = written
        self.record.status = 'reported' if prompt is not None or response is not None else 'unavailable'
        self.collector.publish(self.record)

    def finish(self):
        if self.record is not None and self.record.status == 'pending':
            self.record.status = 'unavailable'
            self.collector.publish(self.record)
