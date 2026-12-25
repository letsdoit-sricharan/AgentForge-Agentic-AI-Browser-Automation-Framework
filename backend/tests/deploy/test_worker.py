"""M17: the job worker runs queued jobs in its own process and resumes after a restart."""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from app.core.config import settings
from app.jobs.runner import ExecutionOutcome
from app.jobs.states import JobState
from app.jobs.store import JobStore
from app.jobs.worker import Worker, WorkerAlreadyRunning, live_workers
from tests.conversation.doubles import StubExecutor
from tests.jobs.test_jobs import Step, make_executor, new_job
from tests.security.conftest import headers

BACKEND = Path(__file__).resolve().parents[2]
TODAY = "2026-12-24"


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    monkeypatch.setattr(settings, "WORKER_POLL_SECONDS", 0.02)
    monkeypatch.setattr(settings, "WORKER_SHUTDOWN_GRACE_SECONDS", 0.5)
    monkeypatch.setattr(settings, "WORKER_STALE_SECONDS", 30.0)
    monkeypatch.setattr(settings, "WORKER_CONCURRENCY", 2)


class Gate:
    """An executor whose jobs wait until released (or forever)."""

    def __init__(self) -> None:
        self.started: list[str] = []
        self.release = asyncio.Event()

    async def __call__(self, job, input_data):
        self.started.append(job.id)
        await self.release.wait()
        return ExecutionOutcome(success=True, output={"message": "done"})


async def until(condition, seconds: float = 5.0) -> None:
    deadline = time.monotonic() + seconds
    while not condition():
        if time.monotonic() > deadline:
            raise AssertionError("condition not met in time")
        await asyncio.sleep(0.01)


def make(store: JobStore, n: int) -> list[str]:
    ids = [f"job-{i}" for i in range(n)]
    for job_id in ids:
        new_job(store, job_id)
    return ids


# ---------------------------------------------------------------------------
# Running jobs
# ---------------------------------------------------------------------------
async def test_runs_queued_jobs_oldest_first(job_store):
    log: list[str] = []
    executor = make_executor(lambda: [Step("a", log)])
    ids = make(job_store, 2)
    worker = Worker(job_store, executor, name="w")
    worker.start()
    assert worker.poll_once() == ids
    await until(lambda: not worker.running)
    assert [job_store.require(i).state for i in ids] == [JobState.COMPLETED] * 2


async def test_runs_at_most_the_concurrency(job_store):
    gate = Gate()
    make(job_store, 3)
    worker = Worker(job_store, gate, name="w")
    worker.start()
    assert worker.poll_once() == ["job-0", "job-1"]
    await until(lambda: len(gate.started) == 2)
    assert worker.poll_once() == []  # full
    gate.release.set()
    await until(lambda: not worker.running)
    assert worker.poll_once() == ["job-2"]
    await until(lambda: not worker.running)
    assert job_store.require("job-2").state is JobState.COMPLETED


async def test_does_not_start_a_job_it_is_already_running(job_store):
    gate = Gate()
    make(job_store, 1)
    worker = Worker(job_store, gate, name="w")
    worker.start()
    assert worker.poll_once() == ["job-0"]
    assert worker.poll_once() == []  # still QUEUED for a moment, but taken
    gate.release.set()
    await until(lambda: not worker.running)
    assert gate.started == ["job-0"]


async def test_a_job_another_worker_claimed_is_left_alone(job_store):
    gate = Gate()
    make(job_store, 1)
    job_store.transition("job-0", JobState.RUNNING, reason="claimed elsewhere")
    worker = Worker(job_store, gate, name="w")
    assert worker.poll_once() == []
    assert gate.started == []


async def test_run_loop_picks_up_new_jobs_and_stops(job_store):
    log: list[str] = []
    worker = Worker(job_store, make_executor(lambda: [Step("a", log)]), name="w")
    stop = asyncio.Event()
    loop = asyncio.create_task(worker.run(stop))
    await until(lambda: [w.name for w in job_store.workers()] == ["w"])
    new_job(job_store, "late")
    await until(lambda: job_store.require("late").state is JobState.COMPLETED)
    stop.set()
    await asyncio.wait_for(loop, 5)
    assert job_store.workers() == []  # a clean stop removes the heartbeat


async def test_a_failing_poll_does_not_stop_the_worker(job_store, monkeypatch):
    worker = Worker(job_store, Gate(), name="w")
    calls = {"n": 0}
    real = job_store.list_jobs

    def flaky(*args, **kwargs):
        calls["n"] += 1
        if calls["n"] == 4:  # calls 1 and 2 are the start-up recovery
            raise RuntimeError("database went away")
        return real(*args, **kwargs)

    monkeypatch.setattr(job_store, "list_jobs", flaky)
    stop = asyncio.Event()
    loop = asyncio.create_task(worker.run(stop))
    await until(lambda: calls["n"] >= 6)
    assert not loop.done()
    stop.set()
    await asyncio.wait_for(loop, 5)


