"""M6: explore / commit split, without a browser.

The options built from observations, the seat-map summary, the rules for a
committable choice, exact-seat selection, the two workflows' shape and input
checks, and the HTTP API that joins them.
"""

from __future__ import annotations

from datetime import date, timedelta

import pytest

from app.jobs.states import JobState
from app.plugin_framework.workflow.workflow_context import WorkflowContext
from app.plugins.bookmyshow.explore.options import (
    ChoiceError,
    adjacent_runs,
    inspection_order,
    option_id,
    show_options,
    summarize_seat_map,
    validate_choice,
)
from app.plugins.bookmyshow.models.booking_request import BookingRequest
from app.plugins.bookmyshow.plugin import BookMyShowPlugin
from app.plugins.bookmyshow.selection.policy import SelectionStatus, select_named_seats
from app.plugins.bookmyshow.state.booking_state import (
    BookingObservation,
    BrowserStage,
    Candidate,
    constraints_from_request,
)
from app.plugins.bookmyshow.workflows.booking_workflow import _is_irreversible
from app.plugins.bookmyshow.workflows.explore_commit import CommitWorkflow, ExploreWorkflow

DAY = (date.today() + timedelta(days=1)).isoformat()


def _request(**overrides) -> BookingRequest:
    fields = {"city": "Chennai", "movie": "Starfall", "show_date": date.fromisoformat(DAY), "ticket_count": 2}
    fields.update(overrides)
    return BookingRequest(**fields)


def show(theatre, time, available=True, index=0, price=None) -> Candidate:
    return Candidate(
        candidate_id=f"s{index}",
        snapshot_id="snap",
        kind="showtime",
        label=time or "",
        dom_index=f"showtime-{index}",
        available=available,
        price=price,
        theatre_label=theatre,
        show_time=time,
    )


def seat(label, available=True, category="EXECUTIVE", price=180.0, index=None) -> Candidate:
    row, number = label[0], label[1:]
    return Candidate(
        candidate_id=label,
        snapshot_id="snap",
        kind="seat",
        label=label,
        dom_index=f"seat-{index if index is not None else label}",
        available=available,
        price=price,
        seat_row=row,
        seat_number=number,
        category=category,
    )


def observation(stage=BrowserStage.SEAT_SELECTION, shows=(), seats=(), **extra) -> BookingObservation:
    return BookingObservation(
        snapshot_id="snap",
        stage=stage,
        url="http://fixture/x",
        title="",
        observed_city=None,
        observed_movie=None,
        showtime_candidates=list(shows),
        seat_candidates=list(seats),
        sufficient=True,
        **extra,
    )


# ---------------------------------------------------------------------------
# Options from the showtimes page
# ---------------------------------------------------------------------------
def test_option_id_is_stable_across_spellings_of_the_same_show():
    assert option_id(DAY, "Starlight: Velachery", "07:30 PM") == option_id(DAY, "starlight velachery", "7:30 pm")
    assert option_id(DAY, "Starlight", "07:30 PM") != option_id(DAY, "Starlight", "07:30 AM")
    assert option_id(DAY, "Starlight", "07:30 PM") != option_id("2030-01-01", "Starlight", "07:30 PM")


def test_show_options_lists_every_show_tied_to_a_theatre_once():
    obs = observation(
        BrowserStage.SHOWTIME_SELECTION,
        shows=[
            show("Galaxy", "10:15 AM", index=0),
            show("Galaxy", "07:30 PM", available=False, index=1),
            show("Starlight", "07:30 PM", index=2, price=250.0),
            show("Starlight", "07:30 PM", index=3),  # the same show twice on the page
            show(None, "09:00 PM", index=4),  # not tied to a theatre: left out
        ],
    )
    constraints = constraints_from_request(_request(preferred_theatre="Starlight", preferred_time="7:30 PM"))
    options = show_options(obs, constraints, DAY)
    assert [(o["theatre"], o["time"]) for o in options] == [
        ("Galaxy", "10:15 AM"),
        ("Galaxy", "07:30 PM"),
        ("Starlight", "07:30 PM"),
    ]
    assert [o["available"] for o in options] == [True, False, True]
    assert [o["matches_request"] for o in options] == [False, False, True]
    assert options[2]["price"] == 250.0 and options[0]["price"] is None  # never guessed
    assert all(o["seat_map"] is None and o["date"] == DAY for o in options)


