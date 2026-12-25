"""Smoke test for a deployed AgentForge (M17).

    AGENTFORGE_TOKEN=<access token> python scripts/smoke_test.py https://agentforge.example.com

Checks, without changing anything:
  - /health answers and /health/ready says the database and the worker are up;
  - the app page is served, with the security headers (skip: --api-only);
  - the API refuses requests without a token and accepts the given one;
  - the plugins and metrics answer; the API docs are hidden in production.

``--task "<message>"`` also starts a task and waits until the worker has run
its first job. That job is an explore job: dry run, it never books or pays,
but it DOES open the real site, so use it only when that is intended.

The token is read from AGENTFORGE_TOKEN (never from the command line, which
other users of the machine and CI logs can see) and never printed.
Exit status: 0 if every check passed, 1 otherwise.
"""

from __future__ import annotations

import argparse
import os
import sys
import time
from dataclasses import dataclass
from typing import Callable

import httpx

EXPECTED_PLUGINS = {"bookmyshow", "pricecheck"}
WAITING = {"QUEUED", "RUNNING"}


@dataclass
class Check:
    name: str
    ok: bool
    detail: str = ""


def run_checks(
    client: httpx.Client,
    token: str,
    *,
    web: bool = True,
    task: str | None = None,
    task_timeout: float = 180.0,
    sleep: Callable[[float], None] = time.sleep,
) -> list[Check]:
    checks: list[Check] = []

    def check(name: str, ok: bool, detail: str = "") -> bool:
        checks.append(Check(name, bool(ok), detail))
        return bool(ok)

    def get(path: str, **kwargs) -> httpx.Response | None:
        try:
            return client.get(path, **kwargs)
        except httpx.HTTPError as exc:
            check(f"GET {path}", False, f"{type(exc).__name__}: {exc}")
            return None

    auth = {"Authorization": f"Bearer {token}"}

    r = get("/health")
    environment = ""
    if r is not None:
        environment = (r.json().get("environment") if r.status_code == 200 else "") or ""
        check("health", r.status_code == 200, f"HTTP {r.status_code}")

    r = get("/health/ready")
    if r is not None:
        body = r.json() if r.headers.get("content-type", "").startswith("application/json") else {}
        check("ready (database and worker)", r.status_code == 200,
              f"HTTP {r.status_code}: database={body.get('database')} worker={body.get('worker')}")

    if web:
        r = get("/")
        if r is not None:
            check("app page", r.status_code == 200 and '<div id="root">' in r.text, f"HTTP {r.status_code}")
            check("security headers", r.headers.get("x-content-type-options") == "nosniff"
                  and r.headers.get("x-frame-options") == "DENY",
                  "X-Content-Type-Options and X-Frame-Options")

    r = get("/api/plugins")
    if r is not None:
        check("refuses requests without a token", r.status_code == 401, f"HTTP {r.status_code}")

    r = get("/api/auth/me", headers=auth)
    if r is not None:
        check("accepts the token", r.status_code == 200, f"HTTP {r.status_code}")

    r = get("/api/plugins", headers=auth)
    if r is not None:
        ids = {p.get("id") for p in r.json()} if r.status_code == 200 else set()
        check("plugins", EXPECTED_PLUGINS <= ids, f"HTTP {r.status_code}: {sorted(ids)}")

    r = get("/api/metrics", headers=auth)
    if r is not None:
        check("metrics", r.status_code == 200, f"HTTP {r.status_code}")

    if environment == "production":
        r = get("/api/docs")
        if r is not None:
            check("API docs hidden in production", r.status_code == 404, f"HTTP {r.status_code}")

    if task:
        checks += task_checks(client, token, task, task_timeout, sleep)
    return checks


def task_checks(
    client: httpx.Client, token: str, message: str, timeout: float = 180.0,
    sleep: Callable[[float], None] = time.sleep,
) -> list[Check]:
    """Start a task and wait for the worker to run its first job (opens the real site)."""
    checks: list[Check] = []

    def check(name: str, ok: bool, detail: str = "") -> bool:
        checks.append(Check(name, bool(ok), detail))
        return bool(ok)

    auth = {"Authorization": f"Bearer {token}"}
    _task_flow(client, auth, message, timeout, sleep, check)
    return checks


def _task_flow(client, auth, message, timeout, sleep, check) -> None:
    try:
        r = client.post("/api/tasks", json={"message": message}, headers=auth)
    except httpx.HTTPError as exc:
        check("task: start", False, f"{type(exc).__name__}: {exc}")
        return
    if not check("task: start", r.status_code == 202, f"HTTP {r.status_code}"):
        return
    view = r.json()
    if not view.get("job"):
        check("task: a job was queued", False, f"stage={view.get('stage')}: {view.get('reply')}")
        return
    request_id = view["request_id"]
    deadline = time.monotonic() + timeout
    while view.get("state") in WAITING and time.monotonic() < deadline:
        sleep(2.0)
        view = client.get(f"/api/tasks/{request_id}", headers=auth).json()
    state = view.get("state")
    check("task: the worker ran the job", state not in WAITING and state != "FAILED",
          f"job {state}; stage {view.get('stage')}")
    try:
        client.post(f"/api/tasks/{request_id}/cancel", headers=auth)
    except httpx.HTTPError:
        pass


def make_client(url: str) -> httpx.Client:
    return httpx.Client(base_url=url.rstrip("/"), timeout=15.0, follow_redirects=False)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("url", help="Where the app is served, e.g. https://agentforge.example.com")
    parser.add_argument("--api-only", action="store_true", help="The URL is the API, not the web container.")
    parser.add_argument("--task", help="Also start a task with this message (opens the real site).")
    parser.add_argument("--task-timeout", type=float, default=180.0)
    parser.add_argument("--retry-seconds", type=float, default=0.0,
                        help="Keep retrying until every check passes or this many seconds pass.")
    args = parser.parse_args(argv)

    token = os.environ.get("AGENTFORGE_TOKEN", "").strip()
    if not token:
        print("Set AGENTFORGE_TOKEN to a user's access token.", file=sys.stderr)
        return 2

    deadline = time.monotonic() + args.retry_seconds
    with make_client(args.url) as client:
        while True:
            checks = run_checks(client, token, web=not args.api_only)
            if all(c.ok for c in checks) or time.monotonic() >= deadline:
                break
            time.sleep(3.0)
        if args.task and all(c.ok for c in checks):
            checks += task_checks(client, token, args.task, args.task_timeout)
    for c in checks:
        print(f"{'PASS' if c.ok else 'FAIL'}  {c.name}" + (f"  ({c.detail})" if c.detail else ""))
    failed = [c for c in checks if not c.ok]
    print(f"\n{len(checks) - len(failed)}/{len(checks)} checks passed.")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