async def test_after_job_runs_after_each_job_and_may_fail(job_store):
    calls: list[int] = []

    def after():
        calls.append(1)
        raise RuntimeError("clean-up broke")

    make(job_store, 2)
    worker = Worker(job_store, make_executor(lambda: [Step("a", [])]), name="w", after_job=after)
    worker.start()
    worker.poll_once()
    await until(lambda: not worker.running)
    assert len(calls) == 2


# ---------------------------------------------------------------------------
# Heartbeats and the one-worker rule
# ---------------------------------------------------------------------------
def test_heartbeat_records_the_running_count(job_store):
    started = datetime.now(timezone.utc)
    job_store.beat("w", running=3, started_at=started)
    (beat,) = job_store.workers()
    assert (beat.name, beat.running) == ("w", 3)
    assert beat.last_seen >= started


def test_refuses_to_start_while_another_worker_is_alive(job_store):
    job_store.beat("other", running=0, started_at=datetime.now(timezone.utc))
    with pytest.raises(WorkerAlreadyRunning, match="other"):
        Worker(job_store, Gate(), name="w").start()


def test_starts_when_the_other_worker_is_stale(job_store, monkeypatch):
    job_store.beat("other", running=0, started_at=datetime.now(timezone.utc))
    monkeypatch.setattr(settings, "WORKER_STALE_SECONDS", 0.0)
    time.sleep(0.01)
    Worker(job_store, Gate(), name="w").start()


def test_restart_under_the_same_name_is_not_another_worker(job_store):
    job_store.beat("w", running=1, started_at=datetime.now(timezone.utc))
    Worker(job_store, Gate(), name="w").start()


def test_name_comes_from_settings(job_store, monkeypatch):
    monkeypatch.setattr(settings, "WORKER_NAME", "agentforge-worker")
    assert Worker(job_store, Gate()).name == "agentforge-worker"
    monkeypatch.setattr(settings, "WORKER_NAME", "")
    assert Worker(job_store, Gate()).name.endswith(f"-{os.getpid()}")


def test_live_workers_ignores_old_heartbeats(job_store):
    job_store.beat("w", running=0, started_at=datetime.now(timezone.utc))
    later = datetime.now(timezone.utc) + timedelta(seconds=60)
    assert [w.name for w in live_workers(job_store, 30)] == ["w"]
    assert live_workers(job_store, 30, now=later) == []


# ---------------------------------------------------------------------------
# Start and stop
# ---------------------------------------------------------------------------
def test_start_requeues_what_the_last_worker_left(job_store):
    make(job_store, 2)
    job_store.transition("job-0", JobState.RUNNING, reason="old worker")
    job_store.update("job-0", next_step=2, current_step="c")
    job_store.transition("job-1", JobState.RUNNING, reason="old worker")
    job_store.update("job-1", current_step="pay", current_step_irreversible=True)
    assert Worker(job_store, Gate(), name="w").start() == ["job-0"]
    assert job_store.require("job-0").state is JobState.QUEUED
    assert job_store.require("job-1").state is JobState.FAILED  # never re-run blind


async def test_stop_lets_quick_jobs_finish(job_store):
    gate = Gate()
    make(job_store, 1)
    worker = Worker(job_store, gate, name="w")
    worker.start()
    worker.poll_once()
    await until(lambda: gate.started)
    asyncio.get_running_loop().call_later(0.05, gate.release.set)
    assert await worker.drain() == []
    assert job_store.require("job-0").state is JobState.COMPLETED


async def test_stop_leaves_slow_jobs_running_for_the_next_start(job_store):
    gate = Gate()  # never released
    make(job_store, 1)
    worker = Worker(job_store, gate, name="w")
    worker.start()
    worker.poll_once()
    await until(lambda: gate.started)
    assert await worker.drain() == ["job-0"]
    assert job_store.require("job-0").state is JobState.RUNNING
    assert job_store.workers() == []
    assert Worker(job_store, gate, name="w2").start() == ["job-0"]


