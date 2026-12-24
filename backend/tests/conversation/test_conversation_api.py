"""M12: the conversation API, through HTTP, with a scripted executor.

ask -> answer -> options -> choose -> approve -> done, and every other stage
the job machine can put a conversation in. The TestClient runs a response's
background job before it returns, so each response shows the task as the
request left it and the next GET shows it after its job ran.
"""

from __future__ import annotations

import json

import pytest

from app.jobs.states import JobState
from tests.conversation.doubles import GATE, OPTIONS, StubExecutor

TODAY = "2026-12-24"
TOMORROW = "2026-12-25"


@pytest.fixture
def api():
    from fastapi.testclient import TestClient

    from tests.auth import bearer

    from app.main import app

    with TestClient(app, headers=bearer()) as client:
        yield client


@pytest.fixture
def stub(monkeypatch):
    from app.api.endpoints import tasks

    executor = StubExecutor()
    monkeypatch.setattr(tasks, "execute_job_in_browser", executor)
    return executor


@pytest.fixture
def queue_only(monkeypatch):
    """Jobs are created but never run (they stay QUEUED)."""
    from app.api.endpoints import tasks

    started: list[str] = []

    async def record(job_id):
        started.append(job_id)

    monkeypatch.setattr(tasks, "_run_task", record)
    return started


def start(api, message, **extra):
    response = api.post("/api/tasks", json={"message": message, "today": TODAY, **extra})
    assert response.status_code == 202, response.text
    return response.json()


def act(api, task_id, action, body=None, code=200):
    response = api.post(f"/api/tasks/{task_id}/{action}", json=body)
    assert response.status_code == code, response.text
    return response.json()


def get(api, task_id):
    response = api.get(f"/api/tasks/{task_id}")
    assert response.status_code == 200, response.text
    return response.json()


def to_choosing(api, message="I want to watch Dune in Mumbai tomorrow, 2 tickets"):
    task = start(api, message)
    assert task["stage"] == "EXPLORING", task
    task = get(api, task["request_id"])
    assert task["stage"] == "CHOOSING", task
    return task


def states(job_store, job_id):
    return [t.to_state.value for t in job_store.transitions(job_id)]


# ---------------------------------------------------------------------------
# The whole conversation
# ---------------------------------------------------------------------------
def test_ask_answer_options_choose_approve_done(api, stub, job_store):
    task = start(api, "I want to watch Dune in Mumbai")
    tid = task["request_id"]
    assert (task["stage"], task["plugin"], task["state"], task["job"]) == ("CLARIFYING", "bookmyshow", None, None)
    assert task["question"]["slot"] == "show_date" and task["reply"] == task["question"]["text"]
    assert task["actions"] == ["answer", "cancel"]

    task = act(api, tid, "answer", {"answer": "tomorrow"})
    assert (task["stage"], task["question"]["slot"]) == ("CLARIFYING", "ticket_count")

    task = act(api, tid, "answer", {"answer": "2"})
    assert task["stage"] == "EXPLORING" and task["state"] == "QUEUED"  # as the request left it
    assert task["actions"] == ["cancel"] and task["question"] is None
    explore_id = task["explore_job_id"]
    explore = job_store.get(explore_id)
    assert explore.workflow == "explore_workflow" and explore.dry_run is True
    assert explore.input["movie"] == "Dune" and explore.input["city"] == "Mumbai"
    assert explore.input["show_date"] == TOMORROW and explore.input["ticket_count"] == 2

    task = get(api, tid)
    assert task["stage"] == "CHOOSING" and task["state"] == "COMPLETED"
    assert task["options"] == OPTIONS and task["actions"] == ["choose", "cancel"]
    assert task["reply"] == "I found 2 option(s). Which one would you like?"

    task = act(api, tid, "choose", {"option_id": "opt-star-1930", "choice": ["L5", "L6"], "dry_run": False})
    assert task["stage"] == "COMMITTING" and task["chosen"]["choice"] == ["L5", "L6"]
    commit_id = task["commit_job_id"]
    assert task["actions"] == ["approve", "cancel"]  # approving ahead is allowed

    task = get(api, tid)
    assert task["stage"] == "AWAITING_APPROVAL" and task["question"]["slot"] == "approval"
    assert GATE in task["reply"] and stub.booked == []

    task = act(api, tid, "approve")
    assert task["stage"] == "COMMITTING" and task["state"] == "QUEUED"
    task = get(api, tid)
    assert (task["stage"], task["final"], task["actions"]) == ("DONE", True, [])
    assert task["reply"] == "booked (stub)" and stub.booked == [commit_id]

    # The commit started from the explored option, not from anything the client sent.
    commit = stub.inputs[commit_id]
    assert commit["chosen_option"] == OPTIONS[0] and commit["chosen_seats"] == ["L5", "L6"]
    assert commit["movie"] == "Dune" and commit["dry_run"] is False
    assert states(job_store, commit_id) == [
        "QUEUED", "RUNNING", "AWAITING_APPROVAL", "QUEUED", "RUNNING", "COMPLETED"
    ]
    assert [(m["role"], m["text"]) for m in task["messages"]][::2] == [
        ("user", "I want to watch Dune in Mumbai"), ("user", "tomorrow"), ("user", "2")
    ]
    assert [m["role"] for m in task["messages"]] == ["user", "assistant"] * 2 + ["user"]


