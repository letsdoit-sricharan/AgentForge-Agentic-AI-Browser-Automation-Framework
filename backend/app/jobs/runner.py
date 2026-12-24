"""Runs jobs, checkpoints them after each step, and resumes them.

The runner owns the job lifecycle and nothing plugin-specific: the work itself
is done by an injected ``executor(job, input_data)`` (for BookMyShow: launch a
browser, restore the last page, run the workflow through the orchestrator).

The runner hands the workflow these ``input_data`` keys:

``resume_from``    index of the first step to run (the checkpoint)
``booking_state``  the state saved after the last finished step, or None
``answers``        ``{step_name: answer}`` given while AWAITING_INPUT
``job_control``    a :class:`JobCheckpointer`: the workflow calls it at
                   every step boundary to check for a cancel (or a limit
                   reached), to save the checkpoint, and to ask whether an
                   irreversible step already took effect (it is then
                   skipped, never repeated)

and maps the workflow's outcome (``output["data"]``) to a job state:

``cancelled``                    -> CANCELLED
``needs_input``                  -> AWAITING_INPUT  (``question``, ``step``)
``needs_approval``               -> AWAITING_APPROVAL (``blocked_step``)
success                          -> COMPLETED
anything else / an exception     -> FAILED

Limits (M14, :mod:`app.jobs.guard`): each run gets a :class:`JobGuard` that
shares one LLM budget across the whole job and counts running time. A job
over its time limit stops at the next step boundary and is FAILED; a run
still going ``JOB_HARD_STOP_GRACE_SECONDS`` later is stopped wherever it is.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Optional

from app.jobs import store as trace
from app.jobs.guard import JobGuard
from app.jobs.states import IllegalTransition, JobState
from app.jobs.store import Job, JobEvent, JobNotFound, JobStore
from app.plugin_framework.safety import approvals

logger = logging.getLogger(__name__)


@dataclass
class ExecutionOutcome:
    success: bool
    output: dict[str, Any] = field(default_factory=dict)
    errors: list[str] = field(default_factory=list)


Executor = Callable[[Job, dict[str, Any]], Awaitable[ExecutionOutcome]]


class JobCheckpointer:
    """Step-boundary hooks the workflow calls. Every call hits the database."""

    def __init__(self, store: JobStore, job_id: str, guard: Optional[JobGuard] = None) -> None:
        self._store = store
        self._job_id = job_id
        self._guard = guard

    async def cancel_requested(self) -> bool:
        """Should the run stop here? A user cancel, or a limit reached."""
        if self._store.require(self._job_id).cancel_requested:
            return True
        if self._guard is not None and self._guard.remaining <= 0:
            self._guard.stop_for_time()
            return True
        return False

    async def already_done(self, index: int, name: str) -> bool:
        """Did this step already take effect for this job (checkpointed)?

        The workflow skips an irreversible step for which this is true, so a
        retry or a resume never repeats it.
        """
        done = name in self._store.succeeded_steps(self._job_id)
        if done:
            self._store.add_event(
                self._job_id,
                JobEvent(
                    trace.STEP_SKIPPED,
                    name,
                    "Already done for this job; not run again.",
                    {"index": index},
                ),
            )
        return done

    async def step_started(self, index: int, name: str, irreversible: bool) -> None:
        self._store.update(
            self._job_id,
            current_step=name,
            current_step_irreversible=irreversible,
        )

    async def step_finished(
        self,
        index: int,
        name: str,
        booking_state: dict[str, Any] | None,
        page_url: str | None,
    ) -> None:
        job = self._store.require(self._job_id)
        self._store.update(
            self._job_id,
            event=JobEvent(
                trace.CHECKPOINT,
                name,
                None,
                {"index": index, "irreversible": job.current_step_irreversible},
            ),
            next_step=index + 1,
            booking_state=booking_state,
            page_url=page_url,
            current_step=None,
            current_step_irreversible=False,
        )


class JobRunner:
    def __init__(self, store: JobStore, executor: Executor, settings: Any = None) -> None:
        if settings is None:
            from app.core.config import settings
        self._store = store
        self._executor = executor
        self._settings = settings

    async def run(self, job_id: str) -> Job | None:
        """Run a QUEUED job until it finishes or has to wait.

        Returns the job as it was left. A job that is not QUEUED (already
        running elsewhere, cancelled, finished) is left untouched.
        """
        while True:
            try:
                queued = self._store.require(job_id)
                job = self._store.transition(
                    job_id,
                    JobState.RUNNING,
                    reason=(
                        f"resuming from step {queued.next_step}" if queued.next_step else "started"
                    ),
                )
            except JobNotFound:
                logger.warning("Job %s does not exist", job_id)
                return None
            except IllegalTransition as exc:
                logger.info("Not running job %s: %s", job_id, exc)
                return self._store.get(job_id)

            guard = JobGuard(self._store, job, self._settings)
            if guard.remaining <= 0:
                reason = guard.stop_for_time()
                return self._final(job_id, JobState.FAILED, reason, errors=[*job.errors, reason])

            if job.approved:
                approvals.approve(job_id)

            input_data = {
                "request_id": job.id,
                "dry_run": job.dry_run,
                "resume_from": job.next_step,
                "booking_state": job.booking_state,
                "answers": dict(job.answers),
                "job_control": JobCheckpointer(self._store, job_id, guard),
            }
            with guard.active(resume_from=job.next_step):
                try:
                    outcome = await asyncio.wait_for(
                        self._executor(job, input_data), timeout=guard.hard_timeout
                    )
                except asyncio.TimeoutError:
                    return self._hard_stop(job_id, guard)
                except Exception as exc:  # the job must not stay RUNNING forever
                    logger.exception("Job %s raised", job_id)
                    return self._final(job_id, JobState.FAILED, "executor raised", errors=[str(exc)])

            job, run_again = self._finish(job_id, outcome, guard)
            if not run_again:
                return job

    # ------------------------------------------------------------------
    def _hard_stop(self, job_id: str, guard: JobGuard) -> Job:
        """The run went on past its time limit and was stopped mid-step."""
        reason = guard.stop_for_time()
        job = self._store.require(job_id)
        if job.current_step and job.current_step_irreversible:
            reason = (
                f"{reason} It was stopped during irreversible step '{job.current_step}', "
                "which may or may not have taken effect; check the site."
            )
        return self._final(
            job_id,
            JobState.FAILED,
            reason,
            errors=[*job.errors, reason],
            current_step=None,
            current_step_irreversible=False,
        )

    def _finish(
        self, job_id: str, outcome: ExecutionOutcome, guard: Optional[JobGuard] = None
    ) -> tuple[Job, bool]:
        output = outcome.output or {}
        data = output.get("data") or {}
        common = {"result": output, "current_step": None, "current_step_irreversible": False}

        # Stopped at a step boundary by a limit, not by the user.
        if data.get("cancelled") and guard is not None and guard.limit_reason:
            if not self._store.require(job_id).cancel_requested:
                reason = guard.limit_reason
                return self._final(job_id, JobState.FAILED, reason, errors=[reason], **common), False

        if data.get("cancelled"):
            return self._final(job_id, JobState.CANCELLED, "cancelled at a step boundary", **common), False

        if data.get("needs_input"):
            job = self._store.transition(
                job_id,
                JobState.AWAITING_INPUT,
                reason=f"step '{data.get('step')}' needs input",
                waiting_step=data.get("step"),
                question=data.get("question"),
                **common,
            )
            return self._after_wait(job), False

        if data.get("needs_approval"):
            step = data.get("blocked_step")
            job = self._store.transition(
                job_id,
                JobState.AWAITING_APPROVAL,
                reason=f"irreversible step '{step}' needs approval",
                waiting_step=step,
                question=f"Approve irreversible step '{step}' for this job?",
                **common,
            )
            # Approved while the step was being blocked: go straight on.
            if job.approved and not job.cancel_requested:
                job = self._store.transition(
                    job_id, JobState.QUEUED, reason="approved", waiting_step=None, question=None
                )
                return job, True
            return self._after_wait(job), False

        if outcome.success:
            return self._final(job_id, JobState.COMPLETED, "workflow finished", **common), False

        errors = list(outcome.errors) or [str(output.get("message") or "workflow failed")]
        return self._final(job_id, JobState.FAILED, errors[0], errors=errors, **common), False

    def _after_wait(self, job: Job) -> Job:
        # A cancel that arrived while the job was still RUNNING.
        if job.cancel_requested:
            return self._final(job.id, JobState.CANCELLED, "cancel requested while running")
        return job

    def _final(self, job_id: str, state: JobState, reason: str, **fields: Any) -> Job:
        job = self._store.transition(job_id, state, reason=reason, **fields)
        approvals.revoke(job_id)
        return job


# ---------------------------------------------------------------------------
# Operations the API calls. Each returns the job and whether to (re)start it.
# ---------------------------------------------------------------------------
class JobConflict(Exception):
    """The request does not fit the job's current state (HTTP 409)."""


