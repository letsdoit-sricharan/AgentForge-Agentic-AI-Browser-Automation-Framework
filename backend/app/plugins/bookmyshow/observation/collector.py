"""
BookMyShow observation collector.

The probe script is fixed application code. It does not accept selectors or
JavaScript from a model. Prices and availability are recorded only when the
probe contains explicit evidence.
"""

from __future__ import annotations

import logging
from typing import Any
from uuid import uuid4

from app.plugin_framework.errors import BROWSER_ERRORS
from app.plugins.bookmyshow.state.booking_state import (
    BookingObservation,
    BrowserStage,
    Candidate,
    DialogObservation,
)

logger = logging.getLogger(__name__)

# Fixed DOM/accessibility probe. Tags elements with data-forge-index so a later
# click can target that index only. It does not receive a caller-supplied selector.
OBSERVATION_SCRIPT = r"""
() => {
  const textOf = (el) => ((el && (el.innerText || el.textContent)) || '').replace(/\s+/g, ' ').trim();
  const visible = (el) => {
    if (!el || !el.getBoundingClientRect) return false;
    const rect = el.getBoundingClientRect();
    const style = window.getComputedStyle(el);
    return rect.width > 0 && rect.height > 0 && style.visibility !== 'hidden' && style.display !== 'none';
  };
  const parsePrice = (value) => {
    if (value == null) return null;
    const match = String(value).match(/₹\s*([0-9][0-9,]*)/);
    if (!match) return null;
    const amount = Number(match[1].replace(/,/g, ''));
    return Number.isFinite(amount) ? amount : null;
  };
  const mark = (el, index) => {
    if (el && el.setAttribute) el.setAttribute('data-forge-index', index);
    return index;
  };

  const dialogs = Array.from(document.querySelectorAll('[role="dialog"], [aria-modal="true"]'))
    .filter(visible)
    .slice(0, 5)
    .map((el) => {
      const excerpt = textOf(el).slice(0, 240);
      const name = /terms/i.test(excerpt) ? 'terms' : (el.getAttribute('aria-label') || 'dialog');
      return { name, text: excerpt, blocking: true };
    });

  const dates = Array.from(document.querySelectorAll('[id], [data-date]')).filter((el) => {
    if (!visible(el)) return false;
    const id = el.id || '';
    const dataDate = el.getAttribute('data-date') || '';
    return /^\d{8}$/.test(id) || /^\d{4}-\d{2}-\d{2}$/.test(dataDate);
  }).slice(0, 14).map((el, i) => {
    const id = el.id || '';
    const dataDate = el.getAttribute('data-date') || '';
    const label = /^\d{4}-\d{2}-\d{2}$/.test(dataDate)
      ? dataDate
      : (id.slice(0, 4) + '-' + id.slice(4, 6) + '-' + id.slice(6, 8));
    const disabled = el.getAttribute('aria-disabled') === 'true' || el.disabled === true;
    const explicitEnabled = el.getAttribute('aria-disabled') === 'false' || (el.tagName === 'BUTTON' && el.disabled === false);
    const isSelected = el.getAttribute('aria-selected') === 'true' || el.getAttribute('data-selected') === 'true' || el.classList.contains('selected') || el.classList.contains('active');
    return {
      dom_index: mark(el, 'date-' + i),
      label,
      available: disabled ? false : (explicitEnabled ? true : null),
      selected: isSelected ? true : null,
    };
  });

  const timePattern = /\b\d{1,2}:\d{2}\s*(AM|PM)?\b/i;
  const theatreHeadingSelector = 'h2, h3, h4, [data-theatre-name]';
  const findEnclosingTheatre = (el) => {
    let cur = el.parentElement;
    let depth = 0;
    while (cur && cur !== document.body && depth < 6) {
      const explicit = cur.getAttribute && cur.getAttribute('data-theatre-name');
      if (explicit && explicit.trim()) return explicit.trim();
      const headings = Array.from(cur.querySelectorAll(theatreHeadingSelector))
        .filter((h) => visible(h))
        .map((h) => (h.getAttribute('data-theatre-name') || textOf(h)))
        .filter((t) => t && t.length >= 3 && t.length <= 80 && !timePattern.test(t));
      const unique = Array.from(new Set(headings));
      if (unique.length === 1) return unique[0];
      if (unique.length > 1) return null;
      cur = cur.parentElement;
      depth += 1;
    }
    return null;
  };

  const showNodes = Array.from(document.querySelectorAll(
    'div[role="button"], button, a[role="button"], a[href*="buytickets"]'
  )).filter((el) => visible(el) && timePattern.test(textOf(el) + ' ' + (el.getAttribute('aria-label') || '')));

  const showtimes = showNodes.slice(0, 40).map((el, i) => {
    const raw = textOf(el);
    const label = el.getAttribute('aria-label') || raw;
    const timeMatch = (raw + ' ' + label).match(timePattern);
    const disabled = el.getAttribute('aria-disabled') === 'true' || el.disabled === true || el.getAttribute('data-available') === 'false';
    const sold = /sold\s*out/i.test(raw + ' ' + label);
    const explicitTrue = el.getAttribute('aria-disabled') === 'false' || el.getAttribute('data-available') === 'true' || (el.tagName === 'BUTTON' && el.disabled === false);
    let available = null;
    if (disabled || sold) available = false;
    else if (explicitTrue) available = true;
    const theatreLabel = el.getAttribute('data-theatre') || findEnclosingTheatre(el);
    const priceAttr = el.getAttribute('data-price');
    return {
      dom_index: mark(el, 'showtime-' + i),
      label: label.slice(0, 160),
      time: timeMatch ? timeMatch[0].toUpperCase().replace(/\s+/g, ' ') : null,
      theatre: theatreLabel,
      available,
      price: parsePrice(raw) || parsePrice(label) || parsePrice(priceAttr),
      date: el.getAttribute('data-date') || null,
      evidence: disabled ? 'aria-disabled' : (sold ? 'sold-out-text' : (available === true ? 'explicitly-enabled' : 'availability-not-stated')),
    };
  });

  const theatres = [];
  const seenTheatres = new Set();
  Array.from(document.querySelectorAll(theatreHeadingSelector)).filter(visible).forEach((el) => {
    const label = el.getAttribute('data-theatre-name') || textOf(el);
    if (!label || label.length < 3 || label.length > 80 || timePattern.test(label) || seenTheatres.has(label)) return;
    seenTheatres.add(label);
    theatres.push({
      dom_index: mark(el, 'theatre-' + theatres.length),
      label,
    });
  });

  let anonymousSeatCount = 0;
  const seats = [];
  const selectedDomIndexes = [];
  const stage = window.Konva && window.Konva.stages && window.Konva.stages[0];
  if (stage && stage.find) {
    stage.find('Rect').forEach((node) => {
      const number = node.getAttr('seatNumber') || node.getAttr('number') || null;
      const row = node.getAttr('row') || node.getAttr('rowName') || null;
      const nodeId = node.id && node.id();
      const identity = number || nodeId || null;
      if (!identity) {
        anonymousSeatCount += 1;
        return;
      }
      const fill = node.getAttr('fill');
      const nodeName = node.getAttr('name');
      const explicitAvailable = node.getAttr('available');
      let available = null;
      if (node.getAttr('disabled') === true || node.getAttr('sold') === true || explicitAvailable === false) available = false;
      else if (explicitAvailable === true || nodeName === 'Available' || (typeof fill === 'string' && fill.toUpperCase() === '#FFFFFF')) available = true;
      else if (typeof fill === 'string' && fill.length > 0) available = false;
      const index = 'seat-' + seats.length;
      if (node.setAttr) node.setAttr('dataForgeIndex', index);
      if (node.getAttr('selected') === true || nodeName === 'Selected') selectedDomIndexes.push(index);
      const priceAttr = node.getAttr('price');
      const price = typeof priceAttr === 'number' ? priceAttr : parsePrice(priceAttr);
      seats.push({
        dom_index: index,
        label: [row, number].filter(Boolean).join('') || String(identity),
        row: row || null,
        number: number ? String(number) : null,
        category: node.getAttr('category') || node.getAttr('className') || null,
        available,
        price,
        evidence: fill ? ('fill:' + fill) : (explicitAvailable !== undefined ? ('available:' + explicitAvailable) : 'identity-without-availability'),
      });
    });
  }
  const bodyText = document.body ? textOf(document.body).slice(0, 500) : '';
  const movieTitleEl = document.querySelector('#movie-title, h1');
  const movieTitleText = movieTitleEl && visible(movieTitleEl) ? textOf(movieTitleEl) : '';
  const urlPath = (window.location && window.location.pathname) ? window.location.pathname : '';
  const cityMatch = urlPath.match(/\/explore\/home\/([^/?#]+)/i);
  const observedCity = cityMatch ? decodeURIComponent(cityMatch[1]).replace(/-/g, ' ') : null;
  const isMovieOrShowPage = /\/(movies|buytickets)\//i.test(urlPath) || showtimes.length > 0;
  const observedMovie = (isMovieOrShowPage && movieTitleText && !/select theatre/i.test(movieTitleText))
    ? movieTitleText.slice(0, 120)
    : null;
  const selTheatreEl = document.querySelector('[data-selected-theatre]');
  const selShowEl = document.querySelector('[data-selected-showtime]');
  const selDateEl = document.querySelector('[data-selected-date]');
  const observedTheatre = selTheatreEl ? (selTheatreEl.getAttribute('data-selected-theatre') || textOf(selTheatreEl) || null) : null;
  const observedShowTime = selShowEl ? (selShowEl.getAttribute('data-selected-showtime') || textOf(selShowEl) || null) : null;
  const observedDate = selDateEl ? (selDateEl.getAttribute('data-selected-date') || textOf(selDateEl) || null) : null;
  const captchaDetected = /verify you are human|captcha|access denied|checking your browser/i.test(bodyText)
    || !!document.querySelector('[class*="captcha" i], iframe[src*="captcha" i], iframe[src*="turnstile" i]');
  return {
    title: document.title || '',
    observed_city: observedCity,
    observed_movie: observedMovie,
    observed_theatre: observedTheatre,
    observed_show_time: observedShowTime,
    observed_date: observedDate,
    landmarks: {
      city_search: !!document.querySelector('input[placeholder="Search for your city"]'),
      movie_search: !!document.querySelector('input[type="search"], input[placeholder*="Search for Movies" i], div[role="button"][aria-label*="Search for Movies"]'),
      book_tickets: /book tickets/i.test(bodyText),
      showtime_count: showtimes.length,
      date_count: dates.length,
      seat_canvas: !!stage,
      food: /food\s*&\s*beverages/i.test(bodyText),
      payment: /scan qr|payment options|upi/i.test(bodyText),
      checkout: /order summary/i.test(bodyText),
      terms_gate: dialogs.some((d) => d.name === 'terms'),
      captcha: captchaDetected,
    },
    dates,
    theatres,
    showtimes,
    seats,
    dialogs,
    anonymous_seat_count: anonymousSeatCount,
    selected_dom_indexes: selectedDomIndexes,
  };
}
"""

