"""M2 safety gate: irreversible steps never run without a job-scoped approval.

Fully offline: fake pages and fake steps only, no browser, no network.
"""

from __future__ import annotations

from datetime import date, timedelta

import pytest

from app.plugin_framework.safety import (
    IrreversibleStepBlocked,
    approvals,
    block_reason,
)
from app.plugin_framework.steps.step_result import StepResult
from app.plugin_framework.workflow.workflow_context import WorkflowContext
from app.plugins.bookmyshow.models.booking_request import BookingRequest
from app.plugins.bookmyshow.steps.base_step import BaseBookMyShowStep

JOB_A = "job-a"
JOB_B = "job-b"


@pytest.fixture(autouse=True)
def clean_approvals():
    approvals.clear()
    yield
    approvals.clear()


class FakePage:
    def __init__(self) -> None:
        self.screenshots = 0

    async def screenshot(self, *args, **kwargs):
        self.screenshots += 1


def make_context(job_id: str = JOB_A, **input_data) -> WorkflowContext:
    request = BookingRequest(
        city="Mumbai", movie="Dune", show_date=date.today() + timedelta(days=1)
    )
    return WorkflowContext(
        plugin_context=None,
        page=FakePage(),
        session=None,
        input_data={"booking_request": request, "request_id": job_id, **input_data},
    )


class RecordingStep(BaseBookMyShowStep):
    """A BookMyShow step that only records that it ran."""

    def __init__(self, name: str, irreversible: bool = False) -> None:
        self._name = name
        self.irreversible = irreversible
        self.ran = False

    @property
    def name(self) -> str:
        return self._name

    @property
    def success_message(self) -> str:
        return f"{self._name} done"

    async def perform(self, context):
        self.ran = True
        return StepResult(success=True, message=f"{self._name} done")


# ---------------------------------------------------------------------------
# Approval registry
# ---------------------------------------------------------------------------
class TestApprovalRegistry:
    def test_approval_is_scoped_to_one_job(self):
        approvals.approve(JOB_A)
        assert approvals.is_approved(JOB_A)
        assert not approvals.is_approved(JOB_B)

    def test_missing_job_id_is_never_approved(self):
        assert not approvals.is_approved(None)
        assert not approvals.is_approved("")

    def test_empty_job_id_cannot_be_approved(self):
        with pytest.raises(ValueError):
            approvals.approve("")

    def test_revoke(self):
        approvals.approve(JOB_A)
        approvals.revoke(JOB_A)
        assert not approvals.is_approved(JOB_A)


# ---------------------------------------------------------------------------
# Gate decision
# ---------------------------------------------------------------------------
class TestBlockReason:
    def test_reversible_step_always_allowed(self):
        assert block_reason(RecordingStep("search"), make_context()) is None

    def test_dry_run_is_the_default(self):
        approvals.approve(JOB_A)
        reason = block_reason(RecordingStep("pay", irreversible=True), make_context())
        assert reason and "dry run" in reason

    def test_dry_run_blocks_even_when_approved(self):
        approvals.approve(JOB_A)
        ctx = make_context(dry_run=True)
        assert block_reason(RecordingStep("pay", irreversible=True), ctx)

    def test_not_dry_run_but_unapproved_is_blocked(self):
        ctx = make_context(dry_run=False)
        reason = block_reason(RecordingStep("pay", irreversible=True), ctx)
        assert reason and "no approval" in reason

    def test_approval_for_job_a_does_not_unlock_job_b(self):
        approvals.approve(JOB_A)
        ctx = make_context(JOB_B, dry_run=False)
        assert block_reason(RecordingStep("pay", irreversible=True), ctx)

    def test_flag_in_input_data_cannot_fake_approval(self):
        ctx = make_context(dry_run=False, approved=True, approval=True)
        assert block_reason(RecordingStep("pay", irreversible=True), ctx)

    def test_truthy_non_bool_dry_run_still_counts_as_dry_run(self):
        approvals.approve(JOB_A)
        ctx = make_context(dry_run="false")  # a string, not False
        assert block_reason(RecordingStep("pay", irreversible=True), ctx)

    def test_approved_and_not_dry_run_is_allowed(self):
        approvals.approve(JOB_A)
        ctx = make_context(dry_run=False)
        assert block_reason(RecordingStep("pay", irreversible=True), ctx) is None


# ---------------------------------------------------------------------------
# Enforcement inside the step itself (whoever calls it)
# ---------------------------------------------------------------------------
class TestStepEnforcement:
    async def test_blocked_step_raises_and_never_touches_the_page(self):
        step = RecordingStep("pay", irreversible=True)
        ctx = make_context(dry_run=False)
        with pytest.raises(IrreversibleStepBlocked):
            await step.execute(ctx)
        assert not step.ran
        assert ctx.page.screenshots == 0

    async def test_approved_step_runs(self):
        approvals.approve(JOB_A)
        step = RecordingStep("pay", irreversible=True)
        result = await step.execute(make_context(dry_run=False))
        assert step.ran and result.success


@pytest.mark.parametrize(
    "module, cls",
    [
        ("contact_details", "ContactDetailsStep"),
        ("select_payment", "SelectPaymentStep"),
        ("initiate_payment", "InitiatePaymentStep"),
        ("generate_qr_payment", "GenerateQRPaymentStep"),
        ("monitor_payment", "MonitorPaymentStep"),
        ("ticket_retrieval", "TicketRetrievalStep"),
    ],
)
async def test_real_consequential_steps_are_irreversible_and_blocked(module, cls):
    import importlib

    step_cls = getattr(importlib.import_module(f"app.plugins.bookmyshow.steps.{module}"), cls)
    assert step_cls.irreversible is True
    step = step_cls()
    ctx = make_context(dry_run=False)  # not dry run, but not approved
    with pytest.raises(IrreversibleStepBlocked):
        await step.execute(ctx)
    assert ctx.page.screenshots == 0


