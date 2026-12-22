import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import httpx

from app.knowledge import acquisition


class AcquisitionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.url = 'https://www.youtube.com/watch?v=dQw4w9WgXcQ'
        self.settings = SimpleNamespace(openrouter_api_key='test-key')

    def test_normalizes_only_real_youtube_hosts_and_valid_video_ids(self):
        for url in ('https://youtu.be/dQw4w9WgXcQ?t=1', 'https://m.youtube.com/shorts/dQw4w9WgXcQ', self.url):
            self.assertEqual(acquisition.normalize_youtube_url(url), ('dQw4w9WgXcQ', self.url))
        for url in ('https://youtube.com.evil.test/watch?v=dQw4w9WgXcQ', 'file:///test', 'https://youtube.com/watch?v=bad', 'https://evil@youtube.com/watch?v=dQw4w9WgXcQ', 'https://youtube.com:444/watch?v=dQw4w9WgXcQ', 'https://youtu.be/dQw4w9WgXcQ/extra'):
            with self.assertRaises(ValueError, msg=url):
                acquisition.normalize_youtube_url(url)

    def test_transcript_keeps_times_and_completed_acquisition_survives_restart(self):
        segments = [{'text': 'Use 18 grams.', 'start': 1.25, 'duration': 3.0}]
        with patch.object(acquisition, '_fetch_transcript', return_value=segments), patch.object(acquisition, '_fetch_subtitles', side_effect=AssertionError('Unexpected subtitle call')):
            result = acquisition.acquire_youtube(self.url, self.root, {}, self.settings)
        self.assertEqual(result[0]['content'], 'Use 18 grams.')
        self.assertEqual(result[0]['start'], 1.25)
        with patch.object(acquisition, '_fetch_transcript', side_effect=AssertionError('Repeated extraction')):
            self.assertEqual(acquisition.acquire_youtube(self.url, self.root, {}, self.settings), result)
        raw = json.loads((self.root / 'transcript.json').read_text())
        self.assertEqual(raw, segments)

    def test_subtitles_work_without_video_model_and_keep_cues(self):
        with patch.object(acquisition, '_fetch_transcript', side_effect=RuntimeError('Blocked')), patch.object(acquisition, '_fetch_subtitles', return_value=[{'text': 'Grind finely.', 'start': 2.0, 'duration': 4.0}]):
            result = acquisition.acquire_youtube(self.url, self.root, {}, self.settings)
        self.assertEqual(result[0]['content'], 'Grind finely.')
        state = json.loads((self.root / 'acquisition.json').read_text())
        self.assertEqual(state['stages']['transcript']['status'], 'error')
        self.assertEqual(state['stages']['subtitles']['status'], 'complete')

    def test_video_fallback_sends_video_content_and_checks_modalities(self):
        requests = []
        def respond(request):
            requests.append(request)
            if request.method == 'GET':
                return httpx.Response(200, json={'data': [{'id': 'vendor/video', 'architecture': {'input_modalities': ['text', 'video']}}]})
            return httpx.Response(200, json={'choices': [{'message': {'content': '{"status":"ok","content":"Bloom for 30 seconds."}'}}]})
        client = httpx.Client(transport=httpx.MockTransport(respond))
        with patch.object(acquisition, '_fetch_transcript', return_value=[]), patch.object(acquisition, '_fetch_subtitles', return_value=[]), patch.object(acquisition.httpx, 'Client', return_value=client):
            result = acquisition.acquire_youtube(self.url, self.root, {'video_model': 'vendor/video'}, self.settings)
        self.assertEqual(result[0]['content'], 'Bloom for 30 seconds.')
        payload = json.loads(requests[-1].content)
        self.assertEqual(payload['model'], 'vendor/video')
        self.assertIn({'type': 'video_url', 'video_url': {'url': self.url}}, payload['messages'][0]['content'])

    def test_missing_model_is_recoverable_without_repeating_empty_stages(self):
        with patch.object(acquisition, '_fetch_transcript', return_value=[]), patch.object(acquisition, '_fetch_subtitles', return_value=[]):
            with self.assertRaisesRegex(ValueError, 'video_model'):
                acquisition.acquire_youtube(self.url, self.root, {}, self.settings)
        def respond(request):
            if request.method == 'GET':
                return httpx.Response(200, json={'data': [{'id': 'vendor/video', 'architecture': {'input_modalities': ['video']}}]})
            return httpx.Response(200, json={'choices': [{'message': {'content': '{"status":"ok","content":"Recovered"}'} }]})
        client = httpx.Client(transport=httpx.MockTransport(respond))
        with patch.object(acquisition, '_fetch_transcript', side_effect=AssertionError('Repeated empty transcript')), patch.object(acquisition, '_fetch_subtitles', side_effect=AssertionError('Repeated empty subtitles')), patch.object(acquisition.httpx, 'Client', return_value=client):
            self.assertEqual(acquisition.acquire_youtube(self.url, self.root, {'video_model': 'vendor/video'}, self.settings)[0]['content'], 'Recovered')

    def test_text_only_model_is_rejected_before_paid_completion(self):
        def respond(request):
            self.assertEqual(request.method, 'GET')
            return httpx.Response(200, json={'data': [{'id': 'vendor/text', 'architecture': {'input_modalities': ['text']}}]})
        client = httpx.Client(transport=httpx.MockTransport(respond))
        with patch.object(acquisition, '_fetch_transcript', return_value=[]), patch.object(acquisition, '_fetch_subtitles', return_value=[]), patch.object(acquisition.httpx, 'Client', return_value=client):
            with self.assertRaisesRegex(ValueError, 'video input'):
                acquisition.acquire_youtube(self.url, self.root, {'video_model': 'vendor/text'}, self.settings)

    def test_video_access_failure_is_not_saved_as_extracted_knowledge(self):
        def respond(request):
            if request.method == 'GET':
                return httpx.Response(200, json={'data': [{'id': 'vendor/video', 'architecture': {'input_modalities': ['video']}}]})
            return httpx.Response(200, json={'choices': [{'message': {'content': '{"status":"unavailable","content":"Cannot access video"}'}}]})
        client = httpx.Client(transport=httpx.MockTransport(respond))
        with patch.object(acquisition, '_fetch_transcript', return_value=[]), patch.object(acquisition, '_fetch_subtitles', return_value=[]), patch.object(acquisition.httpx, 'Client', return_value=client):
            with self.assertRaisesRegex(ValueError, 'access'):
                acquisition.acquire_youtube(self.url, self.root, {'video_model': 'vendor/video'}, self.settings)
        self.assertFalse((self.root / 'video.json').exists())

    def test_transient_errors_are_retried_on_next_attempt(self):
        with patch.object(acquisition, '_fetch_transcript', side_effect=TimeoutError), patch.object(acquisition, '_fetch_subtitles', return_value=[]):
            with self.assertRaises(ValueError):
                acquisition.acquire_youtube(self.url, self.root, {}, self.settings)
        with patch.object(acquisition, '_fetch_transcript', return_value=[{'text': 'Recovered transcript', 'start': 0, 'duration': 1}]):
            result = acquisition.acquire_youtube(self.url, self.root, {}, self.settings)
        self.assertEqual(result[0]['content'], 'Recovered transcript')

    def test_subtitle_parser_preserves_time_and_removes_markup(self):
        path = self.root / 'subtitle.en.vtt'
        path.write_text('WEBVTT\n\n00:00:01.500 --> 00:00:04.000\n<c>Pour &amp; stir.</c>\n', encoding='utf-8')
        with patch.object(acquisition.subprocess, 'run', return_value=SimpleNamespace(returncode=0)):
            result = acquisition._fetch_subtitles(self.url, self.root, ['en'])
        self.assertEqual(result, [{'text': 'Pour & stir.', 'start': 1.5, 'duration': 2.5}])


if __name__ == '__main__':
    unittest.main()