def test_a_dry_run_choice_stops_at_the_gate_and_needs_no_approval(api, stub):
    tid = to_choosing(api)["request_id"]
    act(api, tid, "choose", {"option_id": "opt-rgal-2200", "choice": ["A1", "A2"]})
    task = get(api, tid)
    assert task["stage"] == "DONE" and task["result"]["data"]["blocked_step"] == GATE
    assert stub.booked == []
    assert act(api, tid, "approve", code=409)["detail"] == "The task is DONE; there is nothing to approve."
    assert act(api, tid, "cancel", code=409)["detail"] == "The task is already DONE."


def test_nothing_to_approve_or_choose_while_exploring(api, queue_only):
    task = start(api, "I want to watch Dune in Mumbai tomorrow, 2 tickets")
    # The explore never runs here, so there is nothing to choose or approve yet.
    assert act(api, task["request_id"], "approve", code=409)["detail"].startswith("The task is EXPLORING")
    assert act(api, task["request_id"], "choose", {"option_id": "x", "choice": ["A1"]}, code=409)


def test_approving_a_dry_run_commit_is_refused(api, stub, monkeypatch):
    tid = to_choosing(api)["request_id"]
    from app.api.endpoints import tasks

    async def hold(job_id):  # leave the commit job QUEUED
        pass

    monkeypatch.setattr(tasks, "_run_task", hold)
    task = act(api, tid, "choose", {"option_id": "opt-star-1930", "choice": ["L5", "L6"]})
    assert task["stage"] == "COMMITTING" and task["actions"] == ["cancel"]
    assert "dry run" in act(api, tid, "approve", code=409)["detail"]


# ---------------------------------------------------------------------------
# Routing outcomes
# ---------------------------------------------------------------------------
def test_an_unsupported_request_ends_the_conversation(api, stub, job_store):
    task = start(api, "book a cab to the airport")
    assert (task["stage"], task["final"], task["plugin"]) == ("UNSUPPORTED", True, None)
    assert task["reply"].startswith("I can't do that yet.") and task["actions"] == []
    tid = task["request_id"]
    act(api, tid, "answer", {"answer": "please"}, code=409)
    act(api, tid, "choose", {"option_id": "x", "choice": ["A1"]}, code=409)
    act(api, tid, "cancel", code=409)
    assert job_store.list_jobs() == [] and stub.calls == []


