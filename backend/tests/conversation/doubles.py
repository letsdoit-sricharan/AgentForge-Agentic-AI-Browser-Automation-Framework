"""A scripted job executor for conversation tests: no browser, no site.

It answers like the real workflows do (``output["data"]`` flags the job
runner reads) so every job state can be reached through the API:

- explore: optionally asks one question first (AWAITING_INPUT), then
  returns ``options`` (or fails, if told to);
- commit: a dry run stops at the gate (COMPLETED, ``blocked_step``); a real
  run waits for approval (AWAITING_APPROVAL), and once approved "books"
  (nothing happens: it only records the call).
"""

from __future__ import annotations

from typing import Any

from app.jobs.runner import ExecutionOutcome

GATE = "contact_details"


def option(option_id: str, theatre: str, time: str, free: list[str], *, tickets: int = 2) -> dict[str, Any]:
    return {
        "option_id": option_id,
        "date": "2026-12-25",
        "theatre": theatre,
        "time": time,
        "available": True,
        "matches_request": True,
        "seat_map": {
            "seat_layout_url": f"http://fixture.invalid/seats/{option_id}",
            "ticket_count": tickets,
            "free_seats": free,
        },
    }


OPTIONS = [
    option("opt-star-1930", "Starlight Cinemas", "07:30 PM", ["L5", "L6", "L7"]),
    option("opt-rgal-2200", "Regal Talkies", "10:00 PM", ["A1", "A2"]),
]


class StubExecutor:
    def __init__(
        self,
        *,
        options: list[dict[str, Any]] | None = None,
        explore_question: str | None = None,
        explore_error: str | None = None,
        commit_question: str | None = None,
        notes: list[str] | None = None,
    ) -> None:
        self.options = OPTIONS if options is None else options
        self.explore_question = explore_question
        self.explore_error = explore_error
        self.commit_question = commit_question
        self.notes = notes
        self.calls: list[tuple[str, str, bool]] = []  # (job id, workflow, approved)
        self.inputs: dict[str, dict[str, Any]] = {}
        self.booked: list[str] = []

    async def __call__(self, job, input_data: dict[str, Any]) -> ExecutionOutcome:
        self.calls.append((job.id, job.workflow, job.approved))
        self.inputs[job.id] = dict(job.input)
        answers = input_data.get("answers") or {}
        if job.workflow.startswith("explore") or job.workflow == "lookup_workflow":
            if self.explore_question and "collect_options" not in answers:
                return self._ask("collect_options", self.explore_question)
            if self.explore_error:
                return ExecutionOutcome(success=False, output={"message": self.explore_error},
                                        errors=[self.explore_error])
            data = {"options": self.options, "answers": answers}
            if self.notes is not None:
                data["notes"] = self.notes
            return ExecutionOutcome(success=True, output={"success": True, "message": "explored", "data": data})
        if job.workflow == "commit_workflow":
            if self.commit_question and "choose_seats" not in answers:
                return self._ask("choose_seats", self.commit_question)
            if job.dry_run:
                data = {"blocked_step": GATE, "needs_approval": False}
                return ExecutionOutcome(success=True, output={"success": True, "message": "dry run: stopped before contact details", "data": data})
            if not job.approved:
                return ExecutionOutcome(success=False, output={"data": {"needs_approval": True, "blocked_step": GATE}})
            self.booked.append(job.id)
            return ExecutionOutcome(success=True, output={"success": True, "message": "booked (stub)", "data": {}})
        return ExecutionOutcome(success=False, errors=[f"unknown workflow {job.workflow}"])

    @staticmethod
    def _ask(step: str, question: str) -> ExecutionOutcome:
        return ExecutionOutcome(
            success=False, output={"data": {"needs_input": True, "step": step, "question": question}}
        )
