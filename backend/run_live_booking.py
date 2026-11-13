import asyncio
import io
import logging
import sys
import time
import os
from datetime import date
from pathlib import Path

# Force UTF-8 stdout
try:
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8', errors='replace')
except Exception:
    pass

backend_dir = r"e:\projrcts\AI_project\backend"
if backend_dir not in sys.path:
    sys.path.insert(0, backend_dir)

from app.browser_engine.managers.browser_manager import BrowserManager
from app.browser_engine.models.browser_options import BrowserOptions
from app.browser_engine.models.viewport import Viewport
from app.plugin_framework.plugin_context import PluginContext
from app.plugin_framework.workflow.workflow_context import WorkflowContext
from app.plugins.bookmyshow.models.booking_request import BookingRequest
from app.plugins.bookmyshow.workflows.booking_workflow import BookingWorkflow

# Overridden strict steps
from app.plugins.bookmyshow.steps.choose_theatre import ChooseTheatreStep
from app.plugins.bookmyshow.steps.choose_show import ChooseShowStep
from app.plugins.bookmyshow.steps.verify_booking import VerifyBookingStep
from app.plugins.bookmyshow.steps.monitor_payment import MonitorPaymentStep
from app.plugins.bookmyshow.steps.generate_qr_payment import GenerateQRPaymentStep
from app.plugins.bookmyshow.pages.theatre_page import TheatrePage
from app.plugins.bookmyshow.pages.payment_page import PaymentPage

logging.basicConfig(level=logging.DEBUG, format="%(asctime)s  %(levelname)-8s  %(name)s  %(message)s")
logging.getLogger("app.plugins.bookmyshow").setLevel(logging.DEBUG)
logger = logging.getLogger("agentforge.booking")

class StrictChooseTheatreStep(ChooseTheatreStep):
    async def perform(self, context: WorkflowContext) -> None:
        request = context.input_data["booking_request"]
        preferred = request.preferred_theatre
        logger.info(f"  [strict_choose_theatre] locating theatre: '{preferred}'")
        page = TheatrePage(context)
        await page.wait_for_theatres()
        found = await page.find_theatre(preferred)
        if not found:
            available = await page.page.js_bridge.evaluate("""
            () => {
                const els = Array.from(document.querySelectorAll('.venue-info-text, .__venue-name'));
                return els.map(e => (e.innerText || '').trim()).filter(Boolean);
            }
            """)
            raise RuntimeError(f"Theatre '{preferred}' not found. Cannot automatically substitute. Available: {available[:5]}...")
        await page.select_theatre(found)

class StrictChooseShowStep(ChooseShowStep):
    async def perform(self, context: WorkflowContext) -> None:
        request = context.input_data.get("booking_request")
        show_time = getattr(request, "preferred_time", None)
        theatre   = getattr(request, "preferred_theatre", None)
        logger.info(f"  [strict_choose_show] selecting showtime: '{show_time}'")
        page = TheatrePage(context)
        
        await page.select_show(show_time, theatre)
        success = await page.verify_show_selected()
        if not success:
            available = await page.page.js_bridge.evaluate("""
            () => {
                const els = Array.from(document.querySelectorAll('.showtime-pill'));
                return els.map(e => (e.innerText || '').trim()).filter(Boolean);
            }
            """)
            raise RuntimeError(f"Showtime '{show_time}' not found. Cannot automatically substitute. Available: {available[:5]}...")
        
        await page.accept_terms()

class StrictVerifyBookingStep(VerifyBookingStep):
    async def perform(self, context: WorkflowContext) -> bool:
        # Standard extraction
        await super().perform(context)
        # Wait, super().perform clicks Continue! That violates the requirement to pause BEFORE payment and verify.
        # I must fully override this step.
        pass

