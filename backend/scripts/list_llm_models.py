"""List the model ids your LLM keys can use, to fill in LLM_MODEL and
LLM_FALLBACK_MODEL in backend/.env.

Usage (from backend/):  .venv/Scripts/python.exe scripts/list_llm_models.py

Reads the keys from backend/.env through the app settings and sends them
only to the provider they belong to. Prints model ids, never the keys.
Listing models is free: no model is run and no tokens are used.
"""

from __future__ import annotations

import sys
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.core.config import settings  # noqa: E402


def gemini_models(key: str) -> list[str]:
    response = httpx.get(
        "https://generativelanguage.googleapis.com/v1beta/models",
        headers={"x-goog-api-key": key},
        params={"pageSize": 1000},
        timeout=20,
    )
    response.raise_for_status()
    return sorted(
        m["name"].removeprefix("models/")
        for m in response.json().get("models", [])
        if "generateContent" in m.get("supportedGenerationMethods", [])
    )


def groq_models(key: str) -> list[str]:
    response = httpx.get(
        "https://api.groq.com/openai/v1/models",
        headers={"Authorization": f"Bearer {key}"},
        timeout=20,
    )
    response.raise_for_status()
    return sorted(m["id"] for m in response.json().get("data", []) if m.get("active", True))


LISTERS = {"gemini": gemini_models, "groq": groq_models}


def show(label: str, provider: str, key: str) -> None:
    provider = provider.strip().lower()
    print(f"\n== {label}: {provider or '(none)'} ==")
    if not key.strip():
        print("  no key set")
        return
    lister = LISTERS.get(provider)
    if lister is None:
        print(f"  listing is only supported for {', '.join(LISTERS)}")
        return
    try:
        names = lister(key.strip())
    except httpx.HTTPStatusError as exc:
        # The body is not printed: it may quote the key.
        print(f"  the provider refused (HTTP {exc.response.status_code}); check the key")
        return
    except httpx.HTTPError as exc:
        print(f"  could not reach the provider ({type(exc).__name__})")
        return
    for name in names:
        print(f"  {name}")
    print(f"  ({len(names)} models)")


if __name__ == "__main__":
    show("LLM_PROVIDER", settings.LLM_PROVIDER, settings.LLM_API_KEY)
    show("LLM_FALLBACK_PROVIDER", settings.LLM_FALLBACK_PROVIDER, settings.LLM_FALLBACK_API_KEY)