def test_an_ambiguous_request_asks_which_plugin_then_reads_the_first_message(api, stub):
    task = start(api, "show me the cheapest tickets")
    tid = task["request_id"]
    assert task["stage"] == "CLARIFYING" and task["plugin"] is None
    assert task["question"]["slot"] == "plugin"
    assert [c["value"] for c in task["question"]["choices"]] == ["bookmyshow", "pricecheck"]

    again = act(api, tid, "answer", {"answer": "hmm"})
    assert again["question"]["slot"] == "plugin" and again["plugin"] is None

    task = act(api, tid, "answer", {"answer": "the first one"})
    assert task["plugin"] == "bookmyshow"
    # The original request is read by the plugin: it names no movie, so that is asked.
    assert task["stage"] == "CLARIFYING" and task["question"]["slot"] == "movie"


def test_after_the_plugin_is_picked_the_original_request_is_read(api, stub):
    tid = start(api, "cheapest tickets for Dune in Mumbai tomorrow")["request_id"]
    task = act(api, tid, "answer", {"answer": "the first one"})
    assert task["plugin"] == "bookmyshow"
    assert (task["draft"]["movie"], task["draft"]["city"], task["draft"]["show_date"]) == ("Dune", "Mumbai", TOMORROW)
    assert task["question"]["slot"] == "ticket_count"


def test_a_default_workflow_job_is_always_a_dry_run(job_store, task_store):
    from app.api.plugin_runtime import manifest_for, manifests
    from app.conversation import Conversations

    service = Conversations(task_store, job_store, manifests)
    manifest = manifest_for("bookmyshow")
    service._create_job("j", manifest, manifest.default_workflow, {}, dry_run=False)
    assert job_store.get("j").dry_run is True


def test_an_ambiguous_request_accepts_the_answer_in_words(api, stub):
    tid = start(api, "show me the cheapest tickets")["request_id"]
    task = act(api, tid, "answer", {"answer": "a movie please"})
    assert task["plugin"] == "bookmyshow"


def test_a_named_plugin_skips_routing(api, stub, job_store):
    task = start(api, "usb-c cable", plugin="pricecheck")
    assert task["stage"] == "EXPLORING" and task["plugin"] == "pricecheck"
    assert job_store.get(task["explore_job_id"]).input == {
        "product": "usb-c cable", "max_price": None, "in_stock_only": False
    }
    # No commit workflow: the lookup's result ends the conversation.
    assert get(api, task["request_id"])["stage"] == "DONE"


# ---------------------------------------------------------------------------
# A job that asks
# ---------------------------------------------------------------------------
def test_an_explore_question_is_answered_through_the_task(api, stub, job_store):
    stub.explore_question = "Which one: Dune (2021) or Dune: Part Two?"
    task = start(api, "I want to watch Dune in Mumbai tomorrow, 2 tickets")
    task = get(api, task["request_id"])
    assert task["stage"] == "AWAITING_INPUT" and task["state"] == "AWAITING_INPUT"
    assert task["question"] == {"slot": "collect_options", "text": stub.explore_question, "choices": []}
    assert task["reply"] == stub.explore_question and task["actions"] == ["answer", "cancel"]

    task = act(api, task["request_id"], "answer", {"answer": "Dune: Part Two"})
    assert task["stage"] == "EXPLORING"
    task = get(api, task["request_id"])
    assert task["stage"] == "CHOOSING"
    assert task["result"]["data"]["answers"] == {"collect_options": "Dune: Part Two"}
    assert states(job_store, task["explore_job_id"]) == [
        "QUEUED", "RUNNING", "AWAITING_INPUT", "QUEUED", "RUNNING", "COMPLETED"
    ]


