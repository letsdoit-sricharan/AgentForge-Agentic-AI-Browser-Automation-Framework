"""M12 units: every job state has a conversation stage, the manifest's
conversation hooks are checked, and the price check reads a message."""

from __future__ import annotations

from datetime import date

import pytest

from app.conversation import Stage, Task, stage_of
from app.jobs.states import JobState
from app.jobs.store import Job
from app.plugins.interfaces.manifest import ConversationSpec, Understood, manifest_problems
from tests.conversation.doubles import OPTIONS


def _manifest(name="bookmyshow"):
    from app.api.plugin_runtime import manifest_for

    return manifest_for(name)


def _task(**fields) -> Task:
    return Task(id="t", version=1, plugin=fields.pop("plugin", "bookmyshow"), draft=None, question=None, **fields)


def _job(state: JobState, workflow="explore_workflow", result=None) -> Job:
    return Job(
        id="j", state=state, plugin="bookmyshow", workflow=workflow, input={}, dry_run=True, approved=False,
        cancel_requested=False, next_step=0, booking_state=None, page_url=None, current_step=None,
        current_step_irreversible=False, waiting_step=None, question=None, result=result,
    )


WITH_OPTIONS = {"data": {"options": OPTIONS}}

# (job state, explore or commit, result) -> stage. Every job state appears
# for both kinds of job: the conversation API covers the whole job machine.
TABLE = [
    (JobState.QUEUED, "explore", None, Stage.EXPLORING),
    (JobState.RUNNING, "explore", None, Stage.EXPLORING),
    (JobState.AWAITING_INPUT, "explore", None, Stage.AWAITING_INPUT),
    (JobState.AWAITING_APPROVAL, "explore", None, Stage.AWAITING_APPROVAL),
    (JobState.COMPLETED, "explore", WITH_OPTIONS, Stage.CHOOSING),
    (JobState.COMPLETED, "explore", {"data": {"options": []}}, Stage.DONE),
    (JobState.FAILED, "explore", None, Stage.FAILED),
    (JobState.CANCELLED, "explore", None, Stage.CANCELLED),
    (JobState.QUEUED, "commit", None, Stage.COMMITTING),
    (JobState.RUNNING, "commit", None, Stage.COMMITTING),
    (JobState.AWAITING_INPUT, "commit", None, Stage.AWAITING_INPUT),
    (JobState.AWAITING_APPROVAL, "commit", None, Stage.AWAITING_APPROVAL),
    (JobState.COMPLETED, "commit", WITH_OPTIONS, Stage.DONE),
    (JobState.FAILED, "commit", None, Stage.FAILED),
    (JobState.CANCELLED, "commit", None, Stage.CANCELLED),
]


@pytest.mark.parametrize(("state", "kind", "result", "stage"), TABLE)
def test_stage_of_every_job_state(state, kind, result, stage):
    task = _task(explore_job_id="e", commit_job_id="c" if kind == "commit" else None)
    job = _job(state, "commit_workflow" if kind == "commit" else "explore_workflow", result)
    assert stage_of(task, job, _manifest()) is stage


def test_the_table_covers_every_job_state_for_both_jobs():
    for kind in ("explore", "commit"):
        assert {row[0] for row in TABLE if row[1] == kind} == set(JobState)


def test_stages_without_a_job():
    assert stage_of(_task(), None, _manifest()) is Stage.CLARIFYING
    assert stage_of(_task(outcome="unsupported"), None, None) is Stage.UNSUPPORTED
    assert stage_of(_task(outcome="cancelled"), None, _manifest()) is Stage.CANCELLED
    assert stage_of(_task(explore_job_id="gone"), None, _manifest()) is Stage.FAILED  # job missing


def test_a_plugin_without_a_commit_workflow_is_done_after_its_lookup():
    task = _task(plugin="pricecheck", explore_job_id="e")
    assert stage_of(task, _job(JobState.COMPLETED, "lookup_workflow", WITH_OPTIONS), _manifest("pricecheck")) is Stage.DONE


def test_final_and_working_stages():
    assert {s for s in Stage if s.is_final} == {Stage.DONE, Stage.FAILED, Stage.CANCELLED, Stage.UNSUPPORTED}
    assert {s for s in Stage if s.is_working} == {Stage.EXPLORING, Stage.COMMITTING}


# ---------------------------------------------------------------------------
# Manifest checks for the conversation hooks
# ---------------------------------------------------------------------------
async def _understand(message, draft, expecting, today):
    return Understood(complete=False, draft={})


def _plugin_with(conversation: ConversationSpec):
    from dataclasses import replace

    from app.api.plugin_runtime import plugin_manager

    plugin = plugin_manager.get_plugin("bookmyshow")

    class Wrapped:
        metadata = plugin.metadata
        workflows = plugin.workflows
        manifest = replace(plugin.manifest, conversation=conversation)

    return Wrapped()


def test_the_installed_plugins_conversation_hooks_are_valid():
    from app.api.plugin_runtime import plugin_manager

    for name in ("bookmyshow", "pricecheck"):
        assert manifest_problems(plugin_manager.get_plugin(name)) == []
    assert _manifest().to_dict()["commit_workflow"] == "commit_workflow"
    assert _manifest("pricecheck").to_dict()["conversational"] is True


@pytest.mark.parametrize(
    ("spec", "problem"),
    [
        (ConversationSpec(understand=_understand, commit_workflow="commit_workflow"),
         "both commit_workflow and build_commit_input"),
        (ConversationSpec(understand=_understand, build_commit_input=lambda *a: {}),
         "both commit_workflow and build_commit_input"),
        (ConversationSpec(understand=_understand, commit_workflow="pay_now", build_commit_input=lambda *a: {}),
         "'pay_now' is not in the manifest"),
        (ConversationSpec(understand=_understand, commit_workflow="explore_workflow", build_commit_input=lambda *a: {}),
         "must differ from the default workflow"),
    ],
)
def test_bad_conversation_hooks_are_refused(spec, problem):
    problems = manifest_problems(_plugin_with(spec))
    assert any(problem in p for p in problems), problems


# ---------------------------------------------------------------------------
# The price check reads a message
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("message", "product", "max_price", "in_stock"),
    [
        ("How much does the Aurora electric kettle cost?", "Aurora electric kettle", None, None),
        ("Find the cheapest USB-C cable under 500 rupees", "USB-C cable", 500.0, None),
        ("Is the Nimbus backpack in stock?", "Nimbus backpack", None, True),
        ("price of a kettle under Rs. 1,500", "kettle", 1500.0, None),
        ("usb-c cable", "usb-c cable", None, None),
        ("how much?", None, None, None),
        ("what is the price?", None, None, None),
        ("anything in stock under 300", None, 300.0, True),
    ],
)
def test_price_check_reading(message, product, max_price, in_stock):
    from app.plugins.pricecheck.conversation import read

    assert read(message) == {"product": product, "max_price": max_price, "in_stock_only": in_stock}


async def test_price_check_asks_for_the_product_and_keeps_the_limit():
    from app.plugins.pricecheck.conversation import QUESTION, understand

    first = await understand("anything under 300?", None, None, date(2026, 12, 24))
    assert (first.complete, first.question) == (False, QUESTION)
    second = await understand("a desk lamp", first.draft, "product", date(2026, 12, 24))
    assert second.complete and second.input == {"product": "desk lamp", "max_price": 300.0, "in_stock_only": False}
