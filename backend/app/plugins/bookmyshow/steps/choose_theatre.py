"""
Purpose:
    Workflow step that selects a theatre on BookMyShow.

Responsibilities:
    - Wait for theatres to appear on the showtimes page.
    - Locate the preferred theatre (with fuzzy fallback).
    - Log the theatre found.

Does NOT:
    - Import Playwright.
    - Contain page selectors.
"""

from __future__ import annotations

import logging

from app.browser_engine.models.screenshot_options import ScreenshotOptions
from app.plugin_framework.workflow.workflow_context import WorkflowContext
from app.plugins.bookmyshow.models.booking_request import BookingRequest
from app.plugins.bookmyshow.observation.collector import BookMyShowObserver
from app.plugins.bookmyshow.selection.policy import SelectionStatus, select_theatre
from app.plugins.bookmyshow.state.booking_state import (
    ExecutionStatus,
    VerifiedSelection,
    ensure_booking_state,
    save_booking_state,
)
from app.plugins.bookmyshow.steps.base_step import BaseBookMyShowStep
from app.core.artifacts import artifact_path

logger = logging.getLogger(__name__)


class ChooseTheatreStep(BaseBookMyShowStep):
    """
    Workflow step: locate and record the preferred theatre on the listing page.
    """

    @property
    def name(self) -> str:
        return "choose_theatre"

    @property
    def success_message(self) -> str:
        return "Theatre located successfully."

    async def perform(self, context: WorkflowContext) -> None:
        request: BookingRequest = context.input_data["booking_request"]
        state = ensure_booking_state(context, request)
        preferred = state.constraints.theatre.value
        logger.info(
            "  [choose_theatre] preference: %s",
            preferred if preferred else "unspecified",
        )

        observation = await BookMyShowObserver().collect(context.page)
        state.apply_observation(observation)
        decision = select_theatre(observation, state.constraints)
        if decision.status != SelectionStatus.SELECTED or decision.candidate is None:
            state.execution_status = ExecutionStatus.BLOCKED
            state.failure = decision.reason
            save_booking_state(context, state)
            raise RuntimeError(decision.reason)

        chosen = decision.candidate
        state.selected_theatre = VerifiedSelection(
            candidate_id=chosen.candidate_id,
            snapshot_id=chosen.snapshot_id,
            label=chosen.label,
            kind="theatre",
            verified=True,
        )
        state.last_verified_action = "select_theatre"
        state.failure = None
        save_booking_state(context, state)
        logger.info("  [choose_theatre] observed theatre: '%s'", chosen.label)

        try:
            await context.page.screenshot(
                ScreenshotOptions(path=artifact_path("step_choose_theatre.png"))
            )
        except Exception:
            pass