CLICK_CANDIDATE_SCRIPT = r"""
(domIndex) => {
  if (typeof domIndex !== 'string' || !/^(showtime|seat|date|theatre)-\d+$/.test(domIndex)) {
    return false;
  }
  if (domIndex.startsWith('seat-')) {
    const stage = window.Konva && window.Konva.stages && window.Konva.stages[0];
    if (!stage || !stage.find) return false;
    const node = stage.find('Rect').find((item) => item.getAttr('dataForgeIndex') === domIndex);
    if (!node) return false;
    node.fire('click', { type: 'click', target: node, evt: {} }, true);
    return true;
  }
  const el = document.querySelector('[data-forge-index="' + domIndex + '"]');
  if (!el) return false;
  el.click();
  return true;
}
"""

DISMISS_DIALOG_SCRIPT = r"""
(dialogName) => {
  const dialogs = Array.from(document.querySelectorAll('[role="dialog"], [aria-modal="true"]'));
  const dismissWords = ['close', 'dismiss', 'not now', 'skip', 'cancel', 'no thanks', 'got it', 'accept', 'continue', 'ok', '×', 'x'];
  for (const dlg of dialogs) {
    const label = (dlg.getAttribute('aria-label') || '').toLowerCase();
    const text = (dlg.innerText || dlg.textContent || '').toLowerCase();
    if (dialogName && !label.includes(String(dialogName).toLowerCase()) && !text.includes(String(dialogName).toLowerCase())) {
      continue;
    }
    const buttons = Array.from(dlg.querySelectorAll('button, [role="button"], a'));
    for (const btn of buttons) {
      const bText = (btn.innerText || btn.textContent || btn.getAttribute('aria-label') || '').trim().toLowerCase();
      if (/pay|upi|checkout|submit/i.test(bText)) continue;
      if (dismissWords.some((w) => bText === w || bText.includes(w))) {
        btn.click();
        return true;
      }
    }
  }
  return false;
}
"""


