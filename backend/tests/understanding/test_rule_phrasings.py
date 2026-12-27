"""M9: the rule parser on a table of phrasings (relative dates, counts in
words, typos, times, limits). It fills only what the message says."""

from __future__ import annotations

from datetime import date

import pytest

from app.understanding import parse_rules

TODAY = date(2026, 12, 23)  # a Wednesday
D = date.fromisoformat

# (message, expected slots). Slots not listed must be empty (None).
CASES: list[tuple[str, dict]] = [
    # --- complete requests -------------------------------------------------
    ("Book 2 tickets for Dune in Mumbai tomorrow",
     dict(movie="Dune", city="Mumbai", show_date=D("2026-12-24"), ticket_count=2)),
    ("Book 3 tickets for Starfall in Chennai tonight around 9 pm",
     dict(movie="Starfall", city="Chennai", show_date=TODAY, ticket_count=3,
          preferred_time="09:00 PM", time_hardness="soft")),
    ("I want to watch Pushpa 2 in Hyderabad on 25th Dec, 5 people",
     dict(movie="Pushpa 2", city="Hyderabad", show_date=D("2026-12-25"), ticket_count=5)),
    ("The Batman tomorrow in Delhi, 2 tickets",
     dict(movie="The Batman", city="Delhi", show_date=D("2026-12-24"), ticket_count=2)),
    ("Dune tickets for 4 in Pune this friday at 7:30 pm",
     dict(movie="Dune", city="Pune", show_date=D("2026-12-25"), ticket_count=4,
          preferred_time="07:30 PM", time_hardness="hard")),
    ('2 tickets for "Love in Paris" in Kochi on 2026-12-30',
     dict(movie="Love in Paris", city="Kochi", show_date=D("2026-12-30"), ticket_count=2)),
    # --- dates -------------------------------------------------------------
    ("Dune in Pune today, 1 ticket", dict(movie="Dune", city="Pune", show_date=TODAY, ticket_count=1)),
    ("Dune in Pune day after tomorrow, 2 tickets",
     dict(movie="Dune", city="Pune", show_date=D("2026-12-25"), ticket_count=2)),
    ("Dune in Pune on saturday, 2 tickets",
     dict(movie="Dune", city="Pune", show_date=D("2026-12-26"), ticket_count=2)),
    ("Dune in Pune this sunday, 2 tickets",
     dict(movie="Dune", city="Pune", show_date=D("2026-12-27"), ticket_count=2)),
    ("Dune in Pune on Jan 2, 2 tickets",
     dict(movie="Dune", city="Pune", show_date=D("2027-01-02"), ticket_count=2)),
    ("Dune in Pune on 31/12, 2 tickets",
     dict(movie="Dune", city="Pune", show_date=D("2026-12-31"), ticket_count=2)),
    ("Dune in Pune on the 28th, 2 tickets",
     dict(movie="Dune", city="Pune", show_date=D("2026-12-28"), ticket_count=2)),
    ("Dune in Pune in 3 days, 2 tickets",
     dict(movie="Dune", city="Pune", show_date=D("2026-12-26"), ticket_count=2)),
    ("Dune in Pune on the 5th, 2 tickets",  # the 5th has passed this month
     dict(movie="Dune", city="Pune", show_date=D("2027-01-05"), ticket_count=2)),
    # --- counts in words ---------------------------------------------------
    ("book two tickets for Dune in Pune tomorrow",
     dict(movie="Dune", city="Pune", show_date=D("2026-12-24"), ticket_count=2)),
    ("book four seats for Dune in Pune tomorrow",
     dict(movie="Dune", city="Pune", show_date=D("2026-12-24"), ticket_count=4)),
    ("a couple of tickets for Dune in Pune tomorrow",
     dict(movie="Dune", city="Pune", show_date=D("2026-12-24"), ticket_count=2)),
    ("me and my wife want to see Oppenheimer on saturday in Pune",
     dict(movie="Oppenheimer", city="Pune", show_date=D("2026-12-26"), ticket_count=2)),
    ("just me, Dune in Pune tomorrow",
     dict(movie="Dune", city="Pune", show_date=D("2026-12-24"), ticket_count=1)),
    ("tickets for Dune for 6 people in Pune tomorrow",
     dict(movie="Dune", city="Pune", show_date=D("2026-12-24"), ticket_count=6)),
    # --- typos and shorthand -----------------------------------------------
    ("book two tikets for Dune in mumbai tomorow",
     dict(movie="Dune", city="Mumbai", show_date=D("2026-12-24"), ticket_count=2)),
    ("2 tix for Dune in Banglore tmrw",
     dict(movie="Dune", city="Bengaluru", show_date=D("2026-12-24"), ticket_count=2)),
    ("3 tickets for Leo in Chenai on fri",
     dict(movie="Leo", city="Chennai", show_date=D("2026-12-25"), ticket_count=3)),
    ("2 tickets for Leo in Hydrabad on satuday",
     dict(movie="Leo", city="Hyderabad", show_date=D("2026-12-26"), ticket_count=2)),
    ("2 tickets for Leo in bombay tonite",
     dict(movie="Leo", city="Mumbai", show_date=TODAY, ticket_count=2, earliest_time="05:00 PM")),
    ("2 tickets for Leo in Gurgaon tommorow",
     dict(movie="Leo", city="Gurugram", show_date=D("2026-12-24"), ticket_count=2)),
    # --- times, windows, limits, theatre, seat ----------------------------
    ("2 tickets for Leo in Pune tomorrow evening",
     dict(movie="Leo", city="Pune", show_date=D("2026-12-24"), ticket_count=2,
          earliest_time="05:00 PM", latest_time="08:59 PM")),
    ("2 tickets for Leo in Pune tomorrow after 6pm",
     dict(movie="Leo", city="Pune", show_date=D("2026-12-24"), ticket_count=2, earliest_time="06:00 PM")),
    ("2 tickets for Leo in Pune tomorrow before 10 pm",
     dict(movie="Leo", city="Pune", show_date=D("2026-12-24"), ticket_count=2, latest_time="10:00 PM")),
    ("2 tickets for Leo in Pune tomorrow between 6 and 9 pm",
     dict(movie="Leo", city="Pune", show_date=D("2026-12-24"), ticket_count=2,
          earliest_time="06:00 PM", latest_time="09:00 PM")),
    ("2 tickets for Leo in Pune tomorrow at 21:30",
     dict(movie="Leo", city="Pune", show_date=D("2026-12-24"), ticket_count=2,
          preferred_time="09:30 PM", time_hardness="hard")),
    ("2 tickets for Leo in Pune tomorrow under ₹300",
     dict(movie="Leo", city="Pune", show_date=D("2026-12-24"), ticket_count=2, max_price=300.0)),
    ("2 tickets for Leo in Pune tomorrow at PVR Phoenix",
     dict(movie="Leo", city="Pune", show_date=D("2026-12-24"), ticket_count=2,
          preferred_theatre="PVR Phoenix", theatre_hardness="hard")),
    ("prefer INOX, 2 tickets for Leo in Pune tomorrow",
     dict(movie="Leo", city="Pune", show_date=D("2026-12-24"), ticket_count=2,
          preferred_theatre="INOX", theatre_hardness="soft")),
    ("2 recliner seats for Leo in Pune tomorrow",
     dict(movie="Leo", city="Pune", show_date=D("2026-12-24"), ticket_count=2, seat_preference="recliner")),
    ("2 tickets for Leo in Pune tomorrow, back row please",
     dict(movie="Leo", city="Pune", show_date=D("2026-12-24"), ticket_count=2, seat_preference="back")),
    ("Book a ticket for Oppenheimer on christmas eve in Pune",  # "eve" is not "evening"
     dict(movie="Oppenheimer", city="Pune", ticket_count=1)),
    # --- a city inside the title is not the city ---------------------------
    ("Book Chennai Express in Mumbai tomorrow, 2 tickets",
     dict(movie="Chennai Express", city="Mumbai", show_date=D("2026-12-24"), ticket_count=2)),
    # --- incomplete: nothing is filled by default ---------------------------
    ("Book 2 tickets", dict(ticket_count=2)),
    ("Book Dune", dict(movie="Dune")),
    ("Book tickets for Dune tomorrow", dict(movie="Dune", show_date=D("2026-12-24"))),
    ("Dune in Mumbai", dict(movie="Dune", city="Mumbai")),
    ("I want to go to the movies", dict()),
]


