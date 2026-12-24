"""M7: how outcomes travel: the workflow does not retry 'unavailable', and
the API validates the new limits."""

from __future__ import annotations

from datetime import date, timedelta

import pytest

from app.plugin_framework.workflow.workflow_context import WorkflowContext
from app.plugins.bookmyshow.models.booking_request import BookingRequest
from app.plugins.bookmyshow.steps.base_step import BaseBookMyShowStep
from app.plugins.bookmyshow.steps.decision_result import unavailable
from app.plugins.bookmyshow.workflows.booking_workflow import BookingWorkflow
from tests.recovery.doubles import StubEngine

DAY = date.today() + timedelta(days=1)


class OneStep(BaseBookMyShowStep):
    """Fails every time, either as 'unavailable' or as an ordinary failure."""

    def __init__(self, unavailable_result: bool) -> None:
        self.unavailable_result = unavailable_result
        self.runs = 0

    @property
    def name(self) -> str:
        return "choose_show"

    @property
    def success_message(self) -> str:
        return "never"

    async def perform(self, context):
        self.runs += 1
        if self.unavailable_result:
            return unavailable("Galaxy 07:30 PM is sold out. No other show was substituted.", ["Galaxy, 10:15 AM"])
        raise RuntimeError("the page did not respond")


async def _run(step: OneStep):
    class OneStepWorkflow(BookingWorkflow):
        def _build_steps(self):
            return [step]

    workflow = OneStepWorkflow()
    monitor = StubEngine(rerun=True)  # a repair confirmed by rerunning the step
    workflow.recovery_engine_factory = lambda: monitor
    request = BookingRequest(city="Chennai", movie="Starfall", show_date=DAY, ticket_count=2)
    context = WorkflowContext(plugin_context=None, page=None, session=object(), input_data={"booking_request": request})
    result = await workflow.execute(context)
    return result, monitor


async def test_unavailable_is_not_retried_and_is_reported():
    step = OneStep(unavailable_result=True)
    result, monitor = await _run(step)
    assert result.success is False
    assert step.runs == 1 and monitor.calls == []
    assert result.data["unavailable"] is True
    assert result.data["choices"] == ["Galaxy, 10:15 AM"]
    assert "sold out" in result.message


async def test_an_ordinary_failure_still_gets_recovery():  # control for the test above
    step = OneStep(unavailable_result=False)
    result, monitor = await _run(step)
    assert result.success is False
    assert monitor.calls == [step.name] and step.runs == 2
    assert "unavailable" not in result.data


# ---------------------------------------------------------------------------
# API: the limits are validated before a job is created (POST /api/tasks with
# the plugin's input, as a client that already has the request sends it)
# ---------------------------------------------------------------------------
@pytest.fixture
def client(job_store, monkeypatch):
    from fastapi.testclient import TestClient

    from tests.auth import bearer

    from app.api.endpoints import tasks
    from app.main import app

    async def no_browser(request_id):  # these tests stop at the job record
        return None

    monkeypatch.setattr(tasks, "_run_task", no_browser)
    with TestClient(app, headers=bearer()) as test_client:
        yield test_client


BODY = {"city": "Chennai", "movie": "Starfall", "show_date": DAY.isoformat(), "ticket_count": 2}


def _task(client, request):
    return client.post("/api/tasks", json={"plugin": "bookmyshow", "input": request})


@pytest.mark.parametrize(
    "bad",
    [
        {"earliest_time": "teatime"},
        {"latest_time": "25:00"},
        {"earliest_time": "10 PM", "latest_time": "6 PM"},
        {"max_price": 0},
        {"max_price": -100},
        {"ticket_count": 0},
        {"ticket_count": 11},
        {"show_date": "not-a-date"},
        {"movie": None},
    ],
)
def test_bad_requests_are_rejected_and_start_no_job(client, job_store, bad):
    request = {k: v for k, v in {**BODY, **bad}.items() if v is not None}
    response = _task(client, request)
    assert response.status_code == 422, response.text
    assert job_store.list_jobs() == []


def test_limits_are_stored_on_the_job(client, job_store):
    response = _task(client, {**BODY, "earliest_time": " 6 PM ", "latest_time": "21:30", "max_price": 300})
    assert response.status_code == 202, response.text
    job = job_store.require(response.json()["explore_job_id"])
    assert (job.input["earliest_time"], job.input["latest_time"], job.input["max_price"]) == ("6 PM", "21:30", 300.0)
