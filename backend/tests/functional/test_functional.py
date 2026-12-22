"""
Functional tests for AgentForge.

These exercise real code paths end to end, but stay fully offline:
  * No request ever reaches in.bookmyshow.com (the booking background job is stubbed).
  * No OpenAI call is ever made (API key forced empty and the client factory blocked).
  * Browser tests run headless Chromium against local HTML files only.
"""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

STATIC_DIR = Path(__file__).resolve().parents[2] / "app" / "static"

VALID_BOOKING = {
    "city": "Mumbai",
    "movie": "Dune",
    "show_date": (date.today() + timedelta(days=1)).isoformat(),
    "ticket_count": 2,
}


# ---------------------------------------------------------------------------
# Safety fixtures
# ---------------------------------------------------------------------------
@pytest.fixture(autouse=True)
def block_llm(monkeypatch):
    """Guarantee no paid LLM call, even if a key exists in .env."""
    from app.core.config import settings
    from app.planner import llm_extractor

    monkeypatch.setattr(settings, "OPENAI_API_KEY", "", raising=False)

    def _blocked(self):
        raise ValueError("LLM client blocked in tests")

    monkeypatch.setattr(llm_extractor.LLMBookingExtractor, "_get_client", _blocked)


@pytest.fixture
def api(monkeypatch):
    """TestClient with the live-browser booking job replaced by a recorder."""
    from app.api.endpoints import bookings
    from app.jobs import JobState, get_job_store
    from app.main import app

    calls: list[tuple[str, object]] = []

    async def fake_run_job(request_id):
        store = get_job_store()
        calls.append((request_id, store.get(request_id)))
        store.transition(request_id, JobState.RUNNING)
        store.transition(
            request_id,
            JobState.COMPLETED,
            result={"success": True, "message": "stubbed", "data": {"seats": ["A1"]}},
        )

    monkeypatch.setattr(bookings, "_run_job", fake_run_job)
    with TestClient(app) as client:
        client.calls = calls
        yield client


# ---------------------------------------------------------------------------
# 1. HTTP API
# ---------------------------------------------------------------------------
class TestBookingAPI:
    def test_submit_valid_booking_is_queued(self, api):
        r = api.post("/api/bookings/", json=VALID_BOOKING)
        assert r.status_code == 202, r.text
        body = r.json()
        assert body["request_id"]
        assert body["status"].lower() == "queued"
        assert len(api.calls) == 1
        assert api.calls[0][1].input["movie"] == "Dune"

    def test_status_roundtrip_after_job(self, api):
        rid = api.post("/api/bookings/", json=VALID_BOOKING).json()["request_id"]
        r = api.get(f"/api/bookings/{rid}")
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["result"]["success"] is True
        assert body["result"]["data"] == {"seats": ["A1"]}

    def test_unknown_request_id_is_404(self, api):
        assert api.get("/api/bookings/does-not-exist").status_code == 404

    @pytest.mark.parametrize(
        "patch",
        [
            {"ticket_count": 0},
            {"ticket_count": 11},
            {"show_date": "not-a-date"},
            {"movie": None},
        ],
    )
    def test_invalid_booking_rejected(self, api, patch):
        payload = {**VALID_BOOKING, **patch}
        payload = {k: v for k, v in payload.items() if v is not None}
        r = api.post("/api/bookings/", json=payload)
        assert r.status_code == 422
        assert api.calls == [], "invalid input must never start a browser job"

    def test_events_for_unknown_id_is_empty_list(self, api):
        r = api.get("/api/bookings/nope/events")
        assert r.status_code == 200
        assert r.json() == []

    def test_demo_ui_is_served(self, api):
        r = api.get("/demo/")
        assert r.status_code == 200
        assert "<html" in r.text.lower()


