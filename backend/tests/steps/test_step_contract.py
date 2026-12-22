"""M3 step contract: precondition -> perform (with timeout) -> postcondition,
always returning a structured StepResult. Offline: fake pages only.
"""

from __future__ import annotations

import asyncio
import importlib
import inspect
import pkgutil
from datetime import date, timedelta

import pytest

from app.browser_engine.exceptions.browser_errors import PageError
from app.plugin_framework.safety import IrreversibleStepBlocked, approvals
from app.plugin_framework.steps.step_result import StepResult, StepStatus
from app.plugin_framework.workflow.workflow_context import WorkflowContext
from app.plugins.bookmyshow.diagnostics import save_screenshot
from app.plugins.bookmyshow.models.booking_request import BookingRequest
from app.plugins.bookmyshow.steps.base_step import BaseBookMyShowStep


class FakePage:
    url = "about:blank"

    def __init__(self) -> None:
        self.screenshots = 0

    async def screenshot(self, *args, **kwargs):
        self.screenshots += 1

    async def title(self):
        return "fake"

    async def evaluate(self, *args, **kwargs):
        return None


def make_context(**input_data) -> WorkflowContext:
    request = BookingRequest(
        city="Mumbai", movie="Dune", show_date=date.today() + timedelta(days=1)
    )
    return WorkflowContext(
        plugin_context=None,
        page=FakePage(),
        session=None,
        input_data={"booking_request": request, "request_id": "job-1", **input_data},
    )


class ScriptedStep(BaseBookMyShowStep):
    """A step whose phases are scripted by the test."""

    def __init__(self, *, pre=None, outcome=None, post=None, raises=None, delay=0.0,
                 timeout=5.0, name="scripted") -> None:
        self._pre, self._outcome, self._post = pre, outcome, post
        self._raises, self._delay, self._name = raises, delay, name
        self.timeout_seconds = timeout
        self.performed = False
        self.post_checked = False

    @property
    def name(self) -> str:
        return self._name

    @property
    def success_message(self) -> str:
        return "scripted ok"

    async def precondition(self, context):
        return self._pre

    async def perform(self, context):
        self.performed = True
        if self._delay:
            await asyncio.sleep(self._delay)
        if self._raises:
            raise self._raises
        return self._outcome

    async def postcondition(self, context):
        self.post_checked = True
        return self._post


# ---------------------------------------------------------------------------
# StepResult
# ---------------------------------------------------------------------------
class TestStepResult:
    def test_constructors(self):
        ok = StepResult.ok("done", {"a": 1})
        assert ok.success and ok.status is StepStatus.OK and ok.data == {"a": 1}
        failed = StepResult.failed("broke")
        assert not failed.success and failed.status is StepStatus.FAILED
        assert failed.reason == "broke"
        ask = StepResult.needs_input("Which theatre?")
        assert not ask.success and ask.status is StepStatus.NEEDS_INPUT
        assert ask.question == "Which theatre?" and ask.reason is None

    def test_legacy_construction_still_works(self):
        assert StepResult(success=True).status is StepStatus.OK
        assert StepResult(success=False, message="x").status is StepStatus.FAILED

    def test_success_and_status_cannot_contradict(self):
        with pytest.raises(ValueError):
            StepResult(success=True, status=StepStatus.FAILED)
        with pytest.raises(ValueError):
            StepResult(success=True, status=StepStatus.NEEDS_INPUT, question="q")

    def test_needs_input_requires_a_question(self):
        with pytest.raises(ValueError):
            StepResult(success=False, status=StepStatus.NEEDS_INPUT)

    def test_status_accepts_its_string_value(self):
        assert StepResult(success=True, status="ok").status is StepStatus.OK


# ---------------------------------------------------------------------------
# Base step contract
# ---------------------------------------------------------------------------
class TestStepContract:
    async def test_all_phases_pass(self):
        step = ScriptedStep()
        result = await step.execute(make_context())
        assert result.status is StepStatus.OK
        assert result.message == "scripted ok"
        assert step.performed and step.post_checked

    async def test_failed_precondition_skips_perform(self):
        step = ScriptedStep(pre="seat map not visible")
        result = await step.execute(make_context())
        assert result.status is StepStatus.FAILED
        assert "precondition not met: seat map not visible" in result.message
        assert not step.performed

    async def test_failed_postcondition_is_failure_never_success(self):
        step = ScriptedStep(outcome=StepResult.ok("clicked", {"seat": "A1"}), post="no seat selected")
        result = await step.execute(make_context())
        assert result.success is False
        assert result.status is StepStatus.FAILED
        assert "postcondition not met: no seat selected" in result.message
        assert result.data == {"seat": "A1"}  # evidence kept for diagnosis

    async def test_false_outcome_is_failure_and_skips_postcondition(self):
        step = ScriptedStep(outcome=False)
        result = await step.execute(make_context())
        assert result.status is StepStatus.FAILED
        assert not step.post_checked

    async def test_failed_result_passes_through(self):
        step = ScriptedStep(outcome=StepResult.failed("sold out"))
        result = await step.execute(make_context())
        assert result.status is StepStatus.FAILED and result.message == "sold out"
        assert not step.post_checked

    async def test_exception_becomes_structured_failure_with_error(self):
        boom = PageError("page crashed")
        result = await ScriptedStep(raises=boom).execute(make_context())
        assert result.status is StepStatus.FAILED
        assert result.error is boom and "page crashed" in result.message

    async def test_timeout(self):
        step = ScriptedStep(delay=1.0, timeout=0.05)
        result = await step.execute(make_context())
        assert result.status is StepStatus.FAILED
        assert "timed out after 0.05s" in result.message
        assert not step.post_checked

    async def test_inner_timeout_is_not_reported_as_step_timeout(self):
        step = ScriptedStep(raises=asyncio.TimeoutError("probe timed out"), timeout=5.0)
        result = await step.execute(make_context())
        assert result.status is StepStatus.FAILED
        assert "timed out after" not in result.message

    async def test_needs_input_skips_postcondition(self):
        step = ScriptedStep(outcome=StepResult.needs_input("Two theatres match. Which one?"))
        result = await step.execute(make_context())
        assert result.status is StepStatus.NEEDS_INPUT
        assert result.question == "Two theatres match. Which one?"
        assert not step.post_checked

    async def test_safety_refusal_inside_perform_is_not_swallowed(self):
        step = ScriptedStep(raises=IrreversibleStepBlocked("pay", "no approval"))
        with pytest.raises(IrreversibleStepBlocked):
            await step.execute(make_context())


