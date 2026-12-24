"""Client for any provider that speaks the OpenAI chat-completions API.

Gemini (Google AI Studio), Groq, OpenRouter and OpenAI itself all do, so
one implementation covers them; only the base URL, key, model and the
JSON mode differ (see ``PRESETS``). This is the only module in the app that
imports the ``openai`` package.

Every reply is validated against the requested pydantic schema here,
because the providers' own schema enforcement is not reliable on every
model. An invalid reply gets one repair request before ``LLMBadOutput``.
"""

from __future__ import annotations

import asyncio
import base64
import logging
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Sequence

from openai import (
    APIConnectionError,
    APIStatusError,
    AsyncOpenAI,
    AuthenticationError,
    BadRequestError,
    InternalServerError,
    NotFoundError,
    PermissionDeniedError,
    RateLimitError,
)
from pydantic import BaseModel

from app.llm.budget import LLMUsage
from app.llm.client import (
    LLMClient,
    LLMResult,
    T,
    parse_json_reply,
    redact,
    schema_instructions,
)
from app.llm.errors import LLMBadOutput, LLMRateLimited, LLMUnavailable

logger = logging.getLogger(__name__)

JSON_MODES = ("json_schema", "json_object", "none")


@dataclass(frozen=True)
class Preset:
    base_url: str
    json_mode: str
    #: The provider's usual models accept images in the user message.
    vision: bool = False


#: Known providers. ``json_mode`` is what the provider's docs support for
#: most models; if a model rejects it the client retries without it.
PRESETS: dict[str, Preset] = {
    "gemini": Preset("https://generativelanguage.googleapis.com/v1beta/openai/", "json_schema", vision=True),
    "groq": Preset("https://api.groq.com/openai/v1", "json_object"),
    "openrouter": Preset("https://openrouter.ai/api/v1", "json_object"),
    "openai": Preset("https://api.openai.com/v1", "json_schema", vision=True),
}


@dataclass(frozen=True)
class ProviderConfig:
    provider: str
    model: str
    base_url: str
    json_mode: str = "json_object"
    api_key: str = field(default="", repr=False)
    timeout_seconds: float = 20.0
    max_retries: int = 2
    #: USD per million tokens. Free tiers cost nothing, so both default to 0.
    price_input_per_million: float = 0.0
    price_output_per_million: float = 0.0
    #: Send images to this model. When False they are dropped (text only).
    vision: bool = False

    def __post_init__(self) -> None:
        if self.json_mode not in JSON_MODES:
            raise ValueError(f"json_mode must be one of {JSON_MODES}, not {self.json_mode!r}")


