"""M8: the provider-neutral pieces of app/llm (no network anywhere)."""

from __future__ import annotations

import ast
import logging
from pathlib import Path
from types import SimpleNamespace
from typing import Optional

import pytest
from pydantic import BaseModel, Field

from app.llm import (
    BudgetedClient,
    DisabledClient,
    FakeLLMClient,
    FallbackClient,
    LLMBadOutput,
    LLMBudget,
    LLMBudgetExceeded,
    LLMNotConfigured,
    LLMRateLimited,
    LLMUnavailable,
    LLMUsage,
    build_llm_client,
    job_llm_client,
    parse_json_reply,
    provider_config,
    redact,
)
from app.llm.openai_compat import PRESETS, OpenAICompatibleClient, ProviderConfig

APP_DIR = Path(__file__).resolve().parents[2] / "app"


class Pick(BaseModel):
    theatre: str
    count: int = Field(ge=1, le=10)
    note: Optional[str] = None


# ---------------------------------------------------------------------------
# Reply parsing: the schema is enforced here, whatever the provider did
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "reply",
    [
        '{"theatre": "Galaxy", "count": 2}',
        '```json\n{"theatre": "Galaxy", "count": 2}\n```',
        '```\n{"theatre": "Galaxy", "count": 2}\n```',
        'Sure! Here it is: {"theatre": "Galaxy", "count": 2} Hope that helps.',
    ],
)
def test_valid_replies_are_accepted(reply):
    assert parse_json_reply(reply, Pick) == Pick(theatre="Galaxy", count=2)


@pytest.mark.parametrize(
    ("reply", "reason"),
    [
        (None, "empty"),
        ("   ", "empty"),
        ("I cannot help with that.", "not JSON"),
        ('{"theatre": "Galaxy", "count": }', "not valid JSON"),
        ('{"theatre": "Galaxy"}', "count"),
        ('{"theatre": "Galaxy", "count": 40}', "count"),
        ('["Galaxy", 2]', "schema"),
    ],
)
def test_invalid_replies_say_why(reply, reason):
    with pytest.raises(LLMBadOutput, match=reason):
        parse_json_reply(reply, Pick)


# ---------------------------------------------------------------------------
# Redaction: contact details never go into a prompt
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("mail me at riya.k+bms@example.co.in please", "mail me at [email] please"),
        ("call 9876543210", "call [phone]"),
        ("call +91 98765 43210 now", "call [phone] now"),
        ("call 98765-43210", "call [phone]"),
        ("call +1 555-123-4567", "call [phone]"),
    ],
)
def test_contact_details_are_redacted(text, expected):
    assert redact(text) == expected


@pytest.mark.parametrize(
    "text",
    [
        "Show on 2026-07-25 at 07:30 PM",
        "Seats L5, L6 for 450 each, total 900",
        "Booking ID 12345, screen 3, row H",
        "Order 123456789",  # 9 digits is not a phone number
    ],
)
def test_booking_details_are_kept(text):
    assert redact(text) == text


# ---------------------------------------------------------------------------
# Budget
# ---------------------------------------------------------------------------
def test_budget_refuses_once_calls_are_used():
    budget = LLMBudget(max_calls=2, max_tokens=10_000)
    budget.charge(LLMUsage(calls=2, prompt_tokens=10))
    with pytest.raises(LLMBudgetExceeded, match="2 of 2 calls"):
        budget.check()


def test_budget_refuses_once_tokens_are_used():
    budget = LLMBudget(max_calls=50, max_tokens=500)
    budget.charge(LLMUsage(calls=1, prompt_tokens=400, completion_tokens=100))
    with pytest.raises(LLMBudgetExceeded, match="500 of 500 tokens"):
        budget.check()


def test_zero_calls_disables_the_llm():
    with pytest.raises(LLMBudgetExceeded):
        LLMBudget(max_calls=0, max_tokens=1000).check()


async def test_budgeted_client_charges_and_then_refuses_without_calling():
    fake = FakeLLMClient([{"theatre": "A", "count": 1}] * 3, prompt_tokens=100, completion_tokens=20)
    client = BudgetedClient(fake, LLMBudget(max_calls=2, max_tokens=10_000))
    await client.complete_json(Pick, system="s", user="u")
    await client.complete_json(Pick, system="s", user="u")
    assert client.budget.used.to_dict() == {
        "calls": 2, "prompt_tokens": 200, "completion_tokens": 40, "total_tokens": 240, "cost_usd": 0.0,
    }
    with pytest.raises(LLMBudgetExceeded):
        await client.complete_json(Pick, system="s", user="u")
    assert len(fake.calls) == 2  # the provider was never asked a third time


