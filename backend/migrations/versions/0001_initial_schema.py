"""Initial schema: every table as of M17.

Before M17 each store created its own tables on first use, and M16 added
the ``owner`` columns in place. So this migration accepts a database that
already has some of these tables: it creates the tables, nullable columns
and indexes that are missing and leaves the rest alone. On an empty
database it simply creates everything.

Revision ID: 0001
Revises:
Create Date: 2026-12-25
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None


def _tables() -> list[tuple[str, list, list[tuple[str, list[str], bool]]]]:
    """(table, columns and constraints, indexes as (name, columns, unique)), in creation order."""
    tz = sa.DateTime(timezone=True)
    return [
        ("agent_sessions", [
            sa.Column("session_id", sa.String(), nullable=False),
            sa.Column("status", sa.String(), nullable=False),
            sa.Column("created_at", sa.DateTime(), nullable=True),
            sa.Column("updated_at", sa.DateTime(), nullable=True),
            sa.Column("goal", sa.JSON(), nullable=True),
            sa.Column("history", sa.JSON(), nullable=True),
            sa.Column("error_message", sa.String(), nullable=True),
            sa.PrimaryKeyConstraint("session_id"),
        ], []),
        ("conversation_tasks", [
            sa.Column("id", sa.String(length=64), nullable=False),
            sa.Column("version", sa.Integer(), nullable=False),
            sa.Column("owner", sa.String(length=64), nullable=True),
            sa.Column("plugin", sa.String(length=64), nullable=True),
            sa.Column("draft", sa.JSON(), nullable=True),
            sa.Column("question", sa.JSON(), nullable=True),
            sa.Column("messages", sa.JSON(), nullable=False),
            sa.Column("today", sa.String(length=10), nullable=True),
            sa.Column("explore_job_id", sa.String(length=64), nullable=True),
            sa.Column("commit_job_id", sa.String(length=64), nullable=True),
            sa.Column("chosen", sa.JSON(), nullable=True),
            sa.Column("outcome", sa.String(length=16), nullable=True),
            sa.Column("reply", sa.Text(), nullable=True),
            sa.Column("created_at", tz, nullable=False),
            sa.Column("updated_at", tz, nullable=False),
            sa.PrimaryKeyConstraint("id"),
        ], [("ix_conversation_tasks_owner", ["owner"], False)]),
        ("job_workers", [
            sa.Column("name", sa.String(length=128), nullable=False),
            sa.Column("started_at", tz, nullable=False),
            sa.Column("last_seen", tz, nullable=False),
            sa.Column("running", sa.Integer(), nullable=False),
            sa.PrimaryKeyConstraint("name"),
        ], []),
        ("jobs", [
            sa.Column("id", sa.String(length=64), nullable=False),
            sa.Column("state", sa.String(length=32), nullable=False),
            sa.Column("owner", sa.String(length=64), nullable=True),
            sa.Column("plugin", sa.String(length=64), nullable=False),
            sa.Column("workflow", sa.String(length=64), nullable=False),
            sa.Column("input", sa.JSON(), nullable=False),
            sa.Column("dry_run", sa.Boolean(), nullable=False),
            sa.Column("approved", sa.Boolean(), nullable=False),
            sa.Column("cancel_requested", sa.Boolean(), nullable=False),
            sa.Column("next_step", sa.Integer(), nullable=False),
            sa.Column("booking_state", sa.JSON(), nullable=True),
            sa.Column("page_url", sa.Text(), nullable=True),
            sa.Column("current_step", sa.String(length=64), nullable=True),
            sa.Column("current_step_irreversible", sa.Boolean(), nullable=False),
            sa.Column("waiting_step", sa.String(length=64), nullable=True),
            sa.Column("question", sa.Text(), nullable=True),
            sa.Column("answers", sa.JSON(), nullable=False),
            sa.Column("result", sa.JSON(), nullable=True),
            sa.Column("errors", sa.JSON(), nullable=False),
            sa.Column("created_at", tz, nullable=False),
            sa.Column("updated_at", tz, nullable=False),
            sa.PrimaryKeyConstraint("id"),
        ], [("ix_jobs_owner", ["owner"], False), ("ix_jobs_state", ["state"], False)]),
        ("recovery_fixes", [
            sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
            sa.Column("site", sa.String(length=255), nullable=False),
            sa.Column("plugin", sa.String(length=64), nullable=False),
            sa.Column("step", sa.String(length=64), nullable=False),
            sa.Column("actions", sa.JSON(), nullable=False),
            sa.Column("uses", sa.Integer(), nullable=False),
            sa.Column("created_at", tz, nullable=False),
            sa.Column("last_used_at", tz, nullable=False),
            sa.PrimaryKeyConstraint("id"),
        ], [("ix_recovery_fixes_site", ["site"], False)]),
        ("users", [
            sa.Column("id", sa.String(length=64), nullable=False),
            sa.Column("name", sa.String(length=64), nullable=False),
            sa.Column("token_hash", sa.String(length=64), nullable=False),
            sa.Column("disabled", sa.Boolean(), nullable=False),
            sa.Column("created_at", tz, nullable=False),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("name"),
        ], [("ix_users_token_hash", ["token_hash"], True)]),
        ("job_events", [
            sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
            sa.Column("job_id", sa.String(length=64), nullable=False),
            sa.Column("at", tz, nullable=False),
            sa.Column("kind", sa.String(length=32), nullable=False),
            sa.Column("step", sa.String(length=64), nullable=True),
            sa.Column("message", sa.Text(), nullable=True),
            sa.Column("data", sa.JSON(), nullable=False),
            sa.ForeignKeyConstraint(["job_id"], ["jobs.id"]),
            sa.PrimaryKeyConstraint("id"),
        ], [("ix_job_events_job_id", ["job_id"], False)]),
        ("job_transitions", [
            sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
            sa.Column("job_id", sa.String(length=64), nullable=False),
            sa.Column("from_state", sa.String(length=32), nullable=True),
            sa.Column("to_state", sa.String(length=32), nullable=False),
            sa.Column("reason", sa.Text(), nullable=True),
            sa.Column("at", tz, nullable=False),
            sa.ForeignKeyConstraint(["job_id"], ["jobs.id"]),
            sa.PrimaryKeyConstraint("id"),
        ], [("ix_job_transitions_job_id", ["job_id"], False)]),
    ]


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    for name, items, indexes in _tables():
        if not inspector.has_table(name):
            op.create_table(name, *items)
            present_indexes: set[str] = set()
        else:
            present = {c["name"] for c in inspector.get_columns(name)}
            for column in (i for i in items if isinstance(i, sa.Column)):
                if column.name in present:
                    continue
                if not column.nullable:
                    raise RuntimeError(f"{name}.{column.name} is missing and NOT NULL; migrate by hand.")
                with op.batch_alter_table(name) as batch:
                    batch.add_column(column)
            present_indexes = {i["name"] for i in inspector.get_indexes(name)}
        for index, columns, unique in indexes:
            if index not in present_indexes:
                op.create_index(index, name, columns, unique=unique)


def downgrade() -> None:
    for name, _, indexes in reversed(_tables()):
        for index, _, _ in indexes:
            op.drop_index(index, table_name=name)
        op.drop_table(name)
