"""Offline fixture site for the BookMyShow plugin.

Serves synthetic pages with the same URL scheme and the same DOM hooks the
plugin relies on (placeholders, ARIA labels, ids, a Konva-style seat canvas),
from the made-up catalogue in ``data.py``. Nothing here is a copy of the
real site, and no page loads anything from outside this server.

Pages:
    /                                          home with the city popup
    /explore/home/<city>                       city home with the search modal
    /movies/<city>/<slug>/<code>               movie details + Book tickets
    /buytickets/<slug>-<city>/movie-<city>-<code>-MT/<yyyymmdd>
                                               dates, theatres, showtimes (each
                                               language version has its own code)
    /seat-layout/<code>/<session>              ticket count + seat canvas
    /api/seat-layout/<session>.json            seat data the canvas loads

Variants (``FixtureSite(variant=...)`` or ``site.variant = ...``) break the
pages the way real sites change, for the evaluation (M15):

    "popup"            a "Get notified" overlay covers the city home until
                       "Not now" is clicked
    "popup_custom"     the same overlay, closed only by "Continue browsing"
                       (no dismiss word a rule would recognise)
    "renamed_search"   the search box trigger is relabelled ("Find movies,
                       events and more"), so the plugin's selector misses it
    "down"             every page answers 503 Service Unavailable
    "coming_soon"      movie pages have no Book tickets button yet (M19)

Use it from a test with ``FixtureSite`` (a context manager), or by hand:
``python -m tests.fixture_site`` from ``backend/``.
"""

from __future__ import annotations

import html
import json
import re
import threading
from datetime import date
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlsplit

from tests.fixture_site import data

STATIC_DIR = Path(__file__).parent / "static"
SITE_NAME = "FixtureShow"

_CONTENT_TYPES = {
    ".js": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
}

_MOVIE_RE = re.compile(r"^/movies/([a-z-]+)/([a-z0-9-]+)/(ET\d{5})/?$")
_BUY_RE = re.compile(r"^/buytickets/([a-z0-9-]+)/movie-([a-z]+)-(ET\d{5})-MT/(\d{8})/?$")
_SEAT_RE = re.compile(r"^/seat-layout/(ET\d{5})/([A-Z]{4}-\d{8}-\d{4}[AP]M)/?$")
_SEAT_API_RE = re.compile(r"^/api/seat-layout/([A-Z]{4}-\d{8}-\d{4}[AP]M)\.json$")
_CITY_RE = re.compile(r"^/explore/home/([a-z-]+)/?$")

VARIANTS = ("", "popup", "popup_custom", "renamed_search", "down", "coming_soon")

_PROMO = """<div class="overlay promo" role="dialog" aria-modal="true" aria-label="Notifications"
  style="z-index:50">
  <div class="sheet">
    <p>Get notified when new movies open for booking near you.</p>
    <button type="button" onclick="this.closest('.promo').remove()">{label}</button>
  </div>
</div>"""


def _e(value: object) -> str:
    return html.escape(str(value), quote=True)


def _day_label(day: date) -> str:
    return day.strftime("%a %d %b").upper()


def buytickets_path(movie: data.Movie, city: str, day: date, language: str | None = None) -> str:
    code = data.language_code(movie, language or movie.languages[0])
    return f"/buytickets/{movie.slug}-{city}/movie-{city}-{code}-MT/{data.ymd(day)}"


def seat_layout_path(movie: data.Movie, session: str, language: str | None = None) -> str:
    code = data.language_code(movie, language or movie.languages[0])
    return f"/seat-layout/{code}/{session}"


def _page(title: str, page: str, body: str, page_data: dict | None = None) -> str:
    payload = json.dumps(page_data or {}).replace("</", "<\\/")
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>{_e(title)}</title>
<link rel="icon" href="data:,">
<link rel="stylesheet" href="/static/site.css">
<script id="page-data" type="application/json">{payload}</script>
<script src="/static/konva_shim.js"></script>
<script src="/static/site.js" defer></script>
</head>
<body data-page="{page}">
{body}
</body>
</html>
"""


def _header(city_slug: str | None, variant: str = "") -> str:
    city = data.CITIES.get(city_slug or "", "")
    city_link = (
        f'<a class="city-link" href="/explore/home/{_e(city_slug)}">{_e(city)}</a>' if city else ""
    )
    label = (
        "Find movies, events and more"
        if variant == "renamed_search"
        else "Search for Movies, Events, Plays, Sports and Activities"
    )
    search = (
        f'<div class="search-trigger" role="button" tabindex="0" aria-label="{label}">{label}</div>'
        if city
        else ""
    )
    return f"""<header id="common-header-region">
  <span class="logo">{SITE_NAME}</span>
  {search}
  {city_link}
