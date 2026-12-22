"""M4: job state machine, persistence, checkpoints, resume and cancel.

The real BookingWorkflow and the real JobRunner run against a real SQLite
database; only the steps are fakes (no browser, no network). A "server
restart" is simulated by killing the run mid-step, throwing away the store
and the in-memory approval registry, and opening a new store on the same file.
"""

from __future__ import annotations

import itertools
from datetime import date, timedelta
from typing import Callable

import pytest

from app.jobs.runner import (
    ExecutionOutcome,
    JobConflict,
    JobRunner,
    answer_job,
    approve_job,
    cancel_job,
    recover_interrupted_jobs,
)
from app.jobs.states import FINAL_STATES, TRANSITIONS, IllegalTransition, JobState
from app.jobs.store import JobNotFound, JobStore
from app.plugin_framework.safety import approvals
from app.plugin_framework.steps.step_result import StepResult
from app.plugin_framework.workflow.workflow_context import WorkflowContext
from app.plugins.bookmyshow.models.booking_request import BookingRequest
from app.plugins.bookmyshow.state.booking_state import (
    BookingObservation,
    BrowserStage,
    Candidate,
    DialogObservation,
    VerifiedSelection,
    booking_state_from_dict,
    booking_state_from_request,
    load_booking_state,
)
from app.plugins.bookmyshow.steps.base_step import BaseBookMyShowStep
from app.plugins.bookmyshow.workflows.booking_workflow import BookingWorkflow

JOB = "job-1"
REQUEST = BookingRequest(city="Mumbai", movie="Dune", show_date=date.today() + timedelta(days=1))


@pytest.fixture(autouse=True)
def clean_approvals():
    approvals.clear()
    yield
    approvals.clear()


class ServerKilled(BaseException):
    """Stands in for the process dying: not an Exception, so nothing catches it."""


class FakePage:
    def __init__(self, url: str = "https://example.test/start") -> None:
        self.url = url

    async def screenshot(self, *args, **kwargs):
        return None


class Step(BaseBookMyShowStep):
    """A contract step that records each run and can run a test action."""

    def __init__(self, name: str, log: list[str], action: Callable | None = None,
                 irreversible: bool = False) -> None:
        self._name = name
        self._log = log
        self._action = action
        self.irreversible = irreversible
        self.timeout_seconds = 5.0

    @property
    def name(self) -> str:
        return self._name

    @property
    def success_message(self) -> str:
        return f"{self._name} ok"

    async def perform(self, context):
        self._log.append(self._name)
        context.page.url = f"https://example.test/{self._name}"
        state = load_booking_state(context)
        state.last_verified_action = self._name
        if self._action is not None:
            return self._action(context)
        return None


class AbortMonitor:
    async def analyze_failure_and_recover(self, *args, **kwargs):
        class Decision:
            action, reasoning, confidence, target_text_or_selector = "ABORT", "test", 1.0, None
        return Decision()


def make_executor(steps_factory: Callable[[], list]):
    """An executor that runs the real BookingWorkflow with fake steps."""

    seen_inputs: list[dict] = []

    async def executor(job, input_data):
        seen_inputs.append(input_data)
        wf = BookingWorkflow()
        wf._monitor = AbortMonitor()
        wf.clear_steps()
        for step in steps_factory():
            wf.add_step(step)
        ctx = WorkflowContext(
            plugin_context=None,
            page=FakePage(job.page_url or "https://example.test/start"),
            session=None,
            input_data={**input_data, "booking_request": REQUEST},
        )
        result = await wf.execute(ctx)
        return ExecutionOutcome(success=result.success, output=dict(result.__dict__))

    executor.seen_inputs = seen_inputs
    return executor


def new_job(store: JobStore, job_id: str = JOB, *, dry_run: bool = True):
    return store.create(job_id, input={"city": "Mumbai"}, dry_run=dry_run,
                        plugin="bookmyshow", workflow="booking_workflow")


def states(store: JobStore, job_id: str = JOB) -> list[str]:
    return [t.to_state.value for t in store.transitions(job_id)]


# ---------------------------------------------------------------------------
# State machine
# ---------------------------------------------------------------------------
ALLOWED = [(a, b) for a, targets in TRANSITIONS.items() for b in targets]
ILLEGAL = [(a, b) for a, b in itertools.product(JobState, JobState) if b not in TRANSITIONS[a]]


