"""M16: a user can't see, change or approve another user's task or job."""

from __future__ import annotations

import pytest

from tests.conversation.doubles import OPTIONS
from tests.security.conftest import headers

TODAY = "2026-12-24"


@pytest.fixture
def asha_at_approval(anon, users, stub):
    """Asha's task, stopped at the approval gate of its commit job."""
    a = headers(users["asha"])
    task = anon.post(
        "/api/tasks", json={"message": "I want to watch Dune in Mumbai tomorrow, 2 tickets", "today": TODAY}, headers=a
    ).json()
    tid = task["request_id"]
    assert anon.get(f"/api/tasks/{tid}", headers=a).json()["stage"] == "CHOOSING"
    anon.post(
        f"/api/tasks/{tid}/choose",
        json={"option_id": OPTIONS[0]["option_id"], "choice": ["L5", "L6"], "dry_run": False},
        headers=a,
    )
    task = anon.get(f"/api/tasks/{tid}", headers=a).json()
    assert task["stage"] == "AWAITING_APPROVAL"
    return task


def test_another_user_gets_404_for_every_action_on_the_task(anon, users, stub, asha_at_approval, job_store):
    task = asha_at_approval
    tid, explore, commit = task["request_id"], task["explore_job_id"], task["commit_job_id"]
    b = headers(users["ben"])
    for method, path, body in [
        ("GET", f"/api/tasks/{tid}", None),
        ("GET", f"/api/tasks/{tid}/stream", None),
        ("GET", f"/api/tasks/{tid}/trace", None),
        ("GET", f"/api/tasks/{tid}/screenshots", None),
        ("GET", f"/api/tasks/{tid}/screenshots/{explore}/0", None),
        ("POST", f"/api/tasks/{tid}/answer", {"answer": "tomorrow"}),
        ("POST", f"/api/tasks/{tid}/choose", {"option_id": OPTIONS[1]["option_id"], "choice": ["A1"]}),
        ("POST", f"/api/tasks/{tid}/approve", None),
        ("POST", f"/api/tasks/{tid}/cancel", None),
    ]:
        response = anon.request(method, path, json=body, headers=b)
        assert response.status_code == 404, (method, path, response.text)
        assert tid not in response.text or "not found" in response.text.lower()

    # Nothing Ben sent changed Asha's task: the commit still waits for her.
    a = headers(users["asha"])
    after = anon.get(f"/api/tasks/{tid}", headers=a).json()
    assert after["stage"] == "AWAITING_APPROVAL" and after["chosen"] == task["chosen"]
    job = job_store.get(commit)
    assert not job.approved and not job.cancel_requested and stub.booked == []


def test_the_owner_can_still_approve(anon, users, stub, asha_at_approval):
    tid = asha_at_approval["request_id"]
    a = headers(users["asha"])
    assert anon.post(f"/api/tasks/{tid}/approve", headers=a).status_code == 200
    assert anon.get(f"/api/tasks/{tid}", headers=a).json()["stage"] == "DONE"


def test_tasks_and_jobs_record_their_owner(anon, users, user_store, task_store, job_store, asha_at_approval):
    asha = user_store.by_name("asha")
    task = task_store.get(asha_at_approval["request_id"])
    assert task.owner == asha.id
    for job_id in (task.explore_job_id, task.commit_job_id):
        assert job_store.get(job_id).owner == asha.id


def test_metrics_count_only_the_users_own_jobs(anon, users, asha_at_approval):
    mine = anon.get("/api/metrics", headers=headers(users["asha"])).json()
    theirs = anon.get("/api/metrics", headers=headers(users["ben"])).json()
    assert mine["jobs"] == 2
    assert theirs["jobs"] == 0 and theirs["by_workflow"] == {}


def test_a_task_from_before_sign_in_existed_is_shown_to_nobody(anon, users, task_store):
    task_store.create("old-task", plugin="bookmyshow", messages=[])
    assert task_store.get("old-task").owner is None
    for name in ("asha", "ben"):
        assert anon.get("/api/tasks/old-task", headers=headers(users[name])).status_code == 404


def test_an_existing_database_gets_the_owner_columns(tmp_path):
    """A database made before M16 has no owner columns; the stores add them."""
    import sqlite3

    from app.conversation.store import TaskStore
    from app.jobs.store import JobStore

    path = tmp_path / "old.db"
    with sqlite3.connect(path) as db:
        db.execute(
            "CREATE TABLE conversation_tasks (id VARCHAR(64) PRIMARY KEY, version INTEGER NOT NULL, "
            "plugin VARCHAR(64), draft JSON, question JSON, messages JSON NOT NULL, today VARCHAR(10), "
            "explore_job_id VARCHAR(64), commit_job_id VARCHAR(64), chosen JSON, outcome VARCHAR(16), "
            "reply TEXT, created_at DATETIME NOT NULL, updated_at DATETIME NOT NULL)"
        )
        db.execute(
            "INSERT INTO conversation_tasks VALUES ('t-old', 1, 'bookmyshow', NULL, NULL, '[]', NULL, NULL, NULL, "
            "NULL, NULL, NULL, '2026-01-01 00:00:00', '2026-01-01 00:00:00')"
        )
        db.execute(
            "CREATE TABLE jobs (id VARCHAR(64) PRIMARY KEY, state VARCHAR(32) NOT NULL, plugin VARCHAR(64) NOT NULL, "
            "workflow VARCHAR(64) NOT NULL, input JSON NOT NULL, dry_run BOOLEAN NOT NULL, approved BOOLEAN NOT NULL, "
            "cancel_requested BOOLEAN NOT NULL, next_step INTEGER NOT NULL, booking_state JSON, page_url TEXT, "
            "current_step VARCHAR(64), current_step_irreversible BOOLEAN NOT NULL, waiting_step VARCHAR(64), "
            "question TEXT, answers JSON NOT NULL, result JSON, errors JSON NOT NULL, created_at DATETIME NOT NULL, "
            "updated_at DATETIME NOT NULL)"
        )
    url = f"sqlite:///{path}"
    tasks, jobs = TaskStore(url), JobStore(url)
    try:
        assert tasks.get("t-old").owner is None
        tasks.create("t-new", owner="u1", messages=[])
        assert tasks.get("t-new").owner == "u1"
        jobs.create("j-new", input={}, dry_run=True, plugin="p", workflow="w", owner="u1")
        assert jobs.get("j-new").owner == "u1" and [j.id for j in jobs.list_jobs(owner="u1")] == ["j-new"]
        TaskStore(url).dispose()  # a second start finds the columns there already
    finally:
        tasks.dispose()
        jobs.dispose()


def test_the_owner_of_a_task_cannot_be_changed(task_store):
    task = task_store.create("t1", owner="u1", messages=[])
    with pytest.raises(ValueError):
        task_store.update("t1", task.version, owner="u2")
