"""M18: preference memory, without HTTP: the store, reading "remember ..."
messages, filling a request from the profile, and choosing a language."""

from __future__ import annotations

from datetime import date

import pytest
from pydantic import ValidationError

from app.plugins.bookmyshow.conversation import (
    Preferences,
    describe_preferences,
    read_preferences,
    understand,
)
from app.plugins.bookmyshow.selection.language import decide_language
from app.preferences import PreferenceStore, is_preference_message
from app.understanding import TaskDraft
from app.understanding.rules import parse_preferences, parse_rules, preferences_to_forget

TODAY = date(2026, 12, 24)


# --------------------------------------------------------------- the store
def test_store_keeps_values_per_user_and_plugin():
    store = PreferenceStore("sqlite://")
    store.put("asha", "bookmyshow", {"city": "Chennai", "max_price": 300})
    store.put("ben", "bookmyshow", {"city": "Pune"})
    store.put("asha", "pricecheck", {"x": 1})
    assert store.get("asha", "bookmyshow") == {"city": "Chennai", "max_price": 300}
    assert store.get("ben", "bookmyshow") == {"city": "Pune"}
    assert store.all("asha") == {"bookmyshow": {"city": "Chennai", "max_price": 300}, "pricecheck": {"x": 1}}
    assert store.get("nobody", "bookmyshow") == {}


def test_store_replaces_drops_empty_values_and_clears():
    store = PreferenceStore("sqlite://")
    store.put("asha", "bookmyshow", {"city": "Chennai", "language": "Hindi"})
    assert store.put("asha", "bookmyshow", {"city": "Pune", "language": None, "preferred_theatre": ""}) == {"city": "Pune"}
    assert store.get("asha", "bookmyshow") == {"city": "Pune"}
    store.put("asha", "bookmyshow", {})
    assert store.all("asha") == {}
    store.put("asha", "bookmyshow", {"city": "Pune"})
    store.put("asha", "pricecheck", {"x": 1})
    store.clear("asha", "bookmyshow")
    assert store.all("asha") == {"pricecheck": {"x": 1}}
    store.clear("asha")
    assert store.all("asha") == {}


# ------------------------------------------------- is it about preferences?
@pytest.mark.parametrize("message", [
    "Remember my city is Chennai",
    "please remember I like the back rows",
    "ok, remember that I prefer PVR",
    "Can you remember I watch films in Hindi?",
    "From now on my budget is 300",
    "going forward I want recliners",
    "save PVR as my default theatre",
    "forget my city",
    "clear my preferences",
    "Reset everything",
])
def test_preference_messages(message):
    assert is_preference_message(message)


@pytest.mark.parametrize("message", [
    "2 tickets for Dune tomorrow in Chennai",
    "Dune at my usual theatre tomorrow",
    "save me two seats for Starfall",
    "I don't remember the name, the space movie",
    "book Remember Me tomorrow",
    "forget it",
])
def test_requests_are_not_preference_messages(message):
    assert not is_preference_message(message)


# ------------------------------------------------- reading what to remember
@pytest.mark.parametrize("message,expected", [
    ("Remember my city is Chennai", {"city": "Chennai"}),
    ("remember I'm in Bangalore", {"city": "Bengaluru"}),
    ("I live in Tirupati, remember that", {"city": "Tirupati"}),
    ("remember I like the back rows at PVR", {"preferred_theatre": "PVR", "seat_preference": "back"}),
    ("remember my usual theatre is Galaxy Cinemas: Marina Mall", {"preferred_theatre": "Galaxy Cinemas: Marina Mall"}),
    ("remember: Starlight Multiplex, front rows, under 250",
     {"preferred_theatre": "Starlight Multiplex", "seat_preference": "front", "max_price": 250.0}),
    ("From now on my budget is 300 and I watch movies in Hindi", {"max_price": 300.0, "language": "Hindi"}),
    ("remember I prefer recliners", {"seat_preference": "recliner"}),
    ("remember Chennai or Pune", {}),  # two cities: neither is guessed
    ("remember this", {}),
])
def test_parse_preferences(message, expected):
    assert parse_preferences(message) == expected