def _force(store: JobStore, job_id: str, state: JobState) -> None:
    """Put a job in ``state`` by a legal path."""
    path = {
        JobState.QUEUED: [],
        JobState.RUNNING: [JobState.RUNNING],
        JobState.AWAITING_INPUT: [JobState.RUNNING, JobState.AWAITING_INPUT],
        JobState.AWAITING_APPROVAL: [JobState.RUNNING, JobState.AWAITING_APPROVAL],
        JobState.COMPLETED: [JobState.RUNNING, JobState.COMPLETED],
        JobState.FAILED: [JobState.RUNNING, JobState.FAILED],
        JobState.CANCELLED: [JobState.CANCELLED],
    }[state]
    for step in path:
        store.transition(job_id, step)


class TestStateMachine:
    @pytest.mark.parametrize("current,target", ALLOWED, ids=lambda s: s.value)
    def test_allowed_transition(self, job_store, current, target):
        new_job(job_store)
        _force(job_store, JOB, current)
        assert job_store.transition(JOB, target).state is target

    @pytest.mark.parametrize("current,target", ILLEGAL, ids=lambda s: s.value)
    def test_illegal_transition_is_rejected_and_changes_nothing(self, job_store, current, target):
        new_job(job_store)
        _force(job_store, JOB, current)
        before = job_store.transitions(JOB)
        with pytest.raises(IllegalTransition):
            job_store.transition(JOB, target, errors=["should not be written"])
        job = job_store.get(JOB)
        assert job.state is current
        assert job.errors == []
        assert job_store.transitions(JOB) == before

    def test_final_states_have_no_way_out(self):
        assert all(TRANSITIONS[s] == frozenset() for s in FINAL_STATES)

    def test_every_transition_is_audited(self, job_store):
        new_job(job_store)
        job_store.transition(JOB, JobState.RUNNING, reason="go")
        job_store.transition(JOB, JobState.COMPLETED)
        assert states(job_store) == ["QUEUED", "RUNNING", "COMPLETED"]
        assert job_store.transitions(JOB)[1].reason == "go"


# ---------------------------------------------------------------------------
# Store
# ---------------------------------------------------------------------------
class TestStore:
    def test_state_only_changes_through_transition(self, job_store):
        new_job(job_store)
        with pytest.raises(ValueError):
            job_store.update(JOB, state="COMPLETED")
        with pytest.raises(ValueError):
            job_store.update(JOB, no_such_field=1)

    def test_unknown_job(self, job_store):
        with pytest.raises(JobNotFound):
            job_store.transition("nope", JobState.RUNNING)
        assert job_store.get("nope") is None

    def test_everything_survives_a_new_store_on_the_same_file(self, tmp_path):
        url = f"sqlite:///{tmp_path / 'jobs.db'}"
        first = JobStore(url)
        new_job(first, dry_run=False)
        first.transition(JOB, JobState.RUNNING)
        first.update(JOB, approved=True, next_step=3, page_url="https://x.test/p",
                     booking_state={"a": [1, 2]}, answers={"seats": "A1"},
                     current_step="seats", current_step_irreversible=True)
        first.dispose()

        job = JobStore(url).get(JOB)
        assert job.state is JobState.RUNNING
        assert (job.dry_run, job.approved, job.next_step) == (False, True, 3)
        assert job.page_url == "https://x.test/p"
        assert job.booking_state == {"a": [1, 2]}
        assert job.answers == {"seats": "A1"}
        assert (job.current_step, job.current_step_irreversible) == ("seats", True)

    def test_values_are_stored_as_json(self, job_store):
        job_store.create(JOB, input={"show_date": date(2027, 1, 2)}, dry_run=True,
                         plugin="p", workflow="w")
        assert job_store.get(JOB).input == {"show_date": "2027-01-02"}


def test_booking_state_round_trip():
    state = booking_state_from_request(REQUEST)
    cand = Candidate(candidate_id="c1", snapshot_id="s1", kind="seat", label="A1",
                     dom_index="3", available=True, price=200.0)
    state.apply_observation(BookingObservation(
        snapshot_id="s1", stage=BrowserStage.SEAT_SELECTION, url="u", title="t",
        observed_city="Mumbai", observed_movie="Dune", seat_candidates=[cand],
        dialogs=[DialogObservation(name="d", text_excerpt="x")],
    ))
    state.selected_show = VerifiedSelection("c0", "s0", "7 PM", "show", True)
    state.selected_seats = [VerifiedSelection("c1", "s1", "A1", "seat", True)]

    restored = booking_state_from_dict(state.to_dict())
    assert restored == state


