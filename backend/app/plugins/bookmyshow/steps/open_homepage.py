"""
Purpose:
    Opens the BookMyShow homepage.

Responsibilities:
    - Coordinate the business operation of opening the homepage.
    - Delegate browser interactions to the HomePage Page Object.

Does NOT:
    - Import Playwright.
    - Perform browser automation directly.
    - Contain page selectors.
"""

from __future__ import annotations

from app.plugin_framework.workflow.workflow_context import WorkflowContext
from app.plugins.bookmyshow.pages.home_page import HomePage
from app.plugins.bookmyshow.steps.base_step import BaseBookMyShowStep


class OpenHomepageStep(BaseBookMyShowStep):
    """
    Workflow step responsible for opening the BookMyShow homepage.
    """

    @property
    def name(self) -> str:
        return "open_homepage"

    @property
    def success_message(self) -> str:
        return "BookMyShow homepage opened successfully."

    async def perform(self, context: WorkflowContext) -> None:
        home_page = HomePage(context)
        await home_page.open()
        await home_page.wait_until_loaded()

    async def postcondition(self, context: WorkflowContext) -> str | None:
        if not await HomePage(context).verify_loaded():
            return "BookMyShow homepage did not load."
        return None