def test_a_commit_question_is_answered_through_the_task(api, stub):
    stub.commit_question = "L6 was just taken. Is L7 fine instead?"
    tid = to_choosing(api)["request_id"]
    act(api, tid, "choose", {"option_id": "opt-star-1930", "choice": ["L5", "L6"]})
    task = get(api, tid)
    assert task["stage"] == "AWAITING_INPUT" and task["job"]["workflow"] == "commit_workflow"
    act(api, tid, "answer", {"answer": "no"})
    assert get(api, tid)["stage"] == "DONE"


# ---------------------------------------------------------------------------
# Endings
# ---------------------------------------------------------------------------
def test_a_failed_explore_fails_the_task(api, stub):
    stub.explore_error = "The site did not load."
    task = get(api, start(api, "I want to watch Dune in Mumbai tomorrow, 2 tickets")["request_id"])
    assert (task["stage"], task["final"], task["reply"]) == ("FAILED", True, "The site did not load.")
    assert task["errors"] == ["The site did not load."]


def test_an_explore_with_nothing_to_choose_is_done(api, stub):
    stub.options = []
    task = get(api, start(api, "I want to watch Dune in Mumbai tomorrow, 2 tickets")["request_id"])
    assert task["stage"] == "DONE" and task["options"] == []


@pytest.mark.parametrize("stage", ["CLARIFYING", "EXPLORING", "CHOOSING", "AWAITING_APPROVAL"])
def test_cancel_at_every_waiting_stage(api, stub, job_store, monkeypatch, stage):
    from app.api.endpoints import tasks

    if stage == "CLARIFYING":
        tid = start(api, "I want to watch Dune")["request_id"]
    elif stage == "EXPLORING":
        async def hold(job_id):
            pass

        monkeypatch.setattr(tasks, "_run_task", hold)
        tid = start(api, "I want to watch Dune in Mumbai tomorrow, 2 tickets")["request_id"]
    else:
        tid = to_choosing(api)["request_id"]
        if stage == "AWAITING_APPROVAL":
            act(api, tid, "choose", {"option_id": "opt-star-1930", "choice": ["L5", "L6"], "dry_run": False})
    assert get(api, tid)["stage"] == stage

    task = act(api, tid, "cancel")
    assert (task["stage"], task["final"], task["actions"]) == ("CANCELLED", True, [])
    if stage in ("EXPLORING", "AWAITING_APPROVAL"):
        assert task["state"] == "CANCELLED"  # the job itself was cancelled
    if stage == "CHOOSING":
        assert task["state"] == "COMPLETED"  # the finished explore is left as it was
    act(api, tid, "choose", {"option_id": "opt-star-1930", "choice": ["L5", "L6"]}, code=409)
    act(api, tid, "answer", {"answer": "2"}, code=409)
    act(api, tid, "approve", code=409)
    assert stub.booked == []


def test_cancel_while_the_job_runs_stops_it_at_the_next_step(api, queue_only, job_store):
    task = start(api, "I want to watch Dune in Mumbai tomorrow, 2 tickets")
    job_id = task["explore_job_id"]
    job_store.transition(job_id, JobState.RUNNING, reason="test: a worker picked it up")

    task = act(api, task["request_id"], "cancel")
    assert task["stage"] == "EXPLORING" and task["job"]["cancel_requested"] is True
    # The runner sees the flag at the next step boundary.
    job_store.transition(job_id, JobState.CANCELLED, reason="cancelled at a step boundary")
    assert get(api, task["request_id"])["stage"] == "CANCELLED"


# ---------------------------------------------------------------------------
# Choices that cannot be committed
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("body", "detail"),
    [
        ({"option_id": "nope", "choice": ["L5", "L6"]}, "is not one of the explored options"),
        ({"option_id": "opt-star-1930", "choice": ["L5"]}, "Choose exactly 2 seat(s)"),
        ({"option_id": "opt-star-1930", "choice": ["L5", "L5"]}, "chosen twice"),
        ({"option_id": "opt-star-1930", "choice": ["L5", "Z9"]}, "Not free when explored: Z9"),
    ],
)
def test_a_choice_that_cannot_be_committed_is_422_and_changes_nothing(api, stub, job_store, body, detail):
    task = to_choosing(api)
    response = act(api, task["request_id"], "choose", body, code=422)
    assert detail in response["detail"]
    after = get(api, task["request_id"])
    assert after["stage"] == "CHOOSING" and after["commit_job_id"] is None
    assert len(job_store.list_jobs()) == 1


