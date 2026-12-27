from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

BASE_DIR = Path(__file__).resolve().parent.parent.parent


class Settings(BaseSettings):
    """
    Application-wide configuration, loaded from environment variables
    and the ``.env`` file at the project root.
    """

    # -----------------------------------------------------------------------
    # Application
    # -----------------------------------------------------------------------
    APP_NAME: str = "AgentForge"
    APP_VERSION: str = "1.0.0"
    ENVIRONMENT: str = "development"
    DEBUG: bool = True

    # -----------------------------------------------------------------------
    # Server
    # -----------------------------------------------------------------------
    HOST: str = "0.0.0.0"
    PORT: int = 8000

    # -----------------------------------------------------------------------
    # CORS
    # Comma-separated list of allowed origins.
    # Default allows localhost dev servers for React/Vite/Next.js frontends.
    # -----------------------------------------------------------------------
    CORS_ORIGINS: list[str] = [
        "http://localhost:3000",
        "http://localhost:5173",
        "http://localhost:8080",
    ]

    # -----------------------------------------------------------------------
    # Database
    # -----------------------------------------------------------------------
    DATABASE_URL: str = "sqlite:///./agentforge.db"
    # On startup, re-queue jobs a previous process left RUNNING and resume
    # them from their last checkpoint (they relaunch a browser).
    JOBS_RESUME_ON_STARTUP: bool = True
    # Where jobs run (M17). "api": inside the API process, as background
    # tasks (development). "worker": the API only queues them, and the job
    # worker (``python -m app.cli worker``, app/jobs/worker.py) runs them;
    # the worker then does the resuming on its own startup.
    JOBS_RUNNER: Literal["api", "worker"] = "api"
    # The worker's name in its heartbeat. Give it a fixed one in a container,
    # so a restarted worker recognises its own last heartbeat (default:
    # hostname-pid).
    WORKER_NAME: str = ""
    # Jobs one worker runs at once (each has its own browser).
    WORKER_CONCURRENCY: int = 2
    # Seconds between looks for queued jobs, and between heartbeats.
    WORKER_POLL_SECONDS: float = 1.0
    # On stop, seconds the worker lets running jobs finish; jobs still
    # running then are left for the next start to resume from their checkpoint.
    WORKER_SHUTDOWN_GRACE_SECONDS: float = 20.0
    # A worker not heard from in this many seconds counts as down (/health/ready).
    WORKER_STALE_SECONDS: float = 30.0

    # -----------------------------------------------------------------------
    # Watches (M19, app/watches): "tell me when tickets open". A watch runs a
    # read-only check job every WATCH_INTERVAL_SECONDS until what it waits
    # for is there, its date passes or it gives up after WATCH_MAX_ERRORS
    # failed checks in a row. The scheduler looks for due watches every
    # WATCH_POLL_SECONDS (in the worker, or in the API with JOBS_RUNNER=api).
    # -----------------------------------------------------------------------
    WATCH_INTERVAL_SECONDS: int = Field(1800, ge=900)
    WATCH_POLL_SECONDS: float = 30.0
    WATCH_MAX_PER_USER: int = 5
    # Checks running at the same time, over all users: be gentle with sites.
    WATCH_MAX_CHECKS_AT_ONCE: int = 1
    WATCH_MAX_ERRORS: int = 5
    WATCH_MAX_DAYS: int = 30

    # -----------------------------------------------------------------------
    # Sign-in and rate limits (M16, app/auth). Every /api route needs a
    # user's access token (``python -m app.cli users add <name>``). Only the
    # token's hash is stored, so there is no signing secret to configure.
    # -----------------------------------------------------------------------
    # Requests per minute: any API call, per user; requests that may start a
    # job or call the LLM, per user; sign-in attempts, per client address.
    RATE_LIMIT_PER_MINUTE: int = 120
    RATE_LIMIT_TASKS_PER_MINUTE: int = 10
    RATE_LIMIT_SIGNIN_PER_MINUTE: int = 10
    # Days a sign-in cookie lasts in the browser.
    SESSION_COOKIE_DAYS: int = 7
    # Progress streams one user may have open at once (0: no limit).
    STREAMS_PER_USER: int = 5

    @property
    def is_production(self) -> bool:
        return self.ENVIRONMENT.strip().lower() == "production"

    # -----------------------------------------------------------------------
    # LLM / AI (app/llm). Optional: with no key the app uses its rules only.
    # Providers: gemini, groq, openrouter, openai, or any OpenAI-compatible
    # service with LLM_BASE_URL. A provider needs both a key and a model.
    # The fallback provider is tried when the primary fails or hits a limit.
    # -----------------------------------------------------------------------
    LLM_PROVIDER: str = "gemini"
    LLM_API_KEY: str = ""
    LLM_MODEL: str = ""
    LLM_BASE_URL: str = ""
    LLM_FALLBACK_PROVIDER: str = "groq"
    LLM_FALLBACK_API_KEY: str = ""
    LLM_FALLBACK_MODEL: str = ""
    LLM_FALLBACK_BASE_URL: str = ""
    # json_schema | json_object | none; empty = the provider's default.
    LLM_JSON_MODE: str = ""
    LLM_TIMEOUT_SECONDS: float = 20.0
    LLM_MAX_RETRIES: int = 2
    # Per job (or per API request). 0 calls disables the LLM.
    LLM_JOB_MAX_CALLS: int = 10
    LLM_JOB_MAX_TOKENS: int = 40000
    # Dollars of paid LLM calls per job. Calls that cost nothing (free tiers)
    # never count against it.
    LLM_JOB_MAX_COST_USD: float = 0.05
    BOOKING_DECISION_MODE: str = "deterministic"

    # -----------------------------------------------------------------------
    # Browser Engine
    # -----------------------------------------------------------------------
    BROWSER_NAME: str = "chromium"
    HEADLESS: bool = True
    BROWSER_TIMEOUT: int = 30000

    # -----------------------------------------------------------------------
    # BookMyShow plugin
    # Where the plugin opens the site. Tests point this at the local fixture
    # site (tests/fixture_site); nothing else needs to change.
    # -----------------------------------------------------------------------
    BOOKMYSHOW_BASE_URL: str = "https://in.bookmyshow.com"
    # The store the price-check plugin searches (M10). Empty: not configured;
    # tests point it at the local fixture shop.
    PRICECHECK_STORE_URL: str = ""

    # -----------------------------------------------------------------------
    # Failure recovery (M11). LLM calls also count against LLM_JOB_MAX_*.
    # -----------------------------------------------------------------------
    # Agent turns (one LLM call each) to repair one failed step.
    RECOVERY_MAX_TURNS: int = 4
    # Failed steps one job run may try to repair. 0 turns recovery off.
    RECOVERY_MAX_STEPS: int = 3
    # Milliseconds a recovery click waits for its element.
    RECOVERY_ACTION_TIMEOUT_MS: int = 5000
    # Send a screenshot with the page structure (vision models only).
    RECOVERY_SCREENSHOTS: bool = True

    # -----------------------------------------------------------------------
    # Artifacts (screenshots, traces, page dumps). Git-ignored.
    # -----------------------------------------------------------------------
    ARTIFACTS_DIR: Path = BASE_DIR / "artifacts"
    # One screenshot after each step of a job, shown as the job's progress
    # (M13). Files under JOB_SCREENSHOTS_DIR/<job id>/.
    JOB_SCREENSHOTS: bool = True
    JOB_SCREENSHOTS_DIR: Path = BASE_DIR / "artifacts" / "jobs"
    # Screenshots of finished jobs are deleted after this many days (M14);
    # they can show personal details typed into the page. 0 keeps them.
    JOB_SCREENSHOTS_KEEP_DAYS: int = 7

    # -----------------------------------------------------------------------
    # Job guardrails (M14)
    # -----------------------------------------------------------------------
    # Seconds a job may spend running, summed over all its runs (time spent
    # waiting for an answer or an approval does not count). The job stops at
    # the next step boundary; JOB_HARD_STOP_GRACE_SECONDS later it is stopped
    # wherever it is.
    JOB_MAX_RUN_SECONDS: float = 600.0
    JOB_HARD_STOP_GRACE_SECONDS: float = 30.0
    # No ticket is ever bought above this price, whatever the request says.
    # The request's own max_price can only lower it.
    MAX_TICKET_PRICE: float = 2000.0

    # -----------------------------------------------------------------------
    # Logging
    # -----------------------------------------------------------------------
    LOG_LEVEL: str = "INFO"
    # JSON lines, one per record, with the job id of the job that logged it.
    LOG_DIR: Path = BASE_DIR / "logs"
    LOG_TO_FILE: bool = True

    model_config = SettingsConfigDict(
        env_file=BASE_DIR / ".env",
        case_sensitive=True,
        extra="ignore",
    )


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
