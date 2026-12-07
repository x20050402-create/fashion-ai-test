import asyncio
from concurrent.futures import ThreadPoolExecutor
import json
import sqlite3
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

import httpx

from backend import database as db
from backend.context_spool import StageBusy
from backend.inspection.service import InspectionService
from backend.inspection.vision import GeminiInspectionProvider, VisionConfig
from tests.inspection_fixtures import GID, UID, api_response
from tests.inspection_runtime_fixtures import RuntimeFixture
from tests.test_inspection_rules import complete_payload


class InspectionServiceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.fixture = RuntimeFixture(self.tmp.name)
        self.repo = self.fixture.repo
        self.calls = 0
        self.callback = None
        async def handler(request):
            self.calls += 1
            if self.callback:
                self.callback()
            return httpx.Response(200, json=api_response(complete_payload(), usageMetadata={'totalTokenCount': 123}))
        self.provider = GeminiInspectionProvider(VisionConfig(True, 'fake-key', 'gemini-test'),
                                                transport=httpx.MockTransport(handler))
        self.service = self.make_service()

    def make_service(self):
        return InspectionService(self.repo, self.provider, backend='local', loader_factory=self.fixture.loader)

    def cycle(self, service=None):
        service = service or self.service
        with service.ownership():
            service.run_once()

    def test_success_scans_committed_history_and_calls_model_once(self):
        self.fixture.insert()
        before = self.fixture.rows('SELECT * FROM users')
        self.cycle()
        self.cycle()
        job = self.fixture.job()
        self.assertEqual(job['status'], 'COMPLETED')
        self.assertEqual(json.loads(job['report_json'])['overall_status'], 'REVIEW')
        self.assertEqual(job['attempt_count'], 1)
        self.assertEqual(self.calls, 1)
        self.assertEqual(before, self.fixture.rows('SELECT * FROM users'))

    def test_running_recovery_after_restart_never_reissues_paid_call(self):
        self.fixture.insert()
        self.repo.discover()
        job = self.repo.claim('dead-worker')
        self.repo.prepare(job, self.fixture.loader().load(UID, GID))
        self.cycle(self.make_service())
        self.assertEqual(self.fixture.job()['error_code'], 'CALL_OUTCOME_UNKNOWN')
        self.assertEqual(self.calls, 0)

    def test_job_exception_inside_live_supervisor_is_recovered(self):
        self.fixture.insert()
        with patch.object(self.service, 'loader_factory', side_effect=RuntimeError('synthetic crash')):
            self.cycle()
        self.assertEqual(self.fixture.job()['error_code'], 'WORKER_INTERRUPTED')
        self.assertEqual(self.calls, 0)
        self.cycle()
        self.assertEqual(self.calls, 0)

    def test_commit_failure_after_model_keeps_uncertainty_and_does_not_retry(self):
        self.fixture.insert()
        with patch.object(self.repo, 'finish', side_effect=sqlite3.OperationalError('synthetic outage')):
            self.cycle()
        self.assertEqual(self.fixture.job()['error_code'], 'CALL_OUTCOME_UNKNOWN')
        self.assertEqual(self.calls, 1)
        self.cycle()
        self.assertEqual(self.calls, 1)

    def test_explicit_retry_creates_second_attempt_and_retains_first(self):
        self.fixture.insert()
        with patch.object(self.repo, 'finish', side_effect=sqlite3.OperationalError('synthetic outage')):
            self.cycle()
        job = self.fixture.job()
        self.repo.retry(UID, GID, job['inspection_id'], job['state_version'])
        self.cycle()
        attempts = self.fixture.rows('SELECT * FROM inspection_attempts ORDER BY attempt_number')
        self.assertEqual([row['status'] for row in attempts], ['ERROR', 'COMPLETED'])
        self.assertEqual(self.calls, 2)
        self.assertEqual(json.loads(attempts[1]['metrics_json'])['usage']['totalTokenCount'], 123)

    def test_deleted_history_during_model_cannot_recreate_report(self):
        self.fixture.insert()
        def deletion():
            self.fixture.execute("UPDATE generation_contexts SET status='DELETING',delete_requested_at='now',upload_attempt_id='delete-token'")
            with patch.object(db, 'get_connection', self.fixture.connect):
                history = db.get_generation_for_user(GID, UID)
                db.delete_generation_for_user(history, lambda _: None, context_attempt='delete-token')
        self.callback = deletion
        self.cycle()
        self.assertEqual(self.calls, 1)
        for table in ('generations', 'generation_contexts', 'inspection_jobs', 'inspection_attempts', 'inspection_deletions'):
            self.assertEqual(self.fixture.rows('SELECT * FROM ' + table), [])

    def test_context_delete_error_blocks_report_and_rescan(self):
        self.fixture.insert()
        self.callback = lambda: self.fixture.execute("UPDATE generation_contexts SET status='DELETE_ERROR',delete_requested_at='now'")
        self.cycle()
        self.assertEqual(self.fixture.job()['error_code'], 'CANCELLED')
        self.assertIsNone(self.fixture.job()['report_json'])
        self.cycle()
        self.assertEqual(self.calls, 1)

    def test_tos_read_failure_never_calls_model_or_put(self):
        self.fixture.insert()
        self.fixture.resources.tos.objects.clear()
        self.cycle()
        self.assertEqual(self.fixture.job()['error_code'], 'ASSET_UNAVAILABLE')
        self.assertEqual(self.calls, 0)

    def test_failed_prepare_prevents_model_call(self):
        self.fixture.insert()
        with patch.object(self.repo, 'prepare', side_effect=sqlite3.OperationalError('synthetic busy')):
            self.cycle()
        self.assertEqual(self.calls, 0)
        self.assertEqual(self.fixture.job()['status'], 'ERROR')

    def test_no_recovery_or_claim_without_lifetime_lock(self):
        self.fixture.insert()
        with self.assertRaisesRegex(RuntimeError, 'LOCK_REQUIRED'):
            self.service.run_once()
        self.assertIsNone(self.fixture.job())

    def test_second_worker_cannot_acquire_lock_while_first_is_active(self):
        second = self.make_service()
        def acquire():
            with second.ownership():
                return True
        with self.service.ownership():
            with ThreadPoolExecutor(max_workers=1) as executor:
                with self.assertRaises(StageBusy):
                    executor.submit(acquire).result(2)
        with second.ownership():
            self.assertEqual(second.owner_thread, threading.get_ident())

    def test_disabled_start_performs_no_schema_or_file_work(self):
        service = InspectionService(self.repo, GeminiInspectionProvider(), backend='local')
        before = set(self.fixture.root.iterdir())
        with patch.object(self.repo, 'initialize') as migration, self.assertRaises(ValueError):
            service.start()
        migration.assert_not_called()
        self.assertEqual(before, set(self.fixture.root.iterdir()))

    def test_notification_only_sets_event(self):
        with patch.object(self.repo, 'connection', side_effect=AssertionError('No DB in generation caller')):
            self.service.notify()
        self.assertTrue(self.service.wake.is_set())

    def test_background_start_notification_and_shutdown(self):
        self.fixture.insert()
        self.service.start()
        try:
            self.assertTrue(self.service.available)
            self.service.notify()
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline and (not self.fixture.job() or self.fixture.job()['status'] != 'COMPLETED'):
                time.sleep(.02)
            self.assertEqual(self.fixture.job()['status'], 'COMPLETED')
        finally:
            self.service.stop()
        self.assertFalse(self.service.available)
        self.assertEqual(self.calls, 1)

    def test_slow_model_does_not_hold_sqlite_writer_and_shutdown_retains_lock(self):
        entered, release, stopped = threading.Event(), threading.Event(), threading.Event()
        async def handler(request):
            entered.set()
            await asyncio.to_thread(release.wait, 5)
            return httpx.Response(200, json=api_response(complete_payload()))
        self.service.provider = GeminiInspectionProvider(VisionConfig(True, 'fake-key', 'gemini-test'),
                                                          transport=httpx.MockTransport(handler))
        self.fixture.insert()
        self.service.start()
        stopper = None
        try:
            self.assertTrue(entered.wait(5))
            with self.repo.connection(write=True) as c:
                self.assertEqual(c.execute('SELECT remaining_credits FROM users WHERE id=?', (UID,)).fetchone()[0], 20)
            stopper = threading.Thread(target=lambda: (self.service.stop(), stopped.set()))
            stopper.start()
            self.assertFalse(stopped.wait(.05))
            with self.assertRaises(StageBusy), self.make_service().ownership():
                pass
        finally:
            release.set()
            if stopper:
                stopper.join(5)
            self.service.stop()
        self.assertTrue(stopped.is_set())
