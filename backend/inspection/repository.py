"""Backend-owned inspection persistence. Never creates an application database.

Only inspection tables/triggers are migrated here, explicitly when enabled.
Successful generations remain the durable discovery source; no credit writes.
"""
from contextlib import contextmanager
import json
from pathlib import Path
import re
import sqlite3
import time
from uuid import uuid4

from .contracts import execution_record
from .resources import InspectionResourceLoader, StaleInspection
from .rules import RULESET_VERSION
from .vision import PROMPT_VERSION


class InspectionConflict(RuntimeError):
    pass


class InspectionNotFound(RuntimeError):
    pass


def mark_history_deleting(connection, generation_id, user_id, expected_row_id=None):
    """Called by history deletion in its short SQL transaction, before storage I/O.

    No-op before inspection migration. A tombstone also blocks discovery of a
    history whose inspection job does not yet exist. Failure must abort deletion.
    """
    if not connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='inspection_runtime'").fetchone():
        return True
    if not connection.in_transaction:
        connection.execute('BEGIN IMMEDIATE')
    current = connection.execute("SELECT id FROM generations WHERE generation_id=? AND user_id=? AND status='success'",
                                 (generation_id, user_id)).fetchone()
    if current is None or (expected_row_id is not None and current['id'] != expected_row_id):
        return False
    connection.execute('INSERT OR IGNORE INTO inspection_deletions(generation_id,user_id,requested_at) VALUES(?,?,?)',
                       (generation_id, user_id, time.time()))
    connection.execute("""UPDATE inspection_attempts SET status='ERROR',error_code='CANCELLED',finished_at=?
        WHERE inspection_id IN(SELECT inspection_id FROM inspection_jobs WHERE generation_id=? AND user_id=?)
        AND status='RUNNING'""", (time.time(), generation_id, user_id))
    connection.execute("""UPDATE inspection_jobs SET cancelled=1,status='ERROR',error_code='CANCELLED',
        report_json=NULL,input_manifest_json=NULL,updated_at=?,state_version=state_version+1
        WHERE generation_id=? AND user_id=?""", (time.time(), generation_id, user_id))
    return True


