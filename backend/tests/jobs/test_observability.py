"""M14: screenshot clean-up, the trace and metrics API, structured logs."""

from __future__ import annotations

import json
import logging
import os
from datetime import datetime, timedelta, timezone

import pytest

from app.core import logger as logs
from app.core.config import settings
from app.jobs.runner import ExecutionOutcome, JobRunner
from app.jobs.screenshots import prune_screenshots
from app.jobs.states import JobState
from tests.conversation.doubles import StubExecutor


# ---------------------------------------------------------------------------
# Screenshot clean-up
# ---------------------------------------------------------------------------
def _folder(root, job_id, *, age_days=0.0):
    folder = root / job_id
    folder.mkdir(parents=True)
    (folder / "000-end.jpg").write_bytes(b"\xff\xd8")
    if age_days:
        old = (datetime.now(timezone.utc) - timedelta(days=age_days)).timestamp()
        os.utime(folder, (old, old))
    return folder


def _job(store, job_id, state):
    store.create(job_id, input={}, dry_run=True, plugin="pricecheck", workflow="lookup_workflow")
    if state is not JobState.QUEUED:
        store.transition(job_id, JobState.RUNNING)
        store.transition(job_id, state)


def test_screenshots_of_finished_jobs_go_after_the_keep_period(job_store, job_screenshots, monkeypatch):
    monkeypatch.setattr(settings, "JOB_SCREENSHOTS_KEEP_DAYS", 7)
    # The jobs changed now; the clean-up runs 8 days later.
    for job_id, state in [("done-old", JobState.COMPLETED), ("failed-old", JobState.FAILED),
                          ("waiting-old", JobState.AWAITING_APPROVAL)]:
        _job(job_store, job_id, state)
        _folder(job_screenshots, job_id)
    _folder(job_screenshots, "orphan-old")
    _folder(job_screenshots, "orphan-new", age_days=-7)  # 1 day old 8 days from now
    (job_screenshots / "not a job id").mkdir()
    (job_screenshots / "loose.txt").write_text("x")

    later = datetime.now(timezone.utc) + timedelta(days=8)
    removed = prune_screenshots(job_store, now=later)
    assert sorted(removed) == ["done-old", "failed-old", "orphan-old"]
    left = sorted(p.name for p in job_screenshots.iterdir())
    assert left == ["loose.txt", "not a job id", "orphan-new", "waiting-old"]


def test_recent_screenshots_are_kept(job_store, job_screenshots, monkeypatch):
    monkeypatch.setattr(settings, "JOB_SCREENSHOTS_KEEP_DAYS", 7)
    _job(job_store, "done", JobState.COMPLETED)
    _folder(job_screenshots, "done")
    assert prune_screenshots(job_store, now=datetime.now(timezone.utc) + timedelta(days=6)) == []
    assert (job_screenshots / "done" / "000-end.jpg").exists()


def test_keep_days_zero_keeps_everything(job_store, job_screenshots, monkeypatch):
    monkeypatch.setattr(settings, "JOB_SCREENSHOTS_KEEP_DAYS", 0)
    _job(job_store, "done", JobState.COMPLETED)
    _folder(job_screenshots, "done")
    assert prune_screenshots(job_store, now=datetime.now(timezone.utc) + timedelta(days=365)) == []


def test_no_folder_is_fine(job_store, job_screenshots):
    assert not job_screenshots.exists()
    assert prune_screenshots(job_store) == []


async def test_every_finished_job_run_cleans_up(job_store, job_screenshots, monkeypatch):
    from app.api.endpoints import tasks

    monkeypatch.setattr(settings, "JOB_SCREENSHOTS_KEEP_DAYS", 7)
    _folder(job_screenshots, "orphan-old", age_days=30)
    monkeypatch.setattr(tasks, "execute_job_in_browser", StubExecutor())
    _job(job_store, "explore-1", JobState.QUEUED)
    await tasks._run_task("explore-1")
    assert not (job_screenshots / "orphan-old").exists()


# ---------------------------------------------------------------------------
# Trace and metrics through the API
# ---------------------------------------------------------------------------
@pytest.fixture
def api(monkeypatch):
    from fastapi.testclient import TestClient

    from tests.auth import bearer

    from app.api.endpoints import tasks
    from app.main import app

    monkeypatch.setattr(tasks, "execute_job_in_browser", StubExecutor())
    with TestClient(app, headers=bearer()) as client:
        yield client


