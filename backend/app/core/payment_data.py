"""Refuse payment details before anything stores them (M16).

AgentForge never pays: a booking stops at the site's own payment page and
the user pays there (UPI app or QR). So it never needs a card number, a
CVV, a UPI PIN or an OTP, and none must reach the database, the logs or an
LLM. The API checks every message, answer, input and choice with
:func:`find_payment_data` and refuses the request (nothing saved) when it
finds one.

What counts:

* a card number: 13-19 digits, maybe split by spaces or dashes, that pass
  the Luhn check (phone numbers are 10 digits and never match);
* a CVV/CVC, UPI PIN, MPIN or OTP: the word followed by 3-8 digits.
"""

from __future__ import annotations

import re
from typing import Any, Iterable

_CARD = re.compile(r"(?<![\d-])(?:\d[ -]?){12,18}\d(?![\d-])")
_SECRET_CODE = re.compile(
    r"\b(?:cvv2?|cvc2?|card\s+verification(?:\s+(?:value|code))?|security\s+code|"
    r"upi\s*pin|m-?pin|atm\s*pin|card\s*pin|otp|one[\s-]time\s+password)\b"
    r"\s*(?:is|was|=|:|-|no\.?|number|code)?\s*\d{3,8}\b",
    re.IGNORECASE,
)

REFUSAL = (
    "That looks like payment details (a card number, CVV, PIN or OTP). AgentForge never needs "
    "them: it stops at the site's own payment page and you pay there. Send the request without them."
)


def _luhn(digits: str) -> bool:
    total = 0
    for i, ch in enumerate(reversed(digits)):
        d = int(ch)
        if i % 2 == 1:
            d *= 2
            if d > 9:
                d -= 9
        total += d
    return total % 10 == 0


def _strings(value: Any) -> Iterable[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for k, v in value.items():
            yield str(k)
            yield from _strings(v)
    elif isinstance(value, (list, tuple, set)):
        for item in value:
            yield from _strings(item)


def find_payment_data(*values: Any) -> str | None:
    """What kind of payment detail is in ``values`` (strings, dicts, lists), or None."""
    for text in (t for v in values for t in _strings(v)):
        for match in _CARD.finditer(text):
            digits = re.sub(r"\D", "", match.group())
            if 13 <= len(digits) <= 19 and _luhn(digits):
                return "card number"
        if _SECRET_CODE.search(text):
            return "security code"
    return None
