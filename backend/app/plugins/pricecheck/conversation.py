"""How the conversation API drives the price check (M12).

A small rule reader: the product is what is left of the message once the
question words, a price limit ("under 500 rupees") and "in stock" are taken
out. If nothing is left, it asks which product. Nothing is guessed. There is
no commit workflow: the conversation ends with the lookup's result.
"""

from __future__ import annotations

import re
from datetime import date
from typing import Any, Optional

from app.plugins.interfaces.manifest import ConversationSpec, InputRejected, Understood
from app.plugins.pricecheck.models import PriceQuery

_PRICE = re.compile(
    r"\b(?:under|below|less than|cheaper than|up ?to|within|at most|max(?:imum)?(?: of)?)\s*"
    r"(?:₹|rs\.?|inr)?\s*(\d[\d,]*(?:\.\d+)?)\s*(?:rupees|rs\.?|inr|₹|/-)?",
    re.IGNORECASE,
)
_STOCK = re.compile(r"\b(?:in[\s-]?stock|available)\b", re.IGNORECASE)
_LEAD = re.compile(
    r"^(?:please\s+|can you\s+|could you\s+|tell me\s+|i want to know\s+)*"
    r"(?:how much (?:is|are|does|do|for)|what(?:'s| is| are) the (?:price|cost)s? (?:of|for)|"
    r"what does|what do|price of|prices of|cost of|find(?: me)?|look up|check(?: if)?|"
    r"search(?: for)?|show me|get me|is|are|do you have)\s+",
    re.IGNORECASE,
)
_ARTICLE = re.compile(r"^(?:the|a|an|any|cheapest|cheaper|cheap|best|some)\s+", re.IGNORECASE)
_TRAIL = re.compile(
    r"\s+(?:cost|costs|go for|goes for|sell for|sells for|selling for|price|priced|right now|now|"
    r"in the store|at the store|please)$",
    re.IGNORECASE,
)

# A leftover made only of these words names no product ("how much?").
_FILLER = frozenset(
    "how much what whats is are the a an of for does do price prices cost costs check find look up "
    "search show me get please it this that something anything thing stuff tell can you could i want "
    "to know buy".split()
)

QUESTION = {"slot": "product", "text": "Which product should I look up?", "choices": []}


def read(message: str) -> dict[str, Any]:
    """The product, price limit and stock filter one message states."""
    text = " ".join(message.split())
    max_price = None
    match = _PRICE.search(text)
    if match:
        max_price = float(match.group(1).replace(",", ""))
        text = text[: match.start()] + " " + text[match.end():]
    in_stock = bool(_STOCK.search(text))
    text = _STOCK.sub(" ", text)
    text = " ".join(text.split()).strip(" ?.!,")
    for pattern in (_LEAD, _ARTICLE, _ARTICLE, _TRAIL, _TRAIL):
        text = pattern.sub("", text).strip(" ?.!,")
    return {
        "product": text if len(text) >= 2 and not set(re.findall(r"[a-z']+", text.lower())) <= _FILLER else None,
        "max_price": max_price,
        "in_stock_only": True if in_stock else None,
    }


async def understand(
    message: str, draft: Optional[dict[str, Any]], expecting: Optional[str], today: date
) -> Understood:
    merged = {"product": None, "max_price": None, "in_stock_only": None, **(draft or {})}
    merged.update({k: v for k, v in read(message).items() if v is not None})
    if not merged["product"]:
        return Understood(complete=False, draft=merged, question=QUESTION)
    try:
        query = PriceQuery(
            product=merged["product"],
            max_price=merged["max_price"],
            in_stock_only=bool(merged["in_stock_only"]),
        )
    except ValueError as exc:
        raise InputRejected(str(exc)) from exc
    return Understood(complete=True, draft=merged, input=query.model_dump(mode="json"))


CONVERSATION = ConversationSpec(understand=understand)
