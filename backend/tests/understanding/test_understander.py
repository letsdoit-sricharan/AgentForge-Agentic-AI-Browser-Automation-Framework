"""M9: slot filling with clarification. Incomplete or ambiguous requests get
one question, never a guess; answers are merged back in; the LLM path is
grounded in the user's words and falls back to the rules on any failure."""

from __future__ import annotations

from datetime import date

import pytest

from app.llm import (
    BudgetedClient,
    FakeLLMClient,
    LLMBadOutput,
    LLMBudget,
    LLMNotConfigured,
    LLMRateLimited,
    LLMUnavailable,
)
from app.understanding import (
    Choice,
    LLMReading,
    TaskDraft,
    Understander,
    next_question,
    pick_choice,
    reading_to_draft,
)
from app.understanding.llm_reader import AmbiguousSlot, SlotValue

TODAY = date(2026, 12, 23)  # a Wednesday


def rules_only() -> Understander:
    return Understander(client=FakeLLMClient([LLMNotConfigured("no keys")] * 10))


async def say(understander, message, previous=None):
    return await understander.understand(
        message,
        draft=previous.draft if previous else None,
        expecting=previous.question.slot if previous and previous.question else None,
        today=TODAY,
    )


# ---------------------------------------------------------------------------
# Questions
# ---------------------------------------------------------------------------
def test_missing_city_asks_for_city():
    draft = TaskDraft(movie="Dune", show_date=TODAY, ticket_count=2)
    question = next_question(draft)
    assert question.slot == "city"
    assert question.text == "Which city should I look for Dune in?"


def test_questions_follow_the_required_order_one_at_a_time():
    asked = []
    draft = TaskDraft()
    for slot, value in (("movie", "Dune"), ("city", "Pune"), ("show_date", TODAY), ("ticket_count", 2)):
        question = next_question(draft)
        asked.append(question.slot)
        draft = draft.merge(TaskDraft(**{slot: value}))
    assert asked == ["movie", "city", "show_date", "ticket_count"]
    assert next_question(draft) is None
    assert draft.is_complete()


def test_an_ambiguous_slot_is_asked_with_its_choices():
    choices = [Choice(label="Fri 25 Dec", value="2026-12-25"), Choice(label="Fri 1 Jan 2027", value="2027-01-01")]
    draft = TaskDraft(movie="Dune", city="Pune", ticket_count=2, ambiguous={"show_date": choices})
    question = next_question(draft)
    assert question.slot == "show_date"
    assert question.text == "Which day do you mean: Fri 25 Dec or Fri 1 Jan 2027?"
    assert question.choices == choices


def test_an_invalid_value_is_explained_in_the_question():
    draft = TaskDraft(movie="Dune", city="Pune", show_date=TODAY, invalid={"ticket_count": "I can book 1 to 10 tickets at a time, not 14"})
    assert next_question(draft).text.startswith("I can book 1 to 10 tickets at a time, not 14. How many")


def test_an_incomplete_draft_cannot_become_a_request():
    with pytest.raises(ValueError, match="incomplete"):
        TaskDraft(movie="Dune").to_request_fields()


@pytest.mark.parametrize(
    ("answer", "value", "only_a_pick"),
    [
        ("2", "2027-01-01", True),
        ("the first one", "2026-12-25", True),
        ("second", "2027-01-01", True),
        ("Fri 1 Jan 2027", "2027-01-01", True),
        ("ok, Fri 1 Jan 2027 then", "2027-01-01", False),
        ("3", None, False),
        ("whatever", None, False),
    ],
)
def test_pick_choice(answer, value, only_a_pick):
    choices = [Choice(label="Fri 25 Dec", value="2026-12-25"), Choice(label="Fri 1 Jan 2027", value="2027-01-01")]
    assert pick_choice(answer, choices) == (value, only_a_pick)


