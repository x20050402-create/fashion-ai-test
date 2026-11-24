import asyncio
import json
import io
import logging
import httpx
from PIL import Image
import os
import socket
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from backend.ai.schemas import GenerationRequest, GenerationImageInput, FashionAnalysis, MarketingCopy
from backend.ai.providers.prompt_planner import FourImagePromptPlanner, PLAN_FIELDS, PLAN_RESPONSE_FORMAT, parse_plan, V2_PROMPT
from backend.ai.providers.qwen_marketing import QwenMarketingProvider
from backend.ai.providers.seedream import SeedreamProvider, ARK_URL
from backend.ai.providers.direct_generation import FourImageOrchestrator, DirectGenerationProvider, image_data_url
from backend.ai.model_pose.schemas import ModelProfile, MODEL_PROFILE_FIELDS, PoseProfile
from backend.ai.prompts.product_first import build_followup_prompts

PLAN = {key: key for key in PLAN_FIELDS}
MODEL = ModelProfile(**{k: 'M001' if k == 'model_id' else 'https://example.invalid/' + k for k in MODEL_PROFILE_FIELDS})
buffer = io.BytesIO()
Image.new('RGB', (20, 20)).save(buffer, format='PNG')
IMAGE = buffer.getvalue()
REQUEST = GenerationRequest(GenerationImageInput('front.png', 'image/png', IMAGE),
                            GenerationImageInput('back.png', 'image/png', IMAGE),
                            {'garment_lock': '真实锁定', 'back_structure': '已确认背面'})

class Response:
    def __init__(self, payload, error=False):
        self.payload, self.error = payload, error
        self.status_code = 400 if error else 200
        self.headers = {}
    def raise_for_status(self):
        if self.error:
            raise RuntimeError('private upstream response')
    def json(self):
        return self.payload

