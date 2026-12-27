"""Which language to pick in the "language and format" popup (M18).

Pure: the popup's offered languages and the request in, a decision out. The
page object does the clicking.

* No language asked for: the first one offered (the site's own order).
* The one asked for is offered: that one.
* It is not offered, asked for firmly ("in Hindi"): ask the user which of the
  offered ones they want. Nothing is picked for them.
* It is not offered, only a preference (a saved one, or "preferably in
  Hindi"): the first one offered, and the result says so.
* The popup showed no languages: nothing to choose; the site's default is used.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Optional

from app.understanding.rules import canonical_language

_ANY = re.compile(
    r"\b(?:any|either|whatever|whichever|any one|doesn'?t matter|does not matter|no preference|first)\b",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class LanguageDecision:
    #: The offered language to click; None: the first offered (or no popup languages).
    pick: Optional[str] = None
    #: A question for the user instead of a pick.
    ask: Optional[str] = None
    #: Something the user should be told about the pick.
    note: Optional[str] = None


def _either(names: list[str]) -> str:
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " or " + names[-1]


def _offered_match(name: Optional[str], offered: list[str]) -> Optional[str]:
    if not name:
        return None
    key = name.strip().lower()
    return next((o for o in offered if o.lower() == key), None)


def _from_answer(answer: str, offered: list[str]) -> tuple[bool, Optional[str]]:
    """(understood, language) for the user's reply to "which language?"."""
    text = answer.strip()
    number = re.fullmatch(r"(?:option\s+|number\s+)?(\d{1,2})\s*[.!]?", text, re.IGNORECASE)
    if number:
        index = int(number.group(1))
        return (True, offered[index - 1]) if 1 <= index <= len(offered) else (False, None)
    for word in re.findall(r"[A-Za-z]+", text):
        match = _offered_match(canonical_language(word) or word, offered)
        if match:
            return True, match
    if _ANY.search(text):
        return True, offered[0]
    return False, None


def decide_language(
    want: Optional[str], hardness: Optional[str], offered: list[str], answer: Optional[str] = None
) -> LanguageDecision:
    if not offered:
        if want:
            return LanguageDecision(note=f"The site did not show a choice of language, so I couldn't pick {want}.")
        return LanguageDecision()
    if answer:
        understood, pick = _from_answer(answer, offered)
        if understood:
            return LanguageDecision(pick=pick)
        return LanguageDecision(ask=f"Please pick one of the languages it's showing in: {_either(offered)}.")
    if not want:
        return LanguageDecision(pick=offered[0])
    match = _offered_match(want, offered)
    if match:
        return LanguageDecision(pick=match)
    if hardness == "soft":
        return LanguageDecision(
            pick=offered[0], note=f"It isn't showing in {want}; these shows are in {offered[0]}."
        )
    return LanguageDecision(
        ask=f"It isn't showing in {want} here. It's showing in {_either(offered)}: which would you like?"
    )
