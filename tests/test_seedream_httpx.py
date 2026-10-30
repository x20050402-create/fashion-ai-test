import json
import unittest
import ssl
import httpx
from backend.ai.providers.seedream import SeedreamProvider, ARK_URL
from backend.ai.providers.seedream import SeedreamError
from backend.ai.providers.prompt_planner import FourImagePromptPlanner, PLAN_FIELDS
from backend.ai.providers.qwen_marketing import QwenMarketingProvider

class HttpxTests(unittest.IsolatedAsyncioTestCase):
    async def test_diagnostic_http_statuses(self):
        for status in (400, 401, 403, 404, 429):
            with self.subTest(status=status):
                def handler(request):
                    self.assertEqual(request.headers['authorization'], 'Bearer mock-secret')
                    return httpx.Response(status, headers={'x-request-id': 'request-123'}, json={
                        'error': {'code': 'InvalidParameter.Test',
                                  'message': 'mock-secret https://private.invalid/photo data:image/png;base64,AAAA'}})
                async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
                    with self.assertRaises(SeedreamError) as caught:
                        await SeedreamProvider(http_client=client, api_key='mock-secret').generate_image('private prompt', ['private ref'])
                diag = caught.exception.diagnostics
                self.assertEqual(diag['http_status'], status)
                self.assertEqual(diag['error_code'], 'InvalidParameter.Test')
                self.assertEqual(diag['request_id'], 'request-123')
                self.assertTrue(diag['error_message'])
                for secret in ('mock-secret', 'private.invalid', 'base64', 'private prompt', 'private ref'):
                    self.assertNotIn(secret, json.dumps(diag))

    async def test_tls_diagnostic_without_response(self):
        def handler(request):
            try:
                raise ssl.SSLCertVerificationError(1, 'CERTIFICATE_VERIFY_FAILED private')
            except ssl.SSLCertVerificationError as exc:
                raise httpx.ConnectError('private', request=request) from exc
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            with self.assertRaises(SeedreamError) as caught:
                await SeedreamProvider(http_client=client, api_key='mock').generate_image('p', ['r'])
        self.assertEqual(caught.exception.diagnostics['failure_stage'], 'tls')
        self.assertIsNone(caught.exception.diagnostics['http_status'])

    async def test_non_json_and_body_request_id(self):
        responses = [httpx.Response(502, text='private HTML'),
                     httpx.Response(200, json={'error': {'code': 'InvalidParameter', 'request_id': 'body-123'}})]
        for response in responses:
            async with httpx.AsyncClient(transport=httpx.MockTransport(lambda r: response)) as client:
                with self.assertRaises(SeedreamError) as caught:
                    await SeedreamProvider(http_client=client, api_key='mock').generate_image('p', ['r'])
            self.assertEqual(caught.exception.diagnostics['http_status'], response.status_code)
            if response.status_code == 200:
                self.assertEqual(caught.exception.diagnostics['request_id'], 'body-123')
            self.assertNotIn('private HTML', json.dumps(caught.exception.diagnostics))

    async def test_real_client_request_serialization(self):
        def handler(request):
            self.assertEqual(str(request.url), ARK_URL)
            body = json.loads(request.content)
            self.assertEqual(body['image'], ['https://example.invalid/model', 'data:image/png;base64,YQ=='])
            self.assertEqual(body['response_format'], 'url')
            self.assertNotIn('sequential_image_generation', body)
            self.assertFalse(body['stream'])
            return httpx.Response(200, json={'data': [{'url': 'https://example.invalid/result'}]})
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            result = await SeedreamProvider(http_client=client, api_key='mock').generate_image(
                '商品图', ['https://example.invalid/model', 'data:image/png;base64,YQ=='])
            self.assertEqual(result, 'https://example.invalid/result')

    async def test_real_client_qwen_json(self):
        def handler(request):
            body = json.loads(request.content)
            self.assertEqual(body['response_format'], {'type': 'json_object'})
            self.assertEqual(json.loads(body['messages'][1]['content'])['garment_lock'], '锁定')
            return httpx.Response(200, json={'choices': [{'message': {'content': json.dumps({k: '描述' for k in PLAN_FIELDS})}}]})
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            planner = FourImagePromptPlanner(QwenMarketingProvider(api_key='mock', base_url='https://example.invalid/v1', http_client=client))
            self.assertEqual(len(await planner.plan({'garment_lock': '锁定'})), 6)

    async def test_real_client_http_errors_and_timeout(self):
        for status in (401, 429, 500):
            async with httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(status, json={'error': 'private'}))) as client:
                with self.assertRaisesRegex(RuntimeError, '^Seedream image generation failed$'):
                    await SeedreamProvider(http_client=client, api_key='mock').generate_image('p', ['ref'])
        def timeout(request):
            raise httpx.ReadTimeout('private request', request=request)
        async with httpx.AsyncClient(transport=httpx.MockTransport(timeout)) as client:
            with self.assertRaises(RuntimeError):
                await SeedreamProvider(http_client=client, api_key='mock').generate_image('p', ['ref'])
