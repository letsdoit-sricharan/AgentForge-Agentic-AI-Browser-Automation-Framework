"""
Commit step: open the seat map of the show the user chose during explore.

The commit workflow starts here, from ``context.input_data["chosen_option"]``
(an option returned by the explore workflow). It goes straight to the
option's seat-layout URL and checks that the page is that show before any
seat is touched. It records the chosen date, theatre and show as the job's
selections.
"""

from __future__ import annotations

import logging

from app.plugin_framework.workflow.workflow_context import WorkflowContext
from app.plugins.bookmyshow.observation.collector import BookMyShowObserver
from app.plugins.bookmyshow.pages.seat_page import SeatPage
from app.plugins.bookmyshow.state.booking_state import (
    BrowserStage,
    VerifiedSelection,
    ensure_booking_state,
    save_booking_state,
)
from app.plugins.bookmyshow.steps.base_step import BaseBookMyShowStep
from app.plugins.bookmyshow.steps.collect_options import _same_show

logger = logging.getLogger(__name__)


class OpenChosenShowStep(BaseBookMyShowStep):
    """Workflow step: open the chosen option's seat map and confirm it is that show."""

    @property
    def name(self) -> str:
        return "open_chosen_show"

    @property
    def success_message(self) -> str:
        return "Seat map of the chosen show opened."

    async def perform(self, context: WorkflowContext) -> None:
        request = context.input_data["booking_request"]
        option = context.input_data.get("chosen_option") or {}
        url = (option.get("seat_map") or {}).get("seat_layout_url")
        if not url:
            raise RuntimeError("No chosen option with a seat map; the commit cannot start.")
        state = ensure_booking_state(context, request)
        page = context.page

        logger.info("  [open_chosen_show] %s %s -> %s", option.get("theatre"), option.get("time"), url)
        await page.goto(url)
        seat_page = SeatPage(context)
        if not await seat_page.wait_for_canvas(
            timeout_sec=30.0, ticket_count=int(state.constraints.ticket_count or 1)
        ):
            raise RuntimeError("The chosen show's seat map did not load.")

        observation = await BookMyShowObserver().collect(page)
        state.apply_observation(observation)
        save_booking_state(context, state)
        if observation.stage != BrowserStage.SEAT_SELECTION:
            raise RuntimeError(
                f"Expected the seat map of the chosen show, observed stage '{observation.stage.value}'."
            )
        mismatch = _same_show(option, observation)
        if mismatch:
            raise RuntimeError(f"This is not the chosen show: {mismatch}.")
        if observation.observed_date and option.get("date") and observation.observed_date != option["date"]:
            raise RuntimeError(
                f"This is not the chosen show: the seat page shows date '{observation.observed_date}'."
            )

        def chosen(kind: str, label: str) -> VerifiedSelection:
            return VerifiedSelection(
                candidate_id=option["option_id"],
                snapshot_id=observation.snapshot_id,
                label=label,
                kind=kind,
                verified=True,
            )

        if option.get("date"):
            state.selected_date = chosen("date", option["date"])
        state.selected_theatre = chosen("theatre", option["theatre"])
        state.selected_show = chosen("showtime", option["time"])
        state.last_verified_action = "open_chosen_show"
        state.failure = None
        save_booking_state(context, state)
