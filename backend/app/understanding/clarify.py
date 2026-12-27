"""
One clear question for the first thing the task still needs, and reading the
user's pick from a list of choices.
"""

from __future__ import annotations

import re
from typing import Optional

from pydantic import BaseModel, Field

from app.understanding.slots import MAX_TICKETS, REQUIRED_SLOTS, Choice, TaskDraft

# Optional slots are only asked about when what the user said was ambiguous.
_OPTIONAL_ORDER = ("preferred_time", "earliest_time", "latest_time", "max_price", "preferred_theatre", "language")


class Question(BaseModel):
    slot: str
    text: str
    choices: list[Choice] = Field(default_factory=list)


def _either(labels: list[str]) -> str:
    if len(labels) <= 2:
        return " or ".join(labels)
    return ", ".join(labels[:-1]) + " or " + labels[-1]


def _missing_text(slot: str, draft: TaskDraft) -> str:
    if slot == "movie":
        return "Which movie would you like to watch?"
    if slot == "city":
        return f"Which city should I look for {draft.movie} in?" if draft.movie else "Which city should I look in?"
    if slot == "show_date":
        return "Which day would you like to go? For example today, tomorrow, Friday or 25 Dec."
    if slot == "ticket_count":
        return f"How many tickets do you need (1 to {MAX_TICKETS})?"
    raise ValueError(slot)


def _ambiguous_text(slot: str, choices: list[Choice]) -> str:
    options = _either([choice.label for choice in choices])
    return {
        "movie": f"Which movie do you mean: {options}?",
        "city": f"Which city do you mean: {options}?",
        "show_date": f"Which day do you mean: {options}?",
        "ticket_count": f"How many tickets: {options}?",
        "preferred_time": f"Which show time do you mean: {options}?",
        "earliest_time": f"Shows starting after which time: {options}?",
        "latest_time": f"Shows starting before which time: {options}?",
        "max_price": f"What is the most you want to pay per ticket: {options}?",
        "preferred_theatre": f"Which theatre do you mean: {options}?",
        "language": f"Which language: {options}?",
    }.get(slot, f"Which {slot.replace('_', ' ')} do you mean: {options}?")


def next_question(draft: TaskDraft) -> Optional[Question]:
    """The single question to ask next, or None when the task is complete."""
    for slot in REQUIRED_SLOTS:
        if slot in draft.ambiguous:
            choices = draft.ambiguous[slot]
            return Question(slot=slot, text=_ambiguous_text(slot, choices), choices=choices)
        if getattr(draft, slot) is None:
            text = _missing_text(slot, draft)
            if slot in draft.invalid:
                text = f"{draft.invalid[slot]}. {text}"
            return Question(slot=slot, text=text)
    for slot in _OPTIONAL_ORDER:
        if slot in draft.ambiguous:
            choices = draft.ambiguous[slot]
            return Question(slot=slot, text=_ambiguous_text(slot, choices), choices=choices)
    for slot, choices in draft.ambiguous.items():
        return Question(slot=slot, text=_ambiguous_text(slot, choices), choices=choices)
    return None


_ORDINALS = {
    "first": 1, "1st": 1, "second": 2, "2nd": 2, "third": 3, "3rd": 3, "fourth": 4, "4th": 4,
    "one": 1, "two": 2, "three": 3, "four": 4,
}


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9₹: ]+", " ", text.lower()).strip()


def pick_choice(answer: str, choices: list[Choice]) -> tuple[Optional[str], bool]:
    """
    The value of the choice the answer names, and whether the answer was only
    a pick ("2", "the first one") rather than a sentence with more in it.
    """
    low = _norm(answer)
    if not low or not choices:
        return None, False
    pick = re.fullmatch(
        r"(?:option\s+|number\s+|no\s+)?(?:the\s+)?(\d+|" + "|".join(_ORDINALS) + r"|last)(?:\s+one)?(?:\s+please)?",
        low,
    )
    if pick:
        token = pick.group(1)
        index = len(choices) if token == "last" else int(token) if token.isdigit() else _ORDINALS[token]
        if 1 <= index <= len(choices):
            return choices[index - 1].value, True
        return None, False
    matches = [
        choice for choice in choices
        if _norm(choice.value) == low or _norm(choice.label) == low
        or re.search(rf"\b{re.escape(_norm(choice.label))}\b", low)
        or (len(low) >= 3 and re.search(rf"\b{re.escape(low)}\b", _norm(choice.label)))
    ]
    if len(matches) == 1:
        exact = _norm(matches[0].label) == low or _norm(matches[0].value) == low
        return matches[0].value, exact
    return None, False
