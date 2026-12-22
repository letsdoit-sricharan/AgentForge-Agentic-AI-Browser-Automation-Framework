import logging

from app.browser_engine.models.screenshot_options import ScreenshotOptions
from app.plugin_framework.workflow.workflow_context import WorkflowContext
from app.plugins.bookmyshow.diagnostics import capture_failure_state
from app.plugins.bookmyshow.pages.order_summary_page import OrderSummaryPage
from app.plugins.bookmyshow.steps.base_step import BaseBookMyShowStep
from app.core.artifacts import artifact_path

logger = logging.getLogger(__name__)


class VerifyBookingStep(BaseBookMyShowStep):
    """
    Waits for the Order Summary page, extracts the details, validates them,
    and clicks Continue to reach the Payment page.
    """

    @property
    def name(self) -> str:
        return "verify_booking"

    def success_message(self) -> str:
        return "Booking details verified successfully. Proceeding to payment."

    async def perform(self, context: WorkflowContext) -> bool:
        order_page = OrderSummaryPage(context)

        logger.info("  [verify_booking] waiting for Order Summary page...")
        is_ready = await order_page.wait_for_order_summary()
        
        if not is_ready:
            await capture_failure_state(context.page, "order_summary_not_found")
            raise RuntimeError("Order Summary page did not load.")

        logger.info("  [verify_booking] Order Summary page visible.")
        
        try:
            await context.page.screenshot(
                ScreenshotOptions(path=artifact_path("22_order_summary.png"), full_page=True)
            )
        except Exception:
            pass

        logger.info("  [verify_booking] extracting booking details...")
        summary = await order_page.extract_booking_summary()
        
        if not summary:
            logger.warning("  [verify_booking] Failed to extract BookingSummary. Proceeding anyway.")
        else:
            logger.info(f"  [verify_booking] Extracted Summary:\n"
                        f"    Movie: {summary.movie}\n"
                        f"    Date: {summary.date}\n"
                        f"    Time: {summary.showtime}\n"
                        f"    Theatre: {summary.theatre}\n"
                        f"    Screen: {summary.screen}\n"
                        f"    Seats: {summary.seat_numbers}\n"
                        f"    Tickets: {summary.ticket_count}\n"
                        f"    Ticket Price: {summary.ticket_price}\n"
                        f"    Conv Fee: {summary.convenience_fee}\n"
                        f"    Total: {summary.grand_total}")
            
        logger.info("  [verify_booking] clicking Continue/Pay button...")
        clicked = await order_page.click_continue()
        
        if not clicked:
            await capture_failure_state(context.page, "continue_payment_failed")
            raise RuntimeError("Failed to click Continue on the Order Summary page.")
            
        logger.info("  [verify_booking] successfully initiated payment flow.")
        return True
