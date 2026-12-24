"""M10: the second plugin runs end to end against its own fixture shop
through the plugin-agnostic task API and executor (no network), and a plugin
defined only in a test runs through the same core unchanged."""

from __future__ import annotations

import pytest

from app.core.config import settings
from app.plugins.pricecheck.models import PriceQuery
from app.plugins.pricecheck.store_page import parse_price
from app.plugins.pricecheck.workflow import summary
from tests.fixture_shop import FixtureShop


@pytest.fixture(scope="module")
def shop():
    with FixtureShop() as running:
        yield running


@pytest.fixture
def on_shop(shop, monkeypatch):
    monkeypatch.setattr(settings, "PRICECHECK_STORE_URL", shop.url)
    monkeypatch.setattr(settings, "HEADLESS", True)
    shop.requests.clear()
    return shop


@pytest.fixture
def api():
    from fastapi.testclient import TestClient

    from tests.auth import bearer

    from app.main import app

    with TestClient(app, headers=bearer()) as client:
        yield client


def run_task(api, plugin, task_input):
    """POST /api/tasks; the TestClient runs the background job before returning."""
    submitted = api.post("/api/tasks", json={"plugin": plugin, "input": task_input})
    assert submitted.status_code == 202, submitted.text
    body = submitted.json()
    task = api.get(f"/api/tasks/{body['request_id']}")
    assert task.status_code == 200
    return body, task.json()


# ---------------------------------------------------------------------------
# Unit
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(("text", "value"), [("₹1,299", 1299.0), ("Rs. 349", 349.0), ("", None), ("free", None)])
def test_parse_price(text, value):
    assert parse_price(text) == value


def test_summary_says_why_nothing_matched():
    query = PriceQuery(product="kettle", max_price=1000, in_stock_only=True)
    found = [{"name": "Aurora Electric Kettle 1.5L", "price": 1299.0, "in_stock": True}]
    assert summary(query, found, []) == "1 product(s) match 'kettle', but none at or under ₹1,000 and in stock."
    assert summary(PriceQuery(product="toaster"), [], []) == "No products match 'toaster'."


# ---------------------------------------------------------------------------
# End to end: API -> job -> browser -> fixture shop
# ---------------------------------------------------------------------------
def test_a_price_check_runs_end_to_end(api, on_shop, job_store):
    submitted, task = run_task(api, "pricecheck", {"product": "usb-c cable"})
    assert submitted["workflow"] == "lookup_workflow"
    assert task["state"] == "COMPLETED", task
    data = task["result"]["data"]
    assert [m["sku"] for m in data["matches"]] == ["FM-3001", "FM-3002"]  # cheapest first
    assert data["cheapest"] == {"sku": "FM-3001", "name": "Volt USB-C Cable 1m", "price": 349.0, "in_stock": True}
    # Read-only: the store saw only the home page and one search.
    assert on_shop.requests == ["/", "/search?q=usb-c+cable"]
    assert job_store.get(submitted["explore_job_id"]).dry_run is True


def test_limits_filter_and_are_explained(api, on_shop):
    _, task = run_task(api, "pricecheck", {"product": "kettle", "max_price": 1400, "in_stock_only": True})
    data = task["result"]["data"]
    assert [m["sku"] for m in data["matches"]] == ["FM-1001"]
    _, none = run_task(api, "pricecheck", {"product": "kettle", "max_price": 1000})
    assert none["state"] == "COMPLETED"
    assert none["result"]["data"]["matches"] == []


def test_no_results_is_an_answer_not_a_failure(api, on_shop):
    _, task = run_task(api, "pricecheck", {"product": "toaster"})
    assert task["state"] == "COMPLETED"
    assert task["result"]["data"]["found"] == []


def test_without_a_configured_store_the_task_fails_clearly(api, monkeypatch):
    monkeypatch.setattr(settings, "PRICECHECK_STORE_URL", "")
    monkeypatch.setattr(settings, "HEADLESS", True)
    _, task = run_task(api, "pricecheck", {"product": "kettle"})
    assert task["state"] == "FAILED"
    assert any("No store is configured" in e for e in task["errors"]), task


def test_task_input_is_validated_by_the_plugins_own_schema(api):
    response = api.post("/api/tasks", json={"plugin": "pricecheck", "input": {"product": "x", "max_price": -1}})
    assert response.status_code == 422
    fields = {tuple(e["loc"]) for e in response.json()["detail"]}
    assert fields == {("product",), ("max_price",)}
    assert api.post("/api/tasks", json={"plugin": "flights", "input": {}}).status_code == 404
    assert api.get("/api/tasks/missing").status_code == 404


def test_plugins_endpoint_lists_manifests_and_no_mock_plugins(api):
    plugins = {p["name"]: p for p in api.get("/api/plugins").json()}
    assert set(plugins) == {"bookmyshow", "pricecheck"}
    assert plugins["pricecheck"]["workflows"][0]["read_only"] is True
    assert plugins["bookmyshow"]["default_workflow"] == "explore_workflow"
    assert "properties" in plugins["bookmyshow"]["input_schema"]
    assert len(api.get("/api/plugins").json()) == 2


def test_route_endpoint(api):
    routed = api.post("/api/tasks/route", json={"message": "how much is the Lumen desk lamp?"}).json()
    assert (routed["outcome"], routed["plugin"], routed["workflow"]) == ("routed", "pricecheck", "lookup_workflow")
    assert routed["input_schema"]["required"] == ["product"]
    unknown = api.post("/api/tasks/route", json={"message": "book a cab to the airport"}).json()
    assert unknown["outcome"] == "unsupported"
    assert unknown["reply"].startswith("I can't do that yet.")


# ---------------------------------------------------------------------------
# A plugin the core has never seen
# ---------------------------------------------------------------------------
def test_a_new_plugin_runs_through_the_unchanged_core(api, monkeypatch):
    from app.api import plugin_runtime
    from app.plugins.manager.plugin_manager import PluginManager
    from app.plugins.registry.plugin_registry import PluginRegistry
    from app.runtime.orchestrator.execution_orchestrator import ExecutionOrchestrator
    from tests.plugins.test_manifests_and_routing import EchoPlugin

    registry = PluginRegistry()
    manager = PluginManager(registry=registry)
    registry.register(EchoPlugin())
    registry.get_state("echo").mark_loaded()
    monkeypatch.setattr(plugin_runtime, "plugin_manager", manager)
    monkeypatch.setattr(plugin_runtime, "orchestrator", ExecutionOrchestrator(manager))
    monkeypatch.setattr(settings, "HEADLESS", True)

    assert [p["name"] for p in api.get("/api/plugins").json()] == ["echo"]
    assert api.post("/api/tasks/route", json={"message": "repeat after me"}).json()["plugin"] == "echo"
    _, task = run_task(api, "echo", {"text": "hello"})
    assert task["state"] == "COMPLETED", task
    assert task["result"]["data"] == {"echo": "hello"}
