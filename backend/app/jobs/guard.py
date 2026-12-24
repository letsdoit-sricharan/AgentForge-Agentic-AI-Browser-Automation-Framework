"""Per-job limits and the job's trace while it runs (M14).

The runner makes one :class:`JobGuard` per run of a job. While the run is
active the guard

* holds the job's LLM budget and makes every LLM client created during the
  run share it (``current_job_budget``). It starts from what the job's
  earlier runs used, so a resumed job cannot spend its budget again;
* counts running time against ``JOB_MAX_RUN_SECONDS``, again summed over all
  runs (time spent waiting for an answer or an approval does not count). The
  job's checkpointer asks it at every step boundary; the runner also stops
  the run outright ``JOB_HARD_STOP_GRACE_SECONDS`` after the limit;
* writes the trace: the job's step events from the event bus, every LLM call
  and refusal, the limits it hit, the start and end of the run.

Recording never fails a job: a trace write that fails is logged and skipped.
"""

from __future__ import annotations

import logging
import time
from contextlib import contextmanager
from typing import Any, Iterator, Optional

from app.core.logger import job_id_var, step_var
from app.jobs import store as trace
from app.jobs.store import Job, JobEvent, JobStore
from app.llm.budget import LLMBudget, LLMUsage, current_job_budget
from app.runtime.events.event_handlers import EventHandler
from app.runtime.events.event_types import WorkflowEventType
from app.runtime.events.global_bus import global_bus
from app.runtime.events.workflow_event import WorkflowEvent

logger = logging.getLogger(__name__)

TIME_LIMIT = "time"

_RECOVERY = {
    WorkflowEventType.STEP_RECOVERY_ATTEMPTED: "attempted",
    WorkflowEventType.STEP_RECOVERY_SUCCEEDED: "succeeded",
    WorkflowEventType.STEP_RECOVERY_FAILED: "failed",
}
_ENDED = {
    WorkflowEventType.WORKFLOW_COMPLETED: "completed",
    WorkflowEventType.WORKFLOW_FAILED: "failed",
    WorkflowEventType.WORKFLOW_CANCELLED: "cancelled",
}


class JobGuard(EventHandler):
    def __init__(self, store: JobStore, job: Job, settings: Any) -> None:
        self._store = store
        self.job_id = job.id
        used = store.usage(job.id)
        self.max_seconds = float(settings.JOB_MAX_RUN_SECONDS)
        self.grace_seconds = max(0.0, float(settings.JOB_HARD_STOP_GRACE_SECONDS))
        self.used_seconds = used.run_seconds
        self.budget = LLMBudget.from_settings(settings)
        self.budget.used = LLMUsage(
            calls=used.llm_calls, prompt_tokens=used.llm_tokens, cost_usd=used.llm_cost_usd
        )
        self.budget.listener = self._on_llm
        #: Why a limit stopped this run (None while none did).
        self.limit_reason: Optional[str] = None
        self.limit: Optional[str] = None
        self._started: Optional[float] = None
        self._step: Optional[str] = None
        self._step_started: dict[str, float] = {}

    # ------------------------------------------------------------- time
    @property
    def elapsed(self) -> float:
        return 0.0 if self._started is None else time.monotonic() - self._started

    @property
    def remaining(self) -> float:
        """Seconds of running time the job has left."""
        return self.max_seconds - self.used_seconds - self.elapsed

    @property
    def hard_timeout(self) -> float:
        """When the runner stops this run wherever it is."""
        return max(0.0, self.remaining) + self.grace_seconds

    def time_message(self) -> str:
        return f"The job reached its time limit ({self.max_seconds:g} s of running)."

    def stop_for_time(self) -> str:
        """Record that the time limit stops the job; returns the reason."""
        if self.limit_reason is None:
            self.limit, self.limit_reason = TIME_LIMIT, self.time_message()
            self.record(
                trace.LIMIT_REACHED,
                step=self._step,
                message=self.limit_reason,
                limit=TIME_LIMIT,
                max_seconds=self.max_seconds,
                used_seconds=round(self.used_seconds + self.elapsed, 3),
            )
        return self.limit_reason

    # ------------------------------------------------------------ the run
    @contextmanager
    def active(self, resume_from: int = 0) -> Iterator["JobGuard"]:
        """Count time, share the budget and record the trace while inside."""
        self._started = time.monotonic()
        self.record(
            trace.RUN_STARTED,
            resume_from=resume_from,
            used_seconds=round(self.used_seconds, 3),
            llm=self.budget.used.to_dict(),
        )
        budget_token = current_job_budget.set(self.budget)
        job_token = job_id_var.set(self.job_id)
        global_bus.subscribe(self)
        try:
            yield self
        finally:
            global_bus.unsubscribe(self)
            current_job_budget.reset(budget_token)
            job_id_var.reset(job_token)
            step_var.set(None)
            self.record(trace.RUN_ENDED, seconds=round(self.elapsed, 3))

    # ------------------------------------------------------------ recording
    def record(
        self, kind: str, *, step: Optional[str] = None, message: Optional[str] = None, **data: Any
    ) -> None:
        try:
            self._store.add_event(self.job_id, JobEvent(kind, step, message, data))
        except Exception:  # the trace never fails the job
            logger.exception("Could not record %s for job %s", kind, self.job_id)

    def handle(self, event: Any) -> None:
        try:
            if isinstance(event, WorkflowEvent) and event.execution_id == self.job_id:
                self._on_workflow_event(event)
        except Exception:
            logger.exception("Could not trace an event of job %s", self.job_id)

    def _on_workflow_event(self, event: WorkflowEvent) -> None:
        kind = event.event_type
        step = event.task_name
        message = (event.payload or {}).get("message")
        if kind is WorkflowEventType.TASK_STARTED:
            self._step = step
            step_var.set(step)
            self._step_started[str(step)] = time.monotonic()
            self.record(trace.STEP_STARTED, step=step)
        elif kind in (WorkflowEventType.TASK_COMPLETED, WorkflowEventType.TASK_FAILED):
            started = self._step_started.pop(str(step), None)
            seconds = None if started is None else round(time.monotonic() - started, 3)
            ok = kind is WorkflowEventType.TASK_COMPLETED
            self.record(
                trace.STEP_SUCCEEDED if ok else trace.STEP_FAILED,
                step=step,
                message=None if ok else message,
                seconds=seconds,
            )
            self._step = None
            step_var.set(None)
        elif kind is WorkflowEventType.WORKFLOW_NEEDS_INPUT:
            self.record(trace.NEEDS_INPUT, step=step, message=message)
        elif kind in _RECOVERY:
            self.record(trace.RECOVERY, step=step, message=message, outcome=_RECOVERY[kind])
        elif kind in _ENDED:
            self.record(trace.WORKFLOW_ENDED, step=step, message=message, outcome=_ENDED[kind])

    def _on_llm(self, kind: str, data: dict[str, Any]) -> None:
        if kind == "llm_call":
            self.record(trace.LLM_CALL, step=self._step, **data)
        else:
            self.record(trace.LLM_REFUSED, step=self._step, message=data.get("reason"), **data)
