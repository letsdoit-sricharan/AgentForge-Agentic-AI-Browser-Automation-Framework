"""How the conversation API drives BookMyShow (M12).

- ``understand``: M9's slot filling (one question at a time, nothing guessed)
  turns messages into an explore request.
- ``options``: the shows a finished explore job found.
- ``build_commit_input``: one explored option and its exact seats become a
  commit job's input. The option is always taken from the explore result,
  never from what the client sends.
- ``preferences`` (M18): a home city, a theatre, a seat position, a budget
  per ticket and a language, filled in when a request leaves them out.
"""

from __future__ import annotations

import re
from datetime import date
from typing import Any, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from app.plugins.bookmyshow.explore.options import ChoiceError, validate_choice
from app.plugins.bookmyshow.models.request_fields import ExploreInput
from app.plugins.bookmyshow.state.booking_state import ticket_price_limit
from app.plugins.interfaces.manifest import (
    ChoiceRejected,
    ConversationSpec,
    InputRejected,
    PreferenceSpec,
    Remembered,
    Understood,
)
from app.understanding import TaskDraft, Understander, rules


SeatPosition = Literal["front", "middle", "back", "corner", "recliner", "balcony", "premium", "executive", "platinum"]
Language = Literal[
    "English", "Hindi", "Tamil", "Telugu", "Kannada", "Malayalam", "Marathi", "Bengali", "Punjabi", "Gujarati", "Odia"
]


class Preferences(BaseModel):
    """What a user can ask BookMyShow requests to assume."""

    model_config = ConfigDict(extra="forbid")

    city: Optional[str] = Field(None, min_length=2, max_length=60, description="Home city.")
    preferred_theatre: Optional[str] = Field(
        None, min_length=2, max_length=80, description="Favourite theatre; its shows come first, others still shown."
    )
    seat_preference: Optional[SeatPosition] = Field(None, description="Where to sit.")
    max_price: Optional[float] = Field(None, gt=0, le=10000, description="Most to pay per ticket, in rupees.")
    language: Optional[Language] = Field(
        None, description="Preferred language; another is used when the movie is not shown in it."
    )

    @field_validator("city")
    @classmethod
    def _city(cls, value: Optional[str]) -> Optional[str]:
        if value is None or not value.strip():
            return None
        return rules.canonical_city(value) or value.strip().title()

    @field_validator("preferred_theatre")
    @classmethod
    def _theatre(cls, value: Optional[str]) -> Optional[str]:
        return value.strip() if value and value.strip() else None

    @field_validator("seat_preference", mode="before")
    @classmethod
    def _seat(cls, value: Any) -> Any:
        if isinstance(value, str):
            return value.strip().lower() or None
        return value

    @field_validator("language", mode="before")
    @classmethod
    def _language(cls, value: Any) -> Any:
        if isinstance(value, str):
            return (rules.canonical_language(value) or value.strip()) or None
        return value


def read_preferences(message: str, today: date) -> Remembered:  # noqa: ARG001 (the spec's signature)
    """A "remember ..." or "forget ..." message: what it changes."""
    if re.match(r"\s*(?:please\s+)?(?:forget|clear|reset|delete|remove|drop)\b", message, re.IGNORECASE):
        return Remembered(forget=tuple(rules.preferences_to_forget(message)))
    return Remembered(values=rules.parse_preferences(message))


def describe_preferences(values: dict[str, Any]) -> str:
    parts = []
    if values.get("city"):
        parts.append(f"city {values['city']}")
    if values.get("preferred_theatre"):
        parts.append(f"{values['preferred_theatre']} first")
    if values.get("seat_preference"):
        seat = values["seat_preference"]
        parts.append(f"{seat} seats" if seat in ("recliner", "balcony", "premium", "executive", "platinum")
                     else f"seats at the {seat}")
    if values.get("max_price"):
        parts.append(f"up to ₹{float(values['max_price']):g} a ticket")
    if values.get("language"):
        parts.append(f"{values['language']} when it's showing")
    return ", ".join(parts)


async def understand(
    message: str,
    draft: Optional[dict[str, Any]],
    expecting: Optional[str],
    today: date,
    profile: Optional[dict[str, Any]] = None,
) -> Understood:
    before = TaskDraft.model_validate(draft) if draft else None
    result = await Understander().understand(
        message,
        draft=before,
        expecting=expecting,
        today=today,
        profile=profile or None,
    )
    already = set(before.from_profile) if before else set()
    used = {slot: getattr(result.draft, slot) for slot in result.draft.from_profile if slot not in already}
    request = None
    if result.complete:
        try:
            request = ExploreInput(**result.draft.to_request_fields()).model_dump(mode="json", exclude_none=True)
        except ValidationError as exc:  # e.g. earliest after latest
            reasons = "; ".join(str(e["msg"]).removeprefix("Value error, ") for e in exc.errors())
            raise InputRejected(f"I can't use that: {reasons}.") from exc
    return Understood(
        complete=result.complete,
        draft=result.draft.model_dump(mode="json"),
        question=result.question.model_dump(mode="json") if result.question else None,
        input=request,
        source=result.source,
        profile_used=used,
    )


def options(result: Optional[dict[str, Any]]) -> list[dict[str, Any]]:
    """The options of a finished explore job (empty when it found none)."""
    return list(((result or {}).get("data") or {}).get("options") or [])


def build_commit_input(
    explore_input: dict[str, Any],
    explored: list[dict[str, Any]],
    option_id: str,
    seats: list[str],
    dry_run: bool,
) -> dict[str, Any]:
    """The commit job's input, or ChoiceRejected saying why it cannot start."""
    request = ExploreInput.model_validate(explore_input)
    try:
        option = validate_choice(
            explored, option_id, seats, request.ticket_count, ticket_price_limit(request.max_price)
        )
    except ChoiceError as exc:
        raise ChoiceRejected(str(exc)) from exc
    return {
        **request.model_dump(mode="json", exclude={"max_seat_maps"}),
        "dry_run": dry_run,
        "chosen_option": option,
        "chosen_seats": list(seats),
    }


CONVERSATION = ConversationSpec(
    understand=understand,
    options=options,
    commit_workflow="commit_workflow",
    build_commit_input=build_commit_input,
    preferences=PreferenceSpec(model=Preferences, read=read_preferences, describe=describe_preferences),
)
