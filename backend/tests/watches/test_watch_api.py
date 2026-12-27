"""M19 through HTTP: a watch started in chat, its view, stopping it, the
limits, and the notifications API (each user sees only their own)."""

from __future__ import annotations

import pytest

from tests.security.conftest import headers

TODAY = "2026-12-27"
WATCH = "Tell me when tickets open for Dune in Mumbai on 2027-01-05, 2 tickets"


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
def started(monkeypatch):
    """Jobs the API would run in the background (none, for a watch)."""
    from app.api.endpoints import tasks

    ids: list[str] = []

    async def record(job_id):
        ids.append(job_id)

    monkeypatch.setattr(tasks, "_run_task", record)
    return ids


def chat(client, who, message=WATCH, code=202):
    response = client.post("/api/tasks", json={"message": message, "today": TODAY}, headers=who)
    assert response.status_code == code, response.text
    return response.json()


def test_a_watch_request_starts_watching_and_runs_nothing_yet(client, asha, started, watch_store):
    task = chat(client, asha)
    assert task["stage"] == "WATCHING" and not task["final"]
    assert "every 30 minutes" in task["reply"] and "Nothing is booked" in task["reply"]
    assert task["watch"]["status"] == "ACTIVE" and task["watch"]["description"] == "Dune in Mumbai on Tue 5 Jan"
    assert task["watch"]["checks"] == 0 and task["watch"]["interval_seconds"] == 1800
    assert started == []
    again = client.get(f"/api/tasks/{task['request_id']}", headers=asha).json()
    assert again["stage"] == "WATCHING" and again["watch"]["id"] == task["watch"]["id"]
    [watch] = watch_store.list()
    assert watch.input["movie"] == "Dune" and watch.input["show_date"] == "2027-01-05"


def test_an_ordinary_request_is_not_a_watch(client, asha, started):
    task = chat(client, asha, "I want to watch Dune in Mumbai tomorrow, 2 tickets")
    assert task["stage"] == "EXPLORING" and task["watch"] is None and len(started) == 1


def test_a_watch_missing_details_asks_first(client, asha, started):
    task = chat(client, asha, "Tell me when tickets open for Dune on 2027-01-05, 2 tickets")
    assert task["stage"] == "CLARIFYING" and task["question"]["slot"] == "city"
    response = client.post(f"/api/tasks/{task['request_id']}/answer", json={"answer": "Mumbai"}, headers=asha)
    assert response.status_code == 200, response.text
    assert response.json()["stage"] == "WATCHING" and started == []


def test_stopping_a_watch(client, asha, watch_store):
    task = chat(client, asha)
    response = client.post(f"/api/tasks/{task['request_id']}/cancel", headers=asha)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["stage"] == "CANCELLED" and body["watch"]["status"] == "CANCELLED"
    assert client.post(f"/api/tasks/{task['request_id']}/cancel", headers=asha).status_code == 409


def test_a_past_date_is_asked_again_and_nothing_is_watched(client, asha, watch_store):
    task = chat(client, asha, "Tell me when tickets open for Dune in Mumbai on 2026-12-20, 2 tickets")
    assert task["stage"] == "CLARIFYING" and task["question"]["slot"] == "show_date"
    assert "in the past" in task["question"]["text"]
    assert watch_store.list() == []


def test_each_user_has_a_limit(client, asha, ben, monkeypatch, watch_store):
    from app.core.config import settings

    monkeypatch.setattr(settings, "WATCH_MAX_PER_USER", 2)
    chat(client, asha)
    chat(client, asha)
    assert "Stop one first" in str(chat(client, asha, code=422))
    chat(client, ben)  # another user's watches don't count
    assert len(watch_store.list(active=True)) == 3


def test_another_user_cannot_see_or_stop_a_watch(client, asha, ben):
    task = chat(client, asha)
    assert client.get(f"/api/tasks/{task['request_id']}", headers=ben).status_code == 404
    assert client.post(f"/api/tasks/{task['request_id']}/cancel", headers=ben).status_code == 404


# ---------------------------------------------------------- notifications
def owner_id(user_store, name):
    return user_store.by_name(name).id


def test_notifications_are_listed_newest_first_and_marked_read(client, asha, users, user_store,
                                                               notification_store):
    me = owner_id(user_store, "asha")
    first = notification_store.add(me, "Stopped watching", "old", task_id="t0")
    notification_store.add(me, "Tickets are open", "new", task_id="t1")
    body = client.get("/api/notifications", headers=asha).json()
    assert body["unread"] == 2 and [n["text"] for n in body["items"]] == ["new", "old"]
    assert set(body["items"][0]) == {"id", "title", "text", "task_id", "created_at", "read"}
    assert client.post(f"/api/notifications/{first.id}/read", headers=asha).json() == {"read": True}
    assert client.get("/api/notifications", headers=asha).json()["unread"] == 1
    assert client.post("/api/notifications/read-all", headers=asha).json() == {"marked": 1}
    body = client.get("/api/notifications", headers=asha).json()
    assert body["unread"] == 0 and all(n["read"] for n in body["items"])


def test_notifications_are_private(client, asha, ben, users, user_store, notification_store):
    note = notification_store.add(owner_id(user_store, "asha"), "Tickets are open", "Dune")
    assert client.get("/api/notifications", headers=ben).json() == {"unread": 0, "items": []}
    assert client.post(f"/api/notifications/{note.id}/read", headers=ben).status_code == 404
    assert client.post("/api/notifications/read-all", headers=ben).json() == {"marked": 0}
    assert client.get("/api/notifications", headers=asha).json()["unread"] == 1


def test_notifications_need_a_signed_in_user(anon):
    assert anon.get("/api/notifications").status_code == 401
    assert anon.post("/api/notifications/read-all").status_code == 401


def test_the_manifest_says_which_plugins_can_be_watched(client, asha):
    plugins = {p["name"]: p for p in client.get("/api/plugins", headers=asha).json()}
    assert plugins["bookmyshow"]["watchable"] is True
    assert plugins["pricecheck"]["watchable"] is False


def test_a_stopped_watch_frees_its_place(client, asha, monkeypatch):
    from app.core.config import settings

    monkeypatch.setattr(settings, "WATCH_MAX_PER_USER", 1)
    first = chat(client, asha)
    chat(client, asha, code=422)
    client.post(f"/api/tasks/{first['request_id']}/cancel", headers=asha)
    assert chat(client, asha)["stage"] == "WATCHING"
