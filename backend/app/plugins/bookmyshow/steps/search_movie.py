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
from pathlib import Path

from app.browser_engine.models.screenshot_options import ScreenshotOptions
from app.plugin_framework.workflow.workflow_context import WorkflowContext
from app.plugins.bookmyshow.models.booking_request import BookingRequest
from app.plugins.bookmyshow.pages.movie_page import MoviePage
from app.plugins.bookmyshow.steps.base_step import BaseBookMyShowStep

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
    ) -> None:

        request: BookingRequest = context.input_data[
            "booking_request"
        ]

        page = MoviePage(context)

        logger.info(f"Searching movie: {request.movie}")
        await page.page.screenshot(
            ScreenshotOptions(path=Path("03_search_movie.png"), full_page=True),
        )
        await page.search_movie(request.movie)
        
        await page.page.screenshot(
            ScreenshotOptions(path=Path("04_search_box.png"), full_page=False),
        )

        logger.info("Waiting for suggestions")
        await page.wait_for_search_results()
        
        await page.page.screenshot(
            ScreenshotOptions(path=Path("05_search_results.png"), full_page=False),
        )

        logger.info("Suggestions found")
        await page.select_movie(request.movie)
        
        logger.info("Selected movie")
        await page.page.screenshot(
            ScreenshotOptions(path=Path("06_selected_movie.png"), full_page=False),
        )

        logger.info("Navigating to movie page")
        is_verified = await page.verify_movie_page(request.movie)
        
        if not is_verified:
            # Diagnostics on failure
            url = context.page.url
            title = await context.page.title()
            try:
                suggestions = await page.get_search_results()
            except Exception:
                suggestions = []
                
            await page.page.screenshot(
                ScreenshotOptions(path=Path("failure.png"), full_page=True),
            )
            
            error_msg = (
                f"Movie verification failed for '{request.movie}'.\n"
                f"Current URL: {url}\n"
                f"Page Title: {title}\n"
                f"Suggestions available: {suggestions}\n"
                "Reason: Verification checks (URL slug, title match, or poster/button presence) failed."
            )
            logger.error(error_msg)
            raise RuntimeError(error_msg)

        logger.info("Movie verification passed")
        await page.page.screenshot(
            ScreenshotOptions(path=Path("07_movie_page.png"), full_page=True),
        )