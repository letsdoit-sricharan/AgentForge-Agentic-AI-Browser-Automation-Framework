"""Durable job store (SQLAlchemy).

Every piece of job state lives in the database: the lifecycle state, the
input, the approval, a pending cancel, the checkpoint (next step, saved
booking state, last page URL), the question being asked and the result.
State changes go through :meth:`JobStore.transition`, which checks the move
against :data:`app.jobs.states.TRANSITIONS` and writes it in one transaction
together with an audit row.

The URL comes from ``settings.DATABASE_URL``: SQLite in development,
Postgres in production (``postgresql+psycopg2://...``). Tables are created on
first use; schema migrations are not handled yet.
"""

from __future__ import annotations

import json
import threading
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Iterable

from sqlalchemy import (
    JSON,
    Boolean,
    Column,
    DateTime,
    ForeignKey,
    Integer,
    String,
    Text,
    create_engine,
    select,
)
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.database.models import Base
from app.jobs.states import IllegalTransition, JobState, can_transition


def _now() -> datetime:
    return datetime.now(timezone.utc)


def json_safe(value: Any) -> Any:
    """Round-trip through JSON so the value can be stored (unknown types -> str)."""
    return json.loads(json.dumps(value, default=str))


class JobRow(Base):
    __tablename__ = "jobs"

    id = Column(String(64), primary_key=True)
    state = Column(String(32), nullable=False, index=True)
    plugin = Column(String(64), nullable=False)
    workflow = Column(String(64), nullable=False)
    input = Column(JSON, nullable=False)
    dry_run = Column(Boolean, nullable=False, default=True)
    approved = Column(Boolean, nullable=False, default=False)
    cancel_requested = Column(Boolean, nullable=False, default=False)
    # Checkpoint: index of the next step to run, the booking state after the
    # last finished step, and the page the browser was on.
    next_step = Column(Integer, nullable=False, default=0)
    booking_state = Column(JSON, nullable=True)
    page_url = Column(Text, nullable=True)
    # Set while a step runs, cleared when it finishes. Survives a crash, so a
    # restart can tell that an irreversible step may be half done.
    current_step = Column(String(64), nullable=True)
    current_step_irreversible = Column(Boolean, nullable=False, default=False)
    # What the job is waiting on.
    waiting_step = Column(String(64), nullable=True)
    question = Column(Text, nullable=True)
    answers = Column(JSON, nullable=False, default=dict)
    result = Column(JSON, nullable=True)
    errors = Column(JSON, nullable=False, default=list)
    created_at = Column(DateTime(timezone=True), nullable=False, default=_now)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=_now)


class JobTransitionRow(Base):
    __tablename__ = "job_transitions"

    id = Column(Integer, primary_key=True, autoincrement=True)
    job_id = Column(String(64), ForeignKey("jobs.id"), nullable=False, index=True)
    from_state = Column(String(32), nullable=True)
    to_state = Column(String(32), nullable=False)
    reason = Column(Text, nullable=True)
    at = Column(DateTime(timezone=True), nullable=False, default=_now)


# Columns that update()/transition() may change. ``state`` is not here: it
# only changes through transition().
_MUTABLE = frozenset(
    {
        "approved",
        "cancel_requested",
        "next_step",
        "booking_state",
        "page_url",
        "current_step",
        "current_step_irreversible",
        "waiting_step",
        "question",
        "answers",
        "result",
        "errors",
    }
)
_JSON_COLUMNS = frozenset({"booking_state", "answers", "result", "errors"})


@dataclass(frozen=True)
class Job:
    """A detached snapshot of one job row."""

    id: str
    state: JobState
    plugin: str
    workflow: str
    input: dict[str, Any]
    dry_run: bool
    approved: bool
    cancel_requested: bool
    next_step: int
    booking_state: dict[str, Any] | None
    page_url: str | None
    current_step: str | None
    current_step_irreversible: bool
    waiting_step: str | None
    question: str | None
    answers: dict[str, Any] = field(default_factory=dict)
    result: dict[str, Any] | None = None
    errors: list[str] = field(default_factory=list)
    created_at: datetime | None = None
    updated_at: datetime | None = None

    @classmethod
    def _from_row(cls, row: JobRow) -> "Job":
        return cls(
            id=row.id,
            state=JobState(row.state),
            plugin=row.plugin,
            workflow=row.workflow,
            input=dict(row.input or {}),
            dry_run=bool(row.dry_run),
            approved=bool(row.approved),
            cancel_requested=bool(row.cancel_requested),
            next_step=int(row.next_step or 0),
            booking_state=row.booking_state,
            page_url=row.page_url,
            current_step=row.current_step,
            current_step_irreversible=bool(row.current_step_irreversible),
            waiting_step=row.waiting_step,
            question=row.question,
            answers=dict(row.answers or {}),
            result=row.result,
            errors=list(row.errors or []),
            created_at=row.created_at,
            updated_at=row.updated_at,
        )


class JobNotFound(KeyError):
    pass


