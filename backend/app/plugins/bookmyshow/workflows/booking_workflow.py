"""
Purpose:
    Implements the BookMyShow booking workflow.

Responsibilities:
    - Validate booking requests.
    - Execute workflow steps in order (Homepage → Seat Selection).
    - Stop before payment — no login, no UPI, no ticket download.
    - Emit SSE events for each step.
    - Return a WorkflowResult.

Does NOT:
    - Perform browser automation.
    - Import Playwright.
    - Contain page selectors.
    - Use hardcoded asyncio.sleep() pauses.
"""

from __future__ import annotations

import logging
import time

from app.plugin_framework.workflow.workflow import Workflow
from app.plugin_framework.workflow.workflow_context import WorkflowContext
from app.plugin_framework.workflow.workflow_result import WorkflowResult
from app.runtime.events.event_types import WorkflowEventType
from app.runtime.events.global_bus import global_bus
from app.runtime.events.workflow_event import WorkflowEvent
from app.plugins.bookmyshow.models.booking_request import BookingRequest
from app.plugins.bookmyshow.steps.choose_date import ChooseDateStep
from app.plugins.bookmyshow.steps.choose_seats import ChooseSeatsStep
from app.plugins.bookmyshow.steps.choose_show import ChooseShowStep
from app.plugins.bookmyshow.steps.choose_theatre import ChooseTheatreStep
from app.plugins.bookmyshow.steps.open_homepage import OpenHomepageStep
from app.plugins.bookmyshow.steps.search_movie import SearchMovieStep
from app.plugins.bookmyshow.steps.select_city import SelectCityStep
from app.plugins.bookmyshow.steps.select_movie import SelectMovieStep
from app.plugins.bookmyshow.steps.skip_food import SkipFoodStep
from app.plugins.bookmyshow.steps.contact_details import ContactDetailsStep
from app.plugins.bookmyshow.steps.verify_booking import VerifyBookingStep
from app.plugin_framework.errors import BROWSER_ERRORS
from app.plugin_framework.safety import block_reason, is_dry_run
from app.plugin_framework.steps.step_result import StepStatus
from app.plugins.bookmyshow.diagnostics import save_screenshot
from app.plugins.bookmyshow.validators.booking_validator import BookingValidator
from app.plugins.bookmyshow.state.booking_state import (
    ExecutionStatus,
    booking_state_from_dict,
    ensure_booking_state,
    load_booking_state,
    save_booking_state,
)
from app.agent.llm_monitor import LLMWorkflowMonitor

logger = logging.getLogger(__name__)

_SEP = "=" * 60

# Consequential BookMyShow steps by name. A step with one of these names is
# treated as irreversible even if it forgot to set ``irreversible = True``.
_CONSEQUENTIAL_STEP_NAMES = frozenset(
    {
        "contact_details",
        "verify_booking",
        "select_payment",
        "initiate_payment",
        "generate_qr_payment",
        "monitor_payment",
        "ticket_retrieval",
    }
)


def _is_irreversible(step) -> bool:
    return bool(getattr(step, "irreversible", False)) or step.name in _CONSEQUENTIAL_STEP_NAMES


def _page_url(page) -> str | None:
    try:
        url = page.url if page is not None else None
    except (AttributeError, *BROWSER_ERRORS):  # closed or fake page
        return None
    return url if isinstance(url, str) else None


