"""M7: selection as constraint solving.

Table-driven cases for every decision the policy makes. On a valid page each
case must end in exactly one of three outcomes: selected, ask (ambiguous) or
unavailable (explained). Nothing is ever substituted for what the user asked.
"""

from __future__ import annotations

from datetime import date

import pytest

from app.plugin_framework.steps.step_result import StepStatus
from app.plugin_framework.workflow.workflow_context import WorkflowContext
from app.plugins.bookmyshow.models.booking_request import BookingRequest
from app.plugins.bookmyshow.selection.policy import (
    Outcome,
    SelectionDecision,
    SelectionStatus,
    apply_answer,
    match_movie_title,
    question,
    resolve_answer,
    select_seats,
    select_showtime,
    select_theatre,
    with_theatre,
)
from app.plugins.bookmyshow.state.booking_state import (
    BookingObservation,
    BrowserStage,
    Candidate,
    Hardness,
    booking_state_from_dict,
    booking_state_from_request,
    constraints_from_request,
)
from app.plugins.bookmyshow.steps.decision_result import result_for

DAY = date(2030, 1, 15)


def constraints(**fields):
    request = {"city": "Chennai", "movie": "Starfall", "show_date": DAY, "ticket_count": 2, **fields}
    return constraints_from_request(BookingRequest(**request))


def show(theatre, time, available=True, price=None) -> Candidate:
    return Candidate(
        candidate_id=f"snap:showtime:{theatre}-{time}",
        snapshot_id="snap",
        kind="showtime",
        label=time,
        dom_index=f"show-{theatre}-{time}",
        available=available,
        price=price,
        theatre_label=theatre,
        show_time=time,
    )


def seat(label, available=True, category="EXECUTIVE", price=180.0) -> Candidate:
    return Candidate(
        candidate_id=f"snap:seat:{label}",
        snapshot_id="snap",
        kind="seat",
        label=label,
        dom_index=f"seat-{label}",
        available=available,
        price=price,
        seat_row=label[0],
        seat_number=label[1:],
        category=category,
    )


def page(stage, shows=(), seats=()) -> BookingObservation:
    return BookingObservation(
        snapshot_id="snap",
        stage=stage,
        url="http://fixture/x",
        title="",
        observed_city=None,
        observed_movie=None,
        showtime_candidates=list(shows),
        seat_candidates=list(seats),
        sufficient=True,
    )


def listing(*shows) -> BookingObservation:
    return page(BrowserStage.SHOWTIME_SELECTION, shows=shows)


def seat_map(*seats) -> BookingObservation:
    return page(BrowserStage.SEAT_SELECTION, seats=seats)


def row(letter, count, free, category="EXECUTIVE", price=180.0) -> list[Candidate]:
    return [seat(f"{letter}{n}", n in free, category, price) for n in range(1, count + 1)]


THREE_THEATRES = listing(
    show("Galaxy Cinemas: Marina Mall", "10:15 AM"),
    show("Galaxy Cinemas: Marina Mall", "07:30 PM", available=False),
    show("Starlight Multiplex: Velachery", "11:00 AM"),
    show("Starlight Multiplex: Velachery", "07:30 PM"),
    show("Regal Screens: Anna Nagar", "06:45 PM"),
    show("Regal Screens: Anna Nagar", "09:50 PM"),
)


def labels(decision: SelectionDecision) -> list[str]:
    return [f"{c.theatre_label} {c.show_time}" if c.kind == "showtime" else c.label for c in decision.candidates]


# ---------------------------------------------------------------------------
# Hardness: a named theatre, time or seat is binding unless softened
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("field", "value", "hardness"),
    [
        ("preferred_theatre", "Starlight", Hardness.HARD),
        ("preferred_time", "07:30 PM", Hardness.HARD),
        ("seat_preference", "recliner", Hardness.HARD),
        ("preferred_theatre", "prefer Starlight", Hardness.SOFT),
        ("preferred_time", "around 7 PM", Hardness.SOFT),
    ],
)
def test_named_preferences_are_binding_unless_softened(field, value, hardness):
    c = constraints(**{field: value})
    pref = {"preferred_theatre": c.theatre, "preferred_time": c.show_time, "seat_preference": c.seat}[field]
    assert pref.hardness is hardness


