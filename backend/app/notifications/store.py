"""In-app notifications, one row each (M19).

Something the user should know while they were not looking: a watch found
what it waited for, gave up, or ran out of time. Shown in the app (a bell and,
while a tab is open, a browser notification). Nothing is sent anywhere else.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any
from uuid import uuid4

from sqlalchemy import Column, DateTime, String, Text, create_engine, func, select, update
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.database.models import Base


def _now() -> datetime:
    return datetime.now(timezone.utc)


class NotificationRow(Base):
    __tablename__ = "notifications"

    id = Column(String(64), primary_key=True)
    owner = Column(String(64), nullable=False, index=True)
    title = Column(String(200), nullable=False)
    text = Column(Text, nullable=False)
    task_id = Column(String(64), nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, default=_now)
    read_at = Column(DateTime(timezone=True), nullable=True)


@dataclass(frozen=True)
class Notification:
    id: str
    owner: str
    title: str
    text: str
    task_id: str | None
    created_at: datetime
    read_at: datetime | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "title": self.title,
            "text": self.text,
            "task_id": self.task_id,
            "created_at": self.created_at.isoformat(),
            "read": self.read_at is not None,
        }


def _from_row(row: NotificationRow) -> Notification:
    return Notification(row.id, row.owner, row.title, row.text, row.task_id, row.created_at, row.read_at)


class NotificationStore:
    def __init__(self, url: str) -> None:
        kwargs: dict[str, Any] = {}
        if url.startswith("sqlite"):
            kwargs["connect_args"] = {"check_same_thread": False}
            if url in ("sqlite://", "sqlite:///:memory:"):
                kwargs["poolclass"] = StaticPool
        self._engine = create_engine(url, **kwargs)
        self._sessions = sessionmaker(bind=self._engine, expire_on_commit=False)
        Base.metadata.create_all(self._engine, tables=[NotificationRow.__table__])

    def dispose(self) -> None:
        self._engine.dispose()

    def add(self, owner: str, title: str, text: str, task_id: str | None = None) -> Notification:
        with self._sessions.begin() as s:
            row = NotificationRow(id=str(uuid4()), owner=owner, title=title[:200], text=text,
                                  task_id=task_id, created_at=_now())
            s.add(row)
            s.flush()
            return _from_row(row)

    def list(self, owner: str, limit: int = 50) -> list[Notification]:
        """Newest first."""
        with self._sessions() as s:
            rows = s.scalars(
                select(NotificationRow).where(NotificationRow.owner == owner)
                .order_by(NotificationRow.created_at.desc(), NotificationRow.id).limit(limit)
            ).all()
            return [_from_row(r) for r in rows]

    def unread(self, owner: str) -> int:
        with self._sessions() as s:
            return int(s.scalar(
                select(func.count()).select_from(NotificationRow)
                .where(NotificationRow.owner == owner, NotificationRow.read_at.is_(None))
            ) or 0)

    def mark_read(self, owner: str, notification_id: str) -> bool:
        """False when there is no such notification of ``owner``'s."""
        with self._sessions.begin() as s:
            row = s.get(NotificationRow, notification_id)
            if row is None or row.owner != owner:
                return False
            if row.read_at is None:
                row.read_at = _now()
            return True

    def mark_all_read(self, owner: str) -> int:
        with self._sessions.begin() as s:
            result = s.execute(
                update(NotificationRow)
                .where(NotificationRow.owner == owner, NotificationRow.read_at.is_(None))
                .values(read_at=_now())
            )
            return int(result.rowcount or 0)


_store: NotificationStore | None = None
_lock = threading.Lock()


def get_notification_store() -> NotificationStore:
    global _store
    with _lock:
        if _store is None:
            from app.core.config import settings

            _store = NotificationStore(settings.DATABASE_URL)
        return _store


def set_notification_store(store: NotificationStore | None) -> None:
    global _store
    with _lock:
        _store = store
