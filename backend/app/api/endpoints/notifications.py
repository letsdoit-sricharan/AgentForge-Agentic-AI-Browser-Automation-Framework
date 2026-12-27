"""In-app notifications (M19): what the watches told the user.

    GET  /api/notifications              {"unread": n, "items": [...]}, newest first
    POST /api/notifications/{id}/read    mark one read
    POST /api/notifications/read-all     mark every one read

A user only sees their own; another user's id is a 404. Nothing is sent
anywhere: the web app polls this and may show a browser notification.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException

from app.auth import User, current_user
from app.notifications import get_notification_store

notifications_router = APIRouter()


@notifications_router.get("")
async def list_notifications(user: User = Depends(current_user)) -> dict[str, Any]:
    store = get_notification_store()
    return {"unread": store.unread(user.id), "items": [n.to_dict() for n in store.list(user.id)]}


@notifications_router.post("/read-all")
async def read_all(user: User = Depends(current_user)) -> dict[str, Any]:
    return {"marked": get_notification_store().mark_all_read(user.id)}


@notifications_router.post("/{notification_id}/read")
async def read_one(notification_id: str, user: User = Depends(current_user)) -> dict[str, Any]:
    if not get_notification_store().mark_read(user.id, notification_id):
        raise HTTPException(404, detail="No such notification.")
    return {"read": True}
