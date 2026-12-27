"""M19: the watch scheduler's state machine, on real (in-memory) stores and
real job runs with a scripted executor: no browser, no site, no network."""

from __future__ import annotations

from datetime import date, timedelta
from types import SimpleNamespace

import pytest

from app.api.plugin_runtime import manifests
from app.conversation.service import Conversations, Stage
from app.conversation.store import TaskStore
from app.jobs.runner import ExecutionOutcome, JobRunner
from app.jobs.states import JobState
from app.jobs.store import JobStore
from app.notifications import NotificationStore
from app.watches import WatchStatus, WatchStore
from app.watches.scheduler import WatchScheduler
from tests.conversation.doubles import OPTIONS, StubExecutor

TODAY = date(2026, 12, 27)
WATCH = "Tell me when tickets open for Dune in Mumbai on 2027-01-05, 2 tickets"
SETTINGS = SimpleNamespace(WATCH_POLL_SECONDS=30.0, WATCH_MAX_CHECKS_AT_ONCE=1, WATCH_MAX_ERRORS=3)


class World:
    def __init__(self) -> None:
        self.tasks = TaskStore("sqlite://")
        self.jobs = JobStore("sqlite://")
        self.watches = WatchStore("sqlite://")
        self.notes = NotificationStore("sqlite://")
        self.scheduler = WatchScheduler(self.watches, self.jobs, self.tasks, manifests, self.notes, SETTINGS)

    def service(self, owner: str = "u1") -> Conversations:
        return Conversations(self.tasks, self.jobs, manifests, owner=owner, watches=self.watches)

    async def watch(self, owner: str = "u1", message: str = WATCH):
        task, started = await self.service(owner).start(message=message, today=TODAY)
        assert started == [] and self.service(owner).stage(task) is Stage.WATCHING
        return task, self.watches.for_task(task.id)

    async def run(self, job_id: str, executor) -> None:
        await JobRunner(self.jobs, executor).run(job_id)

    def dispose(self) -> None:
        for store in (self.tasks, self.jobs, self.watches, self.notes):
            store.dispose()


@pytest.fixture
def world():
    w = World()
    yield w
    w.dispose()


def closed(reason: str = "2027-01-05 is not open for booking yet."):
    async def execute(job, input_data):
        return ExecutionOutcome(success=False, output={"message": reason, "data": {"unavailable": True}},
                                errors=[reason])
    return execute


async def one_check(world: World, watch, executor, at=None) -> list[str]:
    """Tick (a check is queued), run it with ``executor``, tick again."""
    at = at or world.watches.require(watch.id).next_check_at
    queued = world.scheduler.tick(at)
    assert len(queued) == 1, queued
    await world.run(queued[0], executor)
    return world.scheduler.tick(at)


async def test_a_watch_checks_cheaply_then_waits(world):
    task, watch = await world.watch()
    queued = world.scheduler.tick(watch.next_check_at)
    assert len(queued) == 1
    check = world.jobs.require(queued[0])
    assert check.dry_run and check.workflow == "explore_workflow" and check.owner == "u1"
    assert check.input["max_seat_maps"] == 0 and check.input["movie"] == "Dune"
    # Nothing new while the check is out.
    assert world.scheduler.tick(watch.next_check_at) == []


async def test_not_yet_schedules_the_next_check(world):
    task, watch = await world.watch()
    at = watch.next_check_at
    assert await one_check(world, watch, closed()) == []
    after = world.watches.require(watch.id)
    assert after.status is WatchStatus.ACTIVE and after.check_job_id is None
    assert after.checks == 1 and after.last_outcome == "not_yet"
    assert after.last_reason == "2027-01-05 is not open for booking yet."
    assert after.next_check_at == at + timedelta(seconds=watch.interval_seconds)
    assert world.scheduler.tick(at + timedelta(minutes=10)) == []  # not due yet
    assert world.notes.list("u1") == []
    assert world.service().stage(world.tasks.require(task.id)) is Stage.WATCHING


async def test_shows_listed_but_none_matching_is_not_yet(world):
    _, watch = await world.watch()
    await one_check(world, watch, StubExecutor(options=[{**OPTIONS[0], "matches_request": False}]))
    assert world.watches.require(watch.id).last_outcome == "not_yet"


async def test_open_fires_the_full_explore_and_notifies(world):
    task, watch = await world.watch()
    started = await one_check(world, watch, StubExecutor())
    assert len(started) == 1
    fired = world.watches.require(watch.id)
    assert fired.status is WatchStatus.FIRED and fired.last_outcome == "open"
    explore = world.jobs.require(started[0])
    assert explore.dry_run and explore.workflow == "explore_workflow"
    assert explore.input == world.watches.require(watch.id).input  # the full request, not the check's
    assert explore.input.get("max_seat_maps") != 0
    task = world.tasks.require(task.id)
    assert task.explore_job_id == explore.id and task.outcome is None and task.commit_job_id is None
    assert "are open" in task.messages[-1]["text"]
    [note] = world.notes.list("u1")
    assert note.title == "Tickets are open" and note.task_id == task.id and "Dune" in note.text
    # The explore runs like any other: the options wait in the task.
    stub = StubExecutor()
    await world.run(explore.id, stub)
    service = world.service()
    assert service.stage(task) is Stage.CHOOSING
    assert len(service.view(task)["options"]) == len(OPTIONS)
    # Nothing was chosen or booked, and the watch never checks again.
    assert stub.booked == [] and all(wf.startswith("explore") for _, wf, _ in stub.calls)
    assert world.scheduler.tick(fired.next_check_at + timedelta(days=1)) == []


