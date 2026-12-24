"""The LLM interface every caller uses, plus the wrappers that compose it.

Callers depend only on ``LLMClient.complete_json``: give it a pydantic model,
a system prompt, a user message and optionally images (PNG or JPEG bytes,
e.g. a screenshot); get back a validated instance of the model, or an
``LLMError``. A provider that cannot read images ignores them, so callers
must put everything essential in the text as well. Which provider answers, the budget, retries and
privacy redaction are handled here, never by the caller.
"""

from __future__ import annotations

import json
import logging
import re
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Generic, Sequence, TypeVar

from pydantic import BaseModel, ValidationError

from app.llm.budget import LLMBudget, LLMUsage
from app.llm.errors import LLMBadOutput, LLMBudgetExceeded, LLMError, LLMNotConfigured

logger = logging.getLogger(__name__)

T = TypeVar("T", bound=BaseModel)


@dataclass(frozen=True)
class LLMResult(Generic[T]):
    value: T
    usage: LLMUsage = field(default_factory=LLMUsage)
    provider: str = ""
    model: str = ""


class LLMClient(ABC):
    """Anything that can turn a prompt into a validated pydantic object."""

    name: str = "llm"

    @abstractmethod
    async def complete_json(
        self, schema: type[T], *, system: str, user: str, images: Sequence[bytes] = ()
    ) -> LLMResult[T]:
        """Return ``schema`` filled in by the model, or raise ``LLMError``."""


# ---------------------------------------------------------------------------
# Wrappers
# ---------------------------------------------------------------------------
class BudgetedClient(LLMClient):
    """Refuses calls once ``budget`` is spent and charges every attempt to it.

    A failed attempt is charged what it reported, or one call if unknown, so
    a provider that keeps failing cannot be called forever.
    """

    def __init__(self, inner: LLMClient, budget: LLMBudget) -> None:
        self.inner = inner
        self.budget = budget
        self.name = inner.name

    async def complete_json(
        self, schema: type[T], *, system: str, user: str, images: Sequence[bytes] = ()
    ) -> LLMResult[T]:
        self.budget.check()
        try:
            result = await self.inner.complete_json(schema, system=system, user=user, images=images)
        except LLMBudgetExceeded:
            raise
        except LLMError as exc:
            used = exc.usage if exc.usage is not None and exc.usage.calls else LLMUsage(calls=1)
            self.budget.charge(used, provider=self.inner.name, error=type(exc).__name__)
            raise
        self.budget.charge(
            result.usage, provider=result.provider or self.inner.name, model=result.model
        )
        return result


class FallbackClient(LLMClient):
    """Tries each client in order; the first valid answer wins.

    Any ``LLMError`` (limit reached, provider down, bad output) moves on to
    the next client. The last error is raised when all of them fail. Usage of
    failed attempts is added to the result so budgets stay accurate.
    """

    def __init__(self, clients: Sequence[LLMClient]) -> None:
        if not clients:
            raise ValueError("FallbackClient needs at least one client.")
        self.clients = list(clients)
        self.name = "+".join(c.name for c in self.clients)

    async def complete_json(
        self, schema: type[T], *, system: str, user: str, images: Sequence[bytes] = ()
    ) -> LLMResult[T]:
        spent = LLMUsage()
        last: LLMError | None = None
        for client in self.clients:
            try:
                result = await client.complete_json(schema, system=system, user=user, images=images)
            except LLMBudgetExceeded:
                raise
            except LLMError as exc:
                logger.warning("LLM provider %s failed (%s); trying the next one.", client.name, exc)
                if exc.usage is not None:
                    spent.add(exc.usage)
                last = exc
                continue
            spent.add(result.usage)
            return LLMResult(result.value, spent, result.provider, result.model)
        assert last is not None
        last.usage = spent if spent.calls else None
        raise last


class DisabledClient(LLMClient):
    """Stands in when no provider is configured: every call says so."""

    name = "disabled"

    async def complete_json(
        self, schema: type[T], *, system: str, user: str, images: Sequence[bytes] = ()
    ) -> LLMResult[T]:
        raise LLMNotConfigured("No LLM provider is configured (set LLM_API_KEY and LLM_MODEL).")


# ---------------------------------------------------------------------------
# Helpers shared by provider implementations
# ---------------------------------------------------------------------------
_FENCE = re.compile(r"^\s*```(?:json)?\s*(.*?)\s*```\s*$", re.DOTALL | re.IGNORECASE)


def parse_json_reply(text: str | None, schema: type[T]) -> T:
    """Validate a model reply against ``schema``.

    Accepts plain JSON, JSON in a ```json fence, or JSON with chatter around
    the outermost braces. Raises ``LLMBadOutput`` with the reason otherwise.
    """
    if not text or not text.strip():
        raise LLMBadOutput("The model returned an empty reply.")
    body = text.strip()
    fenced = _FENCE.match(body)
    if fenced:
        body = fenced.group(1)
    try:
        data = json.loads(body)
    except json.JSONDecodeError:
        start, end = body.find("{"), body.rfind("}")
        if start == -1 or end <= start:
            raise LLMBadOutput("The reply is not JSON.") from None
        try:
            data = json.loads(body[start : end + 1])
        except json.JSONDecodeError as exc:
            raise LLMBadOutput(f"The reply is not valid JSON: {exc.msg}.") from None
    try:
        return schema.model_validate(data)
    except ValidationError as exc:
        problems = "; ".join(
            f"{'.'.join(str(p) for p in err['loc']) or '(root)'}: {err['msg']}"
            for err in exc.errors()[:5]
        )
        raise LLMBadOutput(f"The reply does not match the schema: {problems}.") from None


def schema_instructions(schema: type[BaseModel]) -> str:
    """Text appended to the system prompt so any provider knows the shape."""
    return (
        "\n\nReply with one JSON object only, no prose and no code fence. "
        "It must match this JSON Schema:\n"
        + json.dumps(schema.model_json_schema(), separators=(",", ":"))
    )


# Personal data that must never leave the machine in a prompt. The booking
# flow only needs movie, city, theatre, time and seats; contact details are
# typed into the page by the browser, never sent to a model.
_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_PHONE = re.compile(
    r"(?<![\w-])(?:\+\d{1,3}[\s-]?)?(?:\d{10}|\d{5}[\s-]\d{5}|\d{3}[\s-]\d{3}[\s-]\d{4})(?![\w-])"
)


def redact(text: str) -> str:
    """Replace e-mail addresses and phone numbers with placeholders."""
    return _PHONE.sub("[phone]", _EMAIL.sub("[email]", text))