async def test_failed_calls_count_against_the_budget():
    fake = FakeLLMClient([LLMUnavailable("down"), LLMUnavailable("down")])
    client = BudgetedClient(fake, LLMBudget(max_calls=2, max_tokens=10_000))
    for _ in range(2):
        with pytest.raises(LLMUnavailable):
            await client.complete_json(Pick, system="s", user="u")
    with pytest.raises(LLMBudgetExceeded):
        await client.complete_json(Pick, system="s", user="u")


async def test_a_failure_without_reported_usage_costs_one_call():
    class Silent(DisabledClient):
        async def complete_json(self, schema, *, system, user, images=()):
            raise LLMUnavailable("down")  # usage=None

    client = BudgetedClient(Silent(), LLMBudget(max_calls=5, max_tokens=10))
    with pytest.raises(LLMUnavailable):
        await client.complete_json(Pick, system="s", user="u")
    assert client.budget.used.calls == 1


# ---------------------------------------------------------------------------
# Fallback between providers
# ---------------------------------------------------------------------------
async def test_backup_answers_when_primary_hits_its_limit():
    primary = FakeLLMClient([LLMRateLimited("free tier")], name="gemini")
    backup = FakeLLMClient([{"theatre": "Galaxy", "count": 2}], name="groq")
    result = await FallbackClient([primary, backup]).complete_json(Pick, system="s", user="u")
    assert result.value.theatre == "Galaxy"
    assert result.provider == "groq"
    assert result.usage.calls == 2  # the failed attempt is still counted
    assert len(primary.calls) == len(backup.calls) == 1


@pytest.mark.parametrize("failure", [LLMUnavailable("down"), LLMBadOutput("junk"), LLMNotConfigured("x")])
async def test_any_provider_failure_moves_to_the_next(failure):
    primary = FakeLLMClient([failure])
    backup = FakeLLMClient([{"theatre": "B", "count": 1}])
    result = await FallbackClient([primary, backup]).complete_json(Pick, system="s", user="u")
    assert result.value.theatre == "B"


async def test_when_every_provider_fails_the_last_error_is_raised_with_total_usage():
    clients = [FakeLLMClient([LLMRateLimited("a")]), FakeLLMClient([LLMUnavailable("b")])]
    with pytest.raises(LLMUnavailable, match="b") as info:
        await FallbackClient(clients).complete_json(Pick, system="s", user="u")
    assert info.value.usage.calls == 2


async def test_budget_spans_both_providers():
    primary = FakeLLMClient([LLMRateLimited("a")] * 2)
    backup = FakeLLMClient([{"theatre": "B", "count": 1}] * 2)
    client = BudgetedClient(FallbackClient([primary, backup]), LLMBudget(max_calls=2, max_tokens=10_000))
    await client.complete_json(Pick, system="s", user="u")  # 2 calls: primary failed, backup answered
    with pytest.raises(LLMBudgetExceeded):
        await client.complete_json(Pick, system="s", user="u")


# ---------------------------------------------------------------------------
# Building clients from settings
# ---------------------------------------------------------------------------
def _settings(**overrides):
    base = dict(
        LLM_PROVIDER="gemini", LLM_API_KEY="", LLM_MODEL="", LLM_BASE_URL="",
        LLM_FALLBACK_PROVIDER="groq", LLM_FALLBACK_API_KEY="", LLM_FALLBACK_MODEL="",
        LLM_FALLBACK_BASE_URL="", LLM_JSON_MODE="", LLM_TIMEOUT_SECONDS=20.0,
        LLM_MAX_RETRIES=2, LLM_JOB_MAX_CALLS=10, LLM_JOB_MAX_TOKENS=40000,
    )
    base.update(overrides)
    return SimpleNamespace(**base)


async def test_without_keys_the_llm_is_disabled():
    client = build_llm_client(_settings())
    assert isinstance(client, DisabledClient)
    with pytest.raises(LLMNotConfigured):
        await client.complete_json(Pick, system="s", user="u")