def test_merge_lets_a_correction_win_and_clears_the_old_ambiguity():
    draft = TaskDraft(
        movie="Dune", ticket_count=2,
        ambiguous={"show_date": [Choice(label="a", value="2026-12-25"), Choice(label="b", value="2027-01-01")]},
    )
    merged = draft.merge(TaskDraft(ticket_count=4, show_date=date(2026, 12, 26)))
    assert (merged.ticket_count, merged.show_date, merged.ambiguous) == (4, date(2026, 12, 26), {})
    assert merged.movie == "Dune"


# ---------------------------------------------------------------------------
# Conversations (rule parser)
# ---------------------------------------------------------------------------
async def test_a_complete_request_needs_no_question():
    result = await say(rules_only(), "Book 2 tickets for Dune in Mumbai tomorrow")
    assert result.status == "complete"
    assert result.source == "rules"
    assert result.draft.to_request_fields() == {
        "movie": "Dune", "city": "Mumbai", "show_date": date(2026, 12, 24), "ticket_count": 2,
    }


async def test_missing_slots_are_asked_then_merged():
    u = rules_only()
    first = await say(u, "I want to watch Dune tomorrow")
    assert (first.status, first.question.slot) == ("needs_input", "city")
    second = await say(u, "Chennai", first)
    assert second.question.slot == "ticket_count"
    assert second.draft.city == "Chennai"
    third = await say(u, "3", second)
    assert third.status == "complete"
    assert third.draft.known() == {
        "movie": "Dune", "city": "Chennai", "show_date": date(2026, 12, 24), "ticket_count": 3,
    }


async def test_nothing_known_asks_for_the_movie():
    result = await say(rules_only(), "I want to go to the movies")
    assert result.question.slot == "movie"
    assert result.draft.known() == {}


async def test_picking_a_numbered_choice_is_not_read_as_a_ticket_count():
    u = rules_only()
    first = await say(u, "Dune in Pune next friday")
    assert first.question.slot == "show_date"
    second = await say(u, "2", first)
    assert second.draft.show_date == date(2027, 1, 1)
    assert second.draft.ticket_count is None
    assert second.question.slot == "ticket_count"


async def test_a_choice_can_be_answered_in_words():
    u = rules_only()
    first = await say(u, "2 tickets for Dune in Pune next friday")
    second = await say(u, "the one on 1 jan please", first)
    assert second.status == "complete"
    assert second.draft.show_date == date(2027, 1, 1)


async def test_an_answer_can_carry_more_than_was_asked():
    u = rules_only()
    first = await say(u, "Dune tomorrow")
    second = await say(u, "Pune, 2 tickets after 6 pm", first)
    assert second.status == "complete"
    assert (second.draft.city, second.draft.ticket_count, second.draft.earliest_time) == ("Pune", 2, "06:00 PM")


async def test_the_user_can_change_their_mind():
    u = rules_only()
    first = await say(u, "2 tickets for Dune in Pune tomorrow at 9")
    assert first.question.slot == "preferred_time"
    second = await say(u, "9 pm. actually make it 4 tickets", first)
    assert second.status == "complete"
    assert (second.draft.preferred_time, second.draft.ticket_count) == ("09:00 PM", 4)


async def test_an_invalid_count_is_asked_again():
    u = rules_only()
    first = await say(u, "14 tickets for Dune in Pune tomorrow")
    assert first.question.slot == "ticket_count"
    assert "not 14" in first.question.text
    second = await say(u, "10", first)
    assert second.status == "complete" and second.draft.ticket_count == 10


# ---------------------------------------------------------------------------
# LLM path
# ---------------------------------------------------------------------------
def reading(**slots) -> LLMReading:
    data = {}
    for name, value in slots.items():
        if isinstance(value, tuple):
            data[name] = SlotValue(value=value[0], quote=value[1])
        else:
            data[name] = value
    return LLMReading(**data)


