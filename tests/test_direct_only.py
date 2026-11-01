import os
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from backend.ai.orchestrator import AIOrchestrator, create_generation_provider
from backend.ai.providers.direct_generation import DirectGenerationProvider, DirectGenerationDisabledError
from backend.ai.schemas import GenerationRequest, BrandModeError
from backend.ai.model_pose import ModelSelector
from tests.test_direct_generation import REQUEST
from tests.test_v2_backend_integration import make_provider


class DirectOnlyTests(unittest.IsolatedAsyncioTestCase):
    async def test_both_modes_use_direct_and_propagate(self):
        for mode in ('normal', 'baixiaot'):
            provider = make_provider(SimpleNamespace(generate_image=AsyncMock(return_value='https://example.invalid/image')))
            provider.model_selector = ModelSelector()
            result = await AIOrchestrator(provider).generate_product_assets(GenerationRequest(REQUEST.front_image, brand_mode=mode))
            self.assertEqual(result.provider_metadata['provider'], 'direct')
            self.assertEqual(result.provider_metadata['diagnostics']['brand_mode'], mode)
            self.assertEqual(provider.images.image_provider.generate_image.await_count, 4)

    async def test_no_other_provider_for_either_mode(self):
        for mode in ('normal', 'baixiaot'):
            other = SimpleNamespace(generate_product_assets=AsyncMock())
            with self.assertRaises(BrandModeError):
                await AIOrchestrator(other).generate_product_assets(GenerationRequest(REQUEST.front_image, brand_mode=mode))
            other.generate_product_assets.assert_not_called()

    async def test_closed_switch_blocks_before_any_stage(self):
        for environment in ('production', 'development'):
            for mode in ('normal', 'baixiaot'):
                with patch.dict(os.environ, {'APP_ENV': environment, 'DIRECT_PRODUCTION_ENABLED': '0', 'DIRECT_TEST_ALLOW_PAID_API': '0'}):
                    provider = create_generation_provider()
                    with patch.object(provider, '_generate_product_assets', new=AsyncMock()) as stages:
                        with self.assertRaises(DirectGenerationDisabledError):
                            await AIOrchestrator(provider).generate_product_assets(GenerationRequest(REQUEST.front_image, brand_mode=mode))
                        stages.assert_not_called()

    async def test_failure_never_retries_or_falls_back(self):
        provider = make_provider(SimpleNamespace(generate_image=AsyncMock()))
        provider.vision.analyze_product.side_effect = RuntimeError('mock failure')
        with self.assertRaises(RuntimeError):
            await AIOrchestrator(provider).generate_product_assets(REQUEST)
        provider.vision.analyze_product.assert_awaited_once()
        provider.planner.plan.assert_not_called()
        provider.images.image_provider.generate_image.assert_not_called()

    def test_image_allowlist_and_disabled_error(self):
        with patch('dotenv.load_dotenv'):
            from backend import main
        with patch.dict(os.environ, {'SEEDREAM_IMAGE_HOSTS': 'ark.example.invalid'}, clear=True):
            main._validate_image_proxy_url('https://ark.example.invalid/image')
            for url in ('https://evil.example.invalid/image', 'http://ark.example.invalid/image', 'https://ark.example.invalid:8443/image', 'https://user:pass@ark.example.invalid/image'):
                with self.assertRaises(main.ImageProxyError):
                    main._validate_image_proxy_url(url)
        self.assertIn('未启用', main._generation_task_error_message(DirectGenerationDisabledError()))

    def test_account_permissions_preserved(self):
        with patch('dotenv.load_dotenv'):
            from backend import main
        for user in (None,
                     SimpleNamespace(status='suspended'),
                     SimpleNamespace(status='active', expire_at='2000-01-01T00:00:00Z'),
                     SimpleNamespace(status='active', expire_at=None, remaining_credits=0)):
            with patch.object(main, 'get_user_by_id', return_value=user):
                with self.assertRaises(main.HTTPException):
                    main._require_generation_allowed(123)
        valid = SimpleNamespace(status='active', expire_at=None, remaining_credits=1)
        with patch.object(main, 'get_user_by_id', return_value=valid):
            self.assertIs(main._require_generation_allowed(123), valid)
