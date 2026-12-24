"""M16: payment details are refused before anything stores them."""

from __future__ import annotations

import pytest

from app.core.payment_data import REFUSAL, find_payment_data
from tests.conversation.doubles import OPTIONS
from tests.security.conftest import headers

TODAY = "2026-12-24"


@pytest.mark.parametrize(
    "text",
    [
        "pay with 4111 1111 1111 1111",
        "card 4111-1111-1111-1111 exp 12/29",
        "5500005555555559",
        "my amex is 378282246310005",
        "CVV 123",
        "cvv: 4567",
        "the security code is 321",
        "UPI PIN is 1234",
        "mpin 654321",
        "OTP: 482913",
        "one-time password 9911",
    ],
)
def test_payment_details_are_found(text):
    assert find_payment_data(text) is not None


@pytest.mark.parametrize(
    "text",
    [
        "2 tickets for Dune in Mumbai tomorrow at 7:30 pm",
        "under 200 rupees a ticket, call me on 9876543210",
        "+91 98765 43210",
        "4111 1111 1111 1112",  # fails the Luhn check
        "booking id 1234567890123",  # 13 digits, fails the Luhn check
        "seats L5, L6 and L7",
        "the OTP screen",
        "pay by UPI on my phone",
        "2027-03-01",
    ],
)
def test_ordinary_requests_are_not(text):
    assert find_payment_data(text) is None


def test_nested_values_are_checked():
    assert find_payment_data({"movie": "Dune", "notes": ["x", {"card": "4111111111111111"}]}) == "card number"
    assert find_payment_data({"movie": "Dune"}, None, 3) is None


def _nothing_stored(task_store, job_store):
    with task_store._sessions() as s:
        from app.conversation.store import TaskRow

        assert s.query(TaskRow).count() == 0
    assert job_store.list_jobs() == []


def test_a_message_with_a_card_number_is_refused_and_not_stored(anon, users, stub, task_store, job_store):
    response = anon.post(
        "/api/tasks",
        json={"message": "Book Dune in Mumbai tomorrow, pay with 4111 1111 1111 1111", "today": TODAY},
        headers=headers(users["asha"]),
    )
    assert response.status_code == 422 and response.json()["detail"] == REFUSAL
    _nothing_stored(task_store, job_store)


def test_an_input_with_a_cvv_is_refused(anon, users, stub, task_store, job_store):
    response = anon.post(
        "/api/tasks",
        json={"plugin": "bookmyshow", "input": {"movie": "Dune", "city": "Mumbai", "notes": "cvv 123"}},
        headers=headers(users["asha"]),
    )
    assert response.status_code == 422 and response.json()["detail"] == REFUSAL
    _nothing_stored(task_store, job_store)


def test_routing_never_sends_a_card_number_to_the_llm(anon, users):
    response = anon.post("/api/tasks/route", json={"message": "4111111111111111"}, headers=headers(users["asha"]))
    assert response.status_code == 422


def test_an_answer_or_a_choice_with_payment_details_changes_nothing(anon, users, stub, task_store):
    a = headers(users["asha"])
    task = anon.post("/api/tasks", json={"message": "I want to watch Dune in Mumbai", "today": TODAY}, headers=a).json()
    tid = task["request_id"]
    before = task_store.get(tid)
    response = anon.post(f"/api/tasks/{tid}/answer", json={"answer": "tomorrow, OTP 553311"}, headers=a)
    assert response.status_code == 422
    after = task_store.get(tid)
    assert after.version == before.version and "553311" not in str(after.messages)

    anon.post(f"/api/tasks/{tid}/answer", json={"answer": "tomorrow"}, headers=a)
    anon.post(f"/api/tasks/{tid}/answer", json={"answer": "2"}, headers=a)
    assert anon.get(f"/api/tasks/{tid}", headers=a).json()["stage"] == "CHOOSING"
    choice = {"option_id": OPTIONS[0]["option_id"], "choice": ["4111111111111111"]}
    refused = anon.post(f"/api/tasks/{tid}/choose", json=choice, headers=a)
    # Refused as payment data, before the seat check would refuse it as an unknown seat.
    assert refused.status_code == 422 and refused.json()["detail"] == REFUSAL
    assert task_store.get(tid).commit_job_id is None
