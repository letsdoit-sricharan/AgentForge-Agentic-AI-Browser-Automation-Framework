"""
Purpose:
    Workflow step that searches for a movie by name on BookMyShow.

Responsibilities:
    - Type the movie name into the search box.
    - Wait for and select the matching movie from search results.
    - Verify selection succeeded.
    - Capture screenshots and diagnostics.

Does NOT:
    - Import Playwright.
    - Contain page selectors.
"""

from __future__ import annotations

import logging

from app.plugin_framework.workflow.workflow_context import WorkflowContext
from app.plugins.bookmyshow.models.booking_request import BookingRequest
from app.plugins.bookmyshow.pages.movie_page import MoviePage
from app.plugins.bookmyshow.state.booking_state import (
    BrowserStage,
    ensure_booking_state,
    save_booking_state,
)
from app.plugins.bookmyshow.selection.policy import Outcome
from app.plugins.bookmyshow.steps.base_step import BaseBookMyShowStep
from app.plugins.bookmyshow.steps.decision_result import answer_for, ask, unavailable
from app.plugins.bookmyshow.diagnostics import save_screenshot
from app.plugin_framework.errors import BROWSER_ERRORS

logger = logging.getLogger(__name__)


class SearchMovieStep(BaseBookMyShowStep):
    """
    Workflow step: search for a movie by name and select it from results.
    """

    @property
    def name(self) -> str:
        return "search_movie"

    @property
    def success_message(self) -> str:
        return "Movie found and selected successfully."

    async def perform(
        self,
        context: WorkflowContext,
    ):

        request: BookingRequest = context.input_data[
            "booking_request"
        ]
        state = ensure_booking_state(context, request)

        page = MoviePage(context)

        logger.info(f"Searching movie: {request.movie}")
        await save_screenshot(page.page, "03_search_movie.png", full_page=True)
        await page.search_movie(request.movie)
        
        await save_screenshot(page.page, "04_search_box.png")

        logger.info("Waiting for suggestions")
        try:
            await page.wait_for_search_results()
        except RuntimeError:
            if not await page.search_again(request.movie):
                raise
        
        await save_screenshot(page.page, "05_search_results.png")

        logger.info("Suggestions found")
        match = await page.select_movie(request.movie, answer_for(context, self.name))
        if match.outcome is not Outcome.SELECTED:
            state.failure = None if match.outcome is Outcome.ASK else match.reason
            save_booking_state(context, state)
            if match.outcome is Outcome.ASK:
                choices = "\n".join(f"{i}. {o}" for i, o in enumerate(match.options, 1))
                return ask(f"{match.reason}\n{choices}\nAnswer with a number or a name.", match.options)
            return unavailable(match.reason)
        
        logger.info("Selected movie")
        await save_screenshot(page.page, "06_selected_movie.png")

        logger.info("Navigating to movie page")
        is_verified = await page.verify_movie_page(request.movie)
        
        if not is_verified:
            # Diagnostics on failure
            url = context.page.url
            title = await context.page.title()
            try:
                suggestions = await page.get_search_results()
            except BROWSER_ERRORS as exc:
                logger.debug("search_movie: suggestions unavailable: %s", exc)
                suggestions = []
                
            await save_screenshot(page.page, "failure.png", full_page=True)
            
            error_msg = (
                f"Movie verification failed for '{request.movie}'.\n"
                f"Current URL: {url}\n"
                f"Page Title: {title}\n"
                f"Suggestions available: {suggestions}\n"
                "Reason: Verification checks (URL slug, title match, or poster/button presence) failed."
            )
            logger.error(error_msg)
            raise RuntimeError(error_msg)

        state.observed_movie = request.movie
        state.stage = BrowserStage.MOVIE_DETAILS
        state.last_verified_action = "search_movie"
        save_booking_state(context, state)

        logger.info("Movie verification passed")
        await save_screenshot(page.page, "07_movie_page.png", full_page=True)