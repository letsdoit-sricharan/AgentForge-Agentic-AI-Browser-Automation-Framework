"""
Booking endpoints for the AgentForge/BookMyShow integration.

Endpoints
---------
POST /api/bookings/
    Submit a new booking request. Returns immediately with a ``request_id``
    that can be used to poll for status.

GET  /api/bookings/{request_id}
    Query the status of a previously submitted booking job.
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
from app.plugin_framework.safety import approvals
from app.plugins.bookmyshow.models.booking_request import BookingRequest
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
# In-process job store
# In a production system this would be backed by Redis or a database.
# ---------------------------------------------------------------------------
_EXECUTION_STATE: dict[str, dict[str, Any]] = {}

# Whether each submitted job is a dry run (fixed at submission time).
_JOB_DRY_RUN: dict[str, bool] = {}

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


class BookingInput(BaseModel):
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
async def _execute_booking(request_id: str, booking_input: BookingInput) -> None:
    """
    Execute the full BookMyShow booking workflow in the background.

    Updates ``_EXECUTION_STATE[request_id]`` throughout the lifecycle so that
    ``GET /api/bookings/{request_id}`` can reflect progress.
    """
    _EXECUTION_STATE[request_id] = {
        "status": BookingStatus.RUNNING,
        "result": None,
        "errors": [],
    }
    logger.info("Starting booking job", extra={"request_id": request_id})

    adapter = PlaywrightAdapter()
    browser = PlaywrightBrowser(adapter)

    try:
        options = BrowserOptions(
            headless=False,
            user_agent=(
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/120.0.0.0 Safari/537.36"
            ),
        )
        await browser.launch(options)

        session = await browser.new_session()
        page = await session.new_page()

        bms_request = BookingRequest(
            city=booking_input.city,
            movie=booking_input.movie,
            show_date=booking_input.show_date,
            preferred_time=booking_input.preferred_time,
            preferred_theatre=booking_input.preferred_theatre,
            seat_preference=booking_input.seat_preference,
            ticket_count=booking_input.ticket_count,
        )

        orch_req = OrchestratedRequest(
            plugin_name="bookmyshow",
            workflow_name="booking_workflow",
            input_data={
                "booking_request": bms_request,
                "request_id": request_id,
                "dry_run": booking_input.dry_run,
            },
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

        final_status = (
            BookingStatus.COMPLETED if result.success else BookingStatus.FAILED
        )
        _EXECUTION_STATE[request_id]["status"] = final_status
        _EXECUTION_STATE[request_id]["result"] = result.output

        if not result.success:
            _EXECUTION_STATE[request_id]["errors"] = result.errors

        logger.info(
            "Booking job finished",
            extra={"request_id": request_id, "status": final_status},
        )

    except Exception as exc:
        logger.exception(
            "Booking job raised an unhandled exception",
            extra={"request_id": request_id},
        )
        _EXECUTION_STATE[request_id]["status"] = BookingStatus.FAILED
        _EXECUTION_STATE[request_id]["errors"] = [str(exc)]

    finally:
        await browser.close()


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
    _JOB_DRY_RUN[request_id] = booking.dry_run
    background_tasks.add_task(_execute_booking, request_id, booking)
    logger.info("Booking request queued", extra={"request_id": request_id})
    return BookingSubmittedResponse(request_id=request_id, status=BookingStatus.QUEUED)


@router.post(
    "/{request_id}/approve",
    status_code=status.HTTP_200_OK,
    summary="Approve irreversible steps for one job",
    description=(
        "Records an explicit approval for this job only. Irreversible steps "
        "(contact submission, payment, ticket) run only for a job that was "
        "submitted with dry_run=false and approved here."
    ),
    responses={
        404: {"description": "No booking job found with the given request_id."},
        409: {"description": "The job is a dry run; approval would have no effect."},
    },
)
async def approve_booking(request_id: str) -> dict[str, Any]:
    if request_id not in _JOB_DRY_RUN:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Booking job '{request_id}' not found.",
        )
    if _JOB_DRY_RUN[request_id]:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="This job is a dry run; it never runs irreversible steps.",
        )
    approvals.approve(request_id)
    logger.info("Booking job approved", extra={"request_id": request_id})
    return {"request_id": request_id, "approved": True}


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

    Returns ``QUEUED``, ``RUNNING``, ``COMPLETED``, or ``FAILED``
    along with the workflow result once the job finishes.
    """
    if request_id not in _EXECUTION_STATE:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Booking job '{request_id}' not found.",
        )

    state = _EXECUTION_STATE[request_id]
    raw_result = state.get("result")

    result_payload: Optional[WorkflowResultPayload] = None
    if raw_result is not None:
        raw_error = raw_result.get("error")
        result_payload = WorkflowResultPayload(
            success=raw_result.get("success", False),
            message=raw_result.get("message", ""),
            data=raw_result.get("data", {}),
            error=str(raw_error) if raw_error is not None else None,
        )

    return BookingStatusResponse(
        status=state["status"],
        result=result_payload,
        errors=state.get("errors", []),
    )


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
            WorkflowEventType.WORKFLOW_FAILED: "failed"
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
                        WorkflowEventType.WORKFLOW_FAILED: "failed"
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
                if last_event.event_type in (WorkflowEventType.WORKFLOW_COMPLETED, WorkflowEventType.WORKFLOW_FAILED):
                    break
            
            state = _EXECUTION_STATE.get(request_id)
            if state and state["status"] in (BookingStatus.COMPLETED, BookingStatus.FAILED):
                if len(events) == last_index:
                    break
                    
            await asyncio.sleep(0.5)

    return StreamingResponse(event_generator(), media_type="text/event-stream")