def test_without_preferences_every_show_matches():
    obs = observation(BrowserStage.SHOWTIME_SELECTION, shows=[show("Galaxy", "10:15 AM")])
    assert show_options(obs, constraints_from_request(_request()), DAY)[0]["matches_request"] is True


def test_inspection_skips_sold_out_and_puts_matching_shows_first():
    options = [
        {"option_id": "a", "time": "10:15 AM", "available": True, "matches_request": False},
        {"option_id": "b", "time": "07:30 PM", "available": False, "matches_request": True},
        {"option_id": "c", "time": "11:15 PM", "available": None, "matches_request": True},
        {"option_id": "d", "time": "03:30 PM", "available": True, "matches_request": True},
    ]
    assert [o["option_id"] for o in inspection_order(options, 10)] == ["d", "c", "a"]
    assert [o["option_id"] for o in inspection_order(options, 2)] == ["d", "c"]
    assert inspection_order(options, 0) == []


# ---------------------------------------------------------------------------
# Seat map summary
# ---------------------------------------------------------------------------
def test_adjacent_runs_are_consecutive_free_seats_in_one_row():
    seats = [seat(s) for s in ("A1", "A2", "A3", "A5", "A6", "B9", "B10")]
    assert adjacent_runs(seats, 2) == [["A1", "A2", "A3"], ["A5", "A6"], ["B9", "B10"]]
    assert adjacent_runs(seats, 3) == [["A1", "A2", "A3"]]
    assert adjacent_runs([seat("A1"), seat("AX")], 1) == [["A1"]]  # unnumbered seats are left out


def test_seat_map_summary_by_category():
    obs = observation(
        seats=[
            seat("A1"),
            seat("A2"),
            seat("A3", available=False),
            seat("A4"),
            seat("L5", category="RECLINER", price=450.0),
            seat("L6", category="RECLINER", price=450.0),
            seat("L7", available=None, category="RECLINER", price=450.0),
        ],
        observed_theatre="Starlight",
        observed_show_time="07:30 PM",
    )
    summary = summarize_seat_map(obs, 2, "http://fixture/seat-layout/x")
    assert summary["seat_layout_url"] == "http://fixture/seat-layout/x"
    assert summary["free_seats"] == ["A1", "A2", "A4", "L5", "L6"]  # unknown availability is not free
    by_name = {c["name"]: c for c in summary["categories"]}
    assert by_name["EXECUTIVE"] == {
        "name": "EXECUTIVE", "price": 180.0, "total": 4, "free": 3, "adjacent_runs": [["A1", "A2"]],
    }
    assert by_name["RECLINER"]["free"] == 2 and by_name["RECLINER"]["adjacent_runs"] == [["L5", "L6"]]
    assert summary["observed_theatre"] == "Starlight" and summary["ticket_count"] == 2


# ---------------------------------------------------------------------------
# What can be committed
# ---------------------------------------------------------------------------
def _explored():
    inspected = {
        "option_id": "star730",
        "theatre": "Starlight",
        "time": "07:30 PM",
        "date": DAY,
        "available": True,
        "seat_map": {"seat_layout_url": "http://fixture/seat", "ticket_count": 2, "free_seats": ["L5", "L6", "A1"]},
    }
    not_inspected = {**inspected, "option_id": "star1115", "time": "11:15 PM", "seat_map": None}
    sold_out = {**inspected, "option_id": "gal730", "theatre": "Galaxy", "available": False}
    return [inspected, not_inspected, sold_out]


def test_a_valid_choice_returns_the_option():
    assert validate_choice(_explored(), "star730", ["L5", "L6"], 2)["option_id"] == "star730"


@pytest.mark.parametrize(
    "option, seats, count, message",
    [
        (None, ["L5", "L6"], 2, "No option was chosen"),
        ("nope", ["L5", "L6"], 2, "not one of the explored options"),
        ("gal730", ["L5", "L6"], 2, "sold out"),
        ("star1115", ["L5", "L6"], 2, "seat map was not explored"),
        ("star730", ["L5"], 2, "exactly 2 seat"),
        ("star730", ["L5", "L5"], 2, "chosen twice"),
        ("star730", ["L5", "B2"], 2, "Not free when explored: B2"),
        ("star730", ["L5", "L6", "A1"], 3, "explored for 2 ticket"),
    ],
)
def test_choices_that_cannot_be_committed(option, seats, count, message):
    with pytest.raises(ChoiceError, match=message):
        validate_choice(_explored(), option, seats, count)


