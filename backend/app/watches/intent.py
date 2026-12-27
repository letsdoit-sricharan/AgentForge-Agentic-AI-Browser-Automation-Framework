"""Does a message ask to be told when something opens, rather than now? (M19)

"Tell me when Starfall tickets open in Chennai", "let me know when bookings
open", "notify me once Dune is available on Friday", "watch for tickets".
Narrow on purpose: "when does it start?" or "tickets for when?" are not.
"""

from __future__ import annotations

import re

_WATCH = re.compile(
    r"""
    \b(?:tell|notify|alert|ping|inform|message|update)\s+me\s+(?:when|once|as\s+soon\s+as|if)\b
    | \blet\s+me\s+know\s+(?:when|once|as\s+soon\s+as|if)\b
    | \b(?:keep\s+an\s+eye|watch)\s+(?:out\s+)?for\b
    | \bkeep\s+(?:checking|watching)\b
    | \bwhen(?:ever)?\s+(?:the\s+)?(?:tickets?|bookings?|booking)\s+(?:open|opens|go\s+live|goes\s+live|start|starts|are\s+open|is\s+open)\b
    """,
    re.IGNORECASE | re.VERBOSE,
)


def is_watch_message(message: str) -> bool:
    return bool(_WATCH.search(message))
