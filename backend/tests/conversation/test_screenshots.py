"""M13: a screenshot after each step of a job, served through the task API.

The recorder is tested with a fake page; the real browser path is covered by
the offline end-to-end tests (test_conversation_offline_e2e.py and
tests/frontend).
"""

from __future__ import annotations

import asyncio
import logging

import pytest

from app.core.config import settings
from app.jobs import screenshots as shots
from app.jobs.screenshots import ScreenshotRecorder, list_screenshots, screenshot_file
from app.runtime.events.event_types import WorkflowEventType as T
from app.runtime.events.global_bus import global_bus
from app.runtime.events.workflow_event import WorkflowEvent
from tests.conversation.doubles import StubExecutor

JOB = "job-0001"


class FakePage:
    def __init__(self, fail: bool = False) -> None:
        self.fail = fail
        self.taken: list[str] = []

    async def screenshot(self, options):
        await asyncio.sleep(0)
        if self.fail:
            raise RuntimeError("page closed")
        assert options.image_type.value == "jpeg" and options.quality == shots.JPEG_QUALITY
        assert options.path.name.endswith(".jpg.part")  # written aside, then renamed
        options.path.write_bytes(b"\xff\xd8fake")
        self.taken.append(options.path.name)
        return options.path


def event(kind, step=None, job=JOB):
    return WorkflowEvent(event_type=kind, execution_id=job, workflow_id="w", source="w", task_name=step)


async def record(page, events, job=JOB):
    recorder = ScreenshotRecorder(page, job)
    global_bus.subscribe(recorder)
    try:
        for e in events:
            global_bus.publish(e)
            await asyncio.sleep(0)
    finally:
        global_bus.unsubscribe(recorder)
        await recorder.finish()


async def test_one_screenshot_after_each_step_of_this_job_and_one_at_the_end(job_screenshots):
    await record(FakePage(), [
        event(T.WORKFLOW_STARTED),
        event(T.TASK_STARTED, "open_home"),
        event(T.TASK_COMPLETED, "open_home"),
        event(T.TASK_COMPLETED, "open_home", job="another-job"),  # not this job
        event(T.TASK_STARTED, "Choose City!"),
        event(T.TASK_FAILED, "Choose City!"),
        event(T.WORKFLOW_NEEDS_INPUT, "collect_options"),
    ])
    assert list_screenshots(JOB) == [
        {"index": 0, "step": "open_home"},
        {"index": 1, "step": "choose_city"},  # made safe for a file name
        {"index": 2, "step": "collect_options"},
        {"index": 3, "step": "end"},
    ]
    assert list_screenshots("another-job") == []
    assert not list(job_screenshots.glob("**/*.part"))
    assert screenshot_file(JOB, 1).read_bytes() == b"\xff\xd8fake"
    assert screenshot_file(JOB, 4) is None


async def test_a_resumed_job_keeps_numbering_where_it_stopped(job_screenshots):
    await record(FakePage(), [event(T.TASK_COMPLETED, "open_home")])
    await record(FakePage(), [event(T.TASK_COMPLETED, "collect_options")])
    assert [s["index"] for s in list_screenshots(JOB)] == [0, 1, 2, 3]
    assert [s["step"] for s in list_screenshots(JOB)] == ["open_home", "end", "collect_options", "end"]


async def test_a_failed_screenshot_is_logged_and_never_fails_the_job(job_screenshots, caplog):
    with caplog.at_level(logging.WARNING, logger="app.jobs.screenshots"):
        await record(FakePage(fail=True), [event(T.TASK_COMPLETED, "open_home")])
    assert list_screenshots(JOB) == []
    assert "page closed" in caplog.text


async def test_at_most_max_per_job(job_screenshots, monkeypatch):
    monkeypatch.setattr(shots, "MAX_PER_JOB", 3)
    page = FakePage()
    await record(page, [event(T.TASK_COMPLETED, f"s{i}") for i in range(10)])
    assert len(list_screenshots(JOB)) == 3 and len(page.taken) == 3


