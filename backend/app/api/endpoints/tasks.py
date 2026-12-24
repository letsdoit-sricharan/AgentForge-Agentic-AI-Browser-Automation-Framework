"""
Plugin-agnostic task API (M10). Everything here is driven by plugin
manifests; no plugin is named in this file.

    GET  /api/plugins             the installed plugins' manifests
    POST /api/tasks/route         which plugin fits a request (or none)
    POST /api/tasks               start a plugin's default (read-only) workflow
    GET  /api/tasks/{request_id}  the task's state and result
"""

from __future__ import annotations

import logging
from typing import Any, Literal, Optional
from uuid import uuid4

from fastapi import APIRouter, BackgroundTasks, HTTPException, status
from pydantic import BaseModel, Field, ValidationError

from app.api.plugin_runtime import execute_job_in_browser, manifest_for, manifests
from app.jobs.runner import JobRunner
from app.jobs.store import get_job_store
from app.routing import PluginRouter

logger = logging.getLogger(__name__)

plugins_router = APIRouter()
tasks_router = APIRouter()


@plugins_router.get("", summary="Installed plugins and their manifests")
async def list_plugins() -> list[dict[str, Any]]:
    return [
        {"id": m.name, "enabled": True, **m.to_dict()}
        for m in manifests()
    ]


class RouteInput(BaseModel):
    message: str = Field(..., min_length=1, max_length=1000)


class RouteOutput(BaseModel):
    outcome: Literal["routed", "ambiguous", "unsupported"]
    plugin: Optional[str] = None
    workflow: Optional[str] = None
    source: Literal["llm", "keywords"]
    reason: str
    candidates: list[str] = Field(default_factory=list)
    reply: Optional[str] = None
    input_schema: Optional[dict[str, Any]] = None


@tasks_router.post("/route", response_model=RouteOutput, summary="Pick the plugin for a request")
async def route_task(payload: RouteInput) -> RouteOutput:
    decision = await PluginRouter(manifests()).route(payload.message)
    manifest = manifest_for(decision.plugin) if decision.plugin else None
    return RouteOutput(
        outcome=decision.outcome,
        plugin=decision.plugin,
        workflow=manifest.default_workflow if manifest else None,
        source=decision.source,
        reason=decision.reason,
        candidates=decision.candidates,
        reply=decision.reply,
        input_schema=manifest.input_schema() if manifest else None,
    )


class TaskInput(BaseModel):
    plugin: str = Field(..., min_length=1)
    input: dict[str, Any] = Field(default_factory=dict)


class TaskSubmitted(BaseModel):
    request_id: str
    plugin: str
    workflow: str
    state: str


async def _run_task(request_id: str) -> None:
    job = await JobRunner(get_job_store(), execute_job_in_browser).run(request_id)
    if job is not None:
        logger.info("Task left in state %s", job.state.value, extra={"request_id": request_id})


@tasks_router.post("", status_code=status.HTTP_202_ACCEPTED, response_model=TaskSubmitted,
                   summary="Start a plugin's default workflow")
async def submit_task(payload: TaskInput, background_tasks: BackgroundTasks) -> TaskSubmitted:
    manifest = manifest_for(payload.plugin)
    if manifest is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail=f"No plugin named '{payload.plugin}' is installed.")
    workflow = manifest.workflow(manifest.default_workflow)
    if workflow is None or not workflow.read_only:  # the loader checks this too
        raise HTTPException(status.HTTP_409_CONFLICT, detail="The plugin's default workflow is not read-only.")
    try:
        validated = manifest.input_model.model_validate(payload.input)
    except ValidationError as exc:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=[{"loc": list(e["loc"]), "msg": e["msg"]} for e in exc.errors()],
        ) from exc
    request_id = str(uuid4())
    job = get_job_store().create(
        request_id,
        input=validated.model_dump(mode="json"),
        dry_run=True,  # tasks started here are read-only; irreversible steps never run
        plugin=manifest.name,
        workflow=workflow.name,
    )
    background_tasks.add_task(_run_task, request_id)
    return TaskSubmitted(request_id=request_id, plugin=manifest.name, workflow=workflow.name, state=job.state.value)


@tasks_router.get("/{request_id}", summary="A task's state and result")
async def get_task(request_id: str) -> dict[str, Any]:
    job = get_job_store().get(request_id)
    if job is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail=f"Task '{request_id}' not found.")
    return {
        "request_id": job.id,
        "plugin": job.plugin,
        "workflow": job.workflow,
        "state": job.state.value,
        "question": job.question,
        "result": job.result,
        "errors": job.errors,
    }
