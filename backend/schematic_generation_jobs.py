"""In-process cancellation registry for streamed schematic-generation jobs."""
from __future__ import annotations

from dataclasses import dataclass, field
import threading
import time
from typing import Dict


@dataclass
class GenerationJob:
    request_id: str
    created_at: float = field(default_factory=time.monotonic)
    cancel_event: threading.Event = field(default_factory=threading.Event)


_lock = threading.RLock()
_jobs: Dict[str, GenerationJob] = {}


def register_generation_job(request_id: str) -> GenerationJob:
    key = str(request_id or "").strip()
    job = GenerationJob(request_id=key)
    if not key:
        return job
    with _lock:
        old = _jobs.get(key)
        if old is not None:
            old.cancel_event.set()
        _jobs[key] = job
    return job


def cancel_generation_job(request_id: str) -> bool:
    key = str(request_id or "").strip()
    if not key:
        return False
    with _lock:
        job = _jobs.get(key)
        if job is None:
            return False
        job.cancel_event.set()
        return True


def unregister_generation_job(request_id: str, job: GenerationJob | None = None) -> None:
    key = str(request_id or "").strip()
    if not key:
        return
    with _lock:
        current = _jobs.get(key)
        if current is None:
            return
        if job is None or current is job:
            _jobs.pop(key, None)


__all__ = ["GenerationJob", "cancel_generation_job", "register_generation_job", "unregister_generation_job"]