@dataclass(frozen=True)
class Transition:
    from_state: JobState | None
    to_state: JobState
    reason: str | None


class JobStore:
    def __init__(self, url: str) -> None:
        kwargs: dict[str, Any] = {}
        if url.startswith("sqlite"):
            kwargs["connect_args"] = {"check_same_thread": False}
            if url in ("sqlite://", "sqlite:///:memory:"):
                # One shared connection, or every session gets an empty DB.
                kwargs["poolclass"] = StaticPool
        self.url = url
        self._engine = create_engine(url, **kwargs)
        self._sessions = sessionmaker(bind=self._engine, expire_on_commit=False)
        Base.metadata.create_all(
            self._engine, tables=[JobRow.__table__, JobTransitionRow.__table__]
        )

    def dispose(self) -> None:
        self._engine.dispose()

    # ------------------------------------------------------------------ reads
    def get(self, job_id: str) -> Job | None:
        with self._sessions() as s:
            row = s.get(JobRow, job_id)
            return Job._from_row(row) if row is not None else None

    def require(self, job_id: str) -> Job:
        job = self.get(job_id)
        if job is None:
            raise JobNotFound(job_id)
        return job

    def list_jobs(self, states: Iterable[JobState] | None = None) -> list[Job]:
        stmt = select(JobRow).order_by(JobRow.created_at)
        if states is not None:
            stmt = stmt.where(JobRow.state.in_([JobState(st).value for st in states]))
        with self._sessions() as s:
            return [Job._from_row(row) for row in s.scalars(stmt)]

    def transitions(self, job_id: str) -> list[Transition]:
        stmt = (
            select(JobTransitionRow)
            .where(JobTransitionRow.job_id == job_id)
            .order_by(JobTransitionRow.id)
        )
        with self._sessions() as s:
            return [
                Transition(
                    JobState(r.from_state) if r.from_state else None,
                    JobState(r.to_state),
                    r.reason,
                )
                for r in s.scalars(stmt)
            ]

    # ----------------------------------------------------------------- writes
    def create(
        self,
        job_id: str,
        *,
        input: dict[str, Any],
        dry_run: bool,
        plugin: str,
        workflow: str,
    ) -> Job:
        with self._sessions.begin() as s:
            row = JobRow(
                id=job_id,
                state=JobState.QUEUED.value,
                plugin=plugin,
                workflow=workflow,
                input=json_safe(input),
                dry_run=dry_run,
                approved=False,
                cancel_requested=False,
                next_step=0,
                current_step_irreversible=False,
                answers={},
                errors=[],
            )
            s.add(row)
            s.add(JobTransitionRow(job_id=job_id, from_state=None, to_state=row.state, reason="submitted"))
            s.flush()
            return Job._from_row(row)

    def update(self, job_id: str, **fields: Any) -> Job:
        """Change job fields without changing its state."""
        with self._sessions.begin() as s:
            row = self._lock(s, job_id)
            self._apply(row, fields)
            s.flush()
            return Job._from_row(row)

    def transition(
        self,
        job_id: str,
        target: JobState,
        *,
        reason: str | None = None,
        **fields: Any,
    ) -> Job:
        """Move the job to ``target`` and set ``fields``, atomically.

        Raises :class:`IllegalTransition` (and changes nothing) if the move is
        not allowed from the job's current state.
        """
        target = JobState(target)
        with self._sessions.begin() as s:
            row = self._lock(s, job_id)
            current = JobState(row.state)
            if not can_transition(current, target):
                raise IllegalTransition(job_id, current, target)
            row.state = target.value
            self._apply(row, fields)
            s.add(
                JobTransitionRow(
                    job_id=job_id,
                    from_state=current.value,
                    to_state=target.value,
                    reason=reason,
                )
            )
            s.flush()
            return Job._from_row(row)

    # ---------------------------------------------------------------- helpers
    @staticmethod
    def _lock(s, job_id: str) -> JobRow:
        row = s.get(JobRow, job_id, with_for_update=True)
        if row is None:
            raise JobNotFound(job_id)
        return row

    @staticmethod
    def _apply(row: JobRow, fields: dict[str, Any]) -> None:
        unknown = set(fields) - _MUTABLE
        if unknown:
            raise ValueError(f"Not a mutable job field: {sorted(unknown)}")
        for name, value in fields.items():
            if name in _JSON_COLUMNS and value is not None:
                value = json_safe(value)
            setattr(row, name, value)
        row.updated_at = _now()


# ---------------------------------------------------------------------------
# Process-wide store, created on first use from settings.DATABASE_URL.
# Tests replace it with set_job_store().
# ---------------------------------------------------------------------------
_store: JobStore | None = None
_store_lock = threading.Lock()


def get_job_store() -> JobStore:
    global _store
    with _store_lock:
        if _store is None:
            from app.core.config import settings

            _store = JobStore(settings.DATABASE_URL)
        return _store


def set_job_store(store: JobStore | None) -> None:
    global _store
    with _store_lock:
        _store = store