# ---------------------------------------------------------------------------
# Runner: run, checkpoint, wait, resume
# ---------------------------------------------------------------------------
async def test_job_runs_to_completion_with_a_checkpoint_after_every_step(job_store):
    log: list[str] = []
    checkpoints: list[int] = []

    def watch(context):
        checkpoints.append(job_store.get(JOB).next_step)

    steps = lambda: [Step("a", log, watch), Step("b", log, watch), Step("c", log, watch)]  # noqa: E731
    new_job(job_store)
    job = await JobRunner(job_store, make_executor(steps)).run(JOB)

    assert job.state is JobState.COMPLETED
    assert log == ["a", "b", "c"]
    assert checkpoints == [0, 1, 2]  # each step sees the previous one saved
    assert job.next_step == 3
    assert job.page_url == "https://example.test/c"
    assert job.booking_state["last_verified_action"] == "c"
    assert job.current_step is None
    assert states(job_store) == ["QUEUED", "RUNNING", "COMPLETED"]


async def test_restart_mid_job_resumes_from_the_checkpoint(tmp_path):
    url = f"sqlite:///{tmp_path / 'jobs.db'}"
    log: list[str] = []
    crash = {"armed": True}

    def maybe_crash(context):
        if crash["armed"]:
            raise ServerKilled()

    steps = lambda: [Step("a", log), Step("b", log), Step("c", log, maybe_crash), Step("d", log)]  # noqa: E731

    # First process: dies inside step "c".
    store = JobStore(url)
    new_job(store)
    with pytest.raises(ServerKilled):
        await JobRunner(store, make_executor(steps)).run(JOB)
    job = store.get(JOB)
    assert job.state is JobState.RUNNING
    assert (job.next_step, job.current_step) == (2, "c")
    store.dispose()

    # Second process: same database, nothing else carried over.
    crash["armed"] = False
    log.clear()
    store = JobStore(url)
    assert recover_interrupted_jobs(store) == [JOB]
    assert store.get(JOB).state is JobState.QUEUED

    executor = make_executor(steps)
    job = await JobRunner(store, executor).run(JOB)

    assert job.state is JobState.COMPLETED
    assert log == ["c", "d"]  # a and b are not run again; the interrupted c is
    assert executor.seen_inputs[0]["resume_from"] == 2
    assert executor.seen_inputs[0]["booking_state"]["last_verified_action"] == "b"
    assert job.booking_state["last_verified_action"] == "d"
    assert states(store) == ["QUEUED", "RUNNING", "QUEUED", "RUNNING", "COMPLETED"]
    store.dispose()


async def test_restart_during_an_irreversible_step_fails_instead_of_resuming(tmp_path):
    url = f"sqlite:///{tmp_path / 'jobs.db'}"
    log: list[str] = []

    def die(context):
        raise ServerKilled()

    steps = lambda: [Step("a", log), Step("pay", log, die, irreversible=True)]  # noqa: E731
    store = JobStore(url)
    new_job(store, dry_run=False)
    approve_job(store, JOB)
    with pytest.raises(ServerKilled):
        await JobRunner(store, make_executor(steps)).run(JOB)
    store.dispose()
    approvals.clear()

    store = JobStore(url)
    assert recover_interrupted_jobs(store) == []
    job = store.get(JOB)
    assert job.state is JobState.FAILED
    assert "irreversible step 'pay'" in job.errors[-1]
    store.dispose()


async def test_queued_jobs_are_started_after_restart(job_store):
    new_job(job_store, "first")
    new_job(job_store, "second")
    assert recover_interrupted_jobs(job_store) == ["first", "second"]


async def test_approval_survives_a_restart(job_store):
    log: list[str] = []
    steps = lambda: [Step("a", log), Step("pay", log, irreversible=True)]  # noqa: E731
    new_job(job_store, dry_run=False)
    approve_job(job_store, JOB)
    approvals.clear()  # the in-memory registry is gone after a restart

    job = await JobRunner(job_store, make_executor(steps)).run(JOB)
    assert job.state is JobState.COMPLETED
    assert log == ["a", "pay"]
    assert not approvals.is_approved(JOB)  # released once the job is final