def test_limits_survive_a_checkpoint():
    state = booking_state_from_request(
        BookingRequest(city="Chennai", movie="Starfall", show_date=DAY, earliest_time="6 PM", latest_time="22:00", max_price=300)
    )
    restored = booking_state_from_dict(state.to_dict()).constraints
    assert (restored.earliest_time, restored.latest_time, restored.max_price) == ("6 PM", "22:00", 300.0)


def test_a_checkpoint_saved_before_m7_still_loads():
    saved = booking_state_from_request(BookingRequest(city="Chennai", movie="Starfall", show_date=DAY)).to_dict()
    for key in ("earliest_time", "latest_time", "max_price"):
        del saved["constraints"][key]
    assert booking_state_from_dict(saved).constraints.max_price is None


# ---------------------------------------------------------------------------
# Showtimes
# ---------------------------------------------------------------------------
SHOWTIME_CASES = [
    # (id, observation, request fields, status, expected candidates, words in the reason)
    (
        "theatre_and_time_name_one_show",
        THREE_THEATRES, {"preferred_theatre": "Starlight", "preferred_time": "07:30 PM"},
        SelectionStatus.SELECTED, ["Starlight Multiplex: Velachery 07:30 PM"], ["only matching show"],
    ),
    (
        "sold_out_preferred_show_is_not_replaced",
        THREE_THEATRES, {"preferred_theatre": "Galaxy", "preferred_time": "07:30 PM"},
        SelectionStatus.UNAVAILABLE, ["Galaxy Cinemas: Marina Mall 07:30 PM"], ["sold out", "no other show"],
    ),
    (
        "preferred_theatre_missing",
        THREE_THEATRES, {"preferred_theatre": "PVR"},
        SelectionStatus.UNAVAILABLE, None, ["'pvr'", "no other show"],
    ),
    (
        "preferred_time_not_listed",
        THREE_THEATRES, {"preferred_theatre": "Regal", "preferred_time": "07:30 PM"},
        SelectionStatus.UNAVAILABLE, None, ["07:30 pm", "regal screens"],
    ),
    (
        "no_preference_several_shows_ask",
        THREE_THEATRES, {},
        SelectionStatus.AMBIGUOUS, [
            "Galaxy Cinemas: Marina Mall 10:15 AM",
            "Starlight Multiplex: Velachery 11:00 AM",
            "Starlight Multiplex: Velachery 07:30 PM",
            "Regal Screens: Anna Nagar 06:45 PM",
            "Regal Screens: Anna Nagar 09:50 PM",
        ], ["5 shows"],
    ),
    (
        "same_time_at_two_theatres_ask",
        listing(show("Starlight", "07:30 PM"), show("Galaxy", "07:30 PM")), {"preferred_time": "07:30 PM"},
        SelectionStatus.AMBIGUOUS, ["Starlight 07:30 PM", "Galaxy 07:30 PM"], ["2 shows"],
    ),
    (
        "theatre_name_matching_two_theatres_ask",
        listing(show("PVR Phoenix", "07:30 PM"), show("PVR Marina", "07:30 PM")), {"preferred_theatre": "PVR"},
        SelectionStatus.AMBIGUOUS, ["PVR Phoenix 07:30 PM", "PVR Marina 07:30 PM"], [],
    ),
    (
        "exact_theatre_name_beats_a_longer_one",
        listing(show("PVR Phoenix Marketcity", "07:30 PM"), show("PVR Phoenix", "07:30 PM")),
        {"preferred_theatre": "PVR Phoenix", "preferred_time": "07:30 PM"},
        SelectionStatus.SELECTED, ["PVR Phoenix 07:30 PM"], [],
    ),
    (
        "time_window_leaves_one",
        THREE_THEATRES, {"earliest_time": "9 PM"},
        SelectionStatus.SELECTED, ["Regal Screens: Anna Nagar 09:50 PM"], [],
    ),
    (
        "time_window_bounds_are_inclusive",
        THREE_THEATRES, {"earliest_time": "6:45 PM", "latest_time": "7:30 PM"},
        SelectionStatus.AMBIGUOUS, ["Starlight Multiplex: Velachery 07:30 PM", "Regal Screens: Anna Nagar 06:45 PM"], [],
    ),
    (
        "time_window_excludes_everything",
        THREE_THEATRES, {"earliest_time": "11 PM"},
        SelectionStatus.UNAVAILABLE, None, ["from 11 pm"],
    ),
    (
        "preferred_time_outside_the_window",
        THREE_THEATRES, {"preferred_time": "10:15 AM", "earliest_time": "6 PM", "latest_time": "11 PM"},
        SelectionStatus.UNAVAILABLE, None, ["between 6 pm and 11 pm"],
    ),
    (
        "only_matching_show_in_window_is_sold_out",
        THREE_THEATRES, {"preferred_theatre": "Galaxy", "earliest_time": "6 PM"},
        SelectionStatus.UNAVAILABLE, None, ["sold out"],
    ),
    (
        "price_limit_removes_shown_prices_above_it",
        listing(show("Starlight", "07:30 PM", price=450.0), show("Galaxy", "07:30 PM", price=180.0)),
        {"max_price": 200},
        SelectionStatus.SELECTED, ["Galaxy 07:30 PM"], [],
    ),
    (
        "price_limit_keeps_shows_without_a_price",
        listing(show("Starlight", "07:30 PM", price=None)), {"max_price": 200},
        SelectionStatus.SELECTED, ["Starlight 07:30 PM"], [],
    ),
    (
        "price_limit_excludes_every_priced_show",
        listing(show("Starlight", "07:30 PM", price=450.0)), {"max_price": 200},
        SelectionStatus.UNAVAILABLE, None, ["₹200"],
    ),
    (
        "everything_sold_out",
        listing(show("Starlight", "07:30 PM", available=False), show("Galaxy", "09:00 PM", available=False)), {},
        SelectionStatus.UNAVAILABLE, None, ["sold out"],
    ),
    (
        "nothing_listed",
        listing(), {},
        SelectionStatus.NO_CANDIDATES, None, ["no showtimes"],
    ),
    (
        "soft_preference_met_narrows",
        THREE_THEATRES, {"preferred_theatre": "prefer Regal", "preferred_time": "09:50 PM"},
        SelectionStatus.SELECTED, ["Regal Screens: Anna Nagar 09:50 PM"], [],
    ),
    (
        "soft_preference_unmet_asks_even_with_one_alternative",
        listing(show("Galaxy", "07:30 PM")), {"preferred_theatre": "prefer PVR"},
        SelectionStatus.AMBIGUOUS, ["Galaxy 07:30 PM"], ["preferred at 'pvr' is not available"],
    ),
    (
        "unreadable_time_is_outside_any_window",
        listing(show("Starlight", "Late night")), {"latest_time": "11 PM"},
        SelectionStatus.UNAVAILABLE, None, ["until 11 pm"],
    ),
]


