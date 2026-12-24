"""
Explore results: the options a user chooses from before anything is reserved.

Pure functions over observations (no browser). The explore workflow builds a
list of show options from the showtimes page and, for a few shows, a summary
of the seat map; the commit workflow starts only from one of those options
and the seats the user picked from it (see ``validate_choice``).

Every value here comes from an observation. Nothing is guessed: a price or an
availability the page did not show stays None.
"""

from __future__ import annotations

import hashlib
from typing import Any

from app.plugins.bookmyshow.selection.policy import (
    _norm,
    adjacent_runs,
    parse_time_minutes,
    show_satisfies,
)
from app.plugins.bookmyshow.state.booking_state import (
    BookingConstraints,
    BookingObservation,
    Candidate,
)

OPTIONS_KEY = "explore_options"


class ChoiceError(ValueError):
    """The chosen option or seats cannot start a commit."""


def option_id(date: str | None, theatre: str, time: str) -> str:
    """Stable id for one show: the same show gets the same id on every explore."""
    key = f"{date or ''}|{_norm(theatre)}|{parse_time_minutes(time)}"
    return hashlib.sha1(key.encode("utf-8")).hexdigest()[:12]


def _matches_request(candidate: Candidate, constraints: BookingConstraints) -> bool:
    """Bookable, and the firm theatre, time, window and (when shown) price hold.

    A sold-out show never matches, even when it is the one asked for.
    """
    return candidate.available is not False and show_satisfies(candidate, constraints)


def show_options(
    observation: BookingObservation,
    constraints: BookingConstraints,
    date: str | None,
) -> list[dict[str, Any]]:
    """One option per observed show that has both a theatre and a time.

    A showtime the page did not tie to a theatre is left out: it could not be
    told apart from another theatre's show at the same time.
    """
    options: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in observation.showtime_candidates:
        if not item.theatre_label or not item.show_time:
            continue
        oid = option_id(date, item.theatre_label, item.show_time)
        if oid in seen:
            continue
        seen.add(oid)
        options.append(
            {
                "option_id": oid,
                "date": date,
                "theatre": item.theatre_label,
                "time": item.show_time,
                "available": item.available,
                "price": item.price,
                "matches_request": _matches_request(item, constraints),
                "seat_map": None,
                "seat_map_error": None,
            }
        )
    return options


def find_showtime(observation: BookingObservation, option: dict[str, Any]) -> Candidate | None:
    """The showtime candidate for ``option`` in a fresh observation, if exactly one."""
    found = [
        item
        for item in observation.showtime_candidates
        if item.theatre_label
        and item.show_time
        and option_id(option.get("date"), item.theatre_label, item.show_time) == option["option_id"]
    ]
    return found[0] if len(found) == 1 else None


# Ranking alternatives: another theatre counts as this many minutes away.
OTHER_THEATRE_MINUTES = 120


def inspection_order(
    options: list[dict[str, Any]], limit: int, constraints: BookingConstraints | None = None
) -> list[dict[str, Any]]:
    """Which seat maps to open: bookable shows, those matching the request
    first, then the closest to what was asked (its time, its theatre).

    With no time or theatre asked for, earlier shows come first.
    """
    wanted_time = parse_time_minutes(constraints.show_time.value) if constraints and constraints.show_time.value else None
    wanted_theatre = _norm(constraints.theatre.value) if constraints and constraints.theatre.value else ""

    def distance(option: dict[str, Any]) -> float:
        minutes = parse_time_minutes(option["time"])
        if wanted_time is None:
            away = float(minutes or 0)
        else:
            away = float(abs(minutes - wanted_time)) if minutes is not None else 24 * 60.0
        if wanted_theatre:
            theatre = _norm(option["theatre"])
            if wanted_theatre not in theatre and theatre not in wanted_theatre:
                away += OTHER_THEATRE_MINUTES
        return away

    bookable = [o for o in options if o["available"] is not False]
    bookable.sort(key=lambda o: (not o["matches_request"], distance(o)))
    return bookable[: max(0, limit)]