def test_forget_names_slots_or_everything():
    assert preferences_to_forget("forget my city and the seats") == ["city", "seat_preference"]
    assert preferences_to_forget("forget my theatre and budget") == ["preferred_theatre", "max_price"]
    assert set(preferences_to_forget("clear my preferences")) == {
        "city", "preferred_theatre", "seat_preference", "max_price", "language"
    }
    assert read_preferences("forget my language", TODAY).forget == ("language",)
    assert read_preferences("remember my city is Pune", TODAY).values == {"city": "Pune"}


def test_preferences_model_validates_and_canonicalises():
    assert Preferences(city="bombay", language="hindi", seat_preference="Back").model_dump(exclude_none=True) == {
        "city": "Mumbai", "language": "Hindi", "seat_preference": "back"
    }
    for bad in ({"language": "Klingon"}, {"seat_preference": "roof"}, {"max_price": 0}, {"colour": "red"}):
        with pytest.raises(ValidationError):
            Preferences(**bad)


def test_describe_preferences():
    assert describe_preferences({
        "city": "Chennai", "preferred_theatre": "PVR", "seat_preference": "back", "max_price": 300.0,
        "language": "Hindi",
    }) == "city Chennai, PVR first, seats at the back, up to ₹300 a ticket, Hindi when it's showing"
    assert describe_preferences({"seat_preference": "recliner"}) == "recliner seats"


# --------------------------------------------------------- the language slot
@pytest.mark.parametrize("message,language,hardness", [
    ("Starfall in Hindi tomorrow in Chennai, 2 tickets", "Hindi", "hard"),
    ("Dune tomorrow preferably in Tamil", "Tamil", "soft"),
    ("Dune in Telugu if possible", "Telugu", "soft"),
    ("Dune Tamil tomorrow Chennai 2 tickets", "Tamil", "hard"),
    ("Dune tomorrow", None, None),
])
def test_rules_read_the_language(message, language, hardness):
    draft = parse_rules(message, TODAY)
    assert (draft.movie, draft.language, draft.language_hardness) == (
        "Starfall" if message.startswith("Starfall") else "Dune", language, hardness
    )


def test_two_languages_are_asked_about_and_titles_keep_language_words():
    draft = parse_rules("Dune Hindi or English", TODAY)
    assert draft.movie == "Dune" and [c.value for c in draft.ambiguous["language"]] == ["Hindi", "English"]
    assert parse_rules("English Vinglish tomorrow in Pune", TODAY).movie == "English Vinglish"
    assert parse_rules("Hindi Medium in Hindi tomorrow", TODAY).movie == "Hindi Medium"


# ------------------------------------------------------ filling from profile
PROFILE = {"city": "Chennai", "preferred_theatre": "Galaxy", "seat_preference": "back", "max_price": 300.0,
           "language": "Hindi"}


def test_with_profile_fills_only_what_is_left_out():
    said = parse_rules("Dune tomorrow in Pune at PVR, 2 tickets", TODAY)
    filled = said.with_profile(PROFILE)
    assert (filled.city, filled.preferred_theatre, filled.theatre_hardness) == ("Pune", "PVR", "hard")
    assert (filled.seat_preference, filled.max_price, filled.language) == ("back", 300.0, "Hindi")
    assert filled.language_hardness == "soft"
    assert filled.from_profile == ["seat_preference", "max_price", "language"]


def test_a_saved_theatre_is_only_a_preference():
    filled = TaskDraft(movie="Dune").with_profile(PROFILE)
    assert filled.preferred_theatre == "Galaxy" and filled.theatre_hardness == "soft"


def test_with_profile_skips_ambiguous_and_invalid_slots():
    draft = TaskDraft(ambiguous={"city": [{"label": "Delhi", "value": "Delhi"}, {"label": "Noida", "value": "Noida"}]},
                      invalid={"max_price": "no"})
    filled = draft.with_profile(PROFILE)
    assert filled.city is None and filled.max_price is None
    assert "city" not in filled.from_profile and "max_price" not in filled.from_profile


def test_saying_a_value_later_removes_it_from_the_profile_list():
    filled = TaskDraft(movie="Dune").with_profile(PROFILE)
    later = filled.merge(TaskDraft(city="Pune"))
    assert later.city == "Pune" and "city" not in later.from_profile
    assert "language" in later.from_profile