@pytest.mark.parametrize(
    ("obs", "fields", "status", "expected", "words"),
    [case[1:] for case in SHOWTIME_CASES],
    ids=[case[0] for case in SHOWTIME_CASES],
)
def test_showtime_selection(obs, fields, status, expected, words):
    decision = select_showtime(obs, constraints(**fields))
    assert decision.status is status, decision.reason
    assert decision.outcome in {Outcome.SELECTED, Outcome.ASK, Outcome.UNAVAILABLE}
    if expected is not None:
        assert labels(decision) == expected
    for word in words:
        assert word in decision.reason.lower()
    if status is not SelectionStatus.SELECTED:
        assert decision.candidate is None  # nothing to click


def test_soft_fallback_is_marked():
    decision = select_showtime(listing(show("Galaxy", "07:30 PM")), constraints(preferred_theatre="prefer PVR"))
    assert decision.soft_fallback_used is True


def test_a_chosen_theatre_narrows_the_showtimes():
    c = with_theatre(constraints(), "Starlight Multiplex: Velachery")
    decision = select_showtime(THREE_THEATRES, c)
    assert labels(decision) == ["Starlight Multiplex: Velachery 11:00 AM", "Starlight Multiplex: Velachery 07:30 PM"]


# ---------------------------------------------------------------------------
# Theatres: judged from the shows they list
# ---------------------------------------------------------------------------
THEATRE_CASES = [
    ("named_theatre", {"preferred_theatre": "Starlight"}, SelectionStatus.SELECTED, ["Starlight Multiplex: Velachery"]),
    ("missing_theatre", {"preferred_theatre": "PVR"}, SelectionStatus.UNAVAILABLE, []),
    ("no_preference_ask", {}, SelectionStatus.AMBIGUOUS, [
        "Galaxy Cinemas: Marina Mall", "Starlight Multiplex: Velachery", "Regal Screens: Anna Nagar",
    ]),
    ("a_time_only_one_theatre_has", {"preferred_time": "06:45 PM"}, SelectionStatus.SELECTED, ["Regal Screens: Anna Nagar"]),
    ("a_time_two_theatres_list_one_sold_out", {"preferred_time": "07:30 PM"}, SelectionStatus.SELECTED,
     ["Starlight Multiplex: Velachery"]),
    ("theatre_whose_matching_show_is_sold_out", {"preferred_theatre": "Galaxy", "preferred_time": "07:30 PM"},
     SelectionStatus.UNAVAILABLE, []),
    ("window_narrows_theatres", {"earliest_time": "6 PM"}, SelectionStatus.AMBIGUOUS,
     ["Starlight Multiplex: Velachery", "Regal Screens: Anna Nagar"]),
]


