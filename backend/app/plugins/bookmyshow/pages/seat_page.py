from __future__ import annotations

import asyncio
import logging

from app.plugin_framework.pages import BasePage
from app.plugin_framework.errors import BROWSER_ERRORS

logger = logging.getLogger(__name__)


class SeatPage(BasePage):
    """
    Page Object representing the seat selection page.
    """

    async def wait_for_canvas(self, timeout_sec: float, ticket_count: int) -> bool:
        """
        Wait for Konva canvas map to fully load.
        """
        logger.debug(f"wait_for_canvas: waiting up to {timeout_sec}s...")
        
        # Handle the ticket quantity popup first
        try:
            qty_btn = self.page.locator(f"li[id='qty_{ticket_count}']")
            if await qty_btn.is_visible():
                await qty_btn.click(force=True)
                
            select_btn = self.page.locator("#btmcntbook")
            if await select_btn.is_visible():
                await select_btn.click(force=True)
                
            # Or the other modal id:
            select_btn2 = self.page.locator("#btnPopupAccept")
            if await select_btn2.is_visible():
                await select_btn2.click(force=True)
        except BROWSER_ERRORS as exc:
            logger.debug("wait_for_canvas: optional step skipped: %s", exc)

        # Poll Konva
        for _i in range(int(timeout_sec * 2)):
            try:
                js = """
                () => {
                    return window.Konva && window.Konva.stages && window.Konva.stages.length > 0 && window.Konva.stages[0].getLayers().length > 0;
                }
                """
                ready = await self.page.js_bridge.evaluate(js)
                if ready:
                    return True
            except BROWSER_ERRORS as exc:
                logger.debug("wait_for_canvas: optional step skipped: %s", exc)
            await asyncio.sleep(0.5)
            
        return False

    async def capture_debug_information(self) -> dict:
        return {"url": self.page.url}

    async def discover_available_seats(self) -> list:
        """
        Discover available seats with explicit seat identifiers (never anonymous coordinates).
        """
        js = """
        () => {
            if (!window.Konva || !window.Konva.stages || window.Konva.stages.length === 0) return [];
            let stage = window.Konva.stages[0];
            let seats = [];
            stage.find('Rect').forEach((node, idx) => {
                const number = node.getAttr('seatNumber') || node.getAttr('number') || null;
                const row = node.getAttr('row') || node.getAttr('rowName') || null;
                const nodeId = node.id && node.id();
                const identity = number || nodeId || null;
                if (!identity) return;
                const disabled = node.getAttr('disabled') === true || node.getAttr('sold') === true || node.getAttr('available') === false;
                if (disabled) return;
                const fill = (node.getAttr('fill') || '').toUpperCase();
                const nodeName = node.getAttr('name');
                const explicitAvailable = node.getAttr('available') === true || nodeName === 'Available' || fill === '#FFFFFF';
                if (!explicitAvailable) return;
                seats.push({
                    id: String(identity),
                    row: row || null,
                    number: number ? String(number) : null,
                    category: node.getAttr('category') || node.getAttr('className') || null,
                    label: [row, number].filter(Boolean).join('') || String(identity),
                    index: idx,
                });
            });
            return seats;
        }
        """
        return await self.page.js_bridge.evaluate(js) or []

    async def discover_sections(self) -> list:
        return []

    async def select_seats(self, count: int, preference: str | None = None) -> bool:
        """
        Select identified seats matching preference (without blind coordinate clicking).
        Refuses to substitute when preferred seats are unavailable.
        """
        if count < 1:
            return False
        pref_norm = (preference or "").strip().lower()
        if pref_norm in {"any", "unspecified"}:
            pref_norm = ""
        js = """
        ({ count, preference }) => {
            if (!window.Konva || !window.Konva.stages || window.Konva.stages.length === 0) return false;
            let stage = window.Konva.stages[0];
            const candidates = [];
            stage.find('Rect').forEach(node => {
                const number = node.getAttr('seatNumber') || node.getAttr('number') || null;
                const row = node.getAttr('row') || node.getAttr('rowName') || null;
                const nodeId = node.id && node.id();
                const identity = number || nodeId || null;
                if (!identity) return;
                const disabled = node.getAttr('disabled') === true || node.getAttr('sold') === true || node.getAttr('available') === false;
                if (disabled) return;
                const fill = (node.getAttr('fill') || '').toUpperCase();
                const nodeName = node.getAttr('name');
                const explicitAvailable = node.getAttr('available') === true || nodeName === 'Available' || fill === '#FFFFFF';
                if (!explicitAvailable) return;
                const category = String(node.getAttr('category') || node.getAttr('className') || '').toLowerCase();
                const label = ([row, number].filter(Boolean).join('') || String(identity)).toLowerCase();
                if (preference) {
                    const normPref = preference === 'center' || preference === 'centre' ? 'middle' : preference;
                    const haystack = `${category} ${String(row || '').toLowerCase()} ${label}`;
                    if (!haystack.includes(normPref)) return;
                }
                candidates.push(node);
            });
            if (candidates.length < count) return false;
            const chosen = candidates.slice(0, count);
            chosen.forEach(node => {
                node.fire('click', { type: 'click', target: node, evt: {} }, true);
                node.fire('tap', { type: 'tap', target: node, evt: {} }, true);
            });
            return true;
        }
        """
        success = await self.page.js_bridge.evaluate(js, {"count": count, "preference": pref_norm})
        if success:
            logger.debug(f"select_seats: fired Konva events on {count} identified shapes")
            await asyncio.sleep(1)
            return True
        return False

    async def verify_selection(self, expected_count: int = 1) -> bool:
        """
        Independently verify that the expected number of identified seats are selected.
        """
        js = """
        () => {
            if (!window.Konva || !window.Konva.stages || window.Konva.stages.length === 0) return 0;
            let stage = window.Konva.stages[0];
            let selected = 0;
            stage.find('Rect').forEach(node => {
                if (node.getAttr('selected') === true || node.getAttr('name') === 'Selected') {
                    selected++;
                }
            });
            return selected;
        }
        """
        try:
            selected_count = await self.page.js_bridge.evaluate(js)
            return isinstance(selected_count, (int, float)) and int(selected_count) >= expected_count
        except Exception:
            return False

    async def verify_proceed_button(self) -> bool:
        js = """
        () => {
            const candidates = Array.from(document.querySelectorAll('a, button, div[role="button"]'));
            for (let el of candidates) {
                const text = (el.innerText || el.textContent || '').trim();
                if (/pay\\s*₹?\\s*\\d+/i.test(text) || /^proceed$/i.test(text) || text.toLowerCase().includes('pay ₹')) {
                    if (el.getBoundingClientRect().width > 0 && !el.disabled) {
                        return true;
                    }
                }
            }
            return false;
        }
        """
        return await self.page.js_bridge.evaluate(js)

    async def click_proceed_button(self) -> bool:
        for _attempt in range(5):
            if "seat-layout" not in self.page.url:
                return True
                
            js = """
            () => {
                const candidates = Array.from(document.querySelectorAll('a, button, div[role="button"]'));
                for (let el of candidates) {
                    const text = (el.innerText || el.textContent || '').trim();
                    if (/pay\\s*₹?\\s*\\d+/i.test(text) || /^proceed$/i.test(text) || text.toLowerCase().includes('pay ₹')) {
                        if (el.getBoundingClientRect().width > 0 && !el.disabled) {
                            el.click();
                            return true;
                        }
                    }
                }
                return false;
            }
            """
            clicked = await self.page.js_bridge.evaluate(js)
            if clicked:
                for _ in range(10):
                    await asyncio.sleep(0.5)
                    if "seat-layout" not in self.page.url:
                        return True
                await self._dismiss_entry_modals_quick()
            await asyncio.sleep(1)
        return False

    async def _dismiss_entry_modals_quick(self) -> None:
        js = """
        () => {
            const els = Array.from(document.querySelectorAll('div, button, a, span'));
            for (let el of els) {
                const text = (el.innerText || '').trim().toUpperCase();
                if (text === 'ACCEPT') {
                    el.click();
                    return true;
                }
            }
            return false;
        }
        """
        try:
            clicked = await self.page.js_bridge.evaluate(js)
            if clicked:
                logger.debug("_dismiss_entry_modals_quick: clicked Accept via JS")
        except BROWSER_ERRORS as exc:
            logger.debug("_dismiss_entry_modals_quick: optional step skipped: %s", exc)