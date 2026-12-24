"""Live check of the M9 request reader through the configured LLM(s).

Usage (from backend/):  .venv/Scripts/python.exe scripts/understand_live_check.py

Sends a few made-up booking requests (no personal details) through the same
path the API uses: Understander -> job_llm_client (primary, then fallback).
For each message it prints which provider answered, the slots read, and the
question asked, next to what the rule parser alone would give. If the LLM call
fails, the reader falls back to the rules; that is reported as a failure here,
since this check is about the LLM path. Never prints keys. About 10 LLM calls.
"""

from __future__ import annotations

import asyncio
import sys
import time
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.llm import LLMClient, LLMError, LLMResult, job_llm_client  # noqa: E402
from app.understanding import Understander, Understanding  # noqa: E402
from app.understanding.rules import parse_rules  # noqa: E402

# (opening message, the answer to give for each question slot). The answer
# follows whichever question is actually asked; at most 5 turns.
CONVERSATIONS = [
    ("two tikets for intersteller in banglore tomorow evening", {}),
    ("Book Starfall this friday around 9, prefer PVR",
     {"city": "Chennai", "preferred_time": "9 pm", "ticket_count": "2"}),
    ("I want to see Dune next weekend", {"city": "Chennai", "show_date": "1", "ticket_count": "3"}),
    ("Book a ticket for Oppenheimer on christmas eve in Pune", {}),
]
MAX_TURNS = 5


class Recording(LLMClient):
    """Passes calls through and remembers what happened."""

    def __init__(self, inner: LLMClient):
        self.inner = inner
        self.events: list[str] = []

    async def complete_json(self, schema, *, system, user) -> LLMResult:
        started = time.perf_counter()
        try:
            result = await self.inner.complete_json(schema, system=system, user=user)
        except LLMError as exc:
            self.events.append(f"LLM FAILED: {type(exc).__name__}: {exc}")
            raise
        took = time.perf_counter() - started
        self.events.append(
            f"{result.provider}:{result.model}, {result.usage.total_tokens} tokens, {took:.1f}s"
        )
        return result


def _show(result: Understanding) -> str:
    known = {k: str(v) for k, v in result.draft.known().items()}
    line = f"      slots: {known}"
    if result.draft.ambiguous:
        line += "\n      ambiguous: " + str({k: [c.value for c in v] for k, v in result.draft.ambiguous.items()})
    if result.question:
        line += f"\n      asks ({result.question.slot}): {result.question.text}"
    else:
        line += "\n      COMPLETE"
    return line


async def main() -> int:
    today = date.today()
    failures = 0
    calls = tokens = 0
    print(f"Today: {today.isoformat()} ({today.strftime('%A')})\n")
    for number, (opening, answers) in enumerate(CONVERSATIONS, 1):
        print(f"Conversation {number}")
        client = Recording(job_llm_client())  # one budget per conversation, like one job
        understander = Understander(client=client)
        previous = None
        message = opening
        for _turn in range(MAX_TURNS):
            before = len(client.events)
            expecting = previous.question.slot if previous and previous.question else None
            result = await understander.understand(
                message, draft=previous.draft if previous else None, expecting=expecting, today=today
            )
            event = client.events[before] if len(client.events) > before else "no LLM call"
            print(f"  user: {message!r}")
            print(f"    via {result.source} ({event})")
            print(_show(result))
            ruled = parse_rules(message, today, expecting=expecting)
            print(f"      rules alone would read: { {k: str(v) for k, v in ruled.known().items()} }")
            if result.source != "llm":
                failures += 1
            previous = result
            if result.complete:
                break
            if result.question.slot not in answers:
                print(f"      (no scripted answer for {result.question.slot}; stopping here)")
                break
            message = answers.pop(result.question.slot)
        calls += client.inner.budget.used.calls
        tokens += client.inner.budget.used.total_tokens
        print()
    print(f"LLM use: {calls} calls, {tokens} tokens")
    print("OK" if failures == 0 else f"{failures} message(s) fell back to the rules")
    return 0 if failures == 0 else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
