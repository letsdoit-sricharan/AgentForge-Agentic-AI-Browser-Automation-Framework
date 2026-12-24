"""Keep secrets out of logs and job traces (M16).

:func:`redact` replaces, in any text:

* the values of the secret settings (every setting whose name has a KEY,
  SECRET, TOKEN or PASSWORD part, and the password inside DATABASE_URL);
* anything shaped like a credential: ``Bearer ...``, AgentForge access
  tokens (``af_...``), provider API keys (Google ``AIza...``, Groq
  ``gsk_...``, OpenAI/OpenRouter ``sk-...``), ``key=...`` in a URL, and the
  password in a ``scheme://user:password@host`` URL.

The log patcher (app.core.logger) runs it on every record, and the job
store on every error and trace message it saves.
"""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import urlsplit

MASK = "[redacted]"
# A setting named ..._KEY, ..._SECRET, ..._TOKEN or ..._PASSWORD (not ..._TOKENS).
SECRET_NAME = re.compile(r"(?:^|_)(?:KEY|SECRET|TOKEN|PASSWORD)(?:$|_)", re.IGNORECASE)
_PATTERNS = [
    (re.compile(r"(?i)\b(bearer\s+)[A-Za-z0-9._~+/=-]{8,}"), r"\1" + MASK),
    (re.compile(r"\baf_[A-Za-z0-9_-]{20,}"), MASK),
    (re.compile(r"\bAIza[0-9A-Za-z_-]{30,}"), MASK),
    (re.compile(r"\bgsk_[0-9A-Za-z]{20,}"), MASK),
    (re.compile(r"\bsk-(?:or-v1-|proj-)?[0-9A-Za-z_-]{20,}"), MASK),
    (re.compile(r"(?i)([?&](?:api[_-]?)?key=)[^&\s\"']+"), r"\1" + MASK),
    (re.compile(r"(?i)(\b[a-z][a-z0-9+.-]*://[^:/@\s]+:)[^@\s]+(@)"), r"\1" + MASK + r"\2"),
]
_values: list[str] | None = None


def secret_values(settings: Any) -> list[str]:
    """The secret values in ``settings`` worth masking (6+ characters)."""
    found = []
    for name, value in vars(settings).items():
        if not isinstance(value, str) or not value:
            continue
        if SECRET_NAME.search(name):
            found.append(value)
        elif name == "DATABASE_URL":
            password = urlsplit(value).password
            if password:
                found.append(password)
    return sorted({v for v in found if len(v) >= 6}, key=len, reverse=True)


def remember_secrets(settings: Any) -> None:
    """Mask these settings' secret values from now on (called at log setup)."""
    global _values
    _values = secret_values(settings)


def redact(text: Any) -> Any:
    """``text`` with secrets masked; anything that is not a string is returned as is."""
    if not isinstance(text, str) or not text:
        return text
    if _values is None:
        from app.core.config import settings

        remember_secrets(settings)
    for value in _values or ():
        if value in text:
            text = text.replace(value, MASK)
    for pattern, replacement in _PATTERNS:
        text = pattern.sub(replacement, text)
    return text


def redact_all(value: Any) -> Any:
    """:func:`redact` every string inside lists and dicts."""
    if isinstance(value, str):
        return redact(value)
    if isinstance(value, dict):
        return {k: redact_all(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [redact_all(v) for v in value]
    return value
