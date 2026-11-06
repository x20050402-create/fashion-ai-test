import asyncio
import random
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from backend.ai.model_pose.brand_image4_poses import BrandImage4PoseSelector
from backend.ai.model_pose.repositories import ModelRepository
from backend.ai.prompts.product_first import build_followup_prompts, PROMPT_DIR
from backend.ai.schemas import GenerationRequest
from tests.test_direct_generation import REQUEST
from tests.test_v2_backend_integration import make_provider


class BrandPoseTests(unittest.IsolatedAsyncioTestCase):
    def provider(self):
        p = make_provider(SimpleNamespace(generate_image=AsyncMock(return_value='https://example.invalid/first')))
        model = ModelRepository().get_model_by_id('M004')
        p.model_selector = SimpleNamespace(select_baixiaot=Mock(return_value=model), select_random=Mock(return_value=model))
        p.pose_selector.select_random = Mock(wraps=p.pose_selector.select_random)
        return p

    def test_catalog_and_every_selection(self):
        poses = BrandImage4PoseSelector().get_all()
        self.assertEqual([p.pose_id for p in poses], [f'P{i}' for i in range(401, 406)])
        for i, pose in enumerate(poses):
            rng = Mock(); rng.choice.side_effect = lambda values, i=i: values[i]
            self.assertEqual(BrandImage4PoseSelector(rng=rng).select_random(), pose)
            rng.choice.assert_called_once()
            self.assertGreater(len(pose.pose_prompt), 100)

    def test_seeded_rng(self):
        a = BrandImage4PoseSelector(rng=random.Random(10))
        b = BrandImage4PoseSelector(rng=random.Random(10))
        self.assertEqual([a.select_random() for _ in range(20)], [b.select_random() for _ in range(20)])

    def test_missing_library(self):
        with self.assertRaisesRegex(ValueError, 'pose library'):
            BrandImage4PoseSelector(path='missing-pose-library.json').select_random()

    def test_brand_requires_explicit_pose(self):
        for pose in (None, '', '{{unresolved}}'):
            with self.assertRaises(ValueError):
                build_followup_prompts(brand_mode='baixiaot', brand_image4_pose_prompt=pose)

    async def test_all_actions_only_change_brand_four(self):
        baseline = None
        for pose in BrandImage4PoseSelector().get_all():
            p = self.provider()
            p.brand_image4_pose_selector = SimpleNamespace(select_random=Mock(return_value=pose))
            r = await p.generate_product_assets(GenerationRequest(REQUEST.front_image, brand_mode='baixiaot'))
            calls = p.images.image_provider.generate_image.call_args_list
            self.assertEqual(len(calls), 4)
            if baseline is None: baseline = calls[:3]
            self.assertEqual(calls[:3], baseline)
            self.assertEqual(calls[3].args[1], ['https://example.invalid/first', p.model_selector.select_baixiaot.return_value.reference_frontimage])
            template = (PROMPT_DIR / 'image4_baixiaot_product_first.txt').read_bytes().decode('utf-8-sig')
            self.assertEqual(calls[3].args[0], template.replace('{{brand_image4_pose_prompt}}', pose.pose_prompt))
            self.assertNotIn('{{', calls[3].args[0])
            p.brand_image4_pose_selector.select_random.assert_called_once()
            p.pose_selector.select_random.assert_called_once()
            context = p.planner.plan.call_args.args[0]
            self.assertEqual(context['pose_prompt'], '自然轻移重心')
            self.assertNotIn('brand_image4_pose_prompt', context)
            self.assertEqual(r.provider_metadata['diagnostics']['brand_image4_pose']['pose_id'], pose.pose_id)
            p.vision.analyze_product.assert_awaited_once(); p.planner.plan.assert_awaited_once()
            p.marketing.generate_copy.assert_awaited_once()

    async def test_same_task_context_reuses_pose_without_reselection(self):
        p = self.provider()
        pose = BrandImage4PoseSelector().get_all()[0]
        p.brand_image4_pose_selector = SimpleNamespace(select_random=Mock(return_value=pose))
        request = GenerationRequest(REQUEST.front_image, brand_mode='baixiaot')
        audit = {'run_id': 'mock-task', 'stages': {}}
        # Simulate caller-driven same-task reuse, never add a production retry loop.
        await p._generate_product_assets(request, audit)
        first = audit['images'][4]['prompt']
        await p._generate_product_assets(request, audit)
        self.assertEqual(first, audit['images'][4]['prompt'])
        p.brand_image4_pose_selector.select_random.assert_called_once()

    async def test_normal_ignores_brand_selector(self):
        p = self.provider()
        p.brand_image4_pose_selector = SimpleNamespace(select_random=Mock(side_effect=AssertionError('brand only')))
        await p.generate_product_assets(GenerationRequest(REQUEST.front_image))
        expected = build_followup_prompts(pose_prompt='自然轻移重心')[0]
        calls = p.images.image_provider.generate_image.call_args_list
        self.assertEqual(len(calls), 4)
        for i in (2, 3, 4): self.assertEqual(calls[i-1].args[0], expected[i])
        p.brand_image4_pose_selector.select_random.assert_not_called()

    async def test_concurrent_tasks_keep_distinct_actions(self):
        p = self.provider()
        poses = BrandImage4PoseSelector().get_all()[:2]
        p.brand_image4_pose_selector = SimpleNamespace(select_random=Mock(side_effect=poses))
        results = await asyncio.gather(*(p.generate_product_assets(GenerationRequest(REQUEST.front_image, brand_mode='baixiaot')) for _ in poses))
        for result, pose in zip(results, poses):
            audit = result.provider_metadata['diagnostics']
            self.assertEqual(audit['brand_image4_pose']['pose_id'], pose.pose_id)
            self.assertIn(pose.pose_prompt, audit['images'][4]['prompt'])
        self.assertEqual(p.images.image_provider.generate_image.await_count, 8)

    async def test_invalid_library_before_paid_stages(self):
        p = self.provider()
        p.brand_image4_pose_selector = BrandImage4PoseSelector(path='missing-pose-library.json')
        with self.assertRaises(ValueError):
            await p.generate_product_assets(GenerationRequest(REQUEST.front_image, brand_mode='baixiaot'))
        p.vision.analyze_product.assert_not_called()
        p.planner.plan.assert_not_called()
        p.images.image_provider.generate_image.assert_not_called()
