"""M16: no API route answers without a valid user; sign-in, cookies, users."""

from __future__ import annotations

import re

import pytest
from app.auth import COOKIE_NAME, CLIENT_HEADER
from tests.security.conftest import headers

PUBLIC = {("POST", "/api/auth/login"), ("POST", "/api/auth/logout")}


def _api_routes():
    """Every API route, from the app's own OpenAPI description (FastAPI
    resolves included routers lazily, so ``app.routes`` does not list them)."""
    from app.main import app

    for path, operations in app.openapi()["paths"].items():
        if path.startswith("/api"):
            for method in operations:
                yield method.upper(), path


def test_the_api_has_the_routes_this_test_expects():
    found = set(_api_routes())
    assert ("POST", "/api/tasks") in found and ("GET", "/api/tasks/{request_id}/stream") in found
    assert ("GET", "/api/metrics") in found and ("GET", "/api/plugins") in found
    # Removed in M16: they listed every user's executions.
    assert not any(path.startswith(("/api/executions", "/api/dashboard")) for _, path in found)


@pytest.mark.parametrize("method,path", sorted(set(_api_routes()) - PUBLIC))
def test_every_route_refuses_a_request_without_a_token(anon, method, path):
    url = re.sub(r"\{[^}]+\}", "1", path)
    response = anon.request(method, url, json={})
    assert response.status_code == 401, (method, path, response.text)
    assert response.headers["www-authenticate"] == "Bearer"


@pytest.mark.parametrize(
    "authorization",
    ["Bearer af_not-a-real-token-at-all-00000000000", "Bearer ", "Basic YXNoYTpwdw==", "af_token-without-scheme", "Bearer x" * 50],
)
def test_a_bad_token_or_header_is_refused(anon, users, authorization):
    response = anon.get("/api/plugins", headers={"Authorization": authorization})
    assert response.status_code == 401


def test_a_valid_token_is_accepted_and_names_the_user(anon, users):
    response = anon.get("/api/auth/me", headers=headers(users["asha"]))
    assert response.status_code == 200 and response.json()["name"] == "asha"
    assert anon.get("/api/plugins", headers=headers(users["asha"])).status_code == 200


def test_a_disabled_user_and_a_replaced_token_stop_working(anon, users, user_store):
    user_store.set_disabled("asha", True)
    assert anon.get("/api/auth/me", headers=headers(users["asha"])).status_code == 401
    user_store.set_disabled("asha", False)
    assert anon.get("/api/auth/me", headers=headers(users["asha"])).status_code == 200
    new = user_store.new_token("asha")
    assert anon.get("/api/auth/me", headers=headers(users["asha"])).status_code == 401
    assert anon.get("/api/auth/me", headers=headers(new)).status_code == 200


def test_cors_never_allows_any_origin_and_only_the_listed_ones(anon):
    from app.main import cors_origins

    with pytest.raises(RuntimeError):
        cors_origins(["http://localhost:3000", "*"])
    preflight = {"Access-Control-Request-Method": "POST", "Access-Control-Request-Headers": "content-type"}
    evil = anon.options("/api/tasks", headers={"Origin": "https://evil.example", **preflight})
    assert "access-control-allow-origin" not in evil.headers
    ours = anon.options("/api/tasks", headers={"Origin": "http://localhost:3000", **preflight})
    assert ours.headers["access-control-allow-origin"] == "http://localhost:3000"
    assert ours.headers["access-control-allow-credentials"] == "true"


def test_health_stays_public(anon):
    assert anon.get("/health").status_code == 200


