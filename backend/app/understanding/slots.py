"""
The task being understood: a booking request whose slots fill up over a
conversation.

A slot is either known (a value), ambiguous (two or more choices the user has
to pick from), invalid (the user gave something we cannot use, with the
reason) or missing. Nothing here guesses: a slot gets a value only from what
the user said.
"""

from __future__ import annotations

from datetime import date
from typing import Literal, Optional

from pydantic import BaseModel, Field

Hardness = Literal["hard", "soft"]

# Asked in this order; the task cannot start until all four are known.
REQUIRED_SLOTS: tuple[str, ...] = ("movie", "city", "show_date", "ticket_count")

OPTIONAL_SLOTS: tuple[str, ...] = (
    "preferred_time",
    "time_hardness",
    "preferred_theatre",
    "theatre_hardness",
    "seat_preference",
    "earliest_time",
    "latest_time",
    "max_price",
    "language",
    "language_hardness",
)

# Slots a saved profile may fill when the user leaves them out (M18).
PROFILE_SLOTS: tuple[str, ...] = ("city", "preferred_theatre", "seat_preference", "max_price", "language")

ALL_SLOTS: tuple[str, ...] = REQUIRED_SLOTS + OPTIONAL_SLOTS

MAX_TICKETS = 10


class Choice(BaseModel):
    """One option offered for an ambiguous slot."""

    label: str
    value: str


class TaskDraft(BaseModel):
    """What is known so far. Every field is empty until the user says it."""

    movie: Optional[str] = None
    city: Optional[str] = None
    show_date: Optional[date] = None
    ticket_count: Optional[int] = Field(None, ge=1, le=MAX_TICKETS)
    preferred_time: Optional[str] = None
    time_hardness: Optional[Hardness] = None
    preferred_theatre: Optional[str] = None
    theatre_hardness: Optional[Hardness] = None
    seat_preference: Optional[str] = None
    earliest_time: Optional[str] = None
    latest_time: Optional[str] = None
    max_price: Optional[float] = Field(None, gt=0)
    language: Optional[str] = None
    language_hardness: Optional[Hardness] = None

    # Slots whose value came from the user's saved preferences, not from
    # what they said (M18). A value the user states removes its slot.
    from_profile: list[str] = Field(default_factory=list)

    # slot -> choices the user must pick from
    ambiguous: dict[str, list[Choice]] = Field(default_factory=dict)
    # slot -> why what the user said cannot be used
    invalid: dict[str, str] = Field(default_factory=dict)

    def known(self) -> dict[str, object]:
        return {
            name: getattr(self, name)
            for name in ALL_SLOTS
            if getattr(self, name) is not None
        }

    def missing(self) -> list[str]:
        """Required slots with no value, in asking order."""
        return [name for name in REQUIRED_SLOTS if getattr(self, name) is None]

    def is_complete(self) -> bool:
        return not self.missing() and not self.ambiguous

    def merge(self, newer: "TaskDraft") -> "TaskDraft":
        """
        Combine with what the user said next. A value in ``newer`` wins (the
        user corrected or answered); a value replaces the ambiguity or problem
        recorded for its slot; newer ambiguities replace older ones.
        """
        data = self.model_dump()
        ambiguous = dict(self.ambiguous)
        invalid = dict(self.invalid)
        for name in ALL_SLOTS:
            value = getattr(newer, name)
            if value is not None:
                data[name] = value
                ambiguous.pop(name, None)
                invalid.pop(name, None)
        for name, choices in newer.ambiguous.items():
            data[name] = None
            ambiguous[name] = choices
            invalid.pop(name, None)
        for name, reason in newer.invalid.items():
            if getattr(newer, name) is None and name not in newer.ambiguous:
                data[name] = None
                ambiguous.pop(name, None)
                invalid[name] = reason
        data["ambiguous"] = ambiguous
        data["invalid"] = invalid
        data["from_profile"] = [
            name for name in self.from_profile
            if getattr(newer, name) is None and name not in newer.ambiguous and name not in newer.invalid
        ]
        return TaskDraft.model_validate(data)

    def with_profile(self, profile: dict[str, object]) -> "TaskDraft":
        """Fill the profile slots the user left out from their saved preferences.

        Only empty slots are filled: never one the user stated, one waiting
        for them to pick between choices, or one whose value they gave was
        unusable. A saved theatre or language is a preference (soft): it
        orders the options and never hides the others. A saved city and
        budget are used as if the user had said them.
        """
        data = self.model_dump()
        used = list(self.from_profile)
        for name in PROFILE_SLOTS:
            value = profile.get(name)
            if value in (None, "") or data[name] is not None or name in self.ambiguous or name in self.invalid:
                continue
            data[name] = value
            used.append(name)
            if name == "preferred_theatre":
                data["theatre_hardness"] = "soft"
            if name == "language":
                data["language_hardness"] = "soft"
        data["from_profile"] = used
        return TaskDraft.model_validate(data)

    def to_request_fields(self) -> dict[str, object]:
        """The explore/booking request fields. Only valid when complete."""
        if not self.is_complete():
            raise ValueError(f"the task is incomplete: missing {self.missing()}")
        return self.known()