def _all_step_classes():
    import app.plugins.bookmyshow.steps as pkg

    found = []
    for mod in pkgutil.iter_modules(pkg.__path__):
        module = importlib.import_module(f"{pkg.__name__}.{mod.name}")
        for _, obj in inspect.getmembers(module, inspect.isclass):
            if (
                obj.__module__ == module.__name__
                and obj.__name__.endswith("Step")
                and obj is not BaseBookMyShowStep
            ):
                found.append(obj)
    return found


def test_every_bookmyshow_step_follows_the_contract():
    classes = _all_step_classes()
    assert len(classes) >= 16
    offenders = [c.__name__ for c in classes if not issubclass(c, BaseBookMyShowStep)]
    assert offenders == [], f"steps not on the contract: {offenders}"
    # No step may bypass the contract (gate, timeout, postcondition) by
    # overriding execute().
    overriding = [c.__name__ for c in classes if "execute" in c.__dict__]
    assert overriding == [], f"steps overriding execute(): {overriding}"


# ---------------------------------------------------------------------------
# Workflow handling of needs_input
# ---------------------------------------------------------------------------
async def test_workflow_pauses_on_needs_input_without_recovery():
    from app.plugins.bookmyshow.workflows.booking_workflow import BookingWorkflow

    class RecordingMonitor:
        calls = 0

        async def analyze_failure_and_recover(self, *args):
            RecordingMonitor.calls += 1
            raise AssertionError("recovery must not run for needs_input")

    asking = ScriptedStep(name="choose_theatre", outcome=StepResult.needs_input("Which theatre?"))
    later = ScriptedStep(name="choose_show")
    wf = BookingWorkflow()
    wf._monitor = RecordingMonitor()
    wf.clear_steps()
    wf.add_step(asking)
    wf.add_step(later)

    result = await wf.execute(make_context())
    assert result.success is False
    assert result.data["needs_input"] is True
    assert result.data["question"] == "Which theatre?"
    assert result.data["step"] == "choose_theatre"
    assert result.data["booking_state"]["execution_status"] == "blocked"
    assert not later.performed
    assert RecordingMonitor.calls == 0


# ---------------------------------------------------------------------------
# Best-effort screenshots
# ---------------------------------------------------------------------------
class TestSaveScreenshot:
    async def test_no_page_is_skipped(self):
        assert await save_screenshot(None, "x.png") is None

    async def test_browser_error_is_logged_not_raised(self):
        class BrokenPage:
            async def screenshot(self, *a, **k):
                raise PageError("closed")

        assert await save_screenshot(BrokenPage(), "x.png") is None

    async def test_programming_error_still_raises(self):
        class NotAPage:
            pass

        with pytest.raises(AttributeError):
            await save_screenshot(NotAPage(), "x.png")


# ---------------------------------------------------------------------------
# InitiatePaymentStep must not report success when payment page never loads
# ---------------------------------------------------------------------------
async def test_initiate_payment_fails_when_payment_page_not_ready(monkeypatch):
    from app.plugins.bookmyshow.steps import initiate_payment as mod

    class FakeSeatPage:
        def __init__(self, context):
            pass

        async def click_proceed(self):
            raise PageError("proceed already clicked")

    class FakePaymentPage:
        def __init__(self, context):
            pass

        async def dismiss_add_ons(self):
            pass

        async def wait_for_payment_page(self, timeout_sec):
            return False

        async def extract_booking_summary(self):
            raise AssertionError("must stop before reading the summary")

    async def no_sleep(*args, **kwargs):
        return None

    monkeypatch.setattr(mod, "SeatPage", FakeSeatPage)
    monkeypatch.setattr(mod, "PaymentPage", FakePaymentPage)
    monkeypatch.setattr(mod.asyncio, "sleep", no_sleep)

    approvals.approve("job-1")
    try:
        result = await mod.InitiatePaymentStep().execute(make_context(dry_run=False))
    finally:
        approvals.revoke("job-1")
    assert result.status is StepStatus.FAILED
    assert "Payment page did not load" in result.message
