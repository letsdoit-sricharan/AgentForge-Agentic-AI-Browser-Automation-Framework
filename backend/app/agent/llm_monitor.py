"""
LLM-based Workflow Monitor and Recovery Engine for AgentForge.

Analyzes browser page states, handles unexpected modals, adapts to layout changes,
and dynamically recovers failed workflow steps.
"""

from __future__ import annotations

import json
import logging
from typing import Any, Dict, Optional
from pydantic import BaseModel, Field

try:
    from openai import AsyncOpenAI, RateLimitError
except ImportError:  # pragma: no cover - optional when running offline/mocked
    AsyncOpenAI = None  # type: ignore[assignment,misc]

    class RateLimitError(Exception):
        pass

from app.agent.interfaces import StateEvaluator
from app.agent.models import AgentSession, EvaluationAction, EvaluationResult, Observation
from app.core.config import settings
from app.plugin_framework.errors import BROWSER_ERRORS

logger = logging.getLogger(__name__)


class RecoveryAction(BaseModel):
    """Structured decision made by the LLM to recover from a step failure."""
    action: str = Field(
        ...,
        description="One of: 'DISMISS_MODAL', 'CLICK_ELEMENT', 'SKIP_STEP', 'RETRY', 'ABORT'"
    )
    target_text_or_selector: Optional[str] = Field(
        default=None,
        description="Text or CSS selector of the button/element to click for recovery."
    )
    reasoning: str = Field(
        ...,
        description="Detailed explanation of the obstacle and why this action resolves it."
    )
    confidence: float = Field(
        default=0.9,
        ge=0.0,
        le=1.0,
        description="Confidence score for this recovery action."
    )


