from functools import lru_cache
from pathlib import Path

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

    # -----------------------------------------------------------------------
    # Auth
    # -----------------------------------------------------------------------
    JWT_SECRET_KEY: str = "changeme-in-production"
    JWT_ALGORITHM: str = "HS256"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 60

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

    # -----------------------------------------------------------------------
    # Logging
    # -----------------------------------------------------------------------
    LOG_LEVEL: str = "INFO"

    model_config = SettingsConfigDict(
        env_file=BASE_DIR / ".env",
        case_sensitive=True,
        extra="ignore",
    )


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
