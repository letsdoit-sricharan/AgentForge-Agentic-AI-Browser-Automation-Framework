"""
lookup_workflow: open the store, search, read the results. Read-only: there
is no irreversible step, and nothing is added to a cart.
"""

from __future__ import annotations

import re
from difflib import SequenceMatcher

from app.core.config import settings
from app.plugin_framework.errors import BROWSER_ERRORS
from app.plugin_framework.safety import ensure_allowed
from app.plugin_framework.steps.recovery_goal import RecoveryGoal
from app.plugin_framework.steps.step_result import StepResult
from app.plugin_framework.steps.workflow_step import WorkflowStep
from app.plugin_framework.workflow.workflow import Workflow
from app.plugin_framework.workflow.workflow_context import WorkflowContext
from app.plugin_framework.workflow.workflow_result import WorkflowResult
from app.plugins.pricecheck.models import PriceQuery
from app.plugins.pricecheck.store_page import StorePage
from app.recovery import RecoveryEngine
from app.runtime.events.event_types import WorkflowEventType
from app.runtime.events.global_bus import global_bus
from app.runtime.events.workflow_event import WorkflowEvent

PLUGIN = "pricecheck"


def _query(context: WorkflowContext) -> PriceQuery:
    query = context.input_data.get("price_query")
    if not isinstance(query, PriceQuery):
        raise TypeError("Expected PriceQuery in input_data['price_query']")
    return query


class OpenStoreStep(WorkflowStep):
    name = "open_store"
    goal = "Open the store's home page so that its product search box is usable."

    async def execute(self, context: WorkflowContext) -> StepResult:
        url = settings.PRICECHECK_STORE_URL.strip()
        if not url:
            return StepResult.failed(
                "No store is configured (set PRICECHECK_STORE_URL).", data={"recoverable": False}
            )
        try:
            await StorePage(context.page).open(url)
        except BROWSER_ERRORS as exc:
            return StepResult.failed(f"The store did not load: {type(exc).__name__}", error=exc)
        return StepResult.ok("store open")


class SearchProductStep(WorkflowStep):
    name = "search_product"

    def recovery_goal(self, context: WorkflowContext) -> RecoveryGoal:
        return RecoveryGoal(
            "Search the store for the value 'product' and show the list of results "
            "(or the store's 'no results' message).",
            values={"product": _query(context).product},
        )

    async def goal_reached(self, context: WorkflowContext) -> bool | None:
        try:
            return await StorePage(context.page).showing_results_for(_query(context).product)
        except BROWSER_ERRORS:
            return False

    async def execute(self, context: WorkflowContext) -> StepResult:
        try:
            await StorePage(context.page).search(_query(context).product)
        except BROWSER_ERRORS as exc:
            return StepResult.failed(f"The search did not show results: {type(exc).__name__}", error=exc)
        return StepResult.ok("searched")


class ReadResultsStep(WorkflowStep):
    name = "read_results"
    goal = "Show the search results list so its products, prices and stock can be read."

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


def _close_word(word: str, name_words: list[str]) -> bool:
    return any(w.startswith(word) or SequenceMatcher(None, word, w).ratio() >= 0.8 for w in name_words)


async def closest_products(context: WorkflowContext, query: PriceQuery) -> dict | None:
    """No product for the words as typed (a typo?): search again leaving one
    word out at a time, and keep only products whose name has every typed
    word or one very close to it ("cabel" ~ "cable"). Read-only, like the
    lookup; None when nothing close is found."""
    words = re.findall(r"[a-z0-9]+", query.product.lower())
    if len(words) < 2:
        return None
    page = StorePage(context.page)
    for left_out in sorted(range(len(words)), key=lambda i: -len(words[i]))[:4]:
        shorter = " ".join(w for i, w in enumerate(words) if i != left_out)
        try:
            await page.search(shorter)
            read = await page.read_results()
        except BROWSER_ERRORS:
            return None
        found = [
            item for item in read["items"]
            if all(_close_word(w, re.findall(r"[a-z0-9]+", item["name"].lower())) for w in words)
        ]
        if found:
            matches = sorted(
                (item for item in found
                 if item["price"] is not None
                 and (query.max_price is None or item["price"] <= query.max_price)
                 and (item["in_stock"] or not query.in_stock_only)),
                key=lambda item: item["price"],
            )
            return {"found": found, "matches": matches}
    return None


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
        recovery = RecoveryEngine.for_job(PLUGIN)
        recoveries: list[dict] = []
        job_id = str(context.input_data.get("request_id") or "unknown")

        def emit(kind: WorkflowEventType, step: str | None = None, message: str | None = None) -> None:
            global_bus.publish(
                WorkflowEvent(
                    event_type=kind,
                    execution_id=job_id,
                    workflow_id=self.name,
                    source=self.name,
                    task_name=step,
                    payload={"message": message} if message else {},
                )
            )

        emit(WorkflowEventType.WORKFLOW_STARTED)
        for step in self.steps:
            ensure_allowed(step, context)
            emit(WorkflowEventType.TASK_STARTED, step.name)
            result = await step.execute(context)
            if not result.success:
                outcome = await recovery.recover(step, context, result)
                if outcome.attempted:
                    recoveries.append(outcome.to_dict())
                if outcome.recovered and outcome.result is not None:
                    result = outcome.result
            if not result.success:
                emit(WorkflowEventType.TASK_FAILED, step.name, result.message)
                emit(WorkflowEventType.WORKFLOW_FAILED, message=f"{step.name}: {result.message}")
                return WorkflowResult(
                    success=False,
                    message=f"{step.name}: {result.message}",
                    data={"recoveries": recoveries},
                )
            emit(WorkflowEventType.TASK_COMPLETED, step.name, result.message)
        check = context.state["price_check"]
        closest = None
        if not check["found"]:
            closest = await closest_products(context, query)
            if closest is not None:
                check = closest
        message = summary(query, check["found"], check["matches"])
        if closest is not None:
            message = f"Nothing is called '{query.product}'; closest names: {message}"
        emit(WorkflowEventType.WORKFLOW_COMPLETED, message=message)
        return WorkflowResult(
            success=True,
            message=message,
            data={
                "query": query.model_dump(),
                "found": check["found"],
                "matches": check["matches"],
                "cheapest": check["matches"][0] if check["matches"] else None,
                "closest_names": closest is not None,
                "recoveries": recoveries,
            },
        )
