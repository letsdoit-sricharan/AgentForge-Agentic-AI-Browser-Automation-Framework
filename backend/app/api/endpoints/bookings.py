"""
Booking endpoints for the AgentForge/BookMyShow integration.

Endpoints
---------
POST /api/bookings/
    Submit a new booking request. Returns immediately with a ``request_id``
    that can be used to poll for status.

GET  /api/bookings/{request_id}
    Query the status of a previously submitted booking job.

POST /api/bookings/{request_id}/approve | /answer | /cancel
    Approve irreversible steps, answer a question, or cancel the job.

Two-phase booking (M6)
----------------------
POST /api/bookings/explore
    Read-only: collect the shows for a date and a few seat maps. Nothing is
    selected or reserved. Always a dry run.

GET  /api/bookings/{request_id}/options
    The options of a finished explore job.

POST /api/bookings/{request_id}/commit
    Start a commit job from ONE option of that explore job and the exact
    seats chosen from it. Irreversible steps stay behind dry run / approval.

Jobs live in the database (app.jobs): they survive a server restart and
resume from their last checkpoint.
"""

from __future__ import annotations

import logging
from datetime import date
from typing import Any, Literal, Optional
from uuid import uuid4

from fastapi import APIRouter, BackgroundTasks, HTTPException, status
from fastapi.responses import StreamingResponse
import asyncio
from pydantic import BaseModel, Field

from app.api.models.responses import (
    BookingStatus,
    BookingStatusResponse,
    BookingSubmittedResponse,
    WorkflowResultPayload,
)
from app.jobs.runner import (
    JobConflict,
    JobRunner,
    answer_job,
    approve_job,
    cancel_job,
    recover_interrupted_jobs,
)
from app.jobs.store import Job, get_job_store
from app.jobs.states import JobState
from app.plugins.bookmyshow.explore.options import ChoiceError, validate_choice
from app.plugins.bookmyshow.models.booking_request import BookingRequest  # noqa: F401
from app.plugins.bookmyshow.models.request_fields import (
    ExploreInput,
    RequestFields,
)
from app.runtime.events.global_bus import get_execution_events
from app.runtime.events.event_types import WorkflowEventType
from app.api import plugin_runtime
from app.api.plugin_runtime import execute_job_in_browser
from app.understanding import Choice, TaskDraft, Understander

logger = logging.getLogger(__name__)

router = APIRouter()

# ---------------------------------------------------------------------------
# Shared singleton infrastructure (created once at import time)
# ---------------------------------------------------------------------------
_plugin_registry = plugin_runtime.plugin_registry
_plugin_manager = plugin_runtime.plugin_manager
_orchestrator = plugin_runtime.orchestrator


# ---------------------------------------------------------------------------
# Request model
# ---------------------------------------------------------------------------
class ParsePromptInput(BaseModel):
    """Input payload for natural language prompt parsing."""
    prompt: str = Field(..., description="Natural language prompt describing what you want to book.")


class QuestionOut(BaseModel):
    """The one thing the assistant needs to know next."""
    slot: str
    text: str
    choices: list[Choice] = Field(default_factory=list)


class ParsePromptResponse(BaseModel):
    """
    Result of natural language prompt parsing. ``booking_input`` is set only
    when the request is complete; otherwise ``question`` says what is missing
    or ambiguous (nothing is guessed).
    """
    status: Literal["complete", "needs_input"]
    booking_input: Optional[BookingInput] = None
    question: Optional[QuestionOut] = None
    draft: TaskDraft
    source: Literal["llm", "rules"]
    intent: str = "BOOK_TICKET"
    raw_prompt: str


class UnderstandInput(BaseModel):
    """One message of a clarification exchange. Stateless: send back the
    ``draft`` and the question's ``slot`` (as ``expecting``) from the previous
    reply."""
    message: str = Field(..., min_length=1, max_length=1000)
    draft: Optional[TaskDraft] = None
    expecting: Optional[str] = Field(None, description="The slot the previous question asked for.")
    today: Optional[date] = Field(None, description="Reference date for 'tomorrow' etc. (tests; default today).")