# ---------------------------------------------------------------------------
# Exact-seat selection on the live map
# ---------------------------------------------------------------------------
_CONSTRAINTS = constraints_from_request(_request())
_MAP = [seat("A1", index=0), seat("A2", index=1), seat("A3", available=False, index=2), seat("L5", index=3)]


def test_named_seats_are_selected_exactly():
    decision = select_named_seats(observation(seats=_MAP), ["L5", "A1"], _CONSTRAINTS)
    assert decision.status is SelectionStatus.SELECTED
    assert [c.label for c in decision.candidates] == ["L5", "A1"]


@pytest.mark.parametrize(
    "labels, status, message",
    [
        (["A1", "A3"], SelectionStatus.UNAVAILABLE, "no longer free: A3. Other seats were not substituted"),
        (["A1", "Z9"], SelectionStatus.NO_CANDIDATES, "Z9"),
        (["A1"], SelectionStatus.INVALID, "ticket count 2"),
        (["A1", "A1"], SelectionStatus.INVALID, "ticket count 2"),
    ],
)
def test_named_seats_are_never_substituted(labels, status, message):
    decision = select_named_seats(observation(seats=_MAP), labels, _CONSTRAINTS)
    assert decision.status is status and message in decision.reason
    assert not decision.candidates


def test_named_seats_need_the_seat_stage_and_an_unambiguous_label():
    wrong_stage = select_named_seats(
        observation(BrowserStage.SHOWTIME_SELECTION, seats=_MAP), ["A1", "A2"], _CONSTRAINTS
    )
    assert wrong_stage.status is SelectionStatus.INSUFFICIENT_OBSERVATION
    twice = select_named_seats(
        observation(seats=[*_MAP, seat("A1", index=9)]), ["A1", "A2"], _CONSTRAINTS
    )
    assert twice.status is SelectionStatus.NO_CANDIDATES


# ---------------------------------------------------------------------------
# The two workflows
# ---------------------------------------------------------------------------
def test_explore_has_no_irreversible_step_and_never_touches_seats():
    names = [s.name for s in ExploreWorkflow().steps]
    assert names[-1] == "collect_options"
    assert not any(_is_irreversible(s) for s in ExploreWorkflow().steps)
    assert "choose_seats" not in names and "choose_show" not in names


def test_commit_starts_at_the_chosen_show_and_keeps_contact_behind_the_gate():
    steps = CommitWorkflow().steps
    assert [s.name for s in steps] == [
        "open_chosen_show", "choose_seats", "skip_food", "contact_details", "verify_booking",
    ]
    assert [s.name for s in steps if _is_irreversible(s)] == ["contact_details", "verify_booking"]


def test_plugin_registers_all_three_workflows():
    assert set(BookMyShowPlugin().workflows) == {"booking_workflow", "explore_workflow", "commit_workflow"}


class _NoPage:
    """Any use of the page fails the test: the commit must refuse before a step runs."""

    def __getattr__(self, name):
        raise AssertionError(f"commit touched the page ({name}) without a chosen option")


def _commit_context(**input_data) -> WorkflowContext:
    return WorkflowContext(
        plugin_context=None,
        page=_NoPage(),
        session=None,
        input_data={"booking_request": _request(), "request_id": "t", **input_data},
        state={},
    )


OPTION = {"option_id": "star730", "seat_map": {"seat_layout_url": "http://fixture/seat"}}


@pytest.mark.parametrize(
    "input_data, message",
    [
        ({}, "needs a chosen option"),
        ({"chosen_option": {"seat_map": {"seat_layout_url": "x"}}}, "needs a chosen option"),
        ({"chosen_option": {**OPTION, "seat_map": None}, "chosen_seats": ["L5", "L6"]}, "no explored seat map"),
        ({"chosen_option": OPTION}, "one chosen seat per ticket"),
        ({"chosen_option": OPTION, "chosen_seats": ["L5"]}, "one chosen seat per ticket"),
    ],
)
async def test_commit_cannot_start_without_a_chosen_option_and_seats(input_data, message):
    result = await CommitWorkflow().execute(_commit_context(**input_data))
    assert result.success is False and message in result.message


