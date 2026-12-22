"""Job lifecycle states and the transitions allowed between them.

    QUEUED ──► RUNNING ──► COMPLETED | FAILED | CANCELLED
                 │  ▲
                 │  └──── QUEUED  (server restarted mid-job: resume)
                 ├──► AWAITING_INPUT ────► QUEUED (answered) | CANCELLED
                 └──► AWAITING_APPROVAL ─► QUEUED (approved) | CANCELLED

A job that waits (for an answer or an approval) goes back to QUEUED when it
can continue, and the runner resumes it from its last checkpoint. COMPLETED,
FAILED and CANCELLED are final.
"""

from __future__ import annotations

from enum import Enum


class JobState(str, Enum):
    QUEUED = "QUEUED"
    RUNNING = "RUNNING"
    AWAITING_INPUT = "AWAITING_INPUT"
    AWAITING_APPROVAL = "AWAITING_APPROVAL"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"

    @property
    def is_final(self) -> bool:
        return self in FINAL_STATES

    @property
    def is_waiting(self) -> bool:
        return self in (JobState.AWAITING_INPUT, JobState.AWAITING_APPROVAL)


FINAL_STATES = frozenset({JobState.COMPLETED, JobState.FAILED, JobState.CANCELLED})

TRANSITIONS: dict[JobState, frozenset[JobState]] = {
    JobState.QUEUED: frozenset({JobState.RUNNING, JobState.CANCELLED}),
    JobState.RUNNING: frozenset(
        {
            JobState.AWAITING_INPUT,
            JobState.AWAITING_APPROVAL,
            JobState.COMPLETED,
            JobState.FAILED,
            JobState.CANCELLED,
            JobState.QUEUED,
        }
    ),
    JobState.AWAITING_INPUT: frozenset({JobState.QUEUED, JobState.CANCELLED}),
    JobState.AWAITING_APPROVAL: frozenset({JobState.QUEUED, JobState.CANCELLED}),
    JobState.COMPLETED: frozenset(),
    JobState.FAILED: frozenset(),
    JobState.CANCELLED: frozenset(),
}


class IllegalTransition(Exception):
    def __init__(self, job_id: str, current: JobState, target: JobState) -> None:
        self.job_id = job_id
        self.current = current
        self.target = target
        super().__init__(f"Job {job_id}: illegal transition {current.value} -> {target.value}")


def can_transition(current: JobState, target: JobState) -> bool:
    return target in TRANSITIONS[current]
