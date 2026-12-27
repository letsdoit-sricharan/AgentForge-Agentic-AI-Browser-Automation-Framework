"""
Plugin-agnostic task and conversation API (M10, M12). Everything here is
driven by plugin manifests; no plugin is named in this file.

    GET  /api/plugins                  the installed plugins' manifests
    POST /api/tasks/route              which plugin fits a request (or none)
    POST /api/tasks                    start a conversation from a message, or
                                       a plugin's default (read-only) workflow
                                       from its input
    GET  /api/tasks/{id}               where the conversation stands
    POST /api/tasks/{id}/answer        answer the open question
    POST /api/tasks/{id}/choose        pick one explored option
    POST /api/tasks/{id}/approve       approve the commit job's irreversible steps
    POST /api/tasks/{id}/cancel        cancel the conversation (and its job)
    GET  /api/tasks/{id}/stream        server-sent events: the task as it changes,
                                       the steps of its jobs and their screenshots
    GET  /api/tasks/{id}/screenshots   the screenshots of its jobs (M13)
    GET  /api/tasks/{id}/screenshots/{job id}/{index}   one screenshot (JPEG)
    GET  /api/tasks/{id}/trace         each job's readable trace: state changes,
                                       steps, LLM calls, limits, usage (M14)
    GET  /api/metrics                  success rate, durations, LLM use (M14)

Every route needs a signed-in user (app.auth, M16). A task and its jobs
belong to the user who started it: anyone else gets 404. Requests that may
start a job or call the LLM have a tighter rate limit, and a request with
payment details in it is refused before anything is stored.

The stages and how they follow the job machine are in app/conversation.
"""

from __future__ import annotations

import asyncio
import json
import logging
import threading
import time
from uuid import uuid4
from datetime import date
from typing import Any, Literal, Optional

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, status
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel, Field, model_validator

from app.auth import User, current_user, limit_task_starts
from app.api.plugin_runtime import execute_job_in_browser, manifest_for, manifests
from app.conversation import (
    Conversations,
    TaskConflict,
    TaskNotFound,
    TaskRejected,
    get_task_store,
)
from app.core.config import settings
from app.core.payment_data import REFUSAL, find_payment_data
from app.jobs.observability import job_metrics, job_trace
from app.jobs.runner import JobRunner, recover_interrupted_jobs
from app.jobs.screenshots import list_screenshots, prune_screenshots, screenshot_file
from app.jobs.store import get_job_store
from app.preferences import get_preference_store
from app.routing import PluginRouter
from app.notifications import get_notification_store
from app.watches import get_watch_store
from app.watches.scheduler import WatchScheduler
from app.runtime.events.global_bus import get_execution_events

logger = logging.getLogger(__name__)

plugins_router = APIRouter()
tasks_router = APIRouter()
metrics_router = APIRouter()


@plugins_router.get("", summary="Installed plugins and their manifests")
async def list_plugins(user: User = Depends(current_user)) -> list[dict[str, Any]]:  # noqa: ARG001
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
async def route_task(payload: RouteInput, user: User = Depends(limit_task_starts)) -> RouteOutput:
    _no_payment_data(payload.message)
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
    """Either ``message`` (a request in words: routed, then clarified) or
    ``plugin`` with ``input`` (straight to the plugin's read-only default
    workflow). ``plugin`` with a message skips routing."""

    message: Optional[str] = Field(None, min_length=1, max_length=1000)
    plugin: Optional[str] = Field(None, min_length=1)
    input: Optional[dict[str, Any]] = None
    today: Optional[date] = Field(None, description="Reference date for 'tomorrow' etc. (tests; default today).")

    @model_validator(mode="after")
    def _one_kind(self) -> "TaskInput":
        if self.message is not None and self.input is not None:
            raise ValueError("send either a message or an input, not both")
        if self.message is None and self.plugin is None:
            raise ValueError("send a message, or a plugin and its input")
        return self


class AnswerInput(BaseModel):
    answer: str = Field(..., min_length=1, max_length=1000)


