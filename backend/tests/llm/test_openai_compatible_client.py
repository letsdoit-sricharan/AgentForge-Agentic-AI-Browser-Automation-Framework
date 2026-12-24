"""M8: the real OpenAI-compatible client, driven through a mocked HTTP
transport. Requests are inspected exactly as a provider would receive them;
no socket is ever opened."""

from __future__ import annotations

import json

import httpx
import pytest
from pydantic import BaseModel, Field

from app.llm import LLMBadOutput, LLMRateLimited, LLMUnavailable
from app.llm.openai_compat import PRESETS, OpenAICompatibleClient, ProviderConfig

KEY = "test-key-not-real"


class Pick(BaseModel):
    theatre: str
    count: int = Field(ge=1, le=10)


def _completion(content: str | None, prompt_tokens: int = 50, completion_tokens: int = 10) -> dict:
    return {
        "id": "x",
        "object": "chat.completion",
        "created": 0,
        "model": "m",
        "choices": [
            {"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": content}}
        ],
        "usage": {
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "total_tokens": prompt_tokens + completion_tokens,
        },
    }


def _error(status: int, message: str) -> httpx.Response:
    return httpx.Response(status, json={"error": {"message": message, "type": "x", "code": status}})


class Provider:
    """Scripted HTTP responses; records every request body."""

    def __init__(self, *responses) -> None:
        self.responses = list(responses)
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        if isinstance(item, httpx.Response):
            return item
        return httpx.Response(200, json=_completion(item) if isinstance(item, str) or item is None else item)

    def body(self, n: int) -> dict:
        return json.loads(self.requests[n].content)


def _client(provider: Provider, preset: str = "gemini", **overrides):
    sleeps: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)

    config = ProviderConfig(
        provider=preset,
        api_key=KEY,
        model="m-1",
        base_url=PRESETS[preset].base_url,
        json_mode=PRESETS[preset].json_mode,
        **overrides,
    )
    http = httpx.AsyncClient(transport=httpx.MockTransport(provider))
    return OpenAICompatibleClient(config, http_client=http, sleep=fake_sleep), sleeps


async def test_a_valid_reply_is_parsed_and_counted():
    provider = Provider('{"theatre": "Galaxy", "count": 2}')
    client, _ = _client(provider, price_input_per_million=1.0, price_output_per_million=2.0)
    result = await client.complete_json(Pick, system="Pick a show.", user="2 tickets at Galaxy")

    assert result.value == Pick(theatre="Galaxy", count=2)
    assert (result.provider, result.model) == ("gemini", "m-1")
    assert result.usage.to_dict() == {
        "calls": 1, "prompt_tokens": 50, "completion_tokens": 10, "total_tokens": 60,
        "cost_usd": round((50 * 1.0 + 10 * 2.0) / 1_000_000, 6),
    }

    request = provider.requests[0]
    assert str(request.url) == PRESETS["gemini"].base_url + "chat/completions"
    assert request.headers["authorization"] == f"Bearer {KEY}"
    body = provider.body(0)
    assert body["model"] == "m-1"
    assert body["response_format"]["type"] == "json_schema"
    assert body["response_format"]["json_schema"]["name"] == "Pick"
    system, user = body["messages"]
    assert system["role"] == "system" and system["content"].startswith("Pick a show.")
    assert '"theatre"' in system["content"]  # the schema travels in the prompt too
    assert user == {"role": "user", "content": "2 tickets at Galaxy"}


async def test_groq_asks_for_a_json_object():
    provider = Provider('{"theatre": "A", "count": 1}')
    client, _ = _client(provider, preset="groq")
    await client.complete_json(Pick, system="s", user="u")
    assert str(provider.requests[0].url) == "https://api.groq.com/openai/v1/chat/completions"
    assert provider.body(0)["response_format"] == {"type": "json_object"}


async def test_contact_details_are_removed_before_sending():
    provider = Provider('{"theatre": "A", "count": 1}')
    client, _ = _client(provider)
    await client.complete_json(
        Pick, system="Page shows riya@example.com", user="Contact 9876543210 for Galaxy"
    )
    sent = provider.requests[0].content.decode()
    assert "riya@example.com" not in sent and "9876543210" not in sent
    assert "[email]" in sent and "[phone]" in sent


async def test_an_invalid_reply_gets_one_repair_request():
    provider = Provider('{"theatre": "Galaxy", "count": 40}', '{"theatre": "Galaxy", "count": 4}')
    client, _ = _client(provider)
    result = await client.complete_json(Pick, system="s", user="u")
    assert result.value.count == 4
    assert result.usage.calls == 2 and result.usage.total_tokens == 120
    repair = provider.body(1)["messages"]
    assert repair[2] == {"role": "assistant", "content": '{"theatre": "Galaxy", "count": 40}'}
    assert "count" in repair[3]["content"] and "corrected JSON" in repair[3]["content"]


async def test_two_invalid_replies_raise_bad_output_with_usage():
    provider = Provider("no idea", None)
    client, _ = _client(provider)
    with pytest.raises(LLMBadOutput) as info:
        await client.complete_json(Pick, system="s", user="u")
    assert info.value.usage.calls == 2
    assert len(provider.requests) == 2


