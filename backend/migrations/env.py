"""Alembic environment: runs the migrations against app.database.migrate's URL."""

from __future__ import annotations

from alembic import context
from sqlalchemy import create_engine

# Every model, so that Base.metadata is the whole schema (autogenerate, tests).
import app.auth.store  # noqa: F401
import app.conversation.store  # noqa: F401
import app.jobs.store  # noqa: F401
import app.notifications.store  # noqa: F401
import app.preferences.store  # noqa: F401
import app.recovery.fix_store  # noqa: F401
import app.watches.store  # noqa: F401
from app.database.models import Base

target_metadata = Base.metadata


def _url() -> str:
    url = context.config.attributes.get("database_url")
    if not url:
        from app.core.config import settings

        url = settings.DATABASE_URL
    return url


def run_migrations_offline() -> None:
    context.configure(url=_url(), target_metadata=target_metadata, literal_binds=True)
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    connection = context.config.attributes.get("connection")
    if connection is not None:
        _run(connection)
        return
    engine = create_engine(_url())
    try:
        with engine.connect() as conn:
            _run(conn)
    finally:
        engine.dispose()


def _run(connection) -> None:
    context.configure(
        connection=connection,
        target_metadata=target_metadata,
        render_as_batch=connection.dialect.name == "sqlite",
    )
    with context.begin_transaction():
        context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
