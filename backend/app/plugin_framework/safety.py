"""
Safety gate for irreversible workflow steps.

A step that spends money, submits personal data or otherwise changes
something in the outside world declares ``irreversible = True``. Such a
step may run only when BOTH hold:

1. the job is not a dry run (``input_data["dry_run"]`` is False; it is
   True when missing, so dry run is the default), and
2. an explicit approval was recorded for that exact job id in
   ``approvals``, the process-wide approval registry.

Approval lives in the registry, never in the workflow context, so a caller
cannot unlock a step by putting a flag into ``input_data``. Approval for
one job never unlocks another.

The registry is in memory: approvals are lost on restart, which fails safe.
Persistent job state comes in M4.
"""

from __future__ import annotations

import threading
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from app.plugin_framework.steps.workflow_step import WorkflowStep
    from app.plugin_framework.workflow.workflow_context import WorkflowContext


class IrreversibleStepBlocked(Exception):
    """Raised when an irreversible step is refused by the safety gate."""

    def __init__(self, step_name: str, reason: str) -> None:
        super().__init__(f"Irreversible step '{step_name}' blocked: {reason}")
        self.step_name = step_name
        self.reason = reason


class ApprovalRegistry:
    """Job-scoped approvals for irreversible steps."""

    def __init__(self) -> None:
        self._approved: set[str] = set()
        self._lock = threading.Lock()

    def approve(self, job_id: str) -> None:
        if not job_id or not isinstance(job_id, str):
            raise ValueError("job_id must be a non-empty string")
        with self._lock:
            self._approved.add(job_id)

    def revoke(self, job_id: str) -> None:
        with self._lock:
            self._approved.discard(job_id)

    def is_approved(self, job_id: str | None) -> bool:
        if not job_id:
            return False
        with self._lock:
            return job_id in self._approved

    def clear(self) -> None:
        with self._lock:
            self._approved.clear()


approvals = ApprovalRegistry()


def is_dry_run(context: WorkflowContext) -> bool:
    """Dry run unless the job explicitly says ``dry_run=False``."""
    return context.input_data.get("dry_run", True) is not False


def block_reason(
    step: WorkflowStep,
    context: WorkflowContext,
    irreversible: bool | None = None,
) -> str | None:
    """Return why ``step`` may not run now, or None if it may.

    ``irreversible`` overrides the step's own flag; a workflow passes True
    when it knows a step is consequential even if the flag is missing.
    """
    if irreversible is None:
        irreversible = bool(getattr(step, "irreversible", False))
    if not irreversible:
        return None
    if is_dry_run(context):
        return "dry run: irreversible steps never run in dry-run mode"
    job_id = context.input_data.get("request_id")
    if not approvals.is_approved(job_id):
        return f"no approval recorded for job {job_id!r}"
    return None


def ensure_allowed(step: WorkflowStep, context: WorkflowContext) -> None:
    """Raise IrreversibleStepBlocked if ``step`` may not run now."""
    reason = block_reason(step, context)
    if reason is not None:
        raise IrreversibleStepBlocked(step.name, reason)