# ---------------------------------------------------------------------------
# The API with JOBS_RUNNER=worker
# ---------------------------------------------------------------------------
async def test_api_only_queues_and_the_worker_runs_the_task(job_store, monkeypatch, users):
    from fastapi.testclient import TestClient

    from app.api.endpoints import tasks
    from app.main import app

    monkeypatch.setattr(settings, "JOBS_RUNNER", "worker")
    in_api = StubExecutor()
    monkeypatch.setattr(tasks, "execute_job_in_browser", in_api)
    a = headers(users["asha"])
    with TestClient(app) as client:
        assert client.get("/health/ready").status_code == 503  # no worker yet
        task = client.post(
            "/api/tasks", json={"message": "I want to watch Dune in Mumbai tomorrow, 2 tickets",
                                "today": TODAY}, headers=a,
        ).json()
        (job,) = job_store.list_jobs()
        assert job.state is JobState.QUEUED
        assert in_api.calls == []  # nothing ran in the API

        in_worker = StubExecutor()
        worker = Worker(job_store, in_worker, name="w")
        worker.start()
        ready = client.get("/health/ready")
        assert ready.status_code == 200
        assert ready.json()["workers"] == 1
        worker.poll_once()
        await until(lambda: not worker.running)
        assert [c[0] for c in in_worker.calls] == [job.id]
        view = client.get(f"/api/tasks/{task['request_id']}", headers=a).json()
        assert view["options"], view


def test_ready_without_a_worker_in_api_mode(anon, monkeypatch):
    monkeypatch.setattr(settings, "JOBS_RUNNER", "api")
    response = anon.get("/health/ready")
    assert response.status_code == 200
    assert response.json()["status"] == "ready"


def test_ready_reports_an_unreachable_database(anon, monkeypatch, job_store):
    def broken():
        raise RuntimeError("connection refused")

    monkeypatch.setattr(job_store, "workers", broken)
    response = anon.get("/health/ready")
    assert response.status_code == 503
    assert response.json()["database"] == "unreachable"


def test_api_does_not_resume_jobs_in_worker_mode(job_store, monkeypatch):
    from fastapi.testclient import TestClient

    from app.api.endpoints import tasks
    from app.main import app

    make(job_store, 1)
    job_store.transition("job-0", JobState.RUNNING, reason="old worker")
    monkeypatch.setattr(settings, "JOBS_RUNNER", "worker")
    monkeypatch.setattr(tasks, "execute_job_in_browser", StubExecutor())
    with TestClient(app):
        pass
    assert job_store.require("job-0").state is JobState.RUNNING  # the worker's to recover


# ---------------------------------------------------------------------------
# Kill the worker process mid-job; a new worker resumes the job.
# ---------------------------------------------------------------------------
async def test_worker_killed_mid_job_resumes_from_its_checkpoint(tmp_path):
    url = f"sqlite:///{tmp_path / 'jobs.db'}"
    log_file = tmp_path / "steps.log"
    store = JobStore(url)
    new_job(store, "job-0")

    env = {**os.environ, "LLM_API_KEY": "", "LLM_FALLBACK_API_KEY": "", "DATABASE_URL": url}
    proc = subprocess.Popen(
        [sys.executable, "-m", "tests.deploy.worker_process", url, str(log_file), "worker-1"],
        cwd=BACKEND, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
    )
    try:
        deadline = time.monotonic() + 60
        while not (log_file.exists() and "c" in log_file.read_text().split()):
            if proc.poll() is not None:
                raise AssertionError(proc.stderr.read().decode(errors="replace"))
            if time.monotonic() > deadline:
                raise AssertionError("worker did not reach step c")
            time.sleep(0.05)
    finally:
        proc.kill()  # no clean-up runs: like the container being killed
        proc.wait(10)
        proc.stderr.close()

    job = store.require("job-0")
    assert job.state is JobState.RUNNING
    assert (job.next_step, job.current_step) == (2, "c")
    assert log_file.read_text().split() == ["a", "b", "c"]

    log: list[str] = []
    executor = make_executor(lambda: [Step("a", log), Step("b", log), Step("c", log), Step("d", log)])
    worker = Worker(store, executor, name="worker-1")  # the restarted worker
    assert worker.start() == ["job-0"]
    worker.poll_once()
    await until(lambda: not worker.running)

    job = store.require("job-0")
    assert job.state is JobState.COMPLETED
    assert log == ["c", "d"]  # a and b are not run again
    assert executor.seen_inputs[0]["resume_from"] == 2
    assert executor.seen_inputs[0]["booking_state"]["last_verified_action"] == "b"
    store.dispose()


def test_each_heartbeat_moves_last_seen_forward(job_store):
    started = datetime.now(timezone.utc)
    job_store.beat("w", running=0, started_at=started)
    first = job_store.workers()[0].last_seen
    time.sleep(0.02)
    job_store.beat("w", running=1, started_at=started)
    (beat,) = job_store.workers()
    assert beat.last_seen > first
    assert beat.started_at == started