def approve_job(store: JobStore, job_id: str) -> tuple[Job, bool]:
    job = store.require(job_id)
    if job.dry_run:
        raise JobConflict("This job is a dry run; it never runs irreversible steps.")
    if job.state.is_final:
        raise JobConflict(f"Job is already {job.state.value}.")
    job = store.update(job_id, approved=True)
    approvals.approve(job_id)
    if job.state is JobState.AWAITING_APPROVAL:
        try:
            job = store.transition(
                job_id, JobState.QUEUED, reason="approved", waiting_step=None, question=None
            )
            return job, True
        except IllegalTransition:  # the runner re-queued it first
            return store.require(job_id), False
    return job, False


def answer_job(store: JobStore, job_id: str, answer: str) -> tuple[Job, bool]:
    job = store.require(job_id)
    if job.state is not JobState.AWAITING_INPUT:
        raise JobConflict(f"Job is {job.state.value}, not waiting for input.")
    answers = {**job.answers, str(job.waiting_step): answer}
    try:
        job = store.transition(
            job_id,
            JobState.QUEUED,
            reason=f"answered step '{job.waiting_step}'",
            answers=answers,
            waiting_step=None,
            question=None,
        )
    except IllegalTransition as exc:
        raise JobConflict(str(exc)) from exc
    return job, True


