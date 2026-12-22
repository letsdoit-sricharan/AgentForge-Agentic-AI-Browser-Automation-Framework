"""M6: explore, then commit to one option, against the offline fixture site.

Real headless Chromium, the real steps and the production executor. Explore
must return the real options of the fixture site without selecting anything;
commit must start from one of them, select exactly the chosen seats and stop
at the safety gate.
"""

from __future__ import annotations

from datetime import date, timedelta

import pytest

from app.jobs.runner import JobRunner
from app.jobs.states import JobState
from tests.fixture_site import data
from tests.fixture_site.server import buytickets_path, seat_layout_path

TODAY = date.today()
TOMORROW = TODAY + timedelta(days=1)
MOVIE = data.MOVIES[0]
STAR = data.theatre_by_code("STAR")
RGAL = data.theatre_by_code("RGAL")

EXPLORE = {
    "city": "Chennai",
    "movie": MOVIE.title,
    "show_date": TOMORROW.isoformat(),
    "preferred_theatre": "Starlight",
    "preferred_time": "07:30 PM",
    "ticket_count": 2,
    "max_seat_maps": 2,
}
COMMIT_CONTACT_INDEX = 3  # open_chosen_show, choose_seats, skip_food, contact_details


def _executor():
    from app.api.endpoints import bookings

    return bookings._execute_in_browser


def _state(job) -> dict:
    return ((job.result or {}).get("data") or {}).get("booking_state") or {}


async def _explore(site, job_store, job_id="explore-1"):
    job_store.create(job_id, input=EXPLORE, dry_run=True, plugin="bookmyshow", workflow="explore_workflow")
    job = await JobRunner(job_store, _executor()).run(job_id)
    assert job.state == JobState.COMPLETED, job.errors
    return job


def _free_seats(session: str) -> set[str]:
    return {s["id"] for s in data.seat_map(session) if not s["sold"]}


async def test_explore_returns_the_real_options_and_selects_nothing(on_fixture_site, job_store):
    job = await _explore(on_fixture_site, job_store)
    options = job.result["data"]["options"]

    # Every show of the day, with the site's availability.
    expected = [
        (t.name, time, time not in t.sold_out)
        for t in data.THEATRES
        for time in data.times_for(t, TODAY, TOMORROW)
    ]
    assert [(o["theatre"], o["time"], o["available"]) for o in options] == expected
    assert all(o["date"] == TOMORROW.isoformat() for o in options)
    assert len({o["option_id"] for o in options}) == len(options)
    matching = [(o["theatre"], o["time"]) for o in options if o["matches_request"]]
    assert matching == [(STAR.name, "07:30 PM")]

    # Two seat maps: the matching show, then the earliest other bookable one
    # (listed in page order).
    inspected = [o for o in options if o["seat_map"]]
    assert [(o["theatre"], o["time"]) for o in inspected] == [(STAR.name, "07:30 PM"), (RGAL.name, "09:30 AM")]
    assert all(o["seat_map_error"] is None for o in options)
    for option in inspected:
        theatre = data.THEATRES[[t.name for t in data.THEATRES].index(option["theatre"])]
        session = data.session_id(theatre, TOMORROW, option["time"])
        seat_map = option["seat_map"]
        assert seat_map["seat_layout_url"] == on_fixture_site.url + seat_layout_path(MOVIE, session)
        assert set(seat_map["free_seats"]) == _free_seats(session)
        assert seat_map["observed_theatre"] == option["theatre"]
        assert seat_map["observed_time"] == option["time"]
        assert seat_map["observed_date"] == TOMORROW.isoformat()
        by_name = {c["name"]: c for c in seat_map["categories"]}
        assert {n: c["price"] for n, c in by_name.items()} == {"EXECUTIVE": 180, "PREMIUM": 250, "RECLINER": 450}
        assert by_name["RECLINER"]["free"] == 2 and by_name["RECLINER"]["adjacent_runs"] == [["L5", "L6"]]
        for category in by_name.values():
            for run in category["adjacent_runs"]:
                assert len(run) >= 2 and set(run) <= _free_seats(session)

    # Read-only: nothing selected, the gate never reached, no seat page left open.
    state = _state(job)
    assert state["selected_seats"] == [] and state["selected_show"] is None
    assert state["consequential_action_taken"] is False
    assert state["payment_boundary_reached"] is False
    assert "stopped_before_payment" not in job.result["data"]
    tomorrow_listing = buytickets_path(MOVIE, "chennai", TOMORROW)
    assert on_fixture_site.page_requests() == [
        "/",
        "/explore/home/chennai",
        f"/movies/chennai/{MOVIE.slug}/{MOVIE.code}",
        buytickets_path(MOVIE, "chennai", TODAY),
        tomorrow_listing,  # back to the listing after each seat map
        tomorrow_listing,
    ]


