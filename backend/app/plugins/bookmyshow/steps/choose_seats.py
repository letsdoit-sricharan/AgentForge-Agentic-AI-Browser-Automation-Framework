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

from app.plugin_framework.workflow.workflow_context import WorkflowContext
from app.plugins.bookmyshow.diagnostics import capture_failure_state
from app.plugins.bookmyshow.models.booking_request import BookingRequest
from app.plugins.bookmyshow.observation.collector import BookMyShowObserver
from app.plugins.bookmyshow.pages.seat_page import SeatPage
from app.plugins.bookmyshow.selection.policy import (
    SelectionStatus,
    select_named_seats,
    select_seats,
)
from app.plugins.bookmyshow.selection.selector import SeatSelector
from app.plugins.bookmyshow.state.booking_state import (
    ExecutionStatus,
    ensure_booking_state,
    save_booking_state,
)
from app.plugins.bookmyshow.steps.base_step import BaseBookMyShowStep
from app.plugins.bookmyshow.diagnostics import save_screenshot

logger = logging.getLogger(__name__)


class ChooseSeatsStep(BaseBookMyShowStep):
    """
    Workflow step: select identified seats on the BookMyShow seat layout
    and verify Proceed readiness without crossing the payment boundary.
    """

    @property
    def name(self) -> str:
        return "choose_seats"

    @property
    def success_message(self) -> str:
        return "Seats selected and Proceed button verified. Automation stopped before payment."

    async def perform(self, context: WorkflowContext) -> None:
        request: BookingRequest = context.input_data["booking_request"]
        state = ensure_booking_state(context, request)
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
            state.execution_status = ExecutionStatus.FAILED
            state.failure = "Seat layout Konva canvas failed to load within 30s."
            save_booking_state(context, state)
            raise RuntimeError(
                f"Seat layout Konva canvas failed to load within 30s. "
                f"Diagnostics: {debug}"
            )

        logger.info("  [choose_seats] canvas ready [OK]")

        await save_screenshot(context.page, "step_choose_seats_canvas_ready.png")

        # ── Sub-step 2: Grounded observation & policy evaluation ─────
        logger.info("  [choose_seats] collecting grounded seat observation...")
        observer = BookMyShowObserver()
        observation = await observer.collect(context.page)
        state.apply_observation(observation)
        # Commit phase: the user picked exact seats from an explored option.
        chosen_seats = context.input_data.get("chosen_seats")
        if chosen_seats:
            decision = select_named_seats(observation, list(chosen_seats), state.constraints)
        else:
            decision = select_seats(observation, state.constraints)
        if decision.status != SelectionStatus.SELECTED:
            state.execution_status = ExecutionStatus.BLOCKED
            state.failure = decision.reason
            save_booking_state(context, state)
            await capture_failure_state(context.page, "seat_selection_blocked")
            raise RuntimeError(decision.reason)

        # ── Sub-step 3: Execute & independently verify seat selection ──
        logger.info(
            "  [choose_seats] selecting %d identified seat(s)...",
            len(decision.candidates),
        )
        outcome = await SeatSelector(observer).select(
            context.page,
            state,
            decision,
            context=context,
        )
        if outcome.status != SelectionStatus.SELECTED or not state.selected_seats:
            state.execution_status = ExecutionStatus.FAILED
            state.failure = outcome.reason
            save_booking_state(context, state)
            await capture_failure_state(context.page, "seat_select_failed")
            raise RuntimeError(outcome.reason)

        await save_screenshot(context.page, "step_choose_seats_selected.png")

        # ── Sub-step 4: Verify Proceed button (do NOT click Pay) ─────
        logger.info("  [choose_seats] verifying Proceed button (without clicking)...")
        proceed_ready = await seat_page.verify_proceed_button()
        if not proceed_ready:
            await asyncio.sleep(1.5)
            proceed_ready = await seat_page.verify_proceed_button()

        if not proceed_ready:
            debug = await seat_page.capture_debug_information()
            await capture_failure_state(context.page, "proceed_not_ready")
            state.execution_status = ExecutionStatus.FAILED
            state.failure = "Proceed/Pay button is not visible or not enabled after seat selection."
            save_booking_state(context, state)
            raise RuntimeError(
                f"Proceed/Pay button is not visible or not enabled after seat selection. "
                f"Diagnostics: {debug}"
            )

        save_booking_state(context, state)
        logger.info("  [choose_seats] seats verified and Proceed readiness confirmed [OK]")