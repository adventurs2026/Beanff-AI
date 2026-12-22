from datetime import datetime, timezone
from email.utils import format_datetime
import unittest

import httpx
from pydantic import ValidationError

from app.knowledge.failures import failure_message, is_transient, retry_after_deadline, retry_delay
from app.knowledge.processing import ModelResult


class FailureTests(unittest.TestCase):
    def test_private_provider_authentication_guidance_does_not_name_openrouter(self):
        for status in (401, 402):
            response = httpx.Response(status, request=httpx.Request('POST', 'https://private.example/v1?key=SECRET'))
            error = httpx.HTTPStatusError('SECRET', request=response.request, response=response)
            message = failure_message(error)
            self.assertNotIn('OpenRouter', message)
            self.assertNotIn('SECRET', message)

    def test_meilisearch_network_failures_are_transient_but_bad_configuration_is_not(self):
        from meilisearch.errors import MeilisearchApiError, MeilisearchCommunicationError, MeilisearchTimeoutError
        import requests
        for error in (MeilisearchCommunicationError('offline'), MeilisearchTimeoutError('timeout'),
                      requests.ConnectionError('offline'), requests.Timeout('timeout')):
            with self.subTest(error=type(error).__name__):
                self.assertTrue(is_transient(error))
        invalid = MeilisearchCommunicationError('bad URL')
        invalid.__cause__ = requests.exceptions.InvalidSchema('bad URL')
        self.assertFalse(is_transient(invalid))
        for status, expected in ((401, False), (408, True), (429, True), (503, True)):
            response = requests.Response()
            response.status_code = status
            response._content = b'{}'
            self.assertEqual(is_transient(MeilisearchApiError('failure', response)), expected)

    def test_retry_after_deadline_is_distinct_from_fallback_backoff(self):
        for status in (408, 429, 500, 503):
            response = httpx.Response(status, headers={'Retry-After': '10'},
                                      request=httpx.Request('POST', 'https://provider.example/v1'))
            error = httpx.HTTPStatusError('failure', request=response.request, response=response)
            self.assertEqual(retry_after_deadline(error, 1000), 1010)
            self.assertEqual(retry_delay(error, 1000, 30), 30)
        response = httpx.Response(429, headers={'Retry-After': 'invalid'},
                                  request=httpx.Request('POST', 'https://provider.example/v1'))
        error = httpx.HTTPStatusError('failure', request=response.request, response=response)
        self.assertIsNone(retry_after_deadline(error, 1000))

    def test_validation_diagnostics_do_not_include_values_or_unexpected_keys(self):
        try:
            ModelResult.model_validate({'content': 'SECRET DOCUMENT', 'SECRET FIELD': 'SECRET VALUE'})
        except ValidationError as exc:
            message = failure_message(exc)
        self.assertIn('topics: missing', message)
        self.assertNotIn('SECRET', message)

    def test_retry_after_accepts_http_dates_and_ignores_invalid_values(self):
        now = 1000
        for header, expected in [(format_datetime(datetime.fromtimestamp(1600, timezone.utc), usegmt=True), 600),
                                 ('not-a-date', 30), ('NaN', 30), ('-99', 30), ('9999999', 86400)]:
            with self.subTest(header=header):
                response = httpx.Response(429, headers={'Retry-After':header}, request=httpx.Request('POST', 'https://openrouter.ai/api/v1/chat/completions'))
                error = httpx.HTTPStatusError('SECRET URL', request=response.request, response=response)
                self.assertEqual(retry_delay(error, now, 30), expected)
