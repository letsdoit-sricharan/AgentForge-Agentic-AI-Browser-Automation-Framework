from __future__ import annotations

import logging
from app.plugin_framework.workflow.workflow_context import WorkflowContext
from app.plugins.bookmyshow.models.booking_request import BookingRequest
from app.plugins.bookmyshow.pages.home_page import HomePage
from app.plugins.bookmyshow.state.booking_state import (
    BrowserStage,
    ensure_booking_state,
    save_booking_state,
)
from app.plugins.bookmyshow.steps.base_step import BaseBookMyShowStep
from app.browser_engine.models.screenshot_options import ScreenshotOptions
from app.core.artifacts import artifact_path

logger = logging.getLogger(__name__)

class SelectCityStep(BaseBookMyShowStep):

    @property
    def name(self) -> str:
        return "select_city"

    @property
    def success_message(self) -> str:
        return "City selected successfully."

    async def perform(
        self,
        context: WorkflowContext,
    ) -> None:

        request: BookingRequest = context.input_data["booking_request"]
        state = ensure_booking_state(context, request)
        home = HomePage(context)
        
        logger.info("Opening homepage and waiting for stabilization...")
        
        # 1. Take loaded screenshot
        await home.page.screenshot(
            ScreenshotOptions(path=artifact_path("01_homepage_loaded.png"), full_page=True)
        )

        logger.info("Checking currently selected city...")
        current_city = await home.get_current_city()
        
        # Scenario C: Popup is dismissed, city already matches
        if current_city and request.city.lower() in current_city.lower():
            logger.info(f"City '{request.city}' is already selected.")
            state.observed_city = current_city
            state.stage = BrowserStage.HOMEPAGE
            state.last_verified_action = "select_city"
            save_booking_state(context, state)
            await home.page.screenshot(
                ScreenshotOptions(path=artifact_path("03_city_selected.png"), full_page=True)
            )
            return

        logger.info("Waiting for city popup...")
        
        # Scenario A / B / D: Open the city popup
        is_popup_open = await home.open_city_popup()
        if not is_popup_open:
            # Scenario D: Popup fails to appear
            error_msg = "City selection popup failed to appear."
            logger.error(error_msg)
            raise RuntimeError(error_msg)
            
        logger.info("City popup detected.")
        
        # 2. Take popup screenshot
        await home.page.screenshot(
            ScreenshotOptions(path=artifact_path("02_city_popup.png"), full_page=True)
        )

        logger.info(f"Selecting city: {request.city}")
        
        # Search and click the city
        await home.search_city(request.city)
        
        try:
            await home.select_city(request.city)
        except Exception as e:
            error_msg = f"Failed to click city '{request.city}': {e}"
            logger.error(error_msg)
            raise RuntimeError(error_msg)

        logger.info("Verifying city selection...")
        
        # 3. Verify
        is_selected = await home.verify_city_selected(request.city)
        
        if not is_selected:
            # Capture failure screenshot
            await home.page.screenshot(
                ScreenshotOptions(path=artifact_path("03_city_selected_failed.png"), full_page=True)
            )
            error_msg = f"Unable to verify city '{request.city}' was selected."
            logger.error(error_msg)
            raise RuntimeError(error_msg)

        state.observed_city = await home.get_current_city() or request.city
        state.stage = BrowserStage.HOMEPAGE
        state.last_verified_action = "select_city"
        save_booking_state(context, state)

        # Success screenshot
        await home.page.screenshot(
            ScreenshotOptions(path=artifact_path("03_city_selected.png"), full_page=True)
        )
        
        logger.info("Verification passed.")