def _new_snapshot_id() -> str:
    return uuid4().hex[:12]


def classify_stage(probe: dict[str, Any]) -> BrowserStage:
    """Classify a stage from URL and probe landmarks. Unknown stays unknown."""
    url = str(probe.get("url") or "").lower()
    landmarks = probe.get("landmarks") or {}
    if not isinstance(landmarks, dict):
        landmarks = {}

    if landmarks.get("captcha") or landmarks.get("login_wall") or landmarks.get("unsupported"):
        return BrowserStage.UNSUPPORTED
    if landmarks.get("payment") or any(token in url for token in ("/payment", "payment-options", "scan-qr")):
        return BrowserStage.PAYMENT_BOUNDARY
    if landmarks.get("checkout") or "order-summary" in url or "ordersummary" in url:
        return BrowserStage.CHECKOUT
    if landmarks.get("food") or "/food" in url:
        return BrowserStage.FOOD
    if landmarks.get("seat_canvas") or "seat-layout" in url or "/seats" in url:
        return BrowserStage.SEAT_SELECTION
    if int(landmarks.get("showtime_count") or 0) > 0 or "buytickets" in url:
        return BrowserStage.SHOWTIME_SELECTION
    if landmarks.get("book_tickets") or "/movies/" in url:
        return BrowserStage.MOVIE_DETAILS
    if landmarks.get("movie_search"):
        return BrowserStage.MOVIE_SEARCH
    if landmarks.get("city_search"):
        return BrowserStage.CITY_SELECTION
    # Path only, not the host: the same pages are served by the offline
    # fixture site under a different base URL.
    if "/explore/home" in url:
        return BrowserStage.HOMEPAGE
    if url:
        return BrowserStage.UNKNOWN
    return BrowserStage.UNKNOWN