async def test_rate_limit_is_retried_with_backoff_then_reported():
    provider = Provider(*[_error(429, "quota exceeded")] * 3)
    client, sleeps = _client(provider, max_retries=2)
    with pytest.raises(LLMRateLimited) as info:
        await client.complete_json(Pick, system="s", user="u")
    assert len(provider.requests) == 3
    assert sleeps == [1.0, 2.0]
    assert info.value.usage.calls == 3


async def test_a_retry_that_succeeds_returns_the_answer():
    provider = Provider(_error(429, "slow down"), '{"theatre": "A", "count": 1}')
    client, sleeps = _client(provider)
    result = await client.complete_json(Pick, system="s", user="u")
    assert result.value.theatre == "A" and result.usage.calls == 2 and sleeps == [1.0]


@pytest.mark.parametrize(
    "failure",
    [_error(500, "boom"), _error(503, "overloaded"), httpx.ConnectError("refused")],
)
async def test_transient_failures_are_retried_then_unavailable(failure):
    provider = Provider(failure, failure)
    client, sleeps = _client(provider, max_retries=1)
    with pytest.raises(LLMUnavailable, match="unreachable"):
        await client.complete_json(Pick, system="s", user="u")
    assert len(provider.requests) == 2 and sleeps == [1.0]


@pytest.mark.parametrize("status", [401, 403])
async def test_a_rejected_key_is_not_retried_and_not_echoed(status):
    provider = Provider(_error(status, f"Incorrect API key provided: {KEY}"))
    client, sleeps = _client(provider)
    with pytest.raises(LLMUnavailable, match="rejected the API key") as info:
        await client.complete_json(Pick, system="s", user="u")
    assert KEY not in str(info.value)
    assert len(provider.requests) == 1 and sleeps == []


async def test_an_unknown_model_is_reported_by_name():
    provider = Provider(_error(404, "model not found"))
    client, _ = _client(provider)
    with pytest.raises(LLMUnavailable, match="no model named 'm-1'"):
        await client.complete_json(Pick, system="s", user="u")


async def test_a_rejected_json_mode_is_retried_without_it():
    provider = Provider(
        _error(400, "response_format json_schema is not supported for this model"),
        '{"theatre": "A", "count": 1}',
    )
    client, sleeps = _client(provider)
    result = await client.complete_json(Pick, system="s", user="u")
    assert result.value.theatre == "A"
    assert "response_format" in provider.body(0)
    assert "response_format" not in provider.body(1)
    assert sleeps == []


async def test_any_other_bad_request_is_not_retried():
    provider = Provider(_error(400, "messages too long"))
    client, _ = _client(provider)
    with pytest.raises(LLMUnavailable, match="rejected the request"):
        await client.complete_json(Pick, system="s", user="u")
    assert len(provider.requests) == 1


async def test_a_reply_without_choices_is_bad_output():
    empty = _completion(None)
    empty["choices"] = []
    provider = Provider(empty, empty)
    client, _ = _client(provider)
    with pytest.raises(LLMBadOutput, match="empty"):
        await client.complete_json(Pick, system="s", user="u")


# ---------------------------------------------------------------------------
# M11: connections are closed per call; images only for vision models
# ---------------------------------------------------------------------------
async def test_each_call_closes_its_own_connection(monkeypatch):
    from openai import AsyncOpenAI

    provider = Provider('{"theatre": "Galaxy", "count": 2}', '{"theatre": "Galaxy", "count": 2}')
    config = ProviderConfig(provider="gemini", api_key=KEY, model="m-1", base_url=PRESETS["gemini"].base_url)
    client = OpenAICompatibleClient(config)  # no injected http client: the real path
    made: list[AsyncOpenAI] = []

    def new_sdk():
        sdk = AsyncOpenAI(api_key=KEY, base_url=config.base_url, max_retries=0,
                          http_client=httpx.AsyncClient(transport=httpx.MockTransport(provider)))
        made.append(sdk)
        return sdk

    monkeypatch.setattr(client, "_new_sdk", new_sdk)
    for _ in range(2):
        await client.complete_json(Pick, system="s", user="u")
    assert len(made) == 2 and all(sdk.is_closed() for sdk in made)


async def test_an_injected_http_client_is_left_open():
    provider = Provider('{"theatre": "Galaxy", "count": 2}')
    client, _ = _client(provider)
    await client.complete_json(Pick, system="s", user="u")
    assert not client._http_client.is_closed


async def test_images_are_sent_to_vision_models_and_dropped_otherwise():
    reply = '{"theatre": "Galaxy", "count": 2}'
    vision_provider, text_provider = Provider(reply), Provider(reply)
    vision, _ = _client(vision_provider, vision=True)
    text_only, _ = _client(text_provider, preset="groq")
    await vision.complete_json(Pick, system="s", user="u", images=[b"\xff\xd8jpeg"])
    await text_only.complete_json(Pick, system="s", user="u", images=[b"\xff\xd8jpeg"])
    parts = vision_provider.body(0)["messages"][1]["content"]
    assert parts[0] == {"type": "text", "text": "u"} and parts[1]["type"] == "image_url"
    assert text_provider.body(0)["messages"][1]["content"] == "u"