async def test_switched_off(job_screenshots, monkeypatch):
    monkeypatch.setattr(settings, "JOB_SCREENSHOTS", False)
    page = FakePage()
    await record(page, [event(T.TASK_COMPLETED, "open_home")])
    assert page.taken == [] and list_screenshots(JOB) == []


@pytest.mark.parametrize("bad", ["..", "../outside", "a/b", "", "x" * 65, "job id"])
async def test_a_job_id_cannot_leave_the_screenshot_folder(job_screenshots, bad):
    # A picture that a path outside the folder would find.
    outside = job_screenshots.parent / "outside"
    for folder in (job_screenshots.parent, outside, job_screenshots / "a" / "b"):
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "000-secret.jpg").write_bytes(b"secret")
    assert list_screenshots(bad) == [] and screenshot_file(bad, 0) is None
    page = FakePage()
    await record(page, [event(T.TASK_COMPLETED, "open_home", job=bad)], job=bad)
    assert page.taken == []


def test_the_folder_is_the_tests_own(job_screenshots):
    assert settings.JOB_SCREENSHOTS_DIR == job_screenshots
    assert "artifacts" not in str(job_screenshots)


# ---------------------------------------------------------------------------
# Through the task API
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


def _choosing(api):
    task = api.post("/api/tasks", json={"message": "I want to watch Dune in Mumbai tomorrow, 2 tickets", "today": "2026-12-24"}).json()
    task = api.get(f"/api/tasks/{task['request_id']}").json()
    assert task["stage"] == "CHOOSING", task
    return task


def _drop(job_id, *names):
    folder = settings.JOB_SCREENSHOTS_DIR / job_id
    folder.mkdir(parents=True, exist_ok=True)
    for name in names:
        (folder / name).write_bytes(b"\xff\xd8" + name.encode())


def test_the_api_lists_and_serves_the_screenshots_of_the_tasks_jobs(api, job_screenshots):
    task = _choosing(api)
    tid, job = task["request_id"], task["explore_job_id"]
    _drop(job, "000-open_home.jpg", "001-end.jpg", "002-x.jpg.part", "notes.txt")
    _drop("someone-elses-job", "000-secret.jpg")

    listed = api.get(f"/api/tasks/{tid}/screenshots").json()
    assert listed == [
        {"job_id": job, "index": 0, "step": "open_home", "url": f"/api/tasks/{tid}/screenshots/{job}/0"},
        {"job_id": job, "index": 1, "step": "end", "url": f"/api/tasks/{tid}/screenshots/{job}/1"},
    ]
    image = api.get(listed[1]["url"])
    assert image.status_code == 200 and image.headers["content-type"] == "image/jpeg"
    assert image.content == b"\xff\xd8001-end.jpg"

    # Only the task's own jobs, only existing pictures, never a path.
    assert api.get(f"/api/tasks/{tid}/screenshots/someone-elses-job/0").status_code == 404
    assert api.get(f"/api/tasks/{tid}/screenshots/{job}/2").status_code == 404
    assert api.get(f"/api/tasks/{tid}/screenshots/{job}/-1").status_code == 404
    assert api.get(f"/api/tasks/{tid}/screenshots/..%2F..%2Fsecret/0").status_code == 404
    assert api.get("/api/tasks/no-such-task/screenshots").status_code == 404
    assert api.get(f"/api/tasks/no-such-task/screenshots/{job}/0").status_code == 404


def test_the_stream_sends_each_screenshot_once(api, job_screenshots):
    task = _choosing(api)
    tid, job = task["request_id"], task["explore_job_id"]
    _drop(job, "000-open_home.jpg", "001-end.jpg")
    with api.stream("GET", f"/api/tasks/{tid}/stream") as response:
        body = "".join(response.iter_text())
    blocks = [b for b in body.strip().split("\n\n") if b]
    screenshot_events = [b for b in blocks if b.startswith("event: screenshot")]
    assert len(screenshot_events) == 2
    assert f'"url": "/api/tasks/{tid}/screenshots/{job}/1"' in screenshot_events[1]
    assert blocks[-1].startswith("event: task")
