"""
Purpose:
    Defines the reusable base class for all BookMyShow workflow steps.

Responsibilities:
    - Provide common execution flow with structured logging.
    - Emit STEP_STARTED, STEP_PASSED, STEP_FAILED with timing and screenshots.
    - Standardize error handling and failure diagnostics.
    - Reduce duplicate code across all BookMyShow steps.

Does NOT:
    - Perform browser automation.
    - Import Playwright.
    - Contain page-specific logic.
"""

from __future__ import annotations

import asyncio
import logging
import time
from abc import abstractmethod

from app.plugin_framework.safety import IrreversibleStepBlocked, ensure_allowed
from app.plugin_framework.steps.step_result import StepResult, StepStatus
from app.plugin_framework.steps.workflow_step import WorkflowStep
from app.plugin_framework.workflow.workflow_context import WorkflowContext
from app.plugins.bookmyshow.diagnostics import capture_failure_state, save_screenshot

logger = logging.getLogger(__name__)

# Separator for log readability
_SEP = "-" * 60


def _success_text(step: BaseBookMyShowStep) -> str:
    """Accept either a property or a plain method named success_message."""
    message = step.success_message
    if callable(message):
        message = message()
    return str(message)


class StepTimeoutError(Exception):
    """A step's whole run exceeded its ``timeout_seconds``."""


class BaseBookMyShowStep(WorkflowStep):
    """
    Base class for all BookMyShow workflow steps.

    The step contract (M3). ``execute()`` runs, in order:

    1. the safety gate (irreversible steps need an approved, non-dry-run job);
    2. ``precondition()``: return a reason string if the step cannot start;
    3. ``perform()`` (the step's ``run``) under ``timeout_seconds``;
    4. ``postcondition()``: return a reason string if the step did not
       achieve its effect. A step whose postcondition fails is reported as
       FAILED, never as success.

    The result is always a structured ``StepResult``: ok, failed(reason) or
    needs_input(question). ``perform()`` may return a StepResult, True/None
    (success), or False (failure), or raise.
    """

    #: Upper bound for one run of ``perform()``. None disables the timeout.
    timeout_seconds: float | None = 120.0

    @property
    @abstractmethod
    def success_message(self) -> str:
        """Message returned when the step succeeds."""

    async def precondition(self, context: WorkflowContext) -> str | None:
        """Return why the step cannot start, or None if it can."""
        return None

    @abstractmethod
    async def perform(
        self,
        context: WorkflowContext,
    ) -> StepResult | bool | None:
        """Perform the actual step logic. Raise or return a failure on error."""

    async def postcondition(self, context: WorkflowContext) -> str | None:
        """Return why the step's effect is missing, or None if it is there."""
        return None

    async def goal_reached(self, context: WorkflowContext) -> bool | None:
        """Always None: a repair is confirmed by rerunning the step.

        BookMyShow steps record what they read (city, movie, show, seats) in
        the booking state while they run, so seeing their effect on the page
        is not enough; the step itself has to run to completion.
        """
        return None

    async def _perform_with_timeout(self, context: WorkflowContext) -> StepResult | bool | None:
        if self.timeout_seconds is None:
            return await self.perform(context)
        start = time.perf_counter()
        try:
            return await asyncio.wait_for(self.perform(context), self.timeout_seconds)
        except asyncio.TimeoutError as exc:
            # Distinguish our deadline from a timeout raised inside perform().
            if time.perf_counter() - start >= self.timeout_seconds:
                raise StepTimeoutError(
                    f"Step '{self.name}' timed out after {self.timeout_seconds:g}s"
                ) from exc
            raise

    def _normalise(self, outcome: StepResult | bool | None) -> StepResult:
        if isinstance(outcome, StepResult):
            if outcome.status is StepStatus.OK and not outcome.message:
                return StepResult.ok(_success_text(self), outcome.data)
            return outcome
        if outcome is False:
            return StepResult.failed(
                f"Step '{self.name}' reported that its postcondition was not satisfied."
            )
        return StepResult.ok(_success_text(self))

    async def _fail(
        self,
        context: WorkflowContext,
        result: StepResult,
        start: float,
    ) -> StepResult:
        duration = time.perf_counter() - start
        await capture_failure_state(context.page, self.name)  # never raises
        logger.error("STEP_FAILED   | %s  (%.2fs)", self.name.upper(), duration)
        logger.error("  cause       | %s", result.message)
        logger.info(_SEP)
        return result

    async def execute(
        self,
        context: WorkflowContext,
    ) -> StepResult:
        """Run the step contract and return a structured result."""
        # Safety gate first: an irreversible step that is not approved for
        # this job must not touch the page at all, whoever calls it.
        ensure_allowed(self, context)

        step_name = self.name
        start = time.perf_counter()

        logger.info(_SEP)
        logger.info("STEP_STARTED  | %s", step_name.upper())
        logger.info(_SEP)
        await save_screenshot(context.page, f"step_{step_name}_before.png")

        try:
            reason = await self.precondition(context)
            if reason:
                return await self._fail(
                    context, StepResult.failed(f"precondition not met: {reason}"), start
                )

            result = self._normalise(await self._perform_with_timeout(context))

            if result.status is StepStatus.NEEDS_INPUT:
                logger.info("STEP_NEEDS_INPUT | %s | %s", step_name.upper(), result.question)
                logger.info(_SEP)
                return result
            if result.status is StepStatus.FAILED:
                return await self._fail(context, result, start)

            reason = await self.postcondition(context)
            if reason:
                return await self._fail(
                    context,
                    StepResult.failed(f"postcondition not met: {reason}", data=result.data),
                    start,
                )
        except IrreversibleStepBlocked:
            raise  # never turn a safety refusal into an ordinary failure
        except Exception as exc:
            # Step boundary: any error becomes a structured failure, with the
            # traceback logged so bugs stay visible.
            logger.exception("step %s raised", step_name)
            return await self._fail(context, StepResult.failed(str(exc), error=exc), start)

        duration = time.perf_counter() - start
        await save_screenshot(context.page, f"step_{step_name}_after.png")
        logger.info("STEP_PASSED   | %s  (%.2fs)", step_name.upper(), duration)
        logger.info("  message     | %s", result.message)
        logger.info(_SEP)
        return result
