"""Signing in from tests (M16): every /api route needs a user."""

from __future__ import annotations


def bearer(name: str = "tester") -> dict[str, str]:
    """An ``Authorization`` header for ``name`` (created in the test's user store)."""
    from app.auth import get_user_store

    store = get_user_store()
    if store.by_name(name) is None:
        _, token = store.create(name)
    else:
        token = store.new_token(name)
    return {"Authorization": f"Bearer {token}"}
