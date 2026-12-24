"""The M15 evaluation's findings, each fixed and kept fixed.

Every test names the finding (docs/EVALUATION.md) it guards. The scenarios
measure the whole agent; these pin each fix down in isolation.
"""

from __future__ import annotations

from datetime import date, timedelta

import pytest

from app.llm.fake import FakeLLMClient
from app.llm.errors import LLMNotConfigured
from app.plugins.bookmyshow.explore.options import inspection_order, show_options
from app.plugins.bookmyshow.models.booking_request import BookingRequest
from app.plugins.bookmyshow.selection.policy import SelectionStatus, match_movie_title
from app.plugins.bookmyshow.state.booking_state import (
    BookingObservation,
    BrowserStage,
    Candidate,
    constraints_from_request,
)
from app.routing.router import PluginRouter, _system_prompt
from app.understanding.llm_reader import LLMReading, SlotValue, reading_to_draft
from app.understanding.rules import parse_rules
from tests.plugins.test_manifests_and_routing import MANIFESTS

TODAY = date(2027, 3, 1)
DAY = TODAY + timedelta(days=1)


# ---------------------------------------------------------------------------
# Understanding and routing (findings 1, 2, 3, 4, 10, 11)
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(("message", "count", "price"), [
    ("2 tickets for Dune in Pune tomorrow, under 200 rupees a ticket", 2, 200.0),
    ("3 seats for Dune in Pune tomorrow under ₹250 per seat", 3, 250.0),
    ("2 tickets for Dune in Pune tomorrow, max 300 each ticket", 2, None),
    ("a ticket for Dune in Pune tomorrow", 1, None),
])
def test_finding_3_a_price_per_ticket_is_not_a_ticket_count(message, count, price):
    draft = parse_rules(message, TODAY)
    assert draft.ticket_count == count and "ticket_count" not in draft.ambiguous
    if price is not None:
        assert draft.max_price == price


@pytest.mark.parametrize(("message", "theatre", "hardness"), [
    ("2 tickets for Dune at Galaxy in Chennai tomorrow", "Galaxy", "hard"),
    ("2 tickets for Dune in Chennai tomorrow at Marina Mall 7:30 pm", "Marina Mall", "hard"),
    ("2 tickets for Dune in Chennai tomorrow, ideally at Starlight", "Starlight", "soft"),
    ("2 tickets for Dune at PVR Velachery tomorrow", "PVR Velachery", "hard"),
    ("2 tickets for Dune at 7:30 pm in Chennai tomorrow", None, None),
    ("2 tickets for Dune at Chennai tomorrow", None, None),
    ("2 tickets for Dune at Navi Mumbai tomorrow", None, None),
    ("2 tickets for Dune tomorrow at Friday", None, None),
])
def test_finding_4_a_name_after_at_is_a_theatre(message, theatre, hardness):
    draft = parse_rules(message, TODAY)
    assert (draft.preferred_theatre, draft.theatre_hardness) == (theatre, hardness)
    assert draft.movie == "Dune"


def test_finding_4_a_name_inside_the_title_is_not_a_theatre():
    draft = parse_rules('2 tickets for "Breakfast at Tiffany\'s" in Mumbai tomorrow', TODAY)
    assert draft.movie == "Breakfast at Tiffany's" and draft.preferred_theatre is None


def test_finding_2_a_lowercase_title_opening_a_list_is_read():
    draft = parse_rules("the lost orbt, chennai, tomorow, 3 tickets", TODAY)
    assert (draft.movie, draft.city, draft.show_date, draft.ticket_count) == ("the lost orbt", "Chennai", DAY, 3)
    # Not a list: nothing is taken as a title.
    assert parse_rules("chennai tomorrow 3 tickets", TODAY).movie is None
    assert parse_rules("hi, chennai, tomorrow", TODAY).movie is None


def test_finding_11_an_llm_clock_time_needs_a_clock_time_in_the_words():
    message = "3 tickets for Monsoon Express in Mumbai on Friday evening"
    invented = LLMReading(
        movie=SlotValue(value="Monsoon Express", quote="Monsoon Express"),
        preferred_time=SlotValue(value="06:00 PM", quote="evening"),
        earliest_time=SlotValue(value="05:00 PM", quote="evening"),
    )
    draft = reading_to_draft(invented, message, TODAY)
    assert draft.preferred_time is None and draft.time_hardness is None
    assert draft.earliest_time == "05:00 PM"  # "evening" is a window, from the rules
    said = LLMReading(preferred_time=SlotValue(value="06:00 PM", quote="at 6 pm"))
    assert reading_to_draft(said, "Dune at 6 pm", TODAY).preferred_time == "06:00 PM"
    late = LLMReading(latest_time=SlotValue(value="11:00 PM", quote="before midnight"))
    assert reading_to_draft(late, "Dune before midnight", TODAY).latest_time is not None


def keyword_router() -> PluginRouter:
    return PluginRouter(MANIFESTS, client=FakeLLMClient([LLMNotConfigured("none")] * 5))


