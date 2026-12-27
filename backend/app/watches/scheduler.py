"""The watch scheduler (M19): "tell me when tickets open".

``tick(now)`` is called every few seconds by whoever runs jobs: the API
(JOBS_RUNNER=api, a loop in the lifespan) or the worker (its poll hook). One
tick does two things, both safe to repeat and to race with itself:

1. Finish checks. A watch whose check job has ended is classified by its
   plugin (``WatchSpec.classify``):
   - open: the watch FIRES. The task's full explore (the same read-only
     workflow a normal request runs) is started, so the options are waiting
     in the task, and the owner is notified. Nothing is chosen or booked.
   - not yet: the next check is due ``interval`` later.
   - error: counted; ``WATCH_MAX_ERRORS`` in a row stop the watch.
   - stuck (the check asked a question): stopped at once; asking again every
     half hour would not help.
2. Start due checks: expire watches past their date, then claim (a
   conditional update, so two ticks never both start one) and queue at most
   ``WATCH_MAX_CHECKS_AT_ONCE`` cheap read-only checks.

Only read-only workflows run: checks and the fired explore are both the
plugin's default workflow, always a dry run. Notifications stay in this
app's database (app.notifications); nothing leaves the server.
"""

from __future__ import annotations

import logging
import time as clock
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Optional, Sequence
from uuid import uuid4

from app.conversation.store import StaleTask, TaskStore
from app.jobs.runner import JobConflict, cancel_job
from app.jobs.states import FINAL_STATES, JobState
from app.jobs.store import JobStore
from app.notifications.store import NotificationStore
from app.plugins.interfaces.manifest import PluginManifest, WatchCheck, WatchSpec
from app.watches.store import StaleWatch, Watch, WatchStatus, WatchStore

logger = logging.getLogger(__name__)

_WAITING = frozenset({JobState.AWAITING_INPUT, JobState.AWAITING_APPROVAL})


