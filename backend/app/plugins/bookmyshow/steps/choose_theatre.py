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

from app.plugin_framework.workflow.workflow_context import WorkflowContext
from app.plugins.bookmyshow.diagnostics import save_screenshot
from app.plugins.bookmyshow.models.booking_request import BookingRequest
from app.plugins.bookmyshow.observation.collector import BookMyShowObserver
from app.plugins.bookmyshow.selection.policy import SelectionStatus, apply_answer, select_theatre
from app.plugins.bookmyshow.state.booking_state import (
    VerifiedSelection,
    ensure_booking_state,
    save_booking_state,
)
from app.plugins.bookmyshow.steps.base_step import BaseBookMyShowStep
from app.plugins.bookmyshow.steps.decision_result import answer_for, result_for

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

    async def perform(self, context: WorkflowContext):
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
        decision = apply_answer(decision, answer_for(context, self.name))
        if decision.status != SelectionStatus.SELECTED or decision.candidate is None:
            # ask: the job waits for the user; unavailable: explained, not retried
            return result_for(decision, state, context)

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

        await save_screenshot(context.page, "step_choose_theatre.png")
