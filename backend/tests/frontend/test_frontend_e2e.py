"""M13 end to end, offline: the built React app in headless Chromium talks to
the real API, which drives the real workflows against the local fixture site.
No LLM, no network (the network guard refuses anything but loopback).

The app and the API share one local origin, as in production: requests to
/api go to the FastAPI app, everything else is the built app (frontend/dist).
Build it first:  cd frontend && npm run build

The commit is never approved: one run is a dry run (it stops at the safety
gate), the other stops at the approval dialog and is cancelled there.
"""

from __future__ import annotations

import asyncio
import os
import socket
import threading
import time
from pathlib import Path

import pytest
from playwright.async_api import expect

from app.core.config import settings
from app.auth import get_user_store
from tests.fixture_site import data

# The browser sends requests in parallel: each store gets its own SQLite file
# (see _db_url in backend/conftest.py).
pytestmark = pytest.mark.file_db

DIST = Path(__file__).resolve().parents[3] / "frontend" / "dist"
TIMEOUT_MS = 60_000


class _App:
    """/api and the lifespan go to the backend; any other path is the built app."""

    def __init__(self, api, dist: Path) -> None:
        from starlette.responses import FileResponse
        from starlette.staticfiles import StaticFiles

        self._api = api
        self._files = StaticFiles(directory=str(dist))
        self._index = FileResponse(dist / "index.html")

    async def __call__(self, scope, receive, send):
        if scope["type"] == "lifespan" or scope["path"].startswith("/api/"):
            return await self._api(scope, receive, send)
        path = (DIST / scope["path"].lstrip("/")).resolve()
        if scope["path"] != "/" and path.is_file() and DIST in path.parents:
            return await self._files(scope, receive, send)
        return await self._index(scope, receive, send)  # client-side routes


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def server(on_fixture_site):
    if not (DIST / "index.html").is_file():
        message = "frontend/dist is missing: run `npm run build` in frontend/ first"
        if os.environ.get("AGENTFORGE_REQUIRE_FRONTEND"):  # CI builds it: never skip there
            pytest.fail(message)
        pytest.skip(message)
    import uvicorn

    from app.main import app

    port = _free_port()
    # The plain asyncio loop, as on Windows: uvloop (Linux) is not needed here,
    # and it was loaded when CI crashed.
    config = uvicorn.Config(_App(app, DIST), host="127.0.0.1", port=port, log_level="warning", loop="asyncio")
    srv = uvicorn.Server(config)
    thread = threading.Thread(target=srv.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 20
    while not srv.started:
        assert time.monotonic() < deadline, "the test server did not start"
        time.sleep(0.05)
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        srv.should_exit = True
        thread.join(timeout=20)


async def _report_failure(page, tmp_path: Path) -> None:
    """A timeout alone does not say what the page showed: print it."""
    shot = tmp_path / "failure.png"
    try:
        await page.screenshot(path=str(shot), full_page=True)
        stage = await page.evaluate("document.querySelector('[data-testid=stage]')?.textContent ?? null")
        text = await page.inner_text("body", timeout=5_000)
    except Exception as exc:  # noqa: BLE001 (diagnostics must not hide the failure)
        print(f"[e2e] could not read the page: {exc}")
        return
    print(f"[e2e] url={page.url} stage={stage!r} screenshot={shot}")
    print("[e2e] page text (last 1500 chars):\n" + text[-1500:])


@pytest.fixture
async def browser_page(request, tmp_path):
    from playwright.async_api import async_playwright

    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=True)
        try:
            page = await browser.new_page()
            page.set_default_timeout(TIMEOUT_MS)
            yield page
            report = getattr(request.node, "rep_call", None)
            if report is not None and report.failed:
                await _report_failure(page, tmp_path)
        finally:
            await browser.close()


def test_every_store_is_a_file_here(job_store, task_store, user_store, watch_store, notification_store,
                                    preference_store, fix_store):
    """Guards the CI segfault fix: no store shares one in-memory connection."""
    for store in (job_store, task_store, user_store, watch_store, notification_store, preference_store, fix_store):
        assert store._engine.url.database, f"{type(store).__name__} is in memory"


