"""
Wait clickable action.

Provides a reusable action for waiting until an element
is completely actionable (exists, visible, stable, no overlapping pointer interception).
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass

from app.actions.base_action import BaseAction
from app.actions.exceptions import ActionExecutionError
from app.browser_engine.interfaces.locator import Locator
from app.browser_engine.interfaces.page import Page


@dataclass
class WaitClickableAction(BaseAction):
    """
    Wait until an element is fully actionable and clickable.
    
    Verifies:
    1. Element exists, is attached, and is visible.
    2. Element bounding box remains stable over a short sampling window.
    3. The exact center point of the element is not intercepted by an overlay.
    """

    locator: Locator
    timeout: int = 10000

    async def execute(
        self,
        page: Page,
    ) -> Locator:
        """
        Locate the element and wait until it is truly actionable.
        """
        # Step 1: Wait for existence, attachment, and visibility natively
        try:
            await self.locator.wait(self.timeout)
        except Exception as exc:
            raise ActionExecutionError(
                f"Timed out waiting for element to become visible: {exc}"
            ) from exc

        start_time = time.time()
        timeout_sec = self.timeout / 1000.0

        while time.time() - start_time < timeout_sec:
            # Step 2: Stabilize layout
            box1 = await self.locator.bounding_box()
            await asyncio.sleep(0.3)
            box2 = await self.locator.bounding_box()

            if not box1 or not box2:
                # Element lost visibility during stabilization
                await asyncio.sleep(0.5)
                continue

            if box1 == box2:
                # Step 3: Check pointer interception
                try:
                    is_intercepted = await self.locator.evaluate('''el => {
                        const rect = el.getBoundingClientRect();
                        const centerX = rect.x + rect.width / 2;
                        const centerY = rect.y + rect.height / 2;
                        const topEl = document.elementFromPoint(centerX, centerY);
                        if (!topEl) return false;
                        
                        // Check if the top element is the target element or one of its descendants
                        return !(el === topEl || el.contains(topEl));
                    }''')
                except Exception:
                    # Stale element reference or navigation occurred, retry
                    await asyncio.sleep(0.5)
                    continue

                if not is_intercepted:
                    return self.locator

            # Layout shifted or pointer is intercepted, wait and retry
            await asyncio.sleep(0.5)

        raise ActionExecutionError(
            "Timed out waiting for element to become clickable (pointer intercepted or layout unstable)."
        )
