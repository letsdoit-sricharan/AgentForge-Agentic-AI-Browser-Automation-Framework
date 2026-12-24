"""Token, call and cost accounting, and the per-job budget."""

from __future__ import annotations

import contextvars
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

from app.llm.errors import LLMBudgetExceeded

#: Called with ``(kind, data)``: ``"llm_call"`` after every attempt (its usage,
#: provider, model, error) and ``"llm_refused"`` when the budget refuses one.
BudgetListener = Callable[[str, dict[str, Any]], None]


@dataclass
class LLMUsage:
    """What one or more calls consumed."""

    calls: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cost_usd: float = 0.0

    @property
    def total_tokens(self) -> int:
        return self.prompt_tokens + self.completion_tokens

    def add(self, other: "LLMUsage") -> None:
        self.calls += other.calls
        self.prompt_tokens += other.prompt_tokens
        self.completion_tokens += other.completion_tokens
        self.cost_usd += other.cost_usd

    def to_dict(self) -> dict:
        return {
            "calls": self.calls,
            "prompt_tokens": self.prompt_tokens,
            "completion_tokens": self.completion_tokens,
            "total_tokens": self.total_tokens,
            "cost_usd": round(self.cost_usd, 6),
        }


@dataclass
class LLMBudget:
    """Upper limits for one job. A limit of 0 calls means no LLM calls at all.

    ``check`` runs before a call; ``charge`` records what the call used. A
    single call may end slightly over the token or cost limit (its size is
    only known afterwards); the next call is then refused. The cost limit
    only stops paid calls: calls that cost nothing (free tiers) never count
    against it.
    """

    max_calls: int
    max_tokens: int
    max_cost_usd: float = 0.0
    used: LLMUsage = field(default_factory=LLMUsage)
    listener: Optional[BudgetListener] = None

    @classmethod
    def from_settings(cls, settings) -> "LLMBudget":
        return cls(
            max_calls=int(settings.LLM_JOB_MAX_CALLS),
            max_tokens=int(settings.LLM_JOB_MAX_TOKENS),
            max_cost_usd=float(getattr(settings, "LLM_JOB_MAX_COST_USD", 0.0)),
        )

    def check(self) -> None:
        problem = self._problem()
        if problem is None:
            return
        self._tell("llm_refused", {"reason": problem, **self.used.to_dict()})
        raise LLMBudgetExceeded(problem)

    def _problem(self) -> str | None:
        if self.used.calls >= self.max_calls:
            return f"LLM budget for this job is used up ({self.used.calls} of {self.max_calls} calls)."
        if self.used.total_tokens >= self.max_tokens:
            return (
                f"LLM budget for this job is used up "
                f"({self.used.total_tokens} of {self.max_tokens} tokens)."
            )
        if self.used.cost_usd > 0 and self.used.cost_usd >= self.max_cost_usd:
            return (
                f"LLM budget for this job is used up "
                f"(${self.used.cost_usd:.4f} of ${self.max_cost_usd:.4f})."
            )
        return None

    def charge(
        self,
        usage: LLMUsage,
        *,
        provider: str = "",
        model: str = "",
        error: str | None = None,
    ) -> None:
        self.used.add(usage)
        self._tell(
            "llm_call",
            {
                "calls": usage.calls,
                "tokens": usage.total_tokens,
                "cost_usd": round(usage.cost_usd, 6),
                "provider": provider,
                "model": model,
                "error": error,
            },
        )

    def _tell(self, kind: str, data: dict[str, Any]) -> None:
        if self.listener is None:
            return
        try:
            self.listener(kind, data)
        except Exception:  # recording must never break a call
            import logging

            logging.getLogger(__name__).exception("LLM budget listener failed")


# The budget of the job running in this context (set by the job runner). Every
# client made with ``job_llm_client()`` inside a job then shares it, so the
# limits hold for the whole job, across steps, recoveries and resumed runs.
current_job_budget: contextvars.ContextVar[Optional[LLMBudget]] = contextvars.ContextVar(
    "current_job_budget", default=None
)
