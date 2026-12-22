from __future__ import annotations

import asyncio
import logging

from app.browser_engine.models.screenshot_options import ScreenshotOptions
from app.plugin_framework.workflow.workflow_context import WorkflowContext
from app.plugins.bookmyshow.pages.checkout_page import CheckoutPage
from app.plugins.bookmyshow.steps.base_step import BaseBookMyShowStep
from app.plugins.bookmyshow.diagnostics import capture_failure_state
from app.core.artifacts import artifact_path

logger = logging.getLogger(__name__)


class ContactDetailsStep(BaseBookMyShowStep):
    """
    Step to handle the Terms & Conditions popup and fill Contact Details.
    Stops immediately after successful submission.
    """

    irreversible = True  # gated by app.plugin_framework.safety

    @property
    def name(self) -> str:
        return "contact_details"

    async def perform(self, context: WorkflowContext) -> None:
        logger.info(f"[{self.name}] checking for Terms & Conditions...")
        
        request = context.input_data.get("booking_request")

        email = (getattr(request, "email", None) or "").strip()
        phone = (getattr(request, "phone", None) or "").strip()
        if not email or not phone:
            raise RuntimeError(
                "Explicitly authorized email and phone are required; "
                "fabricated fallback contact details are prohibited."
            )

        page = CheckoutPage(context)

        # 1. Terms & Conditions
        has_terms = await page.wait_for_terms_popup()
        if has_terms:
            logger.info(f"[{self.name}] Terms popup detected. Accepting...")
            await context.page.screenshot(ScreenshotOptions(path=artifact_path("18_terms_popup.png")))
            await asyncio.sleep(2.0) # Requested pause
            
            accepted = await page.accept_terms()
            if not accepted:
                await capture_failure_state(context.page, "terms_accept_failed")
                raise RuntimeError("Failed to click Accept on the Terms & Conditions popup.")
            logger.info(f"[{self.name}] Terms accepted.")
        else:
            logger.info(f"[{self.name}] No Terms popup detected. Proceeding...")

        # 2. Contact Details
        logger.info(f"[{self.name}] waiting for Contact Details page...")
        has_contact_page = await page.wait_for_contact_page()
        
        if not has_contact_page:
            await capture_failure_state(context.page, "contact_page_not_found")
            raise RuntimeError("Contact Details page did not load.")
            
        logger.info(f"[{self.name}] Contact page visible.")
        await context.page.screenshot(ScreenshotOptions(path=artifact_path("19_contact_details.png")))
        await asyncio.sleep(2.0) # Requested pause

        # 3. Fill Contact Details
        filled = await page.fill_contact_details(email, phone)
        if not filled:
            await capture_failure_state(context.page, "contact_fill_failed")
            raise RuntimeError("Failed to fill or validate Contact Details.")
            
        logger.info(f"[{self.name}] Contact details filled successfully.")
        await context.page.screenshot(ScreenshotOptions(path=artifact_path("20_contact_filled.png")))
        
        # 4. Submit Contact Details
        logger.info(f"[{self.name}] submitting contact details...")
        submitted = await page.submit_contact_details()
        if not submitted:
            await capture_failure_state(context.page, "contact_submit_failed")
            raise RuntimeError("Failed to submit Contact Details.")
            
        logger.info(f"[{self.name}] Contact details submitted successfully.")
        await context.page.screenshot(ScreenshotOptions(path=artifact_path("21_contact_submitted.png")))
        await asyncio.sleep(2.0) # Requested pause
        
        # Store execution report data
        self._report = {
            "Current URL": context.page.url,
            "Final URL": context.page.url,
            "Terms popup detected?": has_terms,
            "Email field located?": True,
            "Phone field located?": True,
            "Validation passed?": True
        }

    def success_message(self) -> str:
        report_str = "Contact Details successfully filled and submitted. Automation stopped before payment.\n"
        if hasattr(self, "_report"):
            report_str += "Execution Report:\n"
            for k, v in self._report.items():
                report_str += f" - {k}: {v}\n"
        return report_str
