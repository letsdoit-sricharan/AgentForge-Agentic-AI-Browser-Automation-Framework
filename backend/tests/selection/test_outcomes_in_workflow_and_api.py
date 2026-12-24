"""M7: how outcomes travel: the workflow does not retry 'unavailable', and
the API validates the new limits."""

from __future__ import annotations

from datetime import date, timedelta

import pytest

from app.agent.llm_monitor import RecoveryAction
from app.plugin_framework.workflow.workflow_context import WorkflowContext
from app.plugins.bookmyshow.models.booking_request import BookingRequest
from app.plugins.bookmyshow.steps.base_step import BaseBookMyShowStep
from app.plugins.bookmyshow.steps.decision_result import unavailable
from app.plugins.bookmyshow.workflows.booking_workflow import BookingWorkflow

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


class Retrying:
    """A recovery monitor that always says 'retry' and always manages it."""

    def __init__(self) -> None:
        self.calls = 0

    async def analyze_failure_and_recover(self, page, step_name, message):
        self.calls += 1
        return RecoveryAction(action="RETRY", reasoning="try again", confidence=0.9)

    async def execute_recovery(self, page, recovery):
        return True


async def _run(step: OneStep):
    class OneStepWorkflow(BookingWorkflow):
        def _build_steps(self):
            return [step]

    workflow = OneStepWorkflow()
    monitor = Retrying()
    workflow._monitor = monitor
    request = BookingRequest(city="Chennai", movie="Starfall", show_date=DAY, ticket_count=2)
    context = WorkflowContext(plugin_context=None, page=None, session=object(), input_data={"booking_request": request})
    result = await workflow.execute(context)
    return result, monitor


async def test_unavailable_is_not_retried_and_is_reported():
    step = OneStep(unavailable_result=True)
    result, monitor = await _run(step)
    assert result.success is False
    assert step.runs == 1 and monitor.calls == 0
    assert result.data["unavailable"] is True
    assert result.data["choices"] == ["Galaxy, 10:15 AM"]
    assert "sold out" in result.message


async def test_an_ordinary_failure_still_gets_recovery():  # control for the test above
    step = OneStep(unavailable_result=False)
    result, monitor = await _run(step)
    assert result.success is False
    assert monitor.calls == 2 and step.runs == 3
    assert "unavailable" not in result.data


# ---------------------------------------------------------------------------
# API: the limits are validated before a job is created
# ---------------------------------------------------------------------------
@pytest.fixture
def client(job_store, monkeypatch):
    from fastapi.testclient import TestClient

    from app.api.endpoints import bookings
    from app.main import app

    async def no_browser(request_id):  # these tests stop at the job record
        return None

    monkeypatch.setattr(bookings, "_run_job", no_browser)
    with TestClient(app) as test_client:
        yield test_client


BODY = {"city": "Chennai", "movie": "Starfall", "show_date": DAY.isoformat(), "ticket_count": 2}


@pytest.mark.parametrize(
    "limits",
    [
        {"earliest_time": "teatime"},
        {"latest_time": "25:00"},
        {"earliest_time": "10 PM", "latest_time": "6 PM"},
        {"max_price": 0},
        {"max_price": -100},
    ],
)
@pytest.mark.parametrize("path", ["/api/bookings/", "/api/bookings/explore"])
def test_bad_limits_are_rejected(client, job_store, path, limits):
    response = client.post(path, json={**BODY, **limits})
    assert response.status_code == 422, response.text


def test_limits_are_stored_on_the_job(client, job_store):
    response = client.post(
        "/api/bookings/", json={**BODY, "earliest_time": " 6 PM ", "latest_time": "21:30", "max_price": 300}
    )
    assert response.status_code == 202, response.text
    job = job_store.require(response.json()["request_id"])
    assert (job.input["earliest_time"], job.input["latest_time"], job.input["max_price"]) == ("6 PM", "21:30", 300.0)