async def test_understand_fills_the_city_and_reports_what_it_used():
    first = await understand("Dune tomorrow, 2 tickets", None, None, TODAY, {"city": "Chennai"})
    assert first.complete
    assert first.input["city"] == "Chennai"
    assert first.profile_used == {"city": "Chennai"}
    # Told once: the next turn does not report it again.
    again = await understand("make it 3", first.draft, None, TODAY, {"city": "Chennai"})
    assert again.profile_used == {}


async def test_understand_without_a_profile_still_asks():
    result = await understand("Dune tomorrow, 2 tickets", None, None, TODAY, {})
    assert not result.complete and result.question["slot"] == "city"
    assert result.profile_used == {}


async def test_what_the_user_says_beats_the_profile():
    result = await understand("Dune tomorrow in Pune, 2 tickets, in Tamil", None, None, TODAY, PROFILE)
    assert result.input["city"] == "Pune"
    assert (result.input["language"], result.input["language_hardness"]) == ("Tamil", "hard")
    assert result.input["max_price"] == 300.0
    assert set(result.profile_used) == {"preferred_theatre", "seat_preference", "max_price"}


# -------------------------------------------------------- choosing a language
OFFERED = ["English", "Hindi", "Tamil"]


@pytest.mark.parametrize("want,hardness,answer,pick", [
    (None, None, None, "English"),
    ("Hindi", "hard", None, "Hindi"),
    ("hindi", "soft", None, "Hindi"),
    ("Telugu", "soft", None, "English"),
    ("Telugu", "hard", "Tamil", "Tamil"),
    ("Telugu", "hard", "2", "Hindi"),
    ("Telugu", "hard", "any is fine", "English"),
])
def test_decide_language_picks(want, hardness, answer, pick):
    decision = decide_language(want, hardness, OFFERED, answer)
    assert decision.ask is None and decision.pick == pick


def test_decide_language_asks_for_a_firm_language_it_cannot_find():
    decision = decide_language("Telugu", "hard", OFFERED)
    assert decision.pick is None
    assert decision.ask == "It isn't showing in Telugu here. It's showing in English, Hindi or Tamil: which would you like?"
    again = decide_language("Telugu", "hard", OFFERED, "Klingon please")
    assert again.pick is None and "English, Hindi or Tamil" in again.ask
    assert decide_language("Telugu", "hard", OFFERED, "9").ask


def test_decide_language_explains_a_fallback_and_a_missing_popup():
    assert decide_language("Telugu", "soft", OFFERED).note == "It isn't showing in Telugu; these shows are in English."
    assert decide_language("Hindi", "hard", []).pick is None
    assert "couldn't pick Hindi" in decide_language("Hindi", "hard", []).note
    assert decide_language(None, None, []) == decide_language(None, None, [], None)


# ------------------------------------------------------------- the manifest
def test_the_bookmyshow_manifest_declares_preferences():
    from app.plugins.bookmyshow.plugin import BookMyShowPlugin
    from app.plugins.interfaces.manifest import manifest_problems

    plugin = BookMyShowPlugin()
    assert manifest_problems(plugin) == []
    described = plugin.manifest.to_dict()["preferences"]
    assert set(described["properties"]) == {"city", "preferred_theatre", "seat_preference", "max_price", "language"}


def test_a_required_preference_is_a_manifest_problem():
    from dataclasses import replace

    from pydantic import BaseModel

    from app.plugins.bookmyshow.plugin import BookMyShowPlugin
    from app.plugins.interfaces.manifest import manifest_problems

    class Strict(BaseModel):
        city: str

    plugin = BookMyShowPlugin()
    spec = plugin.manifest.conversation
    broken = replace(plugin.manifest, conversation=replace(spec, preferences=replace(spec.preferences, model=Strict)))

    class Wrapper:
        manifest = broken
        workflows = plugin.workflows
        metadata = getattr(plugin, "metadata", None)

    assert "every preference must be optional" in manifest_problems(Wrapper())


def test_the_preference_lists_match_what_the_parser_reads():
    from typing import get_args

    from app.plugins.bookmyshow.conversation import Language, SeatPosition
    from app.understanding import rules

    assert set(get_args(Language)) == set(rules.LANGUAGES.values())
    assert set(rules._SEAT_POSITION.values()) | set(rules._SEAT_CLASS) <= set(get_args(SeatPosition))
