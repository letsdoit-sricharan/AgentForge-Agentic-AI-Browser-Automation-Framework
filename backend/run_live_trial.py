import asyncio
import io
import logging
import sys
import time
import os
from datetime import date, timedelta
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
from app.plugins.bookmyshow.pages.theatre_page import TheatrePage

logging.basicConfig(level=logging.DEBUG, format="%(asctime)s  %(levelname)-8s  %(name)s  %(message)s")
logging.getLogger("app.plugins.bookmyshow").setLevel(logging.DEBUG)
logger = logging.getLogger("agentforge.trial")

class StrictChooseTheatreStep(ChooseTheatreStep):
    async def perform(self, context: WorkflowContext) -> None:
        request = context.input_data["booking_request"]
        preferred = request.preferred_theatre
        logger.info(f"  [strict_choose_theatre] locating theatre: '{preferred}'")
        page = TheatrePage(context)
        await page.wait_for_theatres()
        found = await page.find_theatre(preferred)
        if not found:
            # Get list of available theatres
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
            # Get list of available times
            available = await page.page.js_bridge.evaluate("""
            () => {
                const els = Array.from(document.querySelectorAll('.showtime-pill'));
                return els.map(e => (e.innerText || '').trim()).filter(Boolean);
            }
            """)
            raise RuntimeError(f"Showtime '{show_time}' not found. Cannot automatically substitute. Available: {available[:5]}...")
        
        await page.accept_terms()

class StrictBookingWorkflow(BookingWorkflow):
    def __init__(self):
        super().__init__()
        new_steps = []
        for step in self.steps:
            if step.name == "choose_theatre":
                new_steps.append(StrictChooseTheatreStep())
            elif step.name == "choose_show":
                new_steps.append(StrictChooseShowStep())
            else:
                new_steps.append(step)
        self._steps = new_steps

async def run_live_trial() -> bool:
    # Use environment variables from temp.env
    email = os.environ.get("BMS_TRIAL_EMAIL", "default@example.com")
    phone = os.environ.get("BMS_TRIAL_PHONE", "0000000000")
    
    # Do not log the real email/phone
    masked_email = email[:3] + "***" + email[email.find("@"):] if "@" in email else "***"
    masked_phone = phone[:5] + "***"
    
    logger.info("="*60)
    logger.info("LIVE TRIAL RUN (EPHEMERAL DATA)")
    logger.info(f"Using ephemeral contact: {masked_email}, {masked_phone}")
    logger.info("="*60)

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
    
    # 11 August
    target_date = date(2026, 8, 11)

    booking_req = BookingRequest(
        city="Chennai",
        movie="Spider-Man: Brand New Day",
        show_date=target_date,
        preferred_time="04:30 PM",
        preferred_theatre="Marina Mall",
        ticket_count=2,
        email=email,
        phone=phone,
    )

    context = WorkflowContext(
        plugin_context=plugin_context,
        page=page,
        session=session_mgr.session,
        input_data={"booking_request": booking_req, "request_id": f"trial-{date.today().isoformat()}"},
    )

    workflow = StrictBookingWorkflow()
    try:
        result = await workflow.execute(context)
        logger.info(f"Status: {'OK' if result.success else 'FAILED'}")
        logger.info(f"Message: {result.message}")
        if "ticket" in context.output_data:
            logger.info("TICKET RETRIEVED:")
            logger.info(context.output_data["ticket"])
    except Exception as e:
        logger.exception("Unhandled exception during trial: %s", e)
    
    logger.info("TRIAL RUN COMPLETE. Browser will remain open for inspection.")
    try:
        while True:
            await asyncio.sleep(1)
    except (KeyboardInterrupt, asyncio.CancelledError):
        pass

if __name__ == "__main__":
    asyncio.run(run_live_trial())