async def test_errors_in_a_row_stop_the_watch(world):
    task, watch = await world.watch()
    failing = StubExecutor(explore_error="Timeout 30000ms exceeded")
    for n in range(1, 3):
        await one_check(world, watch, failing)
        assert world.watches.require(watch.id).errors_in_row == n
    await one_check(world, watch, closed())  # a good check resets the count
    assert world.watches.require(watch.id).errors_in_row == 0
    for _ in range(3):
        await one_check(world, watch, failing)
    stopped = world.watches.require(watch.id)
    assert stopped.status is WatchStatus.STOPPED
    task = world.tasks.require(task.id)
    assert world.service().stage(task) is Stage.FAILED and "Timeout" in task.reply
    assert [n.title for n in world.notes.list("u1")] == ["Stopped watching"]


async def test_a_check_that_asks_a_question_is_cancelled_and_stops_the_watch(world):
    task, watch = await world.watch()
    queued = world.scheduler.tick(watch.next_check_at)
    await world.run(queued[0], StubExecutor(explore_question="Which Dune?"))
    assert world.jobs.require(queued[0]).state is JobState.AWAITING_INPUT
    world.scheduler.tick(watch.next_check_at)
    assert world.jobs.require(queued[0]).state is JobState.CANCELLED
    assert world.watches.require(watch.id).status is WatchStatus.STOPPED
    assert world.service().stage(world.tasks.require(task.id)) is Stage.FAILED


async def test_a_lost_check_counts_as_an_error(world):
    _, watch = await world.watch()
    world.watches.update(watch.id, watch.version, check_job_id="gone")
    world.scheduler.tick(watch.next_check_at)
    after = world.watches.require(watch.id)
    assert after.errors_in_row == 1 and after.check_job_id is None and after.last_outcome == "error"


async def test_a_watch_expires_after_its_date(world):
    task, watch = await world.watch()
    assert watch.expires_at.date() <= date(2027, 1, 6)  # the day after the show, at the latest
    assert world.scheduler.tick(watch.expires_at - timedelta(seconds=1)) != []  # still checks before
    world.watches.update(watch.id, world.watches.require(watch.id).version, check_job_id=None)
    assert world.scheduler.tick(watch.expires_at) == []
    assert world.watches.require(watch.id).status is WatchStatus.EXPIRED
    task = world.tasks.require(task.id)
    assert world.service().stage(task) is Stage.DONE and "didn't open in time" in task.reply
    assert [n.title for n in world.notes.list("u1")] == ["Stopped watching"]


async def test_at_most_n_checks_at_once(world):
    _, first = await world.watch("u1")
    _, second = await world.watch("u2")
    at = max(first.next_check_at, second.next_check_at)
    assert len(world.scheduler.tick(at)) == 1
    assert world.scheduler.tick(at) == []
    checking = [w for w in world.watches.list(active=True) if w.check_job_id]
    assert len(checking) == 1


async def test_stopping_cancels_a_running_check_and_nothing_fires_later(world):
    task, watch = await world.watch()
    queued = world.scheduler.tick(watch.next_check_at)
    service = world.service()
    task = service.cancel(task.id)
    assert service.stage(task) is Stage.CANCELLED and task.reply == "Stopped watching."
    assert world.jobs.require(queued[0]).state is JobState.CANCELLED
    assert world.watches.require(watch.id).status is WatchStatus.CANCELLED
    assert world.scheduler.tick(watch.next_check_at + timedelta(days=1)) == []
    assert world.notes.list("u1") == []


async def test_a_task_ended_meanwhile_does_not_get_an_explore(world):
    task, watch = await world.watch()
    queued = world.scheduler.tick(watch.next_check_at)
    await world.run(queued[0], StubExecutor())
    # The user's cancel lands between the check finishing and the next tick.
    current = world.tasks.require(task.id)
    world.tasks.update(task.id, current.version, outcome="cancelled")
    assert world.scheduler.tick(watch.next_check_at) == []
    assert world.tasks.require(task.id).explore_job_id is None


def test_tick_if_due_is_throttled_and_never_raises(world):
    calls = []
    world.scheduler.tick = lambda now=None: calls.append(now) or []
    world.scheduler.tick_if_due()
    world.scheduler.tick_if_due()
    assert len(calls) == 1

    def boom(now=None):
        raise RuntimeError("database down")

    world.scheduler.tick = boom
    world.scheduler._last_tick = None
    assert world.scheduler.tick_if_due() == []


async def test_a_fired_watch_is_never_expired_later(world):
    task, watch = await world.watch()
    await one_check(world, watch, StubExecutor())
    assert world.scheduler.tick(watch.expires_at + timedelta(days=1)) == []
    assert world.watches.require(watch.id).status is WatchStatus.FIRED
    assert [n.title for n in world.notes.list("u1")] == ["Tickets are open"]
