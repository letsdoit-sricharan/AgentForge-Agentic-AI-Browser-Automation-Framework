"""M18: preferences through HTTP: the preferences API, "remember ..." in
chat, and a request filled from what the user saved."""

from __future__ import annotations

import pytest

from tests.security.conftest import headers

TODAY = "2026-12-24"
TOMORROW = "2026-12-25"


@pytest.fixture
def client():
    from fastapi.testclient import TestClient

    from app.main import app

    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture
def asha(users):
    return headers(users["asha"])


@pytest.fixture
def ben(users):
    return headers(users["ben"])


@pytest.fixture
def queue_only(monkeypatch):
    """Jobs are created but never run, so their input can be read."""
    from app.api.endpoints import tasks

    async def record(job_id):
        return None

    monkeypatch.setattr(tasks, "_run_task", record)


def saved(client, who) -> dict:
    response = client.get("/api/preferences", headers=who)
    assert response.status_code == 200, response.text
    return {entry["plugin"]: entry for entry in response.json()}


def chat(client, who, message):
    response = client.post("/api/tasks", json={"message": message, "today": TODAY}, headers=who)
    assert response.status_code == 202, response.text
    return response.json()


# ------------------------------------------------------------ the REST API
def test_only_plugins_with_preferences_are_listed(client, asha):
    entries = saved(client, asha)
    assert set(entries) == {"bookmyshow"}
    entry = entries["bookmyshow"]
    assert entry["values"] == {} and entry["summary"] == ""
    assert set(entry["schema"]["properties"]) == {
        "city", "preferred_theatre", "seat_preference", "max_price", "language"
    }


def test_save_validates_canonicalises_and_replaces(client, asha):
    response = client.post(
        "/api/preferences/bookmyshow",
        json={"values": {"city": "bombay", "language": "hindi", "max_price": 300}},
        headers=asha,
    )
    assert response.status_code == 200, response.text
    assert response.json()["values"] == {"city": "Mumbai", "language": "Hindi", "max_price": 300.0}
    assert response.json()["summary"] == "city Mumbai, up to ₹300 a ticket, Hindi when it's showing"
    # Replacing: what is left out is forgotten.
    client.post("/api/preferences/bookmyshow", json={"values": {"seat_preference": "back"}}, headers=asha)
    assert saved(client, asha)["bookmyshow"]["values"] == {"seat_preference": "back"}


@pytest.mark.parametrize("values", [
    {"language": "Klingon"}, {"seat_preference": "roof"}, {"max_price": -5}, {"favourite_colour": "red"},
])
def test_save_refuses_values_it_cannot_use(client, asha, values):
    response = client.post("/api/preferences/bookmyshow", json={"values": values}, headers=asha)
    assert response.status_code == 422
    assert saved(client, asha)["bookmyshow"]["values"] == {}


def test_save_refuses_payment_details(client, asha):
    response = client.post(
        "/api/preferences/bookmyshow",
        json={"values": {"preferred_theatre": "card 4111 1111 1111 1111"}},
        headers=asha,
    )
    assert response.status_code == 422
    assert saved(client, asha)["bookmyshow"]["values"] == {}


def test_unknown_plugin_and_clear(client, asha):
    assert client.post("/api/preferences/nope", json={"values": {}}, headers=asha).status_code == 404
    assert client.post("/api/preferences/pricecheck", json={"values": {}}, headers=asha).status_code == 404
    client.post("/api/preferences/bookmyshow", json={"values": {"city": "Pune"}}, headers=asha)
    response = client.post("/api/preferences/bookmyshow/clear", headers=asha)
    assert response.status_code == 200 and response.json()["values"] == {}
    assert saved(client, asha)["bookmyshow"]["values"] == {}


def test_each_user_sees_and_changes_only_their_own(client, asha, ben):
    client.post("/api/preferences/bookmyshow", json={"values": {"city": "Pune"}}, headers=asha)
    assert saved(client, ben)["bookmyshow"]["values"] == {}
    client.post("/api/preferences/bookmyshow/clear", headers=ben)
    assert saved(client, asha)["bookmyshow"]["values"] == {"city": "Pune"}


# ------------------------------------------------------------ chat
def test_remember_in_chat_saves_and_ends_the_task(client, asha):
    task = chat(client, asha, "Remember my city is Chennai and I like the back rows")
    assert task["stage"] == "DONE" and task["final"] and task["job"] is None
    assert task["reply"].startswith("Saved: city Chennai, seats at the back.")
    assert [m["role"] for m in task["messages"]] == ["user", "assistant"]
    assert saved(client, asha)["bookmyshow"]["values"] == {"city": "Chennai", "seat_preference": "back"}
    # It adds to what was saved.
    chat(client, asha, "from now on my budget is 250")
    assert saved(client, asha)["bookmyshow"]["values"] == {
        "city": "Chennai", "seat_preference": "back", "max_price": 250.0
    }
    # And the task reads back the same way.
    again = client.get(f"/api/tasks/{task['request_id']}", headers=asha).json()
    assert again["stage"] == "DONE" and again["reply"] == task["reply"]


