"""Repairs that worked, kept per site and step (M11).

When a repair is verified by code (the step's goal was reached, or the
step passed when rerun), its actions are saved under (site, plugin, step).
The next time that step fails on that site, the saved repair is replayed
first, with no LLM call. A saved repair that no longer works is deleted.

Only verified repairs are ever saved; values typed by a repair are saved by
name ("product"), never the text itself, so nothing the user typed is
stored and the repair works for the next request too.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import JSON, Column, DateTime, Integer, String, create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.database.models import Base
from app.recovery.actions import FixAction

#: Repairs kept per (site, plugin, step); the oldest unused one goes first.
MAX_FIXES_PER_STEP = 3


def _now() -> datetime:
    return datetime.now(timezone.utc)


class FixRow(Base):
    __tablename__ = "recovery_fixes"

    id = Column(Integer, primary_key=True, autoincrement=True)
    site = Column(String(255), nullable=False, index=True)
    plugin = Column(String(64), nullable=False)
    step = Column(String(64), nullable=False)
    actions = Column(JSON, nullable=False)
    uses = Column(Integer, nullable=False, default=0)
    created_at = Column(DateTime(timezone=True), nullable=False, default=_now)
    last_used_at = Column(DateTime(timezone=True), nullable=False, default=_now)


@dataclass(frozen=True)
class Fix:
    id: int
    site: str
    plugin: str
    step: str
    actions: tuple[FixAction, ...]
    uses: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id, "site": self.site, "plugin": self.plugin, "step": self.step,
            "actions": [a.to_dict() for a in self.actions], "uses": self.uses,
        }


def _fix(row: FixRow) -> Fix:
    return Fix(
        id=row.id, site=row.site, plugin=row.plugin, step=row.step,
        actions=tuple(FixAction.from_dict(a) for a in row.actions), uses=row.uses,
    )


class FixStore:
    def __init__(self, url: str) -> None:
        kwargs: dict[str, Any] = {}
        if url.startswith("sqlite"):
            kwargs["connect_args"] = {"check_same_thread": False}
            if url in ("sqlite://", "sqlite:///:memory:"):
                kwargs["poolclass"] = StaticPool
        self._engine = create_engine(url, **kwargs)
        self._sessions = sessionmaker(bind=self._engine, expire_on_commit=False)
        Base.metadata.create_all(self._engine, tables=[FixRow.__table__])

    def dispose(self) -> None:
        self._engine.dispose()

    def fixes(self, site: str, plugin: str, step: str) -> list[Fix]:
        """Saved repairs for this step on this site, most recently used first."""
        with self._sessions() as s:
            rows = s.scalars(
                select(FixRow)
                .where(FixRow.site == site, FixRow.plugin == plugin, FixRow.step == step)
                .order_by(FixRow.last_used_at.desc(), FixRow.id.desc())
            ).all()
            return [_fix(r) for r in rows]

    def save(self, site: str, plugin: str, step: str, actions: list[FixAction]) -> Fix:
        """Keep a verified repair; the same actions again just count as a use."""
        encoded = [a.to_dict() for a in actions]
        with self._sessions.begin() as s:
            rows = s.scalars(
                select(FixRow)
                .where(FixRow.site == site, FixRow.plugin == plugin, FixRow.step == step)
                .order_by(FixRow.last_used_at.asc(), FixRow.id.asc())
            ).all()
            for row in rows:
                if row.actions == encoded:
                    row.uses += 1
                    row.last_used_at = _now()
                    return _fix(row)
            for row in rows[: max(0, len(rows) - MAX_FIXES_PER_STEP + 1)]:
                s.delete(row)
            row = FixRow(site=site, plugin=plugin, step=step, actions=encoded, uses=1)
            s.add(row)
            s.flush()
            return _fix(row)

    def used(self, fix_id: int) -> None:
        with self._sessions.begin() as s:
            row = s.get(FixRow, fix_id)
            if row is not None:
                row.uses += 1
                row.last_used_at = _now()

    def discard(self, fix_id: int) -> None:
        with self._sessions.begin() as s:
            row = s.get(FixRow, fix_id)
            if row is not None:
                s.delete(row)

    def all(self) -> list[Fix]:
        with self._sessions() as s:
            return [_fix(r) for r in s.scalars(select(FixRow).order_by(FixRow.id)).all()]


# ---------------------------------------------------------------------------
# Process-wide store on settings.DATABASE_URL. Tests replace it.
# ---------------------------------------------------------------------------
_store: FixStore | None = None
_lock = threading.Lock()


def get_fix_store() -> FixStore:
    global _store
    with _lock:
        if _store is None:
            from app.core.config import settings

            _store = FixStore(settings.DATABASE_URL)
        return _store


def set_fix_store(store: FixStore | None) -> None:
    global _store
    with _lock:
        _store = store
