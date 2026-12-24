"""M15: the evaluation harness.

The small subset of scenarios runs here (in CI) through the real API,
browser and fixtures with no LLM; the full run is on demand
(``python -m evals``). The rest checks the parts: the scenario list, the
numbers in the report, picking an option, and recording and replaying LLM
replies.
"""

from __future__ import annotations

import pytest

from app.llm.errors import LLMNotConfigured, LLMUnavailable
from app.llm.fake import FakeLLMClient
from app.routing.router import LLMRoute
from evals import scenarios as catalogue
from evals.llm import EvalLLM, Recording, prompt_key
from evals.model import CATEGORIES, Choose, Expect, Scenario, ScenarioResult
from evals.report import render, summarize
from evals.runner import Harness, pick
from tests.fixture_site import FixtureSite


# ---------------------------------------------------------------------------
# The scenario list
# ---------------------------------------------------------------------------
def test_the_scenario_list_covers_every_kind_of_request():
    ids = [s.id for s in catalogue.SCENARIOS]
    assert 30 <= len(ids) <= 50
    assert len(set(ids)) == len(ids)
    for category in CATEGORIES:
        assert sum(s.category == category for s in catalogue.SCENARIOS) >= 4, category
    smoke = catalogue.smoke()
    assert 3 <= len(smoke) <= 6
    assert {s.category for s in smoke} >= {"easy", "unsupported", "broken_page"}
    from tests.fixture_shop.server import VARIANTS as SHOP_VARIANTS
    from tests.fixture_site.server import VARIANTS as SITE_VARIANTS

    for s in catalogue.SCENARIOS:
        assert s.site_variant in SITE_VARIANTS and s.shop_variant in SHOP_VARIANTS, s.id
        for slot in (*s.expect.questions, *s.expect.may_ask):
            assert slot in s.answers, f"{s.id}: no answer for {slot}"
    with pytest.raises(KeyError):
        catalogue.by_id(["easy-01", "nope"])
    with pytest.raises(ValueError):
        Scenario("x", "nonsense", "hi", Expect("DONE"))


# ---------------------------------------------------------------------------
# The fixture site's broken variants
# ---------------------------------------------------------------------------
def test_the_fixture_site_variants_break_the_pages():
    site = FixtureSite(variant="down")
    try:
        assert site.route("/")[0] == 503
        site.variant = "renamed_search"
        page = site.route("/explore/home/chennai")[2]
        assert 'aria-label="Find movies, events and more"' in page and 'aria-label="Search for Movies' not in page
        site.variant = "popup_custom"
        page = site.route("/explore/home/chennai")[2]
        assert "Continue browsing" in page and 'aria-label="Notifications"' in page
        site.variant = ""
        page = site.route("/explore/home/chennai")[2]
        assert "Notifications" not in page and 'aria-label="Search for Movies' in page
        site.variant = "nope"
        with pytest.raises(ValueError):
            site.route("/")
    finally:
        site._server.server_close()


# ---------------------------------------------------------------------------
# Picking what the user chooses
# ---------------------------------------------------------------------------
def _option(oid, theatre, time, *, matches=True, categories=()):
    return {"option_id": oid, "theatre": theatre, "time": time, "matches_request": matches,
            "seat_map": {"categories": list(categories)} if categories else None}


def test_pick_takes_the_first_fitting_option_and_enough_adjacent_seats():
    exec_ = {"name": "EXECUTIVE", "adjacent_runs": [["A1"], ["B3", "B4", "B5"]]}
    recl = {"name": "RECLINER", "adjacent_runs": [["L5", "L6"]]}
    options = [
        _option("no-map", "Galaxy", "07:30 PM"),
        _option("other", "Galaxy", "10:45 PM", matches=False, categories=[exec_]),
        _option("star", "Starlight Multiplex", "07:30 PM", categories=[exec_, recl]),
    ]
    assert pick(options, Choose(), 2) == (options[2], ["B3", "B4"])
    assert pick(options, Choose(category="RECLINER"), 2) == (options[2], ["L5", "L6"])
    assert pick(options, Choose(category="RECLINER"), 3) == (None, [])
    assert pick(options, Choose(theatre="galaxy"), 1) == (None, [])  # no match with a map
    assert pick(options, Choose(theatre="galaxy", matching=False), 1) == (options[1], ["A1"])
    assert pick(options, Choose(time="07:30 PM", seats=("L5", "L6", "L7")), 3) == (options[2], ["L5", "L6", "L7"])


