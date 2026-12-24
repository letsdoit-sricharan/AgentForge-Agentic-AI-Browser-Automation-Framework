"""A stand-in for RecoveryEngine in workflow tests that have no browser."""

from __future__ import annotations

from app.recovery import RecoveryOutcome


class StubEngine:
    """Records every recovery request.

    ``rerun=True`` reruns the failed step once and reports what happened
    (like a repair confirmed by rerunning); otherwise nothing is recovered.
    ``claim=True`` reports success without any result, which the workflow
    must not accept.
    """

    def __init__(self, *, rerun: bool = False, claim: bool = False) -> None:
        self.rerun = rerun
        self.claim = claim
        self.calls: list[str] = []

    async def recover(self, step, context, failure, *, irreversible=False):
        self.calls.append(step.name)
        if self.claim:
            return RecoveryOutcome(step=step.name, recovered=True, reason="claimed", source="stub")
        if self.rerun:
            result = await step.execute(context)
            return RecoveryOutcome(
                step=step.name, recovered=result.success, reason="rerun",
                result=result if result.success else None, source="stub",
            )
        return RecoveryOutcome(step=step.name, recovered=False, reason="stub: not recovered", source="stub")
