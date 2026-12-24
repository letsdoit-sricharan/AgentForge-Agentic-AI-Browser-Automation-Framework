"""M7: a request the page cannot settle asks; one it cannot meet is explained.

Real headless Chromium against the offline fixture site, through the job
runner and the production executor, as in production.
"""

from __future__ import annotations

from datetime import date, timedelta

from app.jobs.runner import JobRunner, answer_job
from app.jobs.states import JobState
from tests.fixture_site import data
from tests.fixture_site.server import buytickets_path

TOMORROW = date.today() + timedelta(days=1)
MOVIE = data.MOVIES[0]
STAR = data.theatre_by_code("STAR")
CONTACT_STEP_INDEX = 9

REQUEST = {
    "city": "Chennai",
    "movie": MOVIE.title,
    "show_date": TOMORROW.isoformat(),
    "seat_preference": "recliner",
    "ticket_count": 2,
    "dry_run": True,
}


def _executor():
    from app.api.plugin_runtime import execute_job_in_browser

    return execute_job_in_browser


def _data(job) -> dict:
    return (job.result or {}).get("data") or {}


async def test_no_theatre_or_time_asks_twice_then_books_the_answers(on_fixture_site, job_store):
    job_store.create("ask-1", input=REQUEST, dry_run=True, plugin="bookmyshow", workflow="booking_workflow")
    runner = JobRunner(job_store, _executor())

    job = await runner.run("ask-1")
    assert job.state == JobState.AWAITING_INPUT, job.errors
    assert job.waiting_step == "choose_theatre"
    assert _data(job)["choices"] == [t.name for t in data.THEATRES]
    assert "1. Galaxy Cinemas: Marina Mall" in job.question
    assert not any("seat-layout" in p for p in on_fixture_site.requests)

    answer_job(job_store, "ask-1", "Starlight")
    job = await runner.run("ask-1")
    assert job.state == JobState.AWAITING_INPUT, job.errors
    assert job.waiting_step == "choose_show"
    assert _data(job)["choices"] == [f"{STAR.name}, {time}" for time in STAR.times]

    answer_job(job_store, "ask-1", "3")  # 07:30 PM
    on_fixture_site.requests.clear()
    job = await runner.run("ask-1")
    assert job.state == JobState.COMPLETED, job.errors
    state = _data(job)["booking_state"]
    assert state["selected_theatre"]["label"] == STAR.name
    assert state["selected_show"]["label"] == "07:30 PM"
    assert [s["label"] for s in state["selected_seats"]] == ["L5", "L6"]
    assert job.next_step == CONTACT_STEP_INDEX
    # The resumed run went back to the listing and on to the answered show only.
    session = data.session_id(STAR, TOMORROW, "07:30 PM")
    assert on_fixture_site.page_requests() == [buytickets_path(MOVIE, "chennai", TOMORROW)]
    seat_maps = [p for p in on_fixture_site.requests if p.startswith("/api/seat-layout/")]
    assert seat_maps == [f"/api/seat-layout/{session}.json"]


async def test_sold_out_show_is_explained_and_nothing_else_is_opened(on_fixture_site, job_store):
    request = {**REQUEST, "preferred_theatre": "Galaxy", "preferred_time": "07:30 PM"}
    job_store.create("sold-1", input=request, dry_run=True, plugin="bookmyshow", workflow="booking_workflow")

    job = await JobRunner(job_store, _executor()).run("sold-1")

    assert job.state == JobState.FAILED
    assert _data(job)["unavailable"] is True
    message = " ".join(job.errors) + " " + (job.result or {}).get("message", "")
    assert "sold out" in message and "No other show was substituted" in message
    assert "choose_theatre" in message
    assert not any("seat-layout" in p for p in on_fixture_site.requests)
    assert _data(job)["booking_state"]["consequential_action_taken"] is False


async def test_a_time_window_settles_theatre_and_show_without_asking(on_fixture_site, job_store):
    request = {**REQUEST, "latest_time": "10 AM"}  # tomorrow only Regal's 09:30 AM starts by then
    job_store.create("window-1", input=request, dry_run=True, plugin="bookmyshow", workflow="booking_workflow")

    job = await JobRunner(job_store, _executor()).run("window-1")

    assert job.state == JobState.COMPLETED, job.errors
    state = _data(job)["booking_state"]
    assert state["selected_theatre"]["label"] == data.theatre_by_code("RGAL").name
    assert state["selected_show"]["label"] == "09:30 AM"
    assert [s["label"] for s in state["selected_seats"]] == ["L5", "L6"]


async def test_a_price_limit_below_every_matching_seat_is_explained(on_fixture_site, job_store):
    request = {**REQUEST, "preferred_theatre": "Starlight", "preferred_time": "07:30 PM", "max_price": 300}
    job_store.create("price-1", input=request, dry_run=True, plugin="bookmyshow", workflow="booking_workflow")

    job = await JobRunner(job_store, _executor()).run("price-1")

    assert job.state == JobState.FAILED
    assert _data(job)["unavailable"] is True
    message = (job.result or {}).get("message", "")
    assert "choose_seats" in message
    assert "No free seat costs ₹300 or less" in message and "₹450" in message
    assert _data(job)["booking_state"]["selected_seats"] == []
