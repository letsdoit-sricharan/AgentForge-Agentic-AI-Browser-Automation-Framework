"""M11 unit tests: the safe action set, refusals and caps, the fix cache,
how a repair is verified, and screenshots reaching vision models only.
No browser: pages are small fakes."""

from __future__ import annotations

from datetime import date, timedelta

import pytest

from app.llm import BudgetedClient, FakeLLMClient, LLMBudget
from app.llm.openai_compat import _user_content
from app.plugin_framework.safety import approvals
from app.plugin_framework.steps.recovery_goal import RecoveryGoal
from app.plugin_framework.steps.step_result import StepResult
from app.plugin_framework.workflow.workflow_context import WorkflowContext
from app.plugins.bookmyshow.models.booking_request import BookingRequest
from app.plugins.bookmyshow.workflows.booking_workflow import BookingWorkflow
from app.recovery import AgentDecision, FixAction, FixStore, RecoveryEngine, RecoveryLimits, Target
from app.recovery.actions import element_refusal, to_fix_action
from app.recovery.observation import Element, Observation, site_of
from tests.recovery.doubles import StubEngine

SITE = "https://shop.test"


# ---------------------------------------------------------------------------
# Fakes
# ---------------------------------------------------------------------------
class Locator:
    def __init__(self, page):
        self.page = page

    async def click(self, force=False, timeout=None):
        self.page.clicked += 1
        self.page.on_click()

    async def fill(self, value):
        self.page.typed.append(value)


class FakePage:
    """Shows ``elements``; a click runs ``on_click``. Records what was done."""

    def __init__(self, elements=(), url=f"{SITE}/", on_click=lambda: None):
        self.url = url
        self.elements = [dict(e) for e in elements]
        self.on_click = on_click
        self.clicked = 0
        self.typed: list[str] = []
        self.touched = False

    async def evaluate(self, script, argument=None):
        self.touched = True
        if "found.length" in script:  # resolving a target
            target = argument[0]
            found = [e for e in self.elements if all(not v or e.get(k, "") == v for k, v in target.items())]
            return {"count": len(found), "element": found[0] if len(found) == 1 else None}
        return {"title": "Shop", "elements": self.elements, "dialogs": [], "text": "hello"}

    def locator(self, selector):
        return Locator(self)

    async def wait_for_load(self, state=None, timeout=None):
        return None

    async def screenshot(self, options):
        options.path.write_bytes(b"\xff\xd8 fake jpeg")
        return options.path


class Step:
    """A step whose result, goal and goal check are scripted."""

    def __init__(self, name="search_product", *, results=(), goal_before=None, goal_after=None, irreversible=False):
        self.name = name
        self.irreversible = irreversible
        self.results = list(results)
        self.goal_states = [goal_before, goal_after]
        self.runs = 0

    def recovery_goal(self, context):
        return RecoveryGoal("Search for the product.", {"product": "kettle"})

    async def goal_reached(self, context):
        return self.goal_states.pop(0) if len(self.goal_states) > 1 else self.goal_states[0]

    async def execute(self, context):
        self.runs += 1
        return self.results.pop(0) if self.results else StepResult.failed("still broken")


def ctx(page):
    return WorkflowContext(plugin_context=None, page=page, session=object(), input_data={})


def engine(*replies, store=None, max_turns=4, max_steps=3, screenshots=False, max_calls=10):
    fake = FakeLLMClient(replies)
    client = BudgetedClient(fake, LLMBudget(max_calls=max_calls, max_tokens=100_000))
    limits = RecoveryLimits(max_turns=max_turns, max_steps=max_steps, screenshots=screenshots)

    async def no_sleep(seconds):
        return None

    return RecoveryEngine(plugin="shop", client=client, store=store, limits=limits, sleep=no_sleep), fake


FIND = {"tag": "button", "type": "submit", "text": "Find"}
FAILED = StepResult.failed("Timed out waiting for the search button")


