"""
Purpose:
    Plugin-local diagnostics capture for the BookMyShow automation.

Responsibilities:
    - Capture failure state: URL, title, DOM snapshot, screenshot.
    - Provide structured console error listing.
    - Keep all diagnostics inside the BookMyShow plugin.

Does NOT:
    - Create a generic framework utility.
    - Import Playwright directly.
    - Modify the browser engine.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from app.browser_engine.models.screenshot_options import ScreenshotOptions
from app.core.artifacts import artifact_path
from app.plugin_framework.errors import BROWSER_ERRORS

logger = logging.getLogger(__name__)


async def save_screenshot(page: Any, name: str, *, full_page: bool = False) -> Path | None:
    """Best-effort screenshot into the artifacts folder.

    A failed screenshot must never fail a step: browser and disk errors are
    logged and None is returned. Programming errors still propagate.
    """
    if page is None:  # no browser attached (e.g. a unit test)
        return None
    try:
        path = artifact_path(name)
        await page.screenshot(ScreenshotOptions(path=path, full_page=full_page))
        return path
    except (*BROWSER_ERRORS, OSError) as exc:
        logger.warning("screenshot %s failed: %s", name, exc)
        return None


async def capture_failure_state(
    page: Any,
    step_name: str,
    screenshot_dir: Path | None = None,
) -> dict[str, Any]:
    """
    Capture a comprehensive failure snapshot for a failed automation step.

    Returns a dict with: url, title, console_errors, dom_snippet, screenshot_path.
    Never raises — all errors are silently logged.
    """
    state: dict[str, Any] = {
        "step": step_name,
        "url": "",
        "title": "",
        "console_errors": [],
        "dom_snippet": "",
        "screenshot_path": "",
        "konva_state": {},
    }

    # 1. URL
    try:
        state["url"] = page.url
    except Exception as e:
        logger.debug("diagnostics: url capture failed: %s", e)

    # 2. Title
    try:
        state["title"] = await page.title()
    except Exception as e:
        logger.debug("diagnostics: title capture failed: %s", e)

    # 3. DOM snippet (body text, first 2000 chars)
    try:
        snippet = await page.evaluate(
            "() => document.body ? document.body.innerText.substring(0, 2000) : 'no body'"
        )
        state["dom_snippet"] = str(snippet)
    except Exception as e:
        logger.debug("diagnostics: dom snippet failed: %s", e)

    # 4. Console errors via JS
    try:
        errors = await page.evaluate("""
        () => {
            const errors = window.__agentforge_errors__ || [];
            return errors.slice(-20);
        }
        """)
        state["console_errors"] = errors if isinstance(errors, list) else []
    except Exception as e:
        logger.debug("diagnostics: console errors failed: %s", e)

    # 5. Konva state
    try:
        konva_info = await page.evaluate("""
        () => {
            if (!window.Konva) return { hasKonva: false };
            const stages = window.Konva.stages || [];
            const stage = stages[0] || null;
            let fillDistribution = {};
            if (stage) {
                stage.find('Rect').forEach(r => {
                    let fill = r.getAttr('fill') || 'none';
                    fillDistribution[fill] = (fillDistribution[fill] || 0) + 1;
                });
            }
            return {
                hasKonva: true,
                stageCount: stages.length,
                rectCount: stage ? stage.find('Rect').length : 0,
                textCount: stage ? stage.find('Text').length : 0,
                fillDistribution: fillDistribution
            };
        }
        """)
        state["konva_state"] = konva_info if isinstance(konva_info, dict) else {}
    except Exception as e:
        logger.debug("diagnostics: konva state failed: %s", e)

    # 6. Screenshot
    try:
        safe_name = step_name.replace(" ", "_").replace("/", "_")
        if screenshot_dir:
            screenshot_dir.mkdir(parents=True, exist_ok=True)
            path = screenshot_dir / f"FAILURE_{safe_name}.png"
        else:
            path = artifact_path(f"FAILURE_{safe_name}.png")

        await page.screenshot(ScreenshotOptions(path=path, full_page=True))
        state["screenshot_path"] = str(path)
    except Exception as e:
        logger.debug("diagnostics: screenshot failed: %s", e)

    # Log summary
    logger.error(
        "[DIAGNOSTICS] Step: %s | URL: %s | Title: %s | Konva: %s",
        step_name,
        state["url"],
        state["title"],
        state["konva_state"],
    )

    return state
