"""Sign-in, users and rate limits for the API (M16).

Every ``/api`` route except sign-in needs a user. A client proves who it is
with its access token, either

* ``Authorization: Bearer <token>`` (scripts, the CLI, tests), or
* the ``agentforge_session`` cookie that ``POST /api/auth/login`` sets (the
  web app: ``EventSource`` and ``<img>`` cannot send headers). The cookie is
  HttpOnly and SameSite=Strict; a request that changes something with it
  must also carry the ``X-AgentForge-Client`` header, which another site's
  page cannot add without passing CORS (cross-site request forgery).

Each conversation and job belongs to the user who started it; another user
gets 404 for it, as if it did not exist (app.conversation.service).
"""

from __future__ import annotations

from app.auth.deps import (
    CLIENT_HEADER,
    COOKIE_NAME,
    current_user,
    limit_task_starts,
)
from app.auth.ratelimit import RateLimited, RateLimiter, limiter
from app.auth.store import User, UserExists, UserNotFound, UserStore, get_user_store, set_user_store

__all__ = [
    "CLIENT_HEADER",
    "COOKIE_NAME",
    "RateLimited",
    "RateLimiter",
    "User",
    "UserExists",
    "UserNotFound",
    "UserStore",
    "current_user",
    "get_user_store",
    "limit_task_starts",
    "limiter",
    "set_user_store",
]
