"""
Screenshots of a job's browser: one after each step, and one when the run ends.

They are files under ``settings.JOB_SCREENSHOTS_DIR/<job id>/`` named
``<index>-<step>.jpg``, so they outlive the process and a resumed job keeps
numbering where it stopped. The recorder listens on the event bus for the
job's step events; it knows no plugin. A failed screenshot is logged and
never fails the job.

Screenshots can show what was typed into the page (for example contact
details on a checkout page). They are served only through the task API, and
:func:`prune_screenshots` deletes those of finished jobs after
``JOB_SCREENSHOTS_KEEP_DAYS`` (M14).
"""

from __future__ import annotations

import asyncio
import logging
import re
import shutil
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional

from app.browser_engine.models.screenshot_options import ScreenshotOptions
from app.browser_engine.models.screenshot_type import ScreenshotType
from app.core.config import settings
from app.runtime.events.event_handlers import EventHandler
from app.runtime.events.event_types import WorkflowEventType
from app.runtime.events.workflow_event import WorkflowEvent

logger = logging.getLogger(__name__)

MAX_PER_JOB = 40
JPEG_QUALITY = 60
END_LABEL = "end"

# Events after which the page is worth a picture.
_STEP_ENDS = {
    WorkflowEventType.TASK_COMPLETED,
    WorkflowEventType.TASK_FAILED,
    WorkflowEventType.WORKFLOW_NEEDS_INPUT,
}
_JOB_ID = re.compile(r"^[A-Za-z0-9-]{1,64}$")
_FILE = re.compile(r"^(\d{3})-([a-z0-9_.-]{1,60})\.jpg$")
_UNSAFE = re.compile(r"[^a-z0-9_.-]+")


def _job_dir(job_id: str) -> Optional[Path]:
    if not _JOB_ID.match(job_id or ""):
        return None
    return Path(settings.JOB_SCREENSHOTS_DIR) / job_id


def _label(step: str) -> str:
    return (_UNSAFE.sub("_", (step or "step").lower()).strip("_.") or "step")[:60]


def list_screenshots(job_id: str) -> list[dict[str, Any]]:
    """The job's screenshots, oldest first: ``[{"index", "step"}]``."""
    folder = _job_dir(job_id)
    if folder is None or not folder.is_dir():
        return []
    shots = []
    for path in folder.iterdir():
        match = _FILE.match(path.name)
        if match:
            shots.append({"index": int(match.group(1)), "step": match.group(2)})
    return sorted(shots, key=lambda s: s["index"])


def screenshot_file(job_id: str, index: int) -> Optional[Path]:
    """The file of screenshot ``index`` of the job, or None."""
    folder = _job_dir(job_id)
    if folder is None or not folder.is_dir() or index < 0:
        return None
    prefix = f"{index:03d}-"
    for path in folder.iterdir():
        if path.name.startswith(prefix) and _FILE.match(path.name):
            return path
    return None


def prune_screenshots(store: Any, now: Optional[datetime] = None) -> list[str]:
    """Delete the screenshots of finished jobs older than the keep period.

    A job's folder goes once the job is final and last changed more than
    ``JOB_SCREENSHOTS_KEEP_DAYS`` ago; a folder whose job no longer exists
    goes once it is that old itself. Jobs still running or waiting keep
    theirs. Returns the job ids whose folders were deleted.
    """
    days = int(settings.JOB_SCREENSHOTS_KEEP_DAYS)
    root = Path(settings.JOB_SCREENSHOTS_DIR)
    if days <= 0 or not root.is_dir():
        return []
    cutoff = (now or datetime.now(timezone.utc)) - timedelta(days=days)
    removed: list[str] = []
    for folder in root.iterdir():
        if not folder.is_dir() or not _JOB_ID.match(folder.name):
            continue  # not ours: never touched
        job = store.get(folder.name)
        if job is not None:
            changed = job.updated_at or job.created_at
            if not job.state.is_final or changed is None or changed > cutoff:
                continue
        else:
            modified = datetime.fromtimestamp(folder.stat().st_mtime, timezone.utc)
            if modified > cutoff:
                continue
        try:
            shutil.rmtree(folder)
        except OSError as exc:
            logger.warning("Could not delete the screenshots of job %s: %s", folder.name, exc)
            continue
        removed.append(folder.name)
    if removed:
        logger.info("Deleted the screenshots of %d finished job(s)", len(removed))
    return removed


class ScreenshotRecorder(EventHandler):
    """Subscribe it to the event bus while the job's page is open; call
    :meth:`finish` before the browser closes."""

    def __init__(self, page: Any, job_id: str) -> None:
        self._page = page
        self._job_id = job_id
        self._folder = _job_dir(job_id)
        existing = list_screenshots(job_id)
        self._next = (existing[-1]["index"] + 1) if existing else 0
        self._pending: list[asyncio.Task] = []

    def handle(self, event: Any) -> None:
        if (
            isinstance(event, WorkflowEvent)
            and event.execution_id == self._job_id
            and event.event_type in _STEP_ENDS
        ):
            self._schedule(event.task_name or "step")

    def _schedule(self, step: str) -> Optional[asyncio.Task]:
        if self._folder is None or not settings.JOB_SCREENSHOTS or self._next >= MAX_PER_JOB:
            return None
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:  # published outside the job's event loop
            return None
        index, self._next = self._next, self._next + 1
        task = loop.create_task(self._capture(index, _label(step)))
        self._pending.append(task)
        return task

    async def _capture(self, index: int, label: str) -> None:
        assert self._folder is not None
        final = self._folder / f"{index:03d}-{label}.jpg"
        partial = final.with_name(final.name + ".part")  # never listed or served
        try:
            self._folder.mkdir(parents=True, exist_ok=True)
            await self._page.screenshot(
                ScreenshotOptions(path=partial, image_type=ScreenshotType.JPEG, quality=JPEG_QUALITY)
            )
            partial.replace(final)
        except Exception as exc:  # a picture never fails the job
            logger.warning("Screenshot %d of job %s failed: %s", index, self._job_id, exc)

    async def finish(self) -> None:
        """Wait for the step screenshots, then take the last one."""
        self._schedule(END_LABEL)
        if self._pending:
            await asyncio.gather(*self._pending, return_exceptions=True)
        self._pending.clear()
