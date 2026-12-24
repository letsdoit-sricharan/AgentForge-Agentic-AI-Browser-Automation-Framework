"""What the recovery agent sees: a simplified view of the page (M11).

The page is reduced to numbered interactive elements (with the attributes
needed to find them again), the open dialogs and a short text excerpt; a
screenshot is added when the model can read images. Everything taken from
the page is untrusted: it is shown to the model as data, truncated, and
never decides anything on its own (see ``actions.refusal``).
"""

from __future__ import annotations

import logging
import tempfile
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from app.plugin_framework.errors import BROWSER_ERRORS

logger = logging.getLogger(__name__)

MAX_ELEMENTS = 60
TEXT_EXCERPT = 1200

# Elements a person could act on, collected in document order; elements
# inside a dialog come first so a popup's buttons are never cut off.
_OBSERVE = r"""(limits) => {
  const [maxElements, textLimit] = limits;
  const DIALOG = '[role=dialog],[role=alertdialog],[aria-modal=true],dialog[open],.modal,.popup,.overlay';
  const INTERACTIVE = 'a[href],button,input:not([type=hidden]),textarea,select,'
    + '[role=button],[role=link],[role=tab],[role=menuitem],[role=option],[role=checkbox],summary,[onclick]';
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
    return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none'
      && parseFloat(s.opacity || '1') > 0;
  };
  const covered = el => {
    const r = el.getBoundingClientRect();
    const x = r.left + r.width / 2, y = r.top + r.height / 2;
    if (x < 0 || y < 0 || x >= innerWidth || y >= innerHeight) return false;
    const top = document.elementFromPoint(x, y);
    return !!top && top !== el && !el.contains(top);
  };
  const describe = el => ({
    tag: el.tagName.toLowerCase(),
    type: (el.getAttribute('type') || '').toLowerCase(),
    role: el.getAttribute('role') || '',
    text: clip(ownText(el), 80),
    id: el.id || '',
    name: el.getAttribute('name') || '',
    aria_label: clip(el.getAttribute('aria-label'), 80),
    placeholder: clip(el.getAttribute('placeholder'), 80),
    title: clip(el.getAttribute('title'), 80),
    testid: el.getAttribute('data-testid') || '',
    href: el.tagName === 'A' ? (el.href || '') : '',
    autocomplete: (el.getAttribute('autocomplete') || '').toLowerCase(),
    in_dialog: !!el.closest(DIALOG),
    covered: covered(el),
    disabled: !!el.disabled || el.getAttribute('aria-disabled') === 'true',
  });
  const all = [...document.querySelectorAll(INTERACTIVE)].filter(visible);
  const inDialog = all.filter(el => el.closest(DIALOG));
  const rest = all.filter(el => !el.closest(DIALOG));
  const elements = [...inDialog, ...rest].slice(0, maxElements).map(describe);
  const dialogs = [...document.querySelectorAll(DIALOG)].filter(visible)
    .map(d => clip(d.innerText, 300)).filter(Boolean).slice(0, 5);
  return {
    title: document.title || '',
    elements,
    dialogs,
    text: clip(document.body ? document.body.innerText : '', textLimit),
  };
}"""


@dataclass
class Element:
    """One interactive element as the agent sees it."""

    tag: str
    type: str = ""
    role: str = ""
    text: str = ""
    id: str = ""
    name: str = ""
    aria_label: str = ""
    placeholder: str = ""
    title: str = ""
    testid: str = ""
    href: str = ""
    autocomplete: str = ""
    in_dialog: bool = False
    covered: bool = False
    disabled: bool = False

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> Element:
        known = {k: raw[k] for k in cls.__dataclass_fields__ if k in raw}
        for key in ("in_dialog", "covered", "disabled"):
            known[key] = bool(known.get(key, False))
        for key in cls.__dataclass_fields__:
            if key not in ("in_dialog", "covered", "disabled"):
                known[key] = str(known.get(key) or "")
        return cls(**known)

    def label(self) -> str:
        """How the element is written in the prompt."""
        kind = self.tag + (f"[{self.type}]" if self.type else "") + (f" role={self.role}" if self.role else "")
        shown = self.text or self.aria_label or self.placeholder or self.title or self.name or self.id
        notes = [n for n, on in (("in dialog", self.in_dialog), ("covered", self.covered),
                                 ("disabled", self.disabled)) if on]
        if self.href:
            notes.append(f"link to {_short_url(self.href)}")
        return f'{kind} "{shown}"' + (f" ({', '.join(notes)})" if notes else "")

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class Observation:
    url: str
    title: str = ""
    elements: list[Element] = field(default_factory=list)
    dialogs: list[str] = field(default_factory=list)
    text: str = ""
    screenshot: bytes | None = None

    def element(self, number: int | None) -> Element | None:
        """The element the agent means by its number (1-based)."""
        if number is None or not 1 <= number <= len(self.elements):
            return None
        return self.elements[number - 1]

    def describe(self) -> str:
        lines = [f"URL: {_short_url(self.url)}", f"Title: {self.title}"]
        if self.dialogs:
            lines.append("Open dialogs:")
            lines += [f"  - {d}" for d in self.dialogs]
        lines.append("Elements:")
        lines += [f"  [{i}] {el.label()}" for i, el in enumerate(self.elements, 1)] or ["  (none)"]
        lines.append(f"Text on the page (excerpt):\n{self.text}")
        return "\n".join(lines)


def site_of(url: str | None) -> str | None:
    """scheme://host[:port] of a web page, or None for anything else."""
    if not url:
        return None
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.netloc:
        return None
    return f"{parts.scheme}://{parts.netloc.lower()}"


def page_url(page: Any) -> str | None:
    try:
        url = page.url if page is not None else None
    except (AttributeError, *BROWSER_ERRORS):
        return None
    return url if isinstance(url, str) else None


def _short_url(url: str) -> str:
    parts = urlsplit(url)
    return f"{parts.netloc}{parts.path}" + (f"?{parts.query}" if parts.query else "")


async def observe(page: Any, *, screenshot: bool = False) -> Observation:
    """Read the page; a page that cannot be read gives an empty observation."""
    observation = Observation(url=page_url(page) or "")
    try:
        raw = await page.evaluate(_OBSERVE, [MAX_ELEMENTS, TEXT_EXCERPT])
    except BROWSER_ERRORS as exc:
        logger.info("recovery: could not read the page: %s", exc)
        return observation
    if isinstance(raw, dict):
        observation.title = str(raw.get("title") or "")
        observation.elements = [Element.from_dict(e) for e in raw.get("elements") or [] if isinstance(e, dict)]
        observation.dialogs = [str(d) for d in raw.get("dialogs") or []]
        observation.text = str(raw.get("text") or "")
    if screenshot:
        observation.screenshot = await _screenshot(page)
    return observation


async def _screenshot(page: Any) -> bytes | None:
    """The visible part of the page as a small JPEG, or None."""
    from app.browser_engine.models.screenshot_options import ScreenshotOptions
    from app.browser_engine.models.screenshot_type import ScreenshotType

    path = Path(tempfile.gettempdir()) / f"agentforge_recovery_{uuid.uuid4().hex}.jpg"
    try:
        await page.screenshot(ScreenshotOptions(path=path, image_type=ScreenshotType.JPEG, quality=50))
        return path.read_bytes()
    except (*BROWSER_ERRORS, OSError) as exc:
        logger.info("recovery: no screenshot: %s", exc)
        return None
    finally:
        path.unlink(missing_ok=True)
