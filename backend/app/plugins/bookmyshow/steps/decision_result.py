"""How a selection step reports a decision it cannot act on.

* ask (AMBIGUOUS): ``needs_input`` with the numbered choices; the job waits
  for an answer and the step runs again with it (``answers[step name]``).
* unavailable: a failure that explains why, marked ``unavailable`` so the
  workflow does not retry or attempt recovery (the page is fine; the request
  cannot be met on it).
* not evaluated (dialog, wrong page...): an ordinary failure, which recovery
  may fix.
"""

from __future__ import annotations

from typing import Any

from app.plugin_framework.steps.step_result import StepResult
from app.plugins.bookmyshow.selection.policy import (
    Outcome,
    SelectionDecision,
    describe,
    question,
)
from app.plugins.bookmyshow.state.booking_state import (
    BookingState,
    ExecutionStatus,
    save_booking_state,
)


def answer_for(context: Any, step_name: str) -> str | None:
    """The user's answer to this step's last question, if any."""
    answers = context.input_data.get("answers") or {}
    answer = answers.get(step_name)
    return str(answer) if answer not in (None, "") else None


def unavailable(reason: str, choices: list[str] | None = None) -> StepResult:
    return StepResult.failed(reason, data={"unavailable": True, "choices": choices or []})


def ask(text: str, choices: list[str]) -> StepResult:
    return StepResult.needs_input(text, data={"choices": choices})


def result_for(decision: SelectionDecision, state: BookingState, context: Any) -> StepResult:
    """The step result for a decision whose outcome is not ``selected``."""
    state.execution_status = ExecutionStatus.BLOCKED
    choices = [describe(c) for c in decision.candidates]
    if decision.outcome is Outcome.ASK:
        state.failure = None
        save_booking_state(context, state)
        return ask(question(decision), choices)
    state.failure = decision.reason
    save_booking_state(context, state)
    if decision.outcome is Outcome.UNAVAILABLE:
        return unavailable(decision.reason, choices)
    return StepResult.failed(decision.reason)
