import asyncio
import copy
import json
import math
import os
from pathlib import Path
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch
from uuid import uuid4

import httpx

with patch('dotenv.load_dotenv'):
    from backend import main, auth, database as db
from backend.ai.schemas import GenerationImageInput
from backend.inspection.evaluator import evaluate
from backend.inspection.contracts import execution_record
from backend.inspection.service import InspectionService
from backend.inspection.vision import GeminiInspectionProvider
from tests.inspection_fixtures import GID, UID, png
from tests.inspection_runtime_fixtures import RuntimeFixture
from tests.test_inspection_rules import complete_payload


class InspectionApiTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.fixture = RuntimeFixture(self.tmp.name)
        for p in (patch.object(db, 'get_connection', self.fixture.connect),
                  patch.dict(os.environ, {'APP_DATABASE_PATH': str(self.fixture.path), 'APP_ENV': 'test',
                      'RAILWAY_VOLUME_MOUNT_PATH': str(self.fixture.root), 'INSPECTION_VISION_ENABLED': '0'}),
                  patch.object(main, 'INSPECTION_SERVICE', None), patch.object(main, 'CONTEXT_SERVICE', None)):
            p.start()
            self.addCleanup(p.stop)
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url='http://test')
        self.addAsyncCleanup(self.client.aclose)
        self.fixture.insert()
        self.url = f'/api/generations/{GID}/inspection'
        self.cookies = {auth.SESSION_COOKIE_NAME: auth.create_session_token(db.get_user_by_id(UID))}

    def running(self):
        self.fixture.repo.discover()
        return self.fixture.repo.claim('epoch')

    async def test_owner_get_has_no_side_effect_and_distinguishes_discovery(self):
        ready = SimpleNamespace(available=True, notify=Mock())
        with patch.object(main, 'INSPECTION_SERVICE', ready):
            response = await self.client.get(self.url, cookies=self.cookies)
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()['pending_discovery'])
        self.assertIsNone(response.json()['inspection'])
        self.assertIsNone(self.fixture.job())
        ready.notify.assert_not_called()

    async def test_authentication_and_ownership(self):
        self.assertEqual((await self.client.get(self.url)).status_code, 401)
        other = {auth.SESSION_COOKIE_NAME: auth.create_session_token(db.get_user_by_id(UID + 1))}
        self.assertEqual((await self.client.get(self.url, cookies=other)).status_code, 404)
        self.assertEqual((await self.client.get('/api/generations/invalid/inspection', cookies=self.cookies)).status_code, 400)

    async def test_completed_report_is_visible_when_worker_disabled(self):
        job = self.running()
        bundle = self.fixture.loader().load(UID, GID)
        self.fixture.repo.prepare(job, bundle)
        report = evaluate(job['inspection_id'], GID, bundle.available_sources, complete_payload())
        self.fixture.repo.finish(job, {'execution': execution_record(job['inspection_id'], GID, 'COMPLETED', report=report),
                                      'metrics': {}, 'input_manifest': []})
        response = await self.client.get(self.url, cookies=self.cookies)
        data = response.json()
        self.assertEqual(data['inspection']['overall_status'], 'REVIEW')
        self.assertFalse(data['enabled'])
        self.assertFalse(data['inspection']['can_retry'])
        for private in ('claim_token', 'worker_epoch', 'password_hash', 'input_lease', 'object_key'):
            self.assertNotIn(private, response.text)

    async def test_no_quality_verdict_before_completion_or_after_error(self):
        self.running()
        response = await self.client.get(self.url, cookies=self.cookies)
        self.assertIsNone(response.json()['inspection']['overall_status'])
        self.fixture.repo.recover()
        response = await self.client.get(self.url, cookies=self.cookies)
        self.assertEqual(response.json()['inspection']['inspection_status'], 'ERROR')
        self.assertIsNone(response.json()['inspection']['report'])

    async def test_retry_requires_enabled_service_and_does_not_charge_generation_credit(self):
        self.running()
        self.fixture.repo.recover()
        job = self.fixture.job()
        payload = {'inspection_id': job['inspection_id'], 'state_version': job['state_version']}
        self.assertEqual((await self.client.post(self.url + '/retry', cookies=self.cookies, json=payload)).status_code, 503)
        before = db.get_user_by_id(UID).remaining_credits
        service = SimpleNamespace(available=True, notify=Mock())
        with patch.object(main, 'INSPECTION_SERVICE', service):
            response = await self.client.post(self.url + '/retry', cookies=self.cookies, json=payload)
            duplicate = await self.client.post(self.url + '/retry', cookies=self.cookies, json=payload)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(duplicate.status_code, 409)
        self.assertEqual(self.fixture.job()['status'], 'PENDING')
        service.notify.assert_called_once()
        self.assertEqual(db.get_user_by_id(UID).remaining_credits, before)

    async def test_other_user_cannot_retry_and_get_never_triggers_a_model(self):
        self.running()
        self.fixture.repo.recover()
        job = self.fixture.job()
        service = SimpleNamespace(available=True, notify=Mock())
        other = {auth.SESSION_COOKIE_NAME: auth.create_session_token(db.get_user_by_id(UID + 1))}
        with patch.object(main, 'INSPECTION_SERVICE', service):
            response = await self.client.post(self.url + '/retry', cookies=other,
                json={'inspection_id': job['inspection_id'], 'state_version': job['state_version']})
            await self.client.get(self.url, cookies=self.cookies)
        self.assertEqual(response.status_code, 404)
        service.notify.assert_not_called()

    async def test_delete_intent_hides_report_and_blocks_retry(self):
        self.running()
        self.fixture.repo.recover()
        job = self.fixture.job()
        self.fixture.execute("UPDATE generation_contexts SET status='DELETE_ERROR',delete_requested_at='now'")
        with patch.object(main, 'INSPECTION_SERVICE', SimpleNamespace(available=True)):
            response = await self.client.post(self.url + '/retry', cookies=self.cookies,
                json={'inspection_id': job['inspection_id'], 'state_version': job['state_version']})
        self.assertEqual(response.status_code, 404)
        self.assertEqual((await self.client.get(self.url, cookies=self.cookies)).status_code, 404)

    async def test_read_errors_are_sanitized_without_breaking_history(self):
        with patch.object(main, '_inspection_repository', side_effect=RuntimeError('PRIVATE_KEY_AND_PATH')):
            response = await self.client.get(self.url, cookies=self.cookies)
        self.assertEqual(response.status_code, 503)
        self.assertNotIn('PRIVATE', response.text)
        history = await self.client.get(f'/api/generations/{GID}', cookies=self.cookies)
        self.assertEqual(history.status_code, 200)

    async def test_disabled_start_does_not_initialize_repository(self):
        with patch('backend.inspection.repository.InspectionRepository') as repository:
            await main._start_inspections()
        repository.assert_not_called()

    async def test_start_failure_is_isolated(self):
        with patch.dict(os.environ, {'INSPECTION_VISION_ENABLED': '1'}), \
             patch('backend.inspection.service.InspectionService.start', side_effect=RuntimeError('synthetic start failure')):
            await main._start_inspections()
        self.assertIsNone(main.INSPECTION_SERVICE)

    async def test_production_start_requires_explicit_database_and_volume_paths(self):
        with patch.dict(os.environ, {'INSPECTION_VISION_ENABLED': '1', 'APP_ENV': 'production',
                                    'APP_DATABASE_PATH': '', 'RAILWAY_VOLUME_MOUNT_PATH': str(self.fixture.root)}), \
             patch('backend.inspection.repository.InspectionRepository') as repository:
            await main._start_inspections()
        repository.assert_not_called()


class InspectionEntryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.fixture = RuntimeFixture(self.tmp.name)
        for p in (patch.object(db, 'get_connection', self.fixture.connect), patch.object(main, 'CONTEXT_SERVICE', None),
                  patch.dict(os.environ, {'APP_DATABASE_PATH': str(self.fixture.path), 'APP_ENV': 'test'})):
            p.start()
            self.addCleanup(p.stop)
        self.fixture.execute('UPDATE users SET remaining_credits=200 WHERE id=?', (UID,))
        self.user = db.get_user_by_id(UID)

    async def generate(self, asynchronous, notify_service):
        gid = uuid4().hex
        urls = [f'/api/generated-images/{gid}_{i}.png' for i in range(1, 5)]
        data = {'success': True, 'images': ['fake'] * 4, 'marketing': {'wechat_copy': 'synthetic copy'}}
        image = GenerationImageInput('synthetic.png', 'image/png', png())
        with patch.object(main, 'INSPECTION_SERVICE', notify_service), \
             patch.object(main, '_require_sufficient_disk_space'), \
             patch.object(main, '_read_image', new=AsyncMock(return_value=image)), \
             patch.object(main, '_generate_product_assets', new=AsyncMock(return_value=data)) as model, \
             patch.object(main, '_persist_generated_images', new=AsyncMock(return_value=urls)):
            started = time.perf_counter()
            if asynchronous:
                task_id = uuid4().hex
                with patch.object(main, 'GENERATION_TASKS', {task_id: {}}):
                    await main._run_generate_task(task_id, UID, image, None)
                    task = main.GENERATION_TASKS[task_id]
                    self.assertEqual(task['status'], 'success')
                    result = task['result']
            else:
                result = await main.generate(front_image=object(), back_image=None, brand_mode='normal', current_user=self.user)
            elapsed = time.perf_counter() - started
        self.assertEqual(result['generation_id'], gid)
        model.assert_awaited_once()
        self.assertIsNotNone(db.get_generation_for_user(gid, UID))
        return elapsed

    async def test_both_entries_notify_after_commit_and_keep_success_if_notification_fails(self):
        for asynchronous in (False, True):
            before = db.get_user_by_id(UID).remaining_credits
            def notify():
                self.assertEqual(db.get_user_by_id(UID).remaining_credits, before - 1)
                self.assertEqual(self.fixture.repo.discover(), 1)
                raise RuntimeError('synthetic notification failure')
            service = SimpleNamespace(notify=Mock(side_effect=notify))
            await self.generate(asynchronous, service)
            service.notify.assert_called_once()
            self.assertEqual(db.get_user_by_id(UID).remaining_credits, before - 1)

    async def test_both_entries_lost_notification_are_discovered_without_second_deduction(self):
        for asynchronous in (False, True):
            before = db.get_user_by_id(UID).remaining_credits
            await self.generate(asynchronous, None)
            self.assertEqual(self.fixture.repo.discover(), 1)
            self.assertEqual(self.fixture.repo.discover(), 0)
            self.assertEqual(db.get_user_by_id(UID).remaining_credits, before - 1)

    async def test_generation_failure_does_not_enqueue_or_notify_or_charge(self):
        image = GenerationImageInput('synthetic.png', 'image/png', png())
        service = SimpleNamespace(notify=Mock())
        with patch.object(main, 'INSPECTION_SERVICE', service), \
             patch.object(main, '_require_sufficient_disk_space'), \
             patch.object(main, '_read_image', new=AsyncMock(return_value=image)), \
             patch.object(main, '_generate_product_assets', new=AsyncMock(side_effect=RuntimeError('synthetic failure'))):
            with self.assertRaises(main.HTTPException):
                await main.generate(front_image=object(), back_image=None, brand_mode='normal', current_user=self.user)
            with patch.object(main, 'GENERATION_TASKS', {'failed-task': {}}):
                await main._run_generate_task('failed-task', UID, image, None)
                self.assertEqual(main.GENERATION_TASKS['failed-task']['status'], 'failed')
        self.assertEqual(db.get_user_by_id(UID).remaining_credits, 200)
        self.assertEqual(self.fixture.repo.discover(), 0)
        service.notify.assert_not_called()

    async def test_both_entry_notification_extra_p95_under_one_second(self):
        service = InspectionService(self.fixture.repo, GeminiInspectionProvider(), backend='local')
        for asynchronous in (False, True):
            baseline = None
            for mode, dependency in [('baseline', None), ('notification', service)]:
                samples = [await self.generate(asynchronous, dependency) for _ in range(20)]
                p95 = sorted(samples)[math.ceil(len(samples) * .95) - 1]
                if baseline is None:
                    baseline = p95
                extra = max(0, p95 - baseline)
                print('INSPECTION_ENTRY_LATENCY ' + json.dumps({'entry': 'async' if asynchronous else 'sync',
                    'mode': mode, 'samples': len(samples), 'p95_ms': round(p95 * 1000, 3), 'extra_p95_ms': round(extra * 1000, 3)}), flush=True)
                self.assertLess(extra, 1)
        self.assertEqual(db.get_user_by_id(UID).remaining_credits, 120)