def test_only_one_choice_can_start_a_commit(api, stub, job_store, monkeypatch):
    from app.api.endpoints import tasks

    tid = to_choosing(api)["request_id"]

    async def hold(job_id):
        pass

    monkeypatch.setattr(tasks, "_run_task", hold)
    act(api, tid, "choose", {"option_id": "opt-star-1930", "choice": ["L5", "L6"]})
    act(api, tid, "choose", {"option_id": "opt-rgal-2200", "choice": ["A1", "A2"]}, code=409)
    assert [j.workflow for j in job_store.list_jobs()] == ["explore_workflow", "commit_workflow"]


def test_two_answers_racing_cannot_both_win(task_store, job_store):
    from app.conversation import StaleTask

    task_store.create("race", plugin="bookmyshow", messages=[])
    task_store.update("race", 1, draft={"movie": "Dune"})
    with pytest.raises(StaleTask):
        task_store.update("race", 1, commit_job_id="second")
    assert task_store.require("race").commit_job_id is None and task_store.require("race").version == 2


# ---------------------------------------------------------------------------
# Request validation
# ---------------------------------------------------------------------------
def test_bad_requests(api, stub):
    assert api.post("/api/tasks", json={}).status_code == 422
    assert api.post("/api/tasks", json={"message": "hi", "input": {}}).status_code == 422
    assert api.post("/api/tasks", json={"message": ""}).status_code == 422
    assert api.post("/api/tasks", json={"message": "kettle", "plugin": "flights"}).status_code == 404
    assert api.get("/api/tasks/missing").status_code == 404
    assert api.post("/api/tasks/missing/answer", json={"answer": "x"}).status_code == 404
    assert api.post("/api/tasks/missing/cancel").status_code == 404
    assert api.get("/api/tasks/missing/stream").status_code == 404
    tid = start(api, "I want to watch Dune")["request_id"]
    assert api.post(f"/api/tasks/{tid}/answer", json={"answer": ""}).status_code == 422
    assert api.post(f"/api/tasks/{tid}/choose", json={"option_id": "x", "choice": []}).status_code == 422


def test_an_impossible_time_window_is_422_and_the_question_stays(api, stub):
    tid = start(api, "I want to watch Dune in Mumbai tomorrow")["request_id"]
    response = api.post(f"/api/tasks/{tid}/answer", json={"answer": "2 tickets, after 9 pm and before 6 pm"})
    assert response.status_code == 422
    assert response.json()["detail"] == "I can't use that: earliest_time is after latest_time."
    task = get(api, tid)
    assert task["stage"] == "CLARIFYING" and task["explore_job_id"] is None
    # A usable answer still works.
    assert act(api, tid, "answer", {"answer": "2 tickets after 6 pm"})["stage"] == "EXPLORING"


# ---------------------------------------------------------------------------
# Progress stream
# ---------------------------------------------------------------------------
def _events(api, tid):
    with api.stream("GET", f"/api/tasks/{tid}/stream") as response:
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/event-stream")
        body = "".join(response.iter_text())
    out = []
    for block in body.strip().split("\n\n"):
        kind, data = block.split("\n", 1)
        out.append((kind.removeprefix("event: "), json.loads(data.removeprefix("data: "))))
    return out


