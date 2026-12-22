"""Shared fixtures for the offline end-to-end tests (M5, M6).

Registered in backend/conftest.py through ``pytest_plugins``. Not a
conftest.py of its own: the test folders are not packages, so a second
module named ``conftest`` would shadow the root one.

``site`` is one fixture site for the whole run; ``on_fixture_site`` points the
plugin at it (and runs the browser headless); ``page`` is a fresh headless
Chromium page.
"""

from __future__ import annotations

from datetime import date

import pytest

from app.core.config import settings
from tests.fixture_site import FixtureSite


@pytest.fixture(scope="session")
def site():
    with FixtureSite(today=date.today()) as running:
        yield running


@pytest.fixture
def on_fixture_site(site, monkeypatch):
    monkeypatch.setattr(settings, "BOOKMYSHOW_BASE_URL", site.url)
    monkeypatch.setattr(settings, "HEADLESS", True)
    site.requests.clear()
    return site


@pytest.fixture
async def page():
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