async def test_the_llm_answer_is_used_and_the_prompt_carries_context():
    fake = FakeLLMClient([
        reading(movie=("Interstellar", "intersteller"), city=("Bengaluru", "banglore"),
                show_date=("2026-12-24", "tomorrow"), ticket_count=("2", "two")),
    ])
    result = await Understander(client=fake).understand(
        "two tickets for intersteller in banglore tomorrow", today=TODAY
    )
    assert result.source == "llm"
    assert result.status == "complete"
    assert result.draft.movie == "Interstellar"  # the LLM fixed the typo
    assert result.draft.city == "Bengaluru"
    system = fake.calls[0].system
    assert "2026-12-23 (Wednesday)" in system
    assert "Never assume a default" in system
    assert fake.calls[0].schema is LLMReading


def test_values_the_user_never_said_are_dropped():
    draft = reading_to_draft(
        reading(movie=("Dune", "Dune"), city=("Mumbai", None), show_date=("2026-12-23", None),
                ticket_count=("1", "one ticket")),
        "Book Dune",
        TODAY,
    )
    assert draft.known() == {"movie": "Dune"}


def test_the_date_is_computed_from_the_quote_not_taken_from_the_llm():
    # The LLM got the arithmetic wrong; the user's words decide.
    draft = reading_to_draft(reading(show_date=("2026-12-26", "this friday")), "Dune this friday", TODAY)
    assert draft.show_date == date(2026, 12, 25)


def test_an_llm_date_is_kept_when_the_rules_cannot_read_the_words():
    draft = reading_to_draft(reading(show_date=("2026-12-24", "christmas eve")), "Dune on christmas eve", TODAY)
    assert draft.show_date == date(2026, 12, 24)


def test_a_time_without_am_or_pm_is_asked_even_if_the_llm_chose():
    draft = reading_to_draft(reading(preferred_time=("09:00 PM", "at 9")), "Dune in Pune at 9", TODAY)
    assert draft.preferred_time is None
    assert [c.value for c in draft.ambiguous["preferred_time"]] == ["09:00 AM", "09:00 PM"]


def test_llm_ambiguity_becomes_a_choice():
    draft = reading_to_draft(
        reading(ambiguous=[AmbiguousSlot(slot="city", quote="Hyderabad or Secunderabad",
                                         options=["Hyderabad", "Secunderabad"])]),
        "Dune in Hyderabad or Secunderabad", TODAY,
    )
    assert [c.value for c in draft.ambiguous["city"]] == ["Hyderabad", "Secunderabad"]


async def test_rules_fill_what_the_llm_missed():
    fake = FakeLLMClient([reading(movie=("Dune", "Dune"))])
    result = await Understander(client=fake).understand("2 tickets for Dune in Pune tomorrow", today=TODAY)
    assert result.source == "llm"
    assert result.status == "complete"
    assert (result.draft.city, result.draft.ticket_count) == ("Pune", 2)


@pytest.mark.parametrize(
    "failure", [LLMRateLimited("limit"), LLMUnavailable("down"), LLMBadOutput("junk"), LLMNotConfigured("none")]
)
async def test_any_llm_failure_falls_back_to_the_rules(failure):
    result = await Understander(client=FakeLLMClient([failure])).understand(
        "Book 2 tickets for Dune in Mumbai tomorrow", today=TODAY
    )
    assert result.source == "rules"
    assert result.status == "complete"


async def test_a_spent_budget_falls_back_without_calling_the_llm():
    fake = FakeLLMClient([])
    client = BudgetedClient(fake, LLMBudget(max_calls=1, max_tokens=0))
    client.budget.used.calls = 1
    result = await Understander(client=client).understand("Dune in Pune", today=TODAY)
    assert result.source == "rules"
    assert fake.calls == []
    assert result.question.slot == "show_date"


async def test_with_no_keys_no_llm_call_is_attempted():
    result = await Understander().understand("Dune in Pune", today=TODAY)
    assert result.source == "rules"


async def test_the_llm_sees_the_pending_question():
    fake = FakeLLMClient([reading(ticket_count=("3", "3"))])
    previous = TaskDraft(movie="Dune", city="Pune", show_date=TODAY)
    result = await Understander(client=fake).understand("3", draft=previous, expecting="ticket_count", today=TODAY)
    assert result.status == "complete"
    assert "asked the user for: ticket_count" in fake.calls[0].system
    assert '"movie": "Dune"' in fake.calls[0].system


