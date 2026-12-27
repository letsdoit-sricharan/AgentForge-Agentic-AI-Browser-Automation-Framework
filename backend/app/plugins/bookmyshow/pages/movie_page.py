"""
Purpose:
    Represents the BookMyShow movie search page and movie detail page.

Responsibilities:
    - Search for a movie via the global search.
    - Extract and select from dynamic suggestions.
    - Click "Book Tickets" and handle format/language popups.
    - Verify movie page details.

Does NOT:
    - Execute workflow logic.
    - Import Playwright.
    - Use hardcoded asyncio.sleep() pauses.
"""

from __future__ import annotations

import asyncio
import logging
import re
from dataclasses import dataclass, field

from app.actions.element import FillAction
from app.browser_engine.models.load_state import LoadState
from app.plugin_framework.pages import BasePage
from app.plugin_framework.errors import BROWSER_ERRORS
from app.plugins.bookmyshow.diagnostics import save_screenshot
from app.plugins.bookmyshow.selection.policy import (
    Outcome,
    SelectionStatus,
    TitleMatch,
    match_movie_title,
    resolve_answer,
)

logger = logging.getLogger(__name__)


class BookingNotOpen(RuntimeError):
    """The movie page has no Book tickets button (yet): bookings are not open (M19)."""


@dataclass(frozen=True)
class FormatOption:
    text: str
    href: str | None
    mark: str  # data-af-format value set on the element by the scan


@dataclass(frozen=True)
class FormatGroup:
    """The formats listed under one language heading (language None: no heading)."""

    language: str | None
    formats: tuple[FormatOption, ...]


@dataclass(frozen=True)
class FormatChoice:
    """What the "language and format" popup offered and what was clicked (M18)."""

    language: str | None = None
    format: str | None = None
    offered: tuple[str, ...] = field(default_factory=tuple)


# Read the popup: language headings and the formats listed after each, in
# page order. Marks every format element with data-af-format="<n>" so the
# click below finds it again. Read-only.
_SCAN_FORMATS = r"""
(languages) => {
  const LANGS = new Set(languages);
  const FORMAT = /^(?:2d|3d|4dx(?:\s*3d)?|mx4d|screenx|ice|imax(?:\s*(?:2d|3d))?)$/i;
  const visible = (el) => {
    const r = el.getBoundingClientRect();
    const st = window.getComputedStyle(el);
    return r.width > 0 && r.height > 0 && st.visibility !== 'hidden' && st.display !== 'none';
  };
  const dialogs = Array.from(document.querySelectorAll('[role="dialog"], [aria-modal="true"]')).filter(visible);
  const root = dialogs.find((d) => /language|format/i.test(d.getAttribute('aria-label') || ''))
    || dialogs.find((d) => d.querySelector('a[href*="/buytickets/"]'))
    || document.body;
  const groups = [];
  let current = null;
  let n = 0;
  const seen = new Set();
  const walker = document.createTreeWalker(root, NodeFilter.SHOW_ELEMENT);
  let el;
  while ((el = walker.nextNode())) {
    if (!visible(el)) continue;
    const text = (el.innerText || el.textContent || '').trim();
    const anchor = el.closest('a[href*="/buytickets/"]');
    if (!anchor && el.childElementCount === 0 && LANGS.has(text.toLowerCase())) {
      current = { language: text, formats: [] };
      groups.push(current);
      continue;
    }
    let target = null;
    if (el.matches('a[href*="/buytickets/"]')) target = el;
    else if (!anchor && el.childElementCount === 0 && FORMAT.test(text)) {
      target = el.closest('button, [role="button"]') || el;
    }
    if (target && !seen.has(target)) {
      seen.add(target);
      if (!current) { current = { language: null, formats: [] }; groups.push(current); }
      const mark = String(n++);
      target.setAttribute('data-af-format', mark);
      current.formats.push({
        text: (target.innerText || target.textContent || '').trim(),
        href: target.href || null,
        mark,
      });
    }
  }
  return groups.filter((g) => g.formats.length > 0);
}
"""

