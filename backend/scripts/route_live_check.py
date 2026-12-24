"""Live check of the M10 plugin router through the configured LLM(s).

Usage (from backend/):  .venv/Scripts/python.exe scripts/route_live_check.py

Sends a few made-up requests (no personal details) to PluginRouter with the
installed plugins' manifests, one LLM call each. Prints the LLM's pick next to
what the keyword router alone would pick, and the expected answer. A message
that fell back to keywords (LLM failed) counts as a failure, since this check
is about the LLM path. Never prints keys.
"""

from __future__ import annotations

import asyncio
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.llm import FakeLLMClient, LLMNotConfigured, job_llm_client  # noqa: E402
from app.plugins.bookmyshow.plugin import BookMyShowPlugin  # noqa: E402
from app.plugins.pricecheck.plugin import PriceCheckPlugin  # noqa: E402
from app.routing import PluginRouter  # noqa: E402

# (message, expected plugin or None for "can't do that yet")
CASES = [
    ("Is Starfall playing anywhere in Chennai tonight?", "bookmyshow"),           # no keyword
    ("what does the Aurora kettle go for these days", "pricecheck"),             # no keyword
    ("Book me a flight to Delhi on Friday", None),
    ("how much are tickets for Dune at PVR?", "bookmyshow"),                      # keywords tie
    ("is the Nimbus backpack available?", "pricecheck"),
    ("order a pizza for tonight", None),
]


async def main() -> int:
    manifests = [BookMyShowPlugin().manifest, PriceCheckPlugin().manifest]
    keywords = PluginRouter(manifests, client=FakeLLMClient([LLMNotConfigured("off")] * len(CASES)))
    failures = wrong = 0
    for message, expected in CASES:
        router = PluginRouter(manifests, client=job_llm_client())
        started = time.perf_counter()
        decision = await router.route(message)
        took = time.perf_counter() - started
        by_keywords = await keywords.route(message)
        ok = decision.plugin == expected and (expected is not None or decision.outcome == "unsupported")
        print(f"{message!r}")
        print(f"   LLM: {decision.outcome} -> {decision.plugin} via {decision.source} ({took:.1f}s) {decision.reason!r}")
        print(f"   keywords alone: {by_keywords.outcome} -> {by_keywords.plugin}")
        print(f"   expected: {expected}  {'OK' if ok else 'WRONG'}")
        if decision.source != "llm":
            failures += 1
        elif not ok:
            wrong += 1
    print(f"\n{len(CASES)} requests: {failures} fell back to keywords, {wrong} routed wrongly by the LLM")
    return 0 if failures == wrong == 0 else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
