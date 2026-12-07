"""Full local generation -> durable context -> inspection request -> report bridge.

Real application handlers, provider orchestration, SQLite and spool; synthetic
images, fake generation transport and in-memory TOS only. No app startup.
"""
import asyncio
import base64
import copy
from dataclasses import replace
import json
import os
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import httpx

with patch('dotenv.load_dotenv'):
    from backend import main, database as db
from backend.context_worker import ContextService
from backend.inspection.repository import InspectionRepository
from backend.inspection.resources import InspectionResourceLoader
from backend.inspection.service import InspectionService
from backend.inspection.vision import GeminiInspectionProvider, VisionConfig
from tests.inspection_fixtures import UID, api_response, png
from tests.inspection_runtime_fixtures import RuntimeFixture
from tests.test_direct_generation import REQUEST, MODEL
from tests.test_generation_contexts import MemoryTos
from tests.test_inspection_rules import complete_payload
from tests.test_v2_backend_integration import make_provider


class GenerationInspectionBridgeTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.fixture = RuntimeFixture(temp.name)
        for context in (
            patch.object(db, 'get_connection', self.fixture.connect),
            patch.dict(os.environ, {'APP_DATABASE_PATH': str(self.fixture.path),
                       'APP_ENV': 'test', 'INSPECTION_VISION_ENABLED': '0'}),
            patch.object(main, 'INSPECTION_SERVICE', None),
        ):
            context.start()
            self.addCleanup(context.stop)
        self.tos = MemoryTos()
        self.contexts = ContextService(self.fixture.root, lambda _: None, lambda: self.tos)
        self.addCleanup(self.contexts.stop)
        self.requests = []

        async def handle(request):
            self.requests.append(json.loads(request.content))
            return httpx.Response(200, json=api_response(complete_payload()))

        self.vision = GeminiInspectionProvider(VisionConfig(True, 'fake-key', 'gemini-test'),
                                               transport=httpx.MockTransport(handle))

    def generation(self, asynchronous=False, *, context_enabled=True):
        gid, task_id = uuid4().hex, uuid4().hex
        user = db.get_user_by_id(UID)
        credits = user.remaining_credits
        generator = make_provider(SimpleNamespace(generate_image=AsyncMock(
            return_value='https://example.invalid/generated')))
        selected = replace(MODEL, body_type='本次保存的体型描述', model_profile='本次保存的模特资料')
        generator.model_selector = SimpleNamespace(select_random=lambda: selected)
        urls = [f'/api/generated-images/{gid}_{i}.png' for i in range(1, 5)]

        async def run():
            with patch.object(main, 'CONTEXT_SERVICE', self.contexts if context_enabled else None), \
                 patch.object(main, 'AI_ORCHESTRATOR', generator), \
                 patch.object(main, '_require_sufficient_disk_space'), \
                 patch.object(main, '_persist_generated_images', new=AsyncMock(return_value=urls)):
                if asynchronous:
                    with patch.object(main, 'GENERATION_TASKS', {task_id: {}}):
                        await main._run_generate_task(task_id, UID, REQUEST.front_image, REQUEST.back_image)
                        self.assertEqual(main.GENERATION_TASKS[task_id]['status'], 'success')
                        return main.GENERATION_TASKS[task_id]['result']
                with patch.object(main, '_read_image', new=AsyncMock(
                        side_effect=[REQUEST.front_image, REQUEST.back_image])):
                    return await main.generate(front_image=object(), back_image=object(),
                                               brand_mode='normal', current_user=user)

        result = asyncio.run(run())
        self.assertEqual(result['generation_id'], gid)
        self.assertNotIn('generation_context', result)
        self.assertNotIn('provider_metadata', result)
        self.assertEqual(db.get_user_by_id(UID).remaining_credits, credits - 1)
        self.assertEqual(generator.images.image_provider.generate_image.await_count, 4)
        self.assertEqual(self.tos.puts, [])  # Original uploads are outside the success path.
        for index in range(1, 5):
            (self.fixture.resources.root / str(UID) / f'{gid}_{index}.png').write_bytes(png())
        row = db.get_generation_context(gid)
        if context_enabled:
            self.assertIsNotNone(row)
            self.assertEqual(row['task_id'], task_id if asynchronous else None)
            with self.contexts.future_lock:
                futures = list(self.contexts.futures.values())
            for future in futures:
                future.result(timeout=5)
        else:
            self.assertIsNone(row)
        return gid, generator

    def persist_originals(self, gid):
        self.contexts.run_once()
        self.assertEqual(db.get_generation_context(gid)['status'], 'COMPLETED')

    def cycle(self, *, restarted=False):
        repo = InspectionRepository(self.fixture.path) if restarted else self.fixture.repo
        reader = SimpleNamespace(read=lambda key, **kw: self.tos.read_verified(
            key, kw['size'], kw['sha256']))
        worker = InspectionService(repo, self.vision, backend='local', loader_factory=lambda:
            InspectionResourceLoader(repo.lookup, generated_backend='local',
                generated_root=self.fixture.resources.root, tos_reader=reader))
        with worker.ownership():
            worker.run_once()

    def assert_complete_bridge(self, asynchronous):
        gid, generator = self.generation(asynchronous)
        self.persist_originals(gid)
        before = copy.deepcopy(db.get_generation_context(gid))
        users_before = self.fixture.rows('SELECT * FROM users')
        self.cycle()
        self.cycle()  # Repeated discovery does not generate another request.
        self.assertEqual(len(self.requests), 1)
        request = self.requests[0]
        parts = request['contents'][0]['parts']
        data = json.loads(parts[0]['text'])
        snapshots = data['snapshots']
        self.assertEqual(snapshots['fashion_analysis'], generator.vision.analyze_product.return_value.to_dict())
        self.assertEqual(snapshots['qwen_plan'], generator.planner.plan.return_value)
        for index, call in enumerate(generator.images.image_provider.generate_image.call_args_list, 1):
            self.assertEqual(snapshots['executed_prompts'][str(index)]['prompt'], call.args[0])
        self.assertNotEqual(snapshots['executed_prompts']['4']['prompt'], snapshots['qwen_plan']['image_4_prompt'])
        saved_selection = json.loads(before['selection_json'])
        # The loader omits an absent optional brand pose instead of inventing one.
        self.assertEqual(snapshots['selection'],
                         {key: value for key, value in saved_selection.items() if value is not None})
        self.assertEqual(snapshots['selection']['model']['body_type'], '本次保存的体型描述')
        self.assertEqual(snapshots['selection']['footwear']['shoe_id'],
                         generator.planner.plan.call_args.args[0]['shoe_id'])
        self.assertEqual(snapshots['selection']['pose']['pose_prompt'],
                         generator.planner.plan.call_args.args[0]['pose_prompt'])
        self.assertTrue({'fashion_analysis', 'photography_plan', 'executed_prompts',
                         'selection', 'model_reference'}.issubset(data['available_sources']))
        self.assertNotIn('garment_lock', data['available_sources'])
        image_data = {parts[i]['text']: base64.b64decode(parts[i+1]['inlineData']['data'])
                      for i in range(1, len(parts), 2)}
        self.assertEqual(len(image_data), 6)
        self.assertEqual(image_data['source_id=original_front'], REQUEST.front_image.data)
        self.assertEqual(image_data['source_id=original_back'], REQUEST.back_image.data)
        report = main.get_generation_inspection(gid, current_user=db.get_user_by_id(UID))['inspection']['report']
        self.assertEqual(report['overall_status'], 'PASS')
        self.assertEqual(report['coverage_notes'], [])
        self.assertEqual(before, db.get_generation_context(gid))
        self.assertEqual(users_before, self.fixture.rows('SELECT * FROM users'))

    def test_sync_entry_to_inspection_request_and_public_report(self):
        self.assert_complete_bridge(False)

    def test_async_entry_to_inspection_request_and_public_report(self):
        self.assert_complete_bridge(True)

    def test_unready_context_waits_and_new_worker_uses_persisted_snapshots(self):
        gid, _ = self.generation(True)
        self.cycle()
        self.assertEqual(self.fixture.job(gid)['status'], 'PENDING')
        self.assertEqual(self.requests, [])
        self.persist_originals(gid)
        self.fixture.execute('UPDATE inspection_jobs SET next_run_at=0')
        self.cycle(restarted=True)
        self.assertEqual(self.fixture.job(gid)['status'], 'COMPLETED')
        self.assertEqual(len(self.requests), 1)

    def test_missing_optional_snapshots_use_originals_without_fabrication_or_reviews(self):
        gid, _ = self.generation()
        self.persist_originals(gid)
        # Isolated historical fixture; production snapshots are never backfilled.
        self.fixture.execute('''UPDATE generation_contexts SET fashion_analysis_json=NULL,
            qwen_plan_json=NULL,executed_prompts_json=NULL,selection_json=NULL WHERE generation_id=?''', (gid,))
        self.cycle()
        data = json.loads(self.requests[0]['contents'][0]['parts'][0]['text'])
        self.assertEqual(data['snapshots'], {})
        self.assertEqual(set(data['available_sources']),
                         {'original_front', 'original_back', 'image_1', 'image_2', 'image_3', 'image_4'})
        report = json.loads(self.fixture.job(gid)['report_json'])
        self.assertEqual(report['overall_status'], 'PASS')
        self.assertEqual(report['coverage_counts']['NOT_CHECKED'], 5)
        self.assertEqual(report['detected_issues'], [])
        self.assertEqual(len(report['coverage_notes']), 5)

    def test_context_unavailable_keeps_generation_and_credit_without_paid_inspection(self):
        gid, _ = self.generation(True, context_enabled=False)
        self.fixture.repo.discover()
        self.fixture.execute('UPDATE inspection_jobs SET created_at=0,next_run_at=0')
        users_before = self.fixture.rows('SELECT * FROM users')
        self.cycle()
        self.assertEqual(self.requests, [])
        self.assertEqual(json.loads(self.fixture.job(gid)['report_json'])['overall_status'], 'REVIEW')
        self.assertIsNotNone(db.get_generation_for_user(gid, UID))
        self.assertEqual(users_before, self.fixture.rows('SELECT * FROM users'))


if __name__ == '__main__':
    unittest.main()