class InspectionRepository:
    def __init__(self, database_path):
        path = Path(database_path)
        if not path.is_file() or path.is_symlink():
            raise InspectionConflict('DATABASE_UNAVAILABLE')
        self.path = path.resolve(strict=True)
        info = self.path.stat()
        self.identity = (info.st_dev, info.st_ino)

    @contextmanager
    def connection(self, write=False):
        info = self.path.stat()
        if self.path.is_symlink() or (info.st_dev, info.st_ino) != self.identity:
            raise InspectionConflict('DATABASE_IDENTITY_CHANGED')
        c = sqlite3.connect(self.path.as_uri() + '?mode=rw', uri=True, timeout=.1)
        c.row_factory = sqlite3.Row
        try:
            c.execute('PRAGMA foreign_keys=ON')
            c.execute('BEGIN IMMEDIATE' if write else 'BEGIN')
            yield c
            c.commit()
        except BaseException:
            c.rollback()
            raise
        finally:
            c.close()

    def initialize(self, backend):
        if backend not in ('local', 'tos'):
            raise InspectionConflict('INVALID_STORAGE_BACKEND')
        with self.connection(write=True) as c:
            # Fail before DDL if this is not the existing business database.
            for table, fields in {
                'users': {'id', 'status'},
                'generations': {'id', 'generation_id', 'user_id', 'status', 'created_at',
                                *(f'image_{i}_key' for i in range(1, 5))},
                'generation_contexts': {'generation_id', 'user_id', 'status', 'delete_requested_at'},
            }.items():
                if not fields.issubset({r['name'] for r in c.execute(f'PRAGMA table_info({table})')}):
                    raise InspectionConflict('DATABASE_SCHEMA_MISMATCH')
            c.execute('''CREATE TABLE IF NOT EXISTS inspection_runtime (
                singleton INTEGER PRIMARY KEY CHECK(singleton=1), schema_version INTEGER NOT NULL,
                activation_generation_id INTEGER NOT NULL, storage_backend TEXT NOT NULL)''')
            c.execute('''CREATE TABLE IF NOT EXISTS inspection_jobs (
                inspection_id TEXT PRIMARY KEY, generation_id TEXT NOT NULL UNIQUE,
                user_id INTEGER NOT NULL, generation_row_id INTEGER NOT NULL,
                status TEXT NOT NULL CHECK(status IN ('PENDING','RUNNING','COMPLETED','ERROR')),
                attempt_count INTEGER NOT NULL DEFAULT 0, state_version INTEGER NOT NULL DEFAULT 0,
                claim_token TEXT, worker_epoch TEXT, input_lease TEXT,
                created_at REAL NOT NULL, updated_at REAL NOT NULL, next_run_at REAL NOT NULL DEFAULT 0,
                started_at REAL, finished_at REAL, call_started_at REAL,
                cancelled INTEGER NOT NULL DEFAULT 0 CHECK(cancelled IN (0,1)),
                ruleset_version TEXT NOT NULL, prompt_version TEXT NOT NULL,
                report_json TEXT, metrics_json TEXT, input_manifest_json TEXT, error_code TEXT,
                FOREIGN KEY(generation_id) REFERENCES generations(generation_id) ON DELETE CASCADE,
                FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE)''')
            c.execute('''CREATE TABLE IF NOT EXISTS inspection_deletions (
                generation_id TEXT PRIMARY KEY, user_id INTEGER NOT NULL, requested_at REAL NOT NULL)''')
            c.execute('''CREATE TABLE IF NOT EXISTS inspection_attempts (
                inspection_id TEXT NOT NULL, attempt_number INTEGER NOT NULL, claim_token TEXT NOT NULL,
                status TEXT NOT NULL, started_at REAL NOT NULL, finished_at REAL, call_started_at REAL,
                metrics_json TEXT, error_code TEXT, PRIMARY KEY(inspection_id,attempt_number),
                FOREIGN KEY(inspection_id) REFERENCES inspection_jobs(inspection_id) ON DELETE CASCADE)''')
            c.execute('CREATE INDEX IF NOT EXISTS idx_inspection_work ON inspection_jobs(status,next_run_at,created_at)')
            c.execute('CREATE INDEX IF NOT EXISTS idx_inspection_user ON inspection_jobs(user_id,generation_id)')
            # Existing app connections do not enable FK enforcement; triggers
            # keep cleanup transactional even when the inspection switch is off.
            c.execute('''CREATE TRIGGER IF NOT EXISTS inspection_generation_deleted AFTER DELETE ON generations
                BEGIN
                    DELETE FROM inspection_jobs WHERE generation_id=OLD.generation_id;
                    DELETE FROM inspection_deletions WHERE generation_id=OLD.generation_id;
                END''')
            c.execute('''CREATE TRIGGER IF NOT EXISTS inspection_user_deleted AFTER DELETE ON users
                BEGIN
                    DELETE FROM inspection_jobs WHERE user_id=OLD.id;
                    DELETE FROM inspection_deletions WHERE user_id=OLD.id;
                END''')
            c.execute('''CREATE TRIGGER IF NOT EXISTS inspection_job_deleted AFTER DELETE ON inspection_jobs
                BEGIN DELETE FROM inspection_attempts WHERE inspection_id=OLD.inspection_id; END''')
            c.execute('''INSERT OR IGNORE INTO inspection_runtime
                SELECT 1,1,COALESCE(MAX(id),0),? FROM generations''', (backend,))
            settings = c.execute('SELECT * FROM inspection_runtime WHERE singleton=1').fetchone()
            if settings['schema_version'] != 1 or settings['storage_backend'] != backend:
                raise InspectionConflict('INSPECTION_CONFIG_MISMATCH')

    @staticmethod
    def _installed(c):
        return c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='inspection_runtime'").fetchone() is not None

    @staticmethod
    def _lookup(c, user_id, generation_id):
        generation = c.execute('''SELECT g.* FROM generations g JOIN users u ON u.id=g.user_id
            WHERE g.generation_id=? AND g.user_id=? AND g.status='success' ''', (generation_id, user_id)).fetchone()
        if generation is None:
            return None
        if InspectionRepository._installed(c) and c.execute(
                'SELECT 1 FROM inspection_deletions WHERE generation_id=?', (generation_id,)).fetchone():
            return None
        context = c.execute('SELECT * FROM generation_contexts WHERE generation_id=?', (generation_id,)).fetchone()
        if context is not None and (context['user_id'] != user_id or context['delete_requested_at'] or
                                    context['status'] in ('DELETING', 'DELETE_ERROR')):
            return None
        return {'user_exists': True, 'generation': dict(generation), 'context': dict(context) if context else None}

    def lookup(self, user_id, generation_id):
        with self.connection() as c:
            return self._lookup(c, user_id, generation_id)

    def discover(self, limit=100):
        now = time.time()
        count = 0
        with self.connection(write=True) as c:
            settings = c.execute('SELECT * FROM inspection_runtime WHERE singleton=1').fetchone()
            rows = c.execute('''SELECT g.* FROM generations g JOIN users u ON u.id=g.user_id
                WHERE g.id>? AND g.status='success'
                AND NOT EXISTS(SELECT 1 FROM inspection_jobs j WHERE j.generation_id=g.generation_id)
                AND NOT EXISTS(SELECT 1 FROM inspection_deletions d WHERE d.generation_id=g.generation_id)
                AND NOT EXISTS(SELECT 1 FROM generation_contexts x WHERE x.generation_id=g.generation_id
                    AND (x.delete_requested_at IS NOT NULL OR x.status IN ('DELETING','DELETE_ERROR')))
                ORDER BY g.id LIMIT ?''', (settings['activation_generation_id'], limit)).fetchall()
            for g in rows:
                if not re.fullmatch('[0-9a-f]{32}', g['generation_id']):
                    continue
                c.execute('''INSERT INTO inspection_jobs(inspection_id,generation_id,user_id,generation_row_id,
                    status,created_at,updated_at,ruleset_version,prompt_version) VALUES(?,?,?,?,'PENDING',?,?,?,?)''',
                    (uuid4().hex, g['generation_id'], g['user_id'], g['id'], now, now, RULESET_VERSION, PROMPT_VERSION))
                count += 1
        return count

    @staticmethod
    def _error(c, job, code):
        c.execute('''UPDATE inspection_jobs SET status='ERROR',error_code=?,report_json=NULL,
            input_manifest_json=NULL,finished_at=?,updated_at=?,state_version=state_version+1
            WHERE inspection_id=? AND claim_token IS ? AND state_version=?''',
            (code, time.time(), time.time(), job['inspection_id'], job['claim_token'], job['state_version']))
        c.execute("""UPDATE inspection_attempts SET status='ERROR',error_code=?,finished_at=?
            WHERE inspection_id=? AND claim_token=? AND status='RUNNING'""",
            (code, time.time(), job['inspection_id'], job['claim_token']))

    def recover(self):
        """Only the owner of the lifetime OS service lock may call this, while idle.

        RUNNING is never automatically sent to a model again. This also handles
        an abnormal job exit inside a still-live supervisor, without a TTL steal.
        """
        with self.connection(write=True) as c:
            jobs = c.execute("SELECT * FROM inspection_jobs WHERE status='RUNNING'").fetchall()
            for job in jobs:
                self._error(c, job, 'CALL_OUTCOME_UNKNOWN' if job['call_started_at'] else 'WORKER_INTERRUPTED')
        return len(jobs)

    def claim(self, epoch, *, now=None, context_wait_seconds=300):
        now = time.time() if now is None else now
        with self.connection(write=True) as c:
            jobs = c.execute("SELECT * FROM inspection_jobs WHERE status='PENDING' AND next_run_at<=? ORDER BY created_at LIMIT 100", (now,)).fetchall()
            for job in jobs:
                record = self._lookup(c, job['user_id'], job['generation_id'])
                if not record or job['cancelled'] or record['generation']['id'] != job['generation_row_id']:
                    self._error(c, job, 'CANCELLED')
                    continue
                context = record['context']
                # Give existing asynchronous original persistence a bounded chance
                # to finish. The deadline survives restarts; no wait in generation.
                waiting = context is None or context['status'] in ('PENDING', 'UPLOADING') or (
                    context['status'] in ('ERROR', 'PARTIAL') and context['retry_count'] < 4 and
                    context['last_error_code'] not in ('SNAPSHOT_MISSING', 'PUT_OUTCOME_UNKNOWN', 'RETRY_EXHAUSTED'))
                if waiting and now - job['created_at'] < context_wait_seconds:
                    c.execute('UPDATE inspection_jobs SET next_run_at=? WHERE inspection_id=?', (now + 2, job['inspection_id']))
                    continue
                token = uuid4().hex
                c.execute("""UPDATE inspection_jobs SET status='RUNNING',attempt_count=attempt_count+1,
                    state_version=state_version+1,claim_token=?,worker_epoch=?,started_at=?,updated_at=?,
                    error_code=NULL WHERE inspection_id=? AND status='PENDING'""",
                    (token, epoch, now, now, job['inspection_id']))
                c.execute('''INSERT INTO inspection_attempts(inspection_id,attempt_number,claim_token,status,started_at)
                    VALUES(?,?,?,'RUNNING',?)''', (job['inspection_id'], job['attempt_count'] + 1, token, now))
                return dict(c.execute('SELECT * FROM inspection_jobs WHERE inspection_id=?', (job['inspection_id'],)).fetchone())
        return None

    @staticmethod
    def _owned(c, job):
        current = c.execute('SELECT * FROM inspection_jobs WHERE inspection_id=?', (job['inspection_id'],)).fetchone()
        if (not current or current['status'] != 'RUNNING' or current['claim_token'] != job['claim_token'] or
                current['worker_epoch'] != job['worker_epoch'] or current['cancelled']):
            raise StaleInspection('CANCELLED')
        record = InspectionRepository._lookup(c, current['user_id'], current['generation_id'])
        if not record or record['generation']['id'] != current['generation_row_id']:
            raise StaleInspection('CANCELLED')
        return current, record

    @staticmethod
    def _lease(record, job):
        loader = InspectionResourceLoader(lambda *_: record, generated_backend='tos')
        return loader.record_lease(job['user_id'], job['generation_id'])

    def prepare(self, job, bundle):
        with self.connection(write=True) as c:
            current, record = self._owned(c, job)
            if (bundle.user_id != job['user_id'] or bundle.generation_id != job['generation_id'] or
                    bundle.lease != self._lease(record, current)):
                raise StaleInspection('CANCELLED')
            will_call = bool(bundle.available_sources & {'original_front', 'original_back'})
            # Persist uncertainty BEFORE handing control to the external provider.
            c.execute('''UPDATE inspection_jobs SET input_lease=?,call_started_at=?,updated_at=?,
                state_version=state_version+1 WHERE inspection_id=?''',
                (bundle.lease, time.time() if will_call else None, time.time(), job['inspection_id']))
            uncertain_metrics = json.dumps({'call_count': 1 if will_call else 0, 'billing_may_apply': will_call,
                                            'usage': None, 'cost': None, 'outcome_unknown': will_call})
            c.execute('''UPDATE inspection_attempts SET call_started_at=?,metrics_json=?
                WHERE inspection_id=? AND claim_token=?''',
                (time.time() if will_call else None, uncertain_metrics, job['inspection_id'], job['claim_token']))

    def finish(self, job, result):
        execution = result['execution']
        if execution['inspection_id'] != job['inspection_id'] or execution['generation_id'] != job['generation_id']:
            raise InspectionConflict('REPORT_IDENTITY_MISMATCH')
        execution_record(job['inspection_id'], job['generation_id'], execution['inspection_status'],
                         report=execution['report'], error_code=execution['error_code'])
        if execution['inspection_status'] not in ('COMPLETED', 'ERROR'):
            raise InspectionConflict('REPORT_NOT_TERMINAL')
        with self.connection(write=True) as c:
            try:
                current, record = self._owned(c, job)
                if current['input_lease'] and current['input_lease'] != self._lease(record, current):
                    raise StaleInspection('CANCELLED')
                if execution['inspection_status'] == 'COMPLETED' and not current['input_lease']:
                    raise StaleInspection('CANCELLED')
            except StaleInspection:
                current = c.execute('SELECT * FROM inspection_jobs WHERE inspection_id=?', (job['inspection_id'],)).fetchone()
                if current and current['status'] == 'RUNNING' and current['claim_token'] == job['claim_token']:
                    self._error(c, current, 'CANCELLED')
                return False
            c.execute('''UPDATE inspection_jobs SET status=?,error_code=?,report_json=?,metrics_json=?,
                input_manifest_json=?,finished_at=?,updated_at=?,state_version=state_version+1 WHERE inspection_id=?''',
                (execution['inspection_status'], execution['error_code'],
                 json.dumps(execution['report'], ensure_ascii=False) if execution['report'] else None,
                 json.dumps(result['metrics'], ensure_ascii=False, allow_nan=False),
                 json.dumps(result['input_manifest'], ensure_ascii=False), time.time(), time.time(), job['inspection_id']))
            c.execute('''UPDATE inspection_attempts SET status=?,error_code=?,metrics_json=?,finished_at=?
                WHERE inspection_id=? AND claim_token=?''', (execution['inspection_status'], execution['error_code'],
                    json.dumps(result['metrics'], ensure_ascii=False, allow_nan=False), time.time(), job['inspection_id'], job['claim_token']))
        return True

    def get(self, user_id, generation_id):
        with self.connection() as c:
            record = self._lookup(c, user_id, generation_id)
            if not record:
                raise InspectionNotFound()
            if not self._installed(c):
                return None, False
            row = c.execute('SELECT * FROM inspection_jobs WHERE generation_id=? AND user_id=?', (generation_id, user_id)).fetchone()
            settings = c.execute('SELECT * FROM inspection_runtime WHERE singleton=1').fetchone()
            return (dict(row) if row else None), record['generation']['id'] > settings['activation_generation_id']

    def retry(self, user_id, generation_id, inspection_id, version):
        with self.connection(write=True) as c:
            if not self._lookup(c, user_id, generation_id):
                raise InspectionNotFound()
            row = c.execute('SELECT * FROM inspection_jobs WHERE generation_id=? AND user_id=?', (generation_id, user_id)).fetchone()
            if not row:
                raise InspectionNotFound()
            if (row['inspection_id'] != inspection_id or row['state_version'] != version or
                    row['status'] != 'ERROR' or row['cancelled'] or row['error_code'] == 'CANCELLED'):
                raise InspectionConflict('RETRY_STATE_CHANGED')
            c.execute("""UPDATE inspection_jobs SET status='PENDING',state_version=state_version+1,
                claim_token=NULL,worker_epoch=NULL,input_lease=NULL,started_at=NULL,finished_at=NULL,
                call_started_at=NULL,next_run_at=0,error_code=NULL,report_json=NULL,input_manifest_json=NULL,metrics_json=NULL,
                updated_at=? WHERE inspection_id=?""", (time.time(), inspection_id))


def public_inspection(row, can_run):
    if row is None:
        return None
    report = json.loads(row['report_json']) if row['status'] == 'COMPLETED' and row['report_json'] else None
    return {'inspection_id': row['inspection_id'], 'generation_id': row['generation_id'],
            'inspection_status': row['status'], 'overall_status': report['overall_status'] if report else None,
            'report': report, 'error_code': row['error_code'], 'state_version': row['state_version'],
            'attempt_count': row['attempt_count'],
            'can_retry': bool(can_run and row['status'] == 'ERROR' and not row['cancelled'] and row['error_code'] != 'CANCELLED')}
