"""M16: secrets come only from the environment, and never reach the logs."""

from __future__ import annotations

import json
import logging
import re
import subprocess
from pathlib import Path

import pytest

from app.core.config import BASE_DIR, Settings, settings
from app.core import redact as redact_module
from app.core.redact import MASK, SECRET_NAME, redact, remember_secrets, secret_values
from tests.security.conftest import headers

REPO = BASE_DIR.parent
# Fakes shaped like the real thing (never real keys).
FAKE_GEMINI = "AIza" + "F" * 35
FAKE_GROQ = "gsk_" + "f" * 40
FAKE_OPENROUTER = "sk-or-v1-" + "0" * 40
FAKE_DB_PASSWORD = "db-pass-f4k3"
KEY_SHAPES = re.compile(r"AIza[0-9A-Za-z_-]{35}|gsk_[0-9A-Za-z]{40,}|sk-or-v1-[0-9a-f]{40,}|sk-proj-[0-9A-Za-z_-]{20,}")


def test_secret_settings_have_no_default_value():
    for name, field in Settings.model_fields.items():
        if SECRET_NAME.search(name):
            assert field.default in ("", None), f"{name} has a default value"


def test_the_env_file_is_ignored_by_git():
    for name in ("backend/.env", ".env", "frontend/.env"):
        found = subprocess.run(["git", "check-ignore", "-q", name], cwd=REPO, capture_output=True)
        assert found.returncode == 0, name


def test_no_tracked_file_holds_something_shaped_like_an_api_key():
    listed = subprocess.run(["git", "ls-files", "-z"], cwd=REPO, capture_output=True, check=True)
    hits = []
    for name in filter(None, listed.stdout.decode("utf-8").split("\0")):
        path = REPO / name
        if not path.is_file() or path.stat().st_size > 2_000_000:
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        if KEY_SHAPES.search(text):
            hits.append(name)
    assert hits == []
    # This test's own fakes are built at run time, so they never match above.
    assert KEY_SHAPES.search(FAKE_GEMINI) and KEY_SHAPES.search(FAKE_GROQ)


@pytest.fixture
def secret_settings(monkeypatch):
    monkeypatch.setattr(settings, "LLM_API_KEY", FAKE_GEMINI)
    monkeypatch.setattr(settings, "LLM_FALLBACK_API_KEY", FAKE_GROQ)
    monkeypatch.setattr(settings, "DATABASE_URL", f"postgresql+psycopg2://agent:{FAKE_DB_PASSWORD}@db:5432/af")
    remember_secrets(settings)
    yield settings
    redact_module._values = None  # read again from the real settings next time


def test_the_secret_settings_are_known(secret_settings):
    found = secret_values(secret_settings)
    assert FAKE_GEMINI in found and FAKE_GROQ in found and FAKE_DB_PASSWORD in found


@pytest.mark.parametrize(
    "text,secret",
    [
        (f"calling gemini with {FAKE_GEMINI}", FAKE_GEMINI),
        (f"groq said no to {FAKE_GROQ}", FAKE_GROQ),
        (f"Authorization: Bearer {FAKE_OPENROUTER}", FAKE_OPENROUTER),
        ("header Bearer abcdefgh12345678.zz", "abcdefgh12345678.zz"),
        ("token af_" + "x" * 43 + " refused", "af_" + "x" * 43),
        ("GET https://example.test/v1/models?key=SeCrEt123&alt=json", "SeCrEt123"),
        (f"could not connect to postgresql://agent:{FAKE_DB_PASSWORD}@db/af", FAKE_DB_PASSWORD),
        ("postgresql://u:other-pass@h/db", "other-pass"),
    ],
)
def test_redact_masks_secrets(secret_settings, text, secret):
    masked = redact(text)
    assert secret not in masked and MASK in masked


def test_redact_leaves_ordinary_text_alone(secret_settings):
    for text in ("2 tickets for Dune at 7:30 PM", "https://in.bookmyshow.com/explore/home/mumbai", "skip-step"):
        assert redact(text) == text


def test_logs_contain_no_secrets(capsys, secret_settings, tmp_path, monkeypatch, anon, users):
    from app.core.logger import configure_logging, logger, reset_logging

    monkeypatch.setattr(secret_settings, "LOG_TO_FILE", True)
    monkeypatch.setattr(secret_settings, "LOG_DIR", tmp_path / "logs")
    log_file = configure_logging(secret_settings)
    try:
        logging.getLogger("app.llm.test").warning("provider refused key %s", FAKE_GEMINI)
        logger.info(f"fallback key {FAKE_GROQ} and url {secret_settings.DATABASE_URL}")
        try:
            raise RuntimeError(f"401 for Bearer {FAKE_OPENROUTER}")
        except RuntimeError:
            logging.getLogger("app.jobs.test").exception("job failed")
        # A real request with a user's token: the token is not logged.
        anon.get("/api/plugins", headers=headers(users["asha"]))
        anon.get("/api/plugins", headers={"Authorization": f"Bearer {users['asha']}x"})
    finally:
        reset_logging()
    written = log_file.read_text(encoding="utf-8")
    console = capsys.readouterr().err
    lines = [json.loads(line) for line in written.splitlines()]
    assert any("provider refused key" in e["message"] for e in lines)
    assert any("exception" in e and MASK in e["exception"] for e in lines)
    for secret in (FAKE_GEMINI, FAKE_GROQ, FAKE_OPENROUTER, FAKE_DB_PASSWORD, users["asha"], users["ben"]):
        assert secret not in written and secret not in console


def test_job_errors_and_trace_messages_are_stored_redacted(secret_settings, job_store):
    from app.jobs.store import JobEvent

    job_store.create("j1", input={}, dry_run=True, plugin="p", workflow="w")
    job_store.update("j1", errors=[f"LLM call failed: invalid key {FAKE_GEMINI}"])
    job_store.add_event("j1", JobEvent("llm_call", None, f"refused {FAKE_GROQ}", {"error": f"Bearer {FAKE_OPENROUTER}"}))
    job = job_store.get("j1")
    event = job_store.events("j1")[-1]
    stored = json.dumps([job.errors, event.message, event.data])
    for secret in (FAKE_GEMINI, FAKE_GROQ, FAKE_OPENROUTER):
        assert secret not in stored
    assert MASK in job.errors[0]


def test_no_module_reads_the_env_file_itself():
    """Settings is the one reader of .env and the environment."""
    offenders = []
    for path in (BASE_DIR / "app").rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        if re.search(r"load_dotenv|os\.environ\[|os\.getenv\(|os\.environ\.get\(", text):
            offenders.append(str(path.relative_to(BASE_DIR)))
    assert offenders == [], offenders


def test_the_api_description_is_hidden_in_production():
    import importlib

    import app.main as main

    original = settings.ENVIRONMENT
    try:
        settings.ENVIRONMENT = "production"
        reloaded = importlib.reload(main)
        assert reloaded.app.openapi_url is None and reloaded.app.docs_url is None
    finally:
        settings.ENVIRONMENT = original
        importlib.reload(main)
    assert Path(main.__file__).name == "main.py" and main.app.docs_url == "/api/docs"