@pytest.mark.parametrize(
    ("fields", "status", "expected"),
    [case[1:] for case in THEATRE_CASES],
    ids=[case[0] for case in THEATRE_CASES],
)
def test_theatre_selection(fields, status, expected):
    decision = select_theatre(THREE_THEATRES, constraints(**fields))
    assert decision.status is status, decision.reason
    assert labels(decision) == expected


def test_theatre_names_alone_when_shows_name_no_theatre():
    obs = listing(show(None, "07:30 PM"))
    obs.theatre_candidates = [
        Candidate(candidate_id="snap:theatre:a", snapshot_id="snap", kind="theatre", label="INOX Marina", dom_index="t0"),
        Candidate(candidate_id="snap:theatre:b", snapshot_id="snap", kind="theatre", label="Cinepolis BSR", dom_index="t1"),
    ]
    assert select_theatre(obs, constraints(preferred_theatre="PVR")).status is SelectionStatus.UNAVAILABLE
    assert select_theatre(obs, constraints(preferred_theatre="INOX")).status is SelectionStatus.SELECTED
    soft = select_theatre(obs, constraints(preferred_theatre="prefer PVR"))
    assert soft.status is SelectionStatus.AMBIGUOUS and soft.soft_fallback_used


# ---------------------------------------------------------------------------
# Seats: N side by side, never split, never above the price limit
# ---------------------------------------------------------------------------
HALL = [
    *row("A", 12, free={1, 2, 6, 7, 11, 12}),                          # EXECUTIVE 180
    *row("E", 14, free={7, 8, 9}, category="PREMIUM", price=250.0),
    *row("L", 8, free={5, 6}, category="RECLINER", price=450.0),
]