async def test_needs_input_waits_then_resumes_at_the_same_step_with_the_answer(job_store):
    log: list[str] = []
    answers_seen: list = []

    def ask(context):
        answer = context.input_data.get("answers", {}).get("pick")
        answers_seen.append(answer)
        if answer is None:
            return StepResult.needs_input("Which seat?")
        return None

    steps = lambda: [Step("a", log), Step("pick", log, ask), Step("c", log)]  # noqa: E731
    new_job(job_store)
    runner = JobRunner(job_store, make_executor(steps))

    job = await runner.run(JOB)
    assert job.state is JobState.AWAITING_INPUT
    assert (job.question, job.waiting_step, job.next_step) == ("Which seat?", "pick", 1)

    with pytest.raises(JobConflict):
        approve_job(job_store, JOB)  # a dry run never needs approval
    job, start = answer_job(job_store, JOB, "A1")
    assert start and job.state is JobState.QUEUED and job.question is None

    job = await runner.run(JOB)
    assert job.state is JobState.COMPLETED
    assert log == ["a", "pick", "pick", "c"]
    assert answers_seen == [None, "A1"]


async def test_unapproved_irreversible_step_waits_for_approval_then_runs(job_store):
    log: list[str] = []
    steps = lambda: [Step("a", log), Step("b", log), Step("pay", log, irreversible=True)]  # noqa: E731
    new_job(job_store, dry_run=False)
    runner = JobRunner(job_store, make_executor(steps))

    job = await runner.run(JOB)
    assert job.state is JobState.AWAITING_APPROVAL
    assert job.waiting_step == "pay" and job.next_step == 2
    assert log == ["a", "b"]  # the irreversible step did not run

    job, start = approve_job(job_store, JOB)
    assert start and job.state is JobState.QUEUED
    job = await runner.run(JOB)
    assert job.state is JobState.COMPLETED
    assert log == ["a", "b", "pay"]


async def test_dry_run_stop_is_a_completed_job_not_a_wait(job_store):
    log: list[str] = []
    steps = lambda: [Step("a", log), Step("pay", log, irreversible=True)]  # noqa: E731
    new_job(job_store, dry_run=True)
    job = await JobRunner(job_store, make_executor(steps)).run(JOB)
    assert job.state is JobState.COMPLETED
    assert job.result["data"]["stopped_before_payment"] is True
    assert log == ["a"]


async def test_failed_step_fails_the_job(job_store):
    log: list[str] = []
    steps = lambda: [Step("a", log, lambda c: StepResult.failed("no seats"))]  # noqa: E731
    new_job(job_store)
    job = await JobRunner(job_store, make_executor(steps)).run(JOB)
    assert job.state is JobState.FAILED
    assert "no seats" in job.errors[0]


async def test_executor_exception_fails_the_job(job_store):
    async def broken(job, input_data):
        raise RuntimeError("browser would not start")

    new_job(job_store)
    job = await JobRunner(job_store, broken).run(JOB)
    assert job.state is JobState.FAILED
    assert job.errors == ["browser would not start"]


async def test_a_job_that_is_not_queued_is_not_run_again(job_store):
    calls = []

    async def executor(job, input_data):
        calls.append(job.id)
        return ExecutionOutcome(success=True)

    new_job(job_store)
    runner = JobRunner(job_store, executor)
    await runner.run(JOB)
    await runner.run(JOB)  # already COMPLETED
    assert calls == [JOB]
    assert await runner.run("missing") is None


# ---------------------------------------------------------------------------
# Cancel
# ---------------------------------------------------------------------------
async def test_cancel_while_running_stops_at_the_next_step_boundary(job_store):
    log: list[str] = []

    def cancel_now(context):
        job = cancel_job(job_store, JOB)
        assert job.state is JobState.RUNNING and job.cancel_requested
        return None

    steps = lambda: [Step("a", log), Step("b", log, cancel_now), Step("c", log)]  # noqa: E731
    new_job(job_store)
    job = await JobRunner(job_store, make_executor(steps)).run(JOB)

    assert job.state is JobState.CANCELLED
    assert log == ["a", "b"]  # b finished; c never started
    assert job.next_step == 2
    assert job.result["data"]["cancelled"] is True


async def test_cancel_a_queued_job_is_immediate_and_it_never_runs(job_store):
    calls = []

    async def executor(job, input_data):
        calls.append(job.id)
        return ExecutionOutcome(success=True)

    new_job(job_store)
    assert cancel_job(job_store, JOB).state is JobState.CANCELLED
    await JobRunner(job_store, executor).run(JOB)
    assert calls == []


async def test_cancel_a_waiting_job_revokes_its_approval(job_store):
    new_job(job_store, dry_run=False)
    _force(job_store, JOB, JobState.AWAITING_APPROVAL)
    approve_job(job_store, JOB)  # moves it to QUEUED
    assert cancel_job(job_store, JOB).state is JobState.CANCELLED
    assert not approvals.is_approved(JOB)