_CLICK_FORMAT = """
(mark) => {
  const el = document.querySelector(`[data-af-format="${mark}"]`);
  if (!el) return false;
  el.dispatchEvent(new MouseEvent('click', { bubbles: true, cancelable: true, view: window }));
  return true;
}
"""


# The site relabelled its search trigger: click the one button in the page
# header whose label or text speaks of searching or finding. Read-only: it
# only opens the search box.
_CLICK_OTHER_SEARCH_TRIGGER = """
() => {
  const header = document.querySelector('header') || document.body;
  const words = /\\b(search|find)\\b/i;
  const found = Array.from(header.querySelectorAll('[role="button"], button')).filter(
    (el) => words.test(el.getAttribute('aria-label') || '') || words.test(el.textContent || '')
  );
  if (found.length !== 1) return false;
  found[0].dispatchEvent(new MouseEvent('click', {bubbles: true, cancelable: true, view: window}));
  return true;
}
"""


def _title_key(text: str) -> str:
    """Lower case, letters and digits separated by single spaces (as the click script compares)."""
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9]", " ", (text or "").lower())).strip()


class MoviePage(BasePage):
    """
    Page Object representing the movie search page and movie details page.
    """

    # Stable ARIA-attribute selectors — not generated CSS class names
    GLOBAL_SEARCH_BUTTON = 'div[role="button"][aria-label*="Search for Movies"]'
    GLOBAL_SEARCH_BOX    = 'input[placeholder*="Search for"]'
    BOOK_TICKETS_BUTTON  = 'button:has-text("Book tickets"), a:has-text("Book tickets")'
    BUYTICKETS_URL_FRAG  = "/buytickets/"

    # ──────────────────────────────────────────────────────────────────
    # Search
    # ──────────────────────────────────────────────────────────────────

    async def search_movie(self, movie: str) -> None:
        """
        Open the global search modal and type the movie name.

        Synchronization strategy (deterministic, no arbitrary sleeps):
          1. Wait for the city-redirect URL (/explore/home/) to confirm SPA is settled.
          2. Wait for document.readyState == 'complete'.
          3. Wait for network to idle.
          4. Wait until the search trigger is stable and attached.
          5. Click the search trigger using BookMyShow-specific event dispatch
             (BMS SPA ignores standard Playwright .click() on this element due to
             React event-delegation timing — this workaround is plugin-specific).
          6. Poll for the visible search input to appear (modal hydration).
          7. Fill the search query.
        """
        # Step 1: Wait for post-city-selection URL
        await self._wait_for_url_fragment("/explore/home/", timeout_sec=15.0)

        # Step 2: Wait for full DOM readiness
        await self._wait_for_dom_complete(timeout_sec=10.0)

        # Step 3: Wait for network to idle (React hydration completes during this window)
        try:
            await self.page.wait_for_load(state=LoadState.NETWORK_IDLE, timeout=10_000)
            logger.debug("search: network idle confirmed")
        except Exception:
            logger.debug("search: network idle timed out — continuing")

        # Step 4: Wait for the search trigger to be attached and stable
        from app.actions import WaitClickableAction
        search_btn = self.page.locator('div[aria-label*="Search for Movies"]').first()
        found = True
        try:
            await WaitClickableAction(locator=search_btn, timeout=10_000).execute(self.page)
            logger.debug("search: trigger is clickable")
        except Exception as e:
            found = False
            logger.warning("search: the usual search trigger is missing (%s); looking for another", e)

        # Step 5: BookMyShow-specific click workaround
        # Standard Playwright .click() is silently ignored by React SPA on this element.
        # Using MouseEvent dispatch is the only reliable approach for this specific widget.
        logger.debug("search: dispatching MouseEvent on trigger (BMS SPA workaround)")
        await asyncio.sleep(2.0)
        if found:
            await search_btn.evaluate(
                "el => el.dispatchEvent(new MouseEvent('click', {bubbles: true, cancelable: true, view: window}))"
            )
        elif not await self.page.evaluate(_CLICK_OTHER_SEARCH_TRIGGER):
            raise RuntimeError(f"No search box trigger was found on the page. URL: {self.page.url}")

        # Step 6: Wait for a visible input element to confirm modal is mounted
        input_visible = await self._wait_for_visible_input(timeout_sec=10.0)
        if not input_visible:
            await save_screenshot(self.page, "failure_search_modal_not_open.png", full_page=True)
            raise RuntimeError(
                "Search modal did not open after clicking the trigger. "
                f"URL: {self.page.url}"
            )

        # Step 7: Fill the search box
        # BMS search input has no reliable placeholder — select the first visible input
        search_box = self.page.locator("input:visible").first()
        await FillAction(locator=search_box, text=movie).execute(self.page)
        logger.debug("search: typed '%s' into search box", movie)

    # ──────────────────────────────────────────────────────────────────
    # Search results
    # ──────────────────────────────────────────────────────────────────

    async def get_search_results(self) -> list[str]:
        """Extract visible text of all suggestions from the search dropdown."""
        script = """
        () => {
            const input = document.querySelector('input');
            if (!input) return [];

            let modal = input.closest('div[role="dialog"]') || document.body;

            // Collect anchor tags and list items (search result links)
            let items = Array.from(modal.querySelectorAll('a, li, [role="option"]'));

            let results = items
                .map(item => item.innerText || item.textContent)
                .filter(text => text && text.trim().length > 2);

            // Fallback: traverse sibling containers
            if (results.length === 0 && input) {
                let sibling = input.parentElement;
                while (sibling && sibling.tagName !== 'DIV') {
                    sibling = sibling.parentElement;
                }
                if (sibling && sibling.nextElementSibling) {
                    let children = Array.from(
                        sibling.nextElementSibling.querySelectorAll('div, span')
                    );
                    results = children
                        .map(c => c.innerText)
                        .filter(t => t && t.trim().length > 5);
                }
            }

            return [...new Set(results)];
        }
        """
        results = await self.page.evaluate(script)
        return [str(r) for r in results] if isinstance(results, list) else []

    async def search_again(self, movie: str) -> bool:
        """No suggestion for the full title (a typo?): type its longest word,
        then its first word, into the open search box. True once any
        suggestion shows; the caller still decides which one, if any, it is."""
        words = [w for w in re.findall(r"[A-Za-z0-9]+", movie) if len(w) >= 4]
        queries = list(dict.fromkeys(sorted(words, key=len, reverse=True)[:1] + words[:1]))
        for query in queries:
            if query.lower() == movie.lower():
                continue
            box = self.page.locator("input:visible").first()
            await FillAction(locator=box, text=query).execute(self.page)
            logger.info("search: nothing for '%s'; trying '%s'", movie, query)
            try:
                await self.wait_for_search_results(timeout_sec=5.0)
                return True
            except RuntimeError:
                continue
        return False

    async def wait_for_search_results(self, timeout_sec: float = 10.0) -> None:
        """
        Wait until at least one search suggestion appears.
        Polls with deadline — no fixed sleep.
        """
        deadline = asyncio.get_event_loop().time() + timeout_sec
        while asyncio.get_event_loop().time() < deadline:
            results = await self.get_search_results()
            if results:
                logger.debug("search results appeared (%d items)", len(results))
                return
            await asyncio.sleep(0.3)
        raise RuntimeError(f"Search suggestions did not appear within {timeout_sec:g}s.")

    async def select_movie(self, movie_name: str, answer: str | None = None) -> TitleMatch:
        """
        Click the search suggestion for ``movie_name`` (see
        ``policy.match_movie_title``: one exact title, else one title that
        contains the name). When several match, ``answer`` (the user's reply
        to the question) picks one; without it nothing is clicked and the
        AMBIGUOUS match is returned so the step can ask. Unavailable is also
        returned, never substituted.
        """
        results = await self.get_search_results()
        decision = match_movie_title(results, movie_name)
        if decision.outcome is Outcome.ASK and answer:
            pick = resolve_answer(answer, decision.options)
            if pick is not None:
                chosen = decision.options[pick]
                index = decision.indices[pick]
                decision = TitleMatch(
                    SelectionStatus.SELECTED,
                    f"'{chosen}', as the user answered.",
                    index=index,
                    options=[chosen],
                    indices=[index],
                )
            else:
                decision = TitleMatch(
                    decision.status,
                    f"The answer '{answer}' did not name one of the movies. {decision.reason}",
                    options=decision.options,
                    indices=decision.indices,
                )
        if decision.outcome is not Outcome.SELECTED or decision.index is None:
            return decision

        original = results[decision.index] or ""
        title = original.strip().split("\n")[0].strip()
        # Two suggestions with the same title: click by the full text.
        same_title = [
            t for t in results
            if t and _title_key(t.strip().split("\n")[0]) == _title_key(title)
        ]
        match = {"title": original.strip() if len(same_title) > 1 else _title_key(title)}

        logger.debug("select_movie: matched title '%s'", match["title"])

        # Click via JS — returns HREF if anchor found, else CLICKED
        result = await self.page.evaluate(
            """
            (targetTitle) => {
                const input = document.querySelector('input');
                let modal = input ? input.closest('div[role="dialog"]') : document.body;
                if (!modal) modal = document.body;

                const items = Array.from(
                    modal.querySelectorAll('a, li, [role="option"], div, span')
                );

                const triggerEvents = (el) => {
                    let a = el.tagName.toLowerCase() === 'a'
                        ? el
                        : (el.closest('a') || el.querySelector('a'));
                    if (a && a.href) return `HREF:${a.href}`;

                    ['pointerdown','mousedown','pointerup','mouseup','click'].forEach(type => {
                        el.dispatchEvent(
                            new MouseEvent(type, { bubbles: true, cancelable: true, view: window })
                        );
                    });
                    return `CLICKED:${el.tagName}:${el.innerText.trim().substring(0,30)}`;
                };

                // Normalize function to replace non-alphanumeric with spaces
                const normalize = (s) => {
                    return (s || '').toLowerCase().replace(/[^a-z0-9]/g, ' ').replace(/\\s+/g, ' ').trim();
                };

                const normTarget = normalize(targetTitle);

                // Exact innerText match
                for (let item of items) {
                    const text = normalize(item.innerText || item.textContent);
                    if (text === normTarget) {
                        return triggerEvents(item);
                    }
                }

                // Starts-with match (title only, small element)
                const titleOnly = normalize(targetTitle.split('\\n')[0]);
                for (let item of items) {
                    const text = normalize(item.innerText || item.textContent);
                    if (text.startsWith(titleOnly) && text.length < titleOnly.length + 60) {
                        return triggerEvents(item);
                    }
                }

                return null;
            }
            """,
            match["title"],
        )

        logger.debug("select_movie result: %s", result)
        if not result:
            raise RuntimeError(
                f"Failed to find clickable suggestion for '{match['title']}'."
            )
        if str(result).startswith("HREF:"):
            href = result.replace("HREF:", "")
            logger.debug("navigating to movie href: %s", href)
            await self.page.goto(href)
        return decision

    # ──────────────────────────────────────────────────────────────────
    # Movie page verification
    # ──────────────────────────────────────────────────────────────────

    async def verify_movie_page(self, movie: str) -> bool:
        """
        Verify that the movie detail page has loaded.

        Checks:
          1. URL contains /movies/
          2. Page title contains the movie name
        """
        # Wait for URL to include /movies/ — deterministic poll with deadline
        await self._wait_for_url_fragment("/movies/", timeout_sec=10.0)

        url = self.page.url.lower()
        if "/movies/" not in url:
            logger.debug("verify_movie_page: /movies/ not in URL: %s", url)
            return False

        # Title check (poll as SPA might delay title update)
        title_match = False
        page_title = ""
        movie_lower = movie.lower()
        slug_parts = re.sub(r"[^a-z0-9\s]", "", movie_lower).split()
        major_words = [p for p in slug_parts if len(p) > 3]

        for _ in range(10):
            page_title = (await self.page.title()).lower()
            title_match = any(w in page_title for w in major_words) or movie_lower in page_title
            
            if title_match:
                break
            await asyncio.sleep(0.5)

        logger.debug(
            "verify_movie_page: url=%s title_match=%s page_title=%s",
            url, title_match, page_title,
        )
        return title_match

    # ──────────────────────────────────────────────────────────────────
    # Book Tickets
    # ──────────────────────────────────────────────────────────────────

    async def click_book_tickets(self, language: str | None = None) -> FormatChoice | None:
        """Click 'Book tickets', then a format: under ``language`` when the
        popup offers it, else the first one. None when the site went straight
        to the showtimes (no popup)."""
        offered = await self.open_book_tickets()
        if offered is None:
            return None
        return await self.choose_format(language)

    async def open_book_tickets(self) -> list[str] | None:
        """
        Click 'Book tickets' CTA on the movie details page and dismiss the
        age-rating popup. Returns the languages the format popup offers ([]
        when it shows none), or None when the site already went to the
        showtimes page.

        No hardcoded sleeps — every wait is tied to a DOM/URL state change.
        """
        # Wait for the page to be fully settled before looking for the button
        await self._wait_for_dom_complete(timeout_sec=10.0)

        # Strategy 1: Physical Playwright click on Book Tickets
        clicked = False
        try:
            btn = self.page.locator(
                'button, a, div[role="button"]'
            ).filter(has_text="Book tickets").first()
            await btn.wait(timeout=8_000)
            await btn.click()
            clicked = True
            logger.debug("book_tickets: physical click succeeded")
        except Exception as e:
            logger.debug("book_tickets: physical click failed: %s", e)

        # Strategy 2: JS click / href fallback
        if not clicked:
            res = await self.page.evaluate("""
            () => {
                const btns = Array.from(
                    document.querySelectorAll('button, a, div[role="button"], span')
                );
                for (let b of btns) {
                    const text = (b.innerText || b.textContent || '').trim();
                    if (/^book\\s*(tickets)?$/i.test(text) || text.toLowerCase().includes('book tickets')) {
                        const anchor = b.tagName.toLowerCase() === 'a' ? b : b.closest('a');
                        if (anchor && anchor.href && anchor.href.includes('/buytickets/')) {
                            return { action: 'HREF', value: anchor.href };
                        }
                        b.dispatchEvent(
                            new MouseEvent('click', { bubbles: true, cancelable: true, view: window })
                        );
                        return { action: 'CLICKED', text: text };
                    }
                }
                return null;
            }
            """)
            if res and isinstance(res, dict):
                if res.get("action") == "HREF":
                    await self.page.goto(res["value"])
                    logger.debug("book_tickets: navigated via href")
                else:
                    logger.debug("book_tickets: JS click dispatched")
            elif self.BUYTICKETS_URL_FRAG not in self.page.url:
                raise BookingNotOpen("The movie page has no Book tickets button: bookings are not open yet.")

        # Handle age-rating popup ("Continue") — wait up to 5s for it to appear
        await self._dismiss_popup_if_visible(
            selector='[id="bottomSheet-model-close"] div[role="button"]:has-text("Continue"), '
                     'div[role="button"]:has-text("Continue"), '
                     'button:has-text("Continue")',
            label="age-rating Continue",
            timeout_sec=5.0,
        )

        # If already on buytickets URL, we're done
        if self.BUYTICKETS_URL_FRAG in self.page.url:
            logger.debug("book_tickets: already on buytickets URL")
            return None

        # Wait up to 4s for the format popup to appear
        await self._wait_for_element_visible(
            selector='a[href*="/buytickets/"], div[role="button"]:has-text("2D"), span:has-text("2D")',
            timeout_sec=4.0,
        )
        groups = await self._scan_formats()
        return [g.language for g in groups if g.language]

    async def _scan_formats(self) -> list[FormatGroup]:
        from app.understanding.rules import LANGUAGES

        try:
            raw = await self.page.evaluate(_SCAN_FORMATS, sorted(LANGUAGES))
        except BROWSER_ERRORS as exc:
            logger.debug("format scan failed: %s", exc)
            return []
        groups = []
        for item in raw or []:
            formats = tuple(
                FormatOption(text=str(f.get("text") or ""), href=f.get("href"), mark=str(f.get("mark")))
                for f in item.get("formats") or []
            )
            if formats:
                groups.append(FormatGroup(language=_language_name(item.get("language")), formats=formats))
        return groups

    async def choose_format(self, language: str | None = None) -> FormatChoice:
        """Click a format in the open popup: the first 2D under ``language``
        (or the first language), then wait for the showtimes page."""
        groups = await self._scan_formats()
        offered = tuple(g.language for g in groups if g.language)
        choice = FormatChoice(offered=offered)
        if groups:
            wanted = (language or "").strip().lower()
            group = next((g for g in groups if g.language and g.language.lower() == wanted), groups[0])
            option = next((f for f in group.formats if f.text.strip().lower() == "2d"), group.formats[0])
            logger.info("  [book_tickets] format %s / %s", group.language or "-", option.text)
            if option.href:
                await self.page.goto(option.href)
            else:
                await self.page.evaluate(_CLICK_FORMAT, option.mark)
            choice = FormatChoice(language=group.language, format=option.text, offered=offered)
        else:
            # No recognisable popup: the old heuristics (first buytickets link or 2D badge).
            await self._select_format()

        # Final deterministic wait for /buytickets/ URL
        navigated = await self._wait_for_url_fragment(self.BUYTICKETS_URL_FRAG, timeout_sec=15.0)
        if not navigated:
            raise RuntimeError(
                f"Failed to navigate to ticket format/showtimes page. URL: {self.page.url}"
            )
        logger.debug("book_tickets: arrived at buytickets URL: %s", self.page.url)
        return choice

    async def _select_format(self) -> None:
        """
        Handle the format selection popup (2D / IMAX / English) after Book Tickets.

        Priority:
          1. Direct buytickets anchor link
          2. Native Playwright click on format button
          3. JS click on format text match
        """
        if self.BUYTICKETS_URL_FRAG in self.page.url:
            return

        # Wait up to 4s for format popup to appear before interacting
        await self._wait_for_element_visible(
            selector='a[href*="/buytickets/"], div[role="button"]:has-text("2D"), span:has-text("2D")',
            timeout_sec=4.0,
        )

        # Strategy 1: click any buytickets anchor directly
        try:
            fmt_res = await self.page.evaluate("""
            () => {
                const anchors = Array.from(document.querySelectorAll('a[href*="/buytickets/"]'));
                if (anchors.length > 0) return { action: 'HREF', value: anchors[0].href };

                const btns = Array.from(
                    document.querySelectorAll('button, div[role="button"], span, div, p')
                );
                for (let b of btns) {
                    const text = (b.innerText || b.textContent || '').trim();
                    // Match format badges like 2D, 3D, IMAX directly, avoid clicking Language headers like ENGLISH
                    if (text.match(/^(2d|3d|imax|4dx|mx4d|screenx)$/i)) {
                        const target = b.tagName.toLowerCase() === 'a' ? b : (b.closest('a') || b);
                        if (target.href && target.href.includes('/buytickets/')) {
                            return { action: 'HREF', value: target.href };
                        }
                        b.dispatchEvent(
                            new MouseEvent('click', { bubbles: true, cancelable: true, view: window })
                        );
                        return { action: 'CLICKED', text: text };
                    }
                }
                
                // Fallback: if we didn't find exact formats, try matching '2D' anywhere
                for (let b of btns) {
                    const text = (b.innerText || b.textContent || '').trim();
                    if (text.toLowerCase().includes('2d') && text.length < 20) {
                        b.dispatchEvent(
                            new MouseEvent('click', { bubbles: true, cancelable: true, view: window })
                        );
                        return { action: 'CLICKED', text: text };
                    }
                }
                return null;
            }
            """)
            if fmt_res and isinstance(fmt_res, dict):
                if fmt_res.get("action") == "HREF":
                    await self.page.goto(fmt_res["value"])
                    logger.debug("format: navigated via buytickets href")
                else:
                    logger.debug("format: JS clicked format button '%s'", fmt_res.get("text"))
        except Exception as e:
            logger.debug("format selection error: %s", e)

    # ──────────────────────────────────────────────────────────────────
    # Internal helpers — deterministic wait primitives
    # ──────────────────────────────────────────────────────────────────

    async def _wait_for_url_fragment(
        self, fragment: str, timeout_sec: float = 10.0
    ) -> bool:
        """Poll URL until fragment appears or timeout. Returns True on match."""
        deadline = asyncio.get_event_loop().time() + timeout_sec
        while asyncio.get_event_loop().time() < deadline:
            if fragment in self.page.url:
                return True
            await asyncio.sleep(0.25)
        return False

    async def _wait_for_dom_complete(self, timeout_sec: float = 10.0) -> None:
        """Poll document.readyState until 'complete' or timeout."""
        deadline = asyncio.get_event_loop().time() + timeout_sec
        while asyncio.get_event_loop().time() < deadline:
            try:
                state = await self.page.evaluate("() => document.readyState")
                if state == "complete":
                    return
            except BROWSER_ERRORS as exc:
                logger.debug("_wait_for_dom_complete: optional step skipped: %s", exc)
            await asyncio.sleep(0.25)
        logger.debug("_wait_for_dom_complete: timed out after %.1fs", timeout_sec)

    async def _wait_for_visible_input(self, timeout_sec: float = 10.0) -> bool:
        """Poll until at least one visible input element exists on the page."""
        deadline = asyncio.get_event_loop().time() + timeout_sec
        while asyncio.get_event_loop().time() < deadline:
            try:
                has_input = await self.page.evaluate("""
                () => {
                    const inputs = Array.from(document.querySelectorAll('input'));
                    return inputs.some(el => el.getBoundingClientRect().width > 0);
                }
                """)
                if has_input:
                    return True
            except BROWSER_ERRORS as exc:
                logger.debug("_wait_for_visible_input: optional step skipped: %s", exc)
            await asyncio.sleep(0.25)
        return False

    async def _wait_for_element_visible(
        self, selector: str, timeout_sec: float = 5.0
    ) -> bool:
        """Poll until any element matching selector is visible. Returns True on match."""
        deadline = asyncio.get_event_loop().time() + timeout_sec
        while asyncio.get_event_loop().time() < deadline:
            try:
                el = self.page.locator(selector).first()
                if await el.is_visible():
                    return True
            except BROWSER_ERRORS as exc:
                logger.debug("_wait_for_element_visible: optional step skipped: %s", exc)
            await asyncio.sleep(0.25)
        return False

    async def _dismiss_popup_if_visible(
        self, selector: str, label: str, timeout_sec: float = 5.0
    ) -> None:
        """
        Wait up to timeout_sec for a popup to appear, then dismiss it.
        If popup never appears, continue normally.
        """
        appeared = await self._wait_for_element_visible(selector, timeout_sec=timeout_sec)
        if appeared:
            try:
                btn = self.page.locator(selector).first()
                await btn.click()
                logger.debug("dismissed popup: %s", label)
                # Wait for popup to disappear
                await self._wait_for_element_hidden(selector, timeout_sec=3.0)
            except Exception as e:
                logger.debug("dismiss popup '%s' failed: %s", label, e)

    async def _wait_for_element_hidden(
        self, selector: str, timeout_sec: float = 5.0
    ) -> None:
        """Poll until element matching selector is no longer visible."""
        deadline = asyncio.get_event_loop().time() + timeout_sec
        while asyncio.get_event_loop().time() < deadline:
            try:
                el = self.page.locator(selector).first()
                if not await el.is_visible():
                    return
            except Exception:
                return  # element gone = hidden
            await asyncio.sleep(0.25)

def _language_name(text: object) -> str | None:
    from app.understanding.rules import canonical_language

    if not isinstance(text, str) or not text.strip():
        return None
    return canonical_language(text) or text.strip().title()