# ---------------------------------------------------------------------------
# What may be done to an element
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("kind", "element", "refused_because"),
    [
        ("click", Element("button", text="Pay now"), "consequential"),
        ("click", Element("button", text="Proceed"), "consequential"),
        ("click", Element("a", text="Checkout", href=f"{SITE}/cart"), "consequential"),
        ("click", Element("button", aria_label="Sign in"), "consequential"),
        ("click", Element("button", text="Confirm booking"), "consequential"),
        ("click", Element("a", text="Deals", href="https://evil.test/deals"), "leaves the site"),
        ("click", Element("a", text="Next", href=f"{SITE}/checkout/start"), "looks consequential"),
        ("click", Element("button", text="Find", disabled=True), "disabled"),
        ("type", Element("input", type="password", aria_label="Your search"), "only text fields"),
        ("type", Element("input", name="card-number", aria_label="Search"), "password, card"),
        ("type", Element("input", autocomplete="cc-number", aria_label="Search"), "password, card"),
        ("type", Element("button", text="Find"), "only text fields"),
        ("close_popup", Element("button", text="No thanks"), "inside a dialog"),
    ],
)
def test_unsafe_actions_are_refused(kind, element, refused_because):
    reason = element_refusal(kind, element, site=SITE)
    assert reason is not None and refused_because in reason


@pytest.mark.parametrize(
    ("kind", "element"),
    [
        ("click", Element("button", type="submit", text="Find")),
        ("click", Element("a", text="Home", href=f"{SITE}/")),
        ("type", Element("input", type="search", aria_label="Search products")),
        ("type", Element("textarea", aria_label="Notes")),
        ("close_popup", Element("button", text="Keep browsing", in_dialog=True)),
    ],
)
def test_safe_actions_are_allowed(kind, element):
    assert element_refusal(kind, element, site=SITE) is None


def test_a_decision_must_name_a_listed_element_and_a_named_value():
    observation = Observation(url=f"{SITE}/", elements=[Element("input", aria_label="Search"), Element("button", text="Find")])
    goal = RecoveryGoal("search", {"product": "kettle"})
    assert to_fix_action(AgentDecision(action="click", element=9), observation, goal)[1] == "there is no element number 9."
    assert to_fix_action(AgentDecision(action="click", element=None), observation, goal)[0] is None
    _, why = to_fix_action(AgentDecision(action="type", element=1, value="kettle"), observation, goal)
    assert "not one of the values" in why  # the text itself is not a value name
    action, why = to_fix_action(AgentDecision(action="type", element=1, value="product"), observation, goal)
    assert why is None and action == FixAction("type", Target("input", aria_label="Search"), "product")
    assert to_fix_action(AgentDecision(action="wait"), observation, goal) == (FixAction("wait"), None)
    assert to_fix_action(AgentDecision(action="close_popup"), observation, goal) == (FixAction("close_popup"), None)


def test_field_contents_are_not_part_of_how_an_element_is_shown():
    shown = Element("input", type="search", aria_label="Search products").label()
    assert shown == 'input[search] "Search products"'
    assert site_of("https://in.bookmyshow.com/explore/x?y=1") == "https://in.bookmyshow.com"
    assert site_of("about:blank") is None and site_of(None) is None


# ---------------------------------------------------------------------------
# Refusals and caps (nothing on the page is touched)
# ---------------------------------------------------------------------------
async def test_recovery_is_refused_on_an_irreversible_step():
    page = FakePage([FIND])
    eng, fake = engine(AgentDecision(action="click", element=1))
    outcome = await eng.recover(Step("contact_details", irreversible=True), ctx(page), FAILED)
    assert not outcome.recovered and not outcome.attempted and "irreversible" in outcome.reason
    # Also when only the workflow knows the step is consequential.
    outcome = await eng.recover(Step("verify_booking"), ctx(page), FAILED, irreversible=True)
    assert not outcome.attempted and "irreversible" in outcome.reason
    assert fake.calls == [] and page.touched is False and page.clicked == 0


@pytest.mark.parametrize(
    "failure",
    [
        StepResult.failed("Galaxy 7:30 PM is sold out", data={"unavailable": True}),
        StepResult.failed("No store is configured", data={"recoverable": False}),
        StepResult.needs_input("Which theatre?"),
        StepResult.ok("fine"),
    ],
)
async def test_failures_a_page_cannot_fix_are_not_recovered(failure):
    page = FakePage([FIND])
    eng, fake = engine()
    outcome = await eng.recover(Step(), ctx(page), failure)
    assert not outcome.attempted and fake.calls == [] and page.touched is False