# ---------------------------------------------------------------------------
# The web app's cookie
# ---------------------------------------------------------------------------
def test_sign_in_sets_an_httponly_strict_cookie_and_it_works(anon, users, stub):
    bad = anon.post("/api/auth/login", json={"token": "af_wrong-token-wrong-token-wrong-token"})
    assert bad.status_code == 401 and COOKIE_NAME not in anon.cookies

    response = anon.post("/api/auth/login", json={"token": users["asha"]})
    assert response.status_code == 200 and response.json()["name"] == "asha"
    cookie = response.headers["set-cookie"]
    assert f"{COOKIE_NAME}=" in cookie and "HttpOnly" in cookie
    assert "SameSite=strict" in cookie and "Path=/api" in cookie
    assert "Secure" not in cookie  # development: plain http on localhost

    assert anon.get("/api/auth/me").json()["name"] == "asha"
    assert anon.get("/api/plugins").status_code == 200


def test_a_change_through_the_cookie_needs_the_client_header(anon, users, stub):
    anon.post("/api/auth/login", json={"token": users["asha"]})
    body = {"message": "I want to watch Dune in Mumbai", "today": "2026-12-24"}
    refused = anon.post("/api/tasks", json=body)
    assert refused.status_code == 403 and CLIENT_HEADER in refused.json()["detail"]
    allowed = anon.post("/api/tasks", json=body, headers={CLIENT_HEADER: "web"})
    assert allowed.status_code == 202
    # A bearer token is not sent by a browser on its own: no header needed.
    anon.cookies.clear()
    assert anon.post("/api/tasks", json=body, headers=headers(users["asha"])).status_code == 202


def test_sign_out_removes_the_cookie(anon, users):
    anon.post("/api/auth/login", json={"token": users["asha"]})
    response = anon.post("/api/auth/logout")
    assert response.status_code == 200 and COOKIE_NAME not in anon.cookies
    assert anon.get("/api/auth/me").status_code == 401


def test_in_production_the_cookie_is_secure(anon, users, monkeypatch):
    from app.core.config import settings

    monkeypatch.setattr(settings, "ENVIRONMENT", "production")
    cookie = anon.post("/api/auth/login", json={"token": users["asha"]}).headers["set-cookie"]
    assert "Secure" in cookie


# ---------------------------------------------------------------------------
# Users and tokens
# ---------------------------------------------------------------------------
def test_only_the_tokens_hash_is_stored(user_store):
    from sqlalchemy import select

    from app.auth.store import UserRow, token_hash

    user, token = user_store.create("cara")
    assert token.startswith("af_") and len(token) >= 40
    with user_store._sessions() as s:
        row = s.scalars(select(UserRow).where(UserRow.id == user.id)).one()
    assert row.token_hash == token_hash(token) and token not in (row.token_hash, row.name)
    assert user_store.by_token(token) == user


def test_user_names_are_checked_and_unique(user_store):
    from app.auth import UserExists

    user_store.create("dev")
    with pytest.raises(UserExists):
        user_store.create("dev")
    for bad in ("", "has space", "x" * 65, "-leading"):
        with pytest.raises(ValueError):
            user_store.create(bad)


def test_the_cli_prints_a_token_once_and_never_lists_it(user_store):
    from typer.testing import CliRunner

    from app.cli import app as cli

    runner = CliRunner()
    added = runner.invoke(cli, ["users", "add", "eve"])
    assert added.exit_code == 0, added.output
    token = added.output.strip().splitlines()[-1]
    assert user_store.by_token(token).name == "eve"

    listed = runner.invoke(cli, ["users", "list"])
    assert listed.exit_code == 0 and "eve" in listed.output and token not in listed.output
    assert runner.invoke(cli, ["users", "add", "eve"]).exit_code == 1

    assert runner.invoke(cli, ["users", "disable", "eve"]).exit_code == 0
    assert user_store.by_token(token) is None
    assert "(disabled)" in runner.invoke(cli, ["users", "list"]).output
    assert runner.invoke(cli, ["users", "enable", "eve"]).exit_code == 0

    renewed = runner.invoke(cli, ["users", "new-token", "eve"])
    new = renewed.output.strip().splitlines()[-1]
    assert user_store.by_token(token) is None and user_store.by_token(new).name == "eve"
    assert runner.invoke(cli, ["users", "disable", "nobody"]).exit_code == 1