@pytest.mark.parametrize(("message", "expected"), CASES, ids=[c[0][:50] for c in CASES])
def test_phrasing(message, expected):
    draft = parse_rules(message, TODAY)
    assert draft.ambiguous == {}, draft.ambiguous
    assert draft.invalid == {}, draft.invalid
    assert draft.known() == expected


def test_the_table_is_big_enough():
    assert len(CASES) >= 40


# (message, slot, choice values)
AMBIGUOUS: list[tuple[str, str, list[str]]] = [
    ("Dune in Pune next friday, 2 tickets", "show_date", ["2026-12-25", "2027-01-01"]),
    ("Dune in Pune this weekend, 2 tickets", "show_date", ["2026-12-26", "2026-12-27"]),
    ("Dune in Pune on wednesday, 2 tickets", "show_date", ["2026-12-23", "2026-12-30"]),  # today or next week
    ("Dune in Pune on friday or saturday, 2 tickets", "show_date", ["2026-12-25", "2026-12-26"]),
    ("Dune in Pune tomorrow at 9, 2 tickets", "preferred_time", ["09:00 AM", "09:00 PM"]),
    ("Dune in Mumbai or Pune tomorrow, 2 tickets", "city", ["Mumbai", "Pune"]),
    ("Dune in Pune tomorrow, 2 or 3 tickets", "ticket_count", ["2", "3"]),
]


