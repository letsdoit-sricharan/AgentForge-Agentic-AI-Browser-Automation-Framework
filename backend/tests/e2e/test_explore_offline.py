"""M5: the BookMyShow explore workflow, end to end, against the offline fixture site.

Real headless Chromium, the real plugin steps, the real job runner and the
production browser executor, pointed at the local fixture site through
``settings.BOOKMYSHOW_BASE_URL``. No internet: the conftest network guard
covers this process, and the fixture pages reference nothing outside the
local server (checked below).

The full-workflow tests take ~15 s each because the plugin's page objects
wait on fixed polling deadlines; the page-level tests are fast.
"""

from __future__ import annotations

import re
from datetime import date, timedelta

import pytest

from app.core.config import settings
from app.jobs.runner import JobRunner, recover_interrupted_jobs
from app.jobs.states import JobState
from app.jobs.store import JobStore
from app.plugins.bookmyshow.observation.collector import BookMyShowObserver, classify_stage
from app.plugins.bookmyshow.state.booking_state import BrowserStage
from tests.fixture_site import FixtureSite, data
from tests.fixture_site.server import STATIC_DIR, buytickets_path, seat_layout_path

TODAY = date.today()
TOMORROW = TODAY + timedelta(days=1)
MOVIE = data.MOVIES[0]  # "Starfall: Part Two", rated UA13+ (shows the rating sheet)
STAR = data.theatre_by_code("STAR")
SESSION = data.session_id(STAR, TOMORROW, "07:30 PM")

# The one request that is fully determined on the fixture site: Starlight at
# 7:30 PM tomorrow, and the only two free recliners in every show.
BOOKING = {
    "city": "Chennai",
    "movie": MOVIE.title,
    "show_date": TOMORROW.isoformat(),
    "preferred_time": "07:30 PM",
    "preferred_theatre": "Starlight",
    "seat_preference": "recliner",
    "ticket_count": 2,
    "dry_run": True,
}

CONTACT_STEP_INDEX = 9  # open_homepage ... skip_food are 0-8; contact_details is 9


@pytest.fixture(scope="module")
def site():
    with FixtureSite(today=TODAY) as running:
        yield running


@pytest.fixture
def on_fixture_site(site, monkeypatch):
    monkeypatch.setattr(settings, "BOOKMYSHOW_BASE_URL", site.url)
    monkeypatch.setattr(settings, "HEADLESS", True)
    site.requests.clear()
    return site


@pytest.fixture
async def page():
    from app.browser_engine.implementations.playwright.playwright_adapter import PlaywrightAdapter
    from app.browser_engine.implementations.playwright.playwright_browser import PlaywrightBrowser
    from app.browser_engine.models.browser_options import BrowserOptions

    browser = PlaywrightBrowser(PlaywrightAdapter())
    await browser.launch(BrowserOptions(headless=True))
    try:
        session = await browser.new_session()
        yield await session.new_page()
    finally:
        await browser.close()


def _executor():
    from app.api.endpoints import bookings

    return bookings._execute_in_browser


def _booking_state(job) -> dict:
    return ((job.result or {}).get("data") or {}).get("booking_state") or {}


# ---------------------------------------------------------------------------
# The fixture site itself
# ---------------------------------------------------------------------------
_ALLOWED_EXTERNAL = {"http://www.w3.org/2000/svg"}  # an SVG namespace, not a request


def test_fixture_site_references_nothing_external(site):
    pages = [
        "/",
        "/explore/home/chennai",
        f"/movies/chennai/{MOVIE.slug}/{MOVIE.code}",
        buytickets_path(MOVIE, "chennai", TOMORROW),
        seat_layout_path(MOVIE, SESSION),
    ]
    texts = [site.route(p)[2] for p in pages]
    texts += [f.read_text("utf-8") for f in STATIC_DIR.iterdir()]
    for text in texts:
        found = set(re.findall(r"""(?:https?:)?//[\w.-]+\.[a-z]{2,}[^\s"')]*""", text)) - _ALLOWED_EXTERNAL
        assert not found, found


@pytest.mark.parametrize(
    "path",
    [
        "/explore/home/atlantis",
        f"/movies/chennai/wrong-slug/{MOVIE.code}",
        buytickets_path(MOVIE, "chennai", TODAY + timedelta(days=data.DAYS_SHOWN)),
        f"/seat-layout/{MOVIE.code}/STAR-20260101-0815PM",
        "/static/../server.py",
        "/payment",
    ],
)
def test_unknown_pages_are_404(site, path):
    assert site.route(path)[0] == 404


