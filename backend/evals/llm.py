"""The LLM as the evaluation sees it: every call counted, optionally recorded
or replayed.

``EvalLLM`` stands in for the configured client (the harness installs it in
``app.llm.factory.build_llm_client``), so routing, understanding and
recovery calls are all counted, including the ones made before a job
exists. It works in one of three ways:

- ``disabled``: no LLM at all (the rules-only run);
- ``live``: the real configured provider(s); with a ``Recording`` every
  reply is written down;
- ``replay``: replies come from a recording only. A prompt that is not in
  it fails like an unavailable provider (the caller falls back to its
  rules) and is counted as a miss. No network is used.

A recording is keyed by the schema, the system prompt and the user prompt,
with the fixture servers' addresses replaced, so a replay matches a run on
other ports. Images are not part of the key.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional, Sequence

from app.llm.budget import LLMUsage
from app.llm.client import DisabledClient, LLMClient, LLMResult, T
from app.llm.errors import LLMError, LLMNotConfigured, LLMUnavailable

# A fixture server's address, with or without the scheme (the recovery
# prompt shows links as "127.0.0.1:5123/path").
_LOCAL_URL = re.compile(r"(?:https?://)?(?:127\.0\.0\.1|localhost):\d+")


def normalized(text: str) -> str:
    return _LOCAL_URL.sub("fixture", text)


def prompt_key(schema: type, system: str, user: str) -> str:
    text = normalized("\n\x00".join((schema.__name__, system, user)))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:24]


class Recording:
    """Replies by prompt key, saved as JSON (no keys, no secrets: only the
    model's answers to prompts about the fixture pages)."""

    def __init__(self, entries: Optional[dict[str, dict[str, Any]]] = None) -> None:
        self.entries: dict[str, dict[str, Any]] = dict(entries or {})

    @classmethod
    def load(cls, path: Path) -> Recording:
        if not path.exists():
            return cls()
        return cls(json.loads(path.read_text("utf-8")).get("replies", {}))

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        body = {"replies": dict(sorted(self.entries.items()))}
        path.write_text(json.dumps(body, indent=1, ensure_ascii=False) + "\n", "utf-8")

    def get(self, key: str) -> Optional[dict[str, Any]]:
        return self.entries.get(key)

    def put(self, key: str, schema: type, result: LLMResult, *, prompt: str = "") -> None:
        self.entries[key] = {
            "schema": schema.__name__,
            # What was asked (fixture addresses replaced), to trace a miss.
            "prompt": prompt,
            "value": result.value.model_dump(mode="json"),
            "provider": result.provider,
            "model": result.model,
            "usage": result.usage.to_dict(),
        }


@dataclass
class Counter:
    calls: int = 0
    tokens: int = 0
    cost_usd: float = 0.0
    replay_misses: int = 0
    errors: list[str] = field(default_factory=list)

    def add(self, usage: LLMUsage) -> None:
        self.calls += usage.calls
        self.tokens += usage.total_tokens
        self.cost_usd += usage.cost_usd


class EvalLLM(LLMClient):
    def __init__(
        self,
        mode: str,
        *,
        inner: Optional[LLMClient] = None,
        recording: Optional[Recording] = None,
    ) -> None:
        if mode not in ("disabled", "live", "replay"):
            raise ValueError(f"unknown LLM mode {mode!r}")
        if mode == "live" and inner is None:
            raise ValueError("a live run needs the configured client")
        if mode == "replay" and recording is None:
            raise ValueError("a replay needs a recording")
        self.mode = mode
        self.inner = inner if mode == "live" else DisabledClient() if mode == "disabled" else None
        self.recording = recording
        self.counter = Counter()
        self.name = {"disabled": "disabled", "live": getattr(inner, "name", "live"), "replay": "replay"}[mode]

    def reset(self) -> Counter:
        counter, self.counter = self.counter, Counter()
        return counter

    @property
    def enabled(self) -> bool:
        return self.mode != "disabled"

    async def complete_json(
        self, schema: type[T], *, system: str, user: str, images: Sequence[bytes] = ()
    ) -> LLMResult[T]:
        if self.mode == "disabled":
            raise LLMNotConfigured("The rules-only run uses no LLM.")
        key = prompt_key(schema, system, user)
        if self.mode == "replay":
            assert self.recording is not None
            entry = self.recording.get(key)
            if entry is None or entry.get("schema") != schema.__name__:
                self.counter.replay_misses += 1
                raise LLMUnavailable(f"No recorded reply for this prompt ({key}).")
            usage = _usage(entry.get("usage") or {})
            self.counter.add(usage)
            return LLMResult(schema.model_validate(entry["value"]), usage,
                             entry.get("provider", "replay"), entry.get("model", ""))
        assert self.inner is not None
        try:
            result = await self.inner.complete_json(schema, system=system, user=user, images=images)
        except LLMError as exc:
            self.counter.add(exc.usage or LLMUsage(calls=1))
            self.counter.errors.append(type(exc).__name__)
            raise
        self.counter.add(result.usage)
        if self.recording is not None:
            self.recording.put(key, schema, result, prompt=normalized(user))
        return result


def _usage(data: dict[str, Any]) -> LLMUsage:
    return LLMUsage(
        calls=int(data.get("calls", 1) or 1),
        prompt_tokens=int(data.get("prompt_tokens", 0)),
        completion_tokens=int(data.get("completion_tokens", 0)),
        cost_usd=float(data.get("cost_usd", 0.0)),
    )
