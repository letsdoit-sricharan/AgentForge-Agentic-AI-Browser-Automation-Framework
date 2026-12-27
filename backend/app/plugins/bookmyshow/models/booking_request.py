"""
Purpose:
    Defines the booking request model for the BookMyShow plugin.

Responsibilities:
    - Represent a user's ticket booking request.
    - Provide immutable booking information.
    - Act as the input to the booking workflow.

Does NOT:
    - Validate booking data.
    - Execute browser actions.
    - Contain website-specific logic.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date


@dataclass(frozen=True, )
class BookingRequest:
    """
    Represents a movie ticket booking request.
    """

    city: str

    movie: str

    show_date: date

    preferred_time: str | None = None

    preferred_theatre: str | None = None

    seat_preference: str | None = None

    ticket_count: int = 1
    
    email: str | None = None

    phone: str | None = None

    theatre_hardness: str | None = None

    time_hardness: str | None = None

    seat_hardness: str | None = None

    decision_policy_mode: str | None = None

    # Hard limits: no show before / after these clock times, no seat above
    # this price per ticket.
    earliest_time: str | None = None

    latest_time: str | None = None

    max_price: float | None = None

    # The language to choose in the "language and format" popup (M18);
    # "soft": take another one when it is not offered.
    language: str | None = None

    language_hardness: str | None = None
