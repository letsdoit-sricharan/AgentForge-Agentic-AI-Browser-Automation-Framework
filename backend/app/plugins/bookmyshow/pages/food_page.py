from __future__ import annotations

import asyncio
import logging
from typing import Any

from app.plugin_framework.pages import BasePage

logger = logging.getLogger(__name__)


class FoodPage(BasePage):
    """
    Page object for the optional Food & Beverages page on BookMyShow.
    """

    async def wait_for_food_page(self) -> bool:
        """
        Wait for the food-and-beverages page to load or determine if it was skipped.
        Returns True if on the food page, False otherwise.
        """
        logger.debug("wait_for_food_page: verifying if food-and-beverages page is active...")
        for attempt in range(10):
            try:
                url = self.page.url
                if "food-and-beverages" in url:
                    logger.debug("wait_for_food_page: URL contains food-and-beverages.")
                    return True
                
                # Check for other indicators if URL is different
                has_heading = await self.page.js_bridge.evaluate("""
                () => {
                    const headings = Array.from(document.querySelectorAll('h1, h2, h3, div'));
                    for (let h of headings) {
                        const text = (h.innerText || '').toLowerCase();
                        if (text.includes('food') || text.includes('beverage') || text.includes('snacks')) {
                            return true;
                        }
                    }
                    return false;
                }
                """)
                if has_heading:
                    logger.debug("wait_for_food_page: Found food/beverages heading.")
                    return True
                
            except Exception as e:
                logger.debug(f"wait_for_food_page: Error checking page state: {e}")

            await asyncio.sleep(0.5)

        logger.debug("wait_for_food_page: Food page not detected after timeout.")
        return False

    async def skip_food(self) -> bool:
        """
        Locate and click the "Skip" / "Continue" button on the food page.
        """
        logger.debug("skip_food: locating skip button...")
        for attempt in range(10):
            try:
                result = await self.page.js_bridge.evaluate("""
                () => {
                    const candidates = Array.from(document.querySelectorAll('button, div[role="button"], a, span'));
                    for (let el of candidates) {
                        const text = (el.innerText || el.textContent || '').trim().toLowerCase();
                        if (
                            text === 'skip' ||
                            text === 'skip all' ||
                            text === 'no thanks' ||
                            text === 'continue without food' ||
                            text === 'proceed without snacks' ||
                            text === 'continue' ||
                            text === 'done'
                        ) {
                            const rect = el.getBoundingClientRect();
                            if (rect.width > 0 && rect.height > 0) {
                                // Prefer not clicking something that says 'add' 
                                if (text.includes('add') || text.includes('main content')) continue;
                                
                                const isDisabled = (
                                    el.disabled ||
                                    el.getAttribute('aria-disabled') === 'true' ||
                                    el.classList.contains('disabled')
                                );
                                if (!isDisabled) {
                                    el.click();
                                    return { clicked: true, text: text };
                                }
                            }
                        }
                    }
                    return { clicked: false };
                }
                """)
                if result and result.get("clicked"):
                    logger.info(f"skip_food: Clicked '{result.get('text')}' (attempt {attempt + 1})")
                    return True
            except Exception as e:
                logger.debug(f"skip_food: Error on attempt {attempt + 1}: {e}")

            await asyncio.sleep(1.0)
            
        return False

    async def verify_food_skipped(self) -> bool:
        """
        Verify navigation away from the food page.
        """
        logger.debug("verify_food_skipped: waiting for URL to change...")
        for attempt in range(10):
            url = self.page.url
            if "food-and-beverages" not in url:
                logger.debug(f"verify_food_skipped: URL is now {url}, successfully navigated away.")
                return True
            await asyncio.sleep(1.0)
            
        logger.debug("verify_food_skipped: Timeout waiting for navigation.")
        return False