</header>"""


def _city_icon(name: str) -> str:
    svg = (
        "<svg xmlns='http://www.w3.org/2000/svg' width='48' height='48'>"
        "<rect width='48' height='48' rx='8' fill='%23e8e8f0'/></svg>"
    )
    return f'<img alt="{_e(name)}" width="48" height="48" src="data:image/svg+xml,{svg}">'


class FixtureSite:
    """The fixture site on a local port, in a background thread."""

    def __init__(
        self, host: str = "127.0.0.1", port: int = 0, today: date | None = None, variant: str = ""
    ) -> None:
        self.today = today or date.today()
        self.variant = variant
        self.requests: list[str] = []
        site = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802 (http.server API)
                path = unquote(urlsplit(self.path).path)
                site.requests.append(path)
                status, content_type, body = site.route(path)
                encoded = body.encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(encoded)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(encoded)

            def log_message(self, format: str, *args: object) -> None:  # quiet
                pass

        self._server = ThreadingHTTPServer((host, port), Handler)
        self._server.daemon_threads = True
        self._thread: threading.Thread | None = None

    # ── lifecycle ────────────────────────────────────────────────────────

    @property
    def url(self) -> str:
        host, port = self._server.server_address[:2]
        return f"http://{host}:{port}"

    def start(self) -> FixtureSite:
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        return self

    def stop(self) -> None:
        self._server.shutdown()
        self._server.server_close()

    def __enter__(self) -> FixtureSite:
        return self.start()

    def __exit__(self, *exc: object) -> None:
        self.stop()

    def page_requests(self) -> list[str]:
        """Requested pages, without static files and seat data."""
        return [p for p in self.requests if not p.startswith(("/static/", "/api/"))]

    # ── routing ──────────────────────────────────────────────────────────

    def route(self, path: str) -> tuple[int, str, str]:
        html_type = "text/html; charset=utf-8"
        if self.variant not in VARIANTS:
            raise ValueError(f"unknown variant {self.variant!r}")
        if path.startswith("/static/"):
            return self._static(path[len("/static/"):])
        if self.variant == "down":
            return 503, html_type, _page("Service unavailable", "down", "<h1>Service unavailable</h1>")
        if path == "/":
            return 200, html_type, self.home()
        if m := _CITY_RE.match(path):
            if m.group(1) in data.CITIES:
                return 200, html_type, self.explore(m.group(1))
        elif m := _MOVIE_RE.match(path):
            movie = data.movie_by_code(m.group(3))
            if m.group(1) in data.CITIES and movie and movie.slug == m.group(2):
                return 200, html_type, self.movie(m.group(1), movie)
        elif m := _BUY_RE.match(path):
            version = data.movie_version(m.group(3))
            city = m.group(2)
            day = data.parse_ymd(m.group(4))
            if (
                version
                and city in data.CITIES
                and m.group(1) == f"{version[0].slug}-{city}"
                and day in data.show_days(self.today)
            ):
                return 200, html_type, self.buytickets(city, version[0], day, version[1])
        elif m := _SEAT_RE.match(path):
            movie = data.movie_by_code(m.group(1))
            parsed = data.parse_session(m.group(2))
            if movie and parsed:
                return 200, html_type, self.seat_layout(movie, m.group(2))
        elif m := _SEAT_API_RE.match(path):
            if data.parse_session(m.group(1)):
                return 200, "application/json", json.dumps({"seats": data.seat_map(m.group(1))})
        return 404, html_type, _page("Page not found", "missing", "<h1>Page not found</h1>")

    def _static(self, name: str) -> tuple[int, str, str]:
        file = (STATIC_DIR / name).resolve()
        if file.parent != STATIC_DIR.resolve() or not file.is_file():
            return 404, "text/plain; charset=utf-8", "not found"
        return 200, _CONTENT_TYPES.get(file.suffix, "text/plain; charset=utf-8"), file.read_text("utf-8")

    # ── pages ────────────────────────────────────────────────────────────

    def home(self) -> str:
        cities = "\n".join(
            f'<a class="city" href="/explore/home/{slug}">{_city_icon(name)}<span>{_e(name)}</span></a>'
            for slug, name in data.CITIES.items()
        )
        body = f"""{_header(None)}
<main><p class="hero">Movies, events and plays near you.</p></main>
<div class="overlay">
  <div class="city-popup" role="dialog" aria-modal="true" aria-label="Select your city">
    <input type="text" placeholder="Search for your city" autocomplete="off">
    <p class="muted">Popular Cities</p>
    <div class="city-grid">{cities}</div>
  </div>
</div>"""
        return _page(f"Movie tickets, plays and events - {SITE_NAME}", "home", body)

    def explore(self, city: str) -> str:
        cards = "\n".join(
            f'<a class="card" href="/movies/{city}/{m.slug}/{m.code}"><span>{_e(m.title)}</span>'
            f'<small>{_e(m.genres)}</small></a>'
            for m in data.MOVIES
        )
        promo = ""
        if self.variant in ("popup", "popup_custom"):
            promo = _PROMO.replace("{label}", "Not now" if self.variant == "popup" else "Continue browsing")
        body = f"""{_header(city, self.variant)}
