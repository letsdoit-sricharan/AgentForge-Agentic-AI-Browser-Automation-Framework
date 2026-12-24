"""M8: the recovery monitor goes through app.llm, falls back to its rules on
any LLM failure, and each job run gets its own budget. (The request reader's
LLM path is tested in tests/understanding.)"""

from __future__ import annotations

from datetime import date, timedelta


from app.agent import llm_monitor
from app.agent.llm_monitor import LLMWorkflowMonitor, RecoveryAction
from app.llm import (
    BudgetedClient,
    FakeLLMClient,
    LLMBudget,
)
from app.plugin_framework.workflow.workflow_context import WorkflowContext
from app.plugins.bookmyshow.models.booking_request import BookingRequest
from app.plugins.bookmyshow.steps.base_step import BaseBookMyShowStep
from app.plugins.bookmyshow.workflows.booking_workflow import BookingWorkflow

# ---------------------------------------------------------------------------
# Recovery monitor
# ---------------------------------------------------------------------------
class Page:
    url = "https://example.test/buytickets"

    def __init__(self, buttons=()):
        self.buttons = list(buttons)

    async def title(self):
        return "Seats"

    async def evaluate(self, script):
        return {"buttons": self.buttons, "modals": [], "text": "Pay with 9876543210 or a@b.co"}


DISMISS = RecoveryAction(action="DISMISS_MODAL", target_text_or_selector="Got it", reasoning="cookie banner")


async def test_monitor_uses_the_llm_decision():
    fake = FakeLLMClient([DISMISS])
    action = await LLMWorkflowMonitor(client=fake).analyze_failure_and_recover(
        Page(["Not Now"]), "choose_show", "timeout"
    )
    assert action == DISMISS
    call = fake.calls[0]
    assert call.schema is RecoveryAction
    assert "choose_show" in call.user and '"Not Now"' in call.user


async def test_monitor_without_a_client_uses_heuristics():
    action = await LLMWorkflowMonitor().analyze_failure_and_recover(Page(["Not Now"]), "choose_show", "x")
    assert (action.action, action.target_text_or_selector) == ("DISMISS_MODAL", "Not Now")


async def test_monitor_falls_back_when_the_budget_is_spent():
    fake = FakeLLMClient([DISMISS, DISMISS])
    monitor = LLMWorkflowMonitor(client=BudgetedClient(fake, LLMBudget(max_calls=1, max_tokens=10_000)))
    first = await monitor.analyze_failure_and_recover(Page(["Not Now"]), "choose_show", "x")
    second = await monitor.analyze_failure_and_recover(Page(["Not Now"]), "choose_show", "x")
    assert first.target_text_or_selector == "Got it"  # the LLM
    assert second.target_text_or_selector == "Not Now"  # the rules
    assert len(fake.calls) == 1


async def test_monitor_survives_an_unexpected_error():
    def broken(schema, system, user):
        raise KeyError("bug")

    action = await LLMWorkflowMonitor(client=FakeLLMClient([broken])).analyze_failure_and_recover(
        Page(), "search_movie", "x"
    )
    assert action.action == "ABORT"


def test_for_job_builds_a_new_monitor_with_its_own_budget():
    base = LLMWorkflowMonitor(allow_fallback=False)
    first, second = base.for_job(), base.for_job()
    assert first is not base and first.allow_fallback is False
    assert first._client.budget is not second._client.budget


# ---------------------------------------------------------------------------
# Workflow: one budget per run
# ---------------------------------------------------------------------------
class AlwaysFails(BaseBookMyShowStep):
    @property
    def name(self) -> str:
        return "choose_show"

    @property
    def success_message(self) -> str:
        return "never"

    async def perform(self, context):
        raise RuntimeError("the page did not respond")


class NoPageMonitor(LLMWorkflowMonitor):
    """The unit-test workflow has no browser page; report an empty one."""

    async def _capture_page_state(self, page):
        return {"url": "", "title": "", "visible_text": "", "active_modals": [], "clickable_buttons": []}

    def for_job(self):
        return NoPageMonitor(client=llm_monitor.job_llm_client(), allow_fallback=self.allow_fallback)


async def test_each_workflow_run_gets_a_fresh_budget(monkeypatch):
    fakes: list[FakeLLMClient] = []

    def one_call_budget():
        fake = FakeLLMClient([RecoveryAction(action="RETRY", reasoning="try again")] * 5)
        fakes.append(fake)
        return BudgetedClient(fake, LLMBudget(max_calls=1, max_tokens=10_000))

    monkeypatch.setattr(llm_monitor, "job_llm_client", one_call_budget)

    class OneStep(BookingWorkflow):
        def _build_steps(self):
            return [AlwaysFails()]

    workflow = OneStep()
    workflow._monitor = NoPageMonitor()
    request = BookingRequest(
        city="Chennai", movie="Starfall", show_date=date.today() + timedelta(days=1), ticket_count=2
    )
    for _ in range(2):
        context = WorkflowContext(
            plugin_context=None, page=None, session=object(), input_data={"booking_request": request}
        )
        result = await workflow.execute(context)
        assert result.success is False

    # Run 1 and run 2 each had their own budget: the LLM said RETRY once,
    # then the budget was spent and the rules aborted.
    assert [len(f.calls) for f in fakes] == [1, 1]
