"""M19: who ticks the watches. The worker calls its poll hook before
looking for queued jobs (so a check queued by a tick runs in the same
round); with JOBS_RUNNER=api the app's own loop ticks and runs the jobs."""

from __future__ import annotations

import asyncio
import time

from app.core.config import settings
from app.jobs.states import JobState
from app.jobs.worker import Worker
from tests.jobs.test_jobs import Step, make_executor, new_job


async def until(condition, seconds: float = 5.0) -> None:
    deadline = time.monotonic() + seconds
    while not condition():
        if time.monotonic() > deadline:
            raise AssertionError("condition not met in time")
        await asyncio.sleep(0.01)


async def test_the_worker_runs_what_its_poll_hook_queues(job_store, monkeypatch):
    monkeypatch.setattr(settings, "WORKER_POLL_SECONDS", 0.02)
    monkeypatch.setattr(settings, "WORKER_SHUTDOWN_GRACE_SECONDS", 0.5)
    log: list[str] = []
    ticks: list[int] = []

    def tick():
        ticks.append(1)
        if len(ticks) == 3:
            new_job(job_store, "check-1")  # what a watch tick does

    worker = Worker(job_store, make_executor(lambda: [Step("a", log)]), name="w", on_poll=tick)
    stop = asyncio.Event()
    loop = asyncio.create_task(worker.run(stop))
    await until(lambda: job_store.get("check-1") is not None
                and job_store.require("check-1").state is JobState.COMPLETED)
    stop.set()
    await asyncio.wait_for(loop, 5)
    assert len(ticks) >= 3


async def test_a_failing_poll_hook_does_not_stop_the_worker(job_store, monkeypatch):
    monkeypatch.setattr(settings, "WORKER_POLL_SECONDS", 0.02)
    log: list[str] = []
    calls: list[int] = []

    def broken():
        calls.append(1)
        raise RuntimeError("database went away")

    worker = Worker(job_store, make_executor(lambda: [Step("a", log)]), name="w", on_poll=broken)
    stop = asyncio.Event()
    loop = asyncio.create_task(worker.run(stop))
    await until(lambda: len(calls) >= 3)
    new_job(job_store, "still-runs")
    await until(lambda: job_store.require("still-runs").state is JobState.COMPLETED)
    stop.set()
    await asyncio.wait_for(loop, 5)


async def test_the_api_loop_ticks_and_runs_what_is_queued(monkeypatch):
    from app.api.endpoints import tasks

    monkeypatch.setattr(settings, "WATCH_POLL_SECONDS", 0.01)
    ran: list[str] = []

    async def run(job_id):
        ran.append(job_id)

    monkeypatch.setattr(tasks, "_run_task", run)

    class Scheduler:
        def __init__(self) -> None:
            self.n = 0

        def tick_if_due(self):
            self.n += 1
            return [f"job-{self.n}"] if self.n <= 2 else []

    scheduler = Scheduler()
    stop = asyncio.Event()
    loop = asyncio.create_task(tasks.run_watches(stop, scheduler))
    await until(lambda: ran == ["job-1", "job-2"])
    stop.set()
    await asyncio.wait_for(loop, 5)


async def test_the_api_loop_stops_at_once(monkeypatch):
    from app.api.endpoints import tasks

    monkeypatch.setattr(settings, "WATCH_POLL_SECONDS", 3600)
    stop = asyncio.Event()
    loop = asyncio.create_task(tasks.run_watches(stop, object()))  # never ticks
    stop.set()
    await asyncio.wait_for(loop, 1)
