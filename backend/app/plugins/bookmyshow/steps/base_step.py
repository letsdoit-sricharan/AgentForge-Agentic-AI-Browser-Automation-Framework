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
from pathlib import Path

from app.browser_engine.models.screenshot_options import ScreenshotOptions
from app.plugin_framework.steps.step_result import StepResult
from app.plugin_framework.steps.workflow_step import WorkflowStep
from app.plugin_framework.workflow.workflow_context import WorkflowContext
from app.plugins.bookmyshow.diagnostics import capture_failure_state

logger = logging.getLogger(__name__)

# Separator for log readability
_SEP = "-" * 60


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
        step_name = self.name
        start = time.perf_counter()

        # -- STEP STARTED ----------------------------------------------
        logger.info("-" * 60)
        logger.info("STEP_STARTED  | %s", step_name.upper())
        logger.info("-" * 60)

        # Capture "before" screenshot
        try:
            path = Path(f"step_{step_name}_before.png")
            await context.page.screenshot(ScreenshotOptions(path=path))
            logger.info("  screenshot  | %s", path)
        except Exception as e:
            logger.debug("  screenshot before failed: %s", e)

        try:
            await self.perform(context)

            duration = time.perf_counter() - start

            # Capture "after" screenshot
            try:
                path = Path(f"step_{step_name}_after.png")
                await context.page.screenshot(ScreenshotOptions(path=path))
                logger.info("  screenshot  | %s", path)
            except Exception as e:
                logger.debug("  screenshot after failed: %s", e)

            # -- STEP PASSED -------------------------------------------
            logger.info("STEP_PASSED   | %s  (%.2fs)", step_name.upper(), duration)
            logger.info("  message     | %s", self.success_message)
            logger.info("-" * 60)

            return StepResult(
                success=True,
                message=self.success_message,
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
