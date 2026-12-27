"""M19: a watch on the offline fixture site, with real headless Chromium and
the production executor. Nothing leaves this machine.

The site lists 7 days. A watch for a day beyond them checks and finds it
not open; when the site's calendar moves on (``site.today``) the next check
finds it open, the watch fires, and the full explore leaves the options in
the task. A movie page with no Book tickets button ("coming soon") is not
open either, and is not an error.
"""

from __future__ import annotations

from datetime import date, timedelta

import pytest

from app.api.plugin_runtime import manifests
from app.conversation.service import Conversations, Stage
from app.jobs.runner import JobRunner
from app.watches import WatchStatus
from app.watches.scheduler import WatchScheduler
from tests.fixture_site import data

TODAY = date.today()
LATER = TODAY + timedelta(days=data.DAYS_SHOWN + 2)  # not listed yet
MOVIE = data.MOVIES[0]


@pytest.fixture
def calendar(on_fixture_site):
    """Lets a test move the site's calendar or switch its variant; restored after."""
    site = on_fixture_site
    saved = (site.today, site.variant)
    yield site
    site.today, site.variant = saved


@pytest.fixture
def world(task_store, job_store, watch_store, notification_store):
    from types import SimpleNamespace

    settings = SimpleNamespace(WATCH_POLL_SECONDS=0.0, WATCH_MAX_CHECKS_AT_ONCE=1, WATCH_MAX_ERRORS=5)
    scheduler = WatchScheduler(watch_store, job_store, task_store, manifests, notification_store, settings)
    service = Conversations(task_store, job_store, manifests, owner="u1", watches=watch_store)
    return SimpleNamespace(service=service, scheduler=scheduler, jobs=job_store, watches=watch_store,
                           notes=notification_store, tasks=task_store)


def _executor():
    from app.api.plugin_runtime import execute_job_in_browser

    return execute_job_in_browser


async def _watch(world):
    message = f"Tell me when tickets open for {MOVIE.title} in Chennai on {LATER.isoformat()}, 2 tickets"
    task, started = await world.service.start(message=message, today=TODAY)
    assert started == [] and world.service.stage(task) is Stage.WATCHING, world.service.view(task)
    return task, world.watches.for_task(task.id)


async def _check(world, watch) -> list[str]:
    at = world.watches.require(watch.id).next_check_at
    [check_id] = world.scheduler.tick(at)
    await JobRunner(world.jobs, _executor()).run(check_id)
    return world.scheduler.tick(at)


async def test_a_watch_fires_when_its_day_opens(calendar, world):
    task, watch = await _watch(world)

    assert await _check(world, watch) == []
    waiting = world.watches.require(watch.id)
    assert waiting.status is WatchStatus.ACTIVE and waiting.last_outcome == "not_yet", waiting
    assert "not open for booking yet" in waiting.last_reason

    calendar.today = LATER - timedelta(days=2)  # now within the listed days
    [explore_id] = await _check(world, watch)
    assert world.watches.require(watch.id).status is WatchStatus.FIRED
    assert [n.title for n in world.notes.list("u1")] == ["Tickets are open"]

    explore = await JobRunner(world.jobs, _executor()).run(explore_id)
    assert explore.result and explore.result["data"]["options"], explore.errors
    task = world.tasks.require(task.id)
    view = world.service.view(task)
    assert view["stage"] == "CHOOSING", view
    assert view["options"] and all(o["date"] == LATER.isoformat() for o in view["options"])
    # Only the read-only explore ran: nothing chosen, nothing booked.
    assert explore.workflow == "explore_workflow" and explore.dry_run and task.commit_job_id is None


async def test_coming_soon_is_not_open_and_not_an_error(calendar, world):
    calendar.variant = "coming_soon"
    calendar.today = LATER - timedelta(days=2)
    _, watch = await _watch(world)
    assert await _check(world, watch) == []
    after = world.watches.require(watch.id)
    assert after.status is WatchStatus.ACTIVE and after.last_outcome == "not_yet", after
    assert after.errors_in_row == 0 and "no Book tickets button" in after.last_reason
