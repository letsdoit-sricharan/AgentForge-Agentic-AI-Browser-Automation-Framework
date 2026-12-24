"""
The LLM path of slot filling. The LLM finds the slots in the user's words;
code checks and computes them:

* every value must be grounded: its quote (the user's own words) has to be in
  the message, so a slot the user never stated (a default city, "1 ticket",
  today's date) is dropped instead of trusted;
* dates and clock times are computed by the rule parser from the quote
  whenever it can read it, so the arithmetic ("next Friday") is exact;
* the result is a ``TaskDraft`` like the rule parser's, so the rest of the
  pipeline does not care which path produced it.
"""

from __future__ import annotations

import json
import re
from datetime import date
from typing import Optional

from pydantic import BaseModel, Field

from app.plugins.bookmyshow.selection.policy import parse_time_minutes
from app.understanding import rules
from app.understanding.slots import MAX_TICKETS, REQUIRED_SLOTS, Choice, TaskDraft

ASKABLE_SLOTS = REQUIRED_SLOTS + ("preferred_time", "earliest_time", "latest_time", "max_price", "preferred_theatre")


_TIME_SLOTS = ("preferred_time", "earliest_time", "latest_time")


class SlotValue(BaseModel):
    value: Optional[str] = Field(None, description="The slot's value, or null if the user did not state it.")
    quote: Optional[str] = Field(None, description="The user's exact words that state it.")


class AmbiguousSlot(BaseModel):
    slot: str = Field(..., description="Slot name, e.g. show_date.")
    quote: str = Field(..., description="The user's exact words that allow several readings.")
    options: list[str] = Field(..., description="The possible values, at least two.")


class LLMReading(BaseModel):
    """What the LLM read in one user message."""

    movie: SlotValue = Field(default_factory=SlotValue)
    city: SlotValue = Field(default_factory=SlotValue)
    show_date: SlotValue = Field(default_factory=SlotValue, description="YYYY-MM-DD")
    ticket_count: SlotValue = Field(default_factory=SlotValue, description="A whole number")
    preferred_time: SlotValue = Field(default_factory=SlotValue, description="hh:mm AM/PM")
    time_is_preference: bool = Field(False, description="True for 'around 9', 'ideally 9'.")
    preferred_theatre: SlotValue = Field(default_factory=SlotValue)
    theatre_is_preference: bool = Field(False, description="True for 'prefer PVR', 'PVR if possible'.")
    seat_preference: SlotValue = Field(default_factory=SlotValue)
    earliest_time: SlotValue = Field(default_factory=SlotValue, description="hh:mm AM/PM")
    latest_time: SlotValue = Field(default_factory=SlotValue, description="hh:mm AM/PM")
    max_price: SlotValue = Field(default_factory=SlotValue, description="Rupees per ticket")
    ambiguous: list[AmbiguousSlot] = Field(default_factory=list)


def system_prompt(today: date, known: dict[str, object], expecting: Optional[str]) -> str:
    context = json.dumps({k: str(v) for k, v in known.items()}) if known else "nothing yet"
    asked = f"The last question asked the user for: {expecting}.\n" if expecting else ""
    return (
        "You read movie ticket requests for a booking assistant and fill slots.\n"
        f"Today is {today.isoformat()} ({today.strftime('%A')}).\n"
        f"Already known from earlier messages: {context}.\n"
        f"{asked}"
        "Rules:\n"
        "1. Fill a slot only when the user's message states it. Never assume a default: "
        "no default city, date, time or ticket count. Leave anything unstated as null.\n"
        "2. For every slot you fill, copy the user's exact words into quote.\n"
        "3. If the words allow more than one reading (next Friday, this weekend, 9 with no am/pm, "
        "two cities), do not choose: add the slot to ambiguous with the options.\n"
        "4. Dates as YYYY-MM-DD; times as hh:mm AM/PM; ticket_count as a number; "
        "max_price as a number of rupees.\n"
        "5. Correct obvious misspellings of city and movie names in value, but quote the user's words as typed.\n"
        "6. A short reply answers the last question (for example '3' is a ticket count if that was asked)."
    )


def _plain(text: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^\w₹:/.-]+", " ", text.lower())).strip()


def _grounded(slot: SlotValue, message: str) -> Optional[str]:
    """The quote (or the value itself) when it is in the message, else None."""
    said = _plain(message)
    for candidate in (slot.quote, slot.value):
        if candidate and _plain(candidate) and _plain(candidate) in said:
            return candidate
    return None


def _time(value: Optional[str]) -> Optional[str]:
    """A clock time only when it says AM/PM or is a 24-hour time."""
    if not value:
        return None
    minutes = parse_time_minutes(value)
    if minutes is None:
        return None
    explicit = re.search(r"\b(?:am|pm|a\.m\.|p\.m\.)\b", value, re.IGNORECASE) or minutes >= 13 * 60
    return rules.format_minutes(minutes) if explicit else None


def _says_a_clock_time(quote: Optional[str]) -> bool:
    """Whether the user's words name a clock time ("7:30", "9 pm", "noon"),
    not only a part of the day ("evening")."""
    return bool(quote and re.search(r"\d|\bnoon\b|\bmidnight\b", quote, re.IGNORECASE))


