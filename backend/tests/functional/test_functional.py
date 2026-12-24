"""
Functional tests for AgentForge.

These exercise real code paths, but stay fully offline:
  * No request ever reaches in.bookmyshow.com.
  * No LLM call is ever made (keys are blanked by the root conftest).
  * Browser tests run headless Chromium against local HTML files only.

The HTTP API is tested in tests/conversation (/api/tasks).
"""

from __future__ import annotations

import pytest


# ---------------------------------------------------------------------------
# 1. Plugin system + workflow contract
# ---------------------------------------------------------------------------
class TestPluginAndWorkflow:
    def test_bookmyshow_plugin_is_discovered(self):
        from app.api.plugin_runtime import orchestrator

        assert "bookmyshow" in orchestrator.get_available_plugins()

    def test_workflow_core_step_order(self):
        from app.plugins.bookmyshow.workflows.booking_workflow import BookingWorkflow

        names = [type(s).__name__ for s in BookingWorkflow()._steps] if hasattr(
            BookingWorkflow(), "_steps"
        ) else [type(s).__name__ for s in BookingWorkflow().steps]
        expected_prefix = [
            "OpenHomepageStep",
            "SelectCityStep",
            "SearchMovieStep",
            "SelectMovieStep",
            "ChooseDateStep",
            "ChooseTheatreStep",
            "ChooseShowStep",
            "ChooseSeatsStep",
        ]
        assert names[: len(expected_prefix)] == expected_prefix

    def test_workflow_stops_before_payment_as_documented(self):
        """The workflow's own docstring promises: no payment, no login, no UPI,
        no ticket download. This guards that safety contract."""
        from app.plugins.bookmyshow.workflows.booking_workflow import BookingWorkflow

        wf = BookingWorkflow()
        steps = getattr(wf, "_steps", None) or wf.steps
        names = {type(s).__name__ for s in steps}
        forbidden = {
            "GenerateQRPaymentStep",
            "MonitorPaymentStep",
            "InitiatePaymentStep",
            "SelectPaymentStep",
            "TicketRetrievalStep",
        }
        assert not (names & forbidden), f"payment steps registered: {sorted(names & forbidden)}"


# ---------------------------------------------------------------------------
# 2. Browser engine, real headless Chromium, local files only
# ---------------------------------------------------------------------------
FORM_HTML = """<!doctype html><html><head><title>AF Test</title></head><body>
<input id="name"><button id="go" onclick="document.getElementById('out').textContent='Hello '+document.getElementById('name').value">Go</button>
<div id="out"></div></body></html>"""


@pytest.fixture
async def page(tmp_path):
    from app.browser_engine.implementations.playwright.playwright_adapter import PlaywrightAdapter
    from app.browser_engine.implementations.playwright.playwright_browser import PlaywrightBrowser
    from app.browser_engine.models.browser_options import BrowserOptions

    browser = PlaywrightBrowser(PlaywrightAdapter())
    await browser.launch(BrowserOptions(headless=True))
    try:
        session = await browser.new_session()
        yield await session.new_page()
    finally:
        await browser.close()


class TestBrowserEngine:
    async def test_navigate_fill_click_read(self, page, tmp_path):
        f = tmp_path / "form.html"
        f.write_text(FORM_HTML, encoding="utf-8")
        await page.goto(f.as_uri())
        assert await page.title() == "AF Test"
        await page.locator("#name").fill("AgentForge")
        await page.locator("#go").click()
        assert (await page.locator("#out").text()).strip() == "Hello AgentForge"

    async def test_evaluate_javascript(self, page, tmp_path):
        f = tmp_path / "form.html"
        f.write_text(FORM_HTML, encoding="utf-8")
        await page.goto(f.as_uri())
        assert await page.evaluate("1 + 2") == 3