def test_the_real_settings_are_blank_in_tests():
    from app.core.config import settings

    assert isinstance(build_llm_client(settings), DisabledClient)


def test_a_key_without_a_model_is_not_used(caplog):
    with caplog.at_level(logging.ERROR, logger="app.llm.factory"):
        client = build_llm_client(_settings(LLM_API_KEY="k-primary"))
    assert isinstance(client, DisabledClient)
    assert "no model" in caplog.text
    assert "k-primary" not in caplog.text


def test_primary_only_uses_the_gemini_preset():
    client = build_llm_client(_settings(LLM_API_KEY="k1", LLM_MODEL="some-flash"))
    assert isinstance(client, OpenAICompatibleClient)
    assert client.config.base_url == PRESETS["gemini"].base_url
    assert client.config.json_mode == "json_schema"
    assert client.name == "gemini:some-flash"


def test_primary_and_fallback_are_chained_in_order():
    client = build_llm_client(
        _settings(LLM_API_KEY="k1", LLM_MODEL="m1", LLM_FALLBACK_API_KEY="k2", LLM_FALLBACK_MODEL="m2")
    )
    assert isinstance(client, FallbackClient)
    assert [c.name for c in client.clients] == ["gemini:m1", "groq:m2"]
    assert client.clients[1].config.base_url == PRESETS["groq"].base_url
    assert client.clients[1].config.json_mode == "json_object"


def test_fallback_alone_is_used_when_primary_has_no_key():
    client = build_llm_client(_settings(LLM_FALLBACK_API_KEY="k2", LLM_FALLBACK_MODEL="m2"))
    assert isinstance(client, OpenAICompatibleClient) and client.name == "groq:m2"


def test_unknown_provider_needs_a_base_url(caplog):
    assert provider_config("acme", api_key="k", model="m") is None
    custom = provider_config("acme", api_key="k", model="m", base_url="https://llm.example/v1")
    assert custom.base_url == "https://llm.example/v1" and custom.json_mode == "json_object"


def test_overrides_and_validation():
    config = provider_config("GROQ ", api_key=" k ", model=" m ", json_mode="none", timeout_seconds=5, max_retries=0)
    assert (config.provider, config.api_key, config.model, config.json_mode) == ("groq", "k", "m", "none")
    assert (config.timeout_seconds, config.max_retries) == (5.0, 0)
    with pytest.raises(ValueError, match="json_mode"):
        ProviderConfig(provider="x", model="m", base_url="u", json_mode="xml")


def test_the_api_key_never_appears_in_a_repr():
    config = provider_config("gemini", api_key="secret-key-123", model="m")
    assert "secret-key-123" not in repr(config)


def test_each_job_gets_a_fresh_budget_from_settings():
    settings = _settings(LLM_JOB_MAX_CALLS=3, LLM_JOB_MAX_TOKENS=999)
    first, second = job_llm_client(settings), job_llm_client(settings)
    assert first.budget is not second.budget
    assert (first.budget.max_calls, first.budget.max_tokens) == (3, 999)


# ---------------------------------------------------------------------------
# The fake client used across the suite
# ---------------------------------------------------------------------------
async def test_fake_client_accepts_objects_dicts_text_and_functions():
    fake = FakeLLMClient([
        Pick(theatre="A", count=1),
        {"theatre": "B", "count": 2},
        '{"theatre": "C", "count": 3}',
        lambda schema, system, user: {"theatre": user, "count": 4},
    ])
    got = [(await fake.complete_json(Pick, system="s", user=u)).value.theatre for u in "wxyz"]
    assert got == ["A", "B", "C", "z"]
    assert [c.user for c in fake.calls] == list("wxyz")


async def test_fake_client_fails_loudly_when_out_of_replies():
    with pytest.raises(AssertionError, match="no scripted reply"):
        await FakeLLMClient([]).complete_json(Pick, system="s", user="u")


# ---------------------------------------------------------------------------
# PLAN M8 "done when": only app/llm/openai_compat.py imports openai
# ---------------------------------------------------------------------------
def test_only_the_llm_module_imports_openai():
    allowed = APP_DIR / "llm" / "openai_compat.py"
    offenders = []
    for path in APP_DIR.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            names = []
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                names = [node.module]
            if any(n == "openai" or n.startswith("openai.") for n in names) and path != allowed:
                offenders.append(f"{path.relative_to(APP_DIR)}:{node.lineno}")
    assert offenders == []