class ChooseInput(BaseModel):
    option_id: str = Field(..., min_length=1, description="An option_id from the task's options.")
    choice: list[str] = Field(
        ..., min_length=1, max_length=10,
        description="What to take from the option, e.g. the exact seats ['L5', 'L6'].",
    )
    dry_run: bool = Field(
        True, description="Default true: stop before the first irreversible step. False also needs approve.",
    )


def _service(user: User) -> Conversations:
    return Conversations(
        get_task_store(), get_job_store(), manifests, owner=user.id, preferences=get_preference_store(),
        watches=get_watch_store(),
    )


def _no_payment_data(*values: Any) -> None:
    """Refuse the request, before anything stores it, if it carries payment details."""
    if find_payment_data(*values):
        raise HTTPException(422, detail=REFUSAL)


async def _run_task(request_id: str) -> None:
    """Background: run one job (``request_id`` is the job's id)."""
    job = await JobRunner(get_job_store(), execute_job_in_browser).run(request_id)
    if job is not None:
        logger.info("Job left in state %s", job.state.value, extra={"request_id": request_id})
    clean_up_screenshots()


def clean_up_screenshots() -> list[str]:
    """Delete the screenshots of finished jobs past the keep period; never raises."""
    try:
        return prune_screenshots(get_job_store())
    except Exception:
        logger.exception("Could not clean up old screenshots")
        return []


# Strong references to jobs resumed at startup (asyncio keeps only weak ones).
_startup_tasks: set[asyncio.Task] = set()


def resume_interrupted_jobs() -> list[str]:
    """Called once at startup: re-queue the jobs a restart interrupted and run them.

    A job interrupted inside an irreversible step is failed instead, never
    resumed (app.jobs.runner.recover_interrupted_jobs).
    """
    job_ids = recover_interrupted_jobs(get_job_store())
    for job_id in job_ids:
        task = asyncio.get_running_loop().create_task(_run_task(job_id))
        _startup_tasks.add(task)
        task.add_done_callback(_startup_tasks.discard)
    if job_ids:
        logger.info("Resuming %d job(s) after restart", len(job_ids))
    return job_ids


def watch_scheduler() -> WatchScheduler:
    """The M19 scheduler over the app's stores (the worker builds one too)."""
    return WatchScheduler(get_watch_store(), get_job_store(), get_task_store(), manifests, get_notification_store())


async def run_watches(stop: asyncio.Event, scheduler: Optional[WatchScheduler] = None) -> None:
    """JOBS_RUNNER=api: tick the watches until ``stop``, running what they queue here."""
    scheduler = scheduler or watch_scheduler()
    while not stop.is_set():
        try:
            await asyncio.wait_for(stop.wait(), timeout=settings.WATCH_POLL_SECONDS)
            break
        except asyncio.TimeoutError:
            pass
        for job_id in scheduler.tick_if_due():
            task = asyncio.get_running_loop().create_task(_run_task(job_id))
            _startup_tasks.add(task)
            task.add_done_callback(_startup_tasks.discard)


def _start(background_tasks: BackgroundTasks, job_ids: list[str]) -> None:
    """Run the jobs here, or (JOBS_RUNNER=worker) leave them queued for the worker."""
    if settings.JOBS_RUNNER == "worker":
        return
    for job_id in job_ids:
        background_tasks.add_task(_run_task, job_id)


def _http_error(exc: Exception) -> HTTPException:
    if isinstance(exc, TaskNotFound):
        return HTTPException(status.HTTP_404_NOT_FOUND, detail=str(exc.args[0]) if exc.args else "Not found.")
    if isinstance(exc, TaskRejected):
        return HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, detail=exc.args[0] if exc.args else "Rejected.")
    return HTTPException(status.HTTP_409_CONFLICT, detail=str(exc))


_ERRORS = (TaskNotFound, TaskRejected, TaskConflict)


@tasks_router.post("", status_code=status.HTTP_202_ACCEPTED, summary="Start a task from a message or an input")
async def submit_task(
    payload: TaskInput, background_tasks: BackgroundTasks, user: User = Depends(limit_task_starts)
) -> dict[str, Any]:
    _no_payment_data(payload.message, payload.input)
    service = _service(user)
    task_input = None if payload.message is not None else (payload.input or {})
    try:
        task, job_ids = await service.start(
            message=payload.message, plugin=payload.plugin, input=task_input, today=payload.today
        )
    except _ERRORS as exc:
        raise _http_error(exc) from exc
    _start(background_tasks, job_ids)
    return service.view(task)