@pytest.mark.parametrize(("message", "slot", "values"), AMBIGUOUS, ids=[c[0][:50] for c in AMBIGUOUS])
def test_ambiguous_phrasing_offers_choices_and_picks_nothing(message, slot, values):
    draft = parse_rules(message, TODAY)
    assert [choice.value for choice in draft.ambiguous[slot]] == values
    assert getattr(draft, slot) is None


@pytest.mark.parametrize(
    ("message", "slot", "reason"),
    [
        ("Dune in Pune on 2026-11-02, 2 tickets", "show_date", "in the past"),
        ("Dune in Pune on 31/02, 2 tickets", "show_date", "not a real date"),
        ("14 tickets for Dune in Pune tomorrow", "ticket_count", "1 to 10"),
    ],
)
def test_unusable_values_are_flagged_not_fixed(message, slot, reason):
    draft = parse_rules(message, TODAY)
    assert getattr(draft, slot) is None
    assert reason in draft.invalid[slot]


@pytest.mark.parametrize(
    ("expecting", "answer", "slot", "value"),
    [
        ("movie", "Interstellar please", "movie", "Interstellar"),
        ("movie", "it's The Batman", "movie", "The Batman"),
        ("city", "Tirupati", "city", "Tirupati"),
        ("city", "in chennai", "city", "Chennai"),
        ("city", "Banglore", "city", "Bengaluru"),
        ("ticket_count", "3", "ticket_count", 3),
        ("ticket_count", "just two", "ticket_count", 2),
        ("show_date", "friday", "show_date", D("2026-12-25")),
    ],
)
def test_a_bare_answer_fills_the_slot_that_was_asked(expecting, answer, slot, value):
    assert getattr(parse_rules(answer, TODAY, expecting=expecting), slot) == value


def test_a_bare_number_is_not_a_ticket_count_unless_asked():
    assert parse_rules("3", TODAY).ticket_count is None
    assert parse_rules("3", TODAY, expecting="movie").movie is None


@pytest.mark.parametrize(
    ("message", "movie", "city"),
    [
        # "a movie" minus "movie" once left the title "a".
        ("I want to watch a movie tomorrow", None, None),
        ("watch a film in Pune", None, "Pune"),
        ("I want to watch a movie in Mumbai tomorrow", None, "Mumbai"),
        ("watch a movie called Dune in Pune", "Dune", "Pune"),
        ("I want to watch the movie Dune", "Dune", None),
    ],
)
def test_a_movie_is_no_title(message, movie, city):
    draft = parse_rules(message, TODAY)
    assert (draft.movie, draft.city) == (movie, city)
