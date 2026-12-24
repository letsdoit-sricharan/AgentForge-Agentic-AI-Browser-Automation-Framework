"""FastAPI dependencies: who is asking, and are they over their limit (M16)."""

from __future__ import annotations

from fastapi import Depends, HTTPException, Request, status

from app.auth.ratelimit import RateLimited, limiter
from app.auth.store import User, get_user_store
from app.core.config import settings

COOKIE_NAME = "agentforge_session"
CLIENT_HEADER = "X-AgentForge-Client"
_SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


def _unauthorized(detail: str) -> HTTPException:
    return HTTPException(
        status.HTTP_401_UNAUTHORIZED, detail=detail, headers={"WWW-Authenticate": "Bearer"}
    )


def too_many(exc: RateLimited) -> HTTPException:
    return HTTPException(
        status.HTTP_429_TOO_MANY_REQUESTS, detail=str(exc), headers={"Retry-After": str(exc.retry_after)}
    )


def _bearer(request: Request) -> str | None:
    header = request.headers.get("authorization")
    if not header:
        return None
    scheme, _, value = header.partition(" ")
    if scheme.lower() != "bearer" or not value.strip():
        raise _unauthorized("Send 'Authorization: Bearer <token>'.")
    return value.strip()


def current_user(request: Request) -> User:
    """The signed-in user; 401 without a valid token, 429 over the limit."""
    token = _bearer(request)
    from_cookie = token is None
    if from_cookie:
        token = request.cookies.get(COOKIE_NAME)
    if not token:
        raise _unauthorized("Sign in first.")
    user = get_user_store().by_token(token)
    if user is None:
        raise _unauthorized("That token is not valid (or the user is disabled).")
    if from_cookie and request.method not in _SAFE_METHODS and not request.headers.get(CLIENT_HEADER):
        raise HTTPException(status.HTTP_403_FORBIDDEN, detail=f"Missing the {CLIENT_HEADER} header.")
    try:
        limiter.hit(f"user:{user.id}", settings.RATE_LIMIT_PER_MINUTE)
    except RateLimited as exc:
        raise too_many(exc) from exc
    return user


def limit_task_starts(user: User = Depends(current_user)) -> User:
    """The tighter limit for requests that may start a job or call the LLM."""
    try:
        limiter.hit(f"tasks:{user.id}", settings.RATE_LIMIT_TASKS_PER_MINUTE)
    except RateLimited as exc:
        raise too_many(exc) from exc
    return user


def limit_sign_in(request: Request) -> None:
    address = request.client.host if request.client else "unknown"
    try:
        limiter.hit(f"signin:{address}", settings.RATE_LIMIT_SIGNIN_PER_MINUTE)
    except RateLimited as exc:
        raise too_many(exc) from exc
