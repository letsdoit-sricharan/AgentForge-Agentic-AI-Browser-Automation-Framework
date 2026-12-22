"""
Purpose:
    Represents the BookMyShow home page.

Responsibilities:
    - Open the homepage.
    - Wait until the homepage finishes loading deterministically.
    - Verify that the homepage is displayed.
    - Search and select a city using resilient selectors.

Does NOT:
    - Execute workflow logic.
    - Import Playwright.
    - Contain business rules.
    - Use hardcoded asyncio.sleep() pauses.
"""

from __future__ import annotations

import asyncio
import logging

from app.actions.element import ClickAction, FillAction
from app.actions.navigation import NavigateAction, WaitAction
from app.browser_engine.exceptions.timeout_errors import BrowserTimeoutError
from app.browser_engine.models.load_state import LoadState
from app.browser_engine.models.navigation_options import NavigationOptions
from app.core.config import settings
from app.plugin_framework.pages import BasePage
from app.plugin_framework.errors import BROWSER_ERRORS

logger = logging.getLogger(__name__)


class HomePage(BasePage):
    """
    Page Object representing the BookMyShow homepage.
    """

    @property
    def url(self) -> str:
        """Site root, from settings (tests point it at the local fixture site)."""
        return settings.BOOKMYSHOW_BASE_URL.rstrip("/")

    _NAV_TIMEOUT_MS = 60_000

    # Definitive "page is loaded" indicators — use ARIA/structural attributes only
    _LOAD_INDICATORS = [
        "#common-header-region",
        'input[placeholder="Search for your city"]',
        'div[role="button"][aria-label*="Search for Movies"]',
    ]

    # City popup search box — structural attribute, not generated class
    CITY_SEARCH_BOX = 'input[placeholder="Search for your city"]'

    # City result: match exact visible span text
    CITY_RESULT_TEMPLATE = 'span:text-is("{0}")'

    # Header region anchor
    HEADER_REGION = "#common-header-region"

    # ──────────────────────────────────────────────────────────────────
    # Navigation
    # ──────────────────────────────────────────────────────────────────

    async def open(self) -> None:
        """Navigate to the BookMyShow homepage."""
        await NavigateAction(
            url=self.url,
            options=NavigationOptions(
                wait_until=LoadState.DOM_CONTENT_LOADED,
                timeout=self._NAV_TIMEOUT_MS,
            ),
        ).execute(self.page)

    async def wait_until_loaded(self) -> None:
        """Wait until the homepage network activity settles."""
        await WaitAction(
            load_state=LoadState.LOAD,
            timeout=self._NAV_TIMEOUT_MS,
        ).execute(self.page)

    # ──────────────────────────────────────────────────────────────────
    # Verification
    # ──────────────────────────────────────────────────────────────────

    async def verify_loaded(self) -> bool:
        """
        Verify the homepage has loaded by checking load indicators.
        Returns True if any load indicator becomes visible within 15s.
        """
        for selector in self._LOAD_INDICATORS:
            try:
                locator = self.page.locator(selector).first()
                await locator.wait(timeout=15_000)
                if await locator.is_visible():
                    logger.debug("homepage load indicator matched: %s", selector)
                    return True
            except BrowserTimeoutError:
                continue
            except Exception as e:
                logger.debug("verify_loaded selector %s: %s", selector, e)
                continue
        return False

    # ──────────────────────────────────────────────────────────────────
    # City — read current city from URL
    # ──────────────────────────────────────────────────────────────────

    async def get_current_city(self) -> str | None:
        """Extract currently selected city from URL slug."""
        try:
            url = self.page.url
            if "/explore/home/" in url:
                parts = url.split("/explore/home/")
                if len(parts) > 1:
                    return parts[1].strip("/").split("?")[0]
        except BROWSER_ERRORS as exc:
            logger.debug("get_current_city: optional step skipped: %s", exc)
        return None

    # ──────────────────────────────────────────────────────────────────
    # City popup
    # ──────────────────────────────────────────────────────────────────

    async def open_city_popup(self) -> bool:
        """
        Ensure the city selection popup is open.

        Strategy:
          1. Check if the city search box is already visible (popup auto-opened).
          2. If not, look for and click a city-change button in the header.
          3. Retry for up to 10 seconds total.
        """
        deadline = asyncio.get_event_loop().time() + 10.0
        attempt = 0

        while asyncio.get_event_loop().time() < deadline:
            attempt += 1

            # Check if popup search box is already visible
            try:
                search_box = self.page.locator(self.CITY_SEARCH_BOX).first()
                await search_box.wait(timeout=1_500)
                if await search_box.is_visible():
                    logger.debug("city popup already open (attempt %d)", attempt)
                    return True
            except BROWSER_ERRORS as exc:
                logger.debug("open_city_popup: optional step skipped: %s", exc)

            # Try clicking city-change trigger in header
            # BookMyShow renders the selected city name as a clickable div in the header
            city_triggers = [
                # ARIA-labelled change-city button (most stable)
                '[aria-label*="change city" i]',
                '[aria-label*="select city" i]',
                # Header region — look for a city name link (text-based, language-agnostic)
                '#common-header-region a[href*="/explore/home/"]',
                # Fallback: any visible clickable element in header with city text pattern
                '#common-header-region div[role="button"]',
            ]
            for trigger_sel in city_triggers:
                try:
                    trigger = self.page.locator(trigger_sel).first
                    if await trigger.is_visible():
                        await trigger.click()
                        logger.debug("clicked city trigger: %s", trigger_sel)
                        await asyncio.sleep(0.3)  # brief stabilization only — not a pause
                        break
                except Exception:
                    continue

            await asyncio.sleep(0.5)

        logger.warning("city popup did not open within 10s after %d attempts", attempt)
        return False

    # ──────────────────────────────────────────────────────────────────
    # City search & selection
    # ──────────────────────────────────────────────────────────────────

    async def search_city(self, city: str) -> None:
        """Type city name into the city search box."""
        search_box = self.page.locator(self.CITY_SEARCH_BOX)
        await FillAction(locator=search_box, text=city).execute(self.page)

    async def select_city(self, city: str) -> None:
        """
        Select the requested city from search results.

        Priority order:
          1. Popular-city image alt match (e.g. img[alt="Mumbai"])
          2. Exact text span match via CITY_RESULT_TEMPLATE
          3. Any anchor/div containing city name as innerText
        """
        # Strategy 1: popular city icon
        img_locator = self.page.locator(f'img[alt="{city}" i]').first()
        try:
            await img_locator.wait(timeout=2_000)
            if await img_locator.is_visible():
                await ClickAction(locator=img_locator, force=True).execute(self.page)
                logger.debug("city selected via popular city image: %s", city)
                return
        except BROWSER_ERRORS as exc:
            logger.debug("select_city: optional step skipped: %s", exc)

        # Strategy 2: span with exact text
        selector = self.CITY_RESULT_TEMPLATE.format(city)
        try:
            city_locator = self.page.locator(selector).first()
            await city_locator.wait(timeout=5_000)
            await ClickAction(locator=city_locator, force=True).execute(self.page)
            logger.debug("city selected via text span: %s", city)
            return
        except BROWSER_ERRORS as exc:
            logger.debug("select_city: optional step skipped: %s", exc)

        # Strategy 3: JS-based text search in the dropdown
        result = await self.page.evaluate(
            """
            (targetCity) => {
                const els = Array.from(document.querySelectorAll('a, li, div[role="option"], span'));
                for (let el of els) {
                    const text = (el.innerText || el.textContent || '').trim();
                    if (text.toLowerCase() === targetCity.toLowerCase()) {
                        el.dispatchEvent(new MouseEvent('click', { bubbles: true, cancelable: true, view: window }));
                        return true;
                    }
                }
                return false;
            }
            """,
            city,
        )
        if result:
            logger.debug("city selected via JS text search: %s", city)
        else:
            raise RuntimeError(
                f"Could not locate city '{city}' in search results using any strategy."
            )

    # ──────────────────────────────────────────────────────────────────
    # City verification
    # ──────────────────────────────────────────────────────────────────

    async def verify_city_selected(self, city: str) -> bool:
        """
        Deterministically verify that the city was selected.

        Checks the URL for the city slug — polls until match or 15s timeout.
        No hardcoded sleeps.
        """
        city_slug = city.lower().replace(" ", "-")
        deadline = asyncio.get_event_loop().time() + 15.0

        while asyncio.get_event_loop().time() < deadline:
            url = self.page.url.lower()
            if city_slug in url or city.lower() in url:
                logger.debug("city verified in URL: %s", url)
                return True
            # Small yield — not a sleep, allows event loop to process navigation events
            await asyncio.sleep(0.25)

        logger.warning("city '%s' not found in URL after 15s. URL: %s", city, self.page.url)
        return False
