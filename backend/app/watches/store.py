"""Watches, kept in the database (M19).

A watch belongs to one conversation (``task_id``) and one user. It holds the
plugin's validated input and checks it on a schedule:

    ACTIVE ──(what it waits for is there)──► FIRED    the task's explore starts
       │ ├──(its date passed)──────────────► EXPIRED
       │ └──(too many failed checks)───────► STOPPED
       └──(the user cancelled)─────────────► CANCELLED

``check_job_id`` is set while a check job runs. Claiming a check is a
conditional update (the watch is ACTIVE, due and has no check), so two
schedulers can never start two checks of one watch.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum
from typing import Any

from sqlalchemy import JSON, Column, DateTime, Integer, String, Text, create_engine, select, update
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.database.models import Base
from app.jobs.store import json_safe


def _now() -> datetime:
    return datetime.now(timezone.utc)


def aware(value: datetime | None) -> datetime | None:
    """SQLite gives naive datetimes back: they are UTC."""
    if value is None:
        return None
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


class WatchStatus(str, Enum):
    ACTIVE = "ACTIVE"
    FIRED = "FIRED"
    EXPIRED = "EXPIRED"
    STOPPED = "STOPPED"
    CANCELLED = "CANCELLED"

    @property
    def is_final(self) -> bool:
        return self is not WatchStatus.ACTIVE


class WatchRow(Base):
    __tablename__ = "watches"

    id = Column(String(64), primary_key=True)
    version = Column(Integer, nullable=False, default=1)
    owner = Column(String(64), nullable=False, index=True)
    plugin = Column(String(64), nullable=False)
    task_id = Column(String(64), nullable=False, index=True)
    input = Column(JSON, nullable=False)
    status = Column(String(16), nullable=False, default=WatchStatus.ACTIVE.value, index=True)
    interval_seconds = Column(Integer, nullable=False)
    next_check_at = Column(DateTime(timezone=True), nullable=False)
    expires_at = Column(DateTime(timezone=True), nullable=False)
    check_job_id = Column(String(64), nullable=True)
    checks = Column(Integer, nullable=False, default=0)
    errors_in_row = Column(Integer, nullable=False, default=0)
    last_checked_at = Column(DateTime(timezone=True), nullable=True)
    last_outcome = Column(String(16), nullable=True)
    last_reason = Column(Text, nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, default=_now)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=_now)


_MUTABLE = frozenset({
    "status", "next_check_at", "check_job_id", "checks", "errors_in_row", "last_checked_at",
    "last_outcome", "last_reason",
})


@dataclass(frozen=True)
class Watch:
    id: str
    version: int
    owner: str
    plugin: str
    task_id: str
    input: dict[str, Any]
    status: WatchStatus
    interval_seconds: int
    next_check_at: datetime
    expires_at: datetime
    check_job_id: str | None
    checks: int
    errors_in_row: int
    last_checked_at: datetime | None
    last_outcome: str | None
    last_reason: str | None
    created_at: datetime

    @classmethod
    def _from_row(cls, row: WatchRow) -> "Watch":
        return cls(
            id=row.id, version=row.version, owner=row.owner, plugin=row.plugin, task_id=row.task_id,
            input=dict(row.input or {}), status=WatchStatus(row.status), interval_seconds=row.interval_seconds,
            next_check_at=aware(row.next_check_at), expires_at=aware(row.expires_at),
            check_job_id=row.check_job_id, checks=row.checks, errors_in_row=row.errors_in_row,
            last_checked_at=aware(row.last_checked_at), last_outcome=row.last_outcome,
            last_reason=row.last_reason, created_at=aware(row.created_at),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "status": self.status.value,
            "plugin": self.plugin,
            "task_id": self.task_id,
            "interval_seconds": self.interval_seconds,
            "next_check_at": self.next_check_at.isoformat(),
            "expires_at": self.expires_at.isoformat(),
            "checking": self.check_job_id is not None,
            "checks": self.checks,
            "errors_in_row": self.errors_in_row,
            "last_checked_at": self.last_checked_at.isoformat() if self.last_checked_at else None,
            "last_outcome": self.last_outcome,
            "last_reason": self.last_reason,
        }


class WatchNotFound(KeyError):
    pass


class StaleWatch(Exception):
    """The watch changed since it was read; the write was not applied."""


class WatchStore:
    def __init__(self, url: str) -> None:
        kwargs: dict[str, Any] = {}
        if url.startswith("sqlite"):
            kwargs["connect_args"] = {"check_same_thread": False}
            if url in ("sqlite://", "sqlite:///:memory:"):
                kwargs["poolclass"] = StaticPool
        self._engine = create_engine(url, **kwargs)
        self._sessions = sessionmaker(bind=self._engine, expire_on_commit=False)
        Base.metadata.create_all(self._engine, tables=[WatchRow.__table__])

    def dispose(self) -> None:
        self._engine.dispose()

    def create(
        self, watch_id: str, *, owner: str, plugin: str, task_id: str, input: dict[str, Any],
        interval_seconds: int, next_check_at: datetime, expires_at: datetime,
    ) -> Watch:
        with self._sessions.begin() as s:
            row = WatchRow(
                id=watch_id, version=1, owner=owner, plugin=plugin, task_id=task_id, input=json_safe(input),
                status=WatchStatus.ACTIVE.value, interval_seconds=interval_seconds,
                next_check_at=next_check_at, expires_at=expires_at, checks=0, errors_in_row=0,
                created_at=_now(), updated_at=_now(),
            )
            s.add(row)
            s.flush()
            return Watch._from_row(row)

    def get(self, watch_id: str) -> Watch | None:
        with self._sessions() as s:
            row = s.get(WatchRow, watch_id)
            return Watch._from_row(row) if row is not None else None

    def require(self, watch_id: str) -> Watch:
        watch = self.get(watch_id)
        if watch is None:
            raise WatchNotFound(watch_id)
        return watch

    def for_task(self, task_id: str) -> Watch | None:
        with self._sessions() as s:
            row = s.scalars(select(WatchRow).where(WatchRow.task_id == task_id)).first()
            return Watch._from_row(row) if row is not None else None

    def list(self, owner: str | None = None, *, active: bool = False) -> list[Watch]:
        """Oldest first; ``owner`` None: everyone's."""
        query = select(WatchRow)
        if owner is not None:
            query = query.where(WatchRow.owner == owner)
        if active:
            query = query.where(WatchRow.status == WatchStatus.ACTIVE.value)
        with self._sessions() as s:
            return [Watch._from_row(r) for r in s.scalars(query.order_by(WatchRow.created_at, WatchRow.id)).all()]

    def update(self, watch_id: str, expected_version: int, **fields: Any) -> Watch:
        unknown = set(fields) - _MUTABLE
        if unknown:
            raise ValueError(f"Not a mutable watch field: {sorted(unknown)}")
        if isinstance(fields.get("status"), WatchStatus):
            fields["status"] = fields["status"].value
        with self._sessions.begin() as s:
            result = s.execute(
                update(WatchRow)
                .where(WatchRow.id == watch_id, WatchRow.version == expected_version)
                .values(**fields, version=expected_version + 1, updated_at=_now())
            )
            if result.rowcount != 1:
                if s.get(WatchRow, watch_id) is None:
                    raise WatchNotFound(watch_id)
                raise StaleWatch(watch_id)
        return self.require(watch_id)

    def claim_check(self, watch_id: str, job_id: str, now: datetime) -> bool:
        """Mark a check as started, only if the watch is ACTIVE, due and has none."""
        with self._sessions.begin() as s:
            result = s.execute(
                update(WatchRow)
                .where(
                    WatchRow.id == watch_id,
                    WatchRow.status == WatchStatus.ACTIVE.value,
                    WatchRow.check_job_id.is_(None),
                    WatchRow.next_check_at <= now,
                )
                .values(check_job_id=job_id, version=WatchRow.version + 1, updated_at=_now())
            )
            return result.rowcount == 1


_store: WatchStore | None = None
_lock = threading.Lock()


def get_watch_store() -> WatchStore:
    global _store
    with _lock:
        if _store is None:
            from app.core.config import settings

            _store = WatchStore(settings.DATABASE_URL)
        return _store


def set_watch_store(store: WatchStore | None) -> None:
    global _store
    with _lock:
        _store = store
