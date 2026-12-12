"""
Unit tests for LLMWorkflowMonitor (Phase 2 — Dynamic Workflow Monitoring).

Runs fully synchronously with asyncio.run().
OpenAI is mocked — no network or API key required.
"""

from __future__ import annotations

import asyncio
import os
import sys
from typing import Any, List, Optional

# Make backend importable
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app.agent.llm_monitor import LLMWorkflowMonitor, RecoveryAction


# ── Clean Mock Page ──────────────────────────────────────────────────────────

class MockPage:
    def __init__(
        self,
        buttons: Optional[List[str]] = None,
        modals: Optional[List[str]] = None,
        text: str = "",
        url: str = "https://in.bookmyshow.com",
        title: str = "BookMyShow",
        eval_return: Any = None,
    ):
        self.url = url
        self._title = title
        self._buttons = buttons or []
        self._modals = modals or []
        self._text = text
        self._eval_return = eval_return
        self.eval_call_count = 0

    async def title(self) -> str:
        return self._title

    async def evaluate(self, script: str) -> Any:
        self.eval_call_count += 1
        if self._eval_return is not None:
            return self._eval_return
        return {
            "buttons": self._buttons,
            "modals": self._modals,
            "text": self._text,
        }

    def locator(self, selector: str):
        class MockLocator:
            async def click(self):
                pass
        return MockLocator()


def _make_monitor(llm_response: Optional[RecoveryAction] = None) -> LLMWorkflowMonitor:
    """Return a monitor with the LLM mocked out."""
    monitor = LLMWorkflowMonitor(api_key="sk-test", allow_fallback=True)
    if llm_response is not None:
        async def _mock_recovery(*args, **kwargs):
            return llm_response
        monitor._ask_llm_for_recovery = _mock_recovery
    return monitor


# ── Test: Heuristic — dismiss modal ──────────────────────────────────────────

def test_heuristic_dismiss_modal():
    """When a 'Not Now' button is visible and LLM fails, heuristic should DISMISS_MODAL."""
    monitor = LLMWorkflowMonitor(api_key="sk-test", allow_fallback=True)
    async def _fail(*args, **kwargs):
        raise Exception("quota")
    monitor._ask_llm_for_recovery = _fail

    page = MockPage(buttons=["Not Now", "Sign In", "Home"])
    action = asyncio.run(monitor.analyze_failure_and_recover(page, "select_city", "Timeout waiting for city modal"))

    assert action.action == "DISMISS_MODAL"
    assert action.target_text_or_selector == "Not Now"
    print(f"  PASS  test_heuristic_dismiss_modal -> {action.action}: '{action.target_text_or_selector}'")


# ── Test: Heuristic — skip food step ─────────────────────────────────────────

def test_heuristic_skip_food_already_advanced():
    """When page already shows 'order summary', skip_food step should be SKIP_STEP."""
    monitor = LLMWorkflowMonitor(api_key="sk-test", allow_fallback=True)
    async def _fail(*args, **kwargs):
        raise Exception("quota")
    monitor._ask_llm_for_recovery = _fail

    page = MockPage(text="Your order summary is ready. Payment options below.")
    action = asyncio.run(monitor.analyze_failure_and_recover(page, "skip_food", "Food modal not found"))

    assert action.action == "SKIP_STEP"
    print(f"  PASS  test_heuristic_skip_food_already_advanced -> {action.action}")


# ── Test: Heuristic — format selection ───────────────────────────────────────

def test_heuristic_format_selection():
    """When 2D/3D format buttons are visible, heuristic should CLICK_ELEMENT."""
    monitor = LLMWorkflowMonitor(api_key="sk-test", allow_fallback=True)
    async def _fail(*args, **kwargs):
        raise Exception("quota")
    monitor._ask_llm_for_recovery = _fail

    page = MockPage(buttons=["Hindi 2D", "English 3D", "IMAX"])
    action = asyncio.run(monitor.analyze_failure_and_recover(page, "choose_show", "Cannot find showtime"))

    assert action.action == "CLICK_ELEMENT"
    assert any(fmt in (action.target_text_or_selector or "").lower() for fmt in ["2d", "3d", "imax"])
    print(f"  PASS  test_heuristic_format_selection -> {action.action}: '{action.target_text_or_selector}'")


# ── Test: Heuristic — ABORT when no rule matches ──────────────────────────────

