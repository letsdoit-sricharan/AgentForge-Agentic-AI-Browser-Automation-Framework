"""A scripted LLM for tests: no network, no key, fully predictable."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable, Sequence

from pydantic import BaseModel

from app.llm.budget import LLMUsage
from app.llm.client import LLMClient, LLMResult, T, parse_json_reply


@dataclass(frozen=True)
class FakeCall:
    schema: type[BaseModel]
    system: str
    user: str
    images: tuple[bytes, ...] = ()


class FakeLLMClient(LLMClient):
    """Answers each call with the next scripted reply.

    A reply may be a pydantic object, a dict or JSON text (validated against
    the requested schema, like a real reply), an exception to raise, or a
    function ``(schema, system, user) -> reply``. Every call is recorded in
    ``calls``. Running out of replies fails the test loudly.
    """

    def __init__(
        self,
        replies: Iterable[Any] = (),
        *,
        name: str = "fake",
        prompt_tokens: int = 100,
        completion_tokens: int = 20,
    ) -> None:
        self._replies = list(replies)
        self.name = name
        self.calls: list[FakeCall] = []
        self._tokens = (prompt_tokens, completion_tokens)

    async def complete_json(
        self, schema: type[T], *, system: str, user: str, images: Sequence[bytes] = ()
    ) -> LLMResult[T]:
        self.calls.append(FakeCall(schema, system, user, tuple(images)))
        if not self._replies:
            raise AssertionError(f"FakeLLMClient {self.name!r} has no scripted reply left.")
        reply = self._replies.pop(0)
        if callable(reply) and not isinstance(reply, type):
            reply = reply(schema, system, user)
        usage = LLMUsage(calls=1, prompt_tokens=self._tokens[0], completion_tokens=self._tokens[1])
        if isinstance(reply, BaseException):
            if getattr(reply, "usage", "absent") is None:
                reply.usage = usage  # type: ignore[attr-defined]
            raise reply
        if isinstance(reply, schema):
            value = reply
        elif isinstance(reply, str):
            value = parse_json_reply(reply, schema)
        else:
            value = schema.model_validate(reply)
        return LLMResult(value, usage, provider=self.name, model="fake")
