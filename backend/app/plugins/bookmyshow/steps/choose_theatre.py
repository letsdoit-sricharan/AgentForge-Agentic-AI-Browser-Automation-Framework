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
from pathlib import Path

from app.browser_engine.models.screenshot_options import ScreenshotOptions
from app.plugin_framework.workflow.workflow_context import WorkflowContext
from app.plugins.bookmyshow.models.booking_request import BookingRequest
from app.plugins.bookmyshow.pages.theatre_page import TheatrePage
from app.plugins.bookmyshow.steps.base_step import BaseBookMyShowStep

logger = logging.getLogger(__name__)

_DEFAULT_THEATRE = "PVR"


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
        preferred = request.preferred_theatre or _DEFAULT_THEATRE

        logger.info("  [choose_theatre] locating theatre: '%s'", preferred)

        page = TheatrePage(context)
        await page.wait_for_theatres()

        found = await page.find_theatre(preferred)
        await page.select_theatre(found or preferred)

        # Log result
        if found:
            logger.info(
                "  [choose_theatre] theatre resolved: '%s' (requested: '%s')",
                found,
                preferred,
            )
        else:
            logger.info(
                "  [choose_theatre] theatre '%s' not in listing, first available will be used",
                preferred,
            )

        try:
            await context.page.screenshot(
                ScreenshotOptions(path=Path("step_choose_theatre.png"))
            )
        except Exception:
            pass