# ---------------------------------------------------------------------------
# 2. Planner (natural-language -> structured booking), offline fallback
# ---------------------------------------------------------------------------
class TestPromptParsing:
    def test_parse_prompt_uses_offline_fallback(self, api):
        r = api.post(
            "/api/bookings/parse-prompt",
            json={"prompt": "Book 2 tickets for Dune in Mumbai tomorrow"},
        )
        assert r.status_code == 200, r.text
        b = r.json()["booking_input"]
        assert b["ticket_count"] == 2
        assert "mumbai" in b["city"].lower()
        assert "dune" in b["movie"].lower()
        assert b["show_date"] == (date.today() + timedelta(days=1)).isoformat()

    def test_quota_error_maps_to_402(self, api, monkeypatch):
        from app.planner import llm_extractor

        async def boom(self, prompt, reference_date=None):
            raise RuntimeError("Error code: 429 insufficient_quota")

        monkeypatch.setattr(llm_extractor.LLMBookingExtractor, "parse_prompt", boom)
        r = api.post("/api/bookings/parse-prompt", json={"prompt": "anything"})
        assert r.status_code == 402


# ---------------------------------------------------------------------------
# 3. Plugin system + workflow contract
# ---------------------------------------------------------------------------
class TestPluginAndWorkflow:
    def test_bookmyshow_plugin_is_discovered(self):
        from app.api.endpoints import bookings

        assert "bookmyshow" in bookings._orchestrator.get_available_plugins()

    def test_workflow_core_step_order(self):
        from app.plugins.bookmyshow.workflows.booking_workflow import BookingWorkflow

        names = [type(s).__name__ for s in BookingWorkflow()._steps] if hasattr(
            BookingWorkflow(), "_steps"
        ) else [type(s).__name__ for s in BookingWorkflow().steps]
        expected_prefix = [
            "OpenHomepageStep",
            "SelectCityStep",
            "SearchMovieStep",
            "SelectMovieStep",
            "ChooseDateStep",
            "ChooseTheatreStep",
            "ChooseShowStep",
            "ChooseSeatsStep",
        ]
        assert names[: len(expected_prefix)] == expected_prefix

    def test_workflow_stops_before_payment_as_documented(self):
        """The workflow's own docstring promises: no payment, no login, no UPI,
        no ticket download. This guards that safety contract."""
        from app.plugins.bookmyshow.workflows.booking_workflow import BookingWorkflow

        wf = BookingWorkflow()
        steps = getattr(wf, "_steps", None) or wf.steps
        names = {type(s).__name__ for s in steps}
        forbidden = {
            "GenerateQRPaymentStep",
            "MonitorPaymentStep",
            "InitiatePaymentStep",
            "SelectPaymentStep",
            "TicketRetrievalStep",
        }
        assert not (names & forbidden), f"payment steps registered: {sorted(names & forbidden)}"


# ---------------------------------------------------------------------------
# 4. Browser engine, real headless Chromium, local files only
# ---------------------------------------------------------------------------
FORM_HTML = """<!doctype html><html><head><title>AF Test</title></head><body>
<input id="name"><button id="go" onclick="document.getElementById('out').textContent='Hello '+document.getElementById('name').value">Go</button>
<div id="out"></div></body></html>"""


@pytest.fixture
async def page(tmp_path):
    from app.browser_engine.implementations.playwright.playwright_adapter import PlaywrightAdapter
    from app.browser_engine.implementations.playwright.playwright_browser import PlaywrightBrowser
    from app.browser_engine.models.browser_options import BrowserOptions

    browser = PlaywrightBrowser(PlaywrightAdapter())
    await browser.launch(BrowserOptions(headless=True))
    try:
        session = await browser.new_session()
        yield await session.new_page()
    finally:
        await browser.close()


class TestBrowserEngine:
    async def test_navigate_fill_click_read(self, page, tmp_path):
        f = tmp_path / "form.html"
        f.write_text(FORM_HTML, encoding="utf-8")
        await page.goto(f.as_uri())
        assert await page.title() == "AF Test"
        await page.locator("#name").fill("AgentForge")
        await page.locator("#go").click()
        assert (await page.locator("#out").text()).strip() == "Hello AgentForge"

    async def test_evaluate_javascript(self, page, tmp_path):
        f = tmp_path / "form.html"
        f.write_text(FORM_HTML, encoding="utf-8")
        await page.goto(f.as_uri())
        assert await page.evaluate("1 + 2") == 3

    async def test_local_mock_bms_page_loads(self, page):
        mock = STATIC_DIR / "mock_bms.html"
        if not mock.exists():
            pytest.skip("mock_bms.html not present")
        await page.goto(mock.as_uri())
        assert await page.title()