class UnderstandResponse(BaseModel):
    status: Literal["complete", "needs_input"]
    draft: TaskDraft
    question: Optional[QuestionOut] = None
    request: Optional[dict[str, Any]] = Field(
        None, description="The explore request fields, when complete."
    )
    source: Literal["llm", "rules"]


class CommitInput(BaseModel):
    """Choose one explored option and its seats."""

    option_id: str = Field(..., min_length=1, description="An option_id from GET .../options.")
    seats: list[str] = Field(
        ..., min_length=1, max_length=10, description="Exact seat labels, one per ticket, e.g. ['L5', 'L6']."
    )
    dry_run: bool = Field(
        True,
        description="Default true: stop before contact details. False also needs POST .../approve.",
    )


class BookingInput(RequestFields):
    """
    Input payload for submitting a BookMyShow booking request.

    Example::

        {
            "city": "Mumbai",
            "movie": "Deadpool & Wolverine",
            "show_date": "2026-07-23",
            "ticket_count": 2,
            "preferred_time": "07:30 PM",
            "preferred_theatre": "PVR: Phoenix Palladium",
            "seat_preference": "any"
        }
    """

    dry_run: bool = Field(
        True,
        description=(
            "Default true: the job stops before the first irreversible step "
            "(contact submission, payment, ticket). Set false AND approve the "
            "job via POST /api/bookings/{request_id}/approve to go further."
        ),
    )


# ---------------------------------------------------------------------------
# Background task
# ---------------------------------------------------------------------------
# One executor for every plugin (app/api/plugin_runtime.py).
_execute_in_browser = execute_job_in_browser


def _runner() -> JobRunner:
    return JobRunner(get_job_store(), _execute_in_browser)


async def _run_job(request_id: str) -> None:
    """Background task: run the job until it finishes or has to wait."""
    job = await _runner().run(request_id)
    if job is not None:
        logger.info(
            "Booking job left in state %s",
            job.state.value,
            extra={"request_id": request_id},
        )


# Strong references to jobs resumed at startup (asyncio keeps only weak ones).
_startup_tasks: set[asyncio.Task] = set()


def resume_interrupted_jobs() -> list[str]:
    """Called once at startup: re-queue interrupted jobs and start them."""
    job_ids = recover_interrupted_jobs(get_job_store())
    for job_id in job_ids:
        task = asyncio.get_running_loop().create_task(_run_job(job_id))
        _startup_tasks.add(task)
        task.add_done_callback(_startup_tasks.discard)
    if job_ids:
        logger.info("Resuming %d job(s) after restart", len(job_ids))
    return job_ids


def _job_or_404(request_id: str) -> Job:
    job = get_job_store().get(request_id)
    if job is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Booking job '{request_id}' not found.",
        )
    return job


def _status_response(job: Job) -> BookingStatusResponse:
    raw_result = job.result
    result_payload: Optional[WorkflowResultPayload] = None
    if raw_result:
        raw_error = raw_result.get("error")
        result_payload = WorkflowResultPayload(
            success=raw_result.get("success", False),
            message=raw_result.get("message", ""),
            data=raw_result.get("data") or {},
            error=str(raw_error) if raw_error is not None else None,
        )
    return BookingStatusResponse(
        status=job.state,
        result=result_payload,
        errors=job.errors,
        question=job.question,
        waiting_step=job.waiting_step,
        cancel_requested=job.cancel_requested,
    )


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------
@router.post(
    "/parse-prompt",
    status_code=status.HTTP_200_OK,
    response_model=ParsePromptResponse,
    summary="Parse a natural language booking prompt",
    description=(
        "Converts a prompt into BookingInput when it is complete; otherwise returns "
        "the question to ask (status 'needs_input'). LLM when configured, rules otherwise."
    ),
)
async def parse_prompt_endpoint(payload: ParsePromptInput) -> ParsePromptResponse:
    """
    Parse a one-shot natural language booking prompt. An incomplete or
    ambiguous prompt returns ``status='needs_input'`` and a question; continue
    the exchange with ``POST /understand``.
    """
    result = await Understander().understand(payload.prompt)
    booking_input = None
    if result.complete:
        try:
            booking_input = BookingInput(**result.draft.to_request_fields())
        except ValueError as exc:  # e.g. earliest after latest
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)) from exc
    return ParsePromptResponse(
        status=result.status,
        booking_input=booking_input,
        question=QuestionOut(**result.question.model_dump()) if result.question else None,
        draft=result.draft,
        source=result.source,
        raw_prompt=payload.prompt,
    )


