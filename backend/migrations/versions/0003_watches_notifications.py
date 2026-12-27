"""Watches, in-app notifications, and the task's kind (M19).

Like 0002, it accepts a database where the stores already created these
tables or the column.

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-27
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None

tz = sa.DateTime(timezone=True)


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if "kind" not in {c["name"] for c in inspector.get_columns("conversation_tasks")}:
        with op.batch_alter_table("conversation_tasks") as batch:
            batch.add_column(sa.Column("kind", sa.String(length=16), nullable=True))
    if not inspector.has_table("watches"):
        op.create_table(
            "watches",
            sa.Column("id", sa.String(length=64), nullable=False),
            sa.Column("version", sa.Integer(), nullable=False),
            sa.Column("owner", sa.String(length=64), nullable=False),
            sa.Column("plugin", sa.String(length=64), nullable=False),
            sa.Column("task_id", sa.String(length=64), nullable=False),
            sa.Column("input", sa.JSON(), nullable=False),
            sa.Column("status", sa.String(length=16), nullable=False),
            sa.Column("interval_seconds", sa.Integer(), nullable=False),
            sa.Column("next_check_at", tz, nullable=False),
            sa.Column("expires_at", tz, nullable=False),
            sa.Column("check_job_id", sa.String(length=64), nullable=True),
            sa.Column("checks", sa.Integer(), nullable=False),
            sa.Column("errors_in_row", sa.Integer(), nullable=False),
            sa.Column("last_checked_at", tz, nullable=True),
            sa.Column("last_outcome", sa.String(length=16), nullable=True),
            sa.Column("last_reason", sa.Text(), nullable=True),
            sa.Column("created_at", tz, nullable=False),
            sa.Column("updated_at", tz, nullable=False),
            sa.PrimaryKeyConstraint("id"),
        )
        op.create_index("ix_watches_owner", "watches", ["owner"])
        op.create_index("ix_watches_task_id", "watches", ["task_id"])
        op.create_index("ix_watches_status", "watches", ["status"])
    if not inspector.has_table("notifications"):
        op.create_table(
            "notifications",
            sa.Column("id", sa.String(length=64), nullable=False),
            sa.Column("owner", sa.String(length=64), nullable=False),
            sa.Column("title", sa.String(length=200), nullable=False),
            sa.Column("text", sa.Text(), nullable=False),
            sa.Column("task_id", sa.String(length=64), nullable=True),
            sa.Column("created_at", tz, nullable=False),
            sa.Column("read_at", tz, nullable=True),
            sa.PrimaryKeyConstraint("id"),
        )
        op.create_index("ix_notifications_owner", "notifications", ["owner"])


def downgrade() -> None:
    op.drop_table("notifications")
    op.drop_table("watches")
    with op.batch_alter_table("conversation_tasks") as batch:
        batch.drop_column("kind")
