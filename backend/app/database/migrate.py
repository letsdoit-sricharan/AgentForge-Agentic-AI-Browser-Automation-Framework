"""Database migrations (M17), with Alembic; the scripts are in backend/migrations.

Production databases get their schema only from the migrations:
``python -m app.cli migrate`` (the API container runs it before it starts).
Development and tests still let each store create its tables on first use;
the first migration accepts a database made that way (it creates only the
tables and columns that are missing), so an existing database can be
brought under migrations without being rebuilt.

A new column or table means a new migration in migrations/versions, and
tests/deploy/test_migrations.py checks that the migrations and the models
describe the same schema.
"""

from __future__ import annotations

from pathlib import Path

from alembic import command
from alembic.config import Config

MIGRATIONS_DIR = Path(__file__).resolve().parents[2] / "migrations"


def alembic_config(url: str | None = None) -> Config:
    """An Alembic config for ``url`` (default: settings.DATABASE_URL)."""
    if url is None:
        from app.core.config import settings

        url = settings.DATABASE_URL
    config = Config()
    config.set_main_option("script_location", str(MIGRATIONS_DIR))
    # Passed as an attribute, not an option: options are interpolated (a % in
    # a password would break) and may be logged.
    config.attributes["database_url"] = url
    return config


def upgrade(revision: str = "head", url: str | None = None) -> None:
    command.upgrade(alembic_config(url), revision)


def downgrade(revision: str, url: str | None = None) -> None:
    command.downgrade(alembic_config(url), revision)