@router.post(
    "/understand",
    status_code=status.HTTP_200_OK,
    response_model=UnderstandResponse,
    summary="Fill the booking request from a message, asking one question at a time",
    description=(
        "Reads one message (LLM when configured, rule parser otherwise), merges it "
        "into the draft from the previous reply and returns either the complete "
        "request or one question. Missing or ambiguous details are asked, never guessed."
    ),
)
async def understand_endpoint(payload: UnderstandInput) -> UnderstandResponse:
    result = await Understander().understand(
        payload.message, draft=payload.draft, expecting=payload.expecting, today=payload.today
    )
    request = None
    if result.complete:
        fields = result.draft.to_request_fields()
        try:
            request = ExploreInput(**fields).model_dump(mode="json", exclude_none=True)
        except ValueError as exc:  # e.g. earliest after latest
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)) from exc
    return UnderstandResponse(
        status=result.status,
        draft=result.draft,
        question=QuestionOut(**result.question.model_dump()) if result.question else None,
        request=request,
        source=result.source,
    )


@router.post(
    "/",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=BookingSubmittedResponse,
    summary="Submit a booking request",
    description=(
        "Accepts a booking request and enqueues it for asynchronous execution. "
        "Returns a ``request_id`` that can be used to poll for status."
    ),
)
async def submit_booking(
    booking: BookingInput,
    background_tasks: BackgroundTasks,
) -> BookingSubmittedResponse:
    """
    Submit a new BookMyShow booking request.

    The request is executed asynchronously in the background. Poll
    ``GET /api/bookings/{request_id}`` to track progress.
    """
    request_id = str(uuid4())
    get_job_store().create(
        request_id,
        input=booking.model_dump(mode="json"),
        dry_run=booking.dry_run,
        plugin="bookmyshow",
        workflow="booking_workflow",
    )
    background_tasks.add_task(_run_job, request_id)
    logger.info("Booking request queued", extra={"request_id": request_id})
    return BookingSubmittedResponse(request_id=request_id, status=BookingStatus.QUEUED)


@router.post(
    "/explore",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=BookingSubmittedResponse,
    summary="Explore the options for a booking (read-only)",
    description=(
        "Collects the shows for the date and summarizes a few seat maps: "
        "categories, prices, free and adjacent seats. Nothing is selected or "
        "reserved. Read the result with GET /api/bookings/{request_id}/options."
    ),
)
async def submit_explore(
    explore: ExploreInput, background_tasks: BackgroundTasks
) -> BookingSubmittedResponse:
    request_id = str(uuid4())
    get_job_store().create(
        request_id,
        input=explore.model_dump(mode="json"),
        dry_run=True,
        plugin="bookmyshow",
        workflow="explore_workflow",
    )
    background_tasks.add_task(_run_job, request_id)
    logger.info("Explore request queued", extra={"request_id": request_id})
    return BookingSubmittedResponse(request_id=request_id, status=BookingStatus.QUEUED)


def _finished_explore(request_id: str) -> Job:
    job = _job_or_404(request_id)
    if job.workflow != "explore_workflow":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Job '{request_id}' is not an explore job.",
        )
    if job.state is not JobState.COMPLETED:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Explore job is {job.state.value}; options exist only once it is completed.",
        )
    return job


def _options(job: Job) -> list[dict[str, Any]]:
    return list(((job.result or {}).get("data") or {}).get("options") or [])


