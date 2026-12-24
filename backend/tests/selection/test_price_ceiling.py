"""M14: no ticket above the price limit, checked at choice time and on the live page.

The limit is the request's ``max_price``, never above ``MAX_TICKET_PRICE``.
"""

from __future__ import annotations

import pytest

from app.core.config import settings
from app.plugins.bookmyshow.conversation import build_commit_input
from app.plugins.bookmyshow.explore.options import ChoiceError, summarize_seat_map, validate_choice
from app.plugins.bookmyshow.selection.policy import SelectionStatus, select_named_seats
from app.plugins.bookmyshow.state.booking_state import constraints_from_request, ticket_price_limit
from app.plugins.interfaces.manifest import ChoiceRejected
from tests.selection.test_constraint_solving import row, seat, seat_map

EXPLORE = {"city": "Chennai", "movie": "Dune", "show_date": "2026-12-25", "ticket_count": 2}
MAP = seat_map(*row("A", 4, {1, 2, 3}, "EXECUTIVE", 180.0), *row("L", 6, {5, 6}, "RECLINER", 450.0))


def option(seat_map_summary) -> dict:
    return {
        "option_id": "opt-1",
        "theatre": "Starlight",
        "time": "07:30 PM",
        "available": True,
        "seat_map": seat_map_summary,
    }


EXPLORED = [option(summarize_seat_map(MAP, 2, "http://fixture.invalid/seats/1"))]


@pytest.mark.parametrize(
    ("asked", "ceiling", "limit"),
    [(None, 2000.0, 2000.0), (300, 2000.0, 300.0), (5000, 2000.0, 2000.0), ("", 900.0, 900.0)],
)
def test_the_request_can_only_lower_the_ceiling(monkeypatch, asked, ceiling, limit):
    monkeypatch.setattr(settings, "MAX_TICKET_PRICE", ceiling)
    assert ticket_price_limit(asked) == limit


def test_the_constraints_always_carry_a_limit(monkeypatch):
    monkeypatch.setattr(settings, "MAX_TICKET_PRICE", 1000.0)
    from app.plugins.bookmyshow.models.request_fields import ExploreInput

    request = ExploreInput(**EXPLORE)
    assert constraints_from_request(request).max_price == 1000.0
    request = ExploreInput(**EXPLORE, max_price=5000)
    assert constraints_from_request(request).max_price == 1000.0


def test_the_seat_map_summary_lists_free_seats_per_category():
    categories = {c["name"]: c for c in EXPLORED[0]["seat_map"]["categories"]}
    assert categories["EXECUTIVE"]["free_seats"] == ["A1", "A2", "A3"]
    assert categories["RECLINER"]["free_seats"] == ["L5", "L6"]


# ---------------------------------------------------------------- at choice
def test_a_choice_above_the_request_limit_is_rejected():
    with pytest.raises(ChoiceRejected, match=r"L5 \(₹450\), L6 \(₹450\) cost more than the limit of ₹300"):
        build_commit_input({**EXPLORE, "max_price": 300}, EXPLORED, "opt-1", ["L5", "L6"], True)
    built = build_commit_input({**EXPLORE, "max_price": 300}, EXPLORED, "opt-1", ["A1", "A2"], True)
    assert built["chosen_seats"] == ["A1", "A2"]


def test_a_choice_above_the_ceiling_is_rejected_whatever_the_request_says(monkeypatch):
    monkeypatch.setattr(settings, "MAX_TICKET_PRICE", 400.0)
    with pytest.raises(ChoiceRejected, match="limit of ₹400"):
        build_commit_input({**EXPLORE, "max_price": 1000}, EXPLORED, "opt-1", ["L5", "L6"], True)
    with pytest.raises(ChoiceRejected, match="limit of ₹400"):
        build_commit_input(EXPLORE, EXPLORED, "opt-1", ["A1", "L5"], True)


def test_a_seat_map_without_prices_per_seat_is_left_to_the_live_check():
    old = option({"seat_layout_url": "http://x", "ticket_count": 2, "free_seats": ["L5", "L6"]})
    assert validate_choice([old], "opt-1", ["L5", "L6"], 2, max_price=10.0) is old


def test_through_the_api_a_seat_above_the_limit_is_422(monkeypatch):
    from fastapi.testclient import TestClient

    from tests.auth import bearer

    from app.api.endpoints import tasks
    from app.main import app
    from tests.conversation.doubles import StubExecutor

    monkeypatch.setattr(settings, "MAX_TICKET_PRICE", 300.0)
    monkeypatch.setattr(tasks, "execute_job_in_browser", StubExecutor(options=EXPLORED))
    with TestClient(app, headers=bearer()) as api:
        task = api.post("/api/tasks", json={"plugin": "bookmyshow", "input": EXPLORE}).json()
        tid = task["request_id"]
        assert api.get(f"/api/tasks/{tid}").json()["stage"] == "CHOOSING"
        response = api.post(f"/api/tasks/{tid}/choose", json={"option_id": "opt-1", "choice": ["L5", "L6"]})
        assert response.status_code == 422 and "limit of ₹300" in response.json()["detail"]
        assert api.get(f"/api/tasks/{tid}").json()["commit_job_id"] is None


# --------------------------------------------------------- on the live page
def constraints(max_price=None):
    from app.plugins.bookmyshow.models.request_fields import ExploreInput

    return constraints_from_request(ExploreInput(**EXPLORE, max_price=max_price))


def test_the_live_page_refuses_a_seat_above_the_limit():
    decision = select_named_seats(MAP, ["L5", "L6"], constraints(300))
    assert decision.status is SelectionStatus.UNAVAILABLE and not decision.candidates
    assert "L5 (₹450), L6 (₹450) cost more than the limit of ₹300" in decision.reason
    assert select_named_seats(MAP, ["A1", "A2"], constraints(300)).status is SelectionStatus.SELECTED


def test_the_live_page_refuses_a_seat_whose_price_cannot_be_read():
    unpriced = seat_map(seat("A1", price=None), seat("A2"))
    decision = select_named_seats(unpriced, ["A1", "A2"], constraints())
    assert decision.status is SelectionStatus.UNAVAILABLE
    assert "price of seat(s) A1 cannot be read" in decision.reason


def test_a_price_that_rose_since_the_explore_is_caught_on_the_live_page(monkeypatch):
    """Explored at ₹180, now ₹450: the choice passed, the live page refuses."""
    build_commit_input({**EXPLORE, "max_price": 300}, EXPLORED, "opt-1", ["A1", "A2"], True)
    now = seat_map(*row("A", 4, {1, 2, 3}, "EXECUTIVE", 450.0))
    assert select_named_seats(now, ["A1", "A2"], constraints(300)).status is SelectionStatus.UNAVAILABLE


def test_validate_choice_names_the_limit():
    with pytest.raises(ChoiceError, match="limit of ₹200"):
        validate_choice(EXPLORED, "opt-1", ["A1", "L5"], 2, max_price=200.0)
