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
    _theatre_matches,
    _time_matches,
    parse_time_minutes,
)
from app.plugins.bookmyshow.state.booking_state import (
    BookingConstraints,
    BookingObservation,
    Candidate,
    Hardness,
)

OPTIONS_KEY = "explore_options"


class ChoiceError(ValueError):
    """The chosen option or seats cannot start a commit."""


def option_id(date: str | None, theatre: str, time: str) -> str:
    """Stable id for one show: the same show gets the same id on every explore."""
    key = f"{date or ''}|{_norm(theatre)}|{parse_time_minutes(time)}"
    return hashlib.sha1(key.encode("utf-8")).hexdigest()[:12]


def _preference(pref) -> str | None:
    return pref.value if pref.hardness != Hardness.UNSPECIFIED and pref.value else None


def _matches_request(candidate: Candidate, constraints: BookingConstraints) -> bool:
    theatre = _preference(constraints.theatre)
    time = _preference(constraints.show_time)
    if theatre and not _theatre_matches(theatre, candidate):
        return False
    if time and not _time_matches(time, candidate):
        return False
    return True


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


def inspection_order(options: list[dict[str, Any]], limit: int) -> list[dict[str, Any]]:
    """Which seat maps to open: bookable shows, those matching the request first."""
    bookable = [o for o in options if o["available"] is not False]
    bookable.sort(key=lambda o: (not o["matches_request"], parse_time_minutes(o["time"]) or 0))
    return bookable[: max(0, limit)]


def _seat_sort_key(seat: Candidate) -> tuple[int, str]:
    number = seat.seat_number or ""
    return (int(number), number) if number.isdigit() else (10**6, number)


def adjacent_runs(seats: list[Candidate], minimum: int) -> list[list[str]]:
    """Runs of free seats with consecutive numbers in one row, at least ``minimum`` long.

    Consecutive numbers are taken as side by side; an aisle the page does
    not mark (same numbering across a gap) is not detected.
    """
    by_row: dict[str, list[Candidate]] = {}
    for seat in seats:
        if seat.seat_row and seat.seat_number and seat.seat_number.isdigit():
            by_row.setdefault(seat.seat_row, []).append(seat)
    runs: list[list[str]] = []
    for row in sorted(by_row):
        row_seats = sorted(by_row[row], key=_seat_sort_key)
        run: list[Candidate] = []
        for seat in row_seats:
            if run and int(seat.seat_number) != int(run[-1].seat_number) + 1:
                if len(run) >= minimum:
                    runs.append([s.label for s in run])
                run = []
            run.append(seat)
        if len(run) >= minimum:
            runs.append([s.label for s in run])
    return runs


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
) -> dict[str, Any]:
    """Return the chosen option, or raise ChoiceError saying why it cannot be committed.

    The seats must be exactly ``ticket_count`` distinct seats that were free
    when the seat map was explored. They are checked again on the live page
    before anything is clicked.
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
    return option