async def test_cancel_a_finished_job_is_a_conflict(job_store):
    new_job(job_store)
    _force(job_store, JOB, JobState.COMPLETED)
    with pytest.raises(JobConflict):
        cancel_job(job_store, JOB)


async def test_cancel_requested_before_a_restart_is_honoured(job_store):
    new_job(job_store)
    job_store.transition(JOB, JobState.RUNNING)
    cancel_job(job_store, JOB)
    assert recover_interrupted_jobs(job_store) == []
    assert job_store.get(JOB).state is JobState.CANCELLED


# ---------------------------------------------------------------------------
# HTTP API
# ---------------------------------------------------------------------------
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


BOOKING = {"city": "Mumbai", "movie": "Dune", "show_date": REQUEST.show_date.isoformat()}


class TestJobAPI:
    def test_submitted_job_is_stored(self, api, job_store):
        rid = api.post("/api/bookings/", json=BOOKING).json()["request_id"]
        job = job_store.get(rid)
        assert job.state is JobState.QUEUED and job.input["movie"] == "Dune"
        assert api.started == [rid]
        assert api.get(f"/api/bookings/{rid}").json()["status"] == "QUEUED"

    def test_waiting_job_shows_its_question_and_takes_an_answer(self, api, job_store):
        rid = api.post("/api/bookings/", json=BOOKING).json()["request_id"]
        job_store.transition(rid, JobState.RUNNING)
        job_store.transition(rid, JobState.AWAITING_INPUT, question="Which seat?", waiting_step="seats")

        body = api.get(f"/api/bookings/{rid}").json()
        assert (body["status"], body["question"], body["waiting_step"]) == (
            "AWAITING_INPUT", "Which seat?", "seats")

        r = api.post(f"/api/bookings/{rid}/answer", json={"answer": "A1"})
        assert r.status_code == 200 and r.json()["status"] == "QUEUED"
        assert job_store.get(rid).answers == {"seats": "A1"}
        assert api.started == [rid, rid]  # resumed

    def test_answer_when_not_waiting_is_409(self, api):
        rid = api.post("/api/bookings/", json=BOOKING).json()["request_id"]
        assert api.post(f"/api/bookings/{rid}/answer", json={"answer": "x"}).status_code == 409
        assert api.post("/api/bookings/nope/answer", json={"answer": "x"}).status_code == 404

    def test_approve_a_waiting_job_resumes_it(self, api, job_store):
        rid = api.post("/api/bookings/", json={**BOOKING, "dry_run": False}).json()["request_id"]
        job_store.transition(rid, JobState.RUNNING)
        job_store.transition(rid, JobState.AWAITING_APPROVAL, waiting_step="contact_details")
        r = api.post(f"/api/bookings/{rid}/approve")
        assert r.status_code == 200 and r.json()["status"] == "QUEUED"
        assert api.started == [rid, rid]

    def test_cancel(self, api, job_store):
        rid = api.post("/api/bookings/", json=BOOKING).json()["request_id"]
        r = api.post(f"/api/bookings/{rid}/cancel")
        assert r.status_code == 200 and r.json()["status"] == "CANCELLED"
        assert api.post(f"/api/bookings/{rid}/cancel").status_code == 409
        assert api.post("/api/bookings/nope/cancel").status_code == 404

    def test_cancel_running_job_is_deferred(self, api, job_store):
        rid = api.post("/api/bookings/", json=BOOKING).json()["request_id"]
        job_store.transition(rid, JobState.RUNNING)
        body = api.post(f"/api/bookings/{rid}/cancel").json()
        assert (body["status"], body["cancel_requested"]) == ("RUNNING", True)
        assert api.get(f"/api/bookings/{rid}").json()["cancel_requested"] is True


def test_server_startup_resumes_interrupted_jobs(monkeypatch, job_store):
    from fastapi.testclient import TestClient

    from app.api.endpoints import bookings
    from app.main import app

    started: list[str] = []

    async def fake_run_job(request_id):
        started.append(request_id)

    monkeypatch.setattr(bookings, "_run_job", fake_run_job)
    new_job(job_store)
    job_store.transition(JOB, JobState.RUNNING)
    job_store.update(JOB, next_step=4)

    with TestClient(app) as client:
        client.get("/health")  # let the startup tasks run
    assert started == [JOB]
    job = job_store.get(JOB)
    assert job.state is JobState.QUEUED and job.next_step == 4
