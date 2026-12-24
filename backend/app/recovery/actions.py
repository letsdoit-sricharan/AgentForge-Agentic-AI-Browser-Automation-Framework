"""The recovery agent's small, safe action set (M11).

The agent may only: click an element, type one of the step's named values
into a text field, scroll, close a popup, or wait. Every action is checked
by code before it runs (``refusal``), and again when a cached fix is
replayed on a page that may have changed since.

An action names its element by a ``Target``: the element's stable
attributes (tag, id, text, label...), never its position in a list, so a
fix can be cached and found again on the next visit. A target that matches
no element, or more than one, is not acted on.
"""

from __future__ import annotations

import asyncio
import logging
import re
import uuid
from dataclasses import asdict, dataclass
from typing import Any, Awaitable, Callable, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, Field

from app.plugin_framework.errors import BROWSER_ERRORS
from app.plugin_framework.steps.recovery_goal import RecoveryGoal
from app.recovery.observation import Element, Observation, site_of

logger = logging.getLogger(__name__)

ActionKind = Literal["click", "type", "scroll", "close_popup", "wait", "give_up"]

#: Actions that only prepare the page; the step is rerun after them.
PREPARING = frozenset({"close_popup", "scroll", "wait"})

WAIT_SECONDS = 1.5


class AgentDecision(BaseModel):
    """One ReAct turn: the agent's reasoning and the single action it takes."""

    thought: str = Field("", max_length=600, description="Why this action, in one or two sentences.")
    action: ActionKind
    element: int | None = Field(None, description="Number of the element in the list, if the action needs one.")
    value: str | None = Field(None, description="For 'type': the NAME of the value to type, from the list given.")


# Words that mark a consequential control. Matched as whole words in what
# the element says (text, label, title) and in a link's path.
_FORBIDDEN = re.compile(
    r"\b(pay|payment|payments|paynow|checkout|check out|buy|purchase|place order|order now|"
    r"add to cart|add to bag|proceed|confirm|submit order|book now|donate|subscribe|"
    r"upi|gpay|phonepe|paytm|wallet|card|cvv|otp|"
    r"log ?in|log ?out|sign ?in|sign ?out|sign ?up|register|password|delete|remove)\b",
    re.IGNORECASE,
)
_SENSITIVE_FIELD = re.compile(r"(password|passwd|card|cc-|cvv|cvc|otp|pin\b|upi|iban|account)", re.IGNORECASE)
_TEXT_INPUTS = frozenset({"", "text", "search", "email", "tel", "number", "url"})


@dataclass(frozen=True)
class Target:
    """How to find an element again: its stable attributes."""

    tag: str
    type: str = ""
    role: str = ""
    text: str = ""
    id: str = ""
    name: str = ""
    aria_label: str = ""
    placeholder: str = ""
    testid: str = ""

    @classmethod
    def of(cls, element: Element) -> Target:
        return cls(
            tag=element.tag, type=element.type, role=element.role, text=element.text,
            id=element.id, name=element.name, aria_label=element.aria_label,
            placeholder=element.placeholder, testid=element.testid,
        )

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> Target:
        return cls(**{k: str(raw.get(k) or "") for k in cls.__dataclass_fields__})

    def to_dict(self) -> dict[str, str]:
        return asdict(self)


@dataclass(frozen=True)
class FixAction:
    """One verified-safe action, as it is applied and cached."""

    kind: str
    target: Target | None = None
    value_name: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "target": self.target.to_dict() if self.target else None,
            "value_name": self.value_name,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> FixAction:
        target = raw.get("target")
        return cls(
            kind=str(raw["kind"]),
            target=Target.from_dict(target) if isinstance(target, dict) else None,
            value_name=raw.get("value_name"),
        )

    def describe(self) -> str:
        what = self.target.text or self.target.aria_label or self.target.placeholder or self.target.id or self.target.tag \
            if self.target else ""
        return self.kind + (f' "{what}"' if what else "") + (f" <- {self.value_name}" if self.value_name else "")


class ActionFailed(Exception):
    """The action could not be carried out on the page."""


# ---------------------------------------------------------------------------
# Checks
# ---------------------------------------------------------------------------
def element_refusal(kind: str, element: Element, *, site: str | None) -> str | None:
    """Why ``kind`` may not be done to ``element``; None if it may."""
    said = " ".join(filter(None, (element.text, element.aria_label, element.title, element.placeholder)))
    if _FORBIDDEN.search(said):
        return f"'{_clip(said)}' looks like a consequential control (payment, order, account)."
    if element.href:
        href = urlsplit(element.href)
        if href.scheme in ("http", "https"):
            if site and site_of(element.href) != site:
                return f"the link leaves the site ({href.netloc})."
            if _FORBIDDEN.search(href.path.replace("-", " ").replace("/", " ")):
                return f"the link goes to '{href.path}', which looks consequential."
    if element.disabled:
        return "the element is disabled."
    if kind == "type":
        if element.tag not in ("input", "textarea") or (element.tag == "input" and element.type not in _TEXT_INPUTS):
            return "only text fields can be typed into."
        if _SENSITIVE_FIELD.search(" ".join((element.type, element.name, element.id, element.autocomplete))):
            return "the field looks like it holds a password, card or account detail."
    if kind == "close_popup" and not element.in_dialog:
        return "close_popup must name an element inside a dialog (or no element, to press Escape)."
    return None