class BookingWorkflow(Workflow):
    """
    Executes the BookMyShow booking workflow from Homepage to Seat Selection.

    Phase 11 (Stabilization): Stops cleanly at Proceed button verification.
    Payment, Login, UPI, and Ticket Download are NOT part of this workflow.
    """

    def __init__(self) -> None:
        super().__init__()

        self._validator = BookingValidator()
        self._monitor = LLMWorkflowMonitor()
        for step in self._build_steps():
            self.add_step(step)

    #: Registered under this name in the plugin (and stored on the job).
    workflow_name = "booking_workflow"

    def _build_steps(self) -> list:
        """Workflow steps in execution order.

        Payment and ticket steps are deliberately NOT registered here.
        ContactDetailsStep is irreversible: the safety gate stops the run
        before it unless the job is approved and not a dry run (see
        app.plugin_framework.safety).
        """
        return [
            OpenHomepageStep(),
            SelectCityStep(),
            SearchMovieStep(),
            SelectMovieStep(),
            ChooseDateStep(),
            ChooseTheatreStep(),
            ChooseShowStep(),
            ChooseSeatsStep(),
            SkipFoodStep(),
            ContactDetailsStep(),
            VerifyBookingStep(),
        ]

    # Hooks for the explore and commit workflows (app.plugins.bookmyshow.workflows).
    def _check_input(self, context: WorkflowContext) -> str | None:
        """Why this run cannot start, beyond the booking request itself."""
        return None

    def _completion_problem(self, context: WorkflowContext) -> str | None:
        """Why a run that went through every step still did not do its job."""
        return None

    def _extra_data(self, context: WorkflowContext) -> dict:
        """Added to the ``data`` of every result after validation."""
        return {}

    @property
    def name(self) -> str:
        return self.workflow_name

    async def execute(
        self,
        context: WorkflowContext,
    ) -> WorkflowResult:
        """
        Execute the booking workflow.

        Emits SSE events at each step boundary.
        Screenshots are saved per step.
        No hardcoded asyncio.sleep() pauses — deterministic step execution only.
        """
        request  = context.input_data.get("booking_request")
        exec_id  = context.input_data.get("request_id", "unknown")
        step_idx = 1
        workflow_start = time.perf_counter()

        def emit(
            event_type: WorkflowEventType,
            task_name: str | None = None,
            message: str | None = None,
        ) -> None:
            payload: dict = {"plugin_name": "BookMyShow"}
            if message:
                payload["message"] = message
            global_bus.publish(
                WorkflowEvent(
                    event_type=event_type,
                    execution_id=exec_id,
                    workflow_id=self.name,
                    source=self.name,
                    task_name=task_name,
                    payload=payload,
                )
            )

        # ── Workflow started ──────────────────────────────────────────
        logger.info("=" * 60)
        logger.info("WORKFLOW_STARTED  | %s  [%d steps]", self.name.upper(), len(self.steps))
        logger.info("=" * 60)
        emit(WorkflowEventType.WORKFLOW_STARTED)

        # ── Input validation ──────────────────────────────────────────
        if not isinstance(request, BookingRequest):
            msg = "Booking request not found in context."
            emit(WorkflowEventType.WORKFLOW_FAILED, message=msg)
            return WorkflowResult(success=False, message=msg)

        validation = self._validator.validate(request)
        if not validation.valid:
            emit(WorkflowEventType.WORKFLOW_FAILED, message=validation.message)
            return WorkflowResult(success=False, message=validation.message)
        problem = self._check_input(context)
        if problem:
            emit(WorkflowEventType.WORKFLOW_FAILED, message=problem)
            return WorkflowResult(success=False, message=problem)

        logger.info(
            "request validated: city=%s movie=%s date=%s tickets=%d",
            request.city,
            request.movie,
            request.show_date,
            request.ticket_count,
        )

        # Resuming a job: restore the state saved at its last checkpoint.
        # ``job_control`` (app.jobs.runner.JobCheckpointer) is optional; without
        # it the workflow runs as before, from the first step, with no checkpoints.
        resume_from = int(context.input_data.get("resume_from") or 0)
        control = context.input_data.get("job_control")
        saved_state = context.input_data.get("booking_state")
        if saved_state and load_booking_state(context) is None:
            save_booking_state(context, booking_state_from_dict(saved_state))
        if resume_from:
            logger.info("Resuming at step %d of %d", resume_from + 1, len(self.steps))

        booking_state = ensure_booking_state(context, request)
        booking_state.execution_status = ExecutionStatus.RUNNING
        save_booking_state(context, booking_state)

        # ── Step execution ────────────────────────────────────────────
        # Every irreversible step passes the safety gate. Without an approval
        # for this job (or in dry run, the default) the run stops cleanly
        # before the first irreversible step.
        _MAX_RECOVERY_ATTEMPTS = 2
        # One monitor per run, so each job gets its own LLM budget. Test
        # doubles without ``for_job`` are used as they are.
        for_job = getattr(self._monitor, "for_job", None)
        monitor = for_job() if callable(for_job) else self._monitor

        for index, step in enumerate(self.steps):
            if index < resume_from:
                continue

            # Step boundary: a cancel requested while the job ran takes effect here.
            if control is not None and await control.cancel_requested():
                save_booking_state(context, booking_state)
                msg = f"Cancelled before step '{step.name}'."
                emit(WorkflowEventType.WORKFLOW_CANCELLED, task_name=step.name, message=msg)
                logger.info("WORKFLOW_CANCELLED | before %s", step.name)
                return WorkflowResult(
                    success=False,
                    message=msg,
                    data={
                        **self._extra_data(context),
                        "booking_state": booking_state.to_dict(),
                        "cancelled": True,
                        "step": step.name,
                    },
                )

            irreversible = _is_irreversible(step)
            reason = block_reason(step, context, irreversible=irreversible)
            # Blocked only for lack of approval (not a dry run): the job can
            # wait for one and continue from this step.
            needs_approval = reason is not None and not is_dry_run(context)
            if reason is not None or booking_state.payment_boundary_reached:
                reason = reason or "payment boundary already reached"
                booking_state.payment_boundary_reached = True
                booking_state.execution_status = ExecutionStatus.STOPPED_BEFORE_PAYMENT
                save_booking_state(context, booking_state)
                msg = (
                    f"Stopped before irreversible step '{step.name}' ({reason}). "
                    "No contact details were submitted and no payment was started."
                )
                emit(WorkflowEventType.WORKFLOW_COMPLETED, message=msg)
                logger.info("WORKFLOW_STOPPED_BEFORE_PAYMENT | %s | %s", step.name, reason)
                return WorkflowResult(
                    success=True,
                    message=msg,
                    data={
                        **self._extra_data(context),
                        "booking_state": booking_state.to_dict(),
                        "stopped_before_payment": True,
                        "blocked_step": step.name,
                        "blocked_reason": reason,
                        "needs_approval": needs_approval,
                    },
                )

            if control is not None:
                await control.step_started(index, step.name, irreversible)
            emit(WorkflowEventType.TASK_STARTED, task_name=step.name)
            step_start = time.perf_counter()
            consequential_before = booking_state.consequential_action_taken

            result = await step.execute(context)

            duration = time.perf_counter() - step_start

            # A step that cannot decide on its own asks the user. This is not
            # a failure: no recovery, no retry; the job waits for an answer.
            if getattr(result, "status", None) is StepStatus.NEEDS_INPUT:
                booking_state.execution_status = ExecutionStatus.BLOCKED
                booking_state.failure = None
                save_booking_state(context, booking_state)
                emit(
                    WorkflowEventType.WORKFLOW_NEEDS_INPUT,
                    task_name=step.name,
                    message=result.question,
                )
                logger.info("WORKFLOW_NEEDS_INPUT | %s | %s", step.name, result.question)
                return WorkflowResult(
                    success=False,
                    message=f"Needs input at step '{step.name}': {result.question}",
                    data={
                        **self._extra_data(context),
                        "booking_state": booking_state.to_dict(),
                        "needs_input": True,
                        "question": result.question,
                        "choices": list((result.data or {}).get("choices") or []),
                        "step": step.name,
                    },
                )

            # Do not retry or invoke LLM recovery if a consequential action or
            # payment-boundary encounter already occurred during this step.
            # Nor when the request cannot be met on this page (sold out, no
            # matching theatre...): a retry would only repeat the same answer.
            unavailable = bool((result.data or {}).get("unavailable"))
            can_attempt_recovery = (
                not result.success
                and not unavailable
                and not _is_irreversible(step)
                and not booking_state.payment_boundary_reached
                and not (booking_state.consequential_action_taken and not consequential_before)
            )

            # ── LLM recovery loop (non-payment, pre-consequential steps only) ──
            if can_attempt_recovery:
                recovery_attempts = 0

                while not result.success and recovery_attempts < _MAX_RECOVERY_ATTEMPTS:
                    if booking_state.payment_boundary_reached or (
                        booking_state.consequential_action_taken and not consequential_before
                    ):
                        break
                    recovery_attempts += 1
                    logger.warning(
                        "Step '%s' failed (attempt %d/%d): %s — invoking LLM monitor.",
                        step.name, recovery_attempts, _MAX_RECOVERY_ATTEMPTS, result.message,
                    )

                    # Ask LLM (or heuristic fallback) for a recovery action
                    recovery = await monitor.analyze_failure_and_recover(
                        context.page, step.name, result.message
                    )

                    emit(
                        WorkflowEventType.STEP_RECOVERY_ATTEMPTED,
                        task_name=step.name,
                        message=(
                            f"[{recovery.action}] {recovery.reasoning} "
                            f"(confidence={recovery.confidence:.0%})"
                        ),
                    )
                    logger.info(
                        "LLM recovery decision: action=%s target='%s' confidence=%.2f",
                        recovery.action, recovery.target_text_or_selector, recovery.confidence,
                    )

                    # Hard ABORT — no retry possible
                    if recovery.action == "ABORT":
                        emit(
                            WorkflowEventType.STEP_RECOVERY_FAILED,
                            task_name=step.name,
                            message=f"LLM determined failure is unrecoverable: {recovery.reasoning}",
                        )
                        break  # exit inner loop; handled by outer failure block below

                    # SKIP_STEP cannot satisfy a failed postcondition.
                    if recovery.action == "SKIP_STEP":
                        emit(
                            WorkflowEventType.STEP_RECOVERY_FAILED,
                            task_name=step.name,
                            message=(
                                "SKIP_STEP was refused because the step postcondition "
                                f"is still unmet: {recovery.reasoning}"
                            ),
                        )
                        break

                    # DISMISS_MODAL / CLICK_ELEMENT / RETRY — execute then retry step
                    applied = await monitor.execute_recovery(context.page, recovery)
                    if not applied:
                        logger.warning("Recovery action '%s' could not be applied.", recovery.action)
                        # Try next recovery attempt with fresh page state
                        continue

                    # Retry the step once after recovery
                    result = await step.execute(context)
                    if result.success:
                        emit(
                            WorkflowEventType.STEP_RECOVERY_SUCCEEDED,
                            task_name=step.name,
                            message=f"Step recovered after '{recovery.action}': {recovery.reasoning}",
                        )
                        break
                    # else: loop continues for next recovery attempt

                if not result.success:
                    emit(
                        WorkflowEventType.STEP_RECOVERY_FAILED,
                        task_name=step.name,
                        message=f"Step could not be recovered after {recovery_attempts} attempt(s).",
                    )

            # ── Per-step numbered screenshot ────────────────────────────
            if await save_screenshot(context.page, f"{step_idx:02d}_{step.name}.png"):
                step_idx += 1

            if not result.success:
                # Failure screenshot
                await save_screenshot(context.page, "WORKFLOW_FAILURE.png")

                msg = f"Workflow failed at step '{step.name}': {result.message}"
                booking_state.execution_status = ExecutionStatus.FAILED
                booking_state.failure = msg
                save_booking_state(context, booking_state)
                emit(
                    WorkflowEventType.TASK_FAILED,
                    task_name=step.name,
                    message=f"{result.message} (duration: {duration:.2f}s)",
                )
                emit(WorkflowEventType.WORKFLOW_FAILED, message=msg)

                logger.error("WORKFLOW_FAILED at '%s' after %.2fs", step.name, duration)
                failure_data = {**self._extra_data(context), "booking_state": booking_state.to_dict()}
                if unavailable:
                    failure_data["unavailable"] = True
                    failure_data["choices"] = list(result.data.get("choices") or [])
                return WorkflowResult(success=False, message=msg, data=failure_data)

            emit(
                WorkflowEventType.TASK_COMPLETED,
                task_name=step.name,
                message=f"duration: {duration:.2f}s",
            )
            # Checkpoint: a resumed job continues after this step.
            if control is not None:
                await control.step_finished(
                    index, step.name, booking_state.to_dict(), _page_url(context.page)
                )

        # ── Workflow complete ─────────────────────────────────────────
        total_duration = time.perf_counter() - workflow_start
        problem = self._completion_problem(context)
        if problem:
            booking_state.execution_status = ExecutionStatus.FAILED
            booking_state.failure = problem
            save_booking_state(context, booking_state)
            emit(WorkflowEventType.WORKFLOW_FAILED, message=problem)
            return WorkflowResult(
                success=False,
                message=problem,
                data={**self._extra_data(context), "booking_state": booking_state.to_dict()},
            )
        booking_state.execution_status = ExecutionStatus.COMPLETED
        save_booking_state(context, booking_state)
        msg = (
            f"Workflow '{self.name}' completed in {total_duration:.1f}s "
            "without entering payment."
        )
        emit(WorkflowEventType.WORKFLOW_COMPLETED, message=msg)

        logger.info("=" * 60)
        logger.info(
            "WORKFLOW_COMPLETED  | %s  total=%.1fs",
            self.name.upper(),
            total_duration,
        )
        logger.info("=" * 60)

        return WorkflowResult(
            success=True,
            message=msg,
            data={**self._extra_data(context), "booking_state": booking_state.to_dict()},
        )
