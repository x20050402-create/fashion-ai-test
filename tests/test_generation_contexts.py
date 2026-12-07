"""Offline context lifecycle tests: temporary SQLite/volume and fake TOS only."""
import asyncio
import hashlib
import io
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor, Future
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch, AsyncMock
from uuid import uuid4

with patch('dotenv.load_dotenv'):
    from backend import main, database as db
from backend.context_worker import ContextService
from backend.context_spool import StageBusy
from backend.image_storage import OriginalImageStorage, TosStorageConfig, TosStorageError, OriginalUploadUncertain
from backend.ai.schemas import GenerationImageInput, FashionAnalysis
from backend.ai.providers.prompt_planner import PLAN_FIELDS
from backend.ai.footwear.selector import DEFAULT_SHOE


IMAGE = GenerationImageInput('front.png','image/png',b'original binary payload')


def snapshot():
    return dict(fashion_analysis=FashionAnalysis(*(['observed']*10),style_tags=['simple']).to_dict(),
        qwen_plan={k:k for k in PLAN_FIELDS},
        executed_prompts={str(i):dict(prompt=f'actual {i}',source='test') for i in range(1,5)},
        selection=dict(model={'model_id':'M001'},pose={'pose_id':'P001'},footwear=DEFAULT_SHOE.to_dict()))


class MemoryTos:
    def __init__(self):
        self.objects = {}; self.puts = []; self.fail_delete = False
        self.put_hook = None; self.corrupt = False
    def put_image(self,key,data,mime):
        if self.put_hook:
            self.put_hook()
        self.puts.append(key)
        self.objects[key] = b'x'*len(data) if self.corrupt else data
    def read_verified(self,key,size,sha):
        data = self.objects.get(key,b'')
        if len(data)!=size or hashlib.sha256(data).hexdigest()!=sha:
            raise TosStorageError('Mismatch')
        return data
    def delete_object_if_exists(self,key):
        if self.fail_delete:
            raise TosStorageError('Delete failed')
        self.objects.pop(key,None)


class ContextTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.env = patch.dict(os.environ,{'APP_DATABASE_PATH':str(self.root/'test.db'),
            'RAILWAY_VOLUME_MOUNT_PATH':str(self.root),'APP_ENV':'development'})
        self.env.start(); self.addCleanup(self.env.stop)
        class Closing(sqlite3.Connection):
            def __exit__(self,*args):
                try: return super().__exit__(*args)
                finally: self.close()
        def connect():
            c=sqlite3.connect(self.root/'test.db',factory=Closing); c.row_factory=sqlite3.Row; return c
        self.patch = patch.object(db,'get_connection',connect)
        self.patch.start(); self.addCleanup(self.patch.stop)
        db.init_db()
        self.user = db.create_user(username='owner',password_hash='dummy',remaining_credits=10)
        self.tos = MemoryTos(); self.deleted=[]
        self.service = self.make_service()

    def make_service(self):
        s = ContextService(self.root,lambda record:self.deleted.append(record.generation_id),lambda:self.tos)
        self.addCleanup(s.stop)
        return s

    def prepare(self,back=IMAGE,write=True):
        stage,gid=uuid4().hex,uuid4().hex
        images={'front':IMAGE,'back':back}
        self.service.spool.initialize(stage,self.user.id,images,self.service.epoch)
        if write: self.service.spool.write(stage,images)
        row=self.service.register(stage,gid,self.user.id,'task-'+gid,snapshot())
        self.assertIsNotNone(row)
        return stage,gid

    def history(self,gid):
        args={f'image_{i}_key':f'generated_images/{self.user.id}/{gid}/image_{i}.png' for i in range(1,5)}
        return db.create_generation_record_and_decrement_credit(generation_id=gid,user_id=self.user.id,
            xiaohongshu_titles='[]',xiaohongshu_content='',wechat_copy='copy',marketing_json='{}',**args)

    def test_success_snapshots_ownership_and_optional_back(self):
        stage,gid=self.prepare(back=None); self.history(gid)
        self.service.run_once()
        row=db.get_generation_context(gid)
        self.assertEqual(row['status'],'COMPLETED'); self.assertEqual(row['back_state'],'NOT_PROVIDED')
        self.assertEqual(json.loads(row['selection_json'])['footwear'],DEFAULT_SHOE.to_dict())
        self.assertEqual(self.service.read_original(gid,self.user.id,'front')[0],IMAGE.data)
        self.assertIsNone(db.get_context_for_user(gid,self.user.id+1))
        with self.assertRaises(ValueError): db.update_generation_context(row,fashion_analysis_json='{}')
        self.assertFalse(self.service.spool.directory(self.service.spool.read_manifest(stage)).exists())
        self.assertEqual(db.get_user_by_id(self.user.id).remaining_credits,9)

    def test_pending_never_uploads_without_history(self):
        _,gid=self.prepare(); self.service.run_once()
        self.assertEqual(self.tos.puts,[])
        self.assertEqual(db.get_generation_context(gid)['status'],'PENDING')

    def test_wait_timeout_late_write_recovers_without_notification(self):
        stage,gid=self.prepare(write=False); self.history(gid)
        self.assertEqual(db.get_generation_context(gid)['last_error_code'],'SPOOL_WAIT_TIMEOUT')
        self.service.spool.write(stage,{'front':IMAGE,'back':IMAGE})
        self.make_service().run_once()
        self.assertEqual(db.get_generation_context(gid)['status'],'COMPLETED')
        self.assertEqual(len(self.tos.puts),2)

    def test_writer_initialize_to_write_gap_is_not_integrity_failure(self):
        stage,gid=self.prepare(write=False); self.history(gid)
        queued=Future()
        self.service.futures[stage]=queued
        self.service.run_once()
        self.assertEqual(db.get_generation_context(gid)['last_error_code'],'SPOOL_WAIT_TIMEOUT')
        self.service.spool.write(stage,{'front':IMAGE,'back':IMAGE})
        queued.set_result(None)
        self.service.run_once()
        self.assertEqual(db.get_generation_context(gid)['status'],'COMPLETED')

    def test_restart_after_put_before_sql_does_not_reupload(self):
        stage,gid=self.prepare(); self.history(gid)
        row=db.get_generation_context(gid)
        row=db.update_generation_context(row,status='UPLOADING',worker_epoch='dead',upload_attempt_id=uuid4().hex)
        self.tos.objects[row['front_object_key']]=IMAGE.data
        self.make_service().run_once()
        self.assertEqual(db.get_generation_context(gid)['status'],'COMPLETED')
        self.assertEqual(self.tos.puts,[row['back_object_key']])

    def test_same_process_aborted_attempt_is_reclaimed_and_stale_update_rejected(self):
        _,gid=self.prepare(); self.history(gid)
        stale=db.update_generation_context(db.get_generation_context(gid),status='UPLOADING',
            worker_epoch=self.service.epoch,upload_attempt_id='old')
        self.service.run_once()
        self.assertEqual(db.get_generation_context(gid)['status'],'COMPLETED')
        with self.assertRaises(db.GenerationDeleteConflict): db.update_generation_context(stale,status='ERROR')

    def test_real_io_blocks_delete_and_second_worker(self):
        _,gid=self.prepare(); self.history(gid)
        started,release=threading.Event(),threading.Event()
        self.tos.put_hook=lambda:(started.set(),release.wait(5))
        with ThreadPoolExecutor(1) as pool:
            future=pool.submit(self.service.upload,gid)
            self.assertTrue(started.wait(3))
            try:
                with self.assertRaises(StageBusy): self.service.delete(gid,self.user.id)
                with self.assertRaises(StageBusy): self.make_service().upload(gid)
            finally: release.set()
            future.result(5)
        self.assertEqual(len(self.tos.puts),2)

    def test_delete_cancel_prevents_late_publication_and_recovers(self):
        stage,gid=self.prepare(write=False); self.history(gid)
        entered,release=threading.Event(),threading.Event()
        original=self.service.spool.verify
        def pause(path,meta):
            original(path,meta)
            if str(path).endswith('front.tmp'):
                entered.set(); release.wait(5)
        with patch.object(self.service.spool,'verify',side_effect=pause),ThreadPoolExecutor(1) as pool:
            future=pool.submit(self.service.spool.write,stage,{'front':IMAGE,'back':IMAGE})
            self.assertTrue(entered.wait(3))
            try:
                with self.assertRaises(StageBusy): self.service.delete(gid,self.user.id)
                self.assertEqual(db.get_generation_context(gid)['status'],'DELETING')
            finally: release.set()
            with self.assertRaises(ValueError): future.result(5)
        self.make_service().run_once()
        self.assertIsNone(db.get_generation_context(gid)); self.assertIsNone(db.get_generation_for_user(gid,self.user.id))
        self.assertEqual(self.tos.puts,[])
        self.assertFalse(self.service.spool.directory(self.service.spool.read_manifest(stage)).exists())

    def test_delete_error_keeps_keys_retry_and_credits(self):
        _,gid=self.prepare(); self.history(gid); self.service.run_once()
        before=db.get_generation_context(gid)
        self.tos.fail_delete=True
        with self.assertRaises(TosStorageError): self.service.delete(gid,self.user.id)
        self.assertEqual(db.get_generation_context(gid)['status'],'DELETE_ERROR')
        self.assertEqual(db.get_generation_context(gid)['front_object_key'],before['front_object_key'])
        self.tos.fail_delete=False; self.service.delete(gid,self.user.id)
        self.assertIsNone(db.get_generation_context(gid)); self.assertEqual(self.tos.objects,{})
        self.assertEqual(db.get_user_by_id(self.user.id).remaining_credits,9)

    def test_account_delete_and_registration_both_orders(self):
        _,gid=self.prepare()
        with self.assertRaises(db.GenerationDeleteConflict): db.delete_user(self.user.id)
        stage=uuid4().hex
        other=db.create_user(username='other',password_hash='dummy')
        self.service.spool.initialize(stage,other.id,{'front':IMAGE,'back':None},self.service.epoch)
        self.assertTrue(db.delete_user(other.id))
        self.assertIsNone(self.service.register(stage,uuid4().hex,other.id,None,snapshot()))
        self.assertEqual(len(db.list_generation_contexts()),1)

    def test_sha_mismatch_never_completes_and_unknown_put_stays_protected(self):
        _,gid=self.prepare(); self.history(gid); self.tos.corrupt=True
        self.service.run_once()
        self.assertEqual(db.get_generation_context(gid)['status'],'ERROR')
        row=db.update_generation_context(db.get_generation_context(gid),next_retry_at=0)
        self.tos.put_hook=lambda: (_ for _ in ()).throw(OriginalUploadUncertain('unknown'))
        self.service.run_once()
        self.assertEqual(db.get_generation_context(gid)['status'],'UPLOADING')
        with self.assertRaises(db.GenerationDeleteConflict): self.service.delete(gid,self.user.id)

    def test_verified_transport_reads_bytes_not_head_or_etag(self):
        client=OriginalImageStorage(TosStorageConfig('dummy','dummy','dummy','dummy','dummy'))
        client._client=SimpleNamespace(get_object=lambda *a:io.BytesIO(b'x'*len(IMAGE.data)))
        sha=hashlib.sha256(IMAGE.data).hexdigest()
        with self.assertRaises(TosStorageError): client.read_verified('key',len(IMAGE.data),sha)
        client._client=SimpleNamespace(get_object=lambda *a:io.BytesIO(IMAGE.data))
        self.assertEqual(client.read_verified('key',len(IMAGE.data),sha),IMAGE.data)

    def test_started_service_shutdown_and_singleton_lock(self):
        self.service.start()
        other=self.make_service()
        with self.assertRaises(StageBusy): other.start()
        self.service.stop()

    def test_process_exit_releases_upload_lock_and_recovery_runs(self):
        stage,gid=self.prepare(); self.history(gid)
        db.update_generation_context(db.get_generation_context(gid),status='UPLOADING',worker_epoch='previous-process',upload_attempt_id='previous')
        code="import sys; from backend.context_spool import ContextSpool; s=ContextSpool(sys.argv[1]);\nwith s.operation(sys.argv[2]):\n print('locked',flush=True); sys.stdin.read()"
        child=subprocess.Popen([sys.executable,'-B','-c',code,str(self.root),stage],stdin=subprocess.PIPE,stdout=subprocess.PIPE,text=True)
        try:
            self.assertEqual(child.stdout.readline().strip(),'locked')
            with self.assertRaises(StageBusy): self.service.upload(gid)
            child.terminate(); child.wait(timeout=5)
            self.make_service().run_once()
            self.assertEqual(db.get_generation_context(gid)['status'],'COMPLETED')
        finally:
            if child.poll() is None: child.kill(); child.wait()
            child.stdin.close(); child.stdout.close()

    def test_concurrent_account_delete_registration_cannot_orphan_row(self):
        stage=uuid4().hex
        m=self.service.spool.initialize(stage,self.user.id,{'front':IMAGE,'back':None},self.service.epoch)
        barrier=threading.Barrier(2)
        def register():
            barrier.wait()
            try: db.register_generation_context(uuid4().hex,self.user.id,None,m,snapshot(),False)
            except db.GenerationDeleteConflict: pass
        def remove():
            barrier.wait()
            try: db.delete_user(self.user.id)
            except db.GenerationDeleteConflict: pass
        with ThreadPoolExecutor(2) as pool:
            a=pool.submit(register); b=pool.submit(remove); a.result(); b.result()
        if db.get_user_by_id(self.user.id) is None:
            self.assertEqual(db.list_generation_contexts(),[])
        else:
            self.assertEqual(len(db.list_generation_contexts()),1)

    def test_delete_sql_failure_keeps_recovery_records(self):
        _,gid=self.prepare(); self.history(gid); self.service.run_once()
        with patch.object(db,'delete_generation_for_user',side_effect=sqlite3.OperationalError('commit failed')):
            with self.assertRaises(sqlite3.OperationalError): self.service.delete(gid,self.user.id)
        self.assertEqual(db.get_generation_context(gid)['status'],'DELETE_ERROR')
        self.assertIsNotNone(db.get_generation_for_user(gid,self.user.id))
        self.service.delete(gid,self.user.id)
        self.assertIsNone(db.get_generation_context(gid))

    def test_delete_intent_before_cancel_recovers_after_restart(self):
        stage,gid=self.prepare(); self.history(gid)
        row=db.get_generation_context(gid)
        db.update_generation_context(row,status='DELETING',delete_requested_at=db.utc_now_text(),worker_epoch='dead',upload_attempt_id='dead')
        self.make_service().run_once()
        self.assertIsNone(db.get_generation_context(gid)); self.assertEqual(self.tos.puts,[])

    def test_cross_owner_and_unsafe_keys_do_not_delete(self):
        _,gid=self.prepare(); self.history(gid)
        with self.assertRaises(db.GenerationDeleteConflict): self.service.delete(gid,self.user.id+1)
        with db.context_connection() as c:
            c.execute("UPDATE generation_contexts SET front_object_key='original_images/999/foreign/front.png' WHERE generation_id=?",(gid,))
        with self.assertRaises(ValueError): self.service.delete(gid,self.user.id)
        self.assertEqual(self.deleted,[])

    def test_tampered_spool_never_puts(self):
        stage,gid=self.prepare(write=False); self.history(gid)
        directory=self.service.spool.directory(self.service.spool.read_manifest(stage))
        (directory/'front.tmp').write_bytes(b'wrong')
        self.service.run_once()
        self.assertEqual(db.get_generation_context(gid)['last_error_code'],'SPOOL_INTEGRITY_ERROR')
        self.assertEqual(self.tos.puts,[])

    def test_both_generation_entries_keep_api_credit_and_internal_snapshots(self):
        from tests.test_v2_backend_integration import make_provider
        from tests.test_direct_generation import REQUEST
        async def exercise():
            for asynchronous in (True,False):
                gid=uuid4().hex
                provider=make_provider(SimpleNamespace(generate_image=AsyncMock(return_value='https://example.invalid/image')))
                urls=[f'/api/generated-images/{gid}_{i}.png' for i in range(1,5)]
                with patch.object(main,'CONTEXT_SERVICE',self.service), \
                     patch.object(main,'AI_ORCHESTRATOR',provider), \
                     patch.object(main,'_require_sufficient_disk_space'), \
                     patch.object(main,'_persist_generated_images',new=AsyncMock(return_value=urls)):
                    if asynchronous:
                        task=uuid4().hex
                        with patch.object(main,'GENERATION_TASKS',{task:{}}):
                            await main._run_generate_task(task,self.user.id,REQUEST.front_image,REQUEST.back_image)
                            result=main.GENERATION_TASKS[task]['result']
                            self.assertEqual(main.GENERATION_TASKS[task]['status'],'success')
                    else:
                        with patch.object(main,'_read_image',new=AsyncMock(side_effect=[REQUEST.front_image,REQUEST.back_image])):
                            result=await main.generate(front_image=object(),back_image=object(),brand_mode='normal',current_user=self.user)
                    self.assertEqual(result['generation_id'],gid)
                    self.assertNotIn('generation_context',result)
                    self.assertNotIn('provider_metadata',result)
                    self.assertEqual(self.tos.puts,[])
                    row=db.get_generation_context(gid)
                    self.assertEqual(row['task_id'],task if asynchronous else None)
                    prompts=json.loads(row['executed_prompts_json'])
                    selection=json.loads(row['selection_json'])
                    from tests.test_direct_generation import MODEL
                    for key in ('model_id','model_name','body_type','hairstyle','hair_color','model_profile','model_prompt'):
                        self.assertEqual(selection['model'][key],getattr(MODEL,key))
                    self.assertTrue(selection['pose']['pose_prompt'])
                    self.assertTrue(selection['footwear']['shoe_id'])
                    self.assertEqual(json.loads(row['qwen_plan_json']),provider.planner.plan.return_value)
                    for i,call in enumerate(provider.images.image_provider.generate_image.call_args_list,1):
                        self.assertEqual(prompts[str(i)]['prompt'],call.args[0])
            self.assertEqual(db.get_user_by_id(self.user.id).remaining_credits,8)
        asyncio.run(exercise())

    def test_metadata_registration_failure_does_not_fail_generation(self):
        from tests.test_v2_backend_integration import make_provider
        from tests.test_direct_generation import REQUEST
        async def exercise():
            gid=uuid4().hex
            provider=make_provider(SimpleNamespace(generate_image=AsyncMock(return_value='https://example.invalid/image')))
            with patch.object(main,'CONTEXT_SERVICE',self.service), \
                 patch.object(main,'AI_ORCHESTRATOR',provider), \
                 patch.object(main,'_require_sufficient_disk_space'), \
                 patch.object(main,'_persist_generated_images',new=AsyncMock(return_value=[f'/api/generated-images/{gid}_{i}.png' for i in range(1,5)])), \
                 patch.object(db,'register_generation_context',side_effect=sqlite3.OperationalError('injected')), \
                 patch.object(main,'GENERATION_TASKS',{'test':{}}):
                await main._run_generate_task('test',self.user.id,REQUEST.front_image,None)
                self.assertEqual(main.GENERATION_TASKS['test']['status'],'success')
                self.assertIsNone(db.get_generation_context(gid))
                self.assertEqual(db.get_user_by_id(self.user.id).remaining_credits,9)
                self.assertEqual(self.tos.puts,[])
        asyncio.run(exercise())


if __name__=='__main__':
    unittest.main()
