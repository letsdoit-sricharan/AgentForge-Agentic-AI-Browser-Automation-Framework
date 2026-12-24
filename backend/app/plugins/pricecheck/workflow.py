"""
lookup_workflow: open the store, search, read the results. Read-only: there
is no irreversible step, and nothing is added to a cart.
"""

from __future__ import annotations

from app.core.config import settings
from app.plugin_framework.errors import BROWSER_ERRORS
from app.plugin_framework.safety import ensure_allowed
from app.plugin_framework.steps.step_result import StepResult
from app.plugin_framework.steps.workflow_step import WorkflowStep
from app.plugin_framework.workflow.workflow import Workflow
from app.plugin_framework.workflow.workflow_context import WorkflowContext
from app.plugin_framework.workflow.workflow_result import WorkflowResult
from app.plugins.pricecheck.models import PriceQuery
from app.plugins.pricecheck.store_page import StorePage




def _query(context: WorkflowContext) -> PriceQuery:
    query = context.input_data.get("price_query")
    if not isinstance(query, PriceQuery):
        raise TypeError("Expected PriceQuery in input_data['price_query']")
    return query


class OpenStoreStep(WorkflowStep):
    name = "open_store"

    async def execute(self, context: WorkflowContext) -> StepResult:
        url = settings.PRICECHECK_STORE_URL.strip()
        if not url:
            return StepResult.failed("No store is configured (set PRICECHECK_STORE_URL).")
        try:
            await StorePage(context.page).open(url)
        except BROWSER_ERRORS as exc:
            return StepResult.failed(f"The store did not load: {type(exc).__name__}", error=exc)
        return StepResult.ok("store open")


class SearchProductStep(WorkflowStep):
    name = "search_product"

    async def execute(self, context: WorkflowContext) -> StepResult:
        try:
            await StorePage(context.page).search(_query(context).product)
        except BROWSER_ERRORS as exc:
            return StepResult.failed(f"The search did not show results: {type(exc).__name__}", error=exc)
        return StepResult.ok("searched")


class ReadResultsStep(WorkflowStep):
    name = "read_results"

    async def execute(self, context: WorkflowContext) -> StepResult:
        read = await StorePage(context.page).read_results()
        if not read["listed"]:
            return StepResult.failed("The results page showed neither products nor 'no results'.")
        query = _query(context)
        found = read["items"]
        matches = [
            item for item in found
            if item["price"] is not None
            and (query.max_price is None or item["price"] <= query.max_price)
            and (item["in_stock"] or not query.in_stock_only)
        ]
        matches.sort(key=lambda item: item["price"])
        context.state["price_check"] = {"found": found, "matches": matches}
        return StepResult.ok(f"{len(matches)} of {len(found)} match", data={"matches": matches})


def summary(query: PriceQuery, found: list[dict], matches: list[dict]) -> str:
    if not found:
        return f"No products match '{query.product}'."
    if not matches:
        limits = []
        if query.max_price is not None:
            limits.append(f"at or under ₹{query.max_price:,.0f}")
        if query.in_stock_only:
            limits.append("in stock")
        return f"{len(found)} product(s) match '{query.product}', but none {' and '.join(limits)}."
    best = matches[0]
    stock = "in stock" if best["in_stock"] else "out of stock"
    return f"Cheapest match: {best['name']} at ₹{best['price']:,.0f} ({stock}); {len(matches)} match(es)."


class LookupWorkflow(Workflow):
    def __init__(self) -> None:
        super().__init__()
        for step in (OpenStoreStep(), SearchProductStep(), ReadResultsStep()):
            self.add_step(step)

    @property
    def name(self) -> str:
        return "lookup_workflow"

    async def execute(self, context: WorkflowContext) -> WorkflowResult:
        query = _query(context)
        for step in self.steps:
            ensure_allowed(step, context)
            result = await step.execute(context)
            if not result.success:
                return WorkflowResult(success=False, message=f"{step.name}: {result.message}")
        check = context.state["price_check"]
        return WorkflowResult(
            success=True,
            message=summary(query, check["found"], check["matches"]),
            data={
                "query": query.model_dump(),
                "found": check["found"],
                "matches": check["matches"],
                "cheapest": check["matches"][0] if check["matches"] else None,
            },
        )