def test_name_list_matches_flagged_steps():
    """The workflow's fallback name list and the step flags must not drift apart."""
    import importlib
    import inspect
    import pkgutil

    import app.plugins.bookmyshow.steps as steps_pkg
    from app.plugins.bookmyshow.workflows.booking_workflow import _CONSEQUENTIAL_STEP_NAMES

    flagged = set()
    for mod in pkgutil.iter_modules(steps_pkg.__path__):
        module = importlib.import_module(f"{steps_pkg.__name__}.{mod.name}")
        for _, obj in inspect.getmembers(module, inspect.isclass):
            if obj.__module__ == module.__name__ and getattr(obj, "irreversible", False):
                flagged.add(obj().name)
    assert flagged == set(_CONSEQUENTIAL_STEP_NAMES)


def test_contact_details_and_order_summary_are_irreversible_in_booking_workflow():
    # verify_booking clicks Continue/Pay on the order summary (M6 fix).
    from app.plugins.bookmyshow.workflows.booking_workflow import BookingWorkflow

    irreversible = [s.name for s in BookingWorkflow().steps if s.irreversible]
    assert irreversible == ["contact_details", "verify_booking"]


# ---------------------------------------------------------------------------
# Workflow behaviour
# ---------------------------------------------------------------------------
def workflow_with(*steps):
    from app.plugins.bookmyshow.workflows.booking_workflow import BookingWorkflow

    wf = BookingWorkflow()
    wf.clear_steps()
    for step in steps:
        wf.add_step(step)
    return wf


class TestWorkflowGate:
    async def test_dry_run_stops_before_first_irreversible_step(self):
        a, b = RecordingStep("search"), RecordingStep("seats")
        pay, after = RecordingStep("pay", irreversible=True), RecordingStep("after")
        result = await workflow_with(a, b, pay, after).execute(make_context())
        assert a.ran and b.ran
        assert not pay.ran and not after.ran
        assert result.data["stopped_before_payment"] is True
        assert result.data["blocked_step"] == "pay"
        assert "dry run" in result.data["blocked_reason"]

    async def test_unapproved_job_stops_before_irreversible_step(self):
        pay = RecordingStep("pay", irreversible=True)
        result = await workflow_with(RecordingStep("search"), pay).execute(
            make_context(dry_run=False)
        )
        assert not pay.ran
        assert result.data["blocked_step"] == "pay"

    async def test_approval_for_other_job_does_not_unlock(self):
        approvals.approve(JOB_A)
        pay = RecordingStep("pay", irreversible=True)
        result = await workflow_with(pay).execute(make_context(JOB_B, dry_run=False))
        assert not pay.ran
        assert result.data["blocked_step"] == "pay"

    async def test_unflagged_step_with_payment_name_still_halts(self):
        pay = RecordingStep("generate_qr_payment")  # forgot irreversible = True
        result = await workflow_with(RecordingStep("search"), pay).execute(make_context())
        assert not pay.ran
        assert result.data["blocked_step"] == "generate_qr_payment"

    async def test_approved_job_runs_irreversible_step(self):
        approvals.approve(JOB_A)
        pay = RecordingStep("pay", irreversible=True)
        result = await workflow_with(RecordingStep("search"), pay).execute(
            make_context(dry_run=False)
        )
        assert pay.ran
        assert result.success
        assert not result.data.get("stopped_before_payment")


# ---------------------------------------------------------------------------
# HTTP API
# ---------------------------------------------------------------------------
@pytest.fixture
def api(monkeypatch):
    from fastapi.testclient import TestClient

    from app.api.endpoints import bookings
    from app.main import app

    calls = []

    async def fake_run_job(request_id):
        from app.jobs import get_job_store

        calls.append((request_id, get_job_store().get(request_id)))

    monkeypatch.setattr(bookings, "_run_job", fake_run_job)
    with TestClient(app) as client:
        client.calls = calls
        yield client


BOOKING = {
    "city": "Mumbai",
    "movie": "Dune",
    "show_date": (date.today() + timedelta(days=1)).isoformat(),
}


class TestApprovalAPI:
    def test_submit_defaults_to_dry_run(self, api):
        api.post("/api/bookings/", json=BOOKING)
        assert api.calls[0][1].dry_run is True

    def test_approve_unknown_job_is_404(self, api):
        assert api.post("/api/bookings/nope/approve").status_code == 404

    def test_approve_dry_run_job_is_409(self, api):
        rid = api.post("/api/bookings/", json=BOOKING).json()["request_id"]
        assert api.post(f"/api/bookings/{rid}/approve").status_code == 409
        assert not approvals.is_approved(rid)

    def test_approve_real_job_approves_only_that_job(self, api):
        rid_a = api.post("/api/bookings/", json={**BOOKING, "dry_run": False}).json()["request_id"]
        rid_b = api.post("/api/bookings/", json={**BOOKING, "dry_run": False}).json()["request_id"]
        r = api.post(f"/api/bookings/{rid_a}/approve")
        assert r.status_code == 200, r.text
        assert approvals.is_approved(rid_a)
        assert not approvals.is_approved(rid_b)