# ---------------------------------------------------------------------------
# The numbers
# ---------------------------------------------------------------------------
def _result(sid, category, passed, *, mode="rules", clar=True, seconds=1.0, calls=0, tokens=0, steps=6):
    return ScenarioResult(
        id=sid, category=category, mode=mode, passed=passed, stage="DONE",
        problems=[] if passed else ["Ended FAILED, expected DONE."], asked=[],
        clarification_ok=clar, turns=1, steps=steps, recoveries=0, llm_calls=calls,
        llm_tokens=tokens, llm_cost_usd=0.0, replay_misses=0, seconds=seconds,
    )


def test_the_summary_counts_rates_usage_and_time():
    results = [
        _result("a", "easy", True, seconds=1.0, calls=2, tokens=300),
        _result("b", "easy", False, clar=False, seconds=3.0),
        _result("c", "typo", True, seconds=10.0, calls=1, tokens=100, steps=0),
        _result("d", "unsupported", True, seconds=2.0),
    ]
    s = summarize(results)
    assert (s["scenarios"], s["passed"], s["success_rate"]) == (4, 3, 0.75)
    assert s["clarification_accuracy"] == 0.75
    assert s["by_category"]["easy"] == {"scenarios": 2, "passed": 1, "success_rate": 0.5}
    assert "sold_out" not in s["by_category"]
    assert s["llm"] == {"calls": 3, "tokens": 400, "cost_usd": 0.0, "replay_misses": 0}
    assert s["per_scenario"]["llm_calls"] == 0.75 and s["per_scenario"]["steps"] == 4.5
    assert s["seconds"] == {"total": 16.0, "mean": 4.0, "median": 2.5, "p95": 10.0}
    assert summarize([]) == {"scenarios": 0}


def test_the_report_compares_the_two_modes():
    rules = [_result("a", "easy", True), _result("b", "broken_page", False)]
    hybrid = [_result("a", "easy", True, mode="hybrid", calls=1),
              _result("b", "broken_page", True, mode="hybrid", calls=3)]
    text = render({"rules": rules, "hybrid": hybrid}, title="T", notes=["n"])
    assert "| Success rate | 50% (1/2) | 100% (2/2) |" in text
    assert "| broken_page | 0% (0/1) | 100% (1/1) |" in text
    assert "- **b**: rules fail, hybrid pass" in text and "**a**" not in text.split("## Outcome")[1].split("##")[0]
    assert "| LLM calls (total) | 0 | 4 |" in text


# ---------------------------------------------------------------------------
# Counting, recording and replaying LLM replies
# ---------------------------------------------------------------------------
def test_prompt_keys_ignore_the_fixture_ports():
    a = prompt_key(LLMRoute, "sys", "open http://127.0.0.1:5123/explore")
    b = prompt_key(LLMRoute, "sys", "open http://127.0.0.1:61000/explore")
    assert a == b
    assert a != prompt_key(LLMRoute, "sys", "open http://127.0.0.1:5123/movies")
    # The recovery prompt shows links without the scheme.
    assert prompt_key(LLMRoute, "s", "[1] a (link to 127.0.0.1:59872/)") == prompt_key(
        LLMRoute, "s", "[1] a (link to 127.0.0.1:55755/)"
    )
    assert a != prompt_key(LLMRoute, "other", "open http://127.0.0.1:5123/explore")


async def test_live_calls_are_counted_and_recorded_then_replayed(tmp_path):
    recording = Recording()
    inner = FakeLLMClient([LLMRoute(plugin=None, reason="not a movie")], prompt_tokens=50, completion_tokens=5)
    live = EvalLLM("live", inner=inner, recording=recording)
    got = await live.complete_json(LLMRoute, system="s", user="book a flight")
    assert got.value.plugin is None
    assert (live.counter.calls, live.counter.tokens) == (1, 55)
    (entry,) = recording.entries.values()
    assert entry["prompt"] == "book a flight" and entry["schema"] == "LLMRoute"
    path = tmp_path / "rec.json"
    recording.save(path)

    replay = EvalLLM("replay", recording=Recording.load(path))
    again = await replay.complete_json(LLMRoute, system="s", user="book a flight")
    assert again.value == got.value and replay.counter.calls == 1 and replay.counter.tokens == 55
    with pytest.raises(LLMUnavailable):
        await replay.complete_json(LLMRoute, system="s", user="something else")
    assert replay.counter.replay_misses == 1
    assert replay.reset().calls == 1 and replay.counter.calls == 0

    with pytest.raises(LLMNotConfigured):
        await EvalLLM("disabled").complete_json(LLMRoute, system="s", user="x")
    with pytest.raises(ValueError):
        EvalLLM("replay")