def _candidate(snapshot_id: str, kind: str, index: int, raw: dict[str, Any]) -> Candidate | None:
    dom_index = raw.get("dom_index")
    label = raw.get("label")
    if not isinstance(dom_index, str) or not dom_index.startswith(f"{kind}-"):
        return None
    if not isinstance(label, str) or not label.strip():
        return None
    available = raw.get("available")
    if available is not None and not isinstance(available, bool):
        available = None
    price = raw.get("price")
    if not isinstance(price, (int, float)):
        price = None
    return Candidate(
        candidate_id=f"{snapshot_id}:{kind}:{index}",
        snapshot_id=snapshot_id,
        kind=kind,
        label=label.strip(),
        dom_index=dom_index,
        available=available,
        price=float(price) if price is not None else None,
        theatre_label=raw.get("theatre") if isinstance(raw.get("theatre"), str) else None,
        show_time=raw.get("time") if isinstance(raw.get("time"), str) else None,
        date_label=raw.get("date") if isinstance(raw.get("date"), str) else None,
        seat_row=raw.get("row") if isinstance(raw.get("row"), str) else None,
        seat_number=str(raw["number"]) if raw.get("number") not in (None, "") else None,
        category=raw.get("category") if isinstance(raw.get("category"), str) else None,
        evidence=raw.get("evidence") if isinstance(raw.get("evidence"), str) else None,
        selected=raw.get("selected") if isinstance(raw.get("selected"), bool) else None,
    )