<main>
  <p class="section-title">Recommended Movies</p>
  <div class="cards">{cards}</div>
</main>
<div class="overlay" id="search-modal" hidden>
  <div class="search-modal" role="dialog" aria-modal="true" aria-label="Search">
    <input type="text" placeholder="Search for Movies, Events, Plays, Sports and Activities" autocomplete="off">
    <div id="search-results"></div>
  </div>
</div>
{promo}"""
        movies = [
            {"title": m.title, "href": f"/movies/{city}/{m.slug}/{m.code}"} for m in data.MOVIES
        ]
        return _page(
            f"Movie tickets in {data.CITIES[city]} - {SITE_NAME}", "explore", body, {"movies": movies}
        )

    def movie(self, city: str, movie: data.Movie) -> str:
        if self.variant == "coming_soon":
            body = f"""{_header(city)}
<main class="movie">
  <h1 id="movie-title">{_e(movie.title)}</h1>
  <p>{_e(movie.runtime)} · {_e(movie.genres)} · {_e(movie.rating)}</p>
  <p class="muted">Coming soon. Bookings are not open yet.</p>
</main>"""
            return _page(f"{movie.title} - {SITE_NAME}", "movie-soon", body)
        formats = []
        for index, language in enumerate(movie.languages):
            href = _e(buytickets_path(movie, city, self.today, language))
            formats.append(f"    <p>{_e(language)}</p>")
            formats.append(f'    <a class="format" href="{href}">2D</a>')
            if index == 0:
                formats.append(f'    <a class="format" href="{href}">IMAX 2D</a>')
        format_links = "\n".join(formats)
        needs_rating_check = movie.rating != "U"
        body = f"""{_header(city)}
<main class="movie">
  <h1 id="movie-title">{_e(movie.title)}</h1>
  <p>{_e(movie.runtime)} · {_e(movie.genres)} · {_e(movie.rating)}</p>
  <button type="button" id="book-btn">Book tickets</button>
</main>
<div class="overlay" id="rating-sheet" hidden>
  <div id="bottomSheet-model-close" class="sheet" role="dialog" aria-modal="true" aria-label="Rating">
    <p>This movie is rated {_e(movie.rating)}. Viewers below the age limit need a guardian.</p>
    <div role="button" tabindex="0" id="rating-continue">Continue</div>
  </div>
</div>
<div class="overlay" id="format-sheet" hidden>
  <div class="sheet" role="dialog" aria-modal="true" aria-label="Select language and format">
{format_links}
  </div>
</div>"""
        return _page(
            f"{movie.title} - Showtimes in {data.CITIES[city]} - {SITE_NAME}",
            "movie",
            body,
            {"ratingCheck": needs_rating_check},
        )

    def buytickets(self, city: str, movie: data.Movie, day: date, language: str | None = None) -> str:
        language = language or movie.languages[0]
        code = data.language_code(movie, language)
        days = data.show_days(self.today)
        strip = "\n".join(
            f'<div class="date" id="{data.ymd(d)}" role="button" tabindex="0" '
            f'aria-selected="{"true" if d == day else "false"}">{_day_label(d)}</div>'
            for d in days
        )
        page_data = {
            "movie": {"code": code, "title": movie.title},
            "selectedDate": data.ymd(day),
            "basePath": f"/buytickets/{movie.slug}-{city}/movie-{city}-{code}-MT/",
            "seatPath": f"/seat-layout/{code}/",
            "dates": {
                data.ymd(d): {
                    "iso": d.isoformat(), "label": _day_label(d),
                    "venues": data.schedule(self.today, d, language),
                }
                for d in days
            },
        }
        body = f"""{_header(city)}
<main class="listing">
  <h1 id="movie-title">{_e(movie.title)}</h1>
  <p id="show-language">{_e(language)} · 2D</p>
  <div class="date-strip">{strip}</div>
  <div id="venues"></div>
</main>"""
        return _page(f"{movie.title} - Showtimes - {SITE_NAME}", "buytickets", body, page_data)

    def seat_layout(self, movie: data.Movie, session: str) -> str:
        return _page(
            f"{movie.title} - Select seats - {SITE_NAME}",
            "seat-layout",
            '<div id="app"></div>',
            {"show": self.show_info(movie, session)},
        )

    def show_info(self, movie: data.Movie, session: str) -> dict:
        theatre, day, time = data.parse_session(session)  # type: ignore[misc]
        return {
            "session": session,
            "movie": movie.title,
            "theatre": theatre.name,
            "time": time,
            "date": day.isoformat(),
            "dateLabel": _day_label(day),
        }


def main() -> None:  # pragma: no cover - manual use
    with FixtureSite(port=8765) as site:
        print(f"Fixture site on {site.url}  (Ctrl+C to stop)")
        print(f"Run the backend with BOOKMYSHOW_BASE_URL={site.url}")
        try:
            threading.Event().wait()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":  # pragma: no cover
    main()
