"""M18: explore picks the language in the format popup, on the offline fixture site.

Starfall is shown in English everywhere, in Hindi only at Regal and in Tamil
only at Galaxy, each version under its own event code. Real headless
Chromium and the production executor.
"""

from __future__ import annotations

from datetime import date, timedelta

from app.jobs.runner import JobRunner, answer_job
from app.jobs.states import JobState
from tests.fixture_site import data

TODAY = date.today()
TOMORROW = TODAY + timedelta(days=1)
MOVIE = data.MOVIES[0]
OFFERED = ["English", "Hindi", "Tamil"]


def _executor():
    from app.api.plugin_runtime import execute_job_in_browser

    return execute_job_in_browser


def _input(**extra) -> dict:
    return {
        "city": "Chennai", "movie": MOVIE.title, "show_date": TOMORROW.isoformat(),
        "ticket_count": 2, "max_seat_maps": 1, **extra,
    }


async def _run(job_store, job_id: str, **extra):
    job_store.create(job_id, input=_input(**extra), dry_run=True, plugin="bookmyshow", workflow="explore_workflow")
    return await JobRunner(job_store, _executor()).run(job_id)


def _theatres(names: tuple[str, ...]) -> list[str]:
    return [t.name for t in data.THEATRES if t.code in names]


async def test_a_requested_language_lists_only_its_shows(on_fixture_site, job_store):
    job = await _run(job_store, "lang-hindi", language="Hindi")
    assert job.state == JobState.COMPLETED, job.errors
    found = job.result["data"]
    assert found["language"]["language"] == "Hindi"
    assert found["language"]["offered"] == OFFERED
    assert found["language"]["note"] is None
    assert found["notes"] == []
    options = found["options"]
    assert {o["theatre"] for o in options} == set(_theatres(data.LANGUAGE_THEATRES["Hindi"]))
    assert all(o["language"] == "Hindi" and o["format"] == "2D" for o in options)
    # The seat map opened is the Hindi version's (its own event code).
    inspected = [o for o in options if o["seat_map"]]
    assert inspected and all(f"/seat-layout/{data.language_code(MOVIE, 'Hindi')}/" in o["seat_map"]["seat_layout_url"]
                             for o in inspected)


async def test_no_language_takes_the_first_offered(on_fixture_site, job_store):
    job = await _run(job_store, "lang-none")
    assert job.state == JobState.COMPLETED, job.errors
    found = job.result["data"]
    assert found["language"]["language"] == "English"
    assert len(found["options"]) == sum(len(data.times_for(t, TODAY, TOMORROW)) for t in data.THEATRES)


async def test_a_firm_language_not_shown_is_asked_about_then_used(on_fixture_site, job_store):
    job = await _run(job_store, "lang-ask", language="Telugu")
    assert job.state == JobState.AWAITING_INPUT, job.errors
    assert job.waiting_step == "choose_date"
    assert "isn't showing in Telugu" in job.question
    assert "English, Hindi or Tamil" in job.question

    answer_job(job_store, job.id, "Tamil then")
    job = await JobRunner(job_store, _executor()).run(job.id)
    assert job.state == JobState.COMPLETED, job.errors
    found = job.result["data"]
    assert found["language"]["language"] == "Tamil"
    assert {o["theatre"] for o in found["options"]} == set(_theatres(data.LANGUAGE_THEATRES["Tamil"]))


async def test_a_preferred_language_not_shown_falls_back_and_says_so(on_fixture_site, job_store):
    job = await _run(job_store, "lang-soft", language="Telugu", language_hardness="soft")
    assert job.state == JobState.COMPLETED, job.errors
    found = job.result["data"]["language"]
    assert found["language"] == "English"
    assert found["note"] == "It isn't showing in Telugu; these shows are in English."
    assert job.result["data"]["notes"] == [found["note"]]  # the conversation shows it
