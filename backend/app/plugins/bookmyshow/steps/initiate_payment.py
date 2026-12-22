"""
Purpose:
    Workflow step that handles the live payment handoff on BookMyShow.

Responsibilities:
    - Handle post-seat-selection popups (e.g. F&B add-ons).
    - Capture 15_proceed_clicked.png after proceeding from seat map.
    - Wait for payment/checkout page load.
    - Capture 16_payment_page.png when payment interface is active.
    - Extract order/booking summary & detect payment methods (including UPI).
    - Capture 17_booking_summary.png.
    - Stop cleanly before entering payment credentials or completing payment.

Does NOT:
    - Execute real payment transactions or click final Pay buttons.
    - Import Playwright directly.
"""

from __future__ import annotations

import asyncio
import logging

from app.plugin_framework.errors import BROWSER_ERRORS
from app.plugin_framework.steps.step_result import StepResult
from app.plugin_framework.workflow.workflow_context import WorkflowContext
from app.plugins.bookmyshow.pages.payment_page import PaymentPage
from app.plugins.bookmyshow.pages.seat_page import SeatPage
from app.plugins.bookmyshow.steps.base_step import BaseBookMyShowStep
from app.plugins.bookmyshow.diagnostics import save_screenshot

logger = logging.getLogger(__name__)


class InitiatePaymentStep(BaseBookMyShowStep):
    """
    Workflow step: initiate live payment handoff and stop on the payment interface.
    """

    irreversible = True  # gated by app.plugin_framework.safety

    @property
    def name(self) -> str:
        return "initiate_payment"

    @property
    def success_message(self) -> str:
        return "Payment page reached successfully. Handed off to user."

    async def perform(
        self,
        context: WorkflowContext,
    ) -> StepResult | None:
        seat_page = SeatPage(context)
        payment_page = PaymentPage(context)

        # 1. Trigger proceed on seat page if not already clicked
        try:
            await seat_page.click_proceed()
        except BROWSER_ERRORS as exc:
            # Proceed may already have been clicked by the seat step.
            logger.debug("initiate_payment: click_proceed skipped: %s", exc)

        # Dismiss F&B or add-on popups if present
        await payment_page.dismiss_add_ons()

        await save_screenshot(context.page, "15_proceed_clicked.png")

        # Demonstration pause: proceed clicked
        await asyncio.sleep(2.5)

        # 2. Wait for payment/checkout page interface
        payment_ready = await payment_page.wait_for_payment_page(timeout_sec=15)
        await save_screenshot(context.page, "16_payment_page.png")
        if not payment_ready:
            return StepResult.failed("Payment page did not load within 15s.")

        # Demonstration pause: payment page loaded
        await asyncio.sleep(2.5)

        # 3. Extract booking summary & detect payment options
        summary = await payment_page.extract_booking_summary()
        methods = await payment_page.detect_payment_methods()

        # Store extracted summary in workflow context for downstream report generation
        context.input_data["payment_summary"] = summary
        context.input_data["payment_methods"] = methods

        await save_screenshot(context.page, "17_booking_summary.png")

        # Demonstration pause: booking summary verified
        await asyncio.sleep(2.5)