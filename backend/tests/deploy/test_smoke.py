"""M17: the deployment smoke test (scripts/smoke_test.py), run against the app in-process."""

from __future__ import annotations

import importlib.util
import sys
from contextlib import contextmanager
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.core.config import settings
from tests.conversation.doubles import StubExecutor

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "smoke_test.py"
spec = importlib.util.spec_from_file_location("smoke_test", SCRIPT)
smoke = importlib.util.module_from_spec(spec)
sys.modules.setdefault("smoke_test", smoke)
spec.loader.exec_module(smoke)

MESSAGE = "I want to watch Dune in Mumbai tomorrow, 2 tickets"


@pytest.fixture
def client():
    from app.main import app

    with TestClient(app) as c:
        yield c


@pytest.fixture
def token(user_store):
    return user_store.create("smoke")[1]


@pytest.fixture
def stub(monkeypatch):
    from app.api.endpoints import tasks

    executor = StubExecutor()
    monkeypatch.setattr(tasks, "execute_job_in_browser", executor)
    return executor


def failed(checks) -> list[str]:
    return [c.name for c in checks if not c.ok]


def test_every_check_passes_on_a_healthy_api(client, token):
    checks = smoke.run_checks(client, token, web=False)
    assert failed(checks) == []
    assert {c.name for c in checks} >= {
        "health", "ready (database and worker)", "refuses requests without a token",
        "accepts the token", "plugins", "metrics",
    }


def test_a_wrong_token_fails(client, token):
    assert failed(smoke.run_checks(client, "af_not-a-real-token", web=False)) == [
        "accepts the token", "plugins", "metrics",
    ]


def test_a_missing_worker_fails(client, token, monkeypatch):
    monkeypatch.setattr(settings, "JOBS_RUNNER", "worker")
    assert failed(smoke.run_checks(client, token, web=False)) == ["ready (database and worker)"]


def test_web_checks_need_the_app_page_and_headers(client, token):
    # The API itself serves neither; the web container (Caddy) serves both.
    assert failed(smoke.run_checks(client, token, web=True)) == ["app page", "security headers"]


def test_an_unreachable_server_fails_without_raising(token):
    import httpx

    def refuse(request):
        raise httpx.ConnectError("connection refused", request=request)

    with httpx.Client(base_url="http://agentforge.invalid", transport=httpx.MockTransport(refuse)) as c:
        checks = smoke.run_checks(c, token, web=False)
    assert checks and not any(c.ok for c in checks)


def test_task_check_passes_when_the_job_ran(client, token, stub):
    checks = smoke.task_checks(client, token, MESSAGE, timeout=5, sleep=lambda s: None)
    assert failed(checks) == []
    assert stub.calls  # the job really ran


def test_task_check_fails_when_the_job_failed(client, token, monkeypatch):
    from app.api.endpoints import tasks

    monkeypatch.setattr(tasks, "execute_job_in_browser", StubExecutor(explore_error="site down"))
    checks = smoke.task_checks(client, token, MESSAGE, timeout=5, sleep=lambda s: None)
    assert failed(checks) == ["task: the worker ran the job"]


def test_task_check_fails_when_nothing_runs_the_job(client, token, stub, monkeypatch):
    monkeypatch.setattr(settings, "JOBS_RUNNER", "worker")  # and no worker
    checks = smoke.task_checks(client, token, MESSAGE, timeout=0.2, sleep=lambda s: None)
    assert failed(checks) == ["task: the worker ran the job"]
    assert stub.calls == []


@contextmanager
def _same(client):
    yield client


def test_main_reports_and_never_prints_the_token(client, token, monkeypatch, capsys):
    monkeypatch.setattr(smoke, "make_client", lambda url: _same(client))
    monkeypatch.setenv("AGENTFORGE_TOKEN", token)
    assert smoke.main(["http://agentforge.test", "--api-only"]) == 0
    out = capsys.readouterr()
    assert "checks passed" in out.out
    assert token not in out.out + out.err


def test_main_fails_on_a_failed_check(client, monkeypatch, capsys):
    monkeypatch.setattr(smoke, "make_client", lambda url: _same(client))
    monkeypatch.setenv("AGENTFORGE_TOKEN", "af_wrong")
    assert smoke.main(["http://agentforge.test", "--api-only"]) == 1
    assert "FAIL  accepts the token" in capsys.readouterr().out


def test_main_needs_a_token(monkeypatch, capsys):
    monkeypatch.delenv("AGENTFORGE_TOKEN", raising=False)
    assert smoke.main(["http://agentforge.test"]) == 2


def test_a_server_that_needs_no_token_fails(token):
    """Everything answers 200, with or without a token: the check must notice."""
    import httpx

    def open_server(request):
        bodies = {
            "/health": {"status": "healthy", "environment": "development"},
            "/health/ready": {"status": "ready", "database": "ok", "worker": "ok"},
            "/api/plugins": [{"id": "bookmyshow"}, {"id": "pricecheck"}],
        }
        return httpx.Response(200, json=bodies.get(request.url.path, {}))

    with httpx.Client(base_url="http://agentforge.test", transport=httpx.MockTransport(open_server)) as c:
        assert failed(smoke.run_checks(c, token, web=False)) == ["refuses requests without a token"]