class OpenAICompatibleClient(LLMClient):
    def __init__(
        self,
        config: ProviderConfig,
        *,
        http_client: Any = None,
        sleep: Callable[[float], Awaitable[Any]] = asyncio.sleep,
        backoff_seconds: float = 1.0,
    ) -> None:
        self.config = config
        self.name = f"{config.provider}:{config.model}"
        self._sleep = sleep
        self._backoff = backoff_seconds
        self._http_client = http_client

    def _new_sdk(self) -> AsyncOpenAI:
        # The SDK's own retries are off: retries are counted here so the
        # budget and the fallback provider see every attempt.
        return AsyncOpenAI(
            api_key=self.config.api_key,
            base_url=self.config.base_url,
            timeout=self.config.timeout_seconds,
            max_retries=0,
            http_client=self._http_client,
        )

    async def complete_json(
        self, schema: type[T], *, system: str, user: str, images: Sequence[bytes] = ()
    ) -> LLMResult[T]:
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": redact(system) + schema_instructions(schema)},
            {"role": "user", "content": _user_content(redact(user), images if self.config.vision else ())},
        ]
        # One connection per call, closed when the call ends: a client is
        # built per job or request, and an unclosed connection pool would
        # outlive it (and its event loop). An injected http_client (tests)
        # belongs to the caller and is left open.
        sdk = self._new_sdk()
        try:
            return await self._complete(sdk, schema, messages)
        finally:
            if self._http_client is None:
                await sdk.close()

    async def _complete(self, sdk: AsyncOpenAI, schema: type[T], messages: list[dict[str, Any]]) -> LLMResult[T]:
        usage = LLMUsage()
        json_mode = self.config.json_mode
        for repair in (False, True):
            reply, json_mode = await self._call(sdk, messages, schema, json_mode, usage)
            try:
                value = parse_json_reply(reply, schema)
            except LLMBadOutput as exc:
                if repair:
                    exc.usage = usage
                    raise
                logger.info("%s: invalid reply (%s); asking once to correct it.", self.name, exc)
                messages = [
                    *messages,
                    {"role": "assistant", "content": reply or ""},
                    {"role": "user", "content": f"{exc} Reply again with only the corrected JSON object."},
                ]
                continue
            return LLMResult(value, usage, self.config.provider, self.config.model)
        raise AssertionError("unreachable")  # pragma: no cover

    async def _call(
        self,
        sdk: AsyncOpenAI,
        messages: list[dict[str, Any]],
        schema: type[BaseModel],
        json_mode: str,
        usage: LLMUsage,
    ) -> tuple[str | None, str]:
        """One completion, retrying limits and transient failures."""
        attempt = 0
        while True:
            usage.calls += 1
            try:
                response = await sdk.chat.completions.create(
                    model=self.config.model,
                    messages=messages,  # type: ignore[arg-type]
                    **_format_args(schema, json_mode),
                )
            except BadRequestError as exc:
                if json_mode != "none" and _about_format(exc):
                    logger.info("%s rejected %s output; retrying without it.", self.name, json_mode)
                    json_mode = "none"
                    continue
                raise LLMUnavailable(
                    f"{self.name} rejected the request: {_short(exc)}", usage=usage
                ) from None
            except (AuthenticationError, PermissionDeniedError) as exc:
                # Never echo the provider's message: it may quote the key.
                raise LLMUnavailable(
                    f"{self.name} rejected the API key (HTTP {exc.status_code}).", usage=usage
                ) from None
            except NotFoundError:
                raise LLMUnavailable(
                    f"{self.config.provider} has no model named {self.config.model!r}.", usage=usage
                ) from None
            except RateLimitError:
                if attempt >= self.config.max_retries:
                    raise LLMRateLimited(
                        f"{self.name}: rate or quota limit reached.", usage=usage
                    ) from None
            except (APIConnectionError, InternalServerError) as exc:
                if attempt >= self.config.max_retries:
                    raise LLMUnavailable(
                        f"{self.name} is unreachable: {type(exc).__name__}.", usage=usage
                    ) from None
            except APIStatusError as exc:
                raise LLMUnavailable(
                    f"{self.name} failed with HTTP {exc.status_code}.", usage=usage
                ) from None
            else:
                self._count(response, usage)
                choices = getattr(response, "choices", None) or []
                content = choices[0].message.content if choices else None
                return content, json_mode
            await self._sleep(self._backoff * (2**attempt))
            attempt += 1

    def _count(self, response: Any, usage: LLMUsage) -> None:
        reported = getattr(response, "usage", None)
        if reported is None:
            return
        prompt = int(getattr(reported, "prompt_tokens", 0) or 0)
        completion = int(getattr(reported, "completion_tokens", 0) or 0)
        usage.prompt_tokens += prompt
        usage.completion_tokens += completion
        usage.cost_usd += (
            prompt * self.config.price_input_per_million
            + completion * self.config.price_output_per_million
        ) / 1_000_000


def _user_content(text: str, images: Sequence[bytes]) -> str | list[dict[str, Any]]:
    """Plain text, or text plus images as data URLs (OpenAI vision format)."""
    if not images:
        return text
    parts: list[dict[str, Any]] = [{"type": "text", "text": text}]
    for image in images:
        mime = "image/png" if image[:4] == b"\x89PNG" else "image/jpeg"
        data = base64.b64encode(image).decode("ascii")
        parts.append({"type": "image_url", "image_url": {"url": f"data:{mime};base64,{data}"}})
    return parts


def _format_args(schema: type[BaseModel], json_mode: str) -> dict[str, Any]:
    if json_mode == "json_schema":
        return {
            "response_format": {
                "type": "json_schema",
                "json_schema": {
                    "name": schema.__name__,
                    "schema": schema.model_json_schema(),
                    "strict": False,
                },
            }
        }
    if json_mode == "json_object":
        return {"response_format": {"type": "json_object"}}
    return {}


def _about_format(exc: BadRequestError) -> bool:
    text = str(exc).lower()
    return "response_format" in text or "json_schema" in text or "json mode" in text


def _short(exc: Exception, limit: int = 200) -> str:
    text = " ".join(str(exc).split())
    return text if len(text) <= limit else text[: limit - 3] + "..."
