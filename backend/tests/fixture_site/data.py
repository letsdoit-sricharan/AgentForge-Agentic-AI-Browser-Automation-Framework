"""Made-up catalogue served by the offline fixture site.

Every name here is fictional. The schedule is relative to the site's
``today`` so tests never go stale, and every value is deterministic so a
test can predict exactly what the workflow will see.
"""

from __future__ import annotations

import zlib
from dataclasses import dataclass
from datetime import date, timedelta

DAYS_SHOWN = 7

CITIES: dict[str, str] = {
    "chennai": "Chennai",
    "mumbai": "Mumbai",
    "hyderabad": "Hyderabad",
    "bengaluru": "Bengaluru",
}


@dataclass(frozen=True)
class Movie:
    code: str
    slug: str
    title: str
    rating: str
    genres: str
    runtime: str


MOVIES: tuple[Movie, ...] = (
    Movie("ET00001", "starfall-part-two", "Starfall: Part Two", "UA13+", "Action, Sci-Fi", "2h 46m"),
    Movie("ET00002", "the-lost-orbit", "The Lost Orbit", "UA7+", "Drama, Sci-Fi", "2h 12m"),
    Movie("ET00003", "monsoon-express", "Monsoon Express", "U", "Comedy, Family", "2h 05m"),
)


@dataclass(frozen=True)
class Theatre:
    code: str
    name: str
    times: tuple[str, ...]
    sold_out: tuple[str, ...] = ()


THEATRES: tuple[Theatre, ...] = (
    Theatre("GLXY", "Galaxy Cinemas: Marina Mall", ("10:15 AM", "01:40 PM", "07:30 PM", "10:45 PM"), ("07:30 PM",)),
    Theatre("STAR", "Starlight Multiplex: Velachery", ("11:00 AM", "03:30 PM", "07:30 PM", "11:15 PM")),
    Theatre("RGAL", "Regal Screens: Anna Nagar", ("09:30 AM", "06:45 PM", "09:50 PM")),
)

# Seat map: (row, category, price, seats in the row). Recliners are at the back.
SEAT_ROWS: tuple[tuple[str, str, int, int], ...] = (
    ("A", "EXECUTIVE", 180, 12),
    ("B", "EXECUTIVE", 180, 12),
    ("C", "EXECUTIVE", 180, 12),
    ("D", "EXECUTIVE", 180, 12),
    ("E", "PREMIUM", 250, 14),
    ("F", "PREMIUM", 250, 14),
    ("G", "PREMIUM", 250, 14),
    ("L", "RECLINER", 450, 8),
)
# In every show only these recliners are free ("last two recliners left").
FREE_RECLINERS = frozenset({"L5", "L6"})


def movie_by_code(code: str) -> Movie | None:
    return next((m for m in MOVIES if m.code == code), None)


def theatre_by_code(code: str) -> Theatre | None:
    return next((t for t in THEATRES if t.code == code), None)


def ymd(day: date) -> str:
    return day.strftime("%Y%m%d")


def parse_ymd(value: str) -> date | None:
    try:
        return date(int(value[:4]), int(value[4:6]), int(value[6:8]))
    except (ValueError, IndexError):
        return None


def show_days(today: date) -> list[date]:
    return [today + timedelta(days=i) for i in range(DAYS_SHOWN)]


def times_for(theatre: Theatre, today: date, day: date) -> list[str]:
    """Today the morning show has already started, so it is not listed.

    That makes today's listing shorter than the other days', which the
    workflow relies on to see the list refresh after a date click.
    """
    times = list(theatre.times)
    if day == today:
        times = times[1:]
    return times


def session_id(theatre: Theatre, day: date, time: str) -> str:
    hhmm = time.replace(":", "").replace(" ", "")
    return f"{theatre.code}-{ymd(day)}-{hhmm}"


def schedule(today: date, day: date) -> list[dict]:
    """Listing for one day: one entry per theatre, with its showtimes."""
    return [
        {
            "code": theatre.code,
            "name": theatre.name,
            "shows": [
                {
                    "time": time,
                    "session": session_id(theatre, day, time),
                    "available": time not in theatre.sold_out,
                }
                for time in times_for(theatre, today, day)
            ],
        }
        for theatre in THEATRES
    ]


def parse_session(value: str) -> tuple[Theatre, date, str] | None:
    """Inverse of session_id: ('STAR-20261223-0730PM') -> theatre, day, '07:30 PM'."""
    parts = value.split("-")
    if len(parts) != 3:
        return None
    theatre = theatre_by_code(parts[0])
    day = parse_ymd(parts[1])
    hhmm = parts[2]
    if theatre is None or day is None or len(hhmm) != 6:
        return None
    time = f"{hhmm[:2]}:{hhmm[2:4]} {hhmm[4:]}"
    if time not in theatre.times:
        return None
    return theatre, day, time


def seat_map(session: str) -> list[dict]:
    """Every seat of one show. Sold seats are spread deterministically."""
    seats = []
    for row, category, price, count in SEAT_ROWS:
        for number in range(1, count + 1):
            label = f"{row}{number}"
            if category == "RECLINER":
                sold = label not in FREE_RECLINERS
            else:
                sold = zlib.crc32(f"{session}:{label}".encode()) % 100 < 40
            seats.append(
                {
                    "id": label,
                    "row": row,
                    "number": str(number),
                    "category": category,
                    "price": price,
                    "sold": sold,
                }
            )
    return seats
