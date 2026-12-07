"""Durable temporary originals. Publication and deletion share a stage gate.

Lock files are never unlinked: replacing an inode while a waiter holds it breaks locking.
"""
import hashlib
import json
import os
import re
import threading
import time
from contextlib import contextmanager
from pathlib import Path


class StageBusy(RuntimeError):
    pass


_mutexes = {}
_mutex_guard = threading.Lock()


def sync_directory(path):
    if os.name != 'nt':  # Railway/Linux: fsync the rename's parent directory.
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


@contextmanager
def file_lock(path, blocking=False):
    path = Path(path)
    path.parent.mkdir(parents=True,exist_ok=True)
    if path.is_symlink():
        raise ValueError('Unsafe lock path.')
    with _mutex_guard:
        mutex = _mutexes.setdefault(str(path.resolve()),threading.RLock())
    if not mutex.acquire(blocking=blocking):
        raise StageBusy('Stage operation still running.')
    stream = None
    locked = False
    try:
        stream = open(path,'a+b')
        if stream.tell() == 0:
            stream.write(b'0'); stream.flush()
        stream.seek(0)
        try:
            if os.name == 'nt':
                import msvcrt
                msvcrt.locking(stream.fileno(),msvcrt.LK_LOCK if blocking else msvcrt.LK_NBLCK,1)
            else:
                import fcntl
                fcntl.flock(stream.fileno(),fcntl.LOCK_EX | (0 if blocking else fcntl.LOCK_NB))
            locked = True
        except OSError as exc:
            raise StageBusy('Stage operation still running.') from exc
        yield
    finally:
        if locked:
            stream.seek(0)
            if os.name == 'nt':
                import msvcrt
                msvcrt.locking(stream.fileno(),msvcrt.LK_UNLCK,1)
            else:
                import fcntl
                fcntl.flock(stream.fileno(),fcntl.LOCK_UN)
        if stream:
            stream.close()
        mutex.release()


