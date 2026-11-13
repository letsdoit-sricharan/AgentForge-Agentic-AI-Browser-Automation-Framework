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
from pathlib import Path

from app.browser_engine.models.screenshot_options import ScreenshotOptions
from app.plugin_framework.workflow.workflow_context import WorkflowContext
from app.plugins.bookmyshow.pages.theatre_page import TheatrePage
from app.plugins.bookmyshow.steps.base_step import BaseBookMyShowStep

logger = logging.getLogger(__name__)

_DEFAULT_TIME = "07:30 PM"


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

    async def perform(self, context: WorkflowContext) -> None:
        request = context.input_data.get("booking_request")
        show_time = getattr(request, "preferred_time", None) or _DEFAULT_TIME
        theatre   = getattr(request, "preferred_theatre", None)

        logger.info("  [choose_show] selecting showtime: '%s'", show_time)

        page = TheatrePage(context)

        # First attempt
        await page.select_show(show_time, theatre)
        success = await page.verify_show_selected()

        # Retry with first available showtime if first attempt fails
        if not success:
            logger.warning(
                "  [choose_show] '%s' not confirmed, retrying with first available showtime",
                show_time,
            )
            # Re-select using fallback (no targetTime → first available)
            await page.select_show("", theatre)
            success = await page.verify_show_selected()

        if not success:
            url = context.page.url
            raise RuntimeError(
                f"Showtime selection verification failed after retry. "
                f"Did not navigate to seat layout or terms page. URL: {url}"
            )

        try:
            await context.page.screenshot(
                ScreenshotOptions(path=Path("step_choose_show.png"))
            )
        except Exception:
            pass

        # Accept terms if present
        await page.accept_terms()

        logger.info("  [choose_show] show confirmed, URL: %s", context.page.url)