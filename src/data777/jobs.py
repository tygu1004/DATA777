"""Async/background Job Manager with long-polling (`?wait=Ns`), cancellation, and crash recovery."""

from __future__ import annotations

import json
import os
import secrets
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from .models import Job, Progress

ProgressCallback = Callable[[int, int | None], None]
JobCallable = Callable[["CancelToken", ProgressCallback], Any]


class JobCanceledError(Exception):
    """Raised inside a job runner when cancellation is requested."""


class CancelToken:
    def __init__(self) -> None:
        self._event = threading.Event()

    def cancel(self) -> None:
        self._event.set()

    @property
    def is_canceled(self) -> bool:
        return self._event.is_set()

    def raise_if_canceled(self) -> None:
        if self._event.is_set():
            raise JobCanceledError("job canceled")


class JobManager:
    def __init__(self, state_dir: str | Path, max_workers: int = 4):
        self._state_file = Path(state_dir) / "jobs.json"
        self._state_file.parent.mkdir(parents=True, exist_ok=True)
        self._cond = threading.Condition()
        self._jobs: dict[str, Job] = {}
        self._tokens: dict[str, CancelToken] = {}
        self._executor = ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="data777-job")
        self._load()

    def _load(self) -> None:
        if not self._state_file.exists():
            return
        try:
            raw = json.loads(self._state_file.read_text(encoding="utf-8"))
            for item in raw:
                job = Job.model_validate(item)
                self._jobs[job.id] = job
        except Exception:
            pass

    def _persist_locked(self) -> None:
        # Keep most recent 500 jobs on disk
        ordered = sorted(self._jobs.values(), key=lambda j: j.created_at)[-500:]
        payload = [j.model_dump(mode="json") for j in ordered]
        tmp = self._state_file.with_suffix(".tmp.json")
        tmp.write_text(json.dumps(payload), encoding="utf-8")
        os.replace(tmp, self._state_file)

    def mark_interrupted_on_startup(self) -> int:
        now = datetime.now(timezone.utc)
        count = 0
        with self._cond:
            for job in self._jobs.values():
                if job.status in ("queued", "running"):
                    job.status = "failed"
                    job.error = "interrupted by server restart"
                    job.finished_at = now
                    count += 1
            if count > 0:
                self._persist_locked()
        return count

    def enqueue(self, kind: str, fn: JobCallable) -> Job:
        job_id = f"job_{secrets.token_hex(6)}"
        now = datetime.now(timezone.utc)
        token = CancelToken()
        job = Job(
            id=job_id,
            kind=kind,
            status="queued",
            progress=Progress(processed=0, total=None),
            created_at=now,
        )
        with self._cond:
            self._jobs[job_id] = job
            self._tokens[job_id] = token
            snapshot = job.model_copy(deep=True)
            self._persist_locked()

        self._executor.submit(self._run, job_id, token, fn)
        return snapshot

    def _run(self, job_id: str, token: CancelToken, fn: JobCallable) -> None:
        with self._cond:
            job = self._jobs[job_id]
            if token.is_canceled:
                job.status = "canceled"
                job.finished_at = datetime.now(timezone.utc)
                self._persist_locked()
                self._cond.notify_all()
                return
            job.status = "running"
            job.started_at = datetime.now(timezone.utc)
            self._persist_locked()
            self._cond.notify_all()

        def report(processed: int, total: int | None = None) -> None:
            with self._cond:
                j = self._jobs[job_id]
                j.progress = Progress(processed=processed, total=total)
                self._cond.notify_all()

        try:
            result = fn(token, report)
            with self._cond:
                job = self._jobs[job_id]
                if token.is_canceled:
                    job.status = "canceled"
                else:
                    job.status = "succeeded"
                    job.result = result
                job.finished_at = datetime.now(timezone.utc)
                self._tokens.pop(job_id, None)
                self._persist_locked()
                self._cond.notify_all()
        except JobCanceledError:
            with self._cond:
                job = self._jobs[job_id]
                job.status = "canceled"
                job.finished_at = datetime.now(timezone.utc)
                self._tokens.pop(job_id, None)
                self._persist_locked()
                self._cond.notify_all()
        except Exception as exc:
            with self._cond:
                job = self._jobs[job_id]
                job.status = "failed"
                job.error = str(exc)
                job.finished_at = datetime.now(timezone.utc)
                self._tokens.pop(job_id, None)
                self._persist_locked()
                self._cond.notify_all()

    def get(self, job_id: str, wait_seconds: float = 0.0) -> Job | None:
        wait_seconds = max(0.0, min(wait_seconds, 30.0))
        with self._cond:
            job = self._jobs.get(job_id)
            if job is None:
                return None
            if wait_seconds > 0 and job.status in ("queued", "running"):
                self._cond.wait_for(
                    lambda: self._jobs[job_id].status in ("succeeded", "failed", "canceled"),
                    timeout=wait_seconds,
                )
            return self._jobs[job_id].model_copy(deep=True)

    def cancel(self, job_id: str) -> None:
        with self._cond:
            job = self._jobs.get(job_id)
            if job is None:
                raise KeyError(f"job {job_id} not found")
            if job.status in ("succeeded", "failed", "canceled"):
                raise ValueError(f"job {job_id} already finished with status {job.status}")
            token = self._tokens.get(job_id)
            if token:
                token.cancel()
            if job.status == "queued":
                job.status = "canceled"
                job.finished_at = datetime.now(timezone.utc)
                self._persist_locked()
                self._cond.notify_all()

    def list_jobs(self, status: str | None = None) -> list[Job]:
        with self._cond:
            items = list(self._jobs.values())
            if status:
                items = [j for j in items if j.status == status]
            items.sort(key=lambda j: j.created_at, reverse=True)
            return [j.model_copy(deep=True) for j in items]

    def shutdown(self) -> None:
        self._executor.shutdown(wait=False, cancel_futures=True)
