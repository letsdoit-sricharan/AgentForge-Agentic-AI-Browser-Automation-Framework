"""
AgentForge Backend — Application Entry Point.

Creates and configures the FastAPI application, registers all routers,
and manages application lifecycle events. The user interface is the React
app in frontend/ (it talks to /api/tasks).
"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.api.endpoints import notifications, preferences, tasks
from app.api.endpoints.auth import auth_router
from app.auth import CLIENT_HEADER, current_user, get_user_store
from app.core.config import settings
from app.core.logger import configure_logging, logger
from app.jobs.store import get_job_store
from app.jobs.worker import live_workers


@asynccontextmanager
async def lifespan(app: FastAPI):  # noqa: ARG001
    """
    Manage application startup and shutdown.

    On startup: set up logging (app.core.logger), log the version banner,
    resume interrupted jobs and delete expired job screenshots.
    On shutdown: log graceful shutdown message.

    Extend this coroutine to initialise shared resources (database pools,
    browser engine, agent runtime) when they are needed.
    """
    configure_logging(settings)
    logger.info("=" * 60)
    logger.info(f"Starting {settings.APP_NAME} v{settings.APP_VERSION}")
    logger.info(f"Environment: {settings.ENVIRONMENT}")
    logger.info("=" * 60)

    if not get_user_store().list_users():
        logger.warning("No users yet: every API request will be refused. Add one with "
                       "'python -m app.cli users add <name>'.")
    if settings.is_production and settings.DEBUG:
        logger.warning("DEBUG is on in production; set DEBUG=false.")

    # With JOBS_RUNNER=worker the job worker resumes jobs on its own start.
    if settings.JOBS_RUNNER == "api" and settings.JOBS_RESUME_ON_STARTUP:
        tasks.resume_interrupted_jobs()
    tasks.clean_up_screenshots()
    # M19: with JOBS_RUNNER=worker the worker ticks the watches instead.
    stop_watches = asyncio.Event()
    watches = (
        asyncio.get_running_loop().create_task(tasks.run_watches(stop_watches))
        if settings.JOBS_RUNNER == "api" else None
    )

    yield

    stop_watches.set()
    if watches is not None:
        await watches

    logger.info("=" * 60)
    logger.info(f"Shutting down {settings.APP_NAME}")
    logger.info("=" * 60)


# ---------------------------------------------------------------------------
# Application factory
# ---------------------------------------------------------------------------
app = FastAPI(
    title=settings.APP_NAME,
    version=settings.APP_VERSION,
    description=(
        "AgentForge is a reusable, plugin-driven Agentic AI platform for "
        "browser automation. It provides a clean architecture for building "
        "autonomous booking, scraping, and workflow automation agents."
    ),
    lifespan=lifespan,
    # The API description is not published in production.
    docs_url=None if settings.is_production else "/api/docs",
    redoc_url=None if settings.is_production else "/api/redoc",
    openapi_url=None if settings.is_production else "/api/openapi.json",
)

# ---------------------------------------------------------------------------
# CORS
# Allows the frontend (served separately on a different port during
# development) to reach this API. In production, restrict origins to the
# deployed frontend domain.
# ---------------------------------------------------------------------------
def cors_origins(origins: list[str]) -> list[str]:
    """The origins the browser may call the API from. Never '*': the API
    accepts a sign-in cookie, and with credentials allowed a wildcard would let
    any site's page use it."""
    if any(o.strip() == "*" for o in origins):
        raise RuntimeError("CORS_ORIGINS must list the app's own origins, not '*' (the API uses a sign-in cookie).")
    return list(origins)


app.add_middleware(
    CORSMiddleware,
    allow_origins=cors_origins(settings.CORS_ORIGINS),
    allow_credentials=True,
    allow_methods=["GET", "POST"],
    allow_headers=["Authorization", "Content-Type", CLIENT_HEADER],
)

# ---------------------------------------------------------------------------
# Routers
# ---------------------------------------------------------------------------
# Every route but sign-in needs a user (app.auth). The routes also ask for
# the user themselves; this is the backstop for a route that forgets.
signed_in = [Depends(current_user)]
app.include_router(auth_router, prefix="/api/auth", tags=["Auth"])
app.include_router(tasks.plugins_router, prefix="/api/plugins", tags=["Platform"], dependencies=signed_in)
app.include_router(tasks.tasks_router, prefix="/api/tasks", tags=["Tasks"], dependencies=signed_in)
app.include_router(tasks.metrics_router, prefix="/api/metrics", tags=["Platform"], dependencies=signed_in)
app.include_router(notifications.notifications_router, prefix="/api/notifications", tags=["Notifications"],
                   dependencies=signed_in)
app.include_router(preferences.preferences_router, prefix="/api/preferences", tags=["Preferences"], dependencies=signed_in)

# ---------------------------------------------------------------------------
# Root & health endpoints
# ---------------------------------------------------------------------------
@app.get("/", tags=["Meta"], include_in_schema=False)
async def root() -> dict:
    """Redirect hint for the API root."""
    return {
        "application": settings.APP_NAME,
        "version": settings.APP_VERSION,
        "docs": "/api/docs",
        "health": "/health",
    }


@app.get(
    "/health",
    tags=["Meta"],
    summary="Health check",
    description=(
        "Returns HTTP 200 when the application is ready to serve requests. "
        "Used by Docker HEALTHCHECK, Kubernetes liveness probes, and "
        "monitoring services."
    ),
)
async def health() -> dict:
    """Application health check (liveness: the process answers)."""
    return {
        "status": "healthy",
        "application": settings.APP_NAME,
        "version": settings.APP_VERSION,
        "environment": settings.ENVIRONMENT,
        "backend": "healthy",
        "browser_engine": "healthy",
        "planner": "healthy",
        "runtime": "healthy",
        "plugins": "healthy"
    }


@app.get(
    "/health/ready",
    tags=["Meta"],
    summary="Readiness check",
    description=(
        "HTTP 200 when the database answers and (JOBS_RUNNER=worker) a job "
        "worker has sent a heartbeat recently; 503 otherwise."
    ),
)
def ready() -> JSONResponse:
    """Readiness: can a submitted task actually run?"""
    body: dict = {"jobs_runner": settings.JOBS_RUNNER}
    ok = True
    workers: list = []
    try:
        workers = live_workers(get_job_store(), settings.WORKER_STALE_SECONDS)
        body["database"] = "ok"
    except Exception:
        logger.exception("Readiness check: database unreachable")
        body["database"] = "unreachable"
        ok = False
    if settings.JOBS_RUNNER == "worker":
        body["worker"] = "ok" if workers else "not running"
        ok = ok and bool(workers)
    else:
        body["worker"] = "not used: jobs run in the API process"
    body["workers"] = len(workers)
    body["status"] = "ready" if ok else "not ready"
    return JSONResponse(body, status_code=200 if ok else 503)
