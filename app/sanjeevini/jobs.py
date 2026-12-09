"""
Bounded background job queue with progress events (handoff §4.1 "Concurrency & jobs").

Stage runs never execute inside an HTTP handler. Jobs are submitted to a bounded
ThreadPool; progress events are buffered per-job and streamed over SSE. Docking work
spends most of its wall-clock inside Vina's C/C++ core (GIL released), so a thread
pool gives real parallelism here; a ProcessPool/Dramatiq swap is the production
upgrade noted in the README.
"""
from __future__ import annotations

import threading
import traceback
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

from . import config


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class Job:
    def __init__(self, kind: str, meta: dict):
        self.id = "job_" + uuid.uuid4().hex[:12]
        self.kind = kind
        self.meta = meta
        self.status = "queued"          # queued|running|done|error|cancelled
        self.events: list[dict] = []
        self.result: dict | None = None
        self.error: str | None = None
        self.created_at = _now()
        self.cancel_flag = threading.Event()
        self._cv = threading.Condition()

    def emit(self, ev: dict) -> None:
        ev = {**ev, "t": _now()}
        with self._cv:
            self.events.append(ev)
            self._cv.notify_all()

    def to_dict(self) -> dict:
        return {
            "jobId": self.id, "kind": self.kind, "status": self.status,
            "meta": self.meta, "result": self.result, "error": self.error,
            "created_at": self.created_at, "events": self.events[-20:],
        }


class JobQueue:
    def __init__(self, workers: int | None = None):
        self.pool = ThreadPoolExecutor(max_workers=workers or config.MAX_DOCK_WORKERS)
        self.jobs: dict[str, Job] = {}
        self._lock = threading.Lock()

    def submit(self, kind: str, fn, meta: dict) -> Job:
        job = Job(kind, meta)
        with self._lock:
            self.jobs[job.id] = job

        def _run():
            job.status = "running"
            job.emit({"phase": "start", "message": kind})
            try:
                job.result = fn(job)
                job.status = "cancelled" if job.cancel_flag.is_set() else "done"
                job.emit({"phase": "end", "status": job.status})
            except Exception as e:  # noqa: BLE001
                job.status = "error"
                job.error = f"{e}\n{traceback.format_exc()}"
                job.emit({"phase": "error", "message": str(e)})

        self.pool.submit(_run)
        return job

    def get(self, job_id: str) -> Job | None:
        return self.jobs.get(job_id)

    def cancel(self, job_id: str) -> bool:
        job = self.jobs.get(job_id)
        if job and job.status in ("queued", "running"):
            job.cancel_flag.set()
            return True
        return False


QUEUE = JobQueue()
