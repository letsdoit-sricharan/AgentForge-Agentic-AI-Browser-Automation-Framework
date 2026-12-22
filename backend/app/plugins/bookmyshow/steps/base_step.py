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

import logging
import time
from abc import abstractmethod

from app.browser_engine.models.screenshot_options import ScreenshotOptions
from app.plugin_framework.safety import ensure_allowed
from app.plugin_framework.steps.step_result import StepResult
from app.plugin_framework.steps.workflow_step import WorkflowStep
from app.plugin_framework.workflow.workflow_context import WorkflowContext
from app.plugins.bookmyshow.diagnostics import capture_failure_state
from app.core.artifacts import artifact_path

logger = logging.getLogger(__name__)

# Separator for log readability
_SEP = "-" * 60


def _success_text(step: BaseBookMyShowStep) -> str:
    """Accept either a property or a plain method named success_message."""
    message = step.success_message
    if callable(message):
        message = message()
    return str(message)


class BaseBookMyShowStep(WorkflowStep):
    """
    Base class for all BookMyShow workflow steps.

    Provides structured logging (STEP_STARTED / STEP_PASSED / STEP_FAILED),
    per-step timing, and automatic failure diagnostics capture.
    """

    @property
    @abstractmethod
    def success_message(self) -> str:
        """Message returned when the step succeeds."""

    @abstractmethod
    async def perform(
        self,
        context: WorkflowContext,
    ) -> None:
        """Perform the actual step logic. Raises on failure."""

    async def execute(
        self,
        context: WorkflowContext,
    ) -> StepResult:
        """
        Execute the workflow step with structured logging and diagnostics.
        """
        # Safety gate first: an irreversible step that is not approved for
        # this job must not touch the page at all, whoever calls it.
        ensure_allowed(self, context)

        step_name = self.name
        start = time.perf_counter()

        # -- STEP STARTED ----------------------------------------------
        logger.info("-" * 60)
        logger.info("STEP_STARTED  | %s", step_name.upper())
        logger.info("-" * 60)

        # Capture "before" screenshot
        try:
            path = artifact_path(f"step_{step_name}_before.png")
            await context.page.screenshot(ScreenshotOptions(path=path))
            logger.info("  screenshot  | %s", path)
        except Exception as e:
            logger.debug("  screenshot before failed: %s", e)

        try:
            outcome = await self.perform(context)
            if isinstance(outcome, StepResult):
                if not outcome.success:
                    duration = time.perf_counter() - start
                    try:
                        await capture_failure_state(context.page, step_name)
                    except Exception:
                        pass
                    logger.error("STEP_FAILED   | %s  (%.2fs)", step_name.upper(), duration)
                    logger.error("  cause       | %s", outcome.message)
                    logger.info("-" * 60)
                    return outcome
                duration = time.perf_counter() - start
                logger.info("STEP_PASSED   | %s  (%.2fs)", step_name.upper(), duration)
                logger.info("  message     | %s", outcome.message or _success_text(self))
                logger.info("-" * 60)
                return StepResult(
                    success=True,
                    message=outcome.message or _success_text(self),
                    data=outcome.data,
                )
            if outcome is False:
                duration = time.perf_counter() - start
                try:
                    await capture_failure_state(context.page, step_name)
                except Exception:
                    pass
                message = f"Step '{step_name}' reported that its postcondition was not satisfied."
                logger.error("STEP_FAILED   | %s  (%.2fs)", step_name.upper(), duration)
                logger.error("  cause       | %s", message)
                logger.info("-" * 60)
                return StepResult(success=False, message=message)

            duration = time.perf_counter() - start

            # Capture "after" screenshot
            try:
                path = artifact_path(f"step_{step_name}_after.png")
                await context.page.screenshot(ScreenshotOptions(path=path))
                logger.info("  screenshot  | %s", path)
            except Exception as e:
                logger.debug("  screenshot after failed: %s", e)

            # -- STEP PASSED -------------------------------------------
            resolved_message = _success_text(self)
            logger.info("STEP_PASSED   | %s  (%.2fs)", step_name.upper(), duration)
            logger.info("  message     | %s", resolved_message)
            logger.info("-" * 60)

            return StepResult(
                success=True,
                message=resolved_message,
            )

        except Exception as exc:
            duration = time.perf_counter() - start

            # Capture diagnostics on failure
            try:
                await capture_failure_state(context.page, step_name)
            except Exception as diag_e:
                logger.debug("  diagnostics capture failed: %s", diag_e)

            # -- STEP FAILED -------------------------------------------
            logger.error("STEP_FAILED   | %s  (%.2fs)", step_name.upper(), duration)
            logger.error("  cause       | %s", exc)
            logger.info("-" * 60)

            return StepResult(
                success=False,
                message=str(exc),
            )
