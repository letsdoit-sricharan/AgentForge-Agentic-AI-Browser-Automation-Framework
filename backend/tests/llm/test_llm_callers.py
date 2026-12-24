"""M8/M11: recovery goes through app.llm with a fresh budget per workflow
run, and with no LLM the workflow still ends cleanly. (The request reader's
LLM path is tested in tests/understanding, the recovery agent against real
pages in tests/recovery.)"""

from __future__ import annotations

from datetime import date, timedelta

from app.llm import BudgetedClient, FakeLLMClient, LLMBudget
from app.plugin_framework.workflow.workflow_context import WorkflowContext
from app.plugins.bookmyshow.models.booking_request import BookingRequest
from app.plugins.bookmyshow.steps.base_step import BaseBookMyShowStep
from app.plugins.bookmyshow.workflows.booking_workflow import BookingWorkflow
from app.recovery import AgentDecision
from app.recovery import engine as recovery_engine


class AlwaysFails(BaseBookMyShowStep):
    @property
    def name(self) -> str:
        return "choose_show"

    @property
    def success_message(self) -> str:
        return "never"

    async def perform(self, context):
        raise RuntimeError("the page did not respond")


class BlankPage:
    """A page on a website with nothing on it (no browser needed)."""

    url = "https://example.test/buytickets"

    async def evaluate(self, script, argument=None):
        return {"title": "Seats", "elements": [], "dialogs": [], "text": ""}

    async def screenshot(self, options):
        raise OSError("no screenshots here")


REQUEST = BookingRequest(city="Chennai", movie="Starfall", show_date=date.today() + timedelta(days=1), ticket_count=2)


def context():
    return WorkflowContext(plugin_context=None, page=BlankPage(), session=object(), input_data={"booking_request": REQUEST})


class OneStep(BookingWorkflow):
    def _build_steps(self):
        return [AlwaysFails()]


async def test_each_workflow_run_gets_a_fresh_budget(monkeypatch):
    fakes: list[FakeLLMClient] = []

    def one_call_budget(settings=None):
        fake = FakeLLMClient([AgentDecision(action="give_up", thought="blank page")] * 5)
        fakes.append(fake)
        return BudgetedClient(fake, LLMBudget(max_calls=1, max_tokens=10_000))

    monkeypatch.setattr(recovery_engine, "job_llm_client", one_call_budget)
    workflow = OneStep()
    for _ in range(2):
        result = await workflow.execute(context())
        assert result.success is False
        (rec,) = result.data["recoveries"]
        assert rec["source"] == "llm" and "gave up" in rec["reason"]

    # One client (one budget) per run, each used once.
    assert [len(f.calls) for f in fakes] == [1, 1]
    assert all(f.calls[0].schema is AgentDecision for f in fakes)


async def test_without_an_llm_the_failure_is_reported_with_the_reason():
    result = await OneStep().execute(context())  # tests have no key: DisabledClient
    assert result.success is False
    assert "the page did not respond" in result.message
    (rec,) = result.data["recoveries"]
    assert rec["recovered"] is False and "no LLM is configured" in rec["reason"]
