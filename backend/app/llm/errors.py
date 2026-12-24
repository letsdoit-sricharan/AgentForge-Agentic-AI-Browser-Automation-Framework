"""Errors raised by the LLM layer.

Callers catch ``LLMError`` and fall back to their deterministic rules; the
subclasses say why the model could not be used.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from app.llm.budget import LLMUsage


class LLMError(Exception):
    """Base class. ``usage`` is what the failed attempt consumed, if known."""

    def __init__(self, message: str, *, usage: "LLMUsage | None" = None) -> None:
        super().__init__(message)
        self.usage = usage


class LLMNotConfigured(LLMError):
    """No provider is set up (no API key or no model)."""


class LLMRateLimited(LLMError):
    """The provider refused the call because a (free-tier) limit was reached."""


class LLMUnavailable(LLMError):
    """Network failure, timeout, server error, or the key was rejected."""


class LLMBadOutput(LLMError):
    """The model's reply was not valid JSON for the requested schema."""


class LLMBudgetExceeded(LLMError):
    """This job has used up its LLM calls or tokens."""
