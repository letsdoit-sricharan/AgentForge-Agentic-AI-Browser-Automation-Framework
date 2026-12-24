"""
Purpose:
    Workflow step that selects a showtime on BookMyShow.

Responsibilities:
    - Select the preferred showtime.
    - Verify navigation to the seat layout or terms page.
    - Accept terms if the popup appears.
    - Retry once with a fallback (first available) show on failure.

Does NOT:
    - Import Playwright.
    - Contain page selectors.
"""

from __future__ import annotations

import logging

from app.plugin_framework.workflow.workflow_context import WorkflowContext
from app.plugins.bookmyshow.observation.collector import BookMyShowObserver
from app.plugins.bookmyshow.pages.theatre_page import TheatrePage
from app.plugins.bookmyshow.selection.policy import (
    SelectionStatus,
    apply_answer,
    select_showtime,
    with_theatre,
)
from app.plugins.bookmyshow.selection.selector import ShowtimeSelector
from app.plugins.bookmyshow.state.booking_state import (
    ExecutionStatus,
    ensure_booking_state,
    save_booking_state,
)
from app.plugins.bookmyshow.steps.base_step import BaseBookMyShowStep
from app.plugins.bookmyshow.steps.decision_result import answer_for, result_for
from app.plugins.bookmyshow.diagnostics import save_screenshot

logger = logging.getLogger(__name__)


class ChooseShowStep(BaseBookMyShowStep):
    """
    Workflow step: select the preferred showtime and confirm the seat layout loads.
    """

    @property
    def name(self) -> str:
        return "choose_show"

    @property
    def success_message(self) -> str:
        return "Showtime selected and seat layout confirmed."

    async def perform(self, context: WorkflowContext):
        request = context.input_data.get("booking_request")
        state = ensure_booking_state(context, request)
        show_time = state.constraints.show_time.value
        theatre = state.constraints.theatre.value
        logger.info(
            "  [choose_show] preferences time=%s theatre=%s",
            show_time if show_time else "unspecified",
            theatre if theatre else "unspecified",
        )

        observer = BookMyShowObserver()
        observation = await observer.collect(context.page)
        state.apply_observation(observation)
        constraints = state.constraints
        if state.selected_theatre is not None:
            # The theatre is already chosen (by the policy or the user's answer).
            constraints = with_theatre(constraints, state.selected_theatre.label)
        decision = select_showtime(observation, constraints)
        decision = apply_answer(decision, answer_for(context, self.name))
        if decision.status != SelectionStatus.SELECTED:
            # ask: the job waits for the user; unavailable: explained, not retried
            return result_for(decision, state, context)

        outcome = await ShowtimeSelector(observer).select(
            context.page,
            state,
            decision,
            context=context,
        )
        save_booking_state(context, state)
        if outcome.status != SelectionStatus.SELECTED or state.selected_show is None:
            state.execution_status = ExecutionStatus.FAILED
            save_booking_state(context, state)
            raise RuntimeError(outcome.reason)

        if not state.selected_show.verified:
            raise RuntimeError("Showtime selection was not independently verified.")

        await save_screenshot(context.page, "step_choose_show.png")

        # Accept terms if present
        await TheatrePage(context).accept_terms()

        logger.info("  [choose_show] show confirmed, URL: %s", context.page.url)