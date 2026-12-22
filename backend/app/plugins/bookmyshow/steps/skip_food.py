import logging

from app.browser_engine.models.screenshot_options import ScreenshotOptions
from app.plugin_framework.workflow.workflow_context import WorkflowContext
from app.plugins.bookmyshow.diagnostics import capture_failure_state
from app.plugins.bookmyshow.pages.food_page import FoodPage
from app.plugins.bookmyshow.steps.base_step import BaseBookMyShowStep
from app.core.artifacts import artifact_path

logger = logging.getLogger(__name__)


class SkipFoodStep(BaseBookMyShowStep):
    """
    Optional step to handle the Food & Beverages page on BookMyShow.
    Detects if the food page is present. If so, clicks "Skip" and verifies navigation.
    """

    @property
    def name(self) -> str:
        return "skip_food"

    def success_message(self) -> str:
        return "Food page skipped successfully."

    async def perform(self, context: WorkflowContext) -> bool:
        food_page = FoodPage(context)

        logger.info("  [skip_food] checking for Food & Beverages page...")
        is_food_page = await food_page.wait_for_food_page()

        if not is_food_page:
            logger.info("  [skip_food] food page not detected. Skipping step.")
            return True

        logger.info("  [skip_food] food page detected.")
        
        try:
            await context.page.screenshot(
                ScreenshotOptions(path=artifact_path("16_food_page.png"), full_page=False)
            )
        except Exception:
            pass

        logger.info("  [skip_food] clicking Skip button...")
        skip_success = await food_page.skip_food()
        if not skip_success:
            await capture_failure_state(context.page, "skip_food_failed")
            logger.warning("  [skip_food] could not click Skip. The workflow might fail if it's blocked.")
            # We don't raise RuntimeError yet, because BookMyShow might auto-navigate
            # or the button might not have been strictly required to disappear.
        else:
            logger.info("  [skip_food] skip button clicked.")

        logger.info("  [skip_food] verifying navigation away from food page...")
        nav_success = await food_page.verify_food_skipped()
        
        if not nav_success:
            await capture_failure_state(context.page, "food_navigation_failed")
            raise RuntimeError(
                f"Failed to navigate away from the food page. URL: {context.page.url}"
            )

        logger.info("  [skip_food] successfully skipped food page [OK]")
        
        try:
            await context.page.screenshot(
                ScreenshotOptions(path=artifact_path("17_food_skipped.png"), full_page=False)
            )
        except Exception:
            pass

        return True
