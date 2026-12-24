"""Token, call and cost accounting, and the per-job budget."""

from __future__ import annotations

from dataclasses import dataclass, field

from app.llm.errors import LLMBudgetExceeded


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
    """Upper limits for one job. A limit of 0 means no LLM calls at all.

    ``check`` runs before a call; ``charge`` records what the call used. A
    single call may end slightly over the token limit (its size is only
    known afterwards); the next call is then refused.
    """

    max_calls: int
    max_tokens: int
    used: LLMUsage = field(default_factory=LLMUsage)

    @classmethod
    def from_settings(cls, settings) -> "LLMBudget":
        return cls(
            max_calls=int(settings.LLM_JOB_MAX_CALLS),
            max_tokens=int(settings.LLM_JOB_MAX_TOKENS),
        )

    def check(self) -> None:
        if self.used.calls >= self.max_calls:
            raise LLMBudgetExceeded(
                f"LLM budget for this job is used up ({self.used.calls} of {self.max_calls} calls)."
            )
        if self.used.total_tokens >= self.max_tokens:
            raise LLMBudgetExceeded(
                f"LLM budget for this job is used up "
                f"({self.used.total_tokens} of {self.max_tokens} tokens)."
            )

    def charge(self, usage: LLMUsage) -> None:
        self.used.add(usage)
