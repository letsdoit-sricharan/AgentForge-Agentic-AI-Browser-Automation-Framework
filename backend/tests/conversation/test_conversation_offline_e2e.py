"""M12 end to end, offline: a conversation through the API drives the real
workflows in headless Chromium against the local fixture site and shop.
No LLM, no network. The commit is a dry run: it stops at the safety gate.
"""

from __future__ import annotations

import pytest

from app.core.config import settings
from tests.fixture_shop import FixtureShop
from tests.fixture_site import data


@pytest.fixture
def api():
    from fastapi.testclient import TestClient

    from tests.auth import bearer

    from app.main import app

    with TestClient(app, headers=bearer()) as client:
        yield client


def _ok(response, code=200):
    assert response.status_code == code, response.text
    return response.json()


def test_a_booking_conversation_on_the_fixture_site(api, on_fixture_site, job_store):
    movie = data.MOVIES[0].title
    task = _ok(api.post("/api/tasks", json={"message": f"I want to watch {movie} in Chennai"}), 202)
    tid = task["request_id"]
    assert (task["stage"], task["plugin"], task["question"]["slot"]) == ("CLARIFYING", "bookmyshow", "show_date")
    _ok(api.post(f"/api/tasks/{tid}/answer", json={"answer": "tomorrow"}))
    task = _ok(api.post(f"/api/tasks/{tid}/answer", json={"answer": "2 tickets at Starlight around 7:30 pm"}))
    assert task["stage"] == "EXPLORING"

    task = _ok(api.get(f"/api/tasks/{tid}"))
    assert task["stage"] == "CHOOSING", task["errors"]
    option = next(o for o in task["options"] if o["matches_request"] and o.get("seat_map"))
    assert option["theatre"] == data.theatre_by_code("STAR").name and option["time"] == "07:30 PM"
    executive = next(c for c in option["seat_map"]["categories"] if c["name"] == "EXECUTIVE")
    seats = executive["adjacent_runs"][-1][:2]

    on_fixture_site.requests.clear()
    _ok(api.post(f"/api/tasks/{tid}/choose", json={"option_id": option["option_id"], "choice": seats}))
    task = _ok(api.get(f"/api/tasks/{tid}"))
    assert task["stage"] == "DONE", task["errors"]
    out = task["result"]["data"]
    assert out["blocked_step"] == "contact_details" and out["chosen_seats"] == seats
    assert [s["label"] for s in out["booking_state"]["selected_seats"]] == seats
    assert job_store.get(task["commit_job_id"]).dry_run is True

    # M14: each job's trace shows its real steps, checkpoints and the gate.
    explore, commit = _ok(api.get(f"/api/tasks/{tid}/trace"))["jobs"]
    succeeded = [e["step"] for e in explore["timeline"] if e["kind"] == "step_succeeded"]
    assert succeeded == ["open_homepage", "select_city", "search_movie", "select_movie",
                         "choose_date", "collect_options"]
    checkpoints = [e["step"] for e in commit["timeline"] if e["kind"] == "checkpoint"]
    assert checkpoints == ["open_chosen_show", "choose_seats", "skip_food"]
    ended = [e for e in commit["timeline"] if e["kind"] == "workflow_ended"]
    assert len(ended) == 1 and "Stopped before irreversible step 'contact_details'" in ended[0]["text"]
    assert commit["usage"]["runs"] == 1 and commit["usage"]["llm_calls"] == 0
    assert 0 < commit["usage"]["run_seconds"] < commit["limits"]["run_seconds"]["max"]
    assert [s["step"] for s in commit["screenshots"]][-1] == "end"
    metrics = _ok(api.get("/api/metrics"))
    assert metrics["finished"] == 2 and metrics["success_rate"] == 1.0

    # The stream replays both jobs' steps, then the task, and ends.
    with api.stream("GET", f"/api/tasks/{tid}/stream") as response:
        body = "".join(response.iter_text())
    blocks = [b for b in body.strip().split("\n\n") if b]
    kinds = [b.split("\n", 1)[0] for b in blocks]
    assert kinds[-1] == "event: task" and kinds.count("event: task") == 1
    assert "collect_options" in body and "choose_seats" in body
    assert task["explore_job_id"] in body and task["commit_job_id"] in body


@pytest.fixture
def on_shop(monkeypatch):
    with FixtureShop() as shop:
        monkeypatch.setattr(settings, "PRICECHECK_STORE_URL", shop.url)
        monkeypatch.setattr(settings, "HEADLESS", True)
        yield shop


def test_a_price_check_conversation_on_the_fixture_shop(api, on_shop):
    task = _ok(api.post("/api/tasks", json={"message": "how much does it cost?"}), 202)
    assert (task["stage"], task["plugin"], task["question"]["slot"]) == ("CLARIFYING", "pricecheck", "product")
    task = _ok(api.post(f"/api/tasks/{task['request_id']}/answer", json={"answer": "a usb-c cable under 500 rupees"}))
    assert task["stage"] == "EXPLORING"
    task = _ok(api.get(f"/api/tasks/{task['request_id']}"))
    assert task["stage"] == "DONE", task["errors"]
    assert task["result"]["data"]["cheapest"]["sku"] == "FM-3001"
    assert task["reply"] == task["result"]["message"]
    assert on_shop.requests == ["/", "/search?q=usb-c+cable"]

    # M13: a real screenshot after each step, and one at the end; the stream
    # replays the job's steps (the price check now publishes them too).
    shots = _ok(api.get(f"/api/tasks/{task['request_id']}/screenshots"))
    assert [s["step"] for s in shots] == ["open_store", "search_product", "read_results", "end"]
    image = api.get(shots[-1]["url"])
    assert image.status_code == 200 and image.content[:2] == b"\xff\xd8"  # a JPEG
    with api.stream("GET", f"/api/tasks/{task['request_id']}/stream") as response:
        body = "".join(response.iter_text())
    for step in ("open_store", "search_product", "read_results"):
        assert f'"step": "{step}", "event_type": "workflow.task.completed"' in body
