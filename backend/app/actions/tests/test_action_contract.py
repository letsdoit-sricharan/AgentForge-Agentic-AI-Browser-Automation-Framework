"""Every Action Library action: the right browser call with the right
arguments, results passed through, and browser failures wrapped as
ActionExecutionError. Replaces the old print-only smoke scripts.

Offline: a recording fake stands in for the page and the locator.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from app.actions.element.blur import BlurAction
from app.actions.element.check import CheckAction
from app.actions.element.clear import ClearAction
from app.actions.element.click import ClickAction
from app.actions.element.double_click import DoubleClickAction
from app.actions.element.fill import FillAction
from app.actions.element.focus import FocusAction
from app.actions.element.hover import HoverAction
from app.actions.element.right_click import RightClickAction
from app.actions.element.select_option import SelectOptionAction
from app.actions.element.uncheck import UncheckAction
from app.actions.exceptions import ActionExecutionError
from app.actions.file.download import DownloadAction
from app.actions.file.upload import UploadAction
from app.actions.keyboard.hotkey import HotkeyAction
from app.actions.keyboard.press_key import PressKeyAction
from app.actions.keyboard.shortcut import ShortcutAction
from app.actions.keyboard.type_text import TypeTextAction
from app.actions.locator.wait_until_hidden import WaitUntilHiddenAction
from app.actions.mouse.drag import DragAction
from app.actions.mouse.drag_and_drop import DragAndDropAction
from app.actions.mouse.move import MoveMouseAction
from app.actions.mouse.wheel import MouseWheelAction
from app.actions.navigation.back import BackAction
from app.actions.navigation.forward import ForwardAction
from app.actions.navigation.navigate import NavigateAction
from app.actions.navigation.refresh import RefreshAction
from app.actions.navigation.wait import WaitAction
from app.actions.page.evaluate import EvaluateAction
from app.actions.page.pdf import PdfAction
from app.actions.page.screenshot import ScreenshotAction
from app.actions.page.scroll import ScrollAction
from app.actions.page.scroll_into_view import ScrollIntoViewAction
from app.actions.page.scroll_to import ScrollToAction
from app.browser_engine.models.load_state import LoadState
from app.browser_engine.models.screenshot_options import ScreenshotOptions


class Recorder:
    """Fake page/locator: records every call. ``locator()`` is synchronous
    and returns a child Recorder; every other method is async."""

    def __init__(self, fail: bool = False) -> None:
        self.calls: list[tuple[str, tuple, dict]] = []
        self.children: list[Recorder] = []
        self.fail = fail

    def locator(self, *args, **kwargs):
        self.calls.append(("locator", args, kwargs))
        child = Recorder(fail=self.fail)
        self.children.append(child)
        return child

    def __getattr__(self, name: str):
        if name.startswith("__"):
            raise AttributeError(name)

        async def method(*args, **kwargs):
            self.calls.append((name, args, kwargs))
            if self.fail:
                raise RuntimeError("browser exploded")
            return f"<{name} result>"

        return method


SHOT = ScreenshotOptions(path=Path("shot.png"))

# (id, build(locator) -> action, target, method, args, kwargs, returns_result)
# target "page" = call made on the page, "locator" = on the given locator.
CASES = [
    ("blur", lambda L: BlurAction(locator=L), "locator", "blur", (), {}, False),
    ("check", lambda L: CheckAction(locator=L), "locator", "check", (), {}, False),
    ("clear", lambda L: ClearAction(locator=L), "locator", "clear", (), {}, False),
    ("click", lambda L: ClickAction(locator=L, force=True), "locator", "click", (), {"force": True}, False),
    ("double_click", lambda L: DoubleClickAction(locator=L), "locator", "double_click", (), {}, False),
    ("fill", lambda L: FillAction(locator=L, text="Dune"), "locator", "fill", ("Dune",), {}, False),
    ("focus", lambda L: FocusAction(locator=L), "locator", "focus", (), {}, False),
    ("hover", lambda L: HoverAction(locator=L), "locator", "hover", (), {}, False),
    ("right_click", lambda L: RightClickAction(locator=L), "locator", "right_click", (), {}, False),
    ("select_option", lambda L: SelectOptionAction(locator=L, value="2"), "locator", "select_option", ("2",), {}, False),
    ("uncheck", lambda L: UncheckAction(locator=L), "locator", "uncheck", (), {}, False),
    ("scroll_into_view", lambda L: ScrollIntoViewAction(locator=L), "locator", "scroll_into_view", (), {}, False),
    ("download", lambda L: DownloadAction(), "page", "expect_download", (), {}, True),
    ("upload", lambda L: UploadAction(selector="#file", file_path=Path("a.txt")), "page", "upload_file", (),
     {"selector": "#file", "file_path": Path("a.txt")}, False),
    ("hotkey", lambda L: HotkeyAction(keys=("Control", "S")), "page", "hotkey", ("Control", "S"), {}, False),
    ("press_key", lambda L: PressKeyAction(key="Enter"), "page", "press_key", ("Enter",), {}, False),
    ("shortcut", lambda L: ShortcutAction(shortcut="Copy"), "page", "hotkey", ("Control", "C"), {}, False),
    ("type_text", lambda L: TypeTextAction(text="hi", delay=10), "page", "type_text", ("hi", 10), {}, False),
    ("drag", lambda L: DragAction(start_x=1, start_y=2, end_x=3, end_y=4), "page", "drag", (),
     {"start_x": 1, "start_y": 2, "end_x": 3, "end_y": 4}, False),
    ("drag_and_drop", lambda L: DragAndDropAction(source_selector="#a", target_selector="#b"), "page",
     "drag_and_drop", ("#a", "#b"), {}, False),
    ("move_mouse", lambda L: MoveMouseAction(x=5, y=6), "page", "move_mouse", (5, 6), {}, False),
    ("mouse_wheel", lambda L: MouseWheelAction(delta_y=100), "page", "mouse_wheel", (0.0, 100), {}, False),
    ("back", lambda L: BackAction(), "page", "go_back", (), {}, False),
    ("forward", lambda L: ForwardAction(), "page", "go_forward", (), {}, False),
    ("refresh", lambda L: RefreshAction(), "page", "reload", (), {}, False),
    ("navigate", lambda L: NavigateAction(url="https://example.test"), "page", "goto",
     ("https://example.test", None), {}, False),
    ("wait", lambda L: WaitAction(), "page", "wait_for_load", (), {"state": LoadState.LOAD, "timeout": None}, False),
    ("evaluate", lambda L: EvaluateAction(script="() => 1"), "page", "evaluate", (),
     {"script": "() => 1", "argument": None}, True),
    ("pdf", lambda L: PdfAction(path=Path("x.pdf")), "page", "pdf", (Path("x.pdf"),), {}, True),
    ("screenshot", lambda L: ScreenshotAction(options=SHOT), "page", "screenshot", (SHOT,), {}, True),
    ("scroll", lambda L: ScrollAction(delta_y=50), "page", "scroll", (), {"delta_x": 0, "delta_y": 50}, False),
    ("scroll_to", lambda L: ScrollToAction(x=0, y=10), "page", "scroll_to", (), {"x": 0, "y": 10}, False),
]


@pytest.mark.parametrize("case", CASES, ids=[c[0] for c in CASES])
async def test_action_makes_the_right_call(case):
    _, build, target, method, args, kwargs, returns = case
    page, locator = Recorder(), Recorder()
    result = await build(locator).execute(page)

    called, untouched = (page, locator) if target == "page" else (locator, page)
    assert called.calls == [(method, args, kwargs)]
    assert untouched.calls == []
    if returns:
        assert result == f"<{method} result>"


@pytest.mark.parametrize("case", CASES, ids=[c[0] for c in CASES])
async def test_action_wraps_browser_failure(case):
    _, build, *_ = case
    with pytest.raises(ActionExecutionError) as info:
        await build(Recorder(fail=True)).execute(Recorder(fail=True))
    assert isinstance(info.value.__cause__, RuntimeError)  # original cause kept


async def test_unknown_shortcut_is_rejected_without_touching_the_page():
    page = Recorder()
    with pytest.raises(ActionExecutionError, match="Unknown shortcut"):
        await ShortcutAction(shortcut="teleport").execute(page)
    assert page.calls == []


async def test_wait_until_hidden_locates_then_waits():
    page = Recorder()
    await WaitUntilHiddenAction(selector="#spinner", timeout=500).execute(page)
    assert page.calls == [("locator", ("#spinner",), {})]
    assert page.children[0].calls == [("wait_until_hidden", (500,), {})]


async def test_wait_until_hidden_wraps_failure():
    with pytest.raises(ActionExecutionError):
        await WaitUntilHiddenAction(selector="#spinner").execute(Recorder(fail=True))