def reading_to_draft(reading: LLMReading, message: str, today: date) -> TaskDraft:
    """Keep only what the user said; compute dates and times in code."""
    draft = TaskDraft()

    movie = reading.movie
    if movie.value and _grounded(movie, message):
        draft.movie = movie.value.strip()

    city = reading.city
    if city.value and _grounded(city, message):
        draft.city = rules.canonical_city(city.value) or city.value.strip().title()

    show = reading.show_date
    quote = _grounded(show, message)
    if show.value and quote:
        readings, problems = rules.read_dates(quote.lower(), today)
        options = sorted({d for reading_ in readings for d in reading_})
        if len(options) == 1:
            draft.show_date = options[0]
        elif options:
            draft.ambiguous["show_date"] = [
                Choice(label=rules.date_label(d, today), value=d.isoformat()) for d in options
            ]
        elif problems:
            draft.invalid["show_date"] = problems[0]
        else:
            try:
                value = date.fromisoformat(show.value.strip())
            except ValueError:
                value = None
            if value is not None and value < today:
                draft.invalid["show_date"] = f"{rules.date_label(value, today)} is in the past"
            elif value is not None:
                draft.show_date = value

    count = reading.ticket_count
    if count.value and _grounded(count, message):
        token = count.value.strip().lower()
        number = int(token) if token.isdigit() else rules.NUMBER_WORDS.get(token)
        if number is not None and 1 <= number <= MAX_TICKETS:
            draft.ticket_count = number
        elif number is not None:
            draft.invalid["ticket_count"] = f"I can book 1 to {MAX_TICKETS} tickets at a time, not {number}"

    # Times: the rule parser's reading of the whole message wins (it knows
    # "tonight" means PM and asks when am/pm is missing).
    ruled = rules.read_times(message.lower())
    for slot, kind in (("earliest_time", "earliest"), ("latest_time", "latest")):
        value = getattr(reading, slot)
        quote = _grounded(value, message)
        if not (value.value and quote):
            continue
        window = rules.window_for(quote.lower())
        if kind in ruled:
            found = ruled[kind]
            if len(found) == 1:
                setattr(draft, slot, rules.format_minutes(found[0]))
            else:
                draft.ambiguous[slot] = [
                    Choice(label=rules.format_minutes(v), value=rules.format_minutes(v)) for v in found
                ]
        elif window:
            draft.earliest_time = rules.format_minutes(window[0])
            if window[1] is not None:
                draft.latest_time = rules.format_minutes(window[1])
        elif _time(value.value) and _says_a_clock_time(quote):
            setattr(draft, slot, _time(value.value))

    pref = reading.preferred_time
    pref_quote = _grounded(pref, message)
    if pref.value and pref_quote:
        found = ruled.get("preferred", []) + [v for v in ruled.get("soft", []) if v not in ruled.get("preferred", [])]
        if len(found) == 1:
            draft.preferred_time = rules.format_minutes(found[0])
        elif found:
            draft.ambiguous["preferred_time"] = [
                Choice(label=rules.format_minutes(v), value=rules.format_minutes(v)) for v in found
            ]
        elif _time(pref.value) and _says_a_clock_time(pref_quote):
            draft.preferred_time = _time(pref.value)
        if draft.preferred_time or "preferred_time" in draft.ambiguous:
            soft = reading.time_is_preference or any(v in ruled.get("soft", []) for v in found)
            draft.time_hardness = "soft" if soft else "hard"

    theatre = reading.preferred_theatre
    if theatre.value and _grounded(theatre, message):
        draft.preferred_theatre = theatre.value.strip()
        draft.theatre_hardness = "soft" if reading.theatre_is_preference else "hard"

    seat = reading.seat_preference
    if seat.value and _grounded(seat, message):
        draft.seat_preference = seat.value.strip().lower()

    price = reading.max_price
    if price.value and _grounded(price, message):
        digits = re.search(r"\d+(?:\.\d+)?", price.value)
        if digits and float(digits.group(0)) > 0:
            draft.max_price = float(digits.group(0))

    for item in reading.ambiguous:
        if item.slot not in ASKABLE_SLOTS or item.slot in draft.ambiguous or len(item.options) < 2:
            continue
        if item.slot in _TIME_SLOTS:
            # Clock times come from the user's words only: the rule reading
            # above already asks am/pm. An LLM list of times ("evening" ->
            # 5, 6 or 7 PM) is a set of guesses, not a reading.
            continue
        if not _grounded(SlotValue(quote=item.quote), message):
            continue
        if item.slot == "show_date":
            if draft.show_date is not None:
                continue  # the date was computed from the user's words
            readings, _ = rules.read_dates(item.quote.lower(), today)
            ruled_days = sorted({d for reading_ in readings for d in reading_})
            if ruled_days:
                # Code reads the quote; the LLM may have dropped a reading
                # ("next weekend" can mean either weekend).
                if len(ruled_days) == 1:
                    draft.show_date = ruled_days[0]
                else:
                    draft.ambiguous["show_date"] = [
                        Choice(label=rules.date_label(d, today), value=d.isoformat()) for d in ruled_days
                    ]
                continue
            try:
                days = sorted({date.fromisoformat(option.strip()) for option in item.options})
            except ValueError:
                continue
            choices = [Choice(label=rules.date_label(d, today), value=d.isoformat()) for d in days if d >= today]
        else:
            choices = [Choice(label=option.strip(), value=option.strip()) for option in item.options if option.strip()]
        if len(choices) >= 2:
            setattr(draft, item.slot, None)
            draft.ambiguous[item.slot] = choices
    return TaskDraft.model_validate(draft.model_dump())
