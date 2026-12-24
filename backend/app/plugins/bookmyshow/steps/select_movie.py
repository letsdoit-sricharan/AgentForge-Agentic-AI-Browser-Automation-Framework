"""
Purpose:
    Workflow step that selects a specific movie from the listing page.

Responsibilities:
    - Click on the target movie from the results/listing page.
    - Confirm the movie detail page has loaded.

Does NOT:
    - Import Playwright.
    - Perform the initial search query (that is SearchMovieStep).
"""

from __future__ import annotations

from app.plugin_framework.workflow.workflow_context import WorkflowContext
from app.plugins.bookmyshow.models.booking_request import BookingRequest
from app.plugins.bookmyshow.pages.movie_page import MoviePage
from app.plugins.bookmyshow.state.booking_state import (
    BrowserStage,
    ensure_booking_state,
    save_booking_state,
)
from app.plugins.bookmyshow.steps.base_step import BaseBookMyShowStep
from app.plugins.bookmyshow.steps.decision_result import answer_for


class SelectMovieStep(BaseBookMyShowStep):
    """
    Workflow step: click on the target movie from the listing/results page.
    """

    @property
    def name(self) -> str:
        return "select_movie"

    @property
    def success_message(self) -> str:
        return "Movie selected successfully."

    async def perform(
        self,
        context: WorkflowContext,
    ) -> None:

        request: BookingRequest = context.input_data["booking_request"]
        state = ensure_booking_state(context, request)

        page = MoviePage(context)

        # If already on the movie page from SearchMovieStep, verify and return
        if await page.verify_movie_page(request.movie):
            state.observed_movie = request.movie
            state.stage = BrowserStage.MOVIE_DETAILS
            state.last_verified_action = "select_movie"
            save_booking_state(context, state)
            return

        # Normally search_movie already opened the movie page. If not, click
        # the suggestion by the same rule (and the answer given to search_movie).
        match = await page.select_movie(request.movie, answer_for(context, "search_movie"))
        if match.index is None:
            raise RuntimeError(match.reason)

        if not await page.verify_movie_page(request.movie):
            raise RuntimeError(
                f"Unable to navigate to movie page for '{request.movie}'."
            )

        state.observed_movie = request.movie
        state.stage = BrowserStage.MOVIE_DETAILS
        state.last_verified_action = "select_movie"
        save_booking_state(context, state)