def summarize_seat_map(
    observation: BookingObservation,
    ticket_count: int,
    seat_layout_url: str | None,
) -> dict[str, Any]:
    """What the user needs to pick seats: categories, prices, free and adjacent seats."""
    categories: dict[str, dict[str, Any]] = {}
    free_labels: list[str] = []
    for seat in observation.seat_candidates:
        name = seat.category or "UNSPECIFIED"
        entry = categories.setdefault(
            name, {"name": name, "price": None, "total": 0, "free": 0, "_free_seats": []}
        )
        entry["total"] += 1
        if seat.price is not None:
            entry["price"] = seat.price if entry["price"] is None else min(entry["price"], seat.price)
        if seat.available is True:
            entry["free"] += 1
            entry["_free_seats"].append(seat)
            free_labels.append(seat.label)
    summary_categories = []
    for entry in categories.values():
        free_seats = entry.pop("_free_seats")
        entry["free_seats"] = [seat.label for seat in free_seats]
        entry["adjacent_runs"] = adjacent_runs(free_seats, ticket_count)
        summary_categories.append(entry)
    return {
        "seat_layout_url": seat_layout_url,
        "observed_theatre": observation.observed_theatre,
        "observed_time": observation.observed_show_time,
        "observed_date": observation.observed_date,
        "ticket_count": ticket_count,
        "categories": summary_categories,
        "free_seats": free_labels,
        "unidentified_seats": observation.anonymous_seat_count,
    }


def validate_choice(
    options: list[dict[str, Any]],
    chosen_option_id: str | None,
    seats: list[str] | None,
    ticket_count: int,
    max_price: float | None = None,
) -> dict[str, Any]:
    """Return the chosen option, or raise ChoiceError saying why it cannot be committed.

    The seats must be exactly ``ticket_count`` distinct seats that were free
    when the seat map was explored and, with ``max_price``, none may cost
    more than that. They are checked again on the live page before anything
    is clicked.
    """
    if not chosen_option_id:
        raise ChoiceError("No option was chosen. Explore first, then choose one of its options.")
    option = next((o for o in options if o.get("option_id") == chosen_option_id), None)
    if option is None:
        raise ChoiceError(f"Option '{chosen_option_id}' is not one of the explored options.")
    if option.get("available") is False:
        raise ChoiceError(f"The {option['time']} show at {option['theatre']} was sold out.")
    seat_map = option.get("seat_map")
    if not seat_map or not seat_map.get("seat_layout_url"):
        raise ChoiceError(
            "This option's seat map was not explored, so no seats can be chosen from it. "
            "Explore again with this show among the inspected ones."
        )
    seats = list(seats or [])
    if len(seats) != ticket_count:
        raise ChoiceError(f"Choose exactly {ticket_count} seat(s); {len(seats)} given.")
    if len(set(seats)) != len(seats):
        raise ChoiceError("The same seat was chosen twice.")
    if seat_map.get("ticket_count") not in (None, ticket_count):
        raise ChoiceError(
            f"The seat map was explored for {seat_map['ticket_count']} ticket(s), not {ticket_count}."
        )
    free = set(seat_map.get("free_seats") or [])
    taken = [s for s in seats if s not in free]
    if taken:
        raise ChoiceError(f"Not free when explored: {', '.join(taken)}.")
    if max_price is not None:
        prices = explored_seat_prices(seat_map)
        dear = [s for s in seats if prices.get(s) is not None and prices[s] > max_price]
        if dear:
            listed = ", ".join(f"{s} (₹{prices[s]:g})" for s in dear)
            raise ChoiceError(f"Seat(s) {listed} cost more than the limit of ₹{max_price:g} a ticket.")
    return option


def explored_seat_prices(seat_map: dict[str, Any]) -> dict[str, float | None]:
    """Seat label -> its category's price, from an explored seat map."""
    prices: dict[str, float | None] = {}
    for category in seat_map.get("categories") or []:
        for label in category.get("free_seats") or []:
            prices[label] = category.get("price")
    return prices
