"""Durable job store (SQLAlchemy).

Every piece of job state lives in the database: the lifecycle state, the
input, the approval, a pending cancel, the checkpoint (next step, saved
booking state, last page URL), the question being asked and the result.
State changes go through :meth:`JobStore.transition`, which checks the move
against :data:`app.jobs.states.TRANSITIONS` and writes it in one transaction
together with an audit row.

Each job also has a trace (``job_events``, M14): what happened while it ran
(steps, LLM calls, limits hit, run start and end), oldest first. It is the
job's readable record, its LLM usage and run time are summed from it, and
the steps it shows as succeeded are never run again.

The URL comes from ``settings.DATABASE_URL``: SQLite in development,
Postgres in production (``postgresql+psycopg2://...``). In production the
schema comes from the migrations (``alembic upgrade head``, M17); in
development and tests the tables are created on first use.

``job_workers`` (M17) holds one heartbeat row per job worker
(app.jobs.worker), so the API can tell whether anything is running jobs.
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
    func,
    select,
)
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.redact import redact, redact_all
from app.database.columns import add_missing_columns
from app.database.models import Base
from app.jobs.states import IllegalTransition, JobState, can_transition


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _aware(value: datetime | None) -> datetime | None:
    """SQLite returns naive datetimes; every stored time is UTC."""
    if value is not None and value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value


def json_safe(value: Any) -> Any:
    """Round-trip through JSON so the value can be stored (unknown types -> str)."""
    return json.loads(json.dumps(value, default=str))


class JobRow(Base):
    __tablename__ = "jobs"

    id = Column(String(64), primary_key=True)
    state = Column(String(32), nullable=False, index=True)
    # The user who started the job (app.auth, M16); None for older jobs.
    owner = Column(String(64), nullable=True, index=True)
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


class WorkerRow(Base):
    """A job worker's heartbeat (app.jobs.worker)."""

    __tablename__ = "job_workers"

    name = Column(String(128), primary_key=True)
    started_at = Column(DateTime(timezone=True), nullable=False, default=_now)
    last_seen = Column(DateTime(timezone=True), nullable=False, default=_now)
    running = Column(Integer, nullable=False, default=0)


class JobTransitionRow(Base):
    __tablename__ = "job_transitions"

    id = Column(Integer, primary_key=True, autoincrement=True)
    job_id = Column(String(64), ForeignKey("jobs.id"), nullable=False, index=True)
    from_state = Column(String(32), nullable=True)
    to_state = Column(String(32), nullable=False)
    reason = Column(Text, nullable=True)
    at = Column(DateTime(timezone=True), nullable=False, default=_now)


class JobEventRow(Base):
    __tablename__ = "job_events"

    id = Column(Integer, primary_key=True, autoincrement=True)
    job_id = Column(String(64), ForeignKey("jobs.id"), nullable=False, index=True)
    at = Column(DateTime(timezone=True), nullable=False, default=_now)
    kind = Column(String(32), nullable=False)
    step = Column(String(64), nullable=True)
    message = Column(Text, nullable=True)
    data = Column(JSON, nullable=False, default=dict)


# Trace event kinds (JobEvent.kind).
RUN_STARTED = "run_started"
RUN_ENDED = "run_ended"
STEP_STARTED = "step_started"
STEP_SUCCEEDED = "step_succeeded"
STEP_FAILED = "step_failed"
STEP_SKIPPED = "step_skipped"
NEEDS_INPUT = "needs_input"
RECOVERY = "recovery"
WORKFLOW_ENDED = "workflow_ended"
# Written with the checkpoint, in one transaction: the step took effect.
CHECKPOINT = "checkpoint"
LLM_CALL = "llm_call"
LLM_REFUSED = "llm_refused"
LIMIT_REACHED = "limit_reached"
NOTE = "note"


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
    owner: str | None = None

    @classmethod
    def _from_row(cls, row: JobRow) -> "Job":
        return cls(
            id=row.id,
            owner=row.owner,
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
            created_at=_aware(row.created_at),
            updated_at=_aware(row.updated_at),
        )


class JobNotFound(KeyError):
    pass


@dataclass(frozen=True)
class Transition:
    from_state: JobState | None
    to_state: JobState
    reason: str | None
    at: datetime | None = None


@dataclass(frozen=True)
class JobEvent:
    """One entry of a job's trace."""

    kind: str
    step: str | None = None
    message: str | None = None
    data: dict[str, Any] = field(default_factory=dict)
    at: datetime | None = None


@dataclass(frozen=True)
class WorkerBeat:
    name: str
    started_at: datetime
    last_seen: datetime
    running: int