def test_the_trace_of_each_job_of_a_task(api, job_store):
    task = api.post("/api/tasks", json={"message": "Dune in Mumbai tomorrow, 2 tickets",
                                        "today": "2026-12-24"}).json()
    tid = task["request_id"]
    api.post(f"/api/tasks/{tid}/choose", json={"option_id": "opt-star-1930", "choice": ["L5", "L6"]})

    found = api.get(f"/api/tasks/{tid}/trace").json()
    assert found["task_id"] == tid
    explore, commit = found["jobs"]
    assert (explore["workflow"], explore["state"]) == ("explore_workflow", "COMPLETED")
    assert (commit["workflow"], commit["state"], commit["dry_run"]) == ("commit_workflow", "COMPLETED", True)
    texts = [e["text"] for e in explore["timeline"]]
    assert texts[0] == "QUEUED: submitted" and "Run started." in texts
    assert texts[-1].startswith("Run ended") or texts[-1].startswith("RUNNING -> COMPLETED")
    assert explore["usage"]["runs"] == 1
    assert set(explore["limits"]) == {"run_seconds", "llm_calls", "llm_tokens", "llm_cost_usd", "ticket_price"}
    assert explore["screenshots"] == []


def test_the_trace_of_an_unknown_task_is_404(api):
    assert api.get("/api/tasks/nope/trace").status_code == 404


def test_the_metrics_endpoint(api, job_store):
    task = api.post("/api/tasks", json={"message": "Dune in Mumbai tomorrow, 2 tickets",
                                        "today": "2026-12-24"}).json()
    assert task["stage"] == "EXPLORING"
    found = api.get("/api/metrics").json()
    assert found["jobs"] == 1 and found["finished"] == 1 and found["success_rate"] == 1.0
    assert found["by_workflow"]["bookmyshow/explore_workflow"]["finished"] == 1


# ---------------------------------------------------------------------------
# Structured logs
# ---------------------------------------------------------------------------
@pytest.fixture
def json_log(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "LOG_TO_FILE", True)
    monkeypatch.setattr(settings, "LOG_DIR", tmp_path / "logs")
    path = logs.configure_logging(settings)
    yield path
    logs.reset_logging()


def _lines(path):
    logs.logger.complete()
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


def test_every_line_is_json_with_the_job_id(json_log):
    std = logging.getLogger("app.example")
    std.info("outside any job")
    token = logs.job_id_var.set("job-42")
    step = logs.step_var.set("choose_seats")
    try:
        std.warning("inside the job: %s", "50% done")
        logs.logger.info("loguru {} too", "braces")
    finally:
        logs.job_id_var.reset(token)
        logs.step_var.reset(step)
    try:
        raise ValueError("bad seat")
    except ValueError:
        std.exception("it failed")

    lines = _lines(json_log)
    assert [line["message"] for line in lines] == [
        "outside any job", "inside the job: 50% done", "loguru braces too", "it failed"
    ]
    first, second, third, fourth = lines
    assert first["job_id"] is None and first["logger"] == "app.example" and first["level"] == "INFO"
    assert (second["job_id"], second["step"], second["level"]) == ("job-42", "choose_seats", "WARNING")
    assert third["job_id"] == "job-42"
    assert fourth["exception"] == "ValueError: bad seat" and fourth["level"] == "ERROR"
    assert set(first) == {"ts", "level", "logger", "message", "job_id", "step"}


async def test_a_jobs_log_lines_carry_its_id(json_log, job_store):
    def executor_logging(name):
        async def executor(job, input_data):
            logging.getLogger("app.plugins.fake").info("working on it")
            return ExecutionOutcome(success=True)
        return executor

    job_store.create("job-7", input={}, dry_run=True, plugin="pricecheck", workflow="lookup_workflow")
    await JobRunner(job_store, executor_logging("job-7")).run("job-7")
    mine = [line for line in _lines(json_log) if line["message"] == "working on it"]
    assert [line["job_id"] for line in mine] == ["job-7"]
    assert logs.job_id_var.get() is None
