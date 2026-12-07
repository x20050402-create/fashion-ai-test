"""Single-owner supervisor, isolated from generation and credit transactions."""
import asyncio
from contextlib import contextmanager
import logging
import threading
from uuid import uuid4

from ..context_spool import file_lock
from ..image_storage import OriginalImageStorage
from .resources import InspectionResourceLoader, TosInspectionReader
from .tool import InspectionTool

logger = logging.getLogger(__name__)


class InspectionService:
    def __init__(self, repository, provider, *, backend, generated_root=None, loader_factory=None):
        self.repository = repository
        self.provider = provider
        self.backend = backend
        self.epoch = uuid4().hex
        self.lock_path = repository.path.parent / 'inspection_service.lock'
        self.loader_factory = loader_factory or (lambda: InspectionResourceLoader(repository.lookup,
            generated_backend=backend, generated_root=generated_root,
            tos_reader=TosInspectionReader(OriginalImageStorage)))
        self.stop_event, self.wake, self.started = threading.Event(), threading.Event(), threading.Event()
        self.thread = None
        self.start_error = None
        self.owner_thread = None

    @property
    def available(self):
        return bool(self.thread and self.thread.is_alive() and self.started.is_set() and
                    self.start_error is None and not self.stop_event.is_set())

    @contextmanager
    def ownership(self):
        # The lock stays held through all reads, model calls and SQL publication.
        # It is never unlinked. A TTL alone cannot prove an old worker stopped.
        with file_lock(self.lock_path):
            self.owner_thread = threading.get_ident()
            try:
                yield
            finally:
                self.owner_thread = None

    def start(self):
        if self.provider.preflight():
            raise ValueError('INSPECTION_NOT_CONFIGURED')
        self.thread = threading.Thread(target=self._owned_loop, name='photography-inspection', daemon=True)
        self.thread.start()
        self.started.wait()
        if self.start_error:
            raise self.start_error

    def _owned_loop(self):
        try:
            with self.ownership():
                self.repository.initialize(self.backend)
                self.started.set()
                while not self.stop_event.is_set():
                    try:
                        self.run_once()
                    except Exception:
                        # Durable RUNNING is recovered on the next idle cycle.
                        # Never log raw model responses, DB data or SDK secrets.
                        logger.warning('Inspection cycle deferred; generation is unaffected.')
                    self.wake.wait(2)
                    self.wake.clear()
        except BaseException as exc:
            self.start_error = exc
            self.started.set()
            logger.warning('Inspection worker unavailable; generation is unaffected.')

    def run_once(self):
        if self.owner_thread != threading.get_ident():
            raise RuntimeError('INSPECTION_LOCK_REQUIRED')
        self.repository.recover()
        self.repository.discover()
        if self.stop_event.is_set():
            return
        job = self.repository.claim(self.epoch)
        if job is None:
            return
        try:
            loader = self.loader_factory()
            tool = InspectionTool(loader, self.provider, before_inspection=lambda bundle: self.repository.prepare(job, bundle))
            # asyncio.run waits for its to_thread executor to finish even during
            # cancellation. Do not release the lifetime lock with reads alive.
            result = asyncio.run(tool.run(job['inspection_id'], job['user_id'], job['generation_id']))
            self.repository.finish(job, result)
        except Exception:
            self.repository.recover()

    def notify(self):
        self.wake.set()  # No DB, file or network operation on a generation caller.

    def stop(self):
        self.stop_event.set()
        self.wake.set()
        if self.thread:
            self.thread.join()  # Never let a replacement overlap an active call.