async def test_commit_from_a_chosen_option_selects_exactly_the_chosen_seats(
    on_fixture_site, job_store, monkeypatch
):
    from fastapi.testclient import TestClient

    from app.api.endpoints import bookings
    from app.main import app

    explore = await _explore(on_fixture_site, job_store)

    # The user reads the options through the API and picks two adjacent
    # EXECUTIVE seats at Starlight 7:30 PM (not the only free pair).
    queued: list[str] = []

    async def queue_only(request_id):
        queued.append(request_id)

    monkeypatch.setattr(bookings, "_run_job", queue_only)
    with TestClient(app) as client:
        options = client.get(f"/api/bookings/{explore.id}/options").json()["options"]
        option = next(o for o in options if o["matches_request"])
        executive = next(c for c in option["seat_map"]["categories"] if c["name"] == "EXECUTIVE")
        seats = executive["adjacent_runs"][-1][:2]
        resp = client.post(
            f"/api/bookings/{explore.id}/commit", json={"option_id": option["option_id"], "seats": seats}
        )
    assert resp.status_code == 202, resp.text
    commit_id = resp.json()["request_id"]
    assert queued == [commit_id]

    on_fixture_site.requests.clear()
    job = await JobRunner(job_store, _executor()).run(commit_id)

    assert job.state == JobState.COMPLETED, job.errors
    out = job.result["data"]
    assert out["blocked_step"] == "contact_details" and out["needs_approval"] is False
    assert out["option_id"] == option["option_id"] and out["chosen_seats"] == seats
    state = _state(job)
    assert [s["label"] for s in state["selected_seats"]] == seats
    assert all(s["verified"] for s in state["selected_seats"])
    assert state["selected_theatre"]["label"] == STAR.name
    assert state["selected_show"]["label"] == "07:30 PM"
    assert state["selected_date"]["label"] == TOMORROW.isoformat()
    assert job.next_step == COMMIT_CONTACT_INDEX

    # Straight to the chosen show: no homepage, no search, no listing.
    session = data.session_id(STAR, TOMORROW, "07:30 PM")
    assert on_fixture_site.page_requests() == [seat_layout_path(MOVIE, session)]


def _option(site, theatre=STAR, time="07:30 PM", seat_url_theatre=STAR) -> dict:
    session = data.session_id(seat_url_theatre, TOMORROW, time)
    return {
        "option_id": "chosen",
        "date": TOMORROW.isoformat(),
        "theatre": theatre.name,
        "time": time,
        "available": True,
        "seat_map": {"seat_layout_url": site.url + seat_layout_path(MOVIE, session), "ticket_count": 2},
    }


def _commit_job(job_store, job_id, option, seats, *, dry_run=True):
    request = {k: v for k, v in EXPLORE.items() if k != "max_seat_maps"}
    job_store.create(
        job_id,
        input={**request, "dry_run": dry_run, "chosen_option": option, "chosen_seats": seats},
        dry_run=dry_run,
        plugin="bookmyshow",
        workflow="commit_workflow",
    )


async def test_a_chosen_seat_taken_since_explore_fails_without_substitution(on_fixture_site, job_store):
    sold = sorted(
        s["id"] for s in data.seat_map(data.session_id(STAR, TOMORROW, "07:30 PM")) if s["sold"]
    )[0]
    _commit_job(job_store, "commit-taken", _option(on_fixture_site), ["L5", sold])

    job = await JobRunner(job_store, _executor()).run("commit-taken")

    assert job.state == JobState.FAILED
    assert f"no longer free: {sold}" in " ".join(job.errors)
    assert _state(job)["selected_seats"] == []
    assert job.next_step == 1  # failed at choose_seats; contact details never reached


async def test_a_seat_page_for_another_show_is_refused(on_fixture_site, job_store):
    # The option says Regal, but its seat URL is Starlight's.
    _commit_job(job_store, "commit-mismatch", _option(on_fixture_site, theatre=RGAL), ["L5", "L6"])

    job = await JobRunner(job_store, _executor()).run("commit-mismatch")

    assert job.state == JobState.FAILED
    assert "This is not the chosen show" in " ".join(job.errors)
    assert _state(job)["selected_seats"] == [] and job.next_step == 0


@pytest.mark.parametrize("approved", [False, True])
async def test_a_real_commit_still_waits_for_approval_before_contact_details(
    on_fixture_site, job_store, monkeypatch, approved
):
    from app.plugins.bookmyshow.steps.contact_details import ContactDetailsStep

    # Contact details is never actually run here: once approved, the step
    # is replaced by a stub that records that the gate let it through.
    reached: list[str] = []

    async def stub(self, context):
        reached.append(context.input_data["request_id"])

    monkeypatch.setattr(ContactDetailsStep, "perform", stub)
    _commit_job(job_store, "commit-real", _option(on_fixture_site), ["L5", "L6"], dry_run=False)
    if approved:
        job_store.update("commit-real", approved=True)

    job = await JobRunner(job_store, _executor()).run("commit-real")

    if approved:
        assert reached == ["commit-real"]
        # The fixture has no order summary, so verify_booking (also gated)
        # stops there: nothing beyond it exists to reach.
        assert job.state == JobState.FAILED and job.current_step is None
        assert "verify_booking" in " ".join(job.errors)
    else:
        assert job.state == JobState.AWAITING_APPROVAL
        assert job.waiting_step == "contact_details" and job.next_step == COMMIT_CONTACT_INDEX
        assert reached == []


# ---------------------------------------------------------------------------
# Contact details are data, not script (M6 fix in CheckoutPage)
# ---------------------------------------------------------------------------
_CONTACT_FORM = "data:text/html,<input type='email' id='email'><input type='tel' id='phone'>"


@pytest.mark.parametrize(
    "email, phone",
    [
        ("o'brien+films@example.com", "9876543210"),
        ("x@example.com'); window.injected = true; ('", "98765\\'43210"),
    ],
)
async def test_contact_details_are_filled_as_data(page, email, phone):
    from app.plugin_framework.workflow.workflow_context import WorkflowContext
    from app.plugins.bookmyshow.pages.checkout_page import CheckoutPage

    await page.goto(_CONTACT_FORM)
    checkout = CheckoutPage(WorkflowContext(plugin_context=None, page=page, session=None))

    assert await checkout.fill_contact_details(email, phone) is True
    values = await page.evaluate(
        "() => [document.querySelector('#email').value, document.querySelector('#phone').value, !!window.injected]"
    )
    assert values == [email, phone, False]
