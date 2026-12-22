"""
Purpose:
    Represents the result of executing a single workflow step.

Responsibilities:
    - Indicate whether the step succeeded.
    - Store step output data.
    - Store execution messages.
    - Store execution errors.

Does NOT:
    - Execute step logic.
    - Import Playwright.
    - Contain website-specific logic.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any


class StepStatus(str, Enum):
    """The three outcomes a step can have."""

    OK = "ok"
    FAILED = "failed"
    NEEDS_INPUT = "needs_input"  # the step cannot decide; ask the user


@dataclass
class StepResult:
    """
    Represents the outcome of a workflow step.

    Prefer the constructors ``StepResult.ok()``, ``StepResult.failed()`` and
    ``StepResult.needs_input()``. ``success`` is True only for OK; it is
    kept so existing callers keep working.
    """

    success: bool

    message: str = ""

    data: dict[str, Any] = field(default_factory=dict)

    error: Exception | None = None

    status: StepStatus | None = None

    question: str | None = None

    def __post_init__(self) -> None:
        if self.status is None:
            self.status = StepStatus.OK if self.success else StepStatus.FAILED
        else:
            self.status = StepStatus(self.status)
        if self.success != (self.status is StepStatus.OK):
            raise ValueError(
                f"StepResult success={self.success} contradicts status={self.status.value}"
            )
        if self.status is StepStatus.NEEDS_INPUT and not self.question:
            raise ValueError("A needs_input StepResult must carry a question")

    @classmethod
    def ok(cls, message: str = "", data: dict[str, Any] | None = None) -> StepResult:
        return cls(success=True, message=message, data=data or {}, status=StepStatus.OK)

    @classmethod
    def failed(
        cls,
        reason: str,
        *,
        error: Exception | None = None,
        data: dict[str, Any] | None = None,
    ) -> StepResult:
        return cls(
            success=False,
            message=reason,
            data=data or {},
            error=error,
            status=StepStatus.FAILED,
        )

    @classmethod
    def needs_input(cls, question: str, data: dict[str, Any] | None = None) -> StepResult:
        return cls(
            success=False,
            message=question,
            data=data or {},
            status=StepStatus.NEEDS_INPUT,
            question=question,
        )

    @property
    def reason(self) -> str | None:
        """Why the step failed, or None if it did not fail."""
        return self.message if self.status is StepStatus.FAILED else None