def test_heuristic_abort_no_match():
    """When no button or text rule matches, heuristic should ABORT."""
    monitor = LLMWorkflowMonitor(api_key="sk-test", allow_fallback=True)
    async def _fail(*args, **kwargs):
        raise Exception("quota")
    monitor._ask_llm_for_recovery = _fail

    page = MockPage(buttons=["Watch Trailer", "Share"], text="Some unrelated content")
    action = asyncio.run(monitor.analyze_failure_and_recover(page, "search_movie", "Movie not found"))

    assert action.action == "ABORT"
    print(f"  PASS  test_heuristic_abort_no_match -> {action.action}")


# ── Test: LLM path used when available ───────────────────────────────────────

def test_llm_recovery_path():
    """When LLM responds correctly, its decision is returned directly."""
    expected = RecoveryAction(
        action="DISMISS_MODAL",
        target_text_or_selector="Got it",
        reasoning="Cookie banner detected. Clicking 'Got it' to proceed.",
        confidence=0.95,
    )
    monitor = _make_monitor(llm_response=expected)

    page = MockPage(modals=["We use cookies. Got it Decline"])
    action = asyncio.run(monitor.analyze_failure_and_recover(page, "open_homepage", "Cannot find search box"))

    assert action.action == "DISMISS_MODAL"
    assert action.target_text_or_selector == "Got it"
    assert action.confidence == 0.95
    print(f"  PASS  test_llm_recovery_path -> {action.action}: '{action.target_text_or_selector}'")


# ── Test: execute_recovery — SKIP_STEP ───────────────────────────────────────

def test_execute_recovery_skip_step():
    """SKIP_STEP recovery should return True immediately without touching the page."""
    monitor = _make_monitor()
    page = MockPage()
    ra = RecoveryAction(action="SKIP_STEP", reasoning="Already satisfied.", confidence=0.9)
    result = asyncio.run(monitor.execute_recovery(page, ra))

    assert result is True
    assert page.eval_call_count == 0
    print(f"  PASS  test_execute_recovery_skip_step -> result={result}")


# ── Test: execute_recovery — DISMISS_MODAL click ─────────────────────────────

def test_execute_recovery_click_via_js():
    """DISMISS_MODAL with a text target should attempt JS-based click."""
    monitor = _make_monitor()
    page = MockPage(eval_return=True)
    ra = RecoveryAction(action="DISMISS_MODAL", target_text_or_selector="Not Now", reasoning="Modal detected.", confidence=0.88)
    result = asyncio.run(monitor.execute_recovery(page, ra))

    assert result is True
    assert page.eval_call_count == 1
    print(f"  PASS  test_execute_recovery_click_via_js -> result={result}")


# ── Test: execute_recovery — ABORT returns False ──────────────────────────────

def test_execute_recovery_abort_returns_false():
    """ABORT action should not click anything and should return False."""
    monitor = _make_monitor()
    page = MockPage()
    ra = RecoveryAction(action="ABORT", reasoning="CAPTCHA detected.", confidence=0.99)
    result = asyncio.run(monitor.execute_recovery(page, ra))

    assert result is False
    assert page.eval_call_count == 0
    print(f"  PASS  test_execute_recovery_abort_returns_false -> result={result}")


# ── Test: RecoveryAction Pydantic validation ──────────────────────────────────

def test_recovery_action_validation():
    """RecoveryAction should reject confidence values out of [0, 1] range."""
    try:
        RecoveryAction(action="RETRY", reasoning="ok", confidence=1.5)
        print("  FAIL  recovery_action_validation -> expected ValidationError, got none")
        sys.exit(1)
    except Exception as exc:
        print(f"  PASS  test_recovery_action_validation -> correctly rejected confidence=1.5 ({type(exc).__name__})")


# ── Runner ────────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    print("\n" + "=" * 60)
    print("Phase 2 — LLMWorkflowMonitor Unit Tests")
    print("=" * 60)

    tests = [
        test_heuristic_dismiss_modal,
        test_heuristic_skip_food_already_advanced,
        test_heuristic_format_selection,
        test_heuristic_abort_no_match,
        test_llm_recovery_path,
        test_execute_recovery_skip_step,
        test_execute_recovery_click_via_js,
        test_execute_recovery_abort_returns_false,
        test_recovery_action_validation,
    ]

    passed = 0
    failed = 0
    for t in tests:
        try:
            t()
            passed += 1
        except Exception as exc:
            print(f"  FAIL  {t.__name__} -> {exc}")
            failed += 1

    print("=" * 60)
    print(f"Results: {passed} passed, {failed} failed")
    print("=" * 60)
    sys.exit(0 if failed == 0 else 1)
