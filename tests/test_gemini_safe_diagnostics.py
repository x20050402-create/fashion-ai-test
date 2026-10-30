import io
import json
import os
import unittest
from unittest.mock import patch

import httpx
from PIL import Image

from backend.ai.providers.gemini_vision import GeminiVisionProvider, GeminiVisionRequestError
from backend.ai.schemas import GenerationImageInput


class SafeDiagnosticsTests(unittest.IsolatedAsyncioTestCase):
    def image(self):
        buf = io.BytesIO()
        Image.new('RGB', (20, 20)).save(buf, format='PNG')
        return GenerationImageInput('mock.png', 'image/png', buf.getvalue())

    async def test_transport_types_chain_and_no_sensitive_text(self):
        for error in (httpx.ConnectError, httpx.ProxyError, httpx.ReadError, httpx.ReadTimeout):
            async def handle(request):
                try:
                    raise OSError(10060, 'SECRET https://private/?token=SECRET image-base64')
                except OSError as cause:
                    raise error('SECRET Authorization image-base64', request=request) from cause
            async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
                provider = GeminiVisionProvider(api_key='SECRET', http_client=client)
                with self.assertLogs('backend.ai.providers.gemini_vision', level='WARNING') as logs:
                    with self.assertRaises(GeminiVisionRequestError) as caught:
                        await provider.analyze_product(self.image())
                data = caught.exception.safe_diagnostics
                self.assertEqual(data['error_type'], error.__name__)
                self.assertEqual(data['exception_chain_types'], ['GeminiVisionRequestError', error.__name__, type(OSError(10060, 'mock')).__name__])
                self.assertEqual(data['system_error_codes'][0]['value'], 10060)
                self.assertIsNone(data['effective_timeout_seconds'])
                text = json.dumps(data) + str(logs.output)
                for secret in ('SECRET', 'https://', 'Authorization', 'image-base64'):
                    self.assertNotIn(secret, text)

    async def test_http_status_is_safe(self):
        for status in (401, 403, 404, 429, 500):
            async with httpx.AsyncClient(transport=httpx.MockTransport(
                lambda request: httpx.Response(status, text='SECRET response body'))) as client:
                provider = GeminiVisionProvider(api_key='SECRET', http_client=client)
                with self.assertRaises(GeminiVisionRequestError) as caught:
                    await provider.analyze_product(self.image())
                self.assertEqual(caught.exception.safe_diagnostics['http_status'], status)
                self.assertNotIn('SECRET', json.dumps(caught.exception.safe_diagnostics))

    def test_runtime_configuration_without_network(self):
        with patch.dict(os.environ, {'GEMINI_VISION_MODEL': 'gemini-test-model',
                'GEMINI_VISION_TIMEOUT_SECONDS': '37', 'GEMINI_HTTP_PROXY': 'http://SECRET:SECRET@localhost:9999'}):
            provider = GeminiVisionProvider(api_key='SECRET')
            data = provider._safe_failure_diagnostics(GeminiVisionRequestError('omitted', error_type='ConnectError'))
            self.assertEqual(data['model'], 'gemini-test-model')
            self.assertEqual(data['effective_timeout_seconds'], 37)
            self.assertTrue(data['proxy_used'])
            self.assertFalse(data['trust_env'])
            self.assertNotIn('SECRET', json.dumps(data))
            self.assertEqual(provider._http_client_kwargs()['timeout'].read, 37)

    def test_cycle_is_bounded(self):
        exc = RuntimeError('SECRET')
        exc.__cause__ = exc
        self.assertEqual(GeminiVisionProvider(api_key='mock')._safe_failure_diagnostics(exc)['exception_chain_types'], ['RuntimeError'])
