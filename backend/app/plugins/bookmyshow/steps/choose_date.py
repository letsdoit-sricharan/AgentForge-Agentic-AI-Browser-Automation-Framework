"""
Purpose:
    Workflow step that selects a show date on BookMyShow.

Responsibilities:
    - Click the Book Tickets button on the movie detail page.
    - Pick the language in the format popup (M18): the one asked for, or
      ask the user when a firmly requested one is not offered.
    - Select the requested show date from the date filters.
    - Take screenshots at each sub-step.

Does NOT:
    - Import Playwright.
    - Contain page selectors.
"""

from __future__ import annotations

import logging

from app.plugin_framework.workflow.workflow_context import WorkflowContext
from app.plugins.bookmyshow.models.booking_request import BookingRequest
from app.plugins.bookmyshow.observation.collector import BookMyShowObserver
from app.plugins.bookmyshow.pages.movie_page import BookingNotOpen, MoviePage
from app.plugins.bookmyshow.pages.theatre_page import TheatrePage
from app.plugins.bookmyshow.state.booking_state import (
    VerifiedSelection,
    ensure_booking_state,
    save_booking_state,
)
from app.plugin_framework.steps.step_result import StepResult
from app.plugins.bookmyshow.selection.language import decide_language
from app.plugins.bookmyshow.steps.base_step import BaseBookMyShowStep
from app.plugins.bookmyshow.steps.decision_result import answer_for, ask, unavailable
from app.plugins.bookmyshow.diagnostics import save_screenshot

#: context.state key: the language the shows were listed in (read by collect_options).
SHOW_LANGUAGE_KEY = "show_language"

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

    async def perform(self, context: WorkflowContext) -> StepResult | None:
        request: BookingRequest = context.input_data["booking_request"]
        state = ensure_booking_state(context, request)
        want = getattr(request, "language", None)

        # Step A: Click Book Tickets on the movie detail page, then a format
        logger.info("  [choose_date] clicking Book Tickets...")
        movie_page = MoviePage(context)
        try:
            offered = await movie_page.open_book_tickets()
        except BookingNotOpen as exc:
            return unavailable(str(exc))
        if offered is None:  # straight to the showtimes: no language to choose
            context.state[SHOW_LANGUAGE_KEY] = {
                "language": None, "format": None, "offered": [], "requested": want,
                "note": f"The site did not show a choice of language, so I couldn't pick {want}." if want else None,
            }
        else:
            decision = decide_language(
                want, getattr(request, "language_hardness", None), offered, answer_for(context, self.name)
            )
            if decision.ask:
                return ask(decision.ask, offered)
            chosen = await movie_page.choose_format(decision.pick)
            context.state[SHOW_LANGUAGE_KEY] = {
                "language": chosen.language, "format": chosen.format, "offered": list(chosen.offered),
                "requested": want, "note": decision.note,
            }
            logger.info("  [choose_date] language %s (asked for %s)", chosen.language, want)

        await save_screenshot(context.page, "step_choose_date_after_book_tickets.png")

        # Step B: Select the requested date
        show_date_str = str(request.show_date)
        logger.info("  [choose_date] selecting date: %s", show_date_str)
        theatre_page = TheatrePage(context)
        # A date the site does not list is not open for booking (yet): say
        # so instead of failing on a missing button (M19 watches rely on it).
        await theatre_page.wait_for_theatres()
        listed = [d.label for d in (await BookMyShowObserver().collect(context.page)).date_candidates]
        if listed and show_date_str not in listed:
            return unavailable(
                f"{show_date_str} is not open for booking yet (dates listed: {', '.join(listed)}).", listed
            )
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

        await save_screenshot(context.page, "step_choose_date_after_date.png")

        logger.info("  [choose_date] date selected: %s", show_date_str)