"""M9: a preference the user softened ("prefer PVR", "around 9 pm") reaches
the workflow's constraints as soft; otherwise a named time or theatre is binding."""

from __future__ import annotations

from app.plugins.bookmyshow.models.request_fields import ExploreInput, booking_request_from_fields
from app.plugins.bookmyshow.state.booking_state import Hardness, constraints_from_request

FIELDS = {"city": "Chennai", "movie": "Starfall", "show_date": "2026-12-23", "ticket_count": 2,
          "preferred_time": "09:00 PM", "preferred_theatre": "PVR"}


def test_soft_preferences_reach_the_workflow_constraints():
    soft = constraints_from_request(
        booking_request_from_fields(ExploreInput(**FIELDS, time_hardness="soft", theatre_hardness="soft"))
    )
    assert (soft.show_time.hardness, soft.theatre.hardness) == (Hardness.SOFT, Hardness.SOFT)
    hard = constraints_from_request(booking_request_from_fields(ExploreInput(**FIELDS)))
    assert (hard.show_time.hardness, hard.theatre.hardness) == (Hardness.HARD, Hardness.HARD)