async def test_a_numbered_pick_is_not_also_a_ticket_count_on_the_llm_path():
    # The LLM reads "2" as a count, but the question was which date.
    choices = [Choice(label="Fri 25 Dec", value="2026-12-25"), Choice(label="Fri 1 Jan 2027", value="2027-01-01")]
    previous = TaskDraft(movie="Dune", city="Pune", ambiguous={"show_date": choices})
    fake = FakeLLMClient([reading(ticket_count=("2", "2"))])
    result = await Understander(client=fake).understand("2", draft=previous, expecting="show_date", today=TODAY)
    assert result.draft.show_date == date(2027, 1, 1)
    assert result.draft.ticket_count is None
    assert result.question.slot == "ticket_count"


# ---------------------------------------------------------------------------
# Found by the live check (Gemini 2.5 Flash, 2026-12-23)
# ---------------------------------------------------------------------------
def test_an_llm_list_of_times_for_a_time_of_day_word_is_ignored():
    # Gemini offered 5, 6 or 7 PM for "evening": guesses, not a reading.
    draft = reading_to_draft(
        reading(ambiguous=[AmbiguousSlot(slot="preferred_time", quote="evening",
                                         options=["05:00 PM", "06:00 PM", "07:00 PM"])]),
        "two tickets for Dune in Pune tomorrow evening", TODAY,
    )
    assert "preferred_time" not in draft.ambiguous


async def test_an_evening_request_is_complete_without_a_time_question():
    fake = FakeLLMClient([
        reading(movie=("Interstellar", "intersteller"), city=("Bengaluru", "banglore"),
                show_date=("2026-12-24", "tomorow"), ticket_count=("2", "two"),
                ambiguous=[AmbiguousSlot(slot="preferred_time", quote="evening",
                                         options=["05:00 PM", "06:00 PM", "07:00 PM"])]),
    ])
    result = await Understander(client=fake).understand(
        "two tikets for intersteller in banglore tomorow evening", today=TODAY
    )
    assert result.status == "complete"
    assert (result.draft.earliest_time, result.draft.latest_time) == ("05:00 PM", "08:59 PM")


def test_the_rules_read_an_ambiguous_date_quote_so_no_reading_is_dropped():
    # Gemini offered only this weekend for "next weekend".
    draft = reading_to_draft(
        reading(ambiguous=[AmbiguousSlot(slot="show_date", quote="next weekend",
                                         options=["2026-12-26", "2026-12-27"])]),
        "I want to see Dune next weekend", TODAY,
    )
    assert [c.value for c in draft.ambiguous["show_date"]] == [
        "2026-12-26", "2026-12-27", "2027-01-02", "2027-01-03",
    ]


async def test_a_number_that_is_not_a_choice_is_asked_again_not_read_as_a_count():
    choices = [Choice(label="Sat 26 Dec", value="2026-12-26"), Choice(label="Sun 27 Dec", value="2026-12-27")]
    previous = TaskDraft(movie="Dune", city="Chennai", ambiguous={"show_date": choices})
    fake = FakeLLMClient([reading(ticket_count=("3", "3"))])
    result = await Understander(client=fake).understand("3", draft=previous, expecting="show_date", today=TODAY)
    assert result.draft.ticket_count is None
    assert result.question.slot == "show_date"


async def test_answering_am_or_pm_keeps_around_as_a_preference():
    # Live check: "around 9" then "9 pm" came out as a binding 9 PM.
    u = rules_only()
    first = await say(u, "2 tickets for Starfall in Chennai this friday around 9")
    assert first.question.slot == "preferred_time"
    second = await say(u, "9 pm", first)
    assert second.status == "complete"
    assert (second.draft.preferred_time, second.draft.time_hardness) == ("09:00 PM", "soft")
