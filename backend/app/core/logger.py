"""
Logging for AgentForge (M14).

Every record, whether written with loguru (``from app.core.logger import
logger``) or the standard library (``logging.getLogger(__name__)``, used by
most modules), goes through loguru once :func:`configure_logging` has run
(the app calls it at startup; importing this module changes nothing):

* the console gets readable lines, with the job id when a job logged it;
* ``settings.LOG_DIR / agentforge.jsonl`` (when ``LOG_TO_FILE``) gets one JSON
  object per line: ``ts``, ``level``, ``logger``, ``message``, ``job_id``,
  ``step`` and, for errors, ``exception``.

The job runner sets :data:`job_id_var` while a job runs and the job's
checkpointer sets :data:`step_var` while a step runs, so every line a job
writes can be found by its id.
"""

from __future__ import annotations

import contextvars
import json
import logging
import sys
import traceback
from pathlib import Path
from typing import Any, Optional

from loguru import logger

from app.core.redact import redact, remember_secrets

job_id_var: contextvars.ContextVar[Optional[str]] = contextvars.ContextVar("job_id", default=None)
step_var: contextvars.ContextVar[Optional[str]] = contextvars.ContextVar("step", default=None)

LOG_FILE_NAME = "agentforge.jsonl"
_CONSOLE_FORMAT = "{time:YYYY-MM-DD HH:mm:ss} | {level: <8} | {extra[job_tag]}{extra[logger]} | {message}\n"


# Formats are functions so loguru adds nothing of its own (with a string it
# appends the traceback, which would break the JSON lines).
def _console_format(record: dict[str, Any]) -> str:
    # The traceback, redacted in _patch (loguru's own {exception} is not).
    return _CONSOLE_FORMAT + ("{extra[traceback]}" if record["exception"] else "")


def _json_format(record: dict[str, Any]) -> str:
    return "{extra[json]}\n"


def _patch(record: dict[str, Any]) -> None:
    record["message"] = redact(record["message"])
    extra = record["extra"]
    extra.setdefault("logger", record["name"])
    job_id = extra.setdefault("job_id", job_id_var.get())
    step = extra.setdefault("step", step_var.get())
    extra["job_tag"] = f"job={job_id} " if job_id else ""
    entry: dict[str, Any] = {
        "ts": record["time"].isoformat(),
        "level": record["level"].name,
        "logger": extra["logger"],
        "message": record["message"],
        "job_id": job_id,
        "step": step,
    }
    exc = record["exception"]
    extra["traceback"] = ""
    if exc is not None and exc.type is not None:
        entry["exception"] = redact(f"{exc.type.__name__}: {exc.value}")
        extra["traceback"] = redact("".join(traceback.format_exception(exc.type, exc.value, exc.traceback)))
    extra["json"] = json.dumps(entry, ensure_ascii=False, default=str)


class InterceptHandler(logging.Handler):
    """Sends standard-library records to loguru."""

    def emit(self, record: logging.LogRecord) -> None:
        try:
            level: Any = logger.level(record.levelname).name
        except ValueError:
            level = record.levelno
        logger.bind(logger=record.name).opt(exception=record.exc_info).log(level, record.getMessage())


def _console(message: Any) -> None:
    # Looked up on every write: test runners and servers swap sys.stderr.
    sys.stderr.write(str(message))


def configure_logging(settings: Any = None) -> Optional[Path]:
    """Install the sinks. Safe to call again (it replaces them).

    Returns the JSON log file, or None when file logging is off.
    """
    if settings is None:
        from app.core.config import settings
    level = str(settings.LOG_LEVEL).upper()
    remember_secrets(settings)
    logger.remove()
    logger.configure(patcher=_patch)
    # diagnose=False: tracebacks never show variable values (they can hold secrets).
    logger.add(
        _console, level=level, format=_console_format, colorize=False, backtrace=False, diagnose=False
    )
    log_file: Optional[Path] = None
    if settings.LOG_TO_FILE:
        log_file = Path(settings.LOG_DIR) / LOG_FILE_NAME
        log_file.parent.mkdir(parents=True, exist_ok=True)
        logger.add(
            log_file,
            level=level,
            format=_json_format,
            backtrace=False,
            diagnose=False,
            rotation="10 MB",
            retention="30 days",
            encoding="utf-8",
        )
    root = logging.getLogger()
    for handler in list(root.handlers):
        if isinstance(handler, InterceptHandler):
            root.removeHandler(handler)
    root.addHandler(InterceptHandler())
    root.setLevel(level)
    for name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        logging.getLogger(name).handlers = []
        logging.getLogger(name).propagate = True
    return log_file


def reset_logging() -> None:
    """Undo :func:`configure_logging` (tests)."""
    root = logging.getLogger()
    for handler in list(root.handlers):
        if isinstance(handler, InterceptHandler):
            root.removeHandler(handler)
    logger.remove()
    logger.configure(patcher=lambda record: None)
    logger.add(sys.stderr)


def contextual_logger():
    """The loguru logger bound to the current job and step."""
    return logger.bind(job_id=job_id_var.get(), step=step_var.get())


__all__ = [
    "configure_logging",
    "contextual_logger",
    "job_id_var",
    "logger",
    "reset_logging",
    "step_var",
]
