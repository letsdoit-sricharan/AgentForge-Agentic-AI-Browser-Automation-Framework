"""
Purpose:
    Represents the BookMyShow theatre and showtime selection page.

Responsibilities:
    - Wait for theatre listings and showtimes to render.
    - Select a date, detect the correct theatre, and click a showtime.
    - Handle age-rating popups that appear after showtime click.
    - Verify navigation to seat layout or terms page.

Does NOT:
    - Execute workflow logic.
    - Import Playwright directly.
    - Use hardcoded asyncio.sleep() pauses.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from app.actions.element import ClickAction
from app.plugin_framework.pages import BasePage

logger = logging.getLogger(__name__)


class TheatrePage(BasePage):
    """
    Page Object representing the theatre and show selection page on live BookMyShow.
    """

    ACCEPT_TERMS_BUTTON = "text=Accept"

    # ──────────────────────────────────────────────────────────────────
    # Waiters
    # ──────────────────────────────────────────────────────────────────

    async def wait_for_theatres(self, timeout_sec: float = 30.0) -> None:
        """
        Wait until showtime buttons are rendered on the page.
        Detection: any interactive element with a time pattern (HH:MM).
        """
        deadline = asyncio.get_event_loop().time() + timeout_sec
        while asyncio.get_event_loop().time() < deadline:
            found = await self.page.evaluate("""
            () => {
                const btns = Array.from(document.querySelectorAll(
                    'div[role="button"], a[role="button"], button, a[href*="buytickets"]'
                ));
                for (let b of btns) {
                    const text  = (b.innerText || '').trim();
                    const label = b.getAttribute('aria-label') || '';
                    if (/\\b\\d{1,2}:\\d{2}\\b/.test(text) || /\\b\\d{1,2}:\\d{2}\\b/.test(label)) {
                        return true;
                    }
                }
                return false;
            }
            """)
            if found:
                logger.debug("wait_for_theatres: showtimes detected")
                return
            await asyncio.sleep(0.5)
        raise RuntimeError(
            "No theatre listings or showtimes found on the page within "
            f"{timeout_sec:.0f}s timeout."
        )

    # ──────────────────────────────────────────────────────────────────
    # Date selection
    # ──────────────────────────────────────────────────────────────────

    async def select_date(self, show_date: str) -> None:
        """
        Select a specific date for the movie.

        BookMyShow uses `id="YYYYMMDD"` on date container divs.
        Falls back to text-attribute matching if ID is not found.
        After click, waits for the theatre listing to refresh (DOM change detection).
        """
        await self.wait_for_theatres()

        # Normalize: "2026-07-26" → "20260726"
        norm_date = show_date.replace("-", "").replace("/", "")

        # Capture theatre count before date click — detect refresh
        before_count = await self._count_showtime_buttons()

        # Strategy 1: native Playwright ID selector (most reliable)
        clicked = False
        try:
            date_btn = self.page.locator(
                f'div[id="{norm_date}"], li[id="{norm_date}"], a[id="{norm_date}"]'
            ).first()
            if await date_btn.is_visible():
                await date_btn.click()
                logger.debug("date selected via ID selector: %s", norm_date)
                clicked = True
        except Exception as e:
            logger.debug("date ID click failed: %s", e)

        # Strategy 2: JS attribute/text search
        if not clicked:
            res = await self.page.evaluate(
                """
                ([targetDate, targetNorm]) => {
                    const btns = Array.from(
                        document.querySelectorAll('a, button, div[role="button"], li, div')
                    );
                    for (let b of btns) {
                        const text  = (b.innerText || b.textContent || '').trim().toUpperCase();
                        const attrs = Array.from(b.attributes)
                            .map(a => `${a.name}="${a.value}"`)
                            .join(' ')
                            .toLowerCase();

                        if (
                            attrs.includes(targetDate.toLowerCase()) ||
                            attrs.includes(targetNorm.toLowerCase()) ||
                            (b.id && b.id === targetNorm) ||
                            text.includes(targetDate.toUpperCase())
                        ) {
                            const clickTarget = b.tagName.toLowerCase() === 'a'
                                ? b : (b.closest('a') || b);
                            if (clickTarget.href) {
                                return { action: 'HREF', value: clickTarget.href };
                            }
                            b.dispatchEvent(
                                new MouseEvent('click', { bubbles: true, cancelable: true, view: window })
                            );
                            return { action: 'CLICKED', text: text.substring(0,30) };
                        }
                    }
                    return null;
                }
                """,
                [show_date, norm_date],
            )
            if res and isinstance(res, dict):
                if res.get("action") == "HREF":
                    await self.page.goto(res["value"])
                    logger.debug("date: navigated via href")
                else:
                    logger.debug("date: JS clicked: %s", res.get("text"))
                clicked = True

        if not clicked:
            logger.warning("date selection: could not find date %s/%s", show_date, norm_date)

        # Wait for theatre list to reflect the selected date
        # (either count changes or page URL updates)
        await self._wait_for_theatre_refresh(before_count, timeout_sec=8.0)

    async def _count_showtime_buttons(self) -> int:
        """Count currently visible showtime buttons."""
        try:
            count = await self.page.evaluate("""
            () => {
                const btns = Array.from(document.querySelectorAll(
                    'div[role="button"], a[role="button"], button, a[href*="buytickets"]'
                ));
                return btns.filter(b => {
                    const text  = (b.innerText || '').trim();
                    const label = b.getAttribute('aria-label') || '';
                    return /\\b\\d{1,2}:\\d{2}\\b/.test(text) || /\\b\\d{1,2}:\\d{2}\\b/.test(label);
                }).length;
            }
            """)
            return int(count)
        except Exception:
            return 0

    async def _wait_for_theatre_refresh(
        self, before_count: int, timeout_sec: float = 8.0
    ) -> None:
        """
        Wait for the theatre listing to refresh after a date click.
        Detects the refresh via count change (re-render) or a brief loading state.
        If count doesn't change, simply waits for stable DOM.
        """
        deadline = asyncio.get_event_loop().time() + timeout_sec
        # First, wait for any loading indicator to disappear
        while asyncio.get_event_loop().time() < deadline:
            current_count = await self._count_showtime_buttons()
            # Either the count changed (refresh happened) or stayed stable for 1s
            if current_count != before_count:
                logger.debug(
                    "theatre list refreshed: %d → %d showtimes", before_count, current_count
                )
                return
            await asyncio.sleep(0.5)
        # Timeout — continue anyway (date may have been already selected)
        logger.debug("_wait_for_theatre_refresh: no count change detected, continuing")

    # ──────────────────────────────────────────────────────────────────
    # Theatre detection
    # ──────────────────────────────────────────────────────────────────

    async def get_theatres(self) -> list[str]:
        """
        Retrieve available theatre names on the page.

        Uses heading text and anchor-link patterns — NOT generated CSS class names.
        """
        script = """
        () => {
            // BookMyShow renders cinema names as headings/links adjacent to showtime buttons
            // Strategy: find elements containing time-pattern children → parent text is theatre name
            const names = new Set();

            // Look for all buytickets anchors and walk up to find the cinema name
            const links = Array.from(document.querySelectorAll('a[href*="buytickets"]'));
            for (let link of links) {
                // Walk up max 8 levels looking for a heading or named container
                let el = link.parentElement;
                let depth = 0;
                while (el && depth < 8) {
                    const tag = el.tagName.toLowerCase();
                    if (['h2','h3','h4','strong'].includes(tag)) {
                        const text = (el.innerText || '').trim();
                        if (text.length > 3 && text.length < 100) {
                            names.add(text);
                        }
                    }
                    // Also look for first-line text in block containers
                    if (['div','section','article'].includes(tag)) {
                        const firstLine = (el.innerText || '').split('\\n')[0].trim();
                        if (firstLine.length > 3 && firstLine.length < 100) {
                            // Exclude short strings that look like times or prices
                            if (!/^\\d{1,2}:\\d{2}/.test(firstLine) && !/^₹/.test(firstLine)) {
                                names.add(firstLine);
                            }
                        }
                    }
                    el = el.parentElement;
                    depth++;
                }
            }

            return Array.from(names);
        }
        """
        res = await self.page.evaluate(script)
        return [str(r) for r in res] if isinstance(res, list) else []

    async def find_theatre(self, theatre_name: str) -> str | None:
        """Find best matching available theatre name (fuzzy, case-insensitive)."""
        theatres = await self.get_theatres()
        if not theatres:
            return None

        norm_target = theatre_name.lower().replace(":", "").replace(" ", "")
        for t in theatres:
            norm_t = t.lower().replace(":", "").replace(" ", "")
            if norm_target in norm_t or norm_t in norm_target:
                logger.debug("found theatre match: '%s' for '%s'", t, theatre_name)
                return t

        # No match — return first available
        logger.debug(
            "theatre '%s' not found, falling back to first: '%s'",
            theatre_name, theatres[0],
        )
        return theatres[0]

    async def select_theatre(self, theatre_name: str | None = None) -> None:
        """
        Scroll/focus on the selected theatre card if possible.
        Currently a placeholder — theatre is identified during showtime selection.
        """
        await self.wait_for_theatres()

    # ──────────────────────────────────────────────────────────────────
    # Show selection
    # ──────────────────────────────────────────────────────────────────

    async def get_available_shows(self, theatre_name: str | None = None) -> list[str]:
        """Retrieve available showtime strings on the page."""
        res = await self.page.evaluate("""
        () => {
            const links = Array.from(document.querySelectorAll(
                'a[href*="buytickets"], div[role="button"], button'
            ));
            const times = new Set();
            for (let l of links) {
                const text  = (l.innerText || '').trim();
                const label = l.getAttribute('aria-label') || '';
                const match = (text || label).match(/\\d{1,2}:\\d{2}\\s*(AM|PM)?/i);
                if (match) times.add(match[0]);
            }
            return Array.from(times);
        }
        """)
        return [str(r) for r in res] if isinstance(res, list) else []

    async def select_show(self, show_time: str, theatre_name: str | None = None) -> None:
        """
        Select a specific showtime for a theatre.

        Synchronization:
          1. Tag the matching showtime element via JS (avoids selector-at-point issues).
          2. Click it using native Playwright (fires real browser events).
          3. Handle age-rating popup deterministically (up to 8s wait).
          4. Verify navigation to seat/terms URL.
        """
        await self.wait_for_theatres()

        # Step 1: Tag the target showtime element
        find_result = await self.page.evaluate(
            """
            ({ targetTime }) => {
                const btns = Array.from(document.querySelectorAll(
                    'div[role="button"], button, a[role="button"], a[href*="buytickets"]'
                ));
                let fallbackBtn = null;

                for (let b of btns) {
                    if (b.getAttribute('aria-disabled') === 'true' || b.disabled) continue;

                    const text  = (b.innerText || '').trim().toUpperCase();
                    const label = (b.getAttribute('aria-label') || '').toUpperCase();

                    if (/\\b\\d{1,2}:\\d{2}\\b/.test(text) || /\\b\\d{1,2}:\\d{2}\\b/.test(label)) {
                        if (!fallbackBtn) fallbackBtn = b;

                        if (targetTime) {
                            const norm = targetTime.toUpperCase().trim();
                            if (text.includes(norm) || label.includes(norm)) {
                                b.setAttribute('data-forge-target', 'true');
                                return { found: true, method: 'EXACT', text: text || label };
                            }
                        }
                    }
                }

                if (fallbackBtn) {
                    fallbackBtn.setAttribute('data-forge-target', 'true');
                    return {
                        found: true,
                        method: 'FALLBACK',
                        text: fallbackBtn.innerText || fallbackBtn.getAttribute('aria-label'),
                    };
                }

                return { found: false };
            }
            """,
            {"targetTime": show_time},
        )

        logger.debug("select_show find_result: %s", find_result)

        clicked = False
        if find_result and isinstance(find_result, dict) and find_result.get("found"):
            # Step 2: Native Playwright click on tagged element
            try:
                target_loc = self.page.locator('[data-forge-target="true"]').first()
                if await target_loc.is_visible():
                    await target_loc.click()
                    logger.debug(
                        "showtime clicked (%s): %s",
                        find_result.get("method"),
                        find_result.get("text"),
                    )
                    clicked = True
            except Exception as e:
                logger.debug("native showtime click failed: %s", e)
            finally:
                # Always clean up the tag attribute
                try:
                    await self.page.evaluate(
                        "() => { document.querySelectorAll('[data-forge-target]')"
                        ".forEach(el => el.removeAttribute('data-forge-target')); }"
                    )
                except Exception:
                    pass

        # Fallback: ARIA-label-based JS click
        if not clicked:
            res = await self.page.evaluate(
                """
                ({ targetTime }) => {
                    const btns = Array.from(document.querySelectorAll(
                        'div[role="button"][aria-label*="Book"], '
                        'button[aria-label*="Book"], '
                        'a[aria-label*="Book"]'
                    ));
                    if (btns.length === 0) return null;

                    for (let b of btns) {
                        const label = b.getAttribute('aria-label') || '';
                        if (targetTime && label.toLowerCase().includes(targetTime.toLowerCase())) {
                            b.dispatchEvent(
                                new MouseEvent('click', { bubbles: true, cancelable: true, view: window })
                            );
                            return { action: 'CLICKED', label: label };
                        }
                    }
                    // Click first available showtime
                    btns[0].dispatchEvent(
                        new MouseEvent('click', { bubbles: true, cancelable: true, view: window })
                    );
                    return { action: 'CLICKED_FALLBACK', label: btns[0].getAttribute('aria-label') };
                }
                """,
                {"targetTime": show_time},
            )
            if res:
                logger.debug("showtime fallback JS click: %s", res)

        # Step 3: Dismiss age-rating popup if it appears (up to 8s)
        await self._dismiss_rating_popup(timeout_sec=8.0)

    async def _dismiss_rating_popup(self, timeout_sec: float = 8.0) -> None:
        """
        Wait up to timeout_sec for the age-rating popup to appear, then dismiss it.
        Uses deterministic visibility polling — no fixed sleeps.
        """
        rating_selector = (
            '[id="bottomSheet-model-close"] div[role="button"]:has-text("Continue"), '
            'div[role="button"]:has-text("Continue"), '
            'button:has-text("Continue")'
        )
        deadline = asyncio.get_event_loop().time() + timeout_sec
        while asyncio.get_event_loop().time() < deadline:
            try:
                btn = self.page.locator(rating_selector).first()
                if await btn.is_visible():
                    await btn.click()
                    logger.debug("dismissed age-rating popup (Continue)")
                    # Wait for popup to disappear
                    await self._wait_for_hidden(rating_selector, timeout_sec=3.0)
                    return
            except Exception:
                pass
            await asyncio.sleep(0.4)

    async def _wait_for_hidden(self, selector: str, timeout_sec: float = 3.0) -> None:
        """Poll until element is no longer visible."""
        deadline = asyncio.get_event_loop().time() + timeout_sec
        while asyncio.get_event_loop().time() < deadline:
            try:
                el = self.page.locator(selector).first()
                if not await el.is_visible():
                    return
            except Exception:
                return
            await asyncio.sleep(0.25)

    # ──────────────────────────────────────────────────────────────────
    # Verification
    # ──────────────────────────────────────────────────────────────────

    async def verify_show_selected(self) -> bool:
        """
        Verify show selection succeeded.

        Success conditions (checked with a 12s deadline):
          - URL contains "seat-layout", "terms", or "seat"
          - OR the terms/accept modal is visible
        """
        deadline = asyncio.get_event_loop().time() + 12.0
        while asyncio.get_event_loop().time() < deadline:
            url = self.page.url.lower()
            if any(frag in url for frag in ["seat-layout", "terms", "seat"]):
                logger.debug("verify_show_selected: URL match: %s", url)
                return True

            # Check for terms button visibility
            try:
                terms_btn = self.page.locator(self.ACCEPT_TERMS_BUTTON).first()
                if await terms_btn.is_visible():
                    logger.debug("verify_show_selected: terms button visible")
                    return True
            except Exception:
                pass

            await asyncio.sleep(0.4)

        logger.warning("verify_show_selected: timed out. URL: %s", self.page.url)
        return False

    # ──────────────────────────────────────────────────────────────────
    # Convenience
    # ──────────────────────────────────────────────────────────────────

    async def select_theatre_and_show(self, theatre: str, time: str) -> None:
        """Convenience: select theatre then show."""
        await self.select_theatre(theatre)
        await self.select_show(time, theatre)

    async def accept_terms(self) -> None:
        """Accept terms and conditions if the popup appears."""
        try:
            terms_locator = self.page.locator(self.ACCEPT_TERMS_BUTTON).first()
            if await terms_locator.is_visible():
                await ClickAction(locator=terms_locator).execute(self.page)
                # Wait for terms modal to dismiss
                await self._wait_for_hidden(self.ACCEPT_TERMS_BUTTON, timeout_sec=3.0)
                logger.debug("terms accepted")
        except Exception:
            pass
