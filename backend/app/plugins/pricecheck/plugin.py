"""
The price-check plugin: a second, deliberately small plugin that proves the
core is not BookMyShow-shaped (M10). It has its own input, its own read-only
workflow and its own site; nothing in the core refers to it.
"""

from __future__ import annotations

from typing import Any

from app.plugin_framework.workflow.workflow_context import WorkflowContext
from app.plugins.interfaces.manifest import PluginManifest, WorkflowManifest
from app.plugins.interfaces.plugin import Plugin
from app.plugins.interfaces.plugin_context import PluginContext
from app.plugins.interfaces.plugin_metadata import PluginMetadata
from app.plugins.pricecheck.conversation import CONVERSATION
from app.plugins.pricecheck.models import PriceQuery
from app.plugins.pricecheck.workflow import LookupWorkflow

METADATA = PluginMetadata(
    name="pricecheck",
    version="0.1.0",
    description="Looks up a product's price and stock in a store.",
    author="AgentForge",
    capabilities=("price_lookup",),
)


def build_input(job_input: dict[str, Any]) -> dict[str, Any]:
    return {"price_query": PriceQuery.model_validate(job_input)}


MANIFEST = PluginManifest(
    name=METADATA.name,
    description="Looks up the price and stock of a product in a store. Read-only: it never buys anything.",
    version=METADATA.version,
    input_model=PriceQuery,
    workflows=(WorkflowManifest("lookup_workflow", "Search the store and report matching products by price."),),
    default_workflow="lookup_workflow",
    build_input=build_input,
    keywords=(
        "price", "prices", "cost", "costs", "cheapest", "cheaper", "cheap", "stock", "product",
        "products", "shop", "store", "how much", "available", "availability", "in stock",
        "sells", "selling", "retail", "deal", "deals", "discount", "goes for", "going for",
    ),
    examples=(
        "How much does the Aurora electric kettle cost?",
        "Find the cheapest USB-C cable under 500 rupees",
        "Is the Nimbus backpack in stock?",
    ),
    conversation=CONVERSATION,
)


class PriceCheckPlugin(Plugin):
    def __init__(self) -> None:
        self._context: PluginContext | None = None
        lookup = LookupWorkflow()
        self.workflows = {lookup.name: lookup}

    @property
    def metadata(self) -> PluginMetadata:
        return METADATA

    @property
    def manifest(self) -> PluginManifest:
        return MANIFEST

    def initialize(self, context: PluginContext) -> None:
        self._context = context

    async def execute(self, context: WorkflowContext):
        return await self.workflows["lookup_workflow"].execute(context)

    def shutdown(self) -> None:
        self._context = None
