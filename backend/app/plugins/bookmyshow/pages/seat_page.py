from __future__ import annotations

import asyncio
import logging
from typing import ClassVar

from app.plugin_framework.pages import BasePage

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
        except Exception:
            pass

        # Poll Konva
        for i in range(int(timeout_sec * 2)):
            try:
                js = """
                () => {
                    return window.Konva && window.Konva.stages && window.Konva.stages.length > 0 && window.Konva.stages[0].getLayers().length > 0;
                }
                """
                ready = await self.page.js_bridge.evaluate(js)
                if ready:
                    return True
            except Exception:
                pass
            await asyncio.sleep(0.5)
            
        return False

    async def capture_debug_information(self) -> dict:
        return {"url": self.page.url}

    async def discover_available_seats(self) -> list:
        js = """
        () => {
            if (!window.Konva || !window.Konva.stages || window.Konva.stages.length === 0) return [];
            let stage = window.Konva.stages[0];
            let seats = [];
            stage.find('Rect').forEach(node => {
                let fill = (node.getAttr('fill') || '').toUpperCase();
                if (fill === '#FFFFFF') {
                    let pos = node.getAbsolutePosition();
                    seats.push({x: pos.x + node.width()/2, y: pos.y + node.height()/2});
                }
            });
            return seats;
        }
        """
        return await self.page.js_bridge.evaluate(js) or []

    async def discover_sections(self) -> list:
        return []

    async def select_seats(self, count: int, preference: str | None = None) -> bool:
        js = f"""
        () => {{
            if (!window.Konva || !window.Konva.stages || window.Konva.stages.length === 0) return false;
            let stage = window.Konva.stages[0];
            let clicked = 0;
            stage.find('Rect').forEach(node => {{
                if (clicked >= {count}) return;
                let fill = (node.getAttr('fill') || '').toUpperCase();
                if (fill === '#FFFFFF') {{
                    // Fire Konva events directly
                    node.fire('click', {{ type: 'click', target: node, evt: {{}} }}, true);
                    node.fire('tap', {{ type: 'tap', target: node, evt: {{}} }}, true);
                    clicked++;
                }}
            }});
            return clicked === {count};
        }}
        """
        success = await self.page.js_bridge.evaluate(js)
        if success:
            logger.debug(f"select_seats: fired Konva events on {count} shapes")
            await asyncio.sleep(1)
            return True
        return False

    async def verify_selection(self) -> bool:
        return True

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
        for attempt in range(5):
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
        except Exception:
            pass