"""M10: plugin manifests (checked against the real step flags) and routing
(LLM over a closed set of plugin names, keyword fallback)."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest
from pydantic import BaseModel

from app.llm import FakeLLMClient, LLMNotConfigured, LLMRateLimited, LLMUnavailable
from app.plugin_framework.steps.step_result import StepResult
from app.plugin_framework.steps.workflow_step import WorkflowStep
from app.plugin_framework.workflow.workflow import Workflow
from app.plugin_framework.workflow.workflow_result import WorkflowResult
from app.plugins.bookmyshow.plugin import BookMyShowPlugin
from app.plugins.exceptions import PluginValidationError
from app.plugins.interfaces.manifest import PluginManifest, WorkflowManifest, manifest_problems
from app.plugins.interfaces.plugin import Plugin
from app.plugins.interfaces.plugin_metadata import PluginMetadata
from app.plugins.manager.plugin_loader import PluginLoader
from app.plugins.pricecheck.plugin import PriceCheckPlugin
from app.routing import LLMRoute, PluginRouter

BACKEND = Path(__file__).resolve().parents[2]


# ---------------------------------------------------------------------------
# A throwaway plugin, defined only here
# ---------------------------------------------------------------------------
class EchoInput(BaseModel):
    text: str


class EchoStep(WorkflowStep):
    name = "echo"

    async def execute(self, context):
        return StepResult.ok("echoed")


class SendStep(WorkflowStep):
    name = "send"
    irreversible = True

    async def execute(self, context):
        return StepResult.ok("sent")


class EchoWorkflow(Workflow):
    def __init__(self, name="echo_workflow", steps=(EchoStep,)):
        super().__init__()
        self._name = name
        for step in steps:
            self.add_step(step())

    @property
    def name(self):
        return self._name

    async def execute(self, context):
        return WorkflowResult(success=True, message="echo", data={"echo": context.input_data["echo"]})


def echo_manifest(**changes) -> PluginManifest:
    base = dict(
        name="echo",
        description="Repeats a text back.",
        version="0.0.1",
        input_model=EchoInput,
        workflows=(WorkflowManifest("echo_workflow", "Echo the text."),),
        default_workflow="echo_workflow",
        build_input=lambda raw: {"echo": EchoInput.model_validate(raw).text},
        keywords=("echo", "repeat"),
        examples=("echo hello",),
    )
    base.update(changes)
    return PluginManifest(**base)


class EchoPlugin(Plugin):
    def __init__(self, manifest=None, workflows=None):
        self._manifest = manifest if manifest is not None else echo_manifest()
        self.workflows = workflows if workflows is not None else {"echo_workflow": EchoWorkflow()}

    @property
    def metadata(self):
        return PluginMetadata(name="echo", version="0.0.1", description="Echo", author="tests")

    @property
    def manifest(self):
        return self._manifest

    def initialize(self, context):
        pass

    async def execute(self, context):
        return await self.workflows["echo_workflow"].execute(context)

    def shutdown(self):
        pass


# ---------------------------------------------------------------------------
# Manifests
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("plugin", [BookMyShowPlugin(), PriceCheckPlugin()], ids=["bookmyshow", "pricecheck"])
def test_installed_plugins_have_valid_manifests(plugin):
    assert manifest_problems(plugin) == []


def test_bookmyshow_manifest_declares_its_payment_steps():
    manifest = BookMyShowPlugin().manifest
    assert manifest.workflow("explore_workflow").read_only
    assert manifest.workflow("commit_workflow").irreversible_steps == ("contact_details", "verify_booking")
    assert manifest.default_workflow == "explore_workflow"
    assert {"city", "movie", "show_date", "ticket_count"} <= set(manifest.input_schema()["properties"])


def test_pricecheck_is_read_only():
    manifest = PriceCheckPlugin().manifest
    assert all(w.read_only for w in manifest.workflows)
    assert manifest.input_schema()["required"] == ["product"]


@pytest.mark.parametrize(
    ("plugin", "problem"),
    [
        (EchoPlugin(workflows={"echo_workflow": EchoWorkflow(steps=(EchoStep, SendStep))}),
         "irreversible steps not declared: ['send']"),
        (EchoPlugin(manifest=echo_manifest(workflows=(WorkflowManifest("echo_workflow", "x", ("echo",)),))),
         "declares irreversible steps whose steps are not flagged: ['echo']"),
        (EchoPlugin(workflows={}), "does not have"),
        (EchoPlugin(workflows={"echo_workflow": EchoWorkflow(), "other": EchoWorkflow("other")}),
         "workflow 'other' is not in the manifest"),
        (EchoPlugin(manifest=echo_manifest(default_workflow="missing")), "default workflow 'missing'"),
        (EchoPlugin(manifest=echo_manifest(name="not-echo")), "differs from metadata name"),
        (EchoPlugin(manifest=echo_manifest(description=" ")), "no description"),
    ],
)
def test_manifest_problems_are_found(plugin, problem):
    assert any(problem in p for p in manifest_problems(plugin)), manifest_problems(plugin)


def test_an_irreversible_default_workflow_is_refused():
    workflows = {"echo_workflow": EchoWorkflow(steps=(EchoStep, SendStep))}
    manifest = echo_manifest(workflows=(WorkflowManifest("echo_workflow", "x", ("send",)),))
    assert manifest_problems(EchoPlugin(manifest=manifest, workflows=workflows)) == [
        "default workflow 'echo_workflow' is not read-only"
    ]


def test_the_loader_refuses_a_plugin_without_a_manifest():
    class Bare(EchoPlugin):
        @property
        def manifest(self):
            return None

    with pytest.raises(PluginValidationError, match="no PluginManifest"):
        PluginLoader()._validate_plugin(Bare(), "bare")


def test_the_loader_finds_both_plugins():
    assert {"bookmyshow", "pricecheck"} <= set(PluginLoader(BACKEND / "app" / "plugins").load_all_plugins())


def test_core_modules_name_no_plugin():
    core = [BACKEND / "app/api/plugin_runtime.py", BACKEND / "app/api/endpoints/tasks.py",
            *sorted((BACKEND / "app/routing").glob("*.py"))]
    for path in core:
        source = path.read_text(encoding="utf-8").lower()
        assert "bookmyshow" not in source and "pricecheck" not in source, path
        for node in ast.walk(ast.parse(source)):
            if isinstance(node, ast.ImportFrom) and node.module:
                assert not node.module.startswith("app.plugins.") or node.module.split(".")[2] in (
                    "interfaces", "manager", "registry", "exceptions", "models",
                ), (path, node.module)


# ---------------------------------------------------------------------------
# Routing
# ---------------------------------------------------------------------------
MANIFESTS = [BookMyShowPlugin().manifest, PriceCheckPlugin().manifest]


def keyword_router(manifests=MANIFESTS) -> PluginRouter:
    return PluginRouter(manifests, client=FakeLLMClient([LLMNotConfigured("none")] * 5))


ROUTING_TABLE = [
    ("Book 2 tickets for Dune in Mumbai tomorrow", "bookmyshow"),
    ("What time is Starfall showing in Chennai tonight?", "bookmyshow"),
    ("I want to watch Oppenheimer at PVR this weekend", "bookmyshow"),
    ("any IMAX screening of Interstellar in Pune?", "bookmyshow"),
    ("two seats for Leo, evening show", "bookmyshow"),
    ("How much does the Aurora electric kettle cost?", "pricecheck"),
    ("Find the cheapest USB-C cable", "pricecheck"),
    ("Is the Nimbus backpack in stock?", "pricecheck"),
    ("what's the price of a desk lamp", "pricecheck"),
    ("compare prices for laptop backpacks in the store", "pricecheck"),
    # Phrasings the live check showed keywords missing (M10 live run):
    ("Is Starfall playing anywhere in Chennai tonight?", "bookmyshow"),
    ("is the Nimbus backpack available?", "pricecheck"),
    ("what the Aurora kettle goes for these days", "pricecheck"),
    ("any deals on the Lumen desk lamp?", "pricecheck"),
    # ...without stealing movie requests:
    ("are seats available for Dune tonight?", "bookmyshow"),
    ("let's catch a movie tonight", "bookmyshow"),
    ("which theatres are screening Leo?", "bookmyshow"),
    # "bookings" alone (no movie word) once matched nothing offline:
    ("are bookings open for Dune in Mumbai?", "bookmyshow"),
    ("tell me when booking opens for Leo", "bookmyshow"),
]


@pytest.mark.parametrize(("message", "plugin"), ROUTING_TABLE, ids=[m[:40] for m, _ in ROUTING_TABLE])
async def test_keyword_routing_table(message, plugin):
    decision = await keyword_router().route(message)
    assert (decision.outcome, decision.plugin, decision.source) == ("routed", plugin, "keywords")


@pytest.mark.parametrize("message", ["Book me a flight to Delhi", "what's the weather today", "hello"])
async def test_unknown_requests_get_i_cant_do_that_yet(message):
    decision = await keyword_router().route(message)
    assert decision.outcome == "unsupported"
    assert decision.plugin is None
    assert decision.reply.startswith("I can't do that yet.")
    assert "bookmyshow:" in decision.reply and "pricecheck:" in decision.reply


async def test_an_equal_match_asks_which():
    decision = await keyword_router().route("ticket price")  # one keyword each
    assert decision.outcome == "ambiguous"
    assert decision.candidates == ["bookmyshow", "pricecheck"]
    assert decision.reply.startswith("Which do you want:")


async def test_the_llm_choice_is_used_and_sees_every_manifest():
    fake = FakeLLMClient([LLMRoute(plugin="pricecheck", reason="asks for a price")])
    decision = await PluginRouter(MANIFESTS, client=fake).route("is the kettle cheaper anywhere?")
    assert (decision.outcome, decision.plugin, decision.source) == ("routed", "pricecheck", "llm")
    system = fake.calls[0].system
    assert "- bookmyshow:" in system and "- pricecheck:" in system
    assert "Find the cheapest USB-C cable under 500 rupees" in system  # examples go to the LLM


async def test_the_llm_can_say_no_plugin_fits():
    fake = FakeLLMClient([LLMRoute(plugin=None, reason="flights are not supported")])
    decision = await PluginRouter(MANIFESTS, client=fake).route("Book me a flight with movie tickets on board")
    assert (decision.outcome, decision.source) == ("unsupported", "llm")
    assert decision.reply.startswith("I can't do that yet.")


async def test_an_llm_answer_outside_the_list_falls_back_to_keywords():
    fake = FakeLLMClient([LLMRoute(plugin="flights", reason="made up")])
    decision = await PluginRouter(MANIFESTS, client=fake).route("Book 2 movie tickets")
    assert (decision.plugin, decision.source) == ("bookmyshow", "keywords")


@pytest.mark.parametrize("failure", [LLMRateLimited("limit"), LLMUnavailable("down")])
async def test_an_llm_failure_falls_back_to_keywords(failure):
    decision = await PluginRouter(MANIFESTS, client=FakeLLMClient([failure])).route("price of the kettle")
    assert (decision.plugin, decision.source) == ("pricecheck", "keywords")


async def test_a_new_plugin_is_routable_from_its_manifest_alone():
    decision = await keyword_router([*MANIFESTS, echo_manifest()]).route("please repeat this")
    assert decision.plugin == "echo"


async def test_no_plugins_installed():
    decision = await keyword_router([]).route("anything")
    assert decision.outcome == "unsupported"
    assert "no plugins are installed" in decision.reply