SEAT_CASES = [
    # (id, seats, request fields, status, chosen labels, words in the reason)
    ("no_preference_cheapest_then_middle_of_row", HALL, {}, SelectionStatus.SELECTED, ["A6", "A7"], ["cheapest"]),
    ("preference_filters_the_category", HALL, {"seat_preference": "recliner"}, SelectionStatus.SELECTED, ["L5", "L6"], ["recliner"]),
    ("preference_then_middle", HALL, {"seat_preference": "premium"}, SelectionStatus.SELECTED, ["E7", "E8"], []),
    ("missing_preference_is_not_replaced", HALL, {"seat_preference": "balcony"}, SelectionStatus.UNAVAILABLE, [], ["balcony"]),
    ("three_tickets_skip_rows_without_three_together", HALL, {"ticket_count": 3}, SelectionStatus.SELECTED,
     ["E7", "E8", "E9"], []),
    ("one_ticket_cheapest_most_central", HALL, {"ticket_count": 1}, SelectionStatus.SELECTED, ["A6"], []),
    ("price_limit_rules_out_dearer_seats", HALL, {"seat_preference": "premium", "max_price": 200},
     SelectionStatus.UNAVAILABLE, [], ["₹200", "₹250"]),
    ("price_limit_with_room", HALL, {"max_price": 250, "ticket_count": 3}, SelectionStatus.SELECTED, ["E7", "E8", "E9"], []),
    ("not_enough_adjacent_seats", [*row("A", 10, free={1, 3, 5, 7})], {}, SelectionStatus.UNAVAILABLE, [],
     ["side by side", "not split"]),
    ("row_end_and_next_row_start_are_not_adjacent", [*row("A", 4, free={4}), *row("B", 4, free={1})], {},
     SelectionStatus.UNAVAILABLE, [], ["side by side"]),
    ("fewer_free_than_tickets", [*row("A", 4, free={2})], {}, SelectionStatus.INSUFFICIENT_SEATS, [], ["only 1"]),
    ("sold_out_map", [*row("A", 4, free=set())], {}, SelectionStatus.INSUFFICIENT_SEATS, [], ["only 0"]),
    ("equally_central_pairs_take_the_lower_numbers", [*row("A", 8, free={3, 4, 5, 6})], {}, SelectionStatus.SELECTED,
     ["A4", "A5"], []),
    ("ties_between_rows_take_the_first_row", [*row("C", 4, free={2, 3}), *row("B", 4, free={2, 3})], {},
     SelectionStatus.SELECTED, ["C2", "C3"], []),
    ("unknown_price_cannot_pass_a_limit", [seat("A1", price=None), seat("A2", price=None)], {"max_price": 500},
     SelectionStatus.UNAVAILABLE, [], ["₹500"]),
]


@pytest.mark.parametrize(
    ("seats", "fields", "status", "chosen", "words"),
    [case[1:] for case in SEAT_CASES],
    ids=[case[0] for case in SEAT_CASES],
)
def test_seat_selection(seats, fields, status, chosen, words):
    decision = select_seats(seat_map(*seats), constraints(**fields))
    assert decision.status is status, decision.reason
    assert decision.outcome in {Outcome.SELECTED, Outcome.UNAVAILABLE}  # seats are picked or explained
    if status is SelectionStatus.SELECTED:
        assert [c.label for c in decision.candidates] == chosen
        assert all(c.available is True for c in decision.candidates)
    for word in words:
        assert word in decision.reason.lower()


# ---------------------------------------------------------------------------
# Movies: the search suggestions
# ---------------------------------------------------------------------------
MOVIE_CASES = [
    ("one_exact_title", ["Starfall: Part Two\nUA13+", "The Lost Orbit"], "Starfall: Part Two", SelectionStatus.SELECTED, 0),
    ("exact_beats_a_longer_title", ["Starfall: Part Two", "Starfall"], "starfall", SelectionStatus.SELECTED, 1),
    ("one_title_containing_the_name", ["The Lost Orbit", "Starfall: Part Two"], "Starfall", SelectionStatus.SELECTED, 1),
    ("two_matching_movies_ask", ["Starfall: Part Two", "Starfall Rising"], "Starfall", SelectionStatus.AMBIGUOUS, None),
    ("same_title_twice_ask", ["Monsoon Express\nTamil", "Monsoon Express\nHindi"], "Monsoon Express",
     SelectionStatus.AMBIGUOUS, None),
    ("no_title_matches", ["The Lost Orbit", "Monsoon Express"], "Starfall", SelectionStatus.UNAVAILABLE, None),
    ("no_suggestions", [], "Starfall", SelectionStatus.NO_CANDIDATES, None),
]