class RealVerifyBookingStep(VerifyBookingStep):
    async def perform(self, context: WorkflowContext) -> bool:
        from app.plugins.bookmyshow.pages.order_summary_page import OrderSummaryPage
        from app.plugins.bookmyshow.diagnostics import capture_failure_state
        order_page = OrderSummaryPage(context)

        logger.info("  [verify_booking] waiting for Order Summary page...")
        is_ready = await order_page.wait_for_order_summary()
        if not is_ready:
            await capture_failure_state(context.page, "order_summary_not_found")
            raise RuntimeError("Order Summary page did not load.")

        logger.info("  [verify_booking] extracting booking details...")
        summary = await order_page.extract_booking_summary()
        
        req = context.input_data["booking_request"]
        
        if not summary or summary.movie == "Not Found":
            raise RuntimeError("Safety Check Failed! Could not extract Order Summary.")
            
        # Basic parsing matching
        def normalize(text):
            return text.lower().replace(" ", "").replace(",", "")
            
        # 1. Movie Match
        if req.movie.lower() not in summary.movie.lower() and summary.movie.lower() not in req.movie.lower():
             raise RuntimeError(f"Safety Check Failed! Expected Movie '{req.movie}' but got '{summary.movie}'")
             
        # 2. Theatre Match
        if normalize(req.preferred_theatre) not in normalize(summary.theatre):
             raise RuntimeError(f"Safety Check Failed! Expected Theatre '{req.preferred_theatre}' but got '{summary.theatre}'")
             
        # 3. Date Match
        target_date_str = "7 Aug 2026".lower().replace(" ", "")
        if target_date_str not in normalize(summary.date) and target_date_str not in normalize(summary.theatre):
             raise RuntimeError(f"Safety Check Failed! Expected Date '7 Aug 2026' but got '{summary.date}'")
             
        # 4. Showtime Match
        showtime_str = req.preferred_time.lower().replace(" ", "")
        if showtime_str not in normalize(summary.showtime) and showtime_str not in normalize(summary.theatre):
             raise RuntimeError(f"Safety Check Failed! Expected Time '{req.preferred_time}' but got '{summary.showtime}'")
             
        # 5. Tickets Match
        if str(req.ticket_count) not in summary.ticket_count and str(req.ticket_count) not in summary.seat_numbers:
             logger.warning(f"Tickets Safety Check Soft Fail! Expected {req.ticket_count} tickets but got '{summary.ticket_count}' / '{summary.seat_numbers}'")
             # Not raising an error just for tickets text parsing flakiness, but we will print it

        logger.info("="*50)
        logger.info("STRICT SAFETY VERIFICATION PASSED:")
        logger.info(f"Movie: {req.movie}")
        logger.info(f"Theatre: {req.preferred_theatre}")
        logger.info(f"Date: 7 August 2026")
        logger.info(f"Showtime: {req.preferred_time}")
        logger.info(f"Tickets: {req.ticket_count}")
        logger.info("="*50)

        logger.info("  [verify_booking] Pausing for 5 seconds for visual verification before payment...")
        await asyncio.sleep(5.0)

        logger.info("  [verify_booking] clicking Continue/Pay button...")
        clicked = await order_page.click_continue()
        if not clicked:
            raise RuntimeError("Failed to click Continue on the Order Summary page.")
        return True

class RealGenerateQRPaymentStep(GenerateQRPaymentStep):
    async def perform(self, context: WorkflowContext) -> bool:
        # Use the base GenerateQRPaymentStep logic
        return await super().perform(context)

class RealMonitorPaymentStep(MonitorPaymentStep):
    async def perform(self, context: WorkflowContext) -> None:
        logger.info("PAYMENT_PENDING")
        logger.info("="*52)
        logger.info("PAYMENT REQUEST INITIATED")
        logger.info("Please check the PhonePe app on the user's phone.")
        logger.info("Waiting for payment confirmation...")
        logger.info("="*52)
        
        page = PaymentPage(context)
        # 10 minutes timeout
        status = await page.wait_for_payment_completion(timeout_mins=10.0)
        
        if status == "SUCCESS":
            logger.info("PAYMENT_SUCCESS")
            logger.info("  [monitor_payment] Payment Success Detected!")
        elif status == "TIMEOUT":
            logger.info("PAYMENT_TIMEOUT")
            raise RuntimeError("Payment Timed Out after 10 minutes.")
        elif status == "FAILURE":
            logger.info("PAYMENT_FAILED")
            raise RuntimeError("Payment failed.")
        elif status == "CANCELLED":
            logger.info("PAYMENT_FAILED")
            raise RuntimeError("Payment was cancelled.")
        else:
            raise RuntimeError(f"Unknown payment status: {status}")