# ---------------------------------------------------------------------------
# HTTP API
# ---------------------------------------------------------------------------
EXPLORE = {"city": "Chennai", "movie": "Starfall", "show_date": DAY, "ticket_count": 2}


@pytest.fixture
def api(monkeypatch):
    from fastapi.testclient import TestClient

    from app.api.endpoints import bookings
    from app.main import app

    started: list[str] = []

    async def fake_run_job(request_id):
        started.append(request_id)

    monkeypatch.setattr(bookings, "_run_job", fake_run_job)
    with TestClient(app) as client:
        client.started = started
        yield client


def _finish_explore(job_store, rid, options):
    job_store.transition(rid, JobState.RUNNING, reason="test")
    job_store.transition(
        rid, JobState.COMPLETED, reason="test", result={"success": True, "data": {"options": options}}
    )


def test_explore_is_queued_as_a_read_only_job(api, job_store):
    resp = api.post("/api/bookings/explore", json={**EXPLORE, "dry_run": False, "max_seat_maps": 2})
    assert resp.status_code == 202
    job = job_store.get(resp.json()["request_id"])
    assert job.workflow == "explore_workflow" and job.dry_run is True  # dry_run in the body is ignored
    assert job.input["max_seat_maps"] == 2
    assert api.started == [job.id]
    assert api.post("/api/bookings/explore", json={**EXPLORE, "max_seat_maps": 11}).status_code == 422


def test_options_exist_only_for_a_completed_explore(api, job_store):
    rid = api.post("/api/bookings/explore", json=EXPLORE).json()["request_id"]
    assert api.get(f"/api/bookings/{rid}/options").status_code == 409
    _finish_explore(job_store, rid, _explored())
    body = api.get(f"/api/bookings/{rid}/options").json()
    assert [o["option_id"] for o in body["options"]] == ["star730", "star1115", "gal730"]
    assert body["request"]["city"] == "Chennai"

    booking = api.post("/api/bookings/", json=EXPLORE).json()["request_id"]
    assert api.get(f"/api/bookings/{booking}/options").status_code == 409
    assert api.get("/api/bookings/missing/options").status_code == 404


def test_commit_creates_a_job_from_the_stored_option(api, job_store):
    rid = api.post("/api/bookings/explore", json=EXPLORE).json()["request_id"]
    _finish_explore(job_store, rid, _explored())
    forged = {"seat_map": {"seat_layout_url": "http://elsewhere/pay"}}
    resp = api.post(
        f"/api/bookings/{rid}/commit",
        json={"option_id": "star730", "seats": ["L5", "L6"], "chosen_option": forged},
    )
    assert resp.status_code == 202
    job = job_store.get(resp.json()["request_id"])
    assert job.workflow == "commit_workflow" and job.dry_run is True
    assert job.input["chosen_option"] == _explored()[0]  # from the explore result, not the body
    assert job.input["chosen_seats"] == ["L5", "L6"] and job.input["explore_job_id"] == rid
    assert job.input["ticket_count"] == 2 and "max_seat_maps" not in job.input
    assert api.started[-1] == job.id


def test_commit_refuses_what_cannot_be_committed(api, job_store):
    rid = api.post("/api/bookings/explore", json=EXPLORE).json()["request_id"]
    choice = {"option_id": "star730", "seats": ["L5", "L6"]}
    assert api.post(f"/api/bookings/{rid}/commit", json=choice).status_code == 409  # not explored yet
    _finish_explore(job_store, rid, _explored())
    for bad in (
        {"option_id": "nope", "seats": ["L5", "L6"]},
        {"option_id": "gal730", "seats": ["L5", "L6"]},
        {"option_id": "star1115", "seats": ["L5", "L6"]},
        {"option_id": "star730", "seats": ["L5", "B2"]},
        {"option_id": "star730", "seats": ["L5"]},
    ):
        resp = api.post(f"/api/bookings/{rid}/commit", json=bad)
        assert resp.status_code == 422, bad
    assert api.post(f"/api/bookings/{rid}/commit", json={"seats": ["L5", "L6"]}).status_code == 422
    assert api.post("/api/bookings/missing/commit", json=choice).status_code == 404
    jobs = [j.workflow for j in job_store.list_jobs()]
    assert "commit_workflow" not in jobs