def cancel_job(store: JobStore, job_id: str) -> Job:
    """Cancel now, or (if running) at the next step boundary."""
    job = store.require(job_id)
    if job.state.is_final:
        raise JobConflict(f"Job is already {job.state.value}.")
    if job.state is JobState.RUNNING:
        job = store.update(job_id, cancel_requested=True)
        if job.state is JobState.RUNNING:
            return job
    try:
        job = store.transition(job_id, JobState.CANCELLED, reason="cancelled by user", cancel_requested=True)
    except IllegalTransition:
        job = store.require(job_id)
        if job.state is JobState.RUNNING:  # started between our read and write
            return store.update(job_id, cancel_requested=True)
        if job.state.is_final:
            return job
        raise
    approvals.revoke(job_id)
    return job


def recover_interrupted_jobs(store: JobStore) -> list[str]:
    """After a restart: decide what to do with jobs the old process left.

    A RUNNING job was interrupted. If it was inside an irreversible step, the
    step may or may not have taken effect, so it is FAILED and never re-run
    automatically. Otherwise it is re-queued and resumes from its checkpoint
    (the interrupted step runs again). Returns the ids to start, in order.
    """
    to_start: list[str] = []
    for job in store.list_jobs([JobState.RUNNING]):
        if job.cancel_requested:
            store.transition(job.id, JobState.CANCELLED, reason="cancel requested before restart")
        elif job.current_step and job.current_step_irreversible:
            msg = (
                f"Server stopped during irreversible step '{job.current_step}'. It may or "
                "may not have taken effect; check the site. Not resumed automatically."
            )
            store.transition(job.id, JobState.FAILED, reason=msg, errors=[*job.errors, msg])
        else:
            store.transition(
                job.id,
                JobState.QUEUED,
                reason=f"server restarted; resuming from step {job.next_step}",
                current_step=None,
                current_step_irreversible=False,
            )
            to_start.append(job.id)
    for job in store.list_jobs([JobState.QUEUED]):
        if job.id not in to_start:
            to_start.append(job.id)
    return to_start
