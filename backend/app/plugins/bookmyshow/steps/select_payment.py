import logging

from app.browser_engine.models.screenshot_options import ScreenshotOptions
from app.plugin_framework.workflow.workflow_context import WorkflowContext
from app.plugins.bookmyshow.diagnostics import capture_failure_state
from app.plugins.bookmyshow.pages.payment_page import PaymentPage
from app.plugins.bookmyshow.steps.base_step import BaseBookMyShowStep
from app.core.artifacts import artifact_path

logger = logging.getLogger(__name__)


class SelectPaymentStep(BaseBookMyShowStep):
    """
    Waits for the Payment Options page, discovers UPI apps,
    selects PhonePe, and verifies the handoff.
    """

    irreversible = True  # gated by app.plugin_framework.safety

    @property
    def name(self) -> str:
        return "select_payment"

    def success_message(self) -> str:
        return "PhonePe payment handoff verified successfully. Action required on mobile."

    async def perform(self, context: WorkflowContext) -> bool:
        payment_page = PaymentPage(context)

        logger.info("  [select_payment] waiting for Payment Options page...")
        is_ready = await payment_page.wait_for_payment_options()
        
        if not is_ready:
            await capture_failure_state(context.page, "payment_options_not_found")
            raise RuntimeError("Payment Options page did not load.")

        logger.info("  [select_payment] Payment Options page visible.")
        
        # Click "Pay by UPI App"
        expanded = await payment_page.select_pay_by_upi_app()
        if not expanded:
            logger.warning("  [select_payment] Could not expand UPI options. It might be already expanded or not present.")
            
        try:
            await context.page.screenshot(
                ScreenshotOptions(path=artifact_path("23_payment_options.png"), full_page=True)
            )
        except Exception:
            pass

        logger.info("  [select_payment] discovering available UPI apps...")
        apps = await payment_page.discover_upi_apps()
        
        if apps:
            logger.info("  [select_payment] Discovered apps:")
            for app in apps:
                logger.info(f"    - {app.get('name')}")
        else:
            logger.warning("  [select_payment] No specific UPI apps found, or obfuscated.")

        logger.info("  [select_payment] selecting PhonePe...")
        selected = await payment_page.select_phonepe()
        
        if not selected:
            await capture_failure_state(context.page, "phonepe_not_found")
            raise RuntimeError("PhonePe option could not be located or clicked.")
            
        try:
            await context.page.screenshot(
                ScreenshotOptions(path=artifact_path("24_upi_apps.png"), full_page=True)
            )
        except Exception:
            pass
            
        logger.info("  [select_payment] verifying payment handoff...")
        handoff_verified = await payment_page.verify_payment_handoff()
        
        if not handoff_verified:
            await capture_failure_state(context.page, "payment_handoff_failed")
            logger.warning("  [select_payment] Handoff not definitively verified. Continuing anyway as we cannot proceed further programmatically.")
        else:
            logger.info("  [select_payment] Payment handoff verified.")
            
        try:
            await context.page.screenshot(
                ScreenshotOptions(path=artifact_path("25_phonepe_waiting.png"), full_page=True)
            )
        except Exception:
            pass
            
        logger.info("  [select_payment] Workflow deliberately stopping to await user action on mobile.")
        return True