def test_today_lists_fewer_shows_than_tomorrow():
    # The date step detects the listing refresh by a change in the show count.
    def count(day):
        return sum(len(v["shows"]) for v in data.schedule(TODAY, day))

    assert count(TODAY) != count(TOMORROW)


# ---------------------------------------------------------------------------
# Base URL from config
# ---------------------------------------------------------------------------
def test_stage_classification_does_not_depend_on_the_host():
    probe = {"url": "http://127.0.0.1:8765/explore/home/chennai", "landmarks": {}}
    assert classify_stage(probe) == BrowserStage.HOMEPAGE


def test_homepage_url_comes_from_settings(monkeypatch):
    from app.plugins.bookmyshow.pages.home_page import HomePage

    monkeypatch.setattr(settings, "BOOKMYSHOW_BASE_URL", "http://127.0.0.1:9999/")
    assert HomePage.url.fget(None) == "http://127.0.0.1:9999"


def test_observation_without_city_keeps_the_observed_city():
    from app.plugins.bookmyshow.observation.collector import interpret_probe
    from app.plugins.bookmyshow.models.booking_request import BookingRequest
    from app.plugins.bookmyshow.state.booking_state import BookingState, constraints_from_request

    request = BookingRequest(city="Chennai", movie=MOVIE.title, show_date=TOMORROW)
    state = BookingState(stage=BrowserStage.UNKNOWN, goal_summary="", constraints=constraints_from_request(request))
    state.apply_observation(interpret_probe({"url": "http://h/explore/home/chennai", "landmarks": {}}))
    state.apply_observation(interpret_probe({"url": "http://h/seat-layout/x", "landmarks": {"seat_canvas": True}}))
    assert state.observed_city == "chennai"
    state.apply_observation(interpret_probe({"url": "http://h/explore/home/mumbai", "landmarks": {}}))
    assert state.observed_city == "mumbai"


# ---------------------------------------------------------------------------
# Page-level: what the plugin observes on each fixture page
# ---------------------------------------------------------------------------
async def test_showtimes_page_observation(site, page):
    await page.goto(site.url + buytickets_path(MOVIE, "chennai", TOMORROW))
    obs = await BookMyShowObserver().collect(page)

    assert obs.stage == BrowserStage.SHOWTIME_SELECTION and obs.sufficient
    assert obs.observed_movie == MOVIE.title
    assert [d.label for d in obs.date_candidates] == [d.isoformat() for d in data.show_days(TODAY)]
    assert [t.label for t in obs.theatre_candidates] == [t.name for t in data.THEATRES]

    shows = {(s.theatre_label, s.show_time): s.available for s in obs.showtime_candidates}
    expected = {
        (t.name, time): time not in t.sold_out
        for t in data.THEATRES
        for time in data.times_for(t, TODAY, TOMORROW)
    }
    assert shows == expected
    assert shows[("Galaxy Cinemas: Marina Mall", "07:30 PM")] is False  # sold out


async def test_seat_layout_observation_after_ticket_count(site, page):
    from app.plugin_framework.workflow.workflow_context import WorkflowContext
    from app.plugins.bookmyshow.pages.seat_page import SeatPage

    await page.goto(site.url + seat_layout_path(MOVIE, SESSION))
    seat_page = SeatPage(WorkflowContext(plugin_context=None, page=page, session=None))
    assert await seat_page.wait_for_canvas(timeout_sec=10, ticket_count=2)

    obs = await BookMyShowObserver().collect(page)
    assert obs.stage == BrowserStage.SEAT_SELECTION and obs.sufficient
    assert not obs.dialogs  # the ticket-count popup is gone
    assert obs.observed_theatre == STAR.name and obs.observed_show_time == "07:30 PM"

    seats = {s.label: s for s in obs.seat_candidates}
    expected = {s["id"]: not s["sold"] for s in data.seat_map(SESSION)}
    assert {label: s.available for label, s in seats.items()} == expected
    recliners = sorted(label for label, s in seats.items() if s.category == "RECLINER" and s.available)
    assert recliners == ["L5", "L6"]
    assert obs.selected_dom_indexes == []