class ContextSpool:
    def __init__(self, root):
        self.root = Path(root).resolve()
        self.controls = self.root / 'context_spool_control'
        self.data = self.root / 'context_spool'

    def checked(self, path):
        path = Path(path)
        if not path.resolve().is_relative_to(self.root):
            raise ValueError('Spool path escapes root.')
        for node in (path,*path.parents):
            if node == self.root:
                break
            if node.is_symlink():
                raise ValueError('Spool symlink rejected.')
        return path

    def control(self, stage_id):
        if not re.fullmatch('[0-9a-f]{32}',stage_id):
            raise ValueError('Invalid stage ID.')
        return self.checked(self.controls / stage_id)

    def directory(self, manifest):
        user_id = int(manifest['user_id'])
        if user_id <= 0:
            raise ValueError('Invalid user ID.')
        self.control(manifest['stage_id'])
        return self.checked(self.data / str(user_id) / manifest['stage_id'])

    def gate(self, stage_id, blocking=False):
        return self._lock(stage_id,'gate',blocking)

    def writer(self, stage_id, blocking=False):
        return self._lock(stage_id,'writer',blocking)

    def operation(self, stage_id, blocking=False):
        return self._lock(stage_id,'operation',blocking)

    def _lock(self, stage_id, kind, blocking):
        self.control(stage_id)  # Validate identity, without recreating its directory.
        # Bounded stable lock inodes outlive stages, including late waiters. A
        # collision only causes a retry; no per-stage lock is removed while held.
        bucket = int(stage_id[:8],16) % 64
        path = self.checked(self.root/'context_spool_locks'/f'{kind}-{bucket}.lock')
        return file_lock(path,blocking)

    def read_manifest(self, stage_id):
        return json.loads(self.checked(self.control(stage_id)/'manifest.json').read_text(encoding='utf-8'))

    def save_manifest(self, manifest):
        directory = self.control(manifest['stage_id'])
        # Only initialize may create a stage. Late callbacks must fail closed.
        temporary = self.checked(directory/'manifest.tmp')
        with open(temporary,'wb') as f:
            f.write(json.dumps(manifest,ensure_ascii=False).encode()); f.flush(); os.fsync(f.fileno())
        os.replace(temporary,self.checked(directory/'manifest.json'))
        sync_directory(directory)

    @staticmethod
    def metadata(stage_id, user_id, images, epoch):
        formats = {'image/jpeg':'jpg','image/png':'png','image/webp':'webp'}
        meta = {role: dict(mime=image.content_type,format=formats[image.content_type],
                          bytes=len(image.data),sha256=hashlib.sha256(image.data).hexdigest())
                for role,image in images.items() if image is not None}
        return dict(stage_id=stage_id,user_id=user_id,images=meta,epoch=epoch,
                    created=time.time(),generation_id=None,cancelled=False,ready=False)

    def initialize(self, stage_id, user_id, images, epoch):
        with self.writer(stage_id,True), self.gate(stage_id,True):
            if (self.control(stage_id)/'manifest.json').exists():
                raise ValueError('Stage cannot be reused.')
            manifest = self.metadata(stage_id,user_id,images,epoch)
            self.control(stage_id).mkdir(parents=True,exist_ok=True)
            # Make the recovery recipe durable before creating the data directory.
            self.save_manifest(manifest)
            sync_directory(self.controls)
            self.directory(manifest).mkdir(parents=True,exist_ok=True)
            sync_directory(self.directory(manifest).parent)
            for directory in (self.data, self.controls, self.root):
                sync_directory(directory)
        return manifest

    def write(self, stage_id, images):
        from . import database as db
        with self.writer(stage_id,True):
            m = self.read_manifest(stage_id)
            for role, meta in m['images'].items():
                if role not in ('front','back'):
                    raise ValueError('Invalid role.')
                temporary = self.checked(self.directory(m)/(role+'.tmp'))
                with open(temporary,'wb') as f:
                    f.write(images[role].data); f.flush(); os.fsync(f.fileno())
                self.verify(temporary,meta)
                with self.gate(stage_id,True):
                    current = self.read_manifest(stage_id)
                    self.allow_publish(current,db)
                    os.replace(temporary,self.checked(self.directory(m)/role))
                    sync_directory(self.directory(m))
            with self.gate(stage_id,True):
                current = self.read_manifest(stage_id)
                self.allow_publish(current,db)
                self.verify_all(current)
                current['ready'] = True
                self.save_manifest(current)

    def allow_publish(self, m, db):
        if m['cancelled'] or db.get_user_by_id(m['user_id']) is None:
            raise ValueError('Stage publication cancelled.')
        # Registration does not wait on slow filesystem operations. Always query
        # the authoritative SQLite stage binding, even for an unbound manifest.
        row = db.get_context_for_stage(m['stage_id'])
        if row or m.get('generation_id'):
            if (not row or row['stage_id'] != m['stage_id'] or row['user_id'] != m['user_id']
                    or m.get('generation_id') not in (None,row['generation_id'])
                    or row['delete_requested_at'] or row['status'] in ('DELETING','DELETE_ERROR')):
                raise ValueError('Stage publication cancelled.')
            for role in ('front','back'):
                meta = m['images'].get(role)
                if meta is None:
                    if row[role+'_state'] != 'NOT_PROVIDED':
                        raise ValueError('Spool metadata mismatch.')
                elif any(meta[k] != row[role+'_'+k] for k in ('bytes','sha256','mime','format')):
                    raise ValueError('Spool metadata mismatch.')
            m['generation_id'] = row['generation_id']

    def verify(self, path, meta):
        path = self.checked(path)
        digest, size = hashlib.sha256(), 0
        with open(path,'rb') as f:
            for chunk in iter(lambda:f.read(65536),b''):
                size += len(chunk)
                if size > meta['bytes']:
                    raise ValueError('Spool integrity failure.')
                digest.update(chunk)
        if size != meta['bytes'] or digest.hexdigest() != meta['sha256']:
            raise ValueError('Spool integrity failure.')

    def verify_all(self, m):
        for role, meta in m['images'].items():
            if role not in ('front','back'):
                raise ValueError('Invalid role.')
            self.verify(self.directory(m)/role,meta)

    def recover_ready(self, stage_id):
        from . import database as db
        with self.writer(stage_id), self.gate(stage_id):
            m = self.read_manifest(stage_id)
            self.allow_publish(m,db)
            for role, meta in m['images'].items():
                if role not in ('front','back'):
                    raise ValueError('Invalid role.')
                final = self.directory(m)/role
                if not final.exists():
                    temporary = self.directory(m)/(role+'.tmp')
                    self.verify(temporary,meta)
                    # A crashed writer may have missed fsync even if bytes now match.
                    with open(temporary,'rb') as f:
                        os.fsync(f.fileno())
                    os.replace(temporary,final)
                self.verify(final,meta)
            sync_directory(self.directory(m))
            m['ready'] = True
            self.save_manifest(m)
            return m

    def cancel(self, stage_id):
        # Caller holds stage gate; cancellation persists outside the data directory.
        m = self.read_manifest(stage_id)
        if not m['cancelled']:
            m['cancelled'] = True
            self.save_manifest(m)

    def cleanup(self, stage_id, cancel=True):
        if cancel:
            with self.gate(stage_id):
                self.cancel(stage_id)
        # Never delete data while a writer may still have an open file handle.
        with self.writer(stage_id), self.gate(stage_id):
            m = self.read_manifest(stage_id)
            directory = self.directory(m)
            if directory.exists():
                for name in ('front','back','front.tmp','back.tmp'):
                    self.checked(directory/name).unlink(missing_ok=True)
                directory.rmdir()  # Reject unexpected files, never recursively delete.
                sync_directory(directory.parent)

    def retire(self, stage_id, db):
        """Caller has excluded queued initialization; stable locks fence waiters."""
        with self.operation(stage_id), self.writer(stage_id), self.gate(stage_id):
            if db.get_context_for_stage(stage_id):
                return False
            m = self.read_manifest(stage_id)
            if not m['cancelled'] or m.get('put_pending') or self.directory(m).exists():
                return False
            directory = self.control(stage_id)
            allowed = {'manifest.json','manifest.tmp','gate.lock','writer.lock','operation.lock'}
            entries = list(directory.iterdir())
            if any(p.name not in allowed or p.is_symlink() or not p.is_file() for p in entries):
                raise ValueError('Unexpected control file.')
            # Old per-stage locks are only retired after the old service has
            # stopped; service.lock enforces the single-instance deployment.
            # Keep the recovery recipe until all auxiliary files are gone. A
            # crash after this final unlink leaves only an empty, reclaimable dir.
            for path in sorted(entries,key=lambda p:p.name=='manifest.json'):
                self.checked(path).unlink()
            directory.rmdir()
            sync_directory(self.controls)
            return True

    def retire_empty(self, stage_id, db):
        # Handles a crash between the last unlink and rmdir in retire(). No
        # nonempty/unknown control directory is guessed to be safe to remove.
        with self.operation(stage_id), self.writer(stage_id), self.gate(stage_id):
            directory = self.control(stage_id)
            if not db.get_context_for_stage(stage_id) and directory.exists() and not any(directory.iterdir()):
                directory.rmdir()
                sync_directory(self.controls)

    def cleanup_uninitialized(self, row):
        """Known DB stage, writer stopped, no published manifest or data yet."""
        with self.writer(row['stage_id']), self.gate(row['stage_id']):
            if self.directory(row).exists():
                raise ValueError('Missing manifest for existing spool data.')
            directory = self.control(row['stage_id'])
            if not directory.exists():
                return
            entries = list(directory.iterdir())
            if any(p.name != 'manifest.tmp' or p.is_symlink() or not p.is_file() for p in entries):
                raise ValueError('Unexpected uninitialized control file.')
            for path in entries:
                self.checked(path).unlink()
            directory.rmdir()
            sync_directory(self.controls)
