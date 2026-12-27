"""Conversations, kept in the database (M12).

One row per conversation ("task"): which plugin it went to, the plugin's
draft of what is known, the open clarifying question, the transcript, and
the ids of the jobs it started (an explore job, then at most one commit
job). Where the conversation stands is not stored: it is worked out from
this row and the state of its current job (see ``service.stage_of``), so it
can never disagree with the job machine.

Every write names the version it read (optimistic locking): two requests
racing to answer or choose cannot both win, so a conversation never starts
two commit jobs.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import JSON, Column, DateTime, Integer, String, Text, create_engine, update
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.database.columns import add_missing_columns
from app.database.models import Base
from app.jobs.store import json_safe


def _now() -> datetime:
    return datetime.now(timezone.utc)


class TaskRow(Base):
    __tablename__ = "conversation_tasks"

    id = Column(String(64), primary_key=True)
    version = Column(Integer, nullable=False, default=1)
    # The user who started the conversation (app.auth, M16). Set once; a
    # task with no owner (made before M16) is shown to nobody.
    owner = Column(String(64), nullable=True, index=True)
    plugin = Column(String(64), nullable=True)
    draft = Column(JSON, nullable=True)
    question = Column(JSON, nullable=True)
    messages = Column(JSON, nullable=False, default=list)
    today = Column(String(10), nullable=True)
    explore_job_id = Column(String(64), nullable=True)
    commit_job_id = Column(String(64), nullable=True)
    chosen = Column(JSON, nullable=True)
    # "watch" (M19): the request waits for tickets to open instead of
    # exploring at once. Set when the task is created.
    kind = Column(String(16), nullable=True)
    # Set only when the conversation ended without a job deciding it, or
    # while a watch waits ("watching").
    outcome = Column(String(16), nullable=True)
    reply = Column(Text, nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, default=_now)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=_now)


_MUTABLE = frozenset(
    {"plugin", "draft", "question", "messages", "today", "explore_job_id", "commit_job_id",
     "chosen", "outcome", "reply"}
)
_JSON = frozenset({"draft", "question", "messages", "chosen"})


@dataclass(frozen=True)
class Task:
    id: str
    version: int
    plugin: str | None
    draft: dict[str, Any] | None
    question: dict[str, Any] | None
    messages: list[dict[str, Any]] = field(default_factory=list)
    today: str | None = None
    explore_job_id: str | None = None
    commit_job_id: str | None = None
    chosen: dict[str, Any] | None = None
    outcome: str | None = None
    reply: str | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None
    owner: str | None = None
    kind: str | None = None

    @classmethod
    def _from_row(cls, row: TaskRow) -> "Task":
        return cls(
            owner=row.owner, kind=row.kind,
            id=row.id, version=row.version, plugin=row.plugin, draft=row.draft, question=row.question,
            messages=list(row.messages or []), today=row.today, explore_job_id=row.explore_job_id,
            commit_job_id=row.commit_job_id, chosen=row.chosen, outcome=row.outcome, reply=row.reply,
            created_at=row.created_at, updated_at=row.updated_at,
        )


class TaskNotFound(KeyError):
    pass


class StaleTask(Exception):
    """The task changed since it was read; the write was not applied."""


def _checked(fields: dict[str, Any], allowed: frozenset[str] = _MUTABLE) -> dict[str, Any]:
    unknown = set(fields) - allowed
    if unknown:
        raise ValueError(f"Not a mutable task field: {sorted(unknown)}")
    return {k: (json_safe(v) if k in _JSON and v is not None else v) for k, v in fields.items()}


class TaskStore:
    def __init__(self, url: str) -> None:
        kwargs: dict[str, Any] = {}
        if url.startswith("sqlite"):
            kwargs["connect_args"] = {"check_same_thread": False}
            if url in ("sqlite://", "sqlite:///:memory:"):
                kwargs["poolclass"] = StaticPool
        self._engine = create_engine(url, **kwargs)
        self._sessions = sessionmaker(bind=self._engine, expire_on_commit=False)
        Base.metadata.create_all(self._engine, tables=[TaskRow.__table__])
        add_missing_columns(self._engine, TaskRow.__table__)

    def dispose(self) -> None:
        self._engine.dispose()

    def get(self, task_id: str) -> Task | None:
        with self._sessions() as s:
            row = s.get(TaskRow, task_id)
            return Task._from_row(row) if row is not None else None

    def require(self, task_id: str) -> Task:
        task = self.get(task_id)
        if task is None:
            raise TaskNotFound(task_id)
        return task

    def create(self, task_id: str, **fields: Any) -> Task:
        values = _checked(fields, _MUTABLE | {"owner", "kind"})
        values.setdefault("messages", [])
        with self._sessions.begin() as s:
            row = TaskRow(id=task_id, version=1, **values)
            s.add(row)
            s.flush()
            return Task._from_row(row)

    def update(self, task_id: str, expected_version: int, **fields: Any) -> Task:
        """Apply ``fields`` only if the task is still at ``expected_version``."""
        values = _checked(fields)
        with self._sessions.begin() as s:
            result = s.execute(
                update(TaskRow)
                .where(TaskRow.id == task_id, TaskRow.version == expected_version)
                .values(**values, version=expected_version + 1, updated_at=_now())
            )
            if result.rowcount != 1:
                if s.get(TaskRow, task_id) is None:
                    raise TaskNotFound(task_id)
                raise StaleTask(task_id)
        return self.require(task_id)


# Process-wide store from settings.DATABASE_URL; tests replace it.
_store: TaskStore | None = None
_lock = threading.Lock()


def get_task_store() -> TaskStore:
    global _store
    with _lock:
        if _store is None:
            from app.core.config import settings

            _store = TaskStore(settings.DATABASE_URL)
        return _store


def set_task_store(store: TaskStore | None) -> None:
    global _store
    with _lock:
        _store = store