def _task_or_404(service: Conversations, request_id: str):
    try:
        return service.require(request_id)
    except TaskNotFound as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail=f"Task '{request_id}' not found.") from exc


@tasks_router.get("/{request_id}", summary="Where a task stands")
async def get_task(request_id: str, user: User = Depends(current_user)) -> dict[str, Any]:
    service = _service(user)
    return service.view(_task_or_404(service, request_id))


@tasks_router.post("/{request_id}/answer", summary="Answer the task's open question")
async def answer_task(
    request_id: str, payload: AnswerInput, background_tasks: BackgroundTasks,
    user: User = Depends(limit_task_starts),
) -> dict[str, Any]:
    _no_payment_data(payload.answer)
    service = _service(user)
    _task_or_404(service, request_id)
    try:
        task, job_ids = await service.answer(request_id, payload.answer)
    except _ERRORS as exc:
        raise _http_error(exc) from exc
    _start(background_tasks, job_ids)
    return service.view(task)


@tasks_router.post("/{request_id}/choose", summary="Choose one of the task's options")
async def choose_option(
    request_id: str, payload: ChooseInput, background_tasks: BackgroundTasks,
    user: User = Depends(limit_task_starts),
) -> dict[str, Any]:
    _no_payment_data(payload.option_id, payload.choice)
    service = _service(user)
    _task_or_404(service, request_id)
    try:
        task, job_ids = service.choose(request_id, payload.option_id, payload.choice, payload.dry_run)
    except _ERRORS as exc:
        raise _http_error(exc) from exc
    _start(background_tasks, job_ids)
    return service.view(task)


@tasks_router.post("/{request_id}/approve", summary="Approve the commit's irreversible steps")
async def approve_task(
    request_id: str, background_tasks: BackgroundTasks, user: User = Depends(limit_task_starts)
) -> dict[str, Any]:
    service = _service(user)
    _task_or_404(service, request_id)
    try:
        task, job_ids = service.approve(request_id)
    except _ERRORS as exc:
        raise _http_error(exc) from exc
    _start(background_tasks, job_ids)
    return service.view(task)


@tasks_router.post("/{request_id}/cancel", summary="Cancel the task")
async def cancel_task(request_id: str, user: User = Depends(current_user)) -> dict[str, Any]:
    service = _service(user)
    _task_or_404(service, request_id)
    try:
        task = service.cancel(request_id)
    except _ERRORS as exc:
        raise _http_error(exc) from exc
    return service.view(task)


# ---------------------------------------------------------------------------
# Progress stream
# ---------------------------------------------------------------------------
STREAM_POLL_SECONDS = 0.5
STREAM_MAX_SECONDS = 600.0  # the client reconnects for longer jobs


def _step_event(job_id: str, event: Any) -> dict[str, Any]:
    return {
        "job_id": job_id,
        "step": event.task_name or event.name,
        "event_type": str(getattr(event.event_type, "value", event.event_type)),
        "timestamp": event.timestamp.isoformat(),
        "message": event.payload.get("message"),
    }


def _shot(request_id: str, job_id: str, shot: dict[str, Any]) -> dict[str, Any]:
    return {
        "job_id": job_id,
        "index": shot["index"],
        "step": shot["step"],
        "url": f"/api/tasks/{request_id}/screenshots/{job_id}/{shot['index']}",
    }


def _job_ids(task: Any) -> list[str]:
    return [j for j in (task.explore_job_id, task.commit_job_id) if j]


@tasks_router.get("/{request_id}/screenshots", summary="Screenshots of the task's jobs, oldest first")
async def task_screenshots(request_id: str, user: User = Depends(current_user)) -> list[dict[str, Any]]:
    task = _task_or_404(_service(user), request_id)
    return [_shot(request_id, j, s) for j in _job_ids(task) for s in list_screenshots(j)]


