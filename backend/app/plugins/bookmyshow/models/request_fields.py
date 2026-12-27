"""
What a BookMyShow task needs (the API's request fields) and how it becomes
the plugin's ``BookingRequest``. Owned by the plugin so the core can validate
and start a task from the manifest alone.
"""

from __future__ import annotations

from datetime import date
from typing import Literal, Optional

from pydantic import BaseModel, Field, field_validator, model_validator

from app.plugins.bookmyshow.models.booking_request import BookingRequest
from app.plugins.bookmyshow.selection.policy import parse_time_minutes
from app.plugins.bookmyshow.steps.collect_options import MAX_SEAT_MAPS


class RequestFields(BaseModel):
    """What to book: the fields shared by explore and the one-shot booking."""

    city: str = Field(..., description="City in which to search for the movie.")
    movie: str = Field(..., description="Movie title to book.")
    show_date: date = Field(..., description="Date of the desired show (YYYY-MM-DD).")
    preferred_time: Optional[str] = Field(
        None, description="Preferred show time, e.g. '07:30 PM'."
    )
    preferred_theatre: Optional[str] = Field(
        None, description="Preferred theatre name."
    )
    seat_preference: Optional[str] = Field(
        None, description="Seating preference, e.g. 'front', 'back', 'any'."
    )
    ticket_count: int = Field(1, ge=1, le=10, description="Number of tickets to book.")
    earliest_time: Optional[str] = Field(
        None, description="No show starting before this time, e.g. '6 PM'."
    )
    latest_time: Optional[str] = Field(
        None, description="No show starting after this time, e.g. '21:30'."
    )
    max_price: Optional[float] = Field(
        None, gt=0, description="Highest price per ticket (seats above it are never chosen)."
    )
    time_hardness: Optional[Literal["hard", "soft"]] = Field(
        None, description="'soft' when the time is only a preference ('around 9 pm'); default hard."
    )
    theatre_hardness: Optional[Literal["hard", "soft"]] = Field(
        None, description="'soft' when the theatre is only a preference ('prefer PVR'); default hard."
    )
    language: Optional[str] = Field(
        None, max_length=30, description="Language to watch it in, e.g. 'Hindi' (M18)."
    )
    language_hardness: Optional[Literal["hard", "soft"]] = Field(
        None,
        description="'soft' when the language is only a preference: another is used when it is not offered. "
        "Default hard: explore stops and says which languages are offered.",
    )

    @field_validator("earliest_time", "latest_time")
    @classmethod
    def _clock_time(cls, value: Optional[str]) -> Optional[str]:
        if value is not None and value.strip() and parse_time_minutes(value) is None:
            raise ValueError(f"'{value}' is not a clock time like '6 PM' or '18:30'")
        return value.strip() if value and value.strip() else None

    @model_validator(mode="after")
    def _window_order(self) -> "RequestFields":
        lo = parse_time_minutes(self.earliest_time)
        hi = parse_time_minutes(self.latest_time)
        if lo is not None and hi is not None and lo > hi:
            raise ValueError("earliest_time is after latest_time")
        return self


class ExploreInput(RequestFields):
    """Input for a read-only explore job. Preferences only order the options."""

    max_seat_maps: int = Field(
        3,
        ge=0,
        le=MAX_SEAT_MAPS,
        description="How many seat maps to open (shows matching the preferences first).",
    )


def booking_request_from_fields(booking_input: RequestFields) -> BookingRequest:
    """The plugin's request from the API fields."""
    return BookingRequest(
        city=booking_input.city,
        movie=booking_input.movie,
        show_date=booking_input.show_date,
        preferred_time=booking_input.preferred_time,
        preferred_theatre=booking_input.preferred_theatre,
        seat_preference=booking_input.seat_preference,
        ticket_count=booking_input.ticket_count,
        earliest_time=booking_input.earliest_time,
        latest_time=booking_input.latest_time,
        max_price=booking_input.max_price,
        time_hardness=booking_input.time_hardness,
        theatre_hardness=booking_input.theatre_hardness,
        language=booking_input.language,
        language_hardness=booking_input.language_hardness,
    )
