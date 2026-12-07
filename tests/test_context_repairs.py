"""Six acceptance fixes: isolated SQLite/files and fake transport only."""
import asyncio
import json
import math
import sqlite3
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from tests import test_generation_contexts as fixtures
from backend import database as db, main
from backend.context_spool import StageBusy
from backend.image_storage import (OriginalImageStorage, OriginalUploadRejected,
                                   OriginalUploadUncertain, TosStorageConfig)


class ContextRepairTests(unittest.TestCase):
    setUp = fixtures.ContextTests.setUp
    make_service = fixtures.ContextTests.make_service
    prepare = fixtures.ContextTests.prepare
    history = fixtures.ContextTests.history

    def test_exhausted_attempt_reconciles_all_roles_without_put_and_allows_delete(self):
        for existing, expected in (((), 'ERROR'), (('front',), 'PARTIAL'),
                                   (('front','back'), 'COMPLETED')):
            with self.subTest(existing=existing):
                _,gid = self.prepare(); self.history(gid)
                row = db.update_generation_context(db.get_generation_context(gid),
                    status='UPLOADING',retry_count=4,upload_attempt_id='dead',next_retry_at=float('inf'))
                for role in existing:
                    self.tos.objects[row[role+'_object_key']] = fixtures.IMAGE.data
                before = len(self.tos.puts)
                self.make_service().run_once()
                result = db.get_generation_context(gid)
                self.assertEqual(result['status'],expected)
                self.assertEqual(result['retry_count'],4)
                self.assertEqual(len(self.tos.puts),before)
                with self.assertRaises(db.GenerationDeleteConflict):
                    db.update_generation_context(row,status='ERROR')
                self.service.delete(gid,self.user.id)
                self.assertIsNone(db.get_generation_context(gid))

    def test_exhausted_recovery_database_outage_keeps_attempt_for_next_scan(self):
        _,gid = self.prepare(); self.history(gid)
        db.update_generation_context(db.get_generation_context(gid),status='UPLOADING',retry_count=4)
        with patch.object(db,'update_generation_context',side_effect=sqlite3.OperationalError('busy')):
            self.service.run_once()
        self.assertEqual(db.get_generation_context(gid)['status'],'UPLOADING')
        self.service.run_once()
        self.assertEqual(db.get_generation_context(gid)['status'],'ERROR')
        self.assertEqual(self.tos.puts,[])

    def test_fourth_real_attempt_sql_failure_recovers_verified_object_without_reupload(self):
        _,gid=self.prepare(back=None); self.history(gid)
        before=db.update_generation_context(db.get_generation_context(gid),retry_count=3)
        update=db.update_generation_context
        def fail_after_claim(row,**changes):
            if row['retry_count']==4:
                raise sqlite3.OperationalError('completion unavailable')
            return update(row,**changes)
        with patch.object(db,'update_generation_context',side_effect=fail_after_claim):
            self.service.run_once()
        self.assertEqual(db.get_generation_context(gid)['status'],'UPLOADING')
        self.assertEqual(len(self.tos.puts),1)
        self.make_service().run_once()
        after=db.get_generation_context(gid)
        self.assertEqual(after['status'],'COMPLETED')
        self.assertEqual(len(self.tos.puts),1)
        for field in ('fashion_analysis_json','qwen_plan_json','executed_prompts_json','selection_json'):
            self.assertEqual(after[field],before[field])

    def test_transport_classifies_explicit_rejections_but_not_timeouts_or_5xx(self):
        from tos.exceptions import TosServerError
        storage = OriginalImageStorage(TosStorageConfig('dummy','dummy','dummy','dummy','dummy'))
        for status,code,expected in ((403,'AccessDenied',OriginalUploadRejected),
                                     (400,'InvalidArgument',OriginalUploadRejected),
                                     (503,'ServiceUnavailable',OriginalUploadUncertain),
                                     (408,'RequestTimeout',OriginalUploadUncertain)):
            error = TosServerError(SimpleNamespace(status=status,request_id='test',headers={}),
                                   'test',code,'host','resource')
            with self.subTest(status=status):
                storage._client = SimpleNamespace(put_object=lambda *a,**kw: (_ for _ in ()).throw(error))
                with self.assertRaises(expected): storage.put_image('key',b'bytes','image/png')
        storage._client = SimpleNamespace(put_object=lambda *a,**kw: (_ for _ in ()).throw(TimeoutError()))
        with self.assertRaises(OriginalUploadUncertain): storage.put_image('key',b'bytes','image/png')

    def test_rejected_put_clears_marker_and_retries_or_deletes(self):
        for retry in (False,True):
            with self.subTest(retry=retry):
                stage,gid = self.prepare(); self.history(gid)
                self.tos.put_hook = lambda: (_ for _ in ()).throw(OriginalUploadRejected('denied'))
                self.service.run_once()
                row = db.get_generation_context(gid)
                self.assertEqual(row['status'],'ERROR')
                self.assertEqual(row['last_error_code'],'PUT_REJECTED')
                self.assertIsNone(self.service.spool.read_manifest(stage)['put_pending'])
                self.tos.put_hook = None
                if retry:
                    db.update_generation_context(row,next_retry_at=0)
                    self.service.run_once()
                    self.assertEqual(db.get_generation_context(gid)['status'],'COMPLETED')
                self.service.delete(gid,self.user.id)
                self.assertIsNone(db.get_generation_context(gid))

    def test_exhausted_unknown_put_remains_protected(self):
        stage,gid = self.prepare(); self.history(gid)
        row = db.update_generation_context(db.get_generation_context(gid),status='UPLOADING',retry_count=4)
        m = self.service.spool.read_manifest(stage); m['put_pending']={'attempt':'old','role':'front'}
        self.service.spool.save_manifest(m)
        self.service.run_once()
        self.assertEqual(db.get_generation_context(gid)['last_error_code'],'PUT_OUTCOME_UNKNOWN')
        self.assertEqual(self.tos.puts,[])
        with self.assertRaises(db.GenerationDeleteConflict): self.service.delete(gid,self.user.id)

    def _block_initializers(self):
        release = threading.Event()
        started = [threading.Event(),threading.Event()]
        blockers = [self.service.executor.submit(lambda event=e:(event.set(),release.wait(10))) for e in started]
        for event in started: self.assertTrue(event.wait(2))
        return release,blockers

    def test_queued_initialization_registers_durably_and_later_recovers(self):
        release,blockers = self._block_initializers()
        try:
            stage = self.service.begin(self.user.id,fixtures.IMAGE,fixtures.IMAGE)
            gid = uuid4().hex
            row = self.service.register(stage,gid,self.user.id,'queued',fixtures.snapshot())
            self.assertFalse((self.service.spool.control(stage)/'manifest.json').exists())
            self.assertEqual(row['last_error_code'],'SPOOL_WAIT_TIMEOUT')
            self.assertIsNone(row['spool_ready_at'])
            self.assertEqual(json.loads(row['fashion_analysis_json']),fixtures.snapshot()['fashion_analysis'])
            self.history(gid); self.service.run_once()
            self.assertEqual(self.tos.puts,[])
        finally:
            release.set()
            for future in blockers: future.result(3)
        self.service.futures[stage].result(3)
        self.make_service().run_once()  # No in-memory registration or notification required.
        self.assertEqual(db.get_generation_context(gid)['status'],'COMPLETED')

    def test_publication_gate_does_not_drop_registration(self):
        stage = self.service.begin(self.user.id,fixtures.IMAGE,None)
        self.service.futures[stage].result(3)
        entered,release = threading.Event(),threading.Event()
        def hold():
            with self.service.spool.gate(stage):
                entered.set(); release.wait(5)
        with ThreadPoolExecutor(1) as pool:
            holder = pool.submit(hold); self.assertTrue(entered.wait(2))
            try:
                gid = uuid4().hex
                start = time.perf_counter()
                row = self.service.register(stage,gid,self.user.id,None,fixtures.snapshot())
                self.assertLess(time.perf_counter()-start,1)
                self.assertIsNotNone(row)
                self.history(gid)
            finally:
                release.set(); holder.result(3)
        self.service.run_once()
        self.assertEqual(db.get_generation_context(gid)['status'],'COMPLETED')

    def test_delete_before_initializer_starts_fences_late_publication(self):
        release,blockers = self._block_initializers()
        try:
            stage = self.service.begin(self.user.id,fixtures.IMAGE,None)
            gid = uuid4().hex
            self.service.register(stage,gid,self.user.id,None,fixtures.snapshot()); self.history(gid)
            with self.assertRaises(StageBusy): self.service.delete(gid,self.user.id)
            self.assertEqual(db.get_generation_context(gid)['status'],'DELETING')
        finally:
            release.set()
            for future in blockers: future.result(3)
        with self.assertRaises(ValueError): self.service.futures[stage].result(3)
        self.service.run_once(); self.service.run_once()
        self.assertIsNone(db.get_generation_context(gid))
        self.assertFalse(self.service.spool.control(stage).exists())
        self.assertEqual(self.tos.puts,[])

    def test_restart_before_initialization_can_delete_never_staged_record(self):
        stage,gid = uuid4().hex,uuid4().hex
        meta = self.service.spool.metadata(stage,self.user.id,{'front':fixtures.IMAGE,'back':None},'old')
        db.register_generation_context(gid,self.user.id,None,meta,fixtures.snapshot(),False)
        self.history(gid)
        directory=self.service.spool.control(stage)
        directory.mkdir(parents=True)
        (directory/'manifest.tmp').write_bytes(b'interrupted initialization')
        self.make_service().delete(gid,self.user.id)
        self.assertIsNone(db.get_generation_context(gid))
        self.assertFalse(self.service.spool.control(stage).exists())

    def test_uncommitted_registration_before_initialization_is_reclaimed_after_restart(self):
        stage,gid=uuid4().hex,uuid4().hex
        meta=self.service.spool.metadata(stage,self.user.id,{'front':fixtures.IMAGE,'back':None},'old')
        db.register_generation_context(gid,self.user.id,None,meta,fixtures.snapshot(),False)
        with db.context_connection() as c:
            c.execute("UPDATE generation_contexts SET created_at='2000-01-01T00:00:00Z' WHERE generation_id=?",(gid,))
        queued=fixtures.Future()
        self.service.futures[stage]=queued
        self.service.run_once()
        self.assertIsNotNone(db.get_generation_context(gid))
        queued.set_result(None)
        self.make_service().run_once()
        self.assertIsNone(db.get_generation_context(gid))
        self.assertEqual(self.tos.puts,[])

    def test_deleting_preflight_faults_preserve_keys_intent_and_error(self):
        for fault in ('parent','owner','key','manifest_missing','manifest_bad','intent','stage'):
            with self.subTest(fault=fault):
                stage,gid = self.prepare(); self.history(gid)
                row = db.update_generation_context(db.get_generation_context(gid),status='DELETING',
                    delete_requested_at=db.utc_now_text(),upload_attempt_id='old')
                with db.context_connection() as c:
                    if fault=='parent': c.execute('DELETE FROM generations WHERE generation_id=?',(gid,))
                    if fault=='owner': c.execute('UPDATE generations SET user_id=999 WHERE generation_id=?',(gid,))
                    if fault=='key': c.execute("UPDATE generation_contexts SET front_object_key='unsafe' WHERE generation_id=?",(gid,))
                    if fault=='intent': c.execute('UPDATE generation_contexts SET delete_requested_at=NULL WHERE generation_id=?',(gid,))
                    if fault=='stage': c.execute("UPDATE generation_contexts SET stage_id='../unsafe' WHERE generation_id=?",(gid,))
                path = self.service.spool.control(stage)/'manifest.json'
                if fault=='manifest_missing': path.unlink()
                if fault=='manifest_bad': path.write_text('{broken',encoding='utf-8')
                before = db.get_generation_context(gid)
                self.make_service().run_once()
                after = db.get_generation_context(gid)
                self.assertEqual(after['status'],'DELETE_ERROR')
                for name in ('front_object_key','back_object_key','delete_requested_at','upload_attempt_id'):
                    self.assertEqual(after[name],before[name])
                self.assertEqual(self.deleted,[])

    def test_deleting_error_write_failure_preserves_deleting_for_retry(self):
        stage,gid = self.prepare(); self.history(gid)
        db.update_generation_context(db.get_generation_context(gid),status='DELETING',delete_requested_at=db.utc_now_text())
        path = self.service.spool.control(stage)/'manifest.json'
        content = path.read_bytes(); path.write_text('{bad',encoding='utf-8')
        with patch.object(db,'update_generation_context',side_effect=sqlite3.OperationalError('busy')):
            self.service.run_once()
        self.assertEqual(db.get_generation_context(gid)['status'],'DELETING')
        path.write_bytes(content); self.service.run_once()
        self.assertIsNone(db.get_generation_context(gid))

    def test_terminal_controls_retire_without_repeated_writes_or_late_recreation(self):
        stage,gid = self.prepare(); self.history(gid)
        m = self.service.spool.read_manifest(stage)
        self.service.delete(gid,self.user.id)
        with patch.object(self.service.spool,'save_manifest',wraps=self.service.spool.save_manifest) as save:
            self.service.run_once(); self.service.run_once()
            save.assert_not_called()
        self.assertFalse(self.service.spool.control(stage).exists())
        with self.assertRaises(FileNotFoundError): self.service.spool.save_manifest(m)
        with self.assertRaises(FileNotFoundError): self.service.spool.write(stage,{'front':fixtures.IMAGE,'back':fixtures.IMAGE})
        with self.service.spool.gate(stage): pass  # Late lock waiter cannot recreate controls.
        self.assertFalse(self.service.spool.control(stage).exists())

    def test_control_retirement_waits_for_real_lock_holder(self):
        stage,gid = self.prepare(); self.history(gid); self.service.delete(gid,self.user.id)
        entered,release = threading.Event(),threading.Event()
        def hold():
            with self.service.spool.writer(stage): entered.set(); release.wait(5)
        with ThreadPoolExecutor(1) as pool:
            future=pool.submit(hold); self.assertTrue(entered.wait(2))
            try:
                self.service.run_once()
                self.assertTrue(self.service.spool.control(stage).exists())
            finally: release.set(); future.result(3)
        self.make_service().run_once()
        self.assertFalse(self.service.spool.control(stage).exists())

    def test_control_retirement_refuses_unknown_files_and_active_contexts(self):
        stage,gid = self.prepare(); self.history(gid)
        self.assertFalse(self.service.spool.retire(stage,db))
        self.service.delete(gid,self.user.id)
        extra = self.service.spool.control(stage)/'unexpected'
        extra.write_bytes(b'keep')
        self.service.run_once()
        self.assertEqual(extra.read_bytes(),b'keep')
        extra.unlink(); self.service.run_once()
        self.assertFalse(self.service.spool.control(stage).exists())

    def test_stale_scan_does_not_cancel_new_database_binding(self):
        stage=self.service.begin(self.user.id,fixtures.IMAGE,None)
        self.service.futures[stage].result(3)
        m=self.service.spool.read_manifest(stage); m['created']=0
        self.service.spool.save_manifest(m)
        gid=uuid4().hex
        self.service.register(stage,gid,self.user.id,None,fixtures.snapshot())
        self.service._sweep_unregistered([])
        self.assertFalse(self.service.spool.read_manifest(stage)['cancelled'])

    def test_retirement_crash_after_unlinks_is_cleaned_on_next_scan(self):
        stage,gid=self.prepare(); self.history(gid); self.service.delete(gid,self.user.id)
        directory=self.service.spool.control(stage)
        (directory/'manifest.tmp').write_bytes(b'old temporary metadata')
        original=type(directory).rmdir
        def fail(path):
            if path==directory: raise OSError('simulated crash before rmdir')
            return original(path)
        with patch.object(type(directory),'rmdir',new=fail):
            self.service.run_once()
        self.assertTrue(directory.exists())
        self.assertEqual(list(directory.iterdir()),[])
        self.make_service().run_once()
        self.assertFalse(directory.exists())

    def test_shutdown_keeps_service_lock_until_queued_writers_finish(self):
        self.service.start()
        release,blockers=self._block_initializers()
        successor=self.make_service()
        try:
            with ThreadPoolExecutor(1) as pool:
                stopped=pool.submit(self.service.stop)
                self.assertTrue(self.service.stop_event.wait(2))
                with self.assertRaises(StageBusy): successor.start()
                self.assertFalse(stopped.done())
                release.set()
                stopped.result(5)
            self.make_service().start()
        finally:
            release.set()
            for future in blockers: future.result(3)

    def test_both_entries_registration_latency_with_normal_and_blocked_spool(self):
        db.adjust_user_credits(self.user.id,200)
        sample_count = 20
        async def exercise():
            for asynchronous in (False,True):
                baseline = []
                for mode in ('baseline','normal','blocked_spool'):
                    durations=[]; stages=[]; blockers=[]; release=None
                    if mode=='blocked_spool': release,blockers=self._block_initializers()
                    try:
                        for _ in range(sample_count):
                            gid=uuid4().hex
                            payload=main._GenerationPayload(success=True,images=[f'https://example.invalid/{i}' for i in range(1,5)],marketing={'wechat_copy':'test'})
                            payload.context_snapshot=fixtures.snapshot()
                            urls=[f'/api/generated-images/{gid}_{i}.png' for i in range(1,5)]
                            with patch.object(main,'CONTEXT_SERVICE',None if mode=='baseline' else self.service), \
                                 patch.object(main,'_generate_product_assets',new=AsyncMock(return_value=payload)), \
                                 patch.object(main,'_persist_generated_images',new=AsyncMock(return_value=urls)), \
                                 patch.object(main,'_require_sufficient_disk_space'):
                                started=time.perf_counter()
                                if asynchronous:
                                    task=uuid4().hex
                                    with patch.object(main,'GENERATION_TASKS',{task:{}}):
                                        await main._run_generate_task(task,self.user.id,fixtures.IMAGE,None)
                                        self.assertEqual(main.GENERATION_TASKS[task]['status'],'success')
                                else:
                                    with patch.object(main,'_read_image',new=AsyncMock(return_value=fixtures.IMAGE)):
                                        result=await main.generate(front_image=object(),back_image=None,brand_mode='normal',current_user=self.user)
                                        self.assertTrue(result['success'])
                                durations.append(time.perf_counter()-started)
                            if mode!='baseline':
                                row=db.get_generation_context(gid); self.assertIsNotNone(row)
                                stages.append(row['stage_id'])
                                if mode=='blocked_spool':
                                    self.assertEqual(row['last_error_code'],'SPOOL_WAIT_TIMEOUT')
                                    self.assertIsNone(row['spool_ready_at'])
                        p95=sorted(durations)[math.ceil(.95*sample_count)-1]
                        if mode=='baseline': baseline=durations
                        extra=max(0,p95-sorted(baseline)[math.ceil(.95*sample_count)-1])
                        print('CONTEXT_LATENCY '+json.dumps(dict(entry='async' if asynchronous else 'sync',mode=mode,
                            samples=sample_count,p95_ms=round(p95*1000,3),extra_p95_ms=round(extra*1000,3))),flush=True)
                        if mode!='baseline': self.assertLess(extra,1)
                        self.assertEqual(self.tos.puts,[])
                    finally:
                        if release: release.set()
                        for future in blockers: future.result(3)
                        for stage in stages:
                            future=self.service.futures.get(stage)
                            if future: future.result(5)
                self.service.run_once()
                for row in db.list_generation_contexts(): self.assertEqual(row['status'],'COMPLETED')
                self.tos.puts.clear()
            self.assertEqual(db.get_user_by_id(self.user.id).remaining_credits,210-6*sample_count)
        asyncio.run(exercise())


if __name__=='__main__':
    unittest.main()