@tasks_router.get(
    "/{request_id}/screenshots/{job_id}/{index}",
    summary="One screenshot (JPEG)",
    response_class=FileResponse,
)
async def task_screenshot(
    request_id: str, job_id: str, index: int, user: User = Depends(current_user)
) -> FileResponse:
    task = _task_or_404(_service(user), request_id)
    path = screenshot_file(job_id, index) if job_id in _job_ids(task) else None
    if path is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="No such screenshot.")
    return FileResponse(path, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=3600"})


@tasks_router.get("/{request_id}/trace", summary="Each job's readable trace and usage")
async def task_trace(request_id: str, user: User = Depends(current_user)) -> dict[str, Any]:
    task = _task_or_404(_service(user), request_id)
    store = get_job_store()
    jobs = []
    for job_id in _job_ids(task):
        job = store.get(job_id)
        if job is None:
            continue
        found = job_trace(store, job)
        found["screenshots"] = [_shot(request_id, job_id, s) for s in list_screenshots(job_id)]
        jobs.append(found)
    return {"task_id": request_id, "jobs": jobs}


@metrics_router.get("", summary="Success rate, durations and LLM use over all jobs")
async def metrics(user: User = Depends(current_user)) -> dict[str, Any]:
    """The signed-in user's own jobs only."""
    return job_metrics(get_job_store(), owner=user.id)


# Open progress streams per user (M16): each holds a polling loop for up to
# STREAM_MAX_SECONDS. A claim also expires on its own, in case a stream is
# dropped before it starts and never releases it.
_streams: dict[str, dict[str, float]] = {}
_streams_lock = threading.Lock()


def _claim_stream(user_id: str, now: float | None = None) -> str:
    now = time.monotonic() if now is None else now
    with _streams_lock:
        open_ = {k: v for k, v in _streams.get(user_id, {}).items() if v > now}
        if len(open_) >= settings.STREAMS_PER_USER > 0:
            raise HTTPException(
                status.HTTP_429_TOO_MANY_REQUESTS,
                detail=f"At most {settings.STREAMS_PER_USER} progress streams at once; close one first.",
                headers={"Retry-After": "5"},
            )
        claim = uuid4().hex
        open_[claim] = now + STREAM_MAX_SECONDS + 60
        _streams[user_id] = open_
        return claim


def _release_stream(user_id: str, claim: str) -> None:
    with _streams_lock:
        _streams.get(user_id, {}).pop(claim, None)


def _sse(kind: str, data: dict[str, Any]) -> str:
    return f"event: {kind}\ndata: {json.dumps(data, default=str)}\n\n"


@tasks_router.get("/{request_id}/stream", summary="Server-sent events: the task and its steps")
async def stream_task(request_id: str, user: User = Depends(current_user)) -> StreamingResponse:
    """``task`` events carry the whole task view each time it changes;
    ``step`` events carry each step event of its jobs and ``screenshot``
    events each new screenshot. The stream ends once the task is final or
    waits for the user."""
    _task_or_404(_service(user), request_id)
    claim = _claim_stream(user.id)

    async def events():
        try:
            async for chunk in _events():
                yield chunk
        finally:
            _release_stream(user.id, claim)

    async def _events():
        service = _service(user)
        seen: dict[str, int] = {}
        shown: set[tuple[str, int]] = set()
        last = None
        deadline = time.monotonic() + STREAM_MAX_SECONDS
        while True:
            task = service.require(request_id)
            for job_id in (task.explore_job_id, task.commit_job_id):
                if not job_id:
                    continue
                found = get_execution_events(job_id)
                for event in found[seen.get(job_id, 0):]:
                    yield _sse("step", _step_event(job_id, event))
                seen[job_id] = len(found)
                for shot in list_screenshots(job_id):
                    if (job_id, shot["index"]) not in shown:
                        shown.add((job_id, shot["index"]))
                        yield _sse("screenshot", _shot(request_id, job_id, shot))
            view = service.view(task)
            snapshot = json.dumps({k: v for k, v in view.items() if k != "updated_at"}, default=str)
            if snapshot != last:
                last = snapshot
                yield _sse("task", view)
            if view["stage"] not in ("EXPLORING", "COMMITTING"):
                break
            if time.monotonic() > deadline:
                break
            await asyncio.sleep(STREAM_POLL_SECONDS)

    return StreamingResponse(events(), media_type="text/event-stream")
