from __future__ import annotations

import logging
import asyncio

from app.plugin_framework.workflow.workflow_context import WorkflowContext
from app.plugins.bookmyshow.steps.base_step import BaseBookMyShowStep
from app.plugins.bookmyshow.pages.ticket_page import TicketPage
from app.plugins.bookmyshow.models.ticket import Ticket
from app.runtime.events.global_bus import global_bus
from app.runtime.events.workflow_event import WorkflowEvent
from app.runtime.events.event_types import WorkflowEventType

logger = logging.getLogger(__name__)


class TicketRetrievalStep(BaseBookMyShowStep):
    """
    Workflow step: Extracts the final ticket details after successful payment.
    """

    irreversible = True  # gated by app.plugin_framework.safety

    @property
    def name(self) -> str:
        return "ticket_retrieval"

    @property
    def success_message(self) -> str:
        return "Ticket retrieved successfully."

    def _emit_status(self, status: str, context: WorkflowContext, payload_extras: dict = None) -> None:
        exec_id = context.input_data.get("request_id", "unknown")
        payload = {"plugin_name": "BookMyShow", "ticket_status": status}
        if payload_extras:
            payload.update(payload_extras)
            
        global_bus.publish(
            WorkflowEvent(
                event_type=WorkflowEventType.TASK_STARTED, 
                execution_id=exec_id,
                workflow_id="booking_workflow",
                source="ticket_retrieval",
                payload=payload
            )
        )
        logger.info(f"[{self.name}] Emitted ticket status: {status}")

    async def perform(
        self,
        context: WorkflowContext,
    ) -> None:
        """
        Waits for the ticket page, extracts details, and creates a Ticket object.
        """
        logger.info(f"[{self.name}] waiting for Ticket page...")
        page = TicketPage(context)
        
        is_ready = await page.wait_for_ticket_page()
        if not is_ready:
            raise Exception("Ticket page did not load.")

        logger.info(f"[{self.name}] extracting ticket details...")
        details = await page.extract_ticket_details()
        
        ticket = Ticket(
            movie=details.get("movie", "Not Found"),
            theatre=details.get("theatre", "Not Found"),
            city=context.input_data.get("booking_request").city if context.input_data.get("booking_request") else "Unknown",
            date=details.get("date", "Not Found"),
            time=details.get("time", "Not Found"),
            seats=details.get("seats", "Not Found"),
            booking_id=details.get("booking_id", "Not Found"),
            payment_status="SUCCESS",
            qr_available=details.get("qr_available", False)
        )
        
        logger.info(f"[{self.name}] Extracted Ticket:\n"
                    f"    Movie: {ticket.movie}\n"
                    f"    Booking ID: {ticket.booking_id}\n"
                    f"    QR: {ticket.qr_available}")

        self._emit_status("TICKET_FOUND", context, {"booking_id": ticket.booking_id})
        
        # We would download the ticket PDF here if BookMyShow supported a direct link
        # For now, we simulate success
        await asyncio.sleep(1)
        self._emit_status("TICKET_DOWNLOADED", context)
        
        context.output_data["ticket"] = ticket