# ---------------------------------------------------------------------------
# The whole explore workflow
# ---------------------------------------------------------------------------
async def test_full_explore_workflow_runs_offline(on_fixture_site, job_store):
    job_store.create("e2e-1", input=BOOKING, dry_run=True, plugin="bookmyshow", workflow="booking_workflow")

    job = await JobRunner(job_store, _executor()).run("e2e-1")

    assert job.state == JobState.COMPLETED, job.errors
    data_out = job.result["data"]
    assert data_out["stopped_before_payment"] is True
    assert data_out["blocked_step"] == "contact_details"
    assert data_out["needs_approval"] is False  # dry run: nothing to approve

    state = _booking_state(job)
    assert state["observed_city"].lower() == "chennai"  # kept through pages that don't show it
    assert state["observed_movie"] == MOVIE.title
    assert state["selected_date"]["label"] == TOMORROW.isoformat()
    assert state["selected_theatre"]["label"] == STAR.name
    assert state["selected_show"]["label"] == "07:30 PM"
    assert [s["label"] for s in state["selected_seats"]] == ["L5", "L6"]
    assert all(s["verified"] for s in state["selected_seats"])
    assert state["payment_boundary_reached"] is True  # the gate, not the site
    assert state["failure"] is None

    # Checkpoint: the next step is the irreversible one, on the seat page.
    assert job.next_step == CONTACT_STEP_INDEX
    assert job.page_url == on_fixture_site.url + seat_layout_path(MOVIE, SESSION)

    # The browser went through exactly these pages, and nothing past seats.
    assert on_fixture_site.page_requests() == [
        "/",
        "/explore/home/chennai",
        f"/movies/chennai/{MOVIE.slug}/{MOVIE.code}",
        buytickets_path(MOVIE, "chennai", TODAY),  # Book tickets lands on today
    ]
    assert on_fixture_site.requests.count(f"/api/seat-layout/{SESSION}.json") == 1


class ServerKilled(BaseException):
    """Stands in for the process dying mid-step: nothing in the app catches it."""


async def test_restart_resumes_on_the_restored_page(on_fixture_site, tmp_path, monkeypatch):
    from app.plugins.bookmyshow.steps.choose_seats import ChooseSeatsStep

    db = f"sqlite:///{(tmp_path / 'jobs.db').as_posix()}"
    store = JobStore(db)
    store.create("e2e-2", input=BOOKING, dry_run=True, plugin="bookmyshow", workflow="booking_workflow")

    async def die(self, context):
        raise ServerKilled()

    with monkeypatch.context() as patch:
        patch.setattr(ChooseSeatsStep, "perform", die)
        with pytest.raises(ServerKilled):
            await JobRunner(store, _executor()).run("e2e-2")
    store.dispose()

    # "New process": a fresh store on the same database file.
    store = JobStore(db)
    try:
        interrupted = store.require("e2e-2")
        assert interrupted.state == JobState.RUNNING
        assert interrupted.current_step == "choose_seats"
        assert interrupted.next_step == 7
        seat_url = on_fixture_site.url + seat_layout_path(MOVIE, SESSION)
        assert interrupted.page_url == seat_url

        assert recover_interrupted_jobs(store) == ["e2e-2"]
        on_fixture_site.requests.clear()
        job = await JobRunner(store, _executor()).run("e2e-2")
    finally:
        store.dispose()

    assert job.state == JobState.COMPLETED, job.errors
    # The resumed run opened the saved seat page directly: no homepage, no search.
    assert on_fixture_site.page_requests() == [seat_layout_path(MOVIE, SESSION)]
    state = _booking_state(job)
    assert state["selected_show"]["label"] == "07:30 PM"  # restored from the checkpoint
    assert [s["label"] for s in state["selected_seats"]] == ["L5", "L6"]
    assert job.next_step == CONTACT_STEP_INDEX


@pytest.mark.xfail(
    strict=True,
    reason=(
        "M7: seat policy refuses any map with more free seats than tickets "
        "(AMBIGUOUS) instead of choosing the best adjacent block"
    ),
)
async def test_request_without_seat_preference_picks_seats(on_fixture_site, job_store):
    booking = {**BOOKING, "seat_preference": None}
    job_store.create("e2e-3", input=booking, dry_run=True, plugin="bookmyshow", workflow="booking_workflow")

    job = await JobRunner(job_store, _executor()).run("e2e-3")

    assert job.state == JobState.COMPLETED, job.errors
