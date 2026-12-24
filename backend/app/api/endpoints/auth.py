"""Sign-in for the web app (M16).

    POST /api/auth/login    exchange an access token for the session cookie
    POST /api/auth/logout   remove the cookie
    GET  /api/auth/me       who is signed in

Scripts can skip this and send ``Authorization: Bearer <token>`` instead.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Response, status
from pydantic import BaseModel, Field

from app.auth.deps import COOKIE_NAME, current_user, limit_sign_in
from app.auth.store import User, get_user_store
from app.core.config import settings

auth_router = APIRouter()


class SignIn(BaseModel):
    token: str = Field(..., min_length=1, max_length=200)


def _me(user: User) -> dict[str, str]:
    return {"id": user.id, "name": user.name}


@auth_router.post("/login", summary="Sign in with an access token", dependencies=[Depends(limit_sign_in)])
async def login(payload: SignIn, response: Response) -> dict[str, str]:
    user = get_user_store().by_token(payload.token.strip())
    if user is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, detail="That token is not valid.")
    response.set_cookie(
        COOKIE_NAME,
        payload.token.strip(),
        max_age=settings.SESSION_COOKIE_DAYS * 86400,
        httponly=True,
        secure=settings.is_production,
        samesite="strict",
        path="/api",
    )
    return _me(user)


@auth_router.post("/logout", summary="Sign out (removes the cookie)")
async def logout(response: Response) -> dict[str, bool]:
    response.delete_cookie(COOKIE_NAME, path="/api", httponly=True, samesite="strict", secure=settings.is_production)
    return {"signed_out": True}


@auth_router.get("/me", summary="The signed-in user")
async def me(user: User = Depends(current_user)) -> dict[str, str]:
    return _me(user)