@pytest.mark.parametrize(
    ("results", "wanted", "status", "index"),
    [case[1:] for case in MOVIE_CASES],
    ids=[case[0] for case in MOVIE_CASES],
)
def test_movie_title_match(results, wanted, status, index):
    match = match_movie_title(results, wanted)
    assert match.status is status, match.reason
    assert match.outcome in {Outcome.SELECTED, Outcome.ASK, Outcome.UNAVAILABLE}
    assert match.index == index


def test_two_matching_movies_offer_both_with_their_details():
    match = match_movie_title(["Monsoon Express\nTamil", "Monsoon Express\nHindi", "The Lost Orbit"], "Monsoon")
    assert match.options == ["Monsoon Express - Tamil", "Monsoon Express - Hindi"]
    assert match.indices == [0, 1]
    assert resolve_answer("hindi", match.options) == 1


# ---------------------------------------------------------------------------
# Asking and answering
# ---------------------------------------------------------------------------
ASK = select_showtime(THREE_THEATRES, constraints(preferred_theatre="Starlight"))


@pytest.mark.parametrize(
    ("answer", "chosen"),
    [
        ("2", "Starlight Multiplex: Velachery 07:30 PM"),
        ("Starlight Multiplex: Velachery, 11:00 AM", "Starlight Multiplex: Velachery 11:00 AM"),
        ("7:30 pm", "Starlight Multiplex: Velachery 07:30 PM"),
        ("0730PM", "Starlight Multiplex: Velachery 07:30 PM"),
    ],
)
def test_an_answer_settles_the_question(answer, chosen):
    assert ASK.status is SelectionStatus.AMBIGUOUS
    decision = apply_answer(ASK, answer)
    assert decision.status is SelectionStatus.SELECTED
    assert labels(decision) == [chosen]


@pytest.mark.parametrize("answer", ["3", "0", "Starlight", "PVR", "  "])
def test_an_answer_that_names_no_single_choice_asks_again(answer):
    decision = apply_answer(ASK, answer)
    assert decision.status is SelectionStatus.AMBIGUOUS
    assert decision.candidates == ASK.candidates


def test_an_answer_cannot_override_unavailable():
    refused = select_showtime(THREE_THEATRES, constraints(preferred_theatre="PVR"))
    assert apply_answer(refused, "1") is refused


def test_question_numbers_the_choices():
    text = question(ASK)
    assert "1. Starlight Multiplex: Velachery, 11:00 AM" in text
    assert "2. Starlight Multiplex: Velachery, 07:30 PM" in text


# ---------------------------------------------------------------------------
# What a step returns for each outcome
# ---------------------------------------------------------------------------
def _context() -> WorkflowContext:
    return WorkflowContext(plugin_context=None, page=None, session=object())


def test_ask_becomes_needs_input_with_choices():
    state = booking_state_from_request(BookingRequest(city="Chennai", movie="Starfall", show_date=DAY))
    result = result_for(ASK, state, _context())
    assert result.status is StepStatus.NEEDS_INPUT
    assert result.question.startswith("2 shows match the request")
    assert result.data["choices"] == ["Starlight Multiplex: Velachery, 11:00 AM", "Starlight Multiplex: Velachery, 07:30 PM"]
    assert state.failure is None


def test_unavailable_becomes_a_failure_that_is_not_retried():
    state = booking_state_from_request(BookingRequest(city="Chennai", movie="Starfall", show_date=DAY))
    refused = select_showtime(THREE_THEATRES, constraints(preferred_theatre="Galaxy", preferred_time="07:30 PM"))
    result = result_for(refused, state, _context())
    assert result.status is StepStatus.FAILED
    assert result.data["unavailable"] is True
    assert "sold out" in result.message
    assert state.failure == refused.reason


def test_a_page_problem_is_an_ordinary_failure():
    state = booking_state_from_request(BookingRequest(city="Chennai", movie="Starfall", show_date=DAY))
    blocked = select_showtime(page(BrowserStage.UNKNOWN), constraints())
    assert blocked.outcome is Outcome.NOT_EVALUATED
    result = result_for(blocked, state, _context())
    assert result.status is StepStatus.FAILED
    assert "unavailable" not in result.data