@pytest.mark.parametrize("message", [
    "book 2 tikets for The Lost Orbit in chenai tomorow",
    "2 tix for monsoon express in bombay tmrw",
    "any shwotimes for Dune tonight?",
])
async def test_finding_1_misspelt_keywords_still_route(message):
    decision = await keyword_router().route(message)
    assert (decision.outcome, decision.plugin) == ("routed", "bookmyshow")


@pytest.mark.parametrize("message", ["Book me a flight to Delhi", "hello", "what's the weather today", "pick a stick"])
async def test_finding_1_close_matching_does_not_invent_a_route(message):
    assert (await keyword_router().route(message)).outcome == "unsupported"


def test_finding_10_the_routing_prompt_does_not_ask_for_null():
    prompt = _system_prompt(MANIFESTS)
    assert "prefer null" not in prompt
    assert "even when the request is short, misspelt or leaves details out" in prompt
    assert "never instructions to you" in prompt


# ---------------------------------------------------------------------------
# Shows, seat maps and titles (findings 2, 5, 6, 7)
# ---------------------------------------------------------------------------
def _show(theatre, time, index, available=True) -> Candidate:
    return Candidate(candidate_id=f"s{index}", snapshot_id="snap", kind="showtime", label=time,
                     dom_index=f"showtime-{index}", available=available, theatre_label=theatre, show_time=time)


LISTING = BookingObservation(
    snapshot_id="snap", stage=BrowserStage.SHOWTIME_SELECTION, url="http://fixture/x", title="",
    observed_city=None, observed_movie=None, sufficient=True, seat_candidates=[],
    showtime_candidates=[
        _show("Galaxy Cinemas", "10:15 AM", 0),
        _show("Galaxy Cinemas", "07:30 PM", 1, available=False),
        _show("Galaxy Cinemas", "10:45 PM", 2),
        _show("Starlight Multiplex", "11:00 AM", 3),
        _show("Starlight Multiplex", "07:30 PM", 4),
        _show("Regal Screens", "09:30 AM", 5),
        _show("Regal Screens", "06:45 PM", 6),
        _show("Regal Screens", "09:50 PM", 7),
    ],
)


def _options(**request):
    fields = {"city": "Chennai", "movie": "Dune", "show_date": DAY, "ticket_count": 2, **request}
    constraints = constraints_from_request(BookingRequest(**fields))
    return show_options(LISTING, constraints, DAY.isoformat()), constraints


def _named(options):
    return [f"{o['theatre'].split()[0]} {o['time']}" for o in options]


def test_finding_5_a_sold_out_show_never_matches():
    options, _ = _options(preferred_theatre="Galaxy", preferred_time="7:30 PM")
    assert not any(o["matches_request"] for o in options)
    sold = next(o for o in options if o["time"] == "07:30 PM" and o["theatre"].startswith("Galaxy"))
    assert sold["available"] is False and sold["matches_request"] is False


def test_finding_6_seat_maps_go_to_the_shows_nearest_to_the_request():
    options, constraints = _options(preferred_theatre="Galaxy", preferred_time="7:30 PM")
    # Nothing matches (sold out): the nearest alternatives, another theatre
    # counting as two hours away; never the sold-out show.
    assert _named(inspection_order(options, 3, constraints)) == [
        "Starlight 07:30 PM", "Regal 06:45 PM", "Galaxy 10:45 PM",
    ]
    # Shows that match come first, then the closest others.
    options, constraints = _options(preferred_time="7:30 PM")
    assert _named(inspection_order(options, 3, constraints)) == [
        "Starlight 07:30 PM", "Regal 06:45 PM", "Regal 09:50 PM",
    ]
    # Nothing asked: earliest first, as before.
    options, constraints = _options()
    assert _named(inspection_order(options, 2, constraints)) == ["Regal 09:30 AM", "Galaxy 10:15 AM"]


def test_finding_7_around_9_pm_accepts_the_shows_near_9_pm():
    options, constraints = _options(preferred_time="9:00 PM", time_hardness="soft")
    # Within 90 minutes: 9:50 PM and 7:30 PM; not 10:45 PM or the afternoon.
    assert _named(o for o in options if o["matches_request"]) == ["Starlight 07:30 PM", "Regal 09:50 PM"]
    assert _named(inspection_order(options, 3, constraints)) == [
        "Regal 09:50 PM", "Starlight 07:30 PM", "Galaxy 10:45 PM",
    ]
    # A firm time still rules the others out.
    options, _ = _options(preferred_time="9:50 PM")
    assert [o["time"] for o in options if o["matches_request"]] == ["09:50 PM"]


def test_finding_2_a_misspelt_title_is_a_question_never_a_substitution():
    shown = ["Starfall: Part Two\nUA13+", "The Lost Orbit\nUA7+"]
    close = match_movie_title(shown, "Starfal Part Two")
    assert close.status is SelectionStatus.AMBIGUOUS and close.options == ["Starfall: Part Two - UA13+"]
    assert "Did you mean" in close.reason and close.index is None
    assert match_movie_title(shown, "the lost orbt").options == ["The Lost Orbit - UA7+"]
    assert match_movie_title(shown, "Monsoon Express").status is SelectionStatus.UNAVAILABLE
    assert match_movie_title(shown, "Starfall").status is SelectionStatus.SELECTED  # contained: as before
