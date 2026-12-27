"""M17: the migrations build the schema the models describe, and adopt older databases."""

from __future__ import annotations

import sqlite3

import pytest
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import create_engine, inspect, text

import app.auth.store  # noqa: F401  (every model registered on Base)
import app.conversation.store  # noqa: F401
import app.jobs.store  # noqa: F401
import app.notifications.store  # noqa: F401
import app.preferences.store  # noqa: F401
import app.recovery.fix_store  # noqa: F401
import app.watches.store  # noqa: F401
from app.auth.store import UserStore
from app.conversation.store import TaskStore
from app.database.migrate import downgrade, upgrade
from app.database.models import Base
from app.jobs.store import JobStore
from app.preferences import PreferenceStore
from app.recovery.fix_store import FixStore

TABLES = {
    "agent_sessions", "conversation_tasks", "job_events", "job_transitions", "job_workers",
    "jobs", "notifications", "recovery_fixes", "user_preferences", "users", "watches",
}
HEAD = "0003"


@pytest.fixture
def url(tmp_path):
    return f"sqlite:///{tmp_path / 'agentforge.db'}"


def differences(url: str) -> list:
    engine = create_engine(url)
    try:
        with engine.connect() as conn:
            return compare_metadata(MigrationContext.configure(conn), Base.metadata)
    finally:
        engine.dispose()


def tables(url: str) -> set[str]:
    engine = create_engine(url)
    try:
        return set(inspect(engine).get_table_names()) - {"alembic_version"}
    finally:
        engine.dispose()


def revision(url: str) -> str | None:
    engine = create_engine(url)
    try:
        with engine.connect() as conn:
            return MigrationContext.configure(conn).get_current_revision()
    finally:
        engine.dispose()


def test_models_cover_every_table():
    assert set(Base.metadata.tables) == TABLES


def test_upgrade_of_an_empty_database_matches_the_models(url):
    upgrade(url=url)
    assert tables(url) == TABLES
    assert differences(url) == []
    assert revision(url) == HEAD


def test_upgrade_twice_changes_nothing(url):
    upgrade(url=url)
    upgrade(url=url)
    assert differences(url) == []


def test_downgrade_then_upgrade(url):
    upgrade(url=url)
    downgrade("base", url=url)
    assert tables(url) == set()
    assert revision(url) is None
    upgrade(url=url)
    assert differences(url) == []


def test_adopts_a_database_the_stores_created(url):
    """Development databases were made by the stores; upgrade keeps their rows."""
    jobs = JobStore(url)
    jobs.create("j1", input={"a": 1}, dry_run=True, plugin="p", workflow="w", owner="u1")
    users = UserStore(url)
    users.create("asha")
    TaskStore(url).create("t1", plugin="bookmyshow", messages=[])
    FixStore(url)
    for store in (jobs, users):
        store.dispose()

    upgrade(url=url)
    assert differences(url) == []
    assert revision(url) == HEAD
    assert JobStore(url).require("j1").owner == "u1"
    assert UserStore(url).by_name("asha") is not None


def test_adopts_a_database_from_before_owners(url, tmp_path):
    """A pre-M16 database: jobs and tasks without the owner column."""
    path = tmp_path / "agentforge.db"
    JobStore(url).dispose()
    TaskStore(url)
    with sqlite3.connect(path) as db:
        db.execute("DROP INDEX ix_jobs_owner")
        db.execute("ALTER TABLE jobs DROP COLUMN owner")
        db.execute("DROP INDEX ix_conversation_tasks_owner")
        db.execute("ALTER TABLE conversation_tasks DROP COLUMN owner")
    upgrade(url=url)
    assert differences(url) == []


def test_refuses_to_invent_a_required_column(url, tmp_path):
    """A missing NOT NULL column can't be filled in automatically."""
    path = tmp_path / "agentforge.db"
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE job_workers (name VARCHAR(128) PRIMARY KEY)")
    with pytest.raises(RuntimeError, match="job_workers.started_at"):
        upgrade(url=url)


def test_stores_work_on_a_migrated_database(url):
    upgrade(url=url)
    jobs = JobStore(url)
    jobs.create("j1", input={}, dry_run=True, plugin="p", workflow="w")
    assert jobs.require("j1").state.value == "QUEUED"
    _, token = UserStore(url).create("asha")
    assert UserStore(url).by_token(token).name == "asha"
    assert differences(url) == []


def test_migration_reads_the_url_from_settings(monkeypatch, url):
    from app.core.config import settings

    monkeypatch.setattr(settings, "DATABASE_URL", url)
    upgrade()
    assert revision(url) == HEAD


def test_cli_migrate(monkeypatch, url):
    from typer.testing import CliRunner

    from app.cli import app as cli
    from app.core.config import settings

    monkeypatch.setattr(settings, "DATABASE_URL", url)
    result = CliRunner().invoke(cli, ["migrate"])
    assert result.exit_code == 0, result.output
    assert "upgraded to head" in result.output
    assert revision(url) == HEAD
    engine = create_engine(url)
    with engine.connect() as conn:
        assert conn.execute(text("SELECT COUNT(*) FROM jobs")).scalar() == 0
    engine.dispose()


def test_a_m17_database_gains_the_preferences_table(url):
    upgrade("0001", url=url)
    assert "user_preferences" not in tables(url)
    upgrade(url=url)
    assert revision(url) == HEAD
    assert "user_preferences" in tables(url)
    assert differences(url) == []
    store = PreferenceStore(url)
    store.put("u1", "bookmyshow", {"city": "Chennai"})
    assert store.get("u1", "bookmyshow") == {"city": "Chennai"}
    store.dispose()


def test_downgrade_to_m17_drops_only_the_newer_tables(url):
    upgrade(url=url)
    downgrade("0001", url=url)
    assert revision(url) == "0001"
    assert tables(url) == TABLES - {"user_preferences", "watches", "notifications"}


def test_a_m18_database_gains_watches_notifications_and_the_task_kind(url):
    upgrade("0002", url=url)
    assert not {"watches", "notifications"} & tables(url)
    upgrade(url=url)
    assert revision(url) == HEAD
    assert differences(url) == []
    from app.notifications import NotificationStore
    store = NotificationStore(url)
    store.add("u1", "Tickets are open", "Go")
    assert store.unread("u1") == 1
    store.dispose()


def test_0003_adopts_tables_and_a_column_the_stores_created(url):
    upgrade("0002", url=url)
    from app.notifications import NotificationStore
    from app.watches.store import WatchStore
    for store in (TaskStore(url), WatchStore(url), NotificationStore(url)):
        store.dispose()
    upgrade(url=url)
    assert revision(url) == HEAD
    assert differences(url) == []


def test_downgrade_to_m18_drops_only_the_m19_schema(url):
    upgrade(url=url)
    downgrade("0002", url=url)
    assert tables(url) == TABLES - {"watches", "notifications"}
    engine = create_engine(url)
    assert "kind" not in {c["name"] for c in inspect(engine).get_columns("conversation_tasks")}
    engine.dispose()
