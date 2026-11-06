import asyncio
import os
import socket
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch
import httpx

from backend.ai.schemas import GenerationRequest, BrandModeError
from backend.ai.model_pose.selectors import ModelSelector, BAIXIAOT_MODEL_IDS
from backend.ai.model_pose.repositories import ModelRepository
from backend.ai.orchestrator import AIOrchestrator
from backend.ai.providers.direct_generation import DirectGenerationProvider
from backend.ai.prompts.product_first import build_followup_prompts
from tests.test_direct_generation import REQUEST
from tests.test_v2_backend_integration import make_provider


class BrandModeTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        network = patch.object(socket.socket, 'connect', side_effect=AssertionError('Network forbidden'))
        network.start()
        self.addCleanup(network.stop)

    def test_old_request_default(self):
        self.assertEqual(GenerationRequest(REQUEST.front_image).brand_mode, 'normal')

    def test_invalid_mode(self):
        for value in ('', 'other', 'M001', None):
            with self.assertRaises(BrandModeError):
                GenerationRequest(REQUEST.front_image, brand_mode=value)

    def test_normal_candidates_unchanged(self):
        rng = Mock()
        selector = ModelSelector(rng=rng)
        selector.select_random()
        self.assertEqual([m.model_id for m in rng.choice.call_args.args[0]],
                         [f'M{i:03d}' for i in range(1, 9)])
        rng.choice.assert_called_once()

    def test_brand_candidates(self):
        rng = Mock()
        ModelSelector(rng=rng).select_baixiaot()
        self.assertEqual({m.model_id for m in rng.choice.call_args.args[0]}, BAIXIAOT_MODEL_IDS)
        rng.choice.assert_called_once()

    async def test_missing_model_before_paid_calls(self):
        models = ModelRepository().get_all_models()
        for missing in BAIXIAOT_MODEL_IDS:
            p = make_provider(SimpleNamespace(generate_image=AsyncMock()))
            p.model_selector = ModelSelector(repository=SimpleNamespace(
                get_all_models=lambda: [m for m in models if m.model_id != missing]))
            with self.assertRaisesRegex(BrandModeError, missing):
                await p.generate_product_assets(GenerationRequest(REQUEST.front_image, brand_mode='baixiaot'))
            p.vision.analyze_product.assert_not_called()
            p.planner.plan.assert_not_called()
            p.images.image_provider.generate_image.assert_not_called()

    async def test_all_five_models_one_selection_four_angles(self):
        for model_id in sorted(BAIXIAOT_MODEL_IDS):
            model = ModelRepository().get_model_by_id(model_id)
            images = SimpleNamespace(generate_image=AsyncMock(return_value='https://example.invalid/anchor'))
            p = make_provider(images)
            p.model_selector = SimpleNamespace(select_baixiaot=Mock(return_value=model), select_random=Mock())
            result = await p.generate_product_assets(GenerationRequest(REQUEST.front_image, brand_mode='baixiaot'))
            p.model_selector.select_baixiaot.assert_called_once()
            p.model_selector.select_random.assert_not_called()
            calls = images.generate_image.call_args_list
            self.assertEqual(len(calls), 4)
            self.assertEqual(calls[0].args[1][0], model.reference_frontimage)
            for i, ref in ((1, model.reference_back_image), (2, model.reference_45_image), (3, model.reference_frontimage)):
                self.assertEqual(calls[i].args[1], ['https://example.invalid/anchor', ref])
            original, _ = build_followup_prompts(pose_prompt='自然轻移重心')
            self.assertEqual(calls[2].args[0], original[3].replace('M001', model_id))
            self.assertEqual(calls[3].args[0], build_followup_prompts(brand_mode="baixiaot", brand_image4_pose_prompt=result.provider_metadata["diagnostics"]["brand_image4_pose"]["pose_prompt"])[0][4])
            self.assertEqual(p.planner.plan.call_args.args[0]['selected_model_id'], model_id)
            self.assertEqual(result.provider_metadata['diagnostics']['selected_model_id'], model_id)

    async def test_normal_uses_original_selector_and_prompt(self):
        p = make_provider(SimpleNamespace(generate_image=AsyncMock(return_value='https://example.invalid/anchor')))
        model = ModelRepository().get_model_by_id('M008')
        p.model_selector = SimpleNamespace(select_random=Mock(return_value=model), select_baixiaot=Mock())
        await p.generate_product_assets(GenerationRequest(REQUEST.front_image))
        p.model_selector.select_random.assert_called_once()
        p.model_selector.select_baixiaot.assert_not_called()
        self.assertEqual(p.images.image_provider.generate_image.call_args_list[2].args[0], build_followup_prompts()[0][3])

    async def test_legacy_identity_replacement_is_brand_only(self):
        for mode, expected in (('normal', 'M001'), ('baixiaot', 'M004')):
            p = make_provider(SimpleNamespace(generate_image=AsyncMock(return_value='https://example.invalid/anchor')))
            model = ModelRepository().get_model_by_id('M004')
            p.model_selector = SimpleNamespace(select_random=Mock(return_value=model), select_baixiaot=Mock(return_value=model))
            prompts, files = build_followup_prompts()
            prompts[3] = '指定的M001侧面模特参考照片'
            with patch('backend.ai.providers.direct_generation.build_followup_prompts', return_value=(prompts, files)):
                result = await p.generate_product_assets(GenerationRequest(REQUEST.front_image, brand_mode=mode))
            self.assertEqual(result.provider_metadata['diagnostics']['images'][3]['prompt'], f'指定的{expected}侧面模特参考照片')

    async def test_concurrent_requests_are_isolated(self):
        p = make_provider(SimpleNamespace(generate_image=AsyncMock(return_value='https://example.invalid/anchor')))
        repo = ModelRepository()
        p.model_selector = SimpleNamespace(select_random=Mock(return_value=repo.get_model_by_id('M008')),
                                           select_baixiaot=Mock(return_value=repo.get_model_by_id('M004')))
        normal, brand = await asyncio.gather(
            p.generate_product_assets(GenerationRequest(REQUEST.front_image)),
            p.generate_product_assets(GenerationRequest(REQUEST.front_image, brand_mode='baixiaot')))
        for result, mode, mid in ((normal, 'normal', 'M008'), (brand, 'baixiaot', 'M004')):
            audit = result.provider_metadata['diagnostics']
            self.assertEqual((audit['brand_mode'], audit['selected_model_id']), (mode, mid))
            expected = build_followup_prompts()[0][3]
            if mode == 'baixiaot':
                expected = expected.replace('M001', mid)
            self.assertEqual(audit['images'][3]['prompt'], expected)
        self.assertNotEqual(normal.provider_metadata['diagnostics']['run_id'], brand.provider_metadata['diagnostics']['run_id'])

    async def test_non_direct_provider_rejected(self):
        provider = SimpleNamespace(generate_product_assets=AsyncMock())
        with self.assertRaisesRegex(BrandModeError, '直连'):
            await AIOrchestrator(provider).generate_product_assets(GenerationRequest(REQUEST.front_image, brand_mode='baixiaot'))
        provider.generate_product_assets.assert_not_called()

    async def test_production_gate_preserved(self):
        with patch.dict(os.environ, {'APP_ENV': 'production', 'DIRECT_PRODUCTION_ENABLED': '0'}):
            with self.assertRaisesRegex(ValueError, 'disabled'):
                await DirectGenerationProvider().generate_product_assets(GenerationRequest(REQUEST.front_image, brand_mode='baixiaot'))

    async def test_http_form_default_validation_and_task_snapshot(self):
        with patch('dotenv.load_dotenv'):
            from backend import main
        captured = []
        async def capture(task_id, user_id, front, back, mode='normal'):
            captured.append(mode)
        main.app.dependency_overrides[main.require_current_user] = lambda: SimpleNamespace(id=123)
        try:
            with patch.object(main, '_require_generation_allowed'), patch.object(main, 'GENERATION_TASKS', {}), \
                 patch.object(main, '_run_generate_task', side_effect=capture):
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url='http://test') as client:
                    for data, expected in (({}, 'normal'), ({'brand_mode': 'baixiaot'}, 'baixiaot')):
                        r = await client.post('/api/generate-task', data=data, files={'front_image': ('front.png', REQUEST.front_image.data, 'image/png')})
                        self.assertEqual(r.status_code, 200)
                        self.assertEqual(main.GENERATION_TASKS[r.json()['task_id']]['brand_mode'], expected)
                    r = await client.post('/api/generate-task', data={'brand_mode': 'bad'})
                    self.assertEqual(r.status_code, 422)
                    await asyncio.sleep(0)
                    self.assertEqual(captured, ['normal', 'baixiaot'])
        finally:
            main.app.dependency_overrides.pop(main.require_current_user, None)