@router.get(
    "/{request_id}/options",
    summary="Options found by an explore job",
    responses={
        404: {"description": "No job with this request_id."},
        409: {"description": "Not an explore job, or not completed."},
    },
)
async def get_options(request_id: str) -> dict[str, Any]:
    job = _finished_explore(request_id)
    return {"request_id": request_id, "request": job.input, "options": _options(job)}


@router.post(
    "/{request_id}/commit",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=BookingSubmittedResponse,
    summary="Commit to one explored option",
    description=(
        "Starts a new commit job from one option of a completed explore job and "
        "the exact seats chosen from it. The seats are checked again on the live "
        "seat map; none are substituted. Contact details and payment stay behind "
        "dry run and per-job approval."
    ),
    responses={
        404: {"description": "No job with this request_id."},
        409: {"description": "Not an explore job, or not completed."},
        422: {"description": "The option or the seats cannot be committed."},
    },
)
async def commit_option(
    request_id: str, choice: CommitInput, background_tasks: BackgroundTasks
) -> BookingSubmittedResponse:
    explore = _finished_explore(request_id)
    request = ExploreInput.model_validate(explore.input)
    try:
        option = validate_choice(_options(explore), choice.option_id, choice.seats, request.ticket_count)
    except ChoiceError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    commit_id = str(uuid4())
    get_job_store().create(
        commit_id,
        input={
            **request.model_dump(mode="json", exclude={"max_seat_maps"}),
            "dry_run": choice.dry_run,
            "explore_job_id": request_id,
            "chosen_option": option,
            "chosen_seats": list(choice.seats),
        },
        dry_run=choice.dry_run,
        plugin="bookmyshow",
        workflow="commit_workflow",
    )
    background_tasks.add_task(_run_job, commit_id)
    logger.info("Commit request queued", extra={"request_id": commit_id})
    return BookingSubmittedResponse(request_id=commit_id, status=BookingStatus.QUEUED)


@router.post(
    "/{request_id}/approve",
    status_code=status.HTTP_200_OK,
    summary="Approve irreversible steps for one job",
    description=(
        "Records an explicit approval for this job only. Irreversible steps "
        "(contact submission, payment, ticket) run only for a job that was "
        "submitted with dry_run=false and approved here. A job waiting in "
        "AWAITING_APPROVAL resumes from where it stopped."
    ),
    responses={
        404: {"description": "No booking job found with the given request_id."},
        409: {"description": "The job is a dry run, or already finished."},
    },
)
async def approve_booking(request_id: str, background_tasks: BackgroundTasks) -> dict[str, Any]:
    _job_or_404(request_id)
    try:
        job, start = approve_job(get_job_store(), request_id)
    except JobConflict as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    if start:
        background_tasks.add_task(_run_job, request_id)
    logger.info("Booking job approved", extra={"request_id": request_id})
    return {"request_id": request_id, "approved": True, "status": job.state.value}


class AnswerInput(BaseModel):
    answer: str = Field(..., min_length=1, description="Answer to the job's question.")


@router.post(
    "/{request_id}/answer",
    status_code=status.HTTP_200_OK,
    summary="Answer the question a waiting job asked",
    responses={
        404: {"description": "No booking job found with the given request_id."},
        409: {"description": "The job is not waiting for input."},
    },
)
async def answer_booking(
    request_id: str, payload: AnswerInput, background_tasks: BackgroundTasks
) -> dict[str, Any]:
    _job_or_404(request_id)
    try:
        job, start = answer_job(get_job_store(), request_id, payload.answer)
    except JobConflict as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    if start:
        background_tasks.add_task(_run_job, request_id)
    return {"request_id": request_id, "status": job.state.value}


@router.post(
    "/{request_id}/cancel",
    status_code=status.HTTP_200_OK,
    summary="Cancel a job",
    description=(
        "A queued or waiting job is cancelled at once. A running job stops at "
        "the next step boundary (the current step is allowed to finish)."
    ),
    responses={
        404: {"description": "No booking job found with the given request_id."},
        409: {"description": "The job has already finished."},
    },
)
async def cancel_booking(request_id: str) -> dict[str, Any]:
    _job_or_404(request_id)
    try:
        job = cancel_job(get_job_store(), request_id)
    except JobConflict as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    return {
        "request_id": request_id,
        "status": job.state.value,
        "cancel_requested": job.cancel_requested,
    }