def to_fix_action(
    decision: AgentDecision,
    observation: Observation,
    goal: RecoveryGoal,
) -> tuple[FixAction | None, str | None]:
    """The checked action for the agent's decision, or why it is refused."""
    kind = decision.action
    if kind in ("wait", "give_up"):
        return FixAction(kind), None
    if kind in ("scroll", "close_popup") and decision.element is None:
        return FixAction(kind), None
    element = observation.element(decision.element)
    if element is None:
        return None, f"there is no element number {decision.element}."
    reason = element_refusal(kind, element, site=site_of(observation.url))
    if reason:
        return None, reason
    value_name = None
    if kind == "type":
        value_name = (decision.value or "").strip()
        if value_name not in goal.values:
            allowed = ", ".join(goal.values) or "none"
            return None, f"'{_clip(value_name)}' is not one of the values that may be typed ({allowed})."
    return FixAction(kind, Target.of(element), value_name), None


# ---------------------------------------------------------------------------
# Applying actions
# ---------------------------------------------------------------------------
# Finds the target among visible elements; marks it only if exactly one matches.
_RESOLVE = r"""([target, mark]) => {
  const INTERACTIVE = 'a[href],button,input:not([type=hidden]),textarea,select,'
    + '[role=button],[role=link],[role=tab],[role=menuitem],[role=option],[role=checkbox],summary,[onclick]';
  const DIALOG = '[role=dialog],[role=alertdialog],[aria-modal=true],dialog[open],.modal,.popup,.overlay';
  const clip = (s, n) => (s || '').replace(/\s+/g, ' ').trim().slice(0, n);
  // What an element says. A field's contents are never its text: they may be
  // what the user typed, and they change from one visit to the next.
  const ownText = el => {
    const tag = el.tagName;
    if (tag === 'TEXTAREA' || tag === 'SELECT') return '';
    if (tag === 'INPUT') return ['submit', 'button', 'reset'].includes((el.type || '').toLowerCase()) ? el.value : '';
    return el.innerText || '';
  };
  const visible = el => {
    const r = el.getBoundingClientRect();
    const s = getComputedStyle(el);
    return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none';
  };
  const attrs = el => ({
    tag: el.tagName.toLowerCase(),
    type: (el.getAttribute('type') || '').toLowerCase(),
    role: el.getAttribute('role') || '',
    text: clip(ownText(el), 80),
    id: el.id || '',
    name: el.getAttribute('name') || '',
    aria_label: clip(el.getAttribute('aria-label'), 80),
    placeholder: clip(el.getAttribute('placeholder'), 80),
    testid: el.getAttribute('data-testid') || '',
  });
  const same = el => {
    const a = attrs(el);
    return Object.keys(target).every(k => !target[k] || a[k] === target[k]);
  };
  const found = [...document.querySelectorAll(INTERACTIVE)].filter(visible).filter(same);
  if (found.length !== 1) return {count: found.length};
  const el = found[0];
  document.querySelectorAll('[data-af-target]').forEach(e => e.removeAttribute('data-af-target'));
  el.setAttribute('data-af-target', mark);
  return {count: 1, element: {
    ...attrs(el),
    title: clip(el.getAttribute('title'), 80),
    href: el.tagName === 'A' ? (el.href || '') : '',
    autocomplete: (el.getAttribute('autocomplete') || '').toLowerCase(),
    in_dialog: !!el.closest(DIALOG),
    disabled: !!el.disabled || el.getAttribute('aria-disabled') === 'true',
  }};
}"""


async def apply(
    page: Any,
    action: FixAction,
    goal: RecoveryGoal,
    *,
    timeout_ms: int,
    sleep: Callable[[float], Awaitable[Any]] = asyncio.sleep,
) -> None:
    """Carry out one action; raise ActionFailed if it cannot be done safely."""
    try:
        if action.kind == "wait":
            await sleep(WAIT_SECONDS)
            return
        if action.target is None:
            if action.kind == "scroll":
                await page.scroll(0, 600)
            elif action.kind == "close_popup":
                await page.press_key("Escape")
            else:
                raise ActionFailed(f"'{action.kind}' needs an element.")
            await _settle(page)
            return
        locator = await _resolve(page, action)
        if action.kind in ("click", "close_popup"):
            await locator.click(timeout=timeout_ms)
        elif action.kind == "type":
            await locator.fill(goal.values[action.value_name or ""])
        elif action.kind == "scroll":
            await locator.scroll_into_view()
        else:
            raise ActionFailed(f"unknown action '{action.kind}'.")
    except BROWSER_ERRORS as exc:
        raise ActionFailed(f"{action.kind} failed: {type(exc).__name__}") from exc
    except KeyError as exc:
        raise ActionFailed(f"no value named {exc} for this step.") from exc
    await _settle(page)


async def _resolve(page: Any, action: FixAction) -> Any:
    """The one element the target names, re-checked for safety on this page."""
    assert action.target is not None
    mark = uuid.uuid4().hex
    found = await page.evaluate(_RESOLVE, [action.target.to_dict(), mark])
    count = found.get("count", 0) if isinstance(found, dict) else 0
    if count != 1:
        raise ActionFailed(
            "the element is not on the page" if count == 0 else f"{count} elements match; refusing to guess."
        )
    element = Element.from_dict(found["element"])
    reason = element_refusal(action.kind, element, site=site_of(_url(page)))
    if reason:
        raise ActionFailed(f"refused: {reason}")
    return page.locator(f'[data-af-target="{mark}"]')


async def _settle(page: Any) -> None:
    """Give a navigation started by the action a moment to finish."""
    from app.browser_engine.models.load_state import LoadState

    try:
        await page.wait_for_load(LoadState.LOAD, timeout=3000)
    except BROWSER_ERRORS:
        pass


def _url(page: Any) -> str | None:
    try:
        return page.url
    except (AttributeError, *BROWSER_ERRORS):
        return None


def _clip(text: str, limit: int = 60) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"
