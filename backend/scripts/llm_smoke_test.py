"""One tiny live call to each configured LLM provider, through app.llm.

Usage (from backend/):  .venv/Scripts/python.exe scripts/llm_smoke_test.py

Checks the whole path the app uses: settings -> OpenAICompatibleClient ->
provider -> JSON validated into a pydantic model. Each provider is called
separately (no fallback) so a broken one cannot hide behind the other.
Uses one request per provider (more only if it retries or asks for a
repair). Prints results and token counts, never the keys.
"""

from __future__ import annotations

import asyncio
import sys
import time
from pathlib import Path
from typing import Optional

from pydantic import BaseModel, Field

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.core.config import settings  # noqa: E402
from app.llm import LLMError, configured_providers  # noqa: E402
from app.llm.openai_compat import OpenAICompatibleClient  # noqa: E402


class SmokeAnswer(BaseModel):
    movie: str
    city: str
    ticket_count: int = Field(ge=1, le=10)
    preferred_time: Optional[str] = None


SYSTEM = "Extract the booking details from the user's message."
USER = "Book 3 tickets for Starfall in Chennai tonight around 9 pm"


async def main() -> int:
    configs = configured_providers(settings)
    if not configs:
        print("No provider is configured: set LLM_API_KEY and LLM_MODEL in backend/.env")
        return 1
    failures = 0
    for config in configs:
        client = OpenAICompatibleClient(config)
        print(f"\n== {client.name} ({config.json_mode}) ==")
        start = time.perf_counter()
        try:
            result = await client.complete_json(SmokeAnswer, system=SYSTEM, user=USER)
        except LLMError as exc:
            failures += 1
            print(f"  FAILED: {type(exc).__name__}: {exc}")
            continue
        seconds = time.perf_counter() - start
        print(f"  answer : {result.value.model_dump()}")
        print(f"  usage  : {result.usage.to_dict()}")
        print(f"  time   : {seconds:.1f}s")
        ok = (
            result.value.ticket_count == 3
            and "starfall" in result.value.movie.lower()
            and "chennai" in result.value.city.lower()
        )
        print("  check  : " + ("OK" if ok else "UNEXPECTED VALUES"))
        failures += 0 if ok else 1
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