@router.get(
    "/{request_id}",
    status_code=status.HTTP_200_OK,
    response_model=BookingStatusResponse,
    summary="Get booking status",
    description="Returns the current status and result of a previously submitted booking request.",
    responses={
        404: {"description": "No booking job found with the given request_id."},
    },
)
async def get_booking_status(request_id: str) -> BookingStatusResponse:
    """
    Retrieve the current status of a booking job.

    Returns the job state (see app.jobs.states), the workflow result once
    there is one, and the question while the job waits.
    """
    return _status_response(_job_or_404(request_id))


@router.get(
    "/{request_id}/events",
    summary="Get workflow events",
)
async def get_booking_events(request_id: str) -> list[dict[str, Any]]:
    """Get all workflow events for this execution."""
    events = get_execution_events(request_id)
    out = []
    for e in events:
        status_map = {
            WorkflowEventType.WORKFLOW_STARTED: "running",
            WorkflowEventType.TASK_STARTED: "running",
            WorkflowEventType.TASK_COMPLETED: "completed",
            WorkflowEventType.TASK_FAILED: "failed",
            WorkflowEventType.WORKFLOW_COMPLETED: "completed",
            WorkflowEventType.WORKFLOW_FAILED: "failed",
            WorkflowEventType.WORKFLOW_NEEDS_INPUT: "waiting",
            WorkflowEventType.WORKFLOW_CANCELLED: "cancelled",
        }
        status_str = status_map.get(e.event_type, "pending")
        step_name = e.task_name or e.name
        out.append({
            "step": step_name,
            "status": status_str,
            "timestamp": e.timestamp.isoformat(),
            "message": e.payload.get("message"),
            "event_type": e.event_type,
            "payload": e.payload,
        })
    return out


@router.get(
    "/{request_id}/stream",
    summary="Stream workflow events",
)
async def get_booking_stream(request_id: str):
    """SSE stream of workflow events."""
    async def event_generator():
        last_index = 0
        while True:
            events = get_execution_events(request_id)
            if events:
                for i in range(last_index, len(events)):
                    e = events[i]
                    status_map = {
                        WorkflowEventType.WORKFLOW_STARTED: "running",
                        WorkflowEventType.TASK_STARTED: "running",
                        WorkflowEventType.TASK_COMPLETED: "completed",
                        WorkflowEventType.TASK_FAILED: "failed",
                        WorkflowEventType.WORKFLOW_COMPLETED: "completed",
                        WorkflowEventType.WORKFLOW_FAILED: "failed",
                        WorkflowEventType.WORKFLOW_NEEDS_INPUT: "waiting",
                        WorkflowEventType.WORKFLOW_CANCELLED: "cancelled",
                    }
                    status_str = status_map.get(e.event_type, "pending")
                    step_name = e.task_name or e.name
                    import json
                    data = json.dumps({
                        "step": step_name,
                        "status": status_str,
                        "timestamp": e.timestamp.isoformat(),
                        "message": e.payload.get("message"),
                        "event_type": e.event_type,
                        "payload": e.payload,
                    })
                    yield f"event: workflow\ndata: {data}\n\n"
                    
                last_index = len(events)
                last_event = events[-1]
                if last_event.event_type in (
                    WorkflowEventType.WORKFLOW_COMPLETED,
                    WorkflowEventType.WORKFLOW_FAILED,
                    WorkflowEventType.WORKFLOW_NEEDS_INPUT,
                    WorkflowEventType.WORKFLOW_CANCELLED,
                ):
                    break
            
            job = get_job_store().get(request_id)
            if job is not None and (job.state.is_final or job.state.is_waiting):
                if len(events) == last_index:
                    break
                    
            await asyncio.sleep(0.5)

    return StreamingResponse(event_generator(), media_type="text/event-stream")
