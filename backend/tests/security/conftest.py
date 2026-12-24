from __future__ import annotations

import pytest

from tests.conversation.doubles import StubExecutor


@pytest.fixture
def stub(monkeypatch):
    from app.api.endpoints import tasks

    executor = StubExecutor()
    monkeypatch.setattr(tasks, "execute_job_in_browser", executor)
    return executor


@pytest.fixture
def anon():
    """A client that is not signed in."""
    from fastapi.testclient import TestClient

    from app.main import app

    with TestClient(app) as client:
        yield client


@pytest.fixture
def users(user_store):
    """Two users and their tokens."""
    _, token_a = user_store.create("asha")
    _, token_b = user_store.create("ben")
    return {"asha": token_a, "ben": token_b}


def headers(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}
