"""Build LLM clients from settings (``LLM_*`` in backend/.env).

A provider is used only when it has both an API key and a model. With
none configured, ``build_llm_client`` returns a ``DisabledClient`` and
callers fall back to their deterministic rules, so the app works fully
without any key.
"""

from __future__ import annotations

import logging

from app.llm.budget import LLMBudget, current_job_budget
from app.llm.client import BudgetedClient, DisabledClient, FallbackClient, LLMClient
from app.llm.openai_compat import PRESETS, OpenAICompatibleClient, ProviderConfig

logger = logging.getLogger(__name__)


def provider_config(
    provider: str,
    *,
    api_key: str,
    model: str,
    base_url: str = "",
    json_mode: str = "",
    timeout_seconds: float = 20.0,
    max_retries: int = 2,
) -> ProviderConfig | None:
    """The config for one provider, or None when it is not set up."""
    provider = (provider or "").strip().lower()
    api_key, model = (api_key or "").strip(), (model or "").strip()
    if not provider or not api_key:
        return None
    preset = PRESETS.get(provider)
    if preset is None and not base_url:
        logger.error(
            "Unknown LLM provider %r; use one of %s or set its base URL.",
            provider,
            ", ".join(sorted(PRESETS)),
        )
        return None
    if not model:
        logger.error("An API key is set for LLM provider %r but no model; it will not be used.", provider)
        return None
    return ProviderConfig(
        provider=provider,
        api_key=api_key,
        model=model,
        base_url=base_url.strip() or preset.base_url,  # type: ignore[union-attr]
        json_mode=json_mode.strip() or (preset.json_mode if preset else "json_object"),
        vision=preset.vision if preset else False,
        timeout_seconds=float(timeout_seconds),
        max_retries=int(max_retries),
    )


def configured_providers(settings=None) -> list[ProviderConfig]:
    """Primary then fallback provider, skipping any that are not set up."""
    if settings is None:
        from app.core.config import settings
    common = {
        "timeout_seconds": settings.LLM_TIMEOUT_SECONDS,
        "max_retries": settings.LLM_MAX_RETRIES,
        "json_mode": settings.LLM_JSON_MODE,
    }
    candidates = [
        provider_config(
            settings.LLM_PROVIDER,
            api_key=settings.LLM_API_KEY,
            model=settings.LLM_MODEL,
            base_url=settings.LLM_BASE_URL,
            **common,
        ),
        provider_config(
            settings.LLM_FALLBACK_PROVIDER,
            api_key=settings.LLM_FALLBACK_API_KEY,
            model=settings.LLM_FALLBACK_MODEL,
            base_url=settings.LLM_FALLBACK_BASE_URL,
            **common,
        ),
    ]
    return [c for c in candidates if c is not None]


def build_llm_client(settings=None) -> LLMClient:
    """The configured provider(s), with automatic fallback between them."""
    configs = configured_providers(settings)
    if not configs:
        return DisabledClient()
    clients: list[LLMClient] = [OpenAICompatibleClient(c) for c in configs]
    return clients[0] if len(clients) == 1 else FallbackClient(clients)


def job_llm_client(settings=None) -> BudgetedClient:
    """A client with the running job's budget, or a fresh one outside a job.

    Inside a job (the runner sets ``current_job_budget``) every client shares
    the job's budget, so its limits hold for the whole job. Outside one (an
    API request) each client gets its own budget.
    """
    if settings is None:
        from app.core.config import settings
    budget = current_job_budget.get()
    if budget is None:
        budget = LLMBudget.from_settings(settings)
    return BudgetedClient(build_llm_client(settings), budget)
