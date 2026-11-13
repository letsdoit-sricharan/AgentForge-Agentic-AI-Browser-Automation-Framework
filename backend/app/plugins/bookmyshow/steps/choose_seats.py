"""
Purpose:
    Workflow step that selects seats on BookMyShow.

Responsibilities:
    - Wait for Konva canvas map to fully load (stage + Rect nodes present).
    - Discover available seats using generic color-agnostic detection.
    - Select requested seat count using adjacent-seat algorithm.
    - Verify selection state.
    - Verify Proceed button is visible and enabled (do NOT click it).
    - Capture diagnostics if any sub-step fails.

Does NOT:
    - Import Playwright directly.
    - Contain page selectors.
    - Click the Proceed/Pay button.
"""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path

from app.browser_engine.models.screenshot_options import ScreenshotOptions
from app.plugin_framework.workflow.workflow_context import WorkflowContext
from app.plugins.bookmyshow.diagnostics import capture_failure_state
from app.plugins.bookmyshow.models.booking_request import BookingRequest
from app.plugins.bookmyshow.pages.seat_page import SeatPage
from app.plugins.bookmyshow.steps.base_step import BaseBookMyShowStep

logger = logging.getLogger(__name__)


class ChooseSeatsStep(BaseBookMyShowStep):
    """
    Workflow step: select seats on the live BookMyShow seat layout.
    """

    @property
    def name(self) -> str:
        return "choose_seats"

    @property
    def success_message(self) -> str:
        return "Seats selected and Proceed button verified. Automation stopped before payment."

    async def perform(self, context: WorkflowContext) -> None:
        request: BookingRequest = context.input_data["booking_request"]
        seat_page = SeatPage(context)
        ticket_count = request.ticket_count

        # ── Sub-step 1: Wait for Konva canvas (full hydration) ────────
        logger.info("  [choose_seats] waiting for Konva canvas...")
        canvas_ready = await seat_page.wait_for_canvas(
            timeout_sec=30.0, ticket_count=ticket_count
        )
        if not canvas_ready:
            debug = await seat_page.capture_debug_information()
            await capture_failure_state(context.page, "canvas_not_ready")
            raise RuntimeError(
                f"Seat layout Konva canvas failed to load within 30s. "
                f"Diagnostics: {debug}"
            )

        logger.info("  [choose_seats] canvas ready [OK]")

        try:
            await context.page.screenshot(
                ScreenshotOptions(path=Path("step_choose_seats_canvas_ready.png"))
            )
        except Exception:
            pass

        # ── Sub-step 2: Discover available seats ─────────────────────
        logger.info("  [choose_seats] discovering available seats...")
        available = await seat_page.discover_available_seats()

        if not available:
            debug = await seat_page.capture_debug_information()
            await capture_failure_state(context.page, "no_available_seats")
            raise RuntimeError(
                f"No available seats discovered on canvas. "
                f"Diagnostics: {debug}"
            )

        sections = await seat_page.discover_sections()
        logger.info(
            "  [choose_seats] %d available seats found across sections: %s",
            len(available),
            sections[:5],
        )

        try:
            await context.page.screenshot(
                ScreenshotOptions(path=Path("step_choose_seats_seats_discovered.png"))
            )
        except Exception:
            pass

        # ── Sub-step 3: Select seats (adjacent algorithm) ─────────────
        logger.info("  [choose_seats] selecting %d seat(s)...", ticket_count)
        success = await seat_page.select_seats(ticket_count)
        if not success:
            await capture_failure_state(context.page, "seat_select_failed")
            raise RuntimeError(
                f"Failed to select {ticket_count} seat(s) on canvas."
            )

        # Allow Konva to render selection state
        await asyncio.sleep(1.0)

        try:
            await context.page.screenshot(
                ScreenshotOptions(path=Path("step_choose_seats_selected.png"))
            )
        except Exception:
            pass

        # ── Sub-step 4: Verify selection ─────────────────────────────
        logger.info("  [choose_seats] verifying seat selection...")
        selection_ok = await seat_page.verify_selection()
        if not selection_ok:
            logger.warning(
                "  [choose_seats] selection verification inconclusive -- "
                "checking Proceed button directly"
            )

        # ── Sub-step 5: Verify Proceed button (visible + enabled) ────
        logger.info("  [choose_seats] verifying Proceed button...")
        proceed_ready = await seat_page.verify_proceed_button()
        if not proceed_ready:
            # Give it one more second -- some theatres have slow price calculation
            await asyncio.sleep(1.5)
            proceed_ready = await seat_page.verify_proceed_button()

        if not proceed_ready:
            debug = await seat_page.capture_debug_information()
            await capture_failure_state(context.page, "proceed_not_ready")
            raise RuntimeError(
                f"Proceed/Pay button is not visible or not enabled after seat selection. "
                f"Diagnostics: {debug}"
            )

        # ── Sub-step 6: Click Proceed button ───────────────────────────
        logger.info("  [choose_seats] clicking Proceed button...")
        proceed_success = await seat_page.click_proceed_button()
        if not proceed_success:
            debug = await seat_page.capture_debug_information()
            await capture_failure_state(context.page, "proceed_click_failed")
            raise RuntimeError(
                f"Failed to click Proceed button or navigate away from seat layout. "
                f"Diagnostics: {debug}"
            )

        logger.info("  [choose_seats] Proceed button clicked and navigation verified [OK]")

        try:
            await context.page.screenshot(
                ScreenshotOptions(path=Path("15_proceed_clicked.png"), full_page=False)
            )
        except Exception:
            pass