def test_the_stream_sends_the_steps_then_the_task_and_ends_when_the_user_is_needed(api, stub):
    from app.runtime.events.event_types import WorkflowEventType
    from app.runtime.events.global_bus import global_bus
    from app.runtime.events.workflow_event import WorkflowEvent

    task = to_choosing(api)
    for step in ("open_homepage", "collect_options"):
        global_bus.publish(WorkflowEvent(
            event_type=WorkflowEventType.TASK_COMPLETED, execution_id=task["explore_job_id"],
            workflow_id="explore_workflow", source="test", task_name=step, payload={"message": f"{step} ok"},
        ))
    events = _events(api, task["request_id"])
    assert [kind for kind, _ in events] == ["step", "step", "task"]
    assert [e["step"] for _, e in events[:2]] == ["open_homepage", "collect_options"]
    assert events[0][1]["job_id"] == task["explore_job_id"]
    assert events[-1][1]["stage"] == "CHOOSING"


def test_the_stream_of_a_working_task_stops_at_its_time_limit(api, queue_only, monkeypatch):
    from app.api.endpoints import tasks

    monkeypatch.setattr(tasks, "STREAM_MAX_SECONDS", 0.0)
    tid = start(api, "I want to watch Dune in Mumbai tomorrow, 2 tickets")["request_id"]
    events = _events(api, tid)
    assert [(kind, e["stage"]) for kind, e in events] == [("task", "EXPLORING")]


# ---------------------------------------------------------------------------
# Moved from the /api/bookings tests when those endpoints were removed (M13)
# ---------------------------------------------------------------------------
def test_a_client_cannot_make_the_explore_a_real_run(api, stub, job_store):
    request = {"city": "Mumbai", "movie": "Dune", "show_date": TOMORROW, "ticket_count": 2, "dry_run": False}
    response = api.post("/api/tasks", json={"plugin": "bookmyshow", "input": request, "dry_run": False})
    assert response.status_code == 202, response.text
    assert job_store.get(response.json()["explore_job_id"]).dry_run is True


def test_the_commit_uses_the_stored_option_whatever_the_client_sends(api, stub, job_store):
    task = to_choosing(api)
    forged = {"option_id": "opt-star-1930", "seat_map": {"seat_layout_url": "http://elsewhere/pay"}}
    body = {"option_id": "opt-star-1930", "choice": ["L5", "L6"], "chosen_option": forged, "seats": ["X1", "X2"]}
    task = act(api, task["request_id"], "choose", body)
    commit = job_store.get(task["commit_job_id"])
    assert commit.workflow == "commit_workflow" and commit.dry_run is True  # dry run unless asked otherwise
    assert commit.input["chosen_option"] == OPTIONS[0]
    assert commit.input["chosen_seats"] == ["L5", "L6"]
    assert commit.input["ticket_count"] == 2 and "max_seat_maps" not in commit.input


def _awaiting_approval(api):
    task = to_choosing(api)
    act(api, task["request_id"], "choose", {"option_id": "opt-star-1930", "choice": ["L5", "L6"], "dry_run": False})
    task = get(api, task["request_id"])
    assert task["stage"] == "AWAITING_APPROVAL", task
    return task


def test_approving_one_task_approves_only_its_own_commit(api, stub, job_store):
    first, second = _awaiting_approval(api), _awaiting_approval(api)
    act(api, first["request_id"], "approve")
    assert job_store.get(first["commit_job_id"]).approved is True
    other = job_store.get(second["commit_job_id"])
    assert (other.approved, other.state) == (False, JobState.AWAITING_APPROVAL)
    assert get(api, second["request_id"])["stage"] == "AWAITING_APPROVAL"
    assert stub.booked == [first["commit_job_id"]]


def test_unknown_tasks_are_404_for_every_action(api, stub):
    for action, body in (("answer", {"answer": "x"}), ("choose", {"option_id": "o", "choice": ["A1"]}),
                         ("approve", None), ("cancel", None)):
        act(api, "no-such-task", action, body, code=404)
    assert api.get("/api/tasks/no-such-task").status_code == 404
