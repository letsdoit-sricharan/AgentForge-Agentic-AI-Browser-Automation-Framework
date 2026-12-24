"""M9 over HTTP: POST /understand runs the clarification exchange statelessly
(the client sends back the draft and the question's slot), and its finished
request is accepted by POST /explore as is."""

from __future__ import annotations

import pytest

TODAY = "2026-12-23"


@pytest.fixture
def api(monkeypatch):
    from fastapi.testclient import TestClient

    from app.api.endpoints import bookings
    from app.main import app

    async def fake_run_job(request_id):
        return None

    monkeypatch.setattr(bookings, "_run_job", fake_run_job)
    with TestClient(app) as client:
        yield client


def turn(api, message, previous=None):
    body = {"message": message, "today": TODAY}
    if previous:
        body["draft"] = previous["draft"]
        body["expecting"] = previous["question"]["slot"]
    response = api.post("/api/bookings/understand", json=body)
    assert response.status_code == 200, response.text
    return response.json()


def test_a_conversation_ends_in_an_explore_request(api, job_store):
    first = turn(api, "Starfall tonight around 9 pm, prefer PVR")
    assert first["status"] == "needs_input"
    assert first["question"] == {"slot": "city", "text": "Which city should I look for Starfall in?", "choices": []}
    assert first["request"] is None
    assert first["source"] == "rules"

    second = turn(api, "chenai", first)
    assert second["question"]["slot"] == "ticket_count"

    third = turn(api, "two", second)
    assert third["status"] == "complete"
    assert third["question"] is None
    request = third["request"]
    assert request == {
        "city": "Chennai", "movie": "Starfall", "show_date": TODAY, "ticket_count": 2,
        "preferred_time": "09:00 PM", "time_hardness": "soft",
        "preferred_theatre": "PVR", "theatre_hardness": "soft",
        "max_seat_maps": 3,
    }

    queued = api.post("/api/bookings/explore", json=request)
    assert queued.status_code == 202, queued.text
    job = job_store.get(queued.json()["request_id"])
    assert job.input["time_hardness"] == "soft"
    assert job.input["theatre_hardness"] == "soft"


def test_choices_are_returned_and_can_be_picked_by_number(api):
    first = turn(api, "2 tickets for Dune in Pune next friday")
    assert first["question"]["slot"] == "show_date"
    assert [c["value"] for c in first["question"]["choices"]] == ["2026-12-25", "2027-01-01"]
    second = turn(api, "1", first)
    assert second["status"] == "complete"
    assert second["request"]["show_date"] == "2026-12-25"


def test_a_window_the_explore_api_would_reject_is_a_422(api):
    # "after 10 pm" and "before 8 pm" contradict each other.
    response = api.post(
        "/api/bookings/understand",
        json={"message": "2 tickets for Dune in Pune tomorrow after 10 pm before 8 pm", "today": TODAY},
    )
    assert response.status_code == 422
    assert "earliest_time is after latest_time" in response.text


def test_bad_input_is_rejected(api):
    assert api.post("/api/bookings/understand", json={"message": ""}).status_code == 422
    assert api.post("/api/bookings/understand", json={"message": "x" * 1001}).status_code == 422


def test_parse_prompt_still_returns_booking_input_when_complete(api):
    response = api.post("/api/bookings/parse-prompt", json={"prompt": "Book 2 tickets for Dune in Mumbai on 2027-01-02"})
    body = response.json()
    assert body["status"] == "complete"
    assert body["booking_input"]["city"] == "Mumbai"
    assert body["booking_input"]["dry_run"] is True


def test_soft_preferences_reach_the_workflow_constraints():
    from app.api.endpoints.bookings import BookingInput
    from app.plugins.bookmyshow.models.request_fields import booking_request_from_fields as _booking_request
    from app.plugins.bookmyshow.state.booking_state import Hardness, constraints_from_request

    fields = {"city": "Chennai", "movie": "Starfall", "show_date": TODAY, "ticket_count": 2,
              "preferred_time": "09:00 PM", "preferred_theatre": "PVR"}
    soft = constraints_from_request(_booking_request(BookingInput(**fields, time_hardness="soft", theatre_hardness="soft")))
    assert (soft.show_time.hardness, soft.theatre.hardness) == (Hardness.SOFT, Hardness.SOFT)
    hard = constraints_from_request(_booking_request(BookingInput(**fields)))
    assert (hard.show_time.hardness, hard.theatre.hardness) == (Hardness.HARD, Hardness.HARD)
