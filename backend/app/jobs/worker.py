"""Job worker (M17): runs queued jobs in a process of its own.

With ``JOBS_RUNNER=worker`` the API only records jobs (state QUEUED) and
returns; this worker runs them. The queue is the jobs table itself: the
worker looks for QUEUED jobs every ``WORKER_POLL_SECONDS`` and hands each to
:class:`app.jobs.runner.JobRunner`, which claims it by moving it to RUNNING
under a row lock. There is no second copy of the queue to keep in step with
the jobs, and nothing is lost when the worker or the queue restarts.

On start the worker resumes what the previous worker left: a job RUNNING
then is re-queued and resumes from its last checkpoint, or is failed if it
was inside an irreversible step (:func:`app.jobs.runner.recover_interrupted_jobs`).
That is only right if no other worker is running those jobs, so ONE worker
runs per deployment (it runs up to ``WORKER_CONCURRENCY`` jobs at once), and
a worker refuses to start while another one's heartbeat is fresh.

On stop (SIGTERM, Ctrl+C) the worker takes no new jobs, gives running ones
``WORKER_SHUTDOWN_GRACE_SECONDS`` to finish or reach a wait, then stops
them; they stay RUNNING and the next start resumes them.
"""

from __future__ import annotations

import asyncio
import logging
import os
import socket
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Optional

from app.jobs.runner import Executor, JobRunner, recover_interrupted_jobs
from app.jobs.states import JobState
from app.jobs.store import JobStore, WorkerBeat

logger = logging.getLogger(__name__)


class WorkerAlreadyRunning(RuntimeError):
    """Another worker sent a heartbeat recently; two would run the same jobs."""


def default_worker_name() -> str:
    return f"{socket.gethostname()}-{os.getpid()}"


def live_workers(store: JobStore, stale_seconds: float, now: Optional[datetime] = None) -> list[WorkerBeat]:
    """Workers heard from in the last ``stale_seconds``."""
    now = now or datetime.now(timezone.utc)
    cutoff = now - timedelta(seconds=stale_seconds)
    return [w for w in store.workers() if w.last_seen >= cutoff]


class Worker:
    def __init__(
        self,
        store: JobStore,
        executor: Executor,
        *,
        name: Optional[str] = None,
        settings: Any = None,
        after_job: Optional[Callable[[], Any]] = None,
        on_poll: Optional[Callable[[], Any]] = None,
    ) -> None:
        if settings is None:
            from app.core.config import settings
        self.name = name or settings.WORKER_NAME or default_worker_name()
        self._store = store
        self._settings = settings
        self._runner = JobRunner(store, executor, settings)
        self._after_job = after_job
        self._on_poll = on_poll  # M19: the watch scheduler's tick; what it queues is polled next
        self._running: dict[str, asyncio.Task] = {}
        self._started_at = datetime.now(timezone.utc)

    @property
    def running(self) -> list[str]:
        return list(self._running)

    # ------------------------------------------------------------------
    def start(self) -> list[str]:
        """Check no other worker is alive, record a heartbeat, recover jobs.

        Returns the ids of the jobs queued to run (resumed ones first).
        """
        others = [
            w for w in live_workers(self._store, self._settings.WORKER_STALE_SECONDS)
            if w.name != self.name
        ]
        if others:
            raise WorkerAlreadyRunning(
                f"Worker {others[0].name} was seen {others[0].last_seen.isoformat()}; run one "
                f"worker only. If it is gone, start again after {self._settings.WORKER_STALE_SECONDS:g}s."
            )
        self._beat()
        resumed = recover_interrupted_jobs(self._store)
        if resumed:
            logger.info("Worker %s: %d job(s) queued after restart", self.name, len(resumed))
        return resumed

    def poll_once(self) -> list[str]:
        """Start queued jobs, oldest first, while there is room. Returns their ids."""
        started: list[str] = []
        room = max(1, int(self._settings.WORKER_CONCURRENCY)) - len(self._running)
        if room <= 0:
            return started
        for job in self._store.list_jobs([JobState.QUEUED]):
            if job.id in self._running:
                continue
            if len(started) >= room:
                break
            task = asyncio.get_running_loop().create_task(self._run(job.id))
            self._running[job.id] = task
            started.append(job.id)
        return started

    async def run(self, stop: asyncio.Event) -> None:
        """Run until ``stop`` is set, then stop cleanly."""
        self.start()
        logger.info("Worker %s started (up to %d job(s) at once)", self.name,
                    self._settings.WORKER_CONCURRENCY)
        try:
            while not stop.is_set():
                if self._on_poll is not None:
                    try:
                        self._on_poll()
                    except Exception:  # a broken hook must not stop the jobs
                        logger.exception("Worker %s: the poll hook failed", self.name)
                try:
                    self.poll_once()
                    self._beat()
                except Exception:  # the database may be briefly unreachable
                    logger.exception("Worker %s: could not poll for jobs", self.name)
                try:
                    await asyncio.wait_for(stop.wait(), timeout=self._settings.WORKER_POLL_SECONDS)
                except asyncio.TimeoutError:
                    pass
        finally:
            await self.drain()

    async def drain(self) -> list[str]:
        """Let running jobs finish within the grace period, then stop the rest.

        Returns the ids of the jobs that were stopped (left RUNNING).
        """
        stopped: list[str] = []
        tasks = list(self._running.values())
        if tasks:
            logger.info("Worker %s: waiting for %d job(s) to finish", self.name, len(tasks))
            _, pending = await asyncio.wait(tasks, timeout=self._settings.WORKER_SHUTDOWN_GRACE_SECONDS)
            for job_id, task in list(self._running.items()):
                if task in pending:
                    task.cancel()
                    stopped.append(job_id)
            if pending:
                await asyncio.gather(*pending, return_exceptions=True)
                logger.warning("Worker %s: stopped %d job(s); the next start resumes them",
                               self.name, len(pending))
        try:
            self._store.forget_worker(self.name)
        except Exception:
            logger.exception("Worker %s: could not remove its heartbeat", self.name)
        return stopped

    # ------------------------------------------------------------------
    async def _run(self, job_id: str) -> None:
        try:
            job = await self._runner.run(job_id)
            if job is not None:
                logger.info("Job left in state %s", job.state.value, extra={"request_id": job_id})
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Worker %s: job %s failed outside the runner", self.name, job_id)
        finally:
            self._running.pop(job_id, None)
            if self._after_job is not None:
                try:
                    self._after_job()
                except Exception:
                    logger.exception("Worker %s: after-job clean-up failed", self.name)

    def _beat(self) -> None:
        self._store.beat(self.name, running=len(self._running), started_at=self._started_at)
