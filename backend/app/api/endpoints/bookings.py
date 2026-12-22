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
from typing import Any, Optional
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
from app.browser_engine.implementations.playwright.playwright_adapter import (
    PlaywrightAdapter,
)
from app.browser_engine.implementations.playwright.playwright_browser import (
    PlaywrightBrowser,
)
from app.browser_engine.models.browser_options import BrowserOptions
from app.core.config import settings
from app.jobs.runner import (
    ExecutionOutcome,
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
from app.plugins.bookmyshow.models.booking_request import BookingRequest
from app.plugins.bookmyshow.steps.collect_options import MAX_SEAT_MAPS
from app.plugins.interfaces.plugin_context import PluginContext
from app.plugins.manager.plugin_manager import PluginManager
from app.plugins.registry.plugin_registry import PluginRegistry
from app.runtime.orchestrator.execution_orchestrator import ExecutionOrchestrator
from app.runtime.orchestrator.models import OrchestratedRequest
from app.runtime.events.global_bus import get_execution_events
from app.runtime.events.event_types import WorkflowEventType

logger = logging.getLogger(__name__)

router = APIRouter()

# ---------------------------------------------------------------------------
# Shared singleton infrastructure (created once at import time)
# ---------------------------------------------------------------------------
_plugin_registry = PluginRegistry()
_plugin_manager = PluginManager(registry=_plugin_registry)
_plugin_manager.load_all_plugins()
_orchestrator = ExecutionOrchestrator(_plugin_manager)


# ---------------------------------------------------------------------------
# Request model
# ---------------------------------------------------------------------------
class ParsePromptInput(BaseModel):
    """Input payload for natural language prompt parsing."""
    prompt: str = Field(..., description="Natural language prompt describing what you want to book.")


class ParsePromptResponse(BaseModel):
    """Result of natural language prompt parsing."""
    booking_input: BookingInput
    intent: str
    confidence: float
    raw_prompt: str


class RequestFields(BaseModel):
    """What to book: the fields shared by explore and the one-shot booking."""

    city: str = Field(..., description="City in which to search for the movie.")
    movie: str = Field(..., description="Movie title to book.")
    show_date: date = Field(..., description="Date of the desired show (YYYY-MM-DD).")
    preferred_time: Optional[str] = Field(
        None, description="Preferred show time, e.g. '07:30 PM'."
    )
    preferred_theatre: Optional[str] = Field(
        None, description="Preferred theatre name."
    )
    seat_preference: Optional[str] = Field(
        None, description="Seating preference, e.g. 'front', 'back', 'any'."
    )
    ticket_count: int = Field(1, ge=1, le=10, description="Number of tickets to book.")


class ExploreInput(RequestFields):
    """Input for a read-only explore job. Preferences only order the options."""

    max_seat_maps: int = Field(
        3,
        ge=0,
        le=MAX_SEAT_MAPS,
        description="How many seat maps to open (shows matching the preferences first).",
    )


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
async def _execute_in_browser(job: Job, input_data: dict[str, Any]) -> ExecutionOutcome:
    """
    Run (or resume) the BookMyShow workflow for one job in a fresh browser.

    ``input_data`` comes from the job runner (checkpoint, answers, cancel
    hook). When resuming, the browser first goes back to the page the job was
    on at its last checkpoint.
    """
    booking_input = BookingInput.model_validate(job.input)
    request_id = job.id
    logger.info("Starting booking job", extra={"request_id": request_id})

    adapter = PlaywrightAdapter()
    browser = PlaywrightBrowser(adapter)

    try:
        options = BrowserOptions(
            headless=settings.HEADLESS,
            user_agent=(
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/120.0.0.0 Safari/537.36"
            ),
        )
        await browser.launch(options)

        session = await browser.new_session()
        page = await session.new_page()
        if job.next_step and job.page_url:
            logger.info(
                "Resuming job at step %d: restoring %s",
                job.next_step,
                job.page_url,
                extra={"request_id": request_id},
            )
            await page.goto(job.page_url)

        bms_request = BookingRequest(
            city=booking_input.city,
            movie=booking_input.movie,
            show_date=booking_input.show_date,
            preferred_time=booking_input.preferred_time,
            preferred_theatre=booking_input.preferred_theatre,
            seat_preference=booking_input.seat_preference,
            ticket_count=booking_input.ticket_count,
        )

        phase_input = {
            key: job.input[key]
            for key in ("max_seat_maps", "chosen_option", "chosen_seats")
            if key in job.input
        }
        orch_req = OrchestratedRequest(
            plugin_name="bookmyshow",
            workflow_name=job.workflow,
            input_data={**input_data, **phase_input, "booking_request": bms_request},
        )

        plugin_context = PluginContext(
            runtime=None,
            actions=None,
            memory=None,
            configuration=None,
            logger=None,
        )

        result = await _orchestrator.execute(
            request=orch_req,
            session=session,
            page=page,
            plugin_context=plugin_context,
        )

        return ExecutionOutcome(
            success=result.success,
            output=result.output or {},
            errors=list(result.errors or []),
        )
    finally:
        await browser.close()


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
    summary="Parse natural language booking prompt with LLM",
    description="Converts unstructured natural language into structured, validated BookingInput parameters.",
)
async def parse_prompt_endpoint(payload: ParsePromptInput) -> ParsePromptResponse:
    """
    Parse a user's natural language booking prompt using the LLM extraction engine.
    """
    from datetime import datetime
    from app.planner.llm_extractor import LLMBookingExtractor

    extractor = LLMBookingExtractor()
    try:
        extracted = await extractor.parse_prompt(payload.prompt)
        
        # Parse show_date string to datetime.date
        parsed_date = datetime.strptime(extracted.show_date, "%Y-%m-%d").date()

        booking_input = BookingInput(
            city=extracted.city,
            movie=extracted.movie,
            show_date=parsed_date,
            preferred_time=extracted.preferred_time,
            preferred_theatre=extracted.preferred_theatre,
            seat_preference=extracted.seat_preference,
            ticket_count=extracted.ticket_count,
        )

        return ParsePromptResponse(
            booking_input=booking_input,
            intent=extracted.intent,
            confidence=extracted.confidence,
            raw_prompt=payload.prompt,
        )
    except Exception as exc:
        err_msg = str(exc)
        logger.error("Failed to parse prompt with LLM: %s", err_msg)
        if "insufficient_quota" in err_msg or "429" in err_msg:
            raise HTTPException(
                status_code=status.HTTP_402_PAYMENT_REQUIRED,
                detail="OpenAI API quota exceeded. Please check credits at https://platform.openai.com/settings/organization/billing.",
            ) from exc
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Error parsing booking prompt: {err_msg}",
        ) from exc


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
