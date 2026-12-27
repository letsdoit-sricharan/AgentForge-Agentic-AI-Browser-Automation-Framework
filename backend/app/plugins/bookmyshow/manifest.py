"""The BookMyShow plugin's manifest (M10)."""

from __future__ import annotations

from typing import Any

from app.plugins.bookmyshow.conversation import CONVERSATION
from app.plugins.bookmyshow.metadata import METADATA
from app.plugins.bookmyshow.models.request_fields import ExploreInput, booking_request_from_fields
from app.plugins.interfaces.manifest import PluginManifest, WorkflowManifest

_PAY_STEPS = ("contact_details", "verify_booking")


# Phase inputs a stored job may carry (explore: how many seat maps; commit:
# the chosen option and seats, copied from the explore result by the API).
_PHASE_KEYS = ("max_seat_maps", "chosen_option", "chosen_seats")


def build_input(job_input: dict[str, Any]) -> dict[str, Any]:
    """A stored booking/explore/commit job input -> the workflow's input_data."""
    fields = ExploreInput.model_validate({k: v for k, v in job_input.items() if k != "max_seat_maps"})
    phase = {key: job_input[key] for key in _PHASE_KEYS if key in job_input}
    return {**phase, "booking_request": booking_request_from_fields(fields)}


BOOKMYSHOW_MANIFEST = PluginManifest(
    name=METADATA.name,
    description=(
        "Finds movie shows on BookMyShow: showtimes, theatres, prices and free seats "
        "for a movie in a city on a date, and books chosen seats after approval."
    ),
    version=METADATA.version,
    input_model=ExploreInput,
    workflows=(
        WorkflowManifest(
            "explore_workflow",
            "Read-only: list the shows for the date and open a few seat maps. Reserves nothing.",
        ),
        WorkflowManifest(
            "commit_workflow",
            "From one explored option: select the chosen seats, then contact details and payment.",
            irreversible_steps=_PAY_STEPS,
        ),
        WorkflowManifest(
            "booking_workflow",
            "One-shot booking: search, pick a show and seats, then contact details and payment.",
            irreversible_steps=_PAY_STEPS,
        ),
    ),
    default_workflow="explore_workflow",
    build_input=build_input,
    keywords=(
        "movie", "movies", "film", "films", "cinema", "cinemas", "theatre", "theater", "multiplex",
        "showtime", "showtimes", "showing", "shows", "screening", "screenings", "playing",
        "now showing", "premiere", "theatres", "theaters", "seats available", "tickets available", "imax", "matinee", "tickets", "ticket", "seats",
        "bookmyshow", "pvr", "inox", "watch", "tix", "tkts", "booking", "bookings",
    ),
    examples=(
        "Book 2 tickets for Dune in Mumbai tomorrow",
        "What time is Starfall showing in Chennai tonight?",
        "I want to watch Oppenheimer this weekend in Pune",
    ),
    conversation=CONVERSATION,
)
