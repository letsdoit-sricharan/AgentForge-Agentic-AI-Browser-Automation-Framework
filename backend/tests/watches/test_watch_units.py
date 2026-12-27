"""M19: the pieces of watch-and-act on their own: the intent, the watch
store (optimistic writes, the check claim), the plugin's classification."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import pytest

from app.plugins.bookmyshow.conversation import CONVERSATION, classify_check, describe_watch, watch_check_input
from app.watches import StaleWatch, WatchNotFound, WatchStatus, WatchStore, is_watch_message

NOW = datetime(2026, 12, 27, 10, 0, tzinfo=timezone.utc)


@pytest.mark.parametrize("message", [
    "Tell me when tickets open for Dune in Mumbai",
    "notify me once Starfall is available on Friday",
    "Let me know as soon as bookings open",
    "please alert me if tickets for Dune go on sale",
    "keep checking for Dune tickets on 5 Jan",
    "watch for tickets for Starfall",
    "book Dune when tickets open",
])
def test_watch_requests_are_recognised(message):
    assert is_watch_message(message)


@pytest.mark.parametrize("message", [
    "I want to watch Dune in Mumbai tomorrow",
    "when does Starfall start?",
    "2 tickets for when it's showing on Friday",
    "tell me about Dune",
    "remember I live in Chennai",
])
def test_ordinary_requests_are_not_watches(message):
    assert not is_watch_message(message)


# ------------------------------------------------------------------ store
@pytest.fixture
def store():
    s = WatchStore("sqlite://")
    yield s
    s.dispose()


def make(store, owner="u1", task_id="t1", due=NOW):
    return store.create(
        f"w-{task_id}", owner=owner, plugin="bookmyshow", task_id=task_id, input={"movie": "Dune"},
        interval_seconds=1800, next_check_at=due, expires_at=NOW + timedelta(days=3),
    )


def test_create_read_and_list(store):
    watch = make(store)
    assert watch.status is WatchStatus.ACTIVE and watch.version == 1
    assert watch.next_check_at.tzinfo is not None  # SQLite's naive datetimes come back as UTC
    assert store.for_task("t1").id == watch.id
    make(store, owner="u2", task_id="t2")
    assert [w.task_id for w in store.list("u1")] == ["t1"]
    assert len(store.list(active=True)) == 2
    assert watch.to_dict()["checking"] is False


def test_updates_are_optimistic(store):
    watch = make(store)
    store.update(watch.id, watch.version, checks=1)
    with pytest.raises(StaleWatch):
        store.update(watch.id, watch.version, checks=2)
    with pytest.raises(WatchNotFound):
        store.update("nope", 1, checks=1)
    with pytest.raises(ValueError):
        store.update(watch.id, 2, owner="someone else")


def test_only_one_claim_of_a_due_check_wins(store):
    watch = make(store)
    assert store.claim_check(watch.id, "job-a", NOW)
    assert not store.claim_check(watch.id, "job-b", NOW)
    assert store.require(watch.id).check_job_id == "job-a"


def test_a_check_is_not_claimed_early_or_after_the_watch_ends(store):
    early = make(store, task_id="t1", due=NOW + timedelta(minutes=5))
    assert not store.claim_check(early.id, "job", NOW)
    ended = make(store, task_id="t2")
    store.update(ended.id, ended.version, status=WatchStatus.CANCELLED)
    assert not store.claim_check(ended.id, "job", NOW)


def test_final_statuses():
    assert not WatchStatus.ACTIVE.is_final
    assert all(s.is_final for s in WatchStatus if s is not WatchStatus.ACTIVE)


# ------------------------------------------------- the plugin's watch hooks
def test_bookmyshow_can_be_watched():
    assert CONVERSATION.watch is not None
    assert watch_check_input({"movie": "Dune", "max_seat_maps": 3})["max_seat_maps"] == 0


def explored(*matches: bool) -> dict:
    return {"data": {"options": [{"option_id": f"o{i}", "matches_request": m} for i, m in enumerate(matches)]}}


@pytest.mark.parametrize("state, result, errors, outcome", [
    ("COMPLETED", explored(True, False), [], "open"),
    ("COMPLETED", explored(False), [], "not_yet"),
    ("COMPLETED", explored(), [], "not_yet"),
    ("FAILED", {"data": {"unavailable": True}}, ["2027-01-05 is not open for booking yet"], "not_yet"),
    ("FAILED", {"data": {}}, ["Timeout 30000ms exceeded"], "error"),
    ("FAILED", None, [], "error"),
    ("AWAITING_INPUT", None, [], "stuck"),
    ("AWAITING_APPROVAL", None, [], "stuck"),
    ("CANCELLED", None, [], "error"),
])
def test_classify_check(state, result, errors, outcome):
    assert classify_check(state, result, errors).outcome == outcome


def test_a_page_that_said_no_keeps_its_reason():
    check = classify_check("FAILED", {"data": {"unavailable": True}}, ["2027-01-05 is not open for booking yet."])
    assert check.reason == "2027-01-05 is not open for booking yet."


def test_describe_watch():
    request = {"movie": "Starfall", "city": "Chennai", "show_date": "2026-12-25",
               "preferred_theatre": "Regal Talkies", "language": "Hindi"}
    assert describe_watch(request) == "Starfall in Chennai on Fri 25 Dec at Regal Talkies in Hindi"
    assert CONVERSATION.watch.until(request) == date(2026, 12, 25)


def test_a_bad_watch_hook_is_refused():
    from app.plugins.interfaces.manifest import ConversationSpec, WatchSpec, manifest_problems
    from tests.conversation.test_conversation_units import _plugin_with, _understand

    spec = ConversationSpec(understand=_understand, watch=WatchSpec(
        check_input=None, classify=classify_check, until=lambda r: date.today(), describe=describe_watch))
    assert any("conversation.watch needs callable" in p for p in manifest_problems(_plugin_with(spec)))


def test_active_lists_only_watches_still_running(store):
    running = make(store, task_id="t1")
    ended = make(store, task_id="t2")
    store.update(ended.id, ended.version, status=WatchStatus.FIRED)
    assert [w.id for w in store.list(active=True)] == [running.id]
    assert len(store.list()) == 2
