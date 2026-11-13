"""
AgentForge — BookMyShow Live Demonstration Runner
Phase 11: Reliability Stabilization

Runs the booking automation from Homepage → Seat Selection.
The browser remains open after completion for manual inspection.

Usage:
    python run_live_demo.py
"""

import asyncio
import io
import logging
import sys
import time
from datetime import date, timedelta
from pathlib import Path

# Force UTF-8 stdout to prevent cp1252 encoding errors on Windows
import sys
try:
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8', errors='replace')
except Exception:
    pass  # already wrapped or non-buffered

# ── Path setup ────────────────────────────────────────────────────────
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

# ── Logging configuration ────────────────────────────────────────────
logging.basicConfig(
    level=logging.DEBUG,
    format="%(asctime)s  %(levelname)-8s  %(name)s  %(message)s",
    datefmt="%H:%M:%S",
    handlers=[
        logging.StreamHandler(sys.stdout),
        logging.FileHandler("agentforge_run.log", encoding="utf-8"),
    ],
)
logging.getLogger("app.plugins.bookmyshow").setLevel(logging.DEBUG)
logging.getLogger("agentforge").setLevel(logging.DEBUG)
logger = logging.getLogger("agentforge.demo")


# ─────────────────────────────────────────────────────────────────────
# Booking configuration
# ─────────────────────────────────────────────────────────────────────
CITY          = "Mumbai"
MOVIE         = "The Odyssey"            # Primary test movie — Phase 11
PREFERRED_TIME    = "07:30 PM"
PREFERRED_THEATRE = "PVR"
TICKET_COUNT  = 2
EMAIL = "agentforge.demo@gmail.com"
PHONE = "9876543210"

# Use tomorrow's date — avoids "past date" failures
SHOW_DATE = date.today() + timedelta(days=3)


async def run_live_demo() -> bool:
    """
    Execute the full BookMyShow automation from Homepage → Seat Selection.

    Returns True if the workflow completed successfully.
    """
    _banner("AGENTFORGE LIVE BROWSER DEMONSTRATION")
    logger.info("Movie       : %s", MOVIE)
    logger.info("City        : %s", CITY)
    logger.info("Date        : %s", SHOW_DATE)
    logger.info("Time        : %s", PREFERRED_TIME)
    logger.info("Theatre     : %s", PREFERRED_THEATRE)
    logger.info("Tickets     : %d", TICKET_COUNT)

    # ── Browser configuration ─────────────────────────────────────────
    browser_options = BrowserOptions(
        headless=False,           # VISIBLE — browser must always be shown
        viewport=Viewport(width=1920, height=1080),
        user_agent=(
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/120.0.0.0 Safari/537.36"
        ),
    )

    manager = BrowserManager(browser_options)

    logger.info("Launching Chromium (headless=False, 1920x1080)...")
    await manager.start()
    session_mgr = await manager.create_session()
    page        = await session_mgr.new_page()

    # Note: bring_to_front is not in the Page interface
    # The browser will be visible due to headless=False

    # ── Build workflow context ────────────────────────────────────────
    plugin_context = PluginContext(
        runtime=None,
        actions=None,
        memory=None,
        configuration=None,
        logger=logger,
    )

    booking_req = BookingRequest(
        city=CITY,
        movie=MOVIE,
        show_date=SHOW_DATE,
        preferred_time=PREFERRED_TIME,
        preferred_theatre=PREFERRED_THEATRE,
        ticket_count=TICKET_COUNT,
        email=EMAIL,
        phone=PHONE,
    )

    context = WorkflowContext(
        plugin_context=plugin_context,
        page=page,
        session=session_mgr.session,
        input_data={
            "booking_request": booking_req,
            "request_id": f"demo-{date.today().isoformat()}",
        },
    )

    # ── Execute workflow ──────────────────────────────────────────────
    workflow = BookingWorkflow()
    logger.info(
        "Executing workflow: %s  (%d steps)", workflow.name, len(workflow.steps)
    )

    start = time.perf_counter()
    result = await workflow.execute(context)
    duration = time.perf_counter() - start

    # ── Result ────────────────────────────────────────────────────────
    _banner("WORKFLOW EXECUTION RESULT")
    status = "OK" if result.success else "FAILED"
    logger.info("Status   : %s", status)
    logger.info("Message  : %s", result.message)
    logger.info("Duration : %.1fs", duration)
    logger.info("URL      : %s", page.url)

    # ── Copy screenshots to artifact directory ────────────────────────
    _copy_screenshots()

    return result.success


def _copy_screenshots() -> None:
    """Copy all step screenshots to the artifact directory."""
    artifact_dir = Path(
        r"C:\Users\Charan\.gemini\antigravity-ide\brain\efa33b91-d099-4ad9-be8c-f4c2efa406de"
    )
    if not artifact_dir.exists():
        return

    import shutil
    count = 0
    for p in sorted(Path(".").glob("*.png")):
        try:
            shutil.copy(p, artifact_dir / p.name)
            count += 1
        except Exception:
            pass
    if count:
        logger.info("Copied %d screenshots to artifact directory", count)


def _banner(title: str) -> None:
    width = 60
    logger.info("=" * width)
    logger.info("  %s", title.center(width - 4))
    logger.info("=" * width)


# ─────────────────────────────────────────────────────────────────────
# Entry point
# ─────────────────────────────────────────────────────────────────────
async def main() -> None:
    try:
        success = await run_live_demo()
    except Exception as e:
        logger.exception("Unhandled exception during demo: %s", e)
        success = False

    # ── Keep browser open for manual inspection ───────────────────────
    _banner("AUTOMATION PAUSED FOR MANUAL INSPECTION")
    logger.info("The browser will remain open.")
    logger.info("Inspect the contact details submission result visually.")
    logger.info("Press Ctrl+C when finished.")

    try:
        while True:
            await asyncio.sleep(1)
    except (KeyboardInterrupt, asyncio.CancelledError):
        logger.info("Closing browser engine...")


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        logger.info("Demonstration session ended.")
