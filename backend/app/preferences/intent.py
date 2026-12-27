"""Is a message about saved preferences rather than a request? (M18)

"Remember my city is Chennai", "from now on I want the back rows", "save
PVR as my default", "forget my budget". Matching is deliberately narrow: a
request that only *uses* a preference ("Dune at my usual theatre") is a
request, and "save me two seats" is a booking.
"""

from __future__ import annotations

import re

_REMEMBER = re.compile(
    r"""
    ^\s*(?:(?:please|pls|also|and|ok|okay|hey)[\s,]+)*(?:remember|note\s+(?:that|down)|keep\s+in\s+mind)\b
    | \b(?:can|could|would|will)\s+you\s+remember\b
    | \bremember\s+(?:that\s+)?(?:i|i'm|i\s+am|my|we|our)\b
    | \b(?:from\s+now\s+on|going\s+forward|in\s+(?:the\s+)?future)\b
    | \b(?:save|set|store|make|use)\b[^.?!]{0,40}\b(?:as|to\s+be)\s+my\s+(?:default|preference|usual)s?\b
    """,
    re.IGNORECASE | re.VERBOSE,
)
_FORGET = re.compile(
    r"""
    ^\s*(?:(?:please|pls|ok|okay|hey)[\s,]+)*(?:forget|clear|reset|delete|remove|drop)\b[^.?!]{0,60}
    \b(?:preferences?|defaults?|profile|city|theat(?:re|er)|cinema|seats?|rows?|budget|price|language|everything)\b
    """,
    re.IGNORECASE | re.VERBOSE,
)


def is_preference_message(message: str) -> bool:
    return bool(_REMEMBER.search(message) or _FORGET.search(message))