def test_forget_in_chat(client, asha):
    client.post("/api/preferences/bookmyshow", json={"values": {"city": "Pune", "language": "Hindi"}}, headers=asha)
    task = chat(client, asha, "forget my language")
    assert task["reply"] == "Forgotten: Hindi when it's showing."
    assert saved(client, asha)["bookmyshow"]["values"] == {"city": "Pune"}
    assert chat(client, asha, "forget my budget")["reply"] == "There was nothing saved to forget."


def test_a_remember_message_with_nothing_to_remember_explains(client, asha):
    task = chat(client, asha, "please remember this")
    assert task["stage"] == "DONE"
    assert task["reply"].startswith("I couldn't tell what to remember.")
    assert saved(client, asha)["bookmyshow"]["values"] == {}


def test_a_request_uses_the_saved_preferences_and_says_so(client, asha, queue_only, job_store):
    client.post(
        "/api/preferences/bookmyshow",
        json={"values": {"city": "Chennai", "preferred_theatre": "Galaxy", "language": "Hindi", "max_price": 300}},
        headers=asha,
    )
    task = chat(client, asha, "Starfall tomorrow, 2 tickets")
    assert task["stage"] == "EXPLORING"
    notes = [m["text"] for m in task["messages"] if m["role"] == "assistant"]
    assert notes == ["Using your saved preferences: city Chennai, Galaxy first, up to ₹300 a ticket, "
                     "Hindi when it's showing."]
    job = job_store.require(task["explore_job_id"])
    assert job.input["city"] == "Chennai"
    assert (job.input["preferred_theatre"], job.input["theatre_hardness"]) == ("Galaxy", "soft")
    assert (job.input["language"], job.input["language_hardness"]) == ("Hindi", "soft")
    assert job.input["max_price"] == 300.0
    assert job.input["show_date"] == TOMORROW


def test_the_saved_city_saves_a_question_but_a_stated_one_wins(client, asha, queue_only, job_store):
    ask = chat(client, asha, "Starfall tomorrow, 2 tickets")
    assert ask["stage"] == "CLARIFYING" and ask["question"]["slot"] == "city"

    client.post("/api/preferences/bookmyshow", json={"values": {"city": "Chennai"}}, headers=asha)
    task = chat(client, asha, "Starfall tomorrow in Mumbai, 2 tickets")
    assert task["stage"] == "EXPLORING"
    assert job_store.require(task["explore_job_id"]).input["city"] == "Mumbai"
    assert not [m for m in task["messages"] if m["text"].startswith("Using your saved")]


def test_one_users_preferences_never_fill_anothers_request(client, asha, ben, queue_only):
    client.post("/api/preferences/bookmyshow", json={"values": {"city": "Chennai"}}, headers=asha)
    task = chat(client, ben, "Starfall tomorrow, 2 tickets")
    assert task["stage"] == "CLARIFYING" and task["question"]["slot"] == "city"


def test_answers_later_in_the_conversation_also_use_the_profile(client, asha, queue_only, job_store):
    client.post("/api/preferences/bookmyshow", json={"values": {"city": "Chennai"}}, headers=asha)
    task = chat(client, asha, "2 tickets for tomorrow please")
    assert task["question"]["slot"] == "movie"
    response = client.post(f"/api/tasks/{task['request_id']}/answer", json={"answer": "Starfall"}, headers=asha)
    assert response.status_code == 200, response.text
    task = response.json()
    assert task["stage"] == "EXPLORING"  # the city was never asked
    assert job_store.require(task["explore_job_id"]).input["city"] == "Chennai"
    texts = [m["text"] for m in task["messages"]]
    assert texts.count("Using your saved preferences: city Chennai.") == 1


def test_a_note_from_the_explore_is_part_of_the_reply(client, asha, monkeypatch):
    from app.api.endpoints import tasks
    from tests.conversation.doubles import StubExecutor

    monkeypatch.setattr(
        tasks, "execute_job_in_browser",
        StubExecutor(notes=["It isn't showing in Telugu; these shows are in English."]),
    )
    task = chat(client, asha, "Starfall in Chennai tomorrow, 2 tickets, preferably in Telugu")
    task = client.get(f"/api/tasks/{task['request_id']}", headers=asha).json()
    assert task["stage"] == "CHOOSING"
    assert task["reply"] == (
        f"I found {len(task['options'])} option(s). It isn't showing in Telugu; these shows are in English. "
        "Which one would you like?"
    )
