"""SQLite-driven original-image persistence, independent of generation/credits.

All SDK calls in an attempt run synchronously under its OS operation lock. A
cancelled async caller cannot release that lock while a transport thread is alive.
"""
import json
import logging
import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

from . import database as db
from .context_spool import ContextSpool, StageBusy, file_lock
from .image_storage import (OriginalImageStorage, OriginalUploadUncertain,
                            OriginalUploadRejected, build_original_object_key)

logger = logging.getLogger(__name__)


class ContextService:
    def __init__(self, root, delete_generated, storage_factory=OriginalImageStorage):
        self.spool = ContextSpool(root)
        self.delete_generated = delete_generated
        self.storage_factory = storage_factory
        self.epoch = uuid4().hex
        self.executor = ThreadPoolExecutor(max_workers=2,thread_name_prefix='original-spool')
        self.futures = {}
        self.stage_metadata = {}
        self.future_lock = threading.Lock()
        self.stop_event, self.wake = threading.Event(), threading.Event()
        self.thread = None
        self.started = threading.Event()
        self.start_error = None

    def start(self):
        self.thread = threading.Thread(target=self._owned_loop,daemon=True,name='original-contexts')
        self.thread.start()
        self.started.wait()
        if self.start_error:
            raise self.start_error

    def _owned_loop(self):
        try:
            with file_lock(self.spool.root/'context_spool_control'/'service.lock'):
                self.started.set()
                try:
                    self._loop()
                finally:
                    # A successor must not recover/delete while this service has
                    # queued initializers which have not acquired writer.lock yet.
                    self.executor.shutdown(wait=True)
        except Exception as exc:
            self.start_error = exc
            self.started.set()

    def stop(self):
        self.stop_event.set(); self.wake.set()
        if self.thread:
            self.thread.join()  # Never abandon an in-flight PUT and release its lock.
        self.executor.shutdown(wait=True)

    def begin(self,user_id,front,back):
        stage_id = uuid4().hex
        images = {'front':front,'back':back}
        metadata = self.spool.metadata(stage_id,user_id,images,self.epoch)
        with self.future_lock:
            self.stage_metadata[stage_id] = metadata
        def prepare():
            self.spool.initialize(stage_id,user_id,images,self.epoch)
            self.spool.write(stage_id,images)
            metadata['ready'] = True  # Only after fsync, verification and publication.
        future = self.executor.submit(prepare)
        with self.future_lock:
            self.futures[stage_id] = future
        future.add_done_callback(lambda _: self.wake.set())
        return stage_id

    def register(self, stage_id, generation_id, user_id, task_id, snapshot):
        try:
            with self.future_lock:
                m = self.stage_metadata.get(stage_id)
            if m is None:
                # Recovery/tests may register an already durable stage. The HTTP
                # path always has metadata and performs no filesystem I/O here.
                m = self.spool.read_manifest(stage_id)
            if m['cancelled'] or m['user_id'] != user_id:
                raise ValueError('Stage cancelled.')
            # This UNIQUE stage binding is committed before success history. All
            # publication checks consult it under the stage gate, even if the
            # file writer has not created/bound its manifest yet.
            row = db.register_generation_context(generation_id,user_id,task_id,m,snapshot,bool(m['ready']))
            with self.future_lock:
                self.stage_metadata.pop(stage_id,None)
            return row
        except Exception:
            logger.warning('Context registration unavailable: generation_id=%s',generation_id)
            self.abandon(stage_id)
            return None

    def abandon(self, stage_id):
        # Cleanup waits on the real Future, not on an asyncio wrapper.
        def cleanup(_=None):
            try:
                self.spool.cleanup(stage_id)
            except Exception:
                logger.warning('Context stage cleanup deferred: stage_id=%s',stage_id)
        with self.future_lock:
            self.stage_metadata.pop(stage_id,None)
            future = self.futures.get(stage_id)
        if future and not future.done():
            future.add_done_callback(cleanup)
        else:
            self.executor.submit(cleanup)

    def _loop(self):
        while not self.stop_event.is_set():
            try:
                self.run_once()
            except Exception:
                logger.warning('Context scan deferred.')
            self.wake.wait(2); self.wake.clear()

    def run_once(self):
        rows = db.list_generation_contexts()
        for row in rows:
            try:
                if row['status'] == 'DELETING':
                    self.delete(row['generation_id'],row['user_id'],resume=True)
                    continue
                if row['status'] == 'DELETE_ERROR':
                    continue
                generation = db.get_generation_for_user(row['generation_id'],row['user_id'])
                if not generation:
                    # Only discard pre-registration after a generous grace period.
                    from datetime import datetime, timezone
                    age = (datetime.now(timezone.utc)-datetime.fromisoformat(row['created_at'].replace('Z','+00:00'))).total_seconds()
                    if age > 3600:
                        with self.spool.operation(row['stage_id']):
                            with self.future_lock:
                                future = self.futures.get(row['stage_id'])
                            if future is not None and not future.done():
                                raise StageBusy('Original initializer still queued or running.')
                            try:
                                self.spool.cleanup(row['stage_id'])
                            except FileNotFoundError:
                                # Crash after DB pre-registration, before the
                                # initializer ever created a manifest or data.
                                self.spool.cleanup_uninitialized(row)
                            db.discard_uncommitted_context(row)
                    continue
                if db.get_user_by_id(row['user_id']) is None:
                    continue
                if row['status'] == 'COMPLETED':
                    self.spool.cleanup(row['stage_id'],cancel=False)
                    continue
                if row['status'] == 'ERROR' and row['last_error_code'] == 'SPOOL_WAIT_TIMEOUT':
                    self._ready(row)
                    row = db.get_generation_context(row['generation_id'])
                if (row['spool_ready_at'] and row['last_error_code'] != 'PUT_OUTCOME_UNKNOWN'
                        and (row['status']=='UPLOADING' or
                             (row['status'] in ('PENDING','PARTIAL','ERROR')
                              and row['next_retry_at'] <= time.time() and row['retry_count'] < 4))):
                    self.upload(row['generation_id'])
            except (StageBusy,db.GenerationDeleteConflict):
                pass
            except Exception:
                logger.warning('Context recovery deferred: generation_id=%s',row['generation_id'])
        self._sweep_unregistered(rows)
        with self.future_lock:
            self.futures = {k:v for k,v in self.futures.items() if not v.done()}

    def _sweep_unregistered(self, rows):
        referenced = {r['stage_id'] for r in rows}
        for directory in self.spool.controls.glob('*'):
            if not directory.is_dir():
                continue
            stage_id = directory.name
            if stage_id in referenced:
                continue
            try:
                with self.future_lock:
                    future = self.futures.get(stage_id)
                    if stage_id in self.stage_metadata or (future and not future.done()):
                        continue
                try:
                    m = self.spool.read_manifest(stage_id)
                except FileNotFoundError:
                    self.spool.retire_empty(stage_id,db)
                    continue
                if m['cancelled'] or time.time()-m['created'] > 3600:
                    # A newly registered row must not be swept using an old scan.
                    with self.spool.gate(stage_id):
                        m = self.spool.read_manifest(stage_id)
                        if db.get_context_for_stage(stage_id):
                            continue
                        self.spool.cancel(stage_id)
                    self.spool.cleanup(stage_id)
                    self.spool.retire(stage_id,db)
            except Exception:
                continue

    def _ready(self,row):
        with self.future_lock:
            future = self.futures.get(row['stage_id'])
        if future is not None and not future.done():
            # Includes the gap between initialize() releasing writer.lock and
            # write() taking it, as well as work queued in the executor.
            raise StageBusy('Original writer has not finished.')
        try:
            self.spool.recover_ready(row['stage_id'])
        except StageBusy:
            raise
        except (ValueError,FileNotFoundError):
            db.update_generation_context(row,last_error_code='SPOOL_INTEGRITY_ERROR')
            return
        with self.spool.gate(row['stage_id']):
            m = self.spool.read_manifest(row['stage_id'])
            self.spool.allow_publish(m,db)
            self.spool.verify_all(m)
            db.update_generation_context(row,status='PENDING',spool_ready_at=db.utc_now_text(),last_error_code=None)

    def validate(self,row):
        for role in ('front','back'):
            key = row[role+'_object_key']
            if role == 'back' and row['back_state'] == 'NOT_PROVIDED':
                if key is not None:
                    raise ValueError('Unexpected back key.')
                continue
            if key != build_original_object_key(row['user_id'],row['generation_id'],role,row[role+'_format']):
                raise ValueError('Unsafe original key.')

    def _snapshot_complete(self,row):
        try:
            from .ai.schemas import FashionAnalysis
            from .ai.providers.prompt_planner import parse_plan
            FashionAnalysis.from_dict(json.loads(row['fashion_analysis_json']))
            parse_plan(row['qwen_plan_json'])
            prompts = json.loads(row['executed_prompts_json'])
            selection = json.loads(row['selection_json'])
            return (set(prompts)=={'1','2','3','4'} and all(prompts[k]['prompt'] for k in prompts)
                    and selection['model']['model_id'] and selection['pose']['pose_id']
                    and (selection.get('brand_mode') != 'baixiaot' or selection.get('brand_image4_pose',{}).get('pose_id'))
                    and all(selection['footwear'].get(k) for k in
                            ('shoe_id','shoe_name','shoe_type','shoe_color','shoe_prompt','shoe_lock')))
        except (TypeError,ValueError,KeyError):
            return False

    def upload(self,generation_id):
        original = db.get_generation_context(generation_id)
        with self.spool.operation(original['stage_id']):
            row = db.get_context_for_user(generation_id,original['user_id'])
            if not row or row['status'] not in ('PENDING','ERROR','PARTIAL','UPLOADING') or row['delete_requested_at']:
                return
            if not row['spool_ready_at'] or row['last_error_code'] == 'PUT_OUTCOME_UNKNOWN':
                return
            with self.spool.gate(row['stage_id']):
                manifest = self.spool.read_manifest(row['stage_id'])
                if manifest.get('put_pending'):
                    db.update_generation_context(row,status='UPLOADING',last_error_code='PUT_OUTCOME_UNKNOWN')
                    return
                self.spool.allow_publish(manifest,db)
                if manifest.get('generation_id') != row['generation_id']:
                    raise ValueError('Spool binding mismatch.')
                # Sync the file copy of the authoritative database binding.
                self.spool.save_manifest(manifest)
            self.validate(row)
            # Acquiring operation.lock proves the previous synchronous SDK executor
            # has exited, even when its Python job died but the service stayed alive.
            reconcile_only = row['retry_count'] >= 4
            if reconcile_only and row['status'] != 'UPLOADING':
                return
            row = db.update_generation_context(row,status='UPLOADING',upload_attempt_id=uuid4().hex,
                worker_epoch=self.epoch,heartbeat_at=db.utc_now_text(),
                retry_count=row['retry_count'] if reconcile_only else row['retry_count']+1)
            storage = None
            role = None
            try:
                storage = self.storage_factory()
                if hasattr(storage,'prepare'):
                    storage.prepare()
                m = self.spool.read_manifest(row['stage_id'])
                if m['user_id'] != row['user_id'] or m['generation_id'] != row['generation_id']:
                    raise ValueError('Spool binding mismatch.')
                for role in ('front','back'):
                    if row[role+'_state'] == 'NOT_PROVIDED':
                        continue
                    key, size, sha = (row[role+'_'+x] for x in ('object_key','bytes','sha256'))
                    try:
                        storage.read_verified(key,size,sha)
                    except Exception:
                        if reconcile_only:
                            row = db.update_generation_context(row,**{role+'_state':'ERROR'})
                            continue  # GET every supplied role; never start another PUT.
                        with self.spool.gate(row['stage_id']):
                            self.spool.allow_publish(m,db)
                            if any(m['images'][role][k] != row[role+'_'+k] for k in ('bytes','sha256','mime','format')):
                                raise ValueError('Spool metadata mismatch.')
                            self.spool.verify_all(m)
                            path = self.spool.directory(m)/role
                            data = path.read_bytes()
                            m['put_pending'] = {'role':role,'attempt':row['upload_attempt_id']}
                            self.spool.save_manifest(m)
                        try:
                            storage.put_image(key,data,row[role+'_mime'])
                        except OriginalUploadRejected:
                            with self.spool.gate(row['stage_id']):
                                m['put_pending'] = None
                                self.spool.save_manifest(m)
                            raise
                        with self.spool.gate(row['stage_id']):
                            m['put_pending'] = None
                            self.spool.save_manifest(m)
                        storage.read_verified(key,size,sha)
                    row = db.update_generation_context(row,**{role+'_state':'COMPLETED','heartbeat_at':db.utc_now_text()})
                images_complete = all(row[r+'_state'] in ('COMPLETED','NOT_PROVIDED') for r in ('front','back'))
                complete = images_complete and self._snapshot_complete(row)
                partial = any(row[r+'_state']=='COMPLETED' for r in ('front','back'))
                row = db.update_generation_context(row,status='COMPLETED' if complete else ('PARTIAL' if partial else 'ERROR'),
                    last_error_code=None if complete else ('SNAPSHOT_MISSING' if images_complete else 'RETRY_EXHAUSTED'),
                    next_retry_at=0 if complete else float('inf'))
                if complete:
                    self.spool.cleanup(row['stage_id'],cancel=False)
            except OriginalUploadUncertain:
                changes = {role+'_state':'ERROR'} if role else {}
                db.update_generation_context(row,last_error_code='PUT_OUTCOME_UNKNOWN',**changes)
            except Exception as exc:
                # If SQL failed after PUT, leave enough state for full GET reconciliation.
                current = db.get_generation_context(generation_id)
                if current and current['upload_attempt_id'] == row['upload_attempt_id']:
                    partial = any(current[r+'_state']=='COMPLETED' for r in ('front','back'))
                    changes = {role+'_state':'ERROR'} if role and current[role+'_state'] != 'COMPLETED' else {}
                    db.update_generation_context(current,status='PARTIAL' if partial else 'ERROR',
                        last_error_code='PUT_REJECTED' if isinstance(exc,OriginalUploadRejected) else 'UPLOAD_OR_VERIFY_FAILED',
                        next_retry_at=time.time()+min(300,2**current['retry_count']),**changes)
            finally:
                if storage and hasattr(storage,'close'):
                    storage.close()

    def _deletion_error(self, row, code):
        if row and row['status'] == 'DELETING':
            try:
                db.update_generation_context(row,status='DELETE_ERROR',last_error_code=code)
            except Exception:
                # A database outage must preserve the durable deletion intent.
                logger.warning('Deletion error persistence deferred: generation_id=%s',row['generation_id'])

    def delete(self,generation_id,user_id,resume=False,progress=None):
        row = db.get_generation_context(generation_id)
        if not row or row['user_id'] != user_id:
            raise db.GenerationDeleteConflict('Missing deletion context.')
        try:
            self.spool.control(row['stage_id'])
        except ValueError:
            if resume:
                self._deletion_error(row,'DELETE_INVALID_STAGE')
            raise
        with self.spool.operation(row['stage_id']):
            try:
                return self._delete_locked(generation_id,user_id,resume,progress)
            except StageBusy:
                raise  # Writer still alive: supervisor must resume DELETING.
            except Exception:
                current = db.get_generation_context(generation_id)
                if current and current['user_id']==user_id:
                    self._deletion_error(current,'DELETE_RECOVERY_FAILED' if resume else 'DELETE_FAILED')
                raise

    def _delete_locked(self,generation_id,user_id,resume,progress):
        generation = db.get_generation_for_user(generation_id,user_id)
        if not generation:
            raise db.GenerationDeleteConflict('Missing deletion history.')
        for index in range(1,5):
            if not re.fullmatch(rf'generated_images/{user_id}/{generation_id}/image_{index}\.(jpg|png|webp|gif)',
                                getattr(generation,f'image_{index}_key')):
                raise ValueError('Unsafe generated image key.')
        row = db.get_generation_context(generation_id)
        with self.spool.gate(row['stage_id']):
            row = db.get_generation_context(generation_id)
            self.validate(row)
            with self.future_lock:
                future = self.futures.get(row['stage_id'])
            writing = future is not None and not future.done()
            try:
                manifest = self.spool.read_manifest(row['stage_id'])
            except FileNotFoundError:
                manifest = None
                # A queued initializer can have a durable DB binding but no files.
                # Missing control for a previously ready stage is an actual fault.
                if row['spool_ready_at'] or self.spool.directory(row).exists():
                    raise
            if row['status']=='UPLOADING' or (manifest and manifest.get('put_pending')):
                raise db.GenerationDeleteConflict('Original upload still active or unresolved.')
            if row['status']=='DELETING' and not resume:
                raise db.GenerationDeleteConflict('Deletion is being recovered.')
            if resume and (row['status']!='DELETING' or not row['delete_requested_at']):
                raise db.GenerationDeleteConflict('No persisted deletion intent.')
            row = db.update_generation_context(row,status='DELETING',delete_requested_at=row['delete_requested_at'] or db.utc_now_text(),
                upload_attempt_id=uuid4().hex,worker_epoch=self.epoch)
            if manifest:
                self.spool.cancel(row['stage_id'])
            if writing:
                raise StageBusy('Original writer has not finished.')
        storage = None
        try:
            if manifest:
                self.spool.cleanup(row['stage_id'])
            else:
                self.spool.cleanup_uninitialized(row)
            if progress is not None:
                progress['deleted'] = True
            storage = self.storage_factory()
            for role in ('front','back'):
                if row[role+'_object_key']:
                    storage.delete_object_if_exists(row[role+'_object_key'])
            return db.delete_generation_for_user(generation,self.delete_generated,
                                                 context_attempt=row['upload_attempt_id'])
        finally:
            if storage and hasattr(storage,'close'):
                storage.close()

    def read_original(self,generation_id,user_id,role):
        if role not in ('front','back'):
            raise ValueError('Invalid role.')
        row = db.get_context_for_user(generation_id,user_id)
        if not row or row[role+'_state']!='COMPLETED' or row['delete_requested_at']:
            raise FileNotFoundError('Original unavailable.')
        self.validate(row)
        storage = self.storage_factory()
        try:
            return storage.read_verified(row[role+'_object_key'],row[role+'_bytes'],row[role+'_sha256']),row[role+'_mime']
        finally:
            if hasattr(storage,'close'):
                storage.close()