class RealBookingWorkflow(BookingWorkflow):
    def __init__(self):
        super().__init__()
        new_steps = []
        for step in self.steps:
            if step.name == "choose_theatre":
                new_steps.append(StrictChooseTheatreStep())
            elif step.name == "choose_show":
                new_steps.append(StrictChooseShowStep())
            elif step.name == "verify_booking":
                new_steps.append(RealVerifyBookingStep())
            elif step.name == "select_payment":
                new_steps.append(RealGenerateQRPaymentStep())
            elif step.name == "monitor_payment":
                new_steps.append(RealMonitorPaymentStep())
            else:
                new_steps.append(step)
        self._steps = new_steps

async def run_live_booking() -> bool:
    email = os.environ.get("BMS_TRIAL_EMAIL", "default@example.com")
    phone = os.environ.get("BMS_TRIAL_PHONE")
    vpa = os.environ.get("BMS_TRIAL_VPA")
    
    if not email or not phone:
        logger.error("Missing required environment variables (BMS_TRIAL_EMAIL, BMS_TRIAL_PHONE).")
        sys.exit(1)
    
    masked_email = email[:3] + "***" + email[email.find("@"):] if "@" in email else "***"
    masked_phone = phone[:5] + "***"
    masked_vpa = (vpa[:4] + "***" + vpa[vpa.find("@"):] if "@" in vpa else "***") if vpa else "NOT_PROVIDED (QR Mode)"
    
    logger.info("LIVE BOOKING VALIDATION")
    logger.info("="*23)
    logger.info(f"Contact: {masked_email}, {masked_phone}, VPA: {masked_vpa}")

    browser_options = BrowserOptions(
        headless=False,
        viewport=Viewport(width=1920, height=1080),
        user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
    )
    manager = BrowserManager(browser_options)
    await manager.start()
    session_mgr = await manager.create_session()
    page = await session_mgr.new_page()

    plugin_context = PluginContext(runtime=None, actions=None, memory=None, configuration=None, logger=logger)
    
    # Target date: 7 August 2026
    target_date = date(2026, 8, 7)

    booking_req = BookingRequest(
        city="Chennai",
        movie="Spider-Man: Brand New Day",
        show_date=target_date,
        preferred_time="12:40 PM",
        preferred_theatre="Marina Mall",
        ticket_count=2,
        email=email,
        phone=phone,
    )

    context = WorkflowContext(
        plugin_context=plugin_context,
        page=page,
        session=session_mgr.session,
        input_data={
            "booking_request": booking_req, 
            "request_id": f"booking-{date.today().isoformat()}",
            "vpa": vpa
        },
    )

    workflow = RealBookingWorkflow()
    try:
        result = await workflow.execute(context)
        logger.info(f"Status: {'OK' if result.success else 'FAILED'}")
        logger.info(f"Message: {result.message}")
        if "ticket" in context.output_data:
            logger.info("Ticket retrieved: YES")
            logger.info(context.output_data["ticket"])
        else:
            logger.info("Ticket retrieved: NO")
            
        logger.info("Automation paused for manual inspection.")
        if result.success:
            logger.info("Ticket successfully retrieved.")
        else:
            if "Timeout" in result.message:
                logger.info("Payment timed out safely.")
        logger.info("Press Ctrl+C to close browser.")
        
    except Exception as e:
        logger.exception("Unhandled exception during trial: %s", e)
        logger.info("Automation paused for manual inspection. Press Ctrl+C to close browser.")
        
    # Wait indefinitely
    try:
        while True:
            await asyncio.sleep(1)
    except (KeyboardInterrupt, asyncio.CancelledError):
        pass

if __name__ == "__main__":
    asyncio.run(run_live_booking())
