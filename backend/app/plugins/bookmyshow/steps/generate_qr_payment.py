from __future__ import annotations

import logging
from pathlib import Path

from app.browser_engine.models.screenshot_options import ScreenshotOptions
from app.plugin_framework.workflow.workflow_context import WorkflowContext
from app.plugins.bookmyshow.diagnostics import capture_failure_state
from app.plugins.bookmyshow.pages.payment_page import PaymentPage
from app.plugins.bookmyshow.steps.base_step import BaseBookMyShowStep
from app.runtime.events.global_bus import global_bus
from app.runtime.events.workflow_event import WorkflowEvent
from app.runtime.events.event_types import WorkflowEventType

logger = logging.getLogger(__name__)


class GenerateQRPaymentStep(BaseBookMyShowStep):
    """
    Waits for the Payment Options page, selects 'Scan QR Code',
    extracts the QR image and expiry, and emits PAYMENT_QR_READY.
    """

    @property
    def name(self) -> str:
        return "generate_qr_payment"

    def success_message(self) -> str:
        return "QR Payment generated successfully. Waiting for user scan."

    async def perform(self, context: WorkflowContext) -> bool:
        payment_page = PaymentPage(context)

        logger.info(f"[{self.name}] waiting for Payment Options page...")
        is_ready = await payment_page.wait_for_payment_options()
        
        if not is_ready:
            await capture_failure_state(context.page, "payment_options_not_found")
            raise RuntimeError("Payment Options page did not load.")

        logger.info(f"[{self.name}] Payment Options page visible.")
        
        # Click "Pay by UPI App"
        expanded = await payment_page.select_pay_by_upi_app()
        if not expanded:
            logger.warning(f"[{self.name}] Could not expand UPI options. It might be already expanded or not present.")
            
        logger.info(f"[{self.name}] selecting Scan QR code...")
        qr_selected = await payment_page.select_scan_qr_payment()
        
        if not qr_selected:
            await capture_failure_state(context.page, "scan_qr_not_found")
            raise RuntimeError("Scan QR Code option could not be located or QR container did not appear.")
            
        logger.info(f"[{self.name}] extracting QR data...")
        qr_data = await payment_page.capture_payment_qr()
        
        if not qr_data.get("qr_image"):
            await capture_failure_state(context.page, "qr_extraction_failed")
            raise RuntimeError("Failed to extract QR code image from the page.")
            
        logger.info(f"[{self.name}] QR extracted successfully (amount: {qr_data.get('amount')}, expires_in: {qr_data.get('expires_in')})")

        # Emit PAYMENT_QR_READY event
        exec_id = context.input_data.get("request_id", "unknown")
        
        # Avoid logging the full base64 image
        payload_to_log = {k: v for k, v in qr_data.items() if k != "qr_image"}
        logger.info(f"[{self.name}] Emitting PAYMENT_QR_READY with payload: {payload_to_log}")
        
        global_bus.publish(
            WorkflowEvent(
                event_type=WorkflowEventType.PAYMENT_QR_READY,
                execution_id=exec_id,
                workflow_id="booking_workflow",
                source=self.name,
                payload=qr_data
            )
        )
        
        return True
