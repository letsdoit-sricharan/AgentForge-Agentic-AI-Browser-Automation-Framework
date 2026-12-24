"""The LLM layer: the only way AgentForge talks to language models.

    from app.llm import LLMError, job_llm_client

    client = job_llm_client()            # configured provider(s) + a budget
    result = await client.complete_json(MySchema, system="...", user="...")
    result.value                         # a validated MySchema

Any failure raises ``LLMError``; callers then use their deterministic rules.
Tests use ``FakeLLMClient``.
"""

from app.llm.budget import LLMBudget, LLMUsage
from app.llm.client import (
    BudgetedClient,
    DisabledClient,
    FallbackClient,
    LLMClient,
    LLMResult,
    parse_json_reply,
    redact,
)
from app.llm.errors import (
    LLMBadOutput,
    LLMBudgetExceeded,
    LLMError,
    LLMNotConfigured,
    LLMRateLimited,
    LLMUnavailable,
)
from app.llm.factory import build_llm_client, configured_providers, job_llm_client, provider_config
from app.llm.fake import FakeLLMClient

__all__ = [
    "BudgetedClient",
    "DisabledClient",
    "FakeLLMClient",
    "FallbackClient",
    "LLMBadOutput",
    "LLMBudget",
    "LLMBudgetExceeded",
    "LLMClient",
    "LLMError",
    "LLMNotConfigured",
    "LLMRateLimited",
    "LLMResult",
    "LLMUnavailable",
    "LLMUsage",
    "build_llm_client",
    "configured_providers",
    "job_llm_client",
    "parse_json_reply",
    "provider_config",
    "redact",
]