async def test_a_page_that_is_not_a_website_is_not_recovered():
    page = FakePage([FIND], url="about:blank")
    eng, fake = engine()
    outcome = await eng.recover(Step(), ctx(page), FAILED)
    assert not outcome.attempted and "not on a website" in outcome.reason


async def test_only_so_many_steps_per_run_are_repaired():
    eng, fake = engine(*[AgentDecision(action="give_up")] * 5, max_steps=2)
    for expected in (True, True, False):
        outcome = await eng.recover(Step(), ctx(FakePage([FIND])), FAILED)
        assert outcome.attempted is expected
    assert "already tried to repair 2 step(s)" in outcome.reason
    assert len(fake.calls) == 2


# ---------------------------------------------------------------------------
# Verification is done by code, never by the LLM
# ---------------------------------------------------------------------------
async def test_a_repair_counts_when_the_goal_check_turns_true():
    page = FakePage([FIND])
    eng, fake = engine(AgentDecision(action="click", element=1))
    step = Step(goal_before=False, goal_after=True)
    outcome = await eng.recover(step, ctx(page), FAILED)
    assert outcome.recovered and outcome.source == "llm" and outcome.result.success
    assert page.clicked == 1 and step.runs == 0  # confirmed by the goal check alone


async def test_a_goal_check_already_true_before_the_repair_is_not_trusted():
    page = FakePage([FIND])
    eng, fake = engine(AgentDecision(action="click", element=1), AgentDecision(action="give_up"))
    step = Step(goal_before=True, goal_after=True)  # cannot tell anything
    outcome = await eng.recover(step, ctx(page), FAILED)
    # The click had to be confirmed by rerunning the step, which still failed.
    assert not outcome.recovered and step.runs == 1


async def test_a_repair_without_a_goal_check_is_confirmed_by_rerunning_the_step():
    page = FakePage([FIND])
    eng, _ = engine(AgentDecision(action="click", element=1))
    step = Step(results=[StepResult.ok("searched")])  # goal_reached -> None
    outcome = await eng.recover(step, ctx(page), FAILED)
    assert outcome.recovered and step.runs == 1 and outcome.result.message == "searched"


async def test_typing_is_not_verified_until_the_next_action():
    page = FakePage([{"tag": "input", "aria_label": "Search"}, FIND])
    eng, fake = engine(
        AgentDecision(action="type", element=1, value="product"),
        AgentDecision(action="click", element=2),
    )
    step = Step(goal_before=False, goal_after=False)
    step.goal_states = [False, False, True]  # before, after typing, after the click
    step.goal_reached = _scripted(step.goal_states)
    outcome = await eng.recover(step, ctx(page), FAILED)
    assert outcome.recovered and page.typed == ["kettle"] and len(fake.calls) == 2
    assert "Actions so far:\n1. type" in fake.calls[1].user


def _scripted(states):
    async def check(context):
        return states.pop(0) if len(states) > 1 else states[0]

    return check


async def test_an_action_on_a_missing_or_duplicated_element_fails_and_is_reported():
    page = FakePage([FIND, FIND])  # two identical buttons: refuse to guess
    eng, fake = engine(AgentDecision(action="click", element=1), AgentDecision(action="give_up"))
    outcome = await eng.recover(Step(), ctx(page), FAILED)
    assert not outcome.recovered and page.clicked == 0
    assert "2 elements match; refusing to guess" in fake.calls[1].user


# ---------------------------------------------------------------------------
# The fix cache
# ---------------------------------------------------------------------------
async def test_a_verified_repair_is_cached_and_replayed_without_the_llm():
    store = FixStore("sqlite://")
    page = FakePage([FIND])
    eng, fake = engine(AgentDecision(action="click", element=1), store=store)
    assert (await eng.recover(Step(goal_before=False, goal_after=True), ctx(page), FAILED)).recovered
    (fix,) = store.fixes(SITE, "shop", "search_product")
    assert fix.actions == (FixAction("click", Target("button", type="submit", text="Find")),)

    again, fake_two = engine(store=store)
    outcome = await again.recover(Step(goal_before=False, goal_after=True), ctx(FakePage([FIND])), FAILED)
    assert outcome.recovered and outcome.source == "cache" and fake_two.calls == []
    assert store.fixes(SITE, "shop", "search_product")[0].uses == 2
    # Fixes are per site and per plugin.
    assert store.fixes("https://other.test", "shop", "search_product") == []
    assert store.fixes(SITE, "bookmyshow", "search_product") == []


