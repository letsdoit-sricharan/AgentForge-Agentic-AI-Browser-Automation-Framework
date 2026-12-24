"""M16: rate limits per user (and per address for sign-in)."""

from __future__ import annotations

import pytest

from app.auth import RateLimited, RateLimiter
from app.core.config import settings
from tests.security.conftest import headers

TODAY = "2026-12-24"


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def test_the_window_slides():
    clock = Clock()
    limiter = RateLimiter(clock)
    for _ in range(3):
        limiter.hit("k", 3)
    with pytest.raises(RateLimited) as refused:
        limiter.hit("k", 3)
    assert refused.value.retry_after == 60
    clock.now += 30
    with pytest.raises(RateLimited) as refused:
        limiter.hit("k", 3)
    assert refused.value.retry_after == 30
    limiter.hit("other", 3)  # keys are separate
    clock.now += 30.01
    limiter.hit("k", 3)  # the first three have left the window
    limiter.hit("k", 0)  # 0: no limit
    for _ in range(100):
        limiter.hit("free", 0)


def test_refused_requests_do_not_count():
    clock = Clock()
    limiter = RateLimiter(clock)
    limiter.hit("k", 1)
    for _ in range(5):  # refused 30 s later
        clock.now += 6
        with pytest.raises(RateLimited):
            limiter.hit("k", 1)
    clock.now += 30.01  # the one counted hit has left the window; the refused ones never entered
    limiter.hit("k", 1)


def test_starting_tasks_is_limited_per_user(anon, users, stub, monkeypatch):
    monkeypatch.setattr(settings, "RATE_LIMIT_TASKS_PER_MINUTE", 2)
    body = {"message": "I want to watch Dune in Mumbai", "today": TODAY}
    a, b = headers(users["asha"]), headers(users["ben"])
    assert [anon.post("/api/tasks", json=body, headers=a).status_code for _ in range(2)] == [202, 202]
    refused = anon.post("/api/tasks", json=body, headers=a)
    assert refused.status_code == 429 and int(refused.headers["retry-after"]) >= 1
    assert "Too many requests" in refused.json()["detail"]
    # Routing also calls the LLM: same limit. Reading is not limited by it.
    assert anon.post("/api/tasks/route", json={"message": "tickets"}, headers=a).status_code == 429
    assert anon.get("/api/plugins", headers=a).status_code == 200
    # Another user has their own count.
    assert anon.post("/api/tasks", json=body, headers=b).status_code == 202


def test_all_requests_are_limited_per_user(anon, users, monkeypatch):
    monkeypatch.setattr(settings, "RATE_LIMIT_PER_MINUTE", 3)
    a = headers(users["asha"])
    codes = [anon.get("/api/plugins", headers=a).status_code for _ in range(4)]
    assert codes == [200, 200, 200, 429]
    assert anon.get("/api/plugins", headers=headers(users["ben"])).status_code == 200


def test_one_request_counts_once(anon, users, monkeypatch):
    """The router's backstop and the route both ask for the user: one hit."""
    monkeypatch.setattr(settings, "RATE_LIMIT_PER_MINUTE", 2)
    a = headers(users["asha"])
    assert [anon.get("/api/metrics", headers=a).status_code for _ in range(3)] == [200, 200, 429]


def test_open_progress_streams_are_capped_per_user(anon, users, stub, monkeypatch):
    from app.api.endpoints import tasks

    monkeypatch.setattr(settings, "STREAMS_PER_USER", 1)
    a = headers(users["asha"])
    tid = anon.post("/api/tasks", json={"message": "I want to watch Dune in Mumbai", "today": TODAY}, headers=a).json()[
        "request_id"
    ]
    asha_id = anon.get("/api/auth/me", headers=a).json()["id"]
    held = tasks._claim_stream(asha_id)
    refused = anon.get(f"/api/tasks/{tid}/stream", headers=a)
    assert refused.status_code == 429 and "progress streams" in refused.json()["detail"]
    tasks._release_stream(asha_id, held)
    # A finished stream gives its place back.
    assert anon.get(f"/api/tasks/{tid}/stream", headers=a).status_code == 200
    assert anon.get(f"/api/tasks/{tid}/stream", headers=a).status_code == 200


def test_a_dropped_stream_claim_expires(monkeypatch):
    from fastapi import HTTPException

    from app.api.endpoints import tasks

    monkeypatch.setattr(settings, "STREAMS_PER_USER", 1)
    tasks._claim_stream("u-expire", now=1000.0)
    with pytest.raises(HTTPException):
        tasks._claim_stream("u-expire", now=1001.0)
    later = 1000.0 + tasks.STREAM_MAX_SECONDS + 61
    tasks._release_stream("u-expire", tasks._claim_stream("u-expire", now=later))


def test_sign_in_attempts_are_limited(anon, users, monkeypatch):
    monkeypatch.setattr(settings, "RATE_LIMIT_SIGNIN_PER_MINUTE", 3)
    wrong = {"token": "af_guess-guess-guess-guess-guess-guess"}
    assert [anon.post("/api/auth/login", json=wrong).status_code for _ in range(3)] == [401, 401, 401]
    assert anon.post("/api/auth/login", json=wrong).status_code == 429
    # Even the right token waits: guessing cannot go on.
    assert anon.post("/api/auth/login", json={"token": users["asha"]}).status_code == 429