@dataclass
class JobUsage:
    """What a job has used so far, summed over all its runs."""

    runs: int = 0
    run_seconds: float = 0.0
    llm_calls: int = 0
    llm_tokens: int = 0
    llm_cost_usd: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "runs": self.runs,
            "run_seconds": round(self.run_seconds, 3),
            "llm_calls": self.llm_calls,
            "llm_tokens": self.llm_tokens,
            "llm_cost_usd": round(self.llm_cost_usd, 6),
        }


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
            self._engine,
            tables=[
                JobRow.__table__, JobTransitionRow.__table__, JobEventRow.__table__,
                WorkerRow.__table__,
            ],
        )
        add_missing_columns(self._engine, JobRow.__table__)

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

    def list_jobs(self, states: Iterable[JobState] | None = None, *, owner: str | None = None) -> list[Job]:
        """Jobs oldest first; only ``owner``'s when given."""
        stmt = select(JobRow).order_by(JobRow.created_at)
        if owner is not None:
            stmt = stmt.where(JobRow.owner == owner)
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
                    _aware(r.at),
                )
                for r in s.scalars(stmt)
            ]

    def events(self, job_id: str, kinds: Iterable[str] | None = None) -> list[JobEvent]:
        """The job's trace, oldest first (optionally only some kinds)."""
        stmt = select(JobEventRow).where(JobEventRow.job_id == job_id).order_by(JobEventRow.id)
        if kinds is not None:
            stmt = stmt.where(JobEventRow.kind.in_(list(kinds)))
        with self._sessions() as s:
            return [
                JobEvent(r.kind, r.step, r.message, dict(r.data or {}), _aware(r.at))
                for r in s.scalars(stmt)
            ]

    def succeeded_steps(self, job_id: str) -> set[str]:
        """Steps checkpointed as finished. An irreversible one is never run again."""
        return {e.step for e in self.events(job_id, [CHECKPOINT]) if e.step}

    def usage(self, job_id: str) -> JobUsage:
        """What the job used over all its runs (summed from its trace)."""
        return self.usage_by_job([job_id]).get(job_id, JobUsage())

    def usage_by_job(self, job_ids: Iterable[str] | None = None) -> dict[str, JobUsage]:
        """Usage of many jobs in one query (every job when ``job_ids`` is None)."""
        stmt = select(JobEventRow.job_id, JobEventRow.kind, JobEventRow.data).where(
            JobEventRow.kind.in_([RUN_STARTED, RUN_ENDED, LLM_CALL])
        )
        if job_ids is not None:
            stmt = stmt.where(JobEventRow.job_id.in_(list(job_ids)))
        found: dict[str, JobUsage] = {}
        with self._sessions() as s:
            for job_id, kind, data in s.execute(stmt):
                used = found.setdefault(job_id, JobUsage())
                data = data or {}
                if kind == RUN_STARTED:
                    used.runs += 1
                elif kind == RUN_ENDED:
                    used.run_seconds += float(data.get("seconds") or 0)
                else:
                    used.llm_calls += int(data.get("calls") or 0)
                    used.llm_tokens += int(data.get("tokens") or 0)
                    used.llm_cost_usd += float(data.get("cost_usd") or 0)
        return found

    def count_events(self, kind: str, job_ids: Iterable[str] | None = None) -> int:
        stmt = select(func.count(JobEventRow.id)).where(JobEventRow.kind == kind)
        if job_ids is not None:
            stmt = stmt.where(JobEventRow.job_id.in_(list(job_ids)))
        with self._sessions() as s:
            return int(s.scalar(stmt) or 0)

    def workers(self) -> list[WorkerBeat]:
        """Every worker that has sent a heartbeat, most recently seen first."""
        with self._sessions() as s:
            rows = s.scalars(select(WorkerRow).order_by(WorkerRow.last_seen.desc()))
            return [
                WorkerBeat(r.name, _aware(r.started_at), _aware(r.last_seen), r.running)
                for r in rows
            ]

    # ----------------------------------------------------------------- writes
    def beat(self, name: str, *, running: int, started_at: datetime) -> None:
        """Record that worker ``name`` is alive and running ``running`` jobs."""
        with self._sessions.begin() as s:
            row = s.get(WorkerRow, name)
            if row is None:
                row = WorkerRow(name=name)
                s.add(row)
            row.started_at = started_at
            row.last_seen = _now()
            row.running = running

    def forget_worker(self, name: str) -> None:
        """Remove a worker's heartbeat (it stopped cleanly)."""
        with self._sessions.begin() as s:
            row = s.get(WorkerRow, name)
            if row is not None:
                s.delete(row)

    def create(
        self,
        job_id: str,
        *,
        input: dict[str, Any],
        dry_run: bool,
        plugin: str,
        workflow: str,
        owner: str | None = None,
    ) -> Job:
        with self._sessions.begin() as s:
            row = JobRow(
                id=job_id,
                owner=owner,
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

    def update(self, job_id: str, *, event: JobEvent | None = None, **fields: Any) -> Job:
        """Change job fields without changing its state.

        ``event`` is added to the trace in the same transaction.
        """
        with self._sessions.begin() as s:
            row = self._lock(s, job_id)
            self._apply(row, fields)
            if event is not None:
                s.add(self._event_row(job_id, event))
            s.flush()
            return Job._from_row(row)

    def add_event(self, job_id: str, event: JobEvent) -> None:
        """Append to the job's trace."""
        with self._sessions.begin() as s:
            if s.get(JobRow, job_id) is None:
                raise JobNotFound(job_id)
            s.add(self._event_row(job_id, event))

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
    def _event_row(job_id: str, event: JobEvent) -> JobEventRow:
        return JobEventRow(
            job_id=job_id,
            at=event.at or _now(),
            kind=event.kind,
            step=(event.step or None) and str(event.step)[:64],
            message=redact(event.message),
            data=redact_all(json_safe(event.data or {})),
        )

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
            if name == "errors" and value is not None:
                value = redact_all(value)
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