# ---------------------------------------------------------------------------
# The harness, end to end
# ---------------------------------------------------------------------------
def test_the_smoke_subset_passes_with_rules_only(tmp_path):
    """The CI subset: a booking to the safety gate, price checks (one behind a
    popup), and a request no plugin can do. No LLM."""
    with Harness(EvalLLM("disabled"), work_dir=tmp_path) as harness:
        results = [harness.run(s) for s in catalogue.smoke()]
    failed = {r.id: r.problems for r in results if not r.passed}
    assert not failed
    by_id = {r.id: r for r in results}
    assert by_id["easy-01"].steps >= 9 and by_id["easy-01"].stage == "DONE"
    assert by_id["broken-01"].recoveries >= 1
    assert all(r.llm_calls == 0 and r.mode == "rules" for r in results)
    assert by_id["ambiguous-06"].asked == ["product"] and by_id["ambiguous-06"].turns == 2


def test_the_fixed_page_findings_hold_end_to_end(tmp_path):
    """M15 findings 2, 9 and 12 through the browser, with no LLM: a site that
    is down fails at once; a misspelt title is searched again and asked about;
    a relabelled search trigger is still found; a misspelt product finds the
    closest names."""
    ids = ["broken-08", "typo-03", "broken-07", "typo-05"]
    with Harness(EvalLLM("disabled"), work_dir=tmp_path) as harness:
        results = {s.id: harness.run(s) for s in catalogue.by_id(ids)}
    assert {i: r.problems for i, r in results.items() if not r.passed} == {}
    assert results["broken-08"].seconds < 15 and results["broken-08"].steps == 1
    assert "may be down" in results["broken-08"].reply
    assert results["typo-03"].asked == ["search_movie"]
    assert "closest names" in results["typo-05"].reply


def test_a_failing_expectation_is_reported_not_hidden(tmp_path):
    wrong = Scenario(
        "wrong", "easy", "how much is the Lumen Desk Lamp?",
        Expect("FAILED", plugin="bookmyshow", questions=("product",), result={"cheapest.sku": "FM-0000"},
               says=("sold out",)),
        answers={"product": "lamp"},
    )
    with Harness(EvalLLM("disabled"), work_dir=tmp_path) as harness:
        result = harness.run(wrong)
    assert not result.passed and not result.clarification_ok
    text = " ".join(result.problems)
    for words in ("Ended DONE, expected FAILED", "plugin 'pricecheck', expected 'bookmyshow'",
                  "cheapest.sku='FM-4001'", "not told 'sold out'", "Asked nothing"):
        assert words in text, text


def test_a_recorded_hybrid_run_replays_without_the_provider(tmp_path):
    """Recording with a stand-in provider, then replaying: same outcome, the
    provider is not called again, and nothing is missing from the recording."""
    scenario = catalogue.by_id(["unsupported-02"])[0]

    def answer(schema, system, user):
        assert schema is LLMRoute, schema
        return LLMRoute(plugin=None, reason="a flight is not a movie or a product")

    recording = Recording()
    provider = FakeLLMClient([answer])
    with Harness(EvalLLM("live", inner=provider, recording=recording), work_dir=tmp_path / "a") as harness:
        recorded = harness.run(scenario)
    assert recorded.passed, recorded.problems
    assert (recorded.mode, recorded.llm_calls, len(provider.calls), len(recording.entries)) == ("hybrid", 1, 1, 1)

    with Harness(EvalLLM("replay", recording=recording), work_dir=tmp_path / "b") as harness:
        replayed = harness.run(scenario)
    assert replayed.passed and replayed.llm_calls == 1 and replayed.replay_misses == 0
    assert len(provider.calls) == 1
