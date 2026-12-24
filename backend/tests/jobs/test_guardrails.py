"""M14: per-job limits, idempotent commit steps, the job trace and metrics.

The real JobRunner, JobGuard and BookingWorkflow step loop run against an
in-memory job database; steps and LLM providers are fakes. Running time is
a fake clock the steps move forward, so no test waits for a real limit.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from pydantic import BaseModel

from app.core.config import settings
from app.jobs import guard as guard_module
from app.jobs import store as trace
from app.jobs.observability import job_metrics, job_trace
from app.jobs.runner import ExecutionOutcome, JobRunner, answer_job, cancel_job
from app.jobs.states import JobState
from app.jobs.store import JobEvent
from app.llm import LLMBudgetExceeded, LLMResult, LLMUsage, job_llm_client
from app.llm.budget import current_job_budget
from app.llm.client import LLMClient
from app.plugin_framework.safety import approvals
from tests.jobs.test_jobs import JOB, Step, make_executor, new_job, states


@pytest.fixture(autouse=True)
def clean_approvals():
    approvals.clear()
    yield
    approvals.clear()


@pytest.fixture
def clock(monkeypatch):
    """Running time as the guard sees it; tests move it with ``clock.now += s``."""
    fake = SimpleNamespace(now=1000.0)
    monkeypatch.setattr(guard_module, "time", SimpleNamespace(monotonic=lambda: fake.now))
    return fake


def kinds(store, job_id=JOB) -> list[str]:
    return [e.kind for e in store.events(job_id)]


def advance(clock, seconds):
    def action(context):
        clock.now += seconds
    return action


# ---------------------------------------------------------------------------
# Time limit
# ---------------------------------------------------------------------------
async def test_over_time_the_job_stops_at_the_next_step_boundary(job_store, clock, monkeypatch):
    monkeypatch.setattr(settings, "JOB_MAX_RUN_SECONDS", 50.0)
    log: list[str] = []
    steps = lambda: [Step("a", log), Step("b", log, advance(clock, 100)), Step("c", log)]  # noqa: E731
    new_job(job_store)

    job = await JobRunner(job_store, make_executor(steps)).run(JOB)

    assert job.state is JobState.FAILED  # a limit, not the user's cancel
    assert log == ["a", "b"]
    reason = "The job reached its time limit (50 s of running)."
    assert job.errors == [reason]
    assert states(job_store)[-1] == "FAILED" and job_store.transitions(JOB)[-1].reason == reason
    limit = [e for e in job_store.events(JOB) if e.kind == trace.LIMIT_REACHED]
    assert len(limit) == 1 and limit[0].data["limit"] == "time"
    assert job_store.usage(JOB).run_seconds == pytest.approx(100.0)


async def test_a_user_cancel_still_wins_over_a_limit(job_store, clock, monkeypatch):
    monkeypatch.setattr(settings, "JOB_MAX_RUN_SECONDS", 50.0)
    log: list[str] = []

    def cancel_and_overrun(context):
        clock.now += 100
        cancel_job(job_store, JOB)

    steps = lambda: [Step("a", log, cancel_and_overrun), Step("b", log)]  # noqa: E731
    new_job(job_store)
    job = await JobRunner(job_store, make_executor(steps)).run(JOB)
    assert job.state is JobState.CANCELLED and log == ["a"]


async def test_running_time_is_summed_over_runs_and_waiting_does_not_count(job_store, clock, monkeypatch):
    monkeypatch.setattr(settings, "JOB_MAX_RUN_SECONDS", 50.0)
    log: list[str] = []
    from app.plugin_framework.steps.step_result import StepResult

    def ask_once(context):
        clock.now += 30
        if "q" not in (context.input_data.get("answers") or {}):
            return StepResult.needs_input("Which one?")
        return None

    steps = lambda: [Step("q", log, ask_once), Step("b", log), Step("c", log)]  # noqa: E731
    new_job(job_store)
    runner = JobRunner(job_store, make_executor(steps))

    job = await runner.run(JOB)
    assert job.state is JobState.AWAITING_INPUT
    clock.now += 10_000  # the user takes their time: not running time
    answer_job(job_store, JOB, "the first")
    job = await runner.run(JOB)
    # 30 s in the first run + 30 s in the second: over 50 s after step q.
    assert job.state is JobState.FAILED and "time limit" in job.errors[0]
    assert log == ["q", "q"]
    assert job_store.usage(JOB).run_seconds == pytest.approx(60.0)
    assert job_store.usage(JOB).runs == 2


async def test_a_job_with_no_time_left_does_not_start(job_store, monkeypatch):
    monkeypatch.setattr(settings, "JOB_MAX_RUN_SECONDS", 50.0)
    new_job(job_store)
    job_store.add_event(JOB, JobEvent(trace.RUN_ENDED, data={"seconds": 60}))
    called = []

    async def executor(job, input_data):
        called.append(job.id)
        return ExecutionOutcome(success=True)

    job = await JobRunner(job_store, executor).run(JOB)
    assert job.state is JobState.FAILED and called == []
    assert "time limit" in job.errors[-1]


async def test_a_run_that_ignores_the_boundary_is_stopped_after_the_grace(job_store, monkeypatch):
    monkeypatch.setattr(settings, "JOB_MAX_RUN_SECONDS", 0.05)
    monkeypatch.setattr(settings, "JOB_HARD_STOP_GRACE_SECONDS", 0.05)
    new_job(job_store, dry_run=False)
    closed = []

    async def stuck(job, input_data):
        await input_data["job_control"].step_started(3, "contact_details", True)
        try:
            await asyncio.sleep(30)
        finally:
            closed.append("browser closed")  # the executor's cleanup still runs
        return ExecutionOutcome(success=True)

    job = await asyncio.wait_for(JobRunner(job_store, stuck).run(JOB), timeout=10)
    assert job.state is JobState.FAILED and closed == ["browser closed"]
    assert "irreversible step 'contact_details'" in job.errors[-1]
    assert "may or may not have taken effect" in job.errors[-1]
    assert job.current_step is None and not job.current_step_irreversible
    assert kinds(job_store)[-1] == trace.RUN_ENDED


# ---------------------------------------------------------------------------
# LLM budget: one per job, across clients and runs
# ---------------------------------------------------------------------------
class Reply(BaseModel):
    ok: bool = True


class Provider(LLMClient):
    """Answers every call; each costs ``cost`` dollars and 120 tokens."""

    name = "paid"

    def __init__(self, cost: float = 0.0) -> None:
        self.cost = cost
        self.calls = 0

    async def complete_json(self, schema, *, system, user, images=()):
        self.calls += 1
        return LLMResult(
            schema(), LLMUsage(calls=1, prompt_tokens=100, completion_tokens=20, cost_usd=self.cost),
            provider="paid", model="m1",
        )


@pytest.fixture
def provider(monkeypatch):
    from app.llm import factory

    found = Provider()
    monkeypatch.setattr(factory, "build_llm_client", lambda settings=None: found)
    return found


def llm_executor(calls_per_run: int, outcomes: list[str], *, ask_first: bool = False):
    """Each run makes ``calls_per_run`` calls, alternating between two clients."""

    async def executor(job, input_data):
        clients = [job_llm_client(), job_llm_client()]
        for i in range(calls_per_run):
            try:
                await clients[i % 2].complete_json(Reply, system="s", user="u")
                outcomes.append("ok")
            except LLMBudgetExceeded:
                outcomes.append("refused")
        if ask_first and not input_data["answers"]:
            return ExecutionOutcome(success=False, output={"data": {"needs_input": True, "step": "q", "question": "?"}})
        return ExecutionOutcome(success=True, output={"data": {}})

    return executor


async def test_every_client_in_a_job_shares_one_budget(job_store, provider, monkeypatch):
    monkeypatch.setattr(settings, "LLM_JOB_MAX_CALLS", 3)
    new_job(job_store)
    outcomes: list[str] = []
    job = await JobRunner(job_store, llm_executor(5, outcomes)).run(JOB)

    assert job.state is JobState.COMPLETED  # callers fall back to rules
    assert outcomes == ["ok", "ok", "ok", "refused", "refused"] and provider.calls == 3
    assert kinds(job_store).count(trace.LLM_CALL) == 3
    assert kinds(job_store).count(trace.LLM_REFUSED) == 2
    call = next(e for e in job_store.events(JOB) if e.kind == trace.LLM_CALL)
    assert (call.data["provider"], call.data["model"], call.data["tokens"]) == ("paid", "m1", 120)
    assert job_store.usage(JOB).llm_calls == 3 and job_store.usage(JOB).llm_tokens == 360
    assert current_job_budget.get() is None  # nothing leaks out of the run


async def test_a_resumed_job_cannot_spend_its_budget_again(job_store, provider, monkeypatch):
    monkeypatch.setattr(settings, "LLM_JOB_MAX_CALLS", 3)
    new_job(job_store)
    outcomes: list[str] = []
    runner = JobRunner(job_store, llm_executor(2, outcomes, ask_first=True))

    assert (await runner.run(JOB)).state is JobState.AWAITING_INPUT
    answer_job(job_store, JOB, "yes")
    assert (await runner.run(JOB)).state is JobState.COMPLETED
    assert outcomes == ["ok", "ok", "ok", "refused"] and provider.calls == 3


async def test_the_token_limit_holds_across_the_job(job_store, provider, monkeypatch):
    monkeypatch.setattr(settings, "LLM_JOB_MAX_TOKENS", 200)
    new_job(job_store)
    outcomes: list[str] = []
    await JobRunner(job_store, llm_executor(3, outcomes)).run(JOB)
    assert outcomes == ["ok", "ok", "refused"]  # 240 tokens after two calls


async def test_the_cost_limit_stops_paid_calls(job_store, provider, monkeypatch):
    monkeypatch.setattr(settings, "LLM_JOB_MAX_COST_USD", 0.05)
    provider.cost = 0.03
    new_job(job_store)
    outcomes: list[str] = []
    await JobRunner(job_store, llm_executor(4, outcomes)).run(JOB)
    assert outcomes == ["ok", "ok", "refused", "refused"]
    assert job_store.usage(JOB).llm_cost_usd == pytest.approx(0.06)
    refused = next(e for e in job_store.events(JOB) if e.kind == trace.LLM_REFUSED)
    assert "$0.0600 of $0.0500" in refused.message


async def test_free_calls_never_count_against_the_cost_limit(job_store, provider, monkeypatch):
    monkeypatch.setattr(settings, "LLM_JOB_MAX_COST_USD", 0.0)
    new_job(job_store)
    outcomes: list[str] = []
    await JobRunner(job_store, llm_executor(4, outcomes)).run(JOB)
    assert outcomes == ["ok"] * 4


async def test_outside_a_job_each_client_has_its_own_budget(provider, monkeypatch):
    monkeypatch.setattr(settings, "LLM_JOB_MAX_CALLS", 1)
    for _ in range(3):
        await job_llm_client().complete_json(Reply, system="s", user="u")
    assert provider.calls == 3


async def test_a_failing_trace_write_never_fails_the_job(job_store, provider, monkeypatch):
    new_job(job_store)

    def broken(job_id, event):
        raise RuntimeError("disk full")

    monkeypatch.setattr(job_store, "add_event", broken)
    outcomes: list[str] = []
    job = await JobRunner(job_store, llm_executor(2, outcomes)).run(JOB)
    assert job.state is JobState.COMPLETED and outcomes == ["ok", "ok"]


# ---------------------------------------------------------------------------
# Idempotency: an irreversible step that took effect is never run again
# ---------------------------------------------------------------------------
def commit_steps(log):
    return lambda: [Step("a", log), Step("pay", log, irreversible=True), Step("d", log)]


async def test_retrying_a_completed_commit_step_is_a_no_op(job_store):
    """The orchestrator may run the workflow again with the same input after an
    error; the irreversible step that already took effect is skipped."""
    log: list[str] = []
    inner = make_executor(commit_steps(log))

    async def retried(job, input_data):
        await inner(job, input_data)
        return await inner(job, input_data)  # same resume point: a retry

    new_job(job_store, dry_run=False)
    job_store.update(JOB, approved=True)
    job = await JobRunner(job_store, retried).run(JOB)

    assert job.state is JobState.COMPLETED
    assert log == ["a", "pay", "d", "a", "d"]  # reversible steps may run again; pay never
    skipped = [e for e in job_store.events(JOB) if e.kind == trace.STEP_SKIPPED]
    assert [e.step for e in skipped] == ["pay"]


async def test_a_checkpointed_commit_step_is_skipped_whatever_the_resume_point(job_store):
    log: list[str] = []
    new_job(job_store, dry_run=False)
    job_store.update(
        JOB, approved=True, next_step=0,
        event=JobEvent(trace.CHECKPOINT, "pay", None, {"index": 1, "irreversible": True}),
    )
    job = await JobRunner(job_store, make_executor(commit_steps(log))).run(JOB)
    assert job.state is JobState.COMPLETED and log == ["a", "d"]


async def test_a_commit_step_that_did_not_finish_is_not_marked_done(job_store):
    log: list[str] = []
    from app.plugin_framework.steps.step_result import StepResult

    steps = lambda: [Step("a", log), Step("pay", log, lambda c: StepResult.failed("declined"),  # noqa: E731
                                          irreversible=True)]
    new_job(job_store, dry_run=False)
    job_store.update(JOB, approved=True)
    job = await JobRunner(job_store, make_executor(steps)).run(JOB)
    assert job.state is JobState.FAILED
    assert job_store.succeeded_steps(JOB) == {"a"}


async def test_the_checkpoint_and_its_record_are_written_together(job_store):
    log: list[str] = []
    new_job(job_store, dry_run=False)
    job_store.update(JOB, approved=True)
    await JobRunner(job_store, make_executor(commit_steps(log))).run(JOB)
    checkpoints = [e for e in job_store.events(JOB) if e.kind == trace.CHECKPOINT]
    assert [(e.step, e.data["index"], e.data["irreversible"]) for e in checkpoints] == [
        ("a", 0, False), ("pay", 1, True), ("d", 2, False)
    ]


# ---------------------------------------------------------------------------
# Trace and metrics
# ---------------------------------------------------------------------------
async def test_every_job_has_a_readable_trace(job_store, clock):
    log: list[str] = []
    steps = lambda: [Step("a", log, advance(clock, 2)), Step("b", log, advance(clock, 3))]  # noqa: E731
    new_job(job_store)
    await JobRunner(job_store, make_executor(steps)).run(JOB)

    found = job_trace(job_store, job_store.require(JOB))
    assert found["state"] == "COMPLETED" and found["usage"]["runs"] == 1
    assert found["usage"]["run_seconds"] == pytest.approx(5.0)
    assert found["limits"]["run_seconds"] == {"used": 5.0, "max": settings.JOB_MAX_RUN_SECONDS}
    texts = [entry["text"] for entry in found["timeline"]]
    assert texts[0] == "QUEUED: submitted"
    assert "QUEUED -> RUNNING: started" in texts
    assert "Run started." in texts
    assert "Step 'a' succeeded in 2.0 s." in texts and "Step 'b' succeeded in 3.0 s." in texts
    assert "Progress saved after step 'b'." in texts
    assert any(t.startswith("Workflow completed") for t in texts)
    assert "Run ended after 5.0 s." in texts
    assert texts[-1].startswith("RUNNING -> COMPLETED") or texts[-1] == "Run ended after 5.0 s."
    order = [t for t in texts if t.startswith("Step '")]
    assert order == ["Step 'a' started.", "Step 'a' succeeded in 2.0 s.",
                     "Step 'b' started.", "Step 'b' succeeded in 3.0 s."]
    times = [entry["at"] for entry in found["timeline"]]
    assert times == sorted(times)


async def test_a_failed_step_is_in_the_trace_with_its_reason(job_store):
    from app.plugin_framework.steps.step_result import StepResult

    log: list[str] = []
    steps = lambda: [Step("a", log, lambda c: StepResult.failed("no such movie"))]  # noqa: E731
    new_job(job_store)
    await JobRunner(job_store, make_executor(steps)).run(JOB)
    texts = [e["text"] for e in job_trace(job_store, job_store.require(JOB))["timeline"]]
    assert any(t.startswith("Step 'a' failed:") and "no such movie" in t for t in texts)


async def test_metrics_sum_every_job(job_store, clock, provider):
    log: list[str] = []
    ok = make_executor(lambda: [Step("a", log, advance(clock, 4))])

    async def ok_with_llm(job, input_data):
        await job_llm_client().complete_json(Reply, system="s", user="u")
        return await ok(job, input_data)

    from app.plugin_framework.steps.step_result import StepResult

    bad = make_executor(lambda: [Step("a", log, lambda c: StepResult.failed("boom"))])
    for job_id, executor in [("j1", ok_with_llm), ("j2", ok), ("j3", bad)]:
        new_job(job_store, job_id)
        await JobRunner(job_store, executor).run(job_id)
    job_store.create("j4", input={}, dry_run=True, plugin="pricecheck", workflow="lookup_workflow")

    found = job_metrics(job_store)
    assert found["jobs"] == 4 and found["finished"] == 3
    assert found["by_state"]["COMPLETED"] == 2 and found["by_state"]["FAILED"] == 1
    assert found["by_state"]["QUEUED"] == 1
    assert found["success_rate"] == pytest.approx(2 / 3, abs=1e-4)
    assert found["run_seconds"]["max"] == pytest.approx(4.0)
    assert found["llm"] == {"calls": 1, "tokens": 120, "cost_usd": 0.0}
    assert found["limits_reached"] == 0
    assert set(found["by_workflow"]) == {"bookmyshow/booking_workflow", "pricecheck/lookup_workflow"}
    assert found["by_workflow"]["pricecheck/lookup_workflow"]["success_rate"] is None


def test_metrics_of_no_jobs(job_store):
    found = job_metrics(job_store)
    assert found["jobs"] == 0 and found["success_rate"] is None and found["run_seconds"] is None
