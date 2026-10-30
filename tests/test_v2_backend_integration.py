"""Offline regression: exact prompts, real httpx MockTransport, isolated SQLite."""
import asyncio
import hashlib
import json
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx

from backend.ai.prompts import product_first
from backend.ai.providers.direct_generation import DirectGenerationProvider, image_data_url
from backend.ai.providers.seedream import SeedreamProvider
from backend.ai.schemas import GenerationRequest, GenerationImageInput, FashionAnalysis, MarketingCopy
from backend.ai.model_pose.schemas import PoseProfile
from tests.test_direct_generation import REQUEST, MODEL, PLAN


def make_provider(images):
    return DirectGenerationProvider(
        vision=SimpleNamespace(analyze_product=AsyncMock(return_value=FashionAnalysis(*(['observed'] * 10), style_tags=['简洁']))),
        marketing=SimpleNamespace(generate_copy=AsyncMock(return_value=MarketingCopy(['a', 'b', 'c'], 'body', 'wechat'))),
        planner=SimpleNamespace(plan=AsyncMock(return_value=PLAN)), images=images,
        model_selector=SimpleNamespace(select_random=lambda: MODEL),
        pose_selector=SimpleNamespace(select_random=lambda: PoseProfile('pose', 'name', '自然轻移重心', 'profile')))


class BackendIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def test_both_modes_exact_http_requests(self):
        for back in (None, REQUEST.back_image):
            with self.subTest(back=back is not None):
                calls = []
                barrier = asyncio.Event()
                async def handle(request):
                    body = json.loads(request.content)
                    calls.append(body)
                    n = len(calls)
                    if n > 1:
                        if n == 4:
                            barrier.set()
                        await asyncio.wait_for(barrier.wait(), 1)
                    return httpx.Response(200, json={'data': [{'url': f'https://example.invalid/generated{n}'}]})
                async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
                    provider = make_provider(SeedreamProvider(api_key='mock-only', http_client=client))
                    request = GenerationRequest(REQUEST.front_image, back, REQUEST.planning_context)
                    result = await provider.generate_product_assets(request)
                self.assertEqual(len(calls), 4)
                self.assertEqual(calls[0]['prompt'], PLAN['image_1_prompt'])
                anchor = result.images[0]
                self.assertEqual(calls[1]['image'], [anchor, MODEL.reference_back_image] +
                                 ([image_data_url(back)] if back is not None else []))
                self.assertEqual(calls[2]['image'], [anchor, MODEL.reference_45_image])
                self.assertEqual(calls[3]['image'], [anchor, MODEL.reference_frontimage])
                files = {2: 'image2_three_refs.txt' if back is not None else 'image2_product_first.txt',
                         3: 'image3_product_first.txt', 4: 'image4_product_first.txt'}
                audit = result.provider_metadata['diagnostics']
                for index, filename in files.items():
                    expected = (product_first.PROMPT_DIR / filename).read_bytes().decode('utf-8-sig')
                    expected = expected.replace('{{pose_prompt}}', '自然轻移重心')
                    self.assertEqual(calls[index - 1]['prompt'], expected)
                    self.assertNotIn('{{', expected)
                    self.assertNotIn(PLAN[f'image_{index}_prompt'], expected)
                    self.assertEqual(audit['images'][index]['prompt'], expected)
                    self.assertEqual(audit['images'][index]['prompt_source'], filename)
                    self.assertEqual(audit['images'][index]['prompt_sha256'], hashlib.sha256(expected.encode()).hexdigest())
                    self.assertTrue(audit['images'][index]['success'])
                    self.assertGreaterEqual(audit['images'][index]['api_seconds'], 0)
                safe = json.dumps(audit)
                self.assertNotIn('https://', safe)
                self.assertNotIn('data:image', safe)
                self.assertNotIn('mock-only', safe)
                self.assertGreaterEqual(audit['total_seconds'], audit['image_total_seconds'])
                provider.vision.analyze_product.assert_awaited_once_with(request.front_image, back)
                provider.planner.plan.assert_awaited_once()
                provider.marketing.generate_copy.assert_awaited_once()

    async def test_invalid_back_stops_before_any_paid_client(self):
        for content_type, data in [('image/png', b''), ('image/png', b'not image'),
                                   ('image/jpeg', REQUEST.back_image.data)]:
            provider = make_provider(SimpleNamespace(generate_image=AsyncMock()))
            with self.assertRaisesRegex(ValueError, 'Invalid back_image'):
                await provider.generate_product_assets(GenerationRequest(REQUEST.front_image,
                    GenerationImageInput('bad', content_type, data)))
            provider.vision.analyze_product.assert_not_called()
            provider.planner.plan.assert_not_called()
            provider.images.image_provider.generate_image.assert_not_called()

    async def test_missing_file_stops_before_paid_calls(self):
        provider = make_provider(SimpleNamespace(generate_image=AsyncMock()))
        with tempfile.TemporaryDirectory() as directory, patch.object(product_first, 'PROMPT_DIR', Path(directory)):
            with self.assertRaisesRegex(ValueError, 'Required prompt file unavailable'):
                await provider.generate_product_assets(REQUEST)
        provider.vision.analyze_product.assert_not_called()

    def test_default_pose_and_unresolved_variables(self):
        prompts, _ = product_first.build_followup_prompts()
        self.assertIn(product_first.DEFAULT_POSE, prompts[4])
        with self.assertRaisesRegex(ValueError, 'unresolved'):
            product_first.build_followup_prompts(pose_prompt='{{bad_variable}}')

    async def test_history_credit_and_failure_contract(self):
        # Never load the project .env, run app startup or open production SQLite.
        with patch('dotenv.load_dotenv'), patch.dict(os.environ, {'AI_GENERATION_PROVIDER': 'coze'}):
            from backend import main
        from backend import database
        class ClosingConnection(sqlite3.Connection):
            def __exit__(self, *args):
                try:
                    return super().__exit__(*args)
                finally:
                    self.close()
        def connect_test_db():
            connection = sqlite3.connect(os.environ['APP_DATABASE_PATH'], factory=ClosingConnection)
            connection.row_factory = sqlite3.Row
            return connection
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {
            'APP_DATABASE_PATH': str(Path(directory) / 'isolated.db'), 'IMAGE_STORAGE_BACKEND': ''
        }), patch.object(main, 'GENERATION_TASKS', {}), patch.object(database, 'get_connection', connect_test_db):
            database.init_db()
            user = database.create_user(username='offline-test', password_hash='not-a-login-password', remaining_credits=5)
            provider = make_provider(SimpleNamespace(generate_image=AsyncMock(return_value='https://example.invalid/generated')))
            generation_id = 'a' * 32
            saved = [f'/api/generated-images/{generation_id}_{i}.png' for i in range(1, 5)]
            # Only storage transport is mocked; use the real history/credit transaction.
            with patch.object(main, 'AI_ORCHESTRATOR', provider), \
                 patch.object(main, '_require_sufficient_disk_space'), \
                 patch.object(main, '_persist_generated_images', new=AsyncMock(return_value=saved)) as persist:
                main.GENERATION_TASKS['offline'] = {}
                await main._run_generate_task('offline', user.id, REQUEST.front_image, REQUEST.back_image)
                self.assertEqual(main.GENERATION_TASKS['offline']['status'], 'success')
                persist.assert_awaited_once()
                self.assertEqual(database.get_user_by_id(user.id).remaining_credits, 4)
                history = database.list_generations_for_user(user.id)
                self.assertEqual(len(history), 1)
                self.assertEqual(history[0].wechat_copy, 'wechat')
                self.assertEqual(main.GENERATION_TASKS['offline']['result']['images'], saved)
                self.assertEqual(provider.images.image_provider.generate_image.await_count, 4)
                # Duplicate history key cannot consume a second credit.
                with self.assertRaises(Exception):
                    main._create_successful_generation_history_and_decrement_credit(
                        user_id=user.id, image_urls=saved, marketing={'wechat_copy': 'wechat'})
                self.assertEqual(database.get_user_by_id(user.id).remaining_credits, 4)
                self.assertEqual(len(database.list_generations_for_user(user.id)), 1)

            # A branch failure must leave previous history/credits untouched.
            async def fail_one(prompt, refs):
                if prompt == product_first.build_followup_prompts(REQUEST.back_image)[0][3]:
                    raise RuntimeError('failure')
                return 'https://example.invalid/generated'
            provider = make_provider(SimpleNamespace(generate_image=AsyncMock(side_effect=fail_one)))
            with patch.object(main, 'AI_ORCHESTRATOR', provider), \
                 patch.object(main, '_require_sufficient_disk_space'), \
                 patch.object(main, '_persist_generated_images', new=AsyncMock()) as persist:
                main.GENERATION_TASKS['failure'] = {}
                await main._run_generate_task('failure', user.id, REQUEST.front_image, REQUEST.back_image)
                self.assertEqual(main.GENERATION_TASKS['failure']['status'], 'failed')
                persist.assert_not_called()
                self.assertEqual(provider.images.image_provider.generate_image.await_count, 4)
                self.assertEqual(database.get_user_by_id(user.id).remaining_credits, 4)
                self.assertEqual(len(database.list_generations_for_user(user.id)), 1)

            with patch.object(main, 'AI_ORCHESTRATOR', provider), \
                 patch.object(main, '_require_sufficient_disk_space'):
                main.GENERATION_TASKS['invalid'] = {}
                provider.vision.analyze_product.reset_mock()
                await main._run_generate_task('invalid', user.id, REQUEST.front_image,
                                             GenerationImageInput('bad.png', 'image/png', b'invalid'))
                self.assertIn('背面图片无效', main.GENERATION_TASKS['invalid']['detail'])
                provider.vision.analyze_product.assert_not_called()

    async def test_existing_storage_dispatch_and_original_bytes(self):
        with patch('dotenv.load_dotenv'):
            from backend import main
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {
            'IMAGE_STORAGE_BACKEND': '', 'RAILWAY_VOLUME_MOUNT_PATH': directory
        }), patch.object(main, '_fetch_trusted_image', new=AsyncMock(
            return_value=(REQUEST.front_image.data, 'image/png'))) as download:
            urls = await main._persist_generated_images(['https://example.invalid/result'] * 4, 1, 'offline')
            self.assertEqual(download.await_count, 4)
            self.assertEqual(len(urls), 4)
            for url in urls:
                path = Path(directory) / 'generated_images' / '1' / url.rsplit('/', 1)[-1]
                self.assertEqual(path.read_bytes(), REQUEST.front_image.data)
            generation_id, keys = main._generation_image_keys_from_urls(1, urls)
            self.assertEqual(keys, [f'generated_images/1/{generation_id}/image_{i}.png' for i in range(1, 5)])
        with patch.dict(os.environ, {'IMAGE_STORAGE_BACKEND': 'tos'}), \
             patch.object(main, '_persist_generated_images_to_tos', new=AsyncMock(return_value=['stored'] * 4)) as tos:
            await main._persist_generated_images(['https://example.invalid/result'] * 4, 1, 'offline')
            tos.assert_awaited_once()

    async def test_marketing_failure_does_not_cancel_images_or_retry(self):
        from backend.ai.providers.direct_generation import PartialGenerationError
        provider = make_provider(SimpleNamespace(generate_image=AsyncMock(return_value='https://example.invalid/result')))
        provider.marketing.generate_copy.side_effect = ValueError('private error')
        with self.assertRaises(PartialGenerationError) as caught:
            await provider.generate_product_assets(REQUEST)
        self.assertEqual(provider.images.image_provider.generate_image.await_count, 4)
        self.assertEqual(len(caught.exception.images), 4)
        self.assertFalse(caught.exception.diagnostics['stages']['qwen_marketing']['success'])
        self.assertNotIn('private', str(caught.exception))

if __name__ == '__main__':
    unittest.main()
