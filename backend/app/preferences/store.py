"""Saved preferences, one row per user and plugin (M18).

A plugin says which preferences it takes (``ConversationSpec.preferences``,
a pydantic model) and the store keeps the validated values as JSON. Nothing
here knows what a theatre or a seat is. Values are only ever written by the
user: from the preferences API or a "remember ..." message, never learned
from what they booked.
"""

from __future__ import annotations

import threading
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import JSON, Column, DateTime, String, create_engine, delete, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.database.models import Base


def _now() -> datetime:
    return datetime.now(timezone.utc)


class PreferenceRow(Base):
    __tablename__ = "user_preferences"

    owner = Column(String(64), primary_key=True)
    plugin = Column(String(64), primary_key=True)
    values = Column(JSON, nullable=False, default=dict)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=_now)


class PreferenceStore:
    def __init__(self, url: str) -> None:
        kwargs: dict[str, Any] = {}
        if url.startswith("sqlite"):
            kwargs["connect_args"] = {"check_same_thread": False}
            if url in ("sqlite://", "sqlite:///:memory:"):
                kwargs["poolclass"] = StaticPool
        self._engine = create_engine(url, **kwargs)
        self._sessions = sessionmaker(bind=self._engine, expire_on_commit=False)
        Base.metadata.create_all(self._engine, tables=[PreferenceRow.__table__])

    def dispose(self) -> None:
        self._engine.dispose()

    def get(self, owner: str, plugin: str) -> dict[str, Any]:
        """The saved values (empty when nothing is saved)."""
        with self._sessions() as s:
            row = s.get(PreferenceRow, (owner, plugin))
            return dict(row.values or {}) if row is not None else {}

    def all(self, owner: str) -> dict[str, dict[str, Any]]:
        with self._sessions() as s:
            rows = s.scalars(select(PreferenceRow).where(PreferenceRow.owner == owner)).all()
            return {row.plugin: dict(row.values or {}) for row in rows}

    def put(self, owner: str, plugin: str, values: dict[str, Any]) -> dict[str, Any]:
        """Replace the saved values. Empty values are dropped; nothing left deletes the row."""
        kept = {k: v for k, v in values.items() if v not in (None, "")}
        with self._sessions.begin() as s:
            row = s.get(PreferenceRow, (owner, plugin))
            if not kept:
                if row is not None:
                    s.delete(row)
                return {}
            if row is None:
                s.add(PreferenceRow(owner=owner, plugin=plugin, values=kept, updated_at=_now()))
            else:
                row.values = kept
                row.updated_at = _now()
        return kept

    def clear(self, owner: str, plugin: str | None = None) -> None:
        with self._sessions.begin() as s:
            query = delete(PreferenceRow).where(PreferenceRow.owner == owner)
            if plugin is not None:
                query = query.where(PreferenceRow.plugin == plugin)
            s.execute(query)


# Process-wide store from settings.DATABASE_URL; tests replace it.
_store: PreferenceStore | None = None
_lock = threading.Lock()


def get_preference_store() -> PreferenceStore:
    global _store
    with _lock:
        if _store is None:
            from app.core.config import settings

            _store = PreferenceStore(settings.DATABASE_URL)
        return _store


def set_preference_store(store: PreferenceStore | None) -> None:
    global _store
    with _lock:
        _store = store