def interpret_probe(probe: dict[str, Any], snapshot_id: str | None = None) -> BookingObservation:
    """Turn a probe dictionary into a typed observation. Missing facts stay unknown."""
    snapshot = snapshot_id or _new_snapshot_id()
    if not isinstance(probe, dict):
        return BookingObservation(
            snapshot_id=snapshot,
            stage=BrowserStage.UNKNOWN,
            url="",
            title="",
            observed_city=None,
            observed_movie=None,
            sufficient=False,
            insufficiency_reason="Observation probe was not a structured object.",
        )

    stage = classify_stage(probe)
    dates = []
    theatres = []
    showtimes = []
    seats = []
    for index, item in enumerate(probe.get("dates") or []):
        if isinstance(item, dict):
            candidate = _candidate(snapshot, "date", index, item)
            if candidate:
                dates.append(candidate)
    for index, item in enumerate(probe.get("theatres") or []):
        if isinstance(item, dict):
            candidate = _candidate(snapshot, "theatre", index, item)
            if candidate:
                theatres.append(candidate)
    for index, item in enumerate(probe.get("showtimes") or []):
        if isinstance(item, dict):
            candidate = _candidate(snapshot, "showtime", index, item)
            if candidate:
                showtimes.append(candidate)
    for index, item in enumerate(probe.get("seats") or []):
        if isinstance(item, dict):
            candidate = _candidate(snapshot, "seat", index, item)
            if candidate and (candidate.seat_number or candidate.dom_index):
                seats.append(candidate)

    dialogs = []
    for item in probe.get("dialogs") or []:
        if not isinstance(item, dict):
            continue
        dialogs.append(
            DialogObservation(
                name=str(item.get("name") or "dialog"),
                text_excerpt=str(item.get("text") or "")[:240],
                blocking=bool(item.get("blocking", True)),
            )
        )

    anonymous = probe.get("anonymous_seat_count") or 0
    if not isinstance(anonymous, int):
        anonymous = 0
    selected_indexes = [
        item for item in (probe.get("selected_dom_indexes") or []) if isinstance(item, str)
    ]

    reason = None
    sufficient = True
    if stage == BrowserStage.UNKNOWN:
        sufficient = False
        reason = "Browser stage is unknown. No supported BookMyShow landmark was observed."
    elif stage == BrowserStage.UNSUPPORTED:
        sufficient = False
        reason = "Browser stage is unsupported (CAPTCHA, login wall, or gated page)."
    elif stage == BrowserStage.SHOWTIME_SELECTION and not showtimes:
        sufficient = False
        reason = "Showtime stage was detected, but no selectable showtime candidates were observed."
    elif stage == BrowserStage.SEAT_SELECTION and not seats:
        sufficient = False
        if anonymous:
            reason = (
                f"{anonymous} seat shapes had no row or seat identifier. "
                "Coordinate-only seats were not turned into candidates."
            )
        else:
            reason = "Seat stage was detected, but no identified seat candidates were observed."

    url_str = str(probe.get("url") or "")
    city = probe.get("observed_city")
    if not (isinstance(city, str) and city.strip()) and "/explore/home/" in url_str.lower():
        slug = url_str.split("/explore/home/", 1)[1].strip("/").split("?")[0]
        if slug:
            city = slug.replace("-", " ")
    movie = probe.get("observed_movie")
    obs_theatre = probe.get("observed_theatre")
    obs_show = probe.get("observed_show_time")
    obs_date = probe.get("observed_date")
    return BookingObservation(
        snapshot_id=snapshot,
        stage=stage,
        url=url_str,
        title=str(probe.get("title") or ""),
        observed_city=city.strip() if isinstance(city, str) and city.strip() else None,
        observed_movie=movie.strip() if isinstance(movie, str) and movie.strip() else None,
        date_candidates=dates,
        theatre_candidates=theatres,
        showtime_candidates=showtimes,
        seat_candidates=seats,
        dialogs=dialogs,
        sufficient=sufficient,
        insufficiency_reason=reason,
        anonymous_seat_count=anonymous,
        selected_dom_indexes=selected_indexes,
        observed_theatre=obs_theatre.strip() if isinstance(obs_theatre, str) and obs_theatre.strip() else None,
        observed_show_time=obs_show.strip() if isinstance(obs_show, str) and obs_show.strip() else None,
        observed_date=obs_date.strip() if isinstance(obs_date, str) and obs_date.strip() else None,
    )


class BookMyShowObserver:
    """Collect a grounded observation through the browser Page interface."""

    async def collect(self, page: Any, probe: dict[str, Any] | None = None) -> BookingObservation:
        live = probe is None
        url = ""
        if probe is None:
            url = getattr(page, "url", None) or ""
            try:
                raw = await page.evaluate(OBSERVATION_SCRIPT)
                probe = raw if isinstance(raw, dict) else {}
            except Exception:
                probe = {}
            url = url or probe.get("url") or ""
        else:
            url = probe.get("url") or getattr(page, "url", None) or ""
        title = str(probe.get("title") or "")
        if live and not title:
            try:
                title = await page.title()
            except BROWSER_ERRORS as exc:
                logger.debug("collect: optional step skipped: %s", exc)
        merged = dict(probe)
        merged["url"] = url
        merged["title"] = title
        return interpret_probe(merged)
