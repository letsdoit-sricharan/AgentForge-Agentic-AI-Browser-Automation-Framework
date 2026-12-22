from __future__ import annotations

import logging

from app.plugin_framework.workflow.workflow_context import WorkflowContext
from app.plugins.bookmyshow.steps.base_step import BaseBookMyShowStep
from app.plugins.bookmyshow.pages.payment_page import PaymentPage
from app.runtime.events.global_bus import global_bus
from app.runtime.events.workflow_event import WorkflowEvent
from app.runtime.events.event_types import WorkflowEventType

logger = logging.getLogger(__name__)


class MonitorPaymentStep(BaseBookMyShowStep):
    """
    Workflow step: Monitors the BookMyShow payment status after handoff.
    Waits for user intervention (HITL) and detects success, failure, or timeout.
    """

    irreversible = True  # gated by app.plugin_framework.safety
    # Waits up to 5 minutes for the user to pay on their phone.
    timeout_seconds = 330.0

    @property
    def name(self) -> str:
        return "monitor_payment"

    @property
    def success_message(self) -> str:
        return "Payment completed successfully. Proceeding to ticket."

    def _emit_status(self, status: str, context: WorkflowContext) -> None:
        exec_id = context.input_data.get("request_id", "unknown")
        global_bus.publish(
            WorkflowEvent(
                event_type=WorkflowEventType.TASK_STARTED, # Use a generic event type or custom
                execution_id=exec_id,
                workflow_id="booking_workflow",
                source="monitor_payment",
                payload={"plugin_name": "BookMyShow", "payment_status": status}
            )
        )
        logger.info(f"[{self.name}] Emitted payment status: {status}")

    async def perform(
        self,
        context: WorkflowContext,
    ) -> None:
        """
        Polls the payment page for state changes.
        """
        self._emit_status("PAYMENT_PENDING", context)
        logger.info(f"[{self.name}] Waiting for user to complete payment on their device...")

        page = PaymentPage(context)
        status = await page.wait_for_payment_completion(timeout_mins=5)

        self._emit_status(f"PAYMENT_{status}", context)

        if status == "SUCCESS":
            logger.info(f"[{self.name}] Payment Success detected!")
            return
        elif status == "FAILED":
            raise Exception("Payment Failed.")
        elif status == "CANCELLED":
            raise Exception("Payment Cancelled by User.")
        elif status == "TIMEOUT":
            raise Exception("Payment Timed Out after 5 minutes.")
        else:
            raise Exception(f"Unknown payment status: {status}")
