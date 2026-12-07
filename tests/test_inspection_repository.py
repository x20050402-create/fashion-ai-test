from contextlib import closing
import json
from pathlib import Path
import sqlite3
import tempfile
import time
import unittest
from unittest.mock import patch

from backend import database as db
from backend.inspection.evaluator import evaluate
from backend.inspection.contracts import execution_record
from backend.inspection.repository import (
    InspectionRepository, InspectionConflict, InspectionNotFound, mark_history_deleting, public_inspection,
)
from backend.inspection.resources import StaleInspection
from tests.inspection_fixtures import GID, UID
from tests.inspection_runtime_fixtures import RuntimeFixture
from tests.test_inspection_rules import complete_payload


class InspectionRepositoryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.fixture = RuntimeFixture(self.tmp.name)
        self.repo = self.fixture.repo
        self.patch = patch.object(db, 'get_connection', self.fixture.connect)
        self.patch.start()
        self.addCleanup(self.patch.stop)

    def prepared(self):
        self.fixture.insert()
        self.repo.discover()
        job = self.repo.claim('epoch-1')
        bundle = self.fixture.loader().load(UID, GID)
        self.repo.prepare(job, bundle)
        return job, bundle

    def result(self, job, bundle):
        report = evaluate(job['inspection_id'], GID, bundle.available_sources, complete_payload())
        return {'execution': execution_record(job['inspection_id'], GID, 'COMPLETED', report=report),
                'metrics': {'call_count': 1, 'usage': {'totalTokenCount': 100}, 'cost': None}, 'input_manifest': []}

    def test_missing_database_never_creates_file_or_directory(self):
        path = Path(self.tmp.name) / 'absent' / 'new.db'
        with self.assertRaises(InspectionConflict):
            InspectionRepository(path)
        self.assertFalse(path.parent.exists())

    def test_empty_existing_database_migration_rolls_back_without_tables(self):
        path = Path(self.tmp.name) / 'empty.db'
        sqlite3.connect(path).close()
        with self.assertRaises(InspectionConflict):
            InspectionRepository(path).initialize('local')
        with closing(sqlite3.connect(path)) as c:
            self.assertEqual(c.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall(), [])

    def test_migration_preserves_users_history_credits_and_snapshots(self):
        self.fixture.insert()
        tables = ('users', 'generations', 'generation_contexts')
        before = {table: self.fixture.rows('SELECT * FROM ' + table) for table in tables}
        self.repo.initialize('local')
        self.assertEqual(before, {table: self.fixture.rows('SELECT * FROM ' + table) for table in tables})
        self.assertEqual(self.repo.discover(), 1)

    def test_first_activation_does_not_backfill_old_history_or_reset_cutoff(self):
        with tempfile.TemporaryDirectory() as other:
            f = RuntimeFixture(other, migrate=False)
            f.insert()
            f.repo.initialize('local')
            f.insert('b' * 32)
            f.repo.initialize('local')
            self.assertEqual(f.repo.discover(), 1)
            self.assertIsNone(f.job(GID))
            self.assertIsNotNone(f.job('b' * 32))

    def test_storage_backend_change_stops_without_resetting_runtime(self):
        before = self.fixture.rows('SELECT * FROM inspection_runtime')
        with self.assertRaises(InspectionConflict):
            self.repo.initialize('tos')
        self.assertEqual(before, self.fixture.rows('SELECT * FROM inspection_runtime'))

    def test_discovery_is_idempotent_and_survives_lost_notification_and_restart(self):
        self.fixture.insert()
        restarted = InspectionRepository(self.fixture.path)
        self.assertEqual(restarted.discover(), 1)
        self.assertEqual(restarted.discover(), 0)
        self.assertEqual(len(self.fixture.rows('SELECT * FROM inspection_jobs')), 1)

    def test_uncommitted_or_failed_generation_never_enqueues(self):
        self.fixture.insert()
        self.fixture.execute("UPDATE generations SET status='failed'")
        self.assertEqual(self.repo.discover(), 0)
        self.assertIsNone(self.repo.lookup(UID, GID))

    def test_wrong_user_cannot_lookup_read_or_retry(self):
        self.fixture.insert()
        self.repo.discover()
        self.assertIsNone(self.repo.lookup(UID + 1, GID))
        with self.assertRaises(InspectionNotFound):
            self.repo.get(UID + 1, GID)
        with self.assertRaises(InspectionNotFound):
            self.repo.retry(UID + 1, GID, 'any', 0)

    def test_pending_originals_wait_durably_then_can_be_claimed(self):
        self.fixture.insert()
        self.fixture.execute("UPDATE generation_contexts SET status='UPLOADING',front_state='PENDING'")
        self.repo.discover()
        created = self.fixture.job()['created_at']
        self.assertIsNone(self.repo.claim('epoch', now=created + 1))
        self.assertGreater(self.fixture.job()['next_run_at'], created)
        restarted = InspectionRepository(self.fixture.path)
        self.fixture.execute("UPDATE generation_contexts SET status='COMPLETED',front_state='COMPLETED'")
        self.assertIsNotNone(restarted.claim('new-epoch', now=created + 4))

    def test_missing_context_wait_has_persistent_deadline(self):
        self.fixture.insert(context=False)
        self.repo.discover()
        created = self.fixture.job()['created_at']
        self.assertIsNone(self.repo.claim('epoch', now=created + 1))
        self.assertIsNotNone(self.repo.claim('epoch', now=created + 301))

    def test_claim_is_exclusive_and_tracks_attempt(self):
        self.fixture.insert()
        self.repo.discover()
        job = self.repo.claim('epoch')
        self.assertEqual(job['attempt_count'], 1)
        self.assertIsNone(self.repo.claim('epoch-other'))
        attempt = self.fixture.rows('SELECT * FROM inspection_attempts')[0]
        self.assertEqual(attempt['claim_token'], job['claim_token'])

    def test_recovery_before_call_is_error_without_automatic_retry(self):
        self.fixture.insert()
        self.repo.discover()
        self.repo.claim('old-epoch')
        restarted = InspectionRepository(self.fixture.path)
        self.assertEqual(restarted.recover(), 1)
        self.assertEqual(self.fixture.job()['error_code'], 'WORKER_INTERRUPTED')
        self.assertIsNone(restarted.claim('new-epoch'))
        self.assertEqual(restarted.discover(), 0)

    def test_recovery_after_call_marker_retains_billing_uncertainty(self):
        self.prepared()
        self.assertEqual(self.repo.recover(), 1)
        self.assertEqual(self.fixture.job()['error_code'], 'CALL_OUTCOME_UNKNOWN')
        attempt = self.fixture.rows('SELECT * FROM inspection_attempts')[0]
        self.assertTrue(json.loads(attempt['metrics_json'])['billing_may_apply'])
        self.assertEqual(attempt['status'], 'ERROR')
        self.assertIsNone(self.repo.claim('next'))

    def test_prepare_checks_live_lease_in_write_transaction(self):
        self.fixture.insert()
        self.repo.discover()
        job = self.repo.claim('epoch')
        bundle = self.fixture.loader().load(UID, GID)
        self.fixture.execute("UPDATE generation_contexts SET selection_json='{}'")
        with self.assertRaises(StaleInspection):
            self.repo.prepare(job, bundle)
        self.assertIsNone(self.fixture.job()['call_started_at'])

    def test_publish_report_and_attempt_metrics_without_modifying_business_data(self):
        job, bundle = self.prepared()
        before = {t: self.fixture.rows('SELECT * FROM ' + t) for t in ('users', 'generations', 'generation_contexts')}
        self.assertTrue(self.repo.finish(job, self.result(job, bundle)))
        public = public_inspection(self.fixture.job(), True)
        self.assertEqual(public['overall_status'], 'REVIEW')
        self.assertFalse(public['can_retry'])
        self.assertNotIn('claim_token', public)
        self.assertNotIn('input_lease', public)
        self.assertEqual(before, {t: self.fixture.rows('SELECT * FROM ' + t) for t in before})
        self.assertEqual(json.loads(self.fixture.rows('SELECT * FROM inspection_attempts')[0]['metrics_json'])['usage']['totalTokenCount'], 100)

    def test_finish_revalidates_after_tool_last_check(self):
        job, bundle = self.prepared()
        self.fixture.execute("UPDATE generation_contexts SET status='DELETING',delete_requested_at='now'")
        self.assertFalse(self.repo.finish(job, self.result(job, bundle)))
        self.assertEqual(self.fixture.job()['error_code'], 'CANCELLED')
        self.assertIsNone(self.fixture.job()['report_json'])

    def test_safe_provider_diagnostic_persists_but_is_not_exposed_in_public_report(self):
        job, bundle = self.prepared()
        metrics = {'call_count': 1, 'http_status': 400, 'request_version': 'v2',
            'request_sha256': 'a' * 64, 'usage': None, 'cost': None,
            'provider_error': {'status': 'INVALID_ARGUMENT', 'category': 'SCHEMA_COMPLEXITY_HINT',
                               'body_state': 'PARSED', 'fields': ['generationConfig.responseJsonSchema']}}
        result = {'execution': execution_record(job['inspection_id'], GID, 'ERROR', error_code='PROVIDER_ERROR'),
                  'metrics': metrics, 'input_manifest': []}
        self.assertTrue(self.repo.finish(job, result))
        row = self.fixture.job()
        self.assertEqual(json.loads(row['metrics_json']), metrics)
        attempt = self.fixture.rows('SELECT * FROM inspection_attempts')[0]
        self.assertEqual(json.loads(attempt['metrics_json']), metrics)
        public = public_inspection(row, True)
        self.assertIsNone(public['report'])
        self.assertIsNone(public['overall_status'])
        self.assertNotIn('metrics', public)
        self.assertNotIn('provider_error', repr(public))
        self.assertNotIn('request_sha256', repr(public))

    def test_stale_claim_cannot_publish_after_manual_retry(self):
        job, bundle = self.prepared()
        self.repo.recover()
        current = self.fixture.job()
        self.repo.retry(UID, GID, current['inspection_id'], current['state_version'])
        next_job = self.repo.claim('new-epoch')
        self.assertFalse(self.repo.finish(job, self.result(job, bundle)))
        self.assertEqual(self.fixture.job()['claim_token'], next_job['claim_token'])
        self.assertEqual(self.fixture.job()['status'], 'RUNNING')

    def test_retry_is_version_fenced_and_keeps_previous_attempt_evidence(self):
        self.prepared()
        self.repo.recover()
        row = self.fixture.job()
        self.repo.retry(UID, GID, row['inspection_id'], row['state_version'])
        with self.assertRaises(InspectionConflict):
            self.repo.retry(UID, GID, row['inspection_id'], row['state_version'])
        self.assertEqual(self.fixture.job()['status'], 'PENDING')
        self.assertEqual(len(self.fixture.rows('SELECT * FROM inspection_attempts')), 1)
        self.assertEqual(self.repo.claim('epoch-2')['attempt_count'], 2)

    def test_cross_generation_report_rejected(self):
        job, bundle = self.prepared()
        result = self.result(job, bundle)
        result['execution']['generation_id'] = 'b' * 32
        with self.assertRaises(InspectionConflict):
            self.repo.finish(job, result)
        self.assertEqual(self.fixture.job()['status'], 'RUNNING')

    def test_database_failure_after_paid_result_does_not_report_completed(self):
        job, bundle = self.prepared()
        with patch.object(self.repo, 'connection', side_effect=sqlite3.OperationalError('offline busy')):
            with self.assertRaises(sqlite3.OperationalError):
                self.repo.finish(job, self.result(job, bundle))
        self.assertEqual(self.fixture.job()['status'], 'RUNNING')
        self.repo.recover()
        self.assertEqual(self.fixture.job()['error_code'], 'CALL_OUTCOME_UNKNOWN')

    def test_legacy_delete_before_discovery_blocks_late_enrollment_and_keeps_keys_on_failure(self):
        self.fixture.insert(context=False)
        history = db.get_generation_for_user(GID, UID)
        def failure(record):
            self.assertEqual(self.repo.discover(), 0)
            raise RuntimeError('synthetic storage failure')
        with self.assertRaises(RuntimeError):
            db.delete_generation_for_user(history, failure)
        self.assertIsNotNone(db.get_generation_for_user(GID, UID))
        self.assertEqual(len(self.fixture.rows('SELECT * FROM inspection_deletions')), 1)
        self.assertEqual(InspectionRepository(self.fixture.path).discover(), 0)
        self.assertTrue(db.delete_generation_for_user(history, lambda _: None))
        self.assertEqual(self.fixture.rows('SELECT * FROM inspection_deletions'), [])

    def test_legacy_delete_cancels_existing_job_and_rejects_retry(self):
        self.fixture.insert(context=False)
        self.repo.discover()
        history = db.get_generation_for_user(GID, UID)
        with self.assertRaises(RuntimeError):
            db.delete_generation_for_user(history, lambda _: (_ for _ in ()).throw(RuntimeError()))
        job = self.fixture.job()
        self.assertTrue(job['cancelled'])
        self.assertIsNone(self.repo.claim('epoch'))
        with self.assertRaises(InspectionNotFound):
            self.repo.retry(UID, GID, job['inspection_id'], job['state_version'])

    def test_final_generation_delete_cleans_job_attempts_tombstone_without_fk_enabled(self):
        job, bundle = self.prepared()
        self.repo.finish(job, self.result(job, bundle))
        self.fixture.execute("UPDATE generation_contexts SET status='DELETING',delete_requested_at='now',upload_attempt_id='delete-test'")
        history = db.get_generation_for_user(GID, UID)
        db.delete_generation_for_user(history, lambda _: None, context_attempt='delete-test')
        for table in ('inspection_jobs', 'inspection_attempts', 'inspection_deletions', 'generation_contexts', 'generations'):
            self.assertEqual(self.fixture.rows('SELECT * FROM ' + table), [], table)
        self.assertEqual(db.get_user_by_id(UID).remaining_credits, 20)
        self.assertFalse(self.repo.finish(job, self.result(job, bundle)))

    def test_deleted_account_cannot_create_late_job(self):
        self.fixture.insert(context=False)
        self.fixture.execute('DELETE FROM generations WHERE generation_id=?', (GID,))
        self.assertTrue(db.delete_user(UID))
        self.assertEqual(self.repo.discover(), 0)
        self.assertIsNone(self.repo.lookup(UID, GID))

    def test_delete_intent_does_not_hold_sqlite_writer_during_storage_io(self):
        self.fixture.insert(context=False)
        self.repo.discover()
        history = db.get_generation_for_user(GID, UID)
        def during_io(_):
            with self.repo.connection(write=True) as c:
                self.assertIsNotNone(c.execute('SELECT * FROM inspection_deletions').fetchone())
        self.assertTrue(db.delete_generation_for_user(history, during_io))

    def test_schema_migration_failure_is_transactional(self):
        with tempfile.TemporaryDirectory() as root:
            f = RuntimeFixture(root, migrate=False)
            # Collision simulates an incompatible previous schema; no destructive repair.
            f.execute('CREATE TABLE inspection_runtime(singleton INTEGER PRIMARY KEY, incompatible TEXT)')
            with self.assertRaises(sqlite3.OperationalError):
                f.repo.initialize('local')
            self.assertEqual(f.rows("SELECT name FROM sqlite_master WHERE name='inspection_jobs'"), [])