class WatchScheduler:
    def __init__(
        self,
        watches: WatchStore,
        jobs: JobStore,
        tasks: TaskStore,
        manifests: Callable[[], Sequence[PluginManifest]],
        notifications: NotificationStore,
        settings: Any = None,
    ) -> None:
        if settings is None:
            from app.core.config import settings
        self._watches = watches
        self._jobs = jobs
        self._tasks = tasks
        self._manifests = manifests
        self._notifications = notifications
        self._settings = settings
        self._last_tick: Optional[float] = None

    # ------------------------------------------------------------------
    def tick_if_due(self) -> list[str]:
        """``tick`` at most every WATCH_POLL_SECONDS; never raises."""
        now = clock.monotonic()
        if self._last_tick is not None and now - self._last_tick < float(self._settings.WATCH_POLL_SECONDS):
            return []
        self._last_tick = now
        try:
            return self.tick()
        except Exception:  # the database may be briefly unreachable
            logger.exception("Watch scheduler: tick failed")
            return []

    def tick(self, now: Optional[datetime] = None) -> list[str]:
        """One round. Returns the ids of the jobs it queued (to run them here)."""
        now = now or datetime.now(timezone.utc)
        started: list[str] = []
        active = self._watches.list(active=True)
        for watch in active:
            if watch.check_job_id:
                job_id = self._finish_check(watch, now)
                if job_id:
                    started.append(job_id)
        checking = sum(1 for w in self._watches.list(active=True) if w.check_job_id)
        room = int(self._settings.WATCH_MAX_CHECKS_AT_ONCE) - checking
        for watch in self._watches.list(active=True):
            if watch.check_job_id:
                continue
            if now >= watch.expires_at:
                self._expire(watch)
                continue
            if room <= 0 or watch.next_check_at > now:
                continue
            job_id = self._start_check(watch, now)
            if job_id:
                started.append(job_id)
                room -= 1
        return started

    # ------------------------------------------------------------ checks
    def _spec(self, plugin: str) -> Optional[tuple[PluginManifest, WatchSpec]]:
        manifest = next((m for m in self._manifests() if m.name == plugin), None)
        if manifest is None or manifest.conversation is None or manifest.conversation.watch is None:
            return None
        return manifest, manifest.conversation.watch

    def _start_check(self, watch: Watch, now: datetime) -> Optional[str]:
        found = self._spec(watch.plugin)
        if found is None:
            self._stop(watch, "The plugin that watched this is no longer installed.")
            return None
        manifest, spec = found
        job_id = str(uuid4())
        if not self._watches.claim_check(watch.id, job_id, now):
            return None  # someone else started it, or it changed
        self._jobs.create(
            job_id, input=spec.check_input(watch.input), dry_run=True, plugin=manifest.name,
            workflow=manifest.default_workflow, owner=watch.owner,
        )
        logger.info("Watch %s: check %s queued", watch.id, job_id)
        return job_id

    def _finish_check(self, watch: Watch, now: datetime) -> Optional[str]:
        job = self._jobs.get(watch.check_job_id) if watch.check_job_id else None
        found = self._spec(watch.plugin)
        if found is None:
            self._stop(watch, "The plugin that watched this is no longer installed.")
            return None
        manifest, spec = found
        if job is None:
            check = WatchCheck(outcome="error", reason="The check was lost.")
        elif job.state in _WAITING:
            check = spec.classify(job.state.value, job.result, list(job.errors))
            try:
                cancel_job(self._jobs, job.id)
            except (JobConflict, KeyError):
                pass
        elif job.state in FINAL_STATES:
            check = spec.classify(job.state.value, job.result, list(job.errors))
        else:
            return None  # still running
        base = {"check_job_id": None, "checks": watch.checks + 1, "last_checked_at": now,
                "last_outcome": check.outcome, "last_reason": check.reason or None}
        if check.outcome == "open":
            return self._fire(watch, manifest, spec, base)
        if check.outcome == "not_yet":
            self._update(watch, errors_in_row=0, next_check_at=now + timedelta(seconds=watch.interval_seconds),
                         **base)
            return None
        if check.outcome == "stuck":
            self._stop(watch, "The check needed an answer I can't give on my own: "
                       f"{check.reason or 'it asked a question'}.", **base)
            return None
        errors = watch.errors_in_row + 1
        if errors >= int(self._settings.WATCH_MAX_ERRORS):
            self._stop(watch, f"The last {errors} checks failed ({check.reason or 'unknown error'}).", **base)
            return None
        self._update(watch, errors_in_row=errors,
                     next_check_at=now + timedelta(seconds=watch.interval_seconds), **base)
        return None

    # -------------------------------------------------------- transitions
    def _update(self, watch: Watch, **fields: Any) -> Optional[Watch]:
        try:
            return self._watches.update(watch.id, watch.version, **fields)
        except StaleWatch:
            return None  # cancelled or changed meanwhile: the next tick reads it again

    def _fire(self, watch: Watch, manifest: PluginManifest, spec: WatchSpec, base: dict[str, Any]) -> Optional[str]:
        if self._update(watch, status=WatchStatus.FIRED, **base) is None:
            return None
        what = spec.describe(watch.input)
        job_id = str(uuid4())
        reply = (f"Tickets for {what} are open. I'm looking up the shows now; "
                 "choose one when they appear. Nothing is booked without you.")
        if not self._set_task(watch.task_id, explore_job_id=job_id, outcome=None, reply=reply, message=reply):
            return None  # the user stopped it meanwhile
        self._jobs.create(
            job_id, input=dict(watch.input), dry_run=True, plugin=manifest.name,
            workflow=manifest.default_workflow, owner=watch.owner,
        )
        self._notify(watch, "Tickets are open", f"Tickets for {what} are open. Choose a show.")
        logger.info("Watch %s fired: explore %s queued", watch.id, job_id)
        return job_id

    def _expire(self, watch: Watch) -> None:
        if self._update(watch, status=WatchStatus.EXPIRED, check_job_id=None) is None:
            return
        found = self._spec(watch.plugin)
        what = found[1].describe(watch.input) if found else "your request"
        text = f"Tickets for {what} didn't open in time; I've stopped watching."
        self._set_task(watch.task_id, outcome="watch_expired", reply=text, message=text)
        self._notify(watch, "Stopped watching", text)

    def _stop(self, watch: Watch, why: str, **fields: Any) -> None:
        fields.setdefault("check_job_id", None)
        if self._update(watch, status=WatchStatus.STOPPED, **fields) is None:
            return
        text = f"I've stopped watching. {why}"
        self._set_task(watch.task_id, outcome="watch_stopped", reply=text, message=text)
        self._notify(watch, "Stopped watching", text)

    def _set_task(self, task_id: str, *, message: str, **fields: Any) -> bool:
        """Update the task while it is still watching; False if the user ended it."""
        for _ in range(3):
            task = self._tasks.get(task_id)
            if task is None or task.outcome != "watching":
                return False
            try:
                self._tasks.update(task.id, task.version, messages=[*task.messages, {"role": "assistant",
                                   "text": message}], **fields)
                return True
            except StaleTask:
                continue
        return False

    def _notify(self, watch: Watch, title: str, text: str) -> None:
        try:
            self._notifications.add(watch.owner, title, text, task_id=watch.task_id)
        except Exception:
            logger.exception("Watch %s: could not save a notification", watch.id)
