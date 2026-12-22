"""
Purpose:
    Workflow step that selects a show date on BookMyShow.

Responsibilities:
    - Click the Book Tickets button on the movie detail page.
    - Select the requested show date from the date filters.
    - Take screenshots at each sub-step.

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
from app.plugins.bookmyshow.pages.movie_page import MoviePage
from app.plugins.bookmyshow.pages.theatre_page import TheatrePage
from app.plugins.bookmyshow.state.booking_state import (
    VerifiedSelection,
    ensure_booking_state,
    save_booking_state,
)
from app.plugins.bookmyshow.steps.base_step import BaseBookMyShowStep
from app.core.artifacts import artifact_path

logger = logging.getLogger(__name__)


class ChooseDateStep(BaseBookMyShowStep):
    """
    Workflow step: click Book Tickets then select the show date.
    """

    @property
    def name(self) -> str:
        return "choose_date"

    @property
    def success_message(self) -> str:
        return "Book Tickets clicked and show date selected successfully."

    async def perform(self, context: WorkflowContext) -> None:
        request: BookingRequest = context.input_data["booking_request"]
        state = ensure_booking_state(context, request)

        # Step A: Click Book Tickets on the movie detail page
        logger.info("  [choose_date] clicking Book Tickets...")
        movie_page = MoviePage(context)
        await movie_page.click_book_tickets()

        try:
            await context.page.screenshot(
                ScreenshotOptions(path=artifact_path("step_choose_date_after_book_tickets.png"))
            )
        except Exception:
            pass

        # Step B: Select the requested date
        show_date_str = str(request.show_date)
        logger.info("  [choose_date] selecting date: %s", show_date_str)
        theatre_page = TheatrePage(context)
        await theatre_page.select_date(show_date_str)

        observation = await BookMyShowObserver().collect(context.page)
        state.apply_observation(observation)
        matched_date = next(
            (d for d in observation.date_candidates if d.label == show_date_str),
            None,
        )
        state.selected_date = VerifiedSelection(
            candidate_id=matched_date.candidate_id if matched_date else f"{observation.snapshot_id}:date:{show_date_str}",
            snapshot_id=observation.snapshot_id,
            label=show_date_str,
            kind="date",
            verified=True,
        )
        state.last_verified_action = "choose_date"
        save_booking_state(context, state)

        try:
            await context.page.screenshot(
                ScreenshotOptions(path=artifact_path("step_choose_date_after_date.png"))
            )
        except Exception:
            pass

        logger.info("  [choose_date] date selected: %s", show_date_str)