class Tests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.network = patch.object(socket.socket, 'connect', side_effect=AssertionError('Network forbidden'))
        self.network.start()
        self.addCleanup(self.network.stop)

    def test_plan_schema(self):
        self.assertEqual(parse_plan(json.dumps(PLAN)), PLAN)
        for value in ('[]', '{}', '```json\n{}\n```', json.dumps(dict(PLAN, extra='x')),
                      json.dumps(dict(PLAN, shoot_theme=1)), json.dumps(dict(PLAN, shoot_theme=' ')),
                      '{"shoot_theme":"a","shoot_theme":"b"}'):
            with self.assertRaises(ValueError):
                parse_plan(value)

    async def test_qwen_json_contract(self):
        http = SimpleNamespace(post=AsyncMock(return_value=Response({'choices': [{'message': {'content': json.dumps(PLAN)}}]})))
        qwen = QwenMarketingProvider(api_key='mock', base_url='https://example.invalid/v1', http_client=http)
        self.assertEqual(await FourImagePromptPlanner(qwen).plan(REQUEST.planning_context), PLAN)
        args, kwargs = http.post.call_args
        self.assertEqual(args[0], 'https://example.invalid/v1/chat/completions')
        self.assertEqual(kwargs['json']['model'], 'qwen4-max')
        self.assertEqual(kwargs['json']['response_format'], PLAN_RESPONSE_FORMAT)
        schema = kwargs['json']['response_format']['json_schema']['schema']
        self.assertEqual(schema['required'], list(PLAN_FIELDS))
        self.assertFalse(schema['additionalProperties'])
        self.assertEqual(kwargs['json']['messages'][0]['content'], V2_PROMPT.read_text(encoding='utf-8'))
        self.assertEqual(json.loads(kwargs['json']['messages'][1]['content']), REQUEST.planning_context)

    async def test_bad_planning_response(self):
        http = SimpleNamespace(post=AsyncMock(return_value=Response({'choices': []})))
        with self.assertRaisesRegex(ValueError, 'planning failed'):
            await FourImagePromptPlanner(QwenMarketingProvider(api_key='mock', base_url='https://example.invalid', http_client=http)).plan({})

    async def test_planning_schema_failure_identifies_safe_validation_reason(self):
        content = json.dumps({'shoot_theme': 'private customer prompt'})
        http = SimpleNamespace(post=AsyncMock(return_value=Response({'choices': [{'message': {'content': content}}]})))
        planner = FourImagePromptPlanner(QwenMarketingProvider(api_key='mock', base_url='https://example.invalid', http_client=http))
        with self.assertLogs('backend.ai.providers.prompt_planner', level=logging.WARNING) as captured:
            with self.assertRaisesRegex(ValueError, '^Four-image planning failed$'):
                await planner.plan({})
        log = '\n'.join(captured.output)
        self.assertIn('validation_error=Planner must return exactly six fields', log)
        self.assertNotIn('private customer prompt', log)

    async def test_planning_http_failure_logs_only_safe_diagnostics(self):
        secret = 'sk-private-test-token'
        async def handler(request):
            return httpx.Response(403, json={'error': {'code': 'AccessDenied',
                'message': f'Authorization: Bearer {secret}; private customer prompt'}})
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            planner = FourImagePromptPlanner(QwenMarketingProvider(
                api_key=secret, base_url='https://example.invalid/v1', http_client=http))
            with self.assertLogs('backend.ai.providers.prompt_planner', level=logging.WARNING) as captured:
                with self.assertRaisesRegex(ValueError, '^Four-image planning failed$'):
                    await planner.plan({})
        log = '\n'.join(captured.output)
        self.assertIn('model=qwen4-max', log)
        self.assertIn('failure_stage=http', log)
        self.assertIn('exception_type=HTTPStatusError', log)
        self.assertIn('http_status=403', log)
        self.assertIn('vendor_error_code=AccessDenied', log)
        self.assertNotIn(secret, log)
        self.assertNotIn('private customer prompt', log)

    async def test_seedream_contract(self):
        http = SimpleNamespace(post=AsyncMock(return_value=Response({'data': [{'url': 'https://example.invalid/image'}]})))
        provider = SeedreamProvider(api_key='mock', http_client=http)
        await provider.generate_image('中文', ['model', 'garment'])
        args, kwargs = http.post.call_args
        self.assertEqual(args[0], ARK_URL)
        body = kwargs['json']
        self.assertEqual(body['image'], ['model', 'garment'])
        self.assertFalse(body['stream'])
        self.assertNotIn('sequential_image_generation', body)
        self.assertNotIn('sequential_image_generation_options', body)
        self.assertEqual(body['size'], '1728x2304')

    async def test_seedream_errors(self):
        for response in (Response({}, True), Response({'data': []}), Response({'data': [{'url': 'http://bad'}]}),
                         Response({'error': 'failed', 'data': []})):
            http = SimpleNamespace(post=AsyncMock(return_value=response))
            with self.assertRaisesRegex(RuntimeError, '^Seedream image generation failed$'):
                await SeedreamProvider(api_key='mock', http_client=http).generate_image('p', ['ref'])
            self.assertEqual(http.post.await_count, 1)

    async def test_order_concurrency_and_references(self):
        entered = []
        prompts, _ = build_followup_prompts(REQUEST.back_image)
        release = asyncio.Event()
        first_done = False
        async def generate(prompt, refs):
            nonlocal first_done
            entered.append((prompt, refs))
            if prompt == 'image_1_prompt':
                self.assertEqual(refs, [MODEL.reference_frontimage, image_data_url(REQUEST.front_image), image_data_url(REQUEST.back_image)])
                await asyncio.sleep(0)
                first_done = True
                return 'https://example.invalid/anchor'
            self.assertTrue(first_done)
            if len(entered) == 4:
                release.set()
            await asyncio.wait_for(release.wait(), 1)
            return 'https://example.invalid/' + str(next(i for i, p in prompts.items() if p == prompt))
        images = await FourImageOrchestrator(SimpleNamespace(generate_image=generate)).generate(PLAN, MODEL, REQUEST)
        self.assertEqual(len(images), 4)
        for index, ref in ((2, MODEL.reference_back_image), (3, MODEL.reference_45_image), (4, MODEL.reference_frontimage)):
            refs = [images[0], ref]
            if index == 2:
                refs.append(image_data_url(REQUEST.back_image))
            self.assertIn((prompts[index], refs), entered)
            self.assertTrue(images[index-1].endswith(str(index)))

    async def test_first_failure_stops_children(self):
        provider = SimpleNamespace(generate_image=AsyncMock(side_effect=RuntimeError('failed')))
        with self.assertRaises(RuntimeError):
            await FourImageOrchestrator(provider).generate(PLAN, MODEL, REQUEST)
        self.assertEqual(provider.generate_image.await_count, 1)

    async def test_optional_back_and_invalid_plan(self):
        provider = SimpleNamespace(generate_image=AsyncMock(return_value='https://example.invalid/anchor'))
        request = GenerationRequest(REQUEST.front_image)
        await FourImageOrchestrator(provider).generate(PLAN, MODEL, request)
        self.assertEqual(provider.generate_image.call_args_list[0].args[1],
                         [MODEL.reference_frontimage, image_data_url(REQUEST.front_image)])
        provider.generate_image.reset_mock()
        with self.assertRaises(ValueError):
            await FourImageOrchestrator(provider).generate({}, MODEL, request)
        provider.generate_image.assert_not_called()

    async def test_transport_failure_is_sanitized(self):
        http = SimpleNamespace(post=AsyncMock(side_effect=RuntimeError('private token and response')))
        with self.assertRaisesRegex(RuntimeError, '^Seedream image generation failed$'):
            await SeedreamProvider(api_key='mock', http_client=http).generate_image('p', ['ref'])
        with self.assertRaisesRegex(ValueError, '^Four-image planning failed$'):
            await FourImagePromptPlanner(QwenMarketingProvider(api_key='mock', base_url='https://example.invalid', http_client=http)).plan({})

    async def test_child_failure_finishes_siblings_without_retry(self):
        from backend.ai.providers.direct_generation import PartialGenerationError
        prompts, _ = build_followup_prompts(REQUEST.back_image)
        completed = []
        ready = asyncio.Event()
        count = 0
        async def generate(prompt, refs):
            nonlocal count
            if prompt == 'image_1_prompt':
                return 'https://example.invalid/anchor'
            count += 1
            if count == 3:
                ready.set()
            await ready.wait()
            if prompt == prompts[2]:
                raise RuntimeError('failed')
            await asyncio.sleep(0)
            completed.append(prompt)
            return 'https://example.invalid/success'
        with self.assertRaises(PartialGenerationError) as caught:
            await FourImageOrchestrator(SimpleNamespace(generate_image=generate)).generate(PLAN, MODEL, REQUEST)
        self.assertEqual(count, 3)
        self.assertEqual(set(completed), {prompts[3], prompts[4]})
        self.assertIsNone(caught.exception.images[1])
        self.assertTrue(caught.exception.images[2])

    async def test_context_and_api_compatibility(self):
        analysis = FashionAnalysis(*(['observed'] * 10), style_tags=['简洁'])
        planner = SimpleNamespace(plan=AsyncMock(return_value=PLAN))
        provider = DirectGenerationProvider(
            vision=SimpleNamespace(analyze_product=AsyncMock(return_value=analysis)),
            marketing=SimpleNamespace(generate_copy=AsyncMock(return_value=MarketingCopy(['a','b','c'], 'body', 'wechat'))),
            planner=planner, images=SimpleNamespace(generate_image=AsyncMock(return_value='https://example.invalid/image')),
            model_selector=SimpleNamespace(select_random=lambda: MODEL),
            pose_selector=SimpleNamespace(select_random=lambda: PoseProfile('id','name','prompt','profile')))
        result = await provider.generate_product_assets(REQUEST)
        context = planner.plan.call_args.args[0]
        self.assertEqual(context['garment_lock'], '真实锁定')
        self.assertEqual(context['back_structure'], '已确认背面')
        self.assertIn('shoe_lock', context)
        self.assertEqual(context['gemini_analysis'], analysis.to_dict())
        api = result.to_api_response()
        self.assertEqual(set(api), {'success','images','marketing','usage'})
        self.assertEqual(len(api['images']), 4)
        self.assertTrue(api['marketing']['wechat_copy'])

    async def test_real_calls_disabled_by_default(self):
        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaisesRegex(ValueError, 'disabled'):
                await DirectGenerationProvider().generate_product_assets(REQUEST)

    def test_direct_is_only_provider(self):
        from backend.ai.orchestrator import create_generation_provider
        for legacy in ('coze', 'seedream_test', 'unknown'):
            with patch.dict(os.environ, {'AI_GENERATION_PROVIDER': legacy}):
                self.assertIsInstance(create_generation_provider(), DirectGenerationProvider)

if __name__ == '__main__':
    unittest.main()
