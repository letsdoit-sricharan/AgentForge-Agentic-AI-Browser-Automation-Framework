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
from app.plugins.bookmyshow.steps.decision_result import unavailable

# The HTTP status of the page's own load (0 when the browser cannot tell).
_NAVIGATION_STATUS = """
() => {
  const nav = performance.getEntriesByType('navigation')[0];
  return nav && nav.responseStatus ? nav.responseStatus : 0;
}
"""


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

    async def perform(self, context: WorkflowContext):
        home_page = HomePage(context)
        await home_page.open()
        status = await context.page.evaluate(_NAVIGATION_STATUS)
        if isinstance(status, int) and status >= 400:
            # The site is down or refusing: nothing on the page can fix that,
            # so no recovery and no retry (unavailable).
            return unavailable(
                f"The site answered HTTP {status} instead of its home page; it may be down. Try again later."
            )
        await home_page.wait_until_loaded()
        return None

    async def postcondition(self, context: WorkflowContext) -> str | None:
        if not await HomePage(context).verify_loaded():
            return "BookMyShow homepage did not load."
        return None