async def test_a_failed_repair_is_not_cached():
    store = FixStore("sqlite://")
    eng, _ = engine(AgentDecision(action="click", element=1), AgentDecision(action="give_up"), store=store)
    await eng.recover(Step(), ctx(FakePage([FIND])), FAILED)
    assert store.all() == []


async def test_a_cached_repair_needing_a_value_the_step_lacks_is_skipped():
    store = FixStore("sqlite://")
    store.save(SITE, "shop", "search_product", [FixAction("type", Target("input"), "coupon")])
    eng, fake = engine(AgentDecision(action="give_up"), store=store)
    page = FakePage([{"tag": "input"}])
    await eng.recover(Step(), ctx(page), FAILED)
    assert page.typed == [] and len(fake.calls) == 1  # skipped, then the agent was asked
    assert len(store.all()) == 1  # kept: it may suit another request


def test_the_store_keeps_a_few_repairs_per_step_and_counts_repeats():
    store = FixStore("sqlite://")
    click = [FixAction("click", Target("button", text="Find"))]
    store.save(SITE, "shop", "s", click)
    assert store.save(SITE, "shop", "s", click).uses == 2
    for text in ("A", "B", "C"):
        store.save(SITE, "shop", "s", [FixAction("click", Target("button", text=text))])
    kept = [f.actions[0].target.text for f in store.fixes(SITE, "shop", "s")]
    assert len(kept) == 3 and "Find" not in kept
    store.discard(store.fixes(SITE, "shop", "s")[0].id)
    assert len(store.fixes(SITE, "shop", "s")) == 2


# ---------------------------------------------------------------------------
# Screenshots: sent with the page structure, to vision models only
# ---------------------------------------------------------------------------
async def test_the_screenshot_goes_to_the_llm_when_enabled():
    eng, fake = engine(AgentDecision(action="give_up"), screenshots=True)
    await eng.recover(Step(), ctx(FakePage([FIND])), FAILED)
    assert fake.calls[0].images == (b"\xff\xd8 fake jpeg",)
    assert '[1] button[submit] "Find"' in fake.calls[0].user  # the text view is always there


def test_images_are_sent_as_data_urls_only_when_given():
    assert _user_content("hi", ()) == "hi"
    parts = _user_content("hi", [b"\x89PNG...", b"\xff\xd8..."])
    assert parts[0] == {"type": "text", "text": "hi"}
    assert parts[1]["image_url"]["url"].startswith("data:image/png;base64,")
    assert parts[2]["image_url"]["url"].startswith("data:image/jpeg;base64,")


def test_only_vision_presets_send_images():
    from app.llm.factory import provider_config

    assert provider_config("gemini", api_key="k", model="m").vision is True
    assert provider_config("groq", api_key="k", model="m").vision is False


# ---------------------------------------------------------------------------
# The BookMyShow workflow never asks for recovery of irreversible steps
# ---------------------------------------------------------------------------
async def test_the_booking_workflow_does_not_recover_irreversible_steps():
    class FailingContactStep:
        name = "contact_details"
        irreversible = True

        async def execute(self, context):
            return StepResult.failed("form did not submit")

    stub = StubEngine(rerun=True)
    workflow = BookingWorkflow()
    workflow.recovery_engine_factory = lambda: stub
    workflow.clear_steps()
    workflow.add_step(FailingContactStep())
    request = BookingRequest(city="Chennai", movie="Starfall", show_date=date.today() + timedelta(days=1), ticket_count=2)
    approvals.approve("job-irreversible")
    try:
        context = WorkflowContext(
            plugin_context=None, page=FakePage(), session=object(),
            input_data={"booking_request": request, "request_id": "job-irreversible", "dry_run": False},
        )
        result = await workflow.execute(context)
    finally:
        approvals.revoke("job-irreversible")
    assert result.success is False and "form did not submit" in result.message
    assert stub.calls == []