async def _explore_to_options(page, base: str, on_fixture_site) -> None:
    """Request -> two answers -> the job explores -> option cards."""
    # The commit phase must only ever reach the local fixture site.
    assert settings.BOOKMYSHOW_BASE_URL == on_fixture_site.url
    assert on_fixture_site.url.startswith("http://127.0.0.1")

    movie = data.MOVIES[0].title
    await page.goto(base + "/")
    # Sign in (M16): the form, then the cookie carries the stream and screenshots.
    _, token = get_user_store().create("e2e")
    await page.get_by_label("Access token").fill(token)
    await page.get_by_role("button", name="Sign in").click()
    await page.get_by_role("button", name="Sign out").wait_for()
    await page.get_by_label("Your request").fill(f"I want to watch {movie} in Chennai")
    await page.get_by_role("button", name="Send").click()

    # The agent asks; the URL now names the task.
    await page.get_by_label("Your answer").wait_for()
    assert "/tasks/" in page.url
    await _expect_stage(page, "Needs your answer")
    await page.get_by_label("Your answer").fill("tomorrow")
    await page.get_by_role("button", name="Send").click()
    # The next question: the answer box is back once the server has replied.
    await expect(page.get_by_label("Your answer")).to_be_enabled()
    await _expect_stage(page, "Needs your answer")
    await page.get_by_label("Your answer").fill("2 tickets at Starlight around 7:30 pm")
    await page.get_by_role("button", name="Send").click()

    await _expect_stage(page, "Choose an option")
    # Live progress: the explore job's steps and a screenshot that loads.
    progress = page.get_by_role("region", name="Progress")
    await progress.get_by_text("collect options").wait_for()
    shot = page.get_by_role("img", name="Latest screenshot", exact=False)
    await shot.wait_for()
    await page.wait_for_function("img => img.complete && img.naturalWidth > 0", arg=await shot.element_handle())


async def _expect_stage(page, text: str) -> None:
    await page.wait_for_function(
        "text => document.querySelector('[data-testid=stage]')?.textContent === text", arg=text, timeout=TIMEOUT_MS
    )


async def _pick_executive_pair(page) -> None:
    theatre = data.theatre_by_code("STAR").name
    card = page.get_by_role("article", name=f"{theatre} 07:30 PM")
    await card.get_by_role("button", name="Choose seats").click()
    await card.get_by_role("group", name="Seats side by side").get_by_role("button", name="EXECUTIVE").first.click()


async def test_from_request_to_the_approval_dialog_then_cancel(server, browser_page, on_fixture_site, job_store, task_store):
    page = browser_page
    await _explore_to_options(page, server, on_fixture_site)

    await _pick_executive_pair(page)
    await page.get_by_role("checkbox", name="Dry run", exact=False).uncheck()
    assert "ask for your approval" in (await page.get_by_role("note").inner_text())
    on_fixture_site.requests.clear()
    await page.get_by_role("button", name="Continue with these seats").click()

    # The commit job stops before its first irreversible step and asks.
    dialog = page.get_by_role("dialog", name="Approve the next step?")
    await dialog.wait_for()
    await _expect_stage(page, "Needs your approval")
    text = await dialog.inner_text()
    assert "07:30 PM" in text and "contact_details" in text
    assert await dialog.get_by_role("button", name="Approve", exact=True).is_disabled()

    task_id = page.url.rsplit("/", 1)[1]
    task = task_store.require(task_id)
    commit = job_store.require(task.commit_job_id)
    assert (commit.state.value, commit.dry_run, commit.approved) == ("AWAITING_APPROVAL", False, False)
    assert commit.waiting_step == "contact_details"
    assert len(task.chosen["choice"]) == 2

    # Never approved: cancel from the dialog.
    await dialog.get_by_role("button", name="Cancel task").click()
    await _expect_stage(page, "Cancelled")
    await asyncio.sleep(0.2)
    assert job_store.require(task.commit_job_id).state.value == "CANCELLED"
    assert job_store.require(task.commit_job_id).approved is False


async def test_a_dry_run_choice_ends_before_contact_details(server, browser_page, on_fixture_site, job_store, task_store):
    page = browser_page
    await _explore_to_options(page, server, on_fixture_site)

    await _pick_executive_pair(page)
    assert await page.get_by_role("checkbox", name="Dry run", exact=False).is_checked()
    await page.get_by_role("button", name="Try these seats (dry run)").click()

    await _expect_stage(page, "Done")
    result = page.get_by_role("region", name="Result")
    assert "nothing was booked" in await result.inner_text()
    await page.get_by_role("region", name="Progress").get_by_text("choose seats").wait_for()
    # Each job has its screenshots, the last one taken at the safety gate.
    assert await page.get_by_role("img", name="Screenshot after end").count() == 2

    task = task_store.require(page.url.rsplit("/", 1)[1])
    commit = job_store.require(task.commit_job_id)
    assert commit.dry_run is True and commit.result["data"]["blocked_step"] == "contact_details"
