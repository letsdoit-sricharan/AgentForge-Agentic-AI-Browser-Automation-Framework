"""Saved preferences (M18): what a user's requests assume when they leave it out.

    GET  /api/preferences                   every plugin that takes preferences:
                                            its schema and the user's saved values
    POST /api/preferences/{plugin}          replace the saved values (validated)
    POST /api/preferences/{plugin}/clear    forget them all

A user only ever reads and writes their own. Updates are POSTs like the
rest of the API (the CORS policy allows GET and POST only).
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, ValidationError

from app.api.plugin_runtime import manifests
from app.auth import User, current_user
from app.core.payment_data import REFUSAL, find_payment_data
from app.plugins.interfaces.manifest import PluginManifest, PreferenceSpec
from app.preferences import get_preference_store

preferences_router = APIRouter()


class PreferencesInput(BaseModel):
    values: dict[str, Any] = Field(..., description="Every saved preference; one left out is forgotten.")


def _spec(plugin: str) -> tuple[PluginManifest, PreferenceSpec]:
    for manifest in manifests():
        if manifest.name == plugin and manifest.conversation and manifest.conversation.preferences:
            return manifest, manifest.conversation.preferences
    raise HTTPException(404, detail=f"No installed plugin named '{plugin}' takes preferences.")


def _entry(manifest: PluginManifest, spec: PreferenceSpec, values: dict[str, Any]) -> dict[str, Any]:
    return {
        "plugin": manifest.name,
        "schema": spec.model.model_json_schema(),
        "values": values,
        "summary": spec.describe(values),
    }


@preferences_router.get("")
async def list_preferences(user: User = Depends(current_user)) -> list[dict[str, Any]]:
    store = get_preference_store()
    return [
        _entry(m, m.conversation.preferences, store.get(user.id, m.name))
        for m in manifests()
        if m.conversation is not None and m.conversation.preferences is not None
    ]


@preferences_router.post("/{plugin}")
async def save_preferences(
    plugin: str, payload: PreferencesInput, user: User = Depends(current_user)
) -> dict[str, Any]:
    manifest, spec = _spec(plugin)
    if find_payment_data(payload.values):
        raise HTTPException(422, detail=REFUSAL)
    try:
        values = spec.model.model_validate(payload.values).model_dump(mode="json", exclude_none=True)
    except ValidationError as exc:
        raise HTTPException(
            422, detail=[{"loc": list(e["loc"]), "msg": e["msg"]} for e in exc.errors()]
        ) from exc
    saved = get_preference_store().put(user.id, manifest.name, values)
    return _entry(manifest, spec, saved)


@preferences_router.post("/{plugin}/clear")
async def clear_preferences(plugin: str, user: User = Depends(current_user)) -> dict[str, Any]:
    manifest, spec = _spec(plugin)
    get_preference_store().clear(user.id, manifest.name)
    return _entry(manifest, spec, {})