class LLMWorkflowMonitor(StateEvaluator):
    """
    Evaluates runtime step execution, observes page state on obstacles,
    and synthesizes dynamic recovery actions.
    """

    def __init__(
        self,
        api_key: Optional[str] = None,
        model: Optional[str] = None,
        client: Optional[AsyncOpenAI] = None,
        allow_fallback: bool = True,
    ):
        self.api_key = api_key or settings.OPENAI_API_KEY
        self.model = model or getattr(settings, "OPENAI_MODEL", "gpt-4o-mini")
        self._client = client
        self.allow_fallback = allow_fallback

    def _get_client(self) -> AsyncOpenAI:
        if self._client is not None:
            return self._client
        if AsyncOpenAI is None:
            raise ImportError("The 'openai' package is required for live LLM recovery calls.")
        if not self.api_key:
            raise ValueError("OPENAI_API_KEY is not configured.")
        return AsyncOpenAI(api_key=self.api_key)

    async def analyze_failure_and_recover(
        self,
        page: Any,
        step_name: str,
        error_message: str,
    ) -> RecoveryAction:
        """
        Inspects the live page state and asks the LLM for a recovery action.

        Args:
            page: Browser Page interface instance.
            step_name: Name of the failed step.
            error_message: Error string or exception message from the step.

        Returns:
            RecoveryAction: The proposed recovery operation.
        """
        # 1. Capture DOM context and visible dialogs
        page_info = await self._capture_page_state(page)

        # 2. Ask LLM for diagnosis and recovery
        try:
            return await self._ask_llm_for_recovery(step_name, error_message, page_info)
        except (RateLimitError, Exception) as exc:
            logger.warning("LLM recovery request failed (%s), using rule-based heuristics.", exc)
            if self.allow_fallback:
                return self._heuristic_recovery(step_name, error_message, page_info)
            raise exc

    async def _capture_page_state(self, page: Any) -> Dict[str, Any]:
        """Gathers visible text, active modals, and interactive buttons from the page."""
        info = {
            "url": "",
            "title": "",
            "visible_text": "",
            "active_modals": [],
            "clickable_buttons": [],
        }

        try:
            info["url"] = page.url  # raises PageError if the page is gone
        except BROWSER_ERRORS as exc:
            logger.debug("_capture_page_state: url unavailable: %s", exc)

        try:
            info["title"] = await page.title()
        except BROWSER_ERRORS as exc:
            logger.debug("_capture_page_state: optional step skipped: %s", exc)

        try:
            # Extract lightweight snapshot of visible text and buttons
            extracted = await page.evaluate("""
            () => {
                const isVisible = (el) => {
                    const rect = el.getBoundingClientRect();
                    return rect.width > 0 && rect.height > 0 && window.getComputedStyle(el).display !== 'none';
                };

                // Find buttons and links
                const buttons = Array.from(document.querySelectorAll('button, a, [role="button"], input[type="button"]'))
                    .filter(isVisible)
                    .map(b => (b.innerText || b.textContent || b.value || '').trim())
                    .filter(t => t.length > 0 && t.length < 50)
                    .slice(0, 25);

                // Find potential dialogs / modals
                const modals = Array.from(document.querySelectorAll('[role="dialog"], .modal, .popup, [aria-modal="true"]'))
                    .filter(isVisible)
                    .map(m => (m.innerText || '').substring(0, 300).trim())
                    .filter(Boolean);

                const bodyText = document.body ? document.body.innerText.substring(0, 1500) : '';

                return {
                    buttons: buttons,
                    modals: modals,
                    text: bodyText
                };
            }
            """)
            if isinstance(extracted, dict):
                info["clickable_buttons"] = extracted.get("buttons", [])
                info["active_modals"] = extracted.get("modals", [])
                info["visible_text"] = extracted.get("text", "")
        except Exception as e:
            logger.debug("Failed to evaluate page inspection script: %s", e)

        return info

    async def _ask_llm_for_recovery(
        self,
        step_name: str,
        error_message: str,
        page_info: Dict[str, Any],
    ) -> RecoveryAction:
        """Prompts the LLM with the page state to decide recovery."""
        client = self._get_client()

        system_prompt = (
            "You are the autonomous error recovery and workflow monitoring agent for AgentForge.\n"
            "An automated browser step just encountered an obstacle.\n"
            "Your objective is to diagnose the situation from the page state and decide the best recovery action.\n\n"
            "Available Actions:\n"
            "- 'DISMISS_MODAL': An unexpected popup/banner/dialog is blocking the page (e.g. city selector, ad, permissions, cookies). Provide the button text to click (e.g., 'Not Now', 'Skip', 'Close', 'Dismiss', 'X').\n"
            "- 'CLICK_ELEMENT': An alternate button or option must be clicked to proceed (e.g. language or format choice like 'Hindi 2D').\n"
            "- 'SKIP_STEP': The goal of this step is already satisfied (e.g. city is already selected, food is already skipped).\n"
            "- 'RETRY': The page is ready now; retrying the step will succeed.\n"
            "- 'ABORT': The situation is a fatal, unrecoverable blocker (e.g. CAPTCHA, show completely sold out, site down).\n\n"
            "Be precise, conservative, and safety-oriented."
        )

        user_content = (
            f"Step: {step_name}\n"
            f"Error Encountered: {error_message}\n"
            f"Page Title: {page_info.get('title')}\n"
            f"Page URL: {page_info.get('url')}\n"
            f"Active Modals/Overlays: {json.dumps(page_info.get('active_modals', []))}\n"
            f"Visible Interactive Buttons: {json.dumps(page_info.get('clickable_buttons', []))}\n"
            f"Page Text Excerpt:\n{page_info.get('visible_text', '')[:600]}"
        )

        completion = await client.beta.chat.completions.parse(
            model=self.model,
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_content},
            ],
            response_format=RecoveryAction,
        )

        parsed = completion.choices[0].message.parsed
        if parsed is None:
            raise ValueError("LLM returned empty recovery decision.")
        return parsed

    def _heuristic_recovery(
        self,
        step_name: str,
        error_message: str,
        page_info: Dict[str, Any],
    ) -> RecoveryAction:
        """
        Rule-based heuristic fallback if LLM quota is exhausted or unreachable.
        """
        buttons = page_info.get("clickable_buttons", [])
        text = page_info.get("visible_text", "").lower()

        # 1. Check for common dismissible modals
        dismiss_candidates = ["not now", "skip", "close", "maybe later", "dismiss", "cancel", "no thanks", "later", "×", "got it"]
        for b in buttons:
            if b.lower().strip() in dismiss_candidates:
                return RecoveryAction(
                    action="DISMISS_MODAL",
                    target_text_or_selector=b,
                    reasoning=f"Detected blocking modal with dismiss button '{b}'. Dismissing overlay to proceed.",
                    confidence=0.88,
                )

        # 2. Check if step was already satisfied
        if step_name == "skip_food" and ("order summary" in text or "payment options" in text or "contact" in text):
            return RecoveryAction(
                action="SKIP_STEP",
                target_text_or_selector=None,
                reasoning="Page has already advanced past food selection screen. Skipping step.",
                confidence=0.92,
            )

        if step_name == "select_city" and ("search for movies" in text or "movies in" in text):
            return RecoveryAction(
                action="SKIP_STEP",
                target_text_or_selector=None,
                reasoning="Target city is already active on BookMyShow homepage. Skipping redundant city selection.",
                confidence=0.90,
            )

        # 3. Check for format selection modal (e.g. 2D / 3D selection)
        for b in buttons:
            if any(fmt in b.lower() for fmt in ["2d", "3d", "imax", "hindi", "english", "tamil", "telugu"]):
                return RecoveryAction(
                    action="CLICK_ELEMENT",
                    target_text_or_selector=b,
                    reasoning=f"Detected movie format selection dialog. Selecting '{b}' to advance to showtimes.",
                    confidence=0.85,
                )

        # 4. Default: Cannot safely diagnose without LLM
        return RecoveryAction(
            action="ABORT",
            target_text_or_selector=None,
            reasoning=f"Automated step '{step_name}' failed with '{error_message}' and no safe automated recovery rule matched.",
            confidence=0.5,
        )

    # ----------------------------------------------------------------------
    # Implementation of StateEvaluator ABC
    # ----------------------------------------------------------------------
    async def evaluate(self, session: AgentSession, observation: Observation) -> EvaluationResult:
        if observation.is_success:
            return EvaluationResult(action=EvaluationAction.CONTINUE, reasoning="Step succeeded.")
        return EvaluationResult(
            action=EvaluationAction.REPLAN,
            reasoning=f"Step failed with error: {observation.message}",
        )

    async def execute_recovery(self, page: Any, action: RecoveryAction) -> bool:
        """
        Executes the recovery action directly on the browser page.

        Returns:
            bool: True if the recovery action was successfully applied.
        """
        import asyncio

        if action.action == "SKIP_STEP":
            logger.info("Executing recovery: Skipping step per LLM recommendation.")
            return True

        if action.action == "RETRY":
            logger.info("Executing recovery: Waiting 1.5s before retry.")
            await asyncio.sleep(1.5)
            return True

        if action.action in ("DISMISS_MODAL", "CLICK_ELEMENT"):
            target = (action.target_text_or_selector or "").strip()
            if not target:
                return False
            lowered = target.lower()
            forbidden_tokens = (
                "pay",
                "payment",
                "upi",
                "qr",
                "checkout",
                "submit",
                "proceed",
                "confirm booking",
                "phonepe",
                "gpay",
            )
            if any(tok in lowered for tok in forbidden_tokens):
                logger.warning(
                    "Refused recovery target '%s' because it crosses the payment/checkout boundary.",
                    target,
                )
                return False

            logger.info("Executing recovery click on target: '%s'", target)

            # 1. Try CSS selector directly if it starts with standard CSS prefixes
            if target.startswith((".", "#", "[", "button")):
                try:
                    await page.locator(target).click()
                    await asyncio.sleep(1.0)
                    return True
                except Exception as exc:
                    logger.debug("CSS selector recovery click failed, trying text search: %s", exc)

            # 2. Try JavaScript text matching and clicking
            try:
                clicked = await page.evaluate(f"""
                () => {{
                    const targetText = {json.dumps(target.lower())};
                    const elements = Array.from(document.querySelectorAll('button, a, span, div, [role="button"], input[type="button"]'));
                    for (let el of elements) {{
                        const text = (el.innerText || el.textContent || el.value || '').trim().toLowerCase();
                        if (text === targetText || (text.length < 40 && text.includes(targetText))) {{
                            const rect = el.getBoundingClientRect();
                            if (rect.width > 0 && rect.height > 0) {{
                                el.click();
                                return true;
                            }}
                        }}
                    }}
                    return false;
                }}
                """)
                await asyncio.sleep(1.0)
                return bool(clicked)
            except Exception as e:
                logger.error("Failed to execute recovery click: %s", e)
                return False

        return False
