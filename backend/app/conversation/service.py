"""The conversation: one request from words to a finished job (M12).

    message ─► route ─► CLARIFYING ◄─► answer
                 │           │ (input complete)
                 │           ▼
                 │       EXPLORING  (the plugin's read-only default workflow)
                 │           │
                 │           ├─► AWAITING_INPUT ─► answer ─► EXPLORING
                 │           ▼
                 │       CHOOSING ─► choose ─► COMMITTING (the commit workflow)
                 │           │                    │
                 │           │                    ├─► AWAITING_INPUT ─► answer
                 │           │                    ├─► AWAITING_APPROVAL ─► approve
                 │           ▼                    ▼
                 └─► UNSUPPORTED     DONE | FAILED | CANCELLED

A plugin with no commit workflow (or an explore that found nothing to
choose) goes from EXPLORING straight to DONE. A message about saved
preferences ("remember my city is Chennai", M18) changes them and ends at
DONE without a job; a request fills what it leaves out from them.

A request to be told when something opens ("tell me when tickets open",
M19) is clarified the same way, then WATCHING: a watch checks it on a
schedule (app/watches) and, once it is open, starts the explore of this
same conversation, which goes on from EXPLORING as above. ``cancel`` works at every
stage that is not final.

The stage is never stored. ``stage_of`` works it out from the conversation
row and its current job, so every job state is visible here as it is in the
job machine. Nothing in this module names a plugin: what to ask, what the
options are and how a choice becomes a commit come from the plugin's
manifest (``ConversationSpec``).

Every operation returns the task and the ids of the jobs the caller must
start; the API starts them in the background.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from datetime import date, datetime, time, timedelta, timezone
from enum import Enum
from typing import Any, Optional
from uuid import uuid4

from pydantic import ValidationError

from app.jobs.runner import JobConflict, answer_job, approve_job, cancel_job
from app.jobs.states import JobState
from app.jobs.store import Job, JobStore
from app.plugins.interfaces.manifest import ChoiceRejected, InputRejected, PluginManifest
from app.preferences import PreferenceStore, is_preference_message
from app.watches.intent import is_watch_message
from app.watches.store import StaleWatch, WatchStatus, WatchStore
from app.routing import PluginRouter
from app.understanding.clarify import pick_choice
from app.understanding.slots import Choice

from app.conversation.store import StaleTask, Task, TaskNotFound, TaskStore

logger = logging.getLogger(__name__)


class Stage(str, Enum):
    CLARIFYING = "CLARIFYING"
    WATCHING = "WATCHING"
    EXPLORING = "EXPLORING"
    AWAITING_INPUT = "AWAITING_INPUT"
    CHOOSING = "CHOOSING"
    COMMITTING = "COMMITTING"
    AWAITING_APPROVAL = "AWAITING_APPROVAL"
    DONE = "DONE"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"
    UNSUPPORTED = "UNSUPPORTED"

    @property
    def is_final(self) -> bool:
        return self in FINAL_STAGES

    @property
    def is_working(self) -> bool:
        return self in (Stage.EXPLORING, Stage.COMMITTING)


FINAL_STAGES = frozenset({Stage.DONE, Stage.FAILED, Stage.CANCELLED, Stage.UNSUPPORTED})

PLUGIN_SLOT = "plugin"


class TaskConflict(Exception):
    """The request does not fit the conversation's stage (HTTP 409)."""


class TaskRejected(Exception):
    """The request fits the stage but its content cannot be used (HTTP 422)."""


# ---------------------------------------------------------------------------
# Where a conversation stands
# ---------------------------------------------------------------------------
def current_job_id(task: Task) -> Optional[str]:
    return task.commit_job_id or task.explore_job_id


def stage_of(task: Task, job: Optional[Job], manifest: Optional[PluginManifest]) -> Stage:
    if task.outcome == "unsupported":
        return Stage.UNSUPPORTED
    if task.outcome == "cancelled":
        return Stage.CANCELLED
    if task.outcome in ("remembered", "watch_expired"):
        return Stage.DONE
    if task.outcome == "watching":
        return Stage.WATCHING
    if task.outcome == "watch_stopped":
        return Stage.FAILED
    if current_job_id(task) is None:
        return Stage.CLARIFYING
    if job is None:
        return Stage.FAILED
    committing = task.commit_job_id is not None
    state = job.state
    if state in (JobState.QUEUED, JobState.RUNNING):
        return Stage.COMMITTING if committing else Stage.EXPLORING
    if state is JobState.AWAITING_INPUT:
        return Stage.AWAITING_INPUT
    if state is JobState.AWAITING_APPROVAL:
        return Stage.AWAITING_APPROVAL
    if state is JobState.FAILED:
        return Stage.FAILED
    if state is JobState.CANCELLED:
        return Stage.CANCELLED
    # COMPLETED
    if committing:
        return Stage.DONE
    spec = manifest.conversation if manifest else None
    if spec and spec.commit_workflow and spec.options(job.result):
        return Stage.CHOOSING
    return Stage.DONE


def _actions(stage: Stage, job: Optional[Job], task: Task) -> list[str]:
    actions = {
        Stage.CLARIFYING: ["answer"],
        Stage.AWAITING_INPUT: ["answer"],
        Stage.CHOOSING: ["choose"],
        Stage.AWAITING_APPROVAL: ["approve"],
    }.get(stage, [])
    if stage is Stage.COMMITTING and job is not None and not job.dry_run and not job.approved:
        actions = ["approve"]  # approving ahead lets it pass the gate without stopping
    if stage is Stage.AWAITING_APPROVAL and job is not None and job.dry_run:
        actions = []
    if not stage.is_final:
        actions.append("cancel")
    return actions


def _notes(job: Optional[Job]) -> list[str]:
    """What a finished job's result asks to tell the user (``data.notes``)."""
    notes = (((job.result if job else None) or {}).get("data") or {}).get("notes") or []
    return [str(n) for n in notes if isinstance(n, str) and n.strip()]


def _reply(stage: Stage, task: Task, job: Optional[Job], options: list[dict[str, Any]]) -> str:
    if stage is Stage.CLARIFYING:
        return (task.question or {}).get("text", "")
    if stage is Stage.WATCHING:
        return task.reply or "Watching."
    if stage is Stage.UNSUPPORTED:
        return task.reply or "I can't do that yet."
    if stage is Stage.EXPLORING:
        return "Looking that up..."
    if stage is Stage.COMMITTING:
        return "Working on your choice..."
    if stage in (Stage.AWAITING_INPUT, Stage.AWAITING_APPROVAL):
        return (job.question if job else None) or ""
    if stage is Stage.CHOOSING:
        return " ".join([f"I found {len(options)} option(s).", *_notes(job), "Which one would you like?"])
    if stage is Stage.DONE:
        if job is None:
            return task.reply or "Done."
        return str((job.result or {}).get("message") or "Done.")
    if stage is Stage.FAILED:
        if job is None:
            return task.reply or "The job behind this task is missing."
        return (job.errors or ["The job failed."])[0]
    return "Cancelled."


# ---------------------------------------------------------------------------
# The service
# ---------------------------------------------------------------------------
class Conversations:
    def __init__(
        self,
        tasks: TaskStore,
        jobs: JobStore,
        manifests: Callable[[], Sequence[PluginManifest]],
        owner: Optional[str] = None,
        preferences: Optional[PreferenceStore] = None,
        watches: Optional[WatchStore] = None,
    ) -> None:
        """``owner``: the signed-in user's id. Tasks and jobs this service
        starts belong to them, and a task of anyone else's is not found. The
        API always passes it; None (no owner check) is for tests and tools.
        ``preferences``: where the owner's saved preferences are (M18); with
        no store or no owner nothing is remembered or filled in."""
        self._tasks = tasks
        self._jobs = jobs
        self._manifests = manifests
        self._owner = owner
        self._preferences = preferences
        self._watches = watches

    # ------------------------------------------------------------- reading
    def _manifest(self, name: Optional[str]) -> Optional[PluginManifest]:
        return next((m for m in self._manifests() if m.name == name), None) if name else None

    def require(self, task_id: str) -> Task:
        """The task, if it exists and belongs to this service's user."""
        task = self._tasks.get(task_id)
        if task is None or (self._owner is not None and task.owner != self._owner):
            raise TaskNotFound(task_id)
        return task

    def _new_task(self, task_id: str, **fields: Any) -> Task:
        return self._tasks.create(task_id, owner=self._owner, **fields)

    def stage(self, task: Task) -> Stage:
        job_id = current_job_id(task)
        job = self._jobs.get(job_id) if job_id else None
        return stage_of(task, job, self._manifest(task.plugin))

    def view(self, task: Task) -> dict[str, Any]:
        """Everything a client needs to show the conversation and its next step."""
        manifest = self._manifest(task.plugin)
        job_id = current_job_id(task)
        job = self._jobs.get(job_id) if job_id else None
        stage = stage_of(task, job, manifest)
        explore = self._jobs.get(task.explore_job_id) if task.explore_job_id else None
        spec = manifest.conversation if manifest else None
        options = spec.options(explore.result) if spec and explore and explore.state is JobState.COMPLETED else []

        question = None
        if stage is Stage.CLARIFYING:
            question = task.question
        elif stage is Stage.AWAITING_INPUT and job is not None:
            question = {"slot": job.waiting_step, "text": job.question or "", "choices": []}
        elif stage is Stage.AWAITING_APPROVAL and job is not None:
            question = {"slot": "approval", "text": job.question or "", "choices": []}

        return {
            "request_id": task.id,
            "stage": stage.value,
            "final": stage.is_final,
            "plugin": task.plugin,
            "workflow": job.workflow if job else (manifest.default_workflow if manifest else None),
            # The job machine's state of the current job (None before a job exists).
            "state": job.state.value if job else None,
            "job": None if job is None else {
                "id": job.id,
                "workflow": job.workflow,
                "state": job.state.value,
                "dry_run": job.dry_run,
                "approved": job.approved,
                "cancel_requested": job.cancel_requested,
                "current_step": job.current_step,
                "next_step": job.next_step,
                "waiting_step": job.waiting_step,
            },
            "explore_job_id": task.explore_job_id,
            "commit_job_id": task.commit_job_id,
            "reply": _reply(stage, task, job, options),
            "question": question,
            "options": options,
            "chosen": task.chosen,
            "draft": task.draft,
            "result": job.result if job else None,
            "errors": list(job.errors) if job else [],
            "actions": _actions(stage, job, task),
            "messages": task.messages,
            "watch": self._watch_view(task, manifest),
            "created_at": task.created_at.isoformat() if task.created_at else None,
            "updated_at": task.updated_at.isoformat() if task.updated_at else None,
        }

    # ------------------------------------------------------------ starting
    async def start(
        self,
        *,
        message: Optional[str] = None,
        plugin: Optional[str] = None,
        input: Optional[dict[str, Any]] = None,
        today: Optional[date] = None,
    ) -> tuple[Task, list[str]]:
        """A new conversation from a message (routed, then understood) or
        from a plugin and its input (straight to its default workflow)."""
        task_id = str(uuid4())
        day = today.isoformat() if today else None
        if input is not None:
            manifest = self._require_plugin(plugin)
            validated = self._validated(manifest, input)
            job_id = str(uuid4())
            task = self._new_task(task_id, plugin=manifest.name, today=day, explore_job_id=job_id)
            self._create_job(job_id, manifest, manifest.default_workflow, validated, dry_run=True)
            return task, [job_id]

        assert message is not None
        messages = [{"role": "user", "text": message}]
        if is_preference_message(message):
            remembered = await self._remember(task_id, message, plugin, today or date.today(), day)
            if remembered is not None:
                return remembered, []
        kind = "watch" if is_watch_message(message) and self._can_watch() else None
        if plugin is not None:
            manifest = self._require_plugin(plugin)
            reason = "plugin named by the client"
        else:
            manifests = list(self._manifests())
            decision = await PluginRouter(manifests).route(message)
            reason = decision.reason
            if decision.outcome == "unsupported":
                reply = decision.reply or "I can't do that yet."
                task = self._new_task(
                    task_id, today=day, outcome="unsupported", reply=reply,
                    messages=[*messages, {"role": "assistant", "text": reply}],
                )
                return task, []
            if decision.outcome == "ambiguous":
                question = {
                    "slot": PLUGIN_SLOT,
                    "text": decision.reply or "Which do you want?",
                    "choices": [{"label": name, "value": name} for name in decision.candidates],
                }
                task = self._new_task(
                    task_id, today=day, question=question, kind=kind,
                    messages=[*messages, {"role": "assistant", "text": question["text"]}],
                )
                return task, []
            manifest = self._require_plugin(decision.plugin)
        logger.info("Conversation %s goes to %s (%s)", task_id, manifest.name, reason)
        task = self._new_task(task_id, plugin=manifest.name, today=day, messages=messages, kind=kind)
        return await self._understand(task, manifest, message, draft=None, expecting=None)

    # ----------------------------------------------------------- answering
    async def answer(self, task_id: str, text: str) -> tuple[Task, list[str]]:
        task = self.require(task_id)
        stage = self.stage(task)
        if stage is Stage.AWAITING_INPUT:
            job_id = current_job_id(task)
            assert job_id is not None
            try:
                answer_job(self._jobs, job_id, text)
            except JobConflict as exc:
                raise TaskConflict(str(exc)) from exc
            task = self._save(task, messages=[*task.messages, {"role": "user", "text": text}])
            return task, [job_id]
        if stage is not Stage.CLARIFYING:
            raise TaskConflict(f"The task is {stage.value}; there is no question to answer.")

        question = task.question or {}
        heard = [*task.messages, {"role": "user", "text": text}]
        if question.get("slot") == PLUGIN_SLOT:
            picked = await self._pick_plugin(text, question)
            if picked is None:
                task = self._save(task, messages=[*heard, {"role": "assistant", "text": question["text"]}])
                return task, []
            manifest = self._require_plugin(picked)
            task = self._save(task, plugin=manifest.name, question=None, messages=heard)
            first = next(m["text"] for m in task.messages if m["role"] == "user")
            return await self._understand(task, manifest, first, draft=None, expecting=None)

        manifest = self._require_plugin(task.plugin)
        task = self._save(task, messages=heard)
        return await self._understand(task, manifest, text, draft=task.draft, expecting=question.get("slot"))

    # --------------------------------------------------------- preferences
    def profile(self, manifest: PluginManifest) -> dict[str, Any]:
        """The owner's saved preferences for ``manifest``'s plugin."""
        spec = manifest.conversation
        if self._preferences is None or self._owner is None or spec is None or spec.preferences is None:
            return {}
        return self._preferences.get(self._owner, manifest.name)

    async def _remember(
        self, task_id: str, message: str, plugin: Optional[str], today: date, day: Optional[str]
    ) -> Optional[Task]:
        """Change the saved preferences a "remember"/"forget" message names.
        None when no plugin takes preferences (the message is then handled
        as a request)."""
        candidates = [
            m for m in self._manifests()
            if m.conversation is not None and m.conversation.preferences is not None
            and (plugin is None or m.name == plugin)
        ]
        if not candidates:
            return None
        manifest = candidates[0]
        if len(candidates) > 1:
            decision = await PluginRouter(candidates).route(message)
            manifest = self._manifest(decision.plugin) if decision.outcome == "routed" else None
        if manifest is None:
            names = ", ".join(m.name for m in candidates)
            reply = f"Which service is that preference for: {names}? Say it again with its name."
        elif self._preferences is None or self._owner is None:
            reply = "I can only remember preferences for a signed-in user."
        else:
            reply = self._change_preferences(manifest, message, today)
        logger.info("Conversation %s changed preferences", task_id)
        return self._new_task(
            task_id, plugin=manifest.name if manifest else None, today=day, outcome="remembered", reply=reply,
            messages=[{"role": "user", "text": message}, {"role": "assistant", "text": reply}],
        )

    def _change_preferences(self, manifest: PluginManifest, message: str, today: date) -> str:
        assert manifest.conversation is not None and manifest.conversation.preferences is not None
        assert self._preferences is not None and self._owner is not None
        spec = manifest.conversation.preferences
        change = spec.read(message, today)
        saved = self._preferences.get(self._owner, manifest.name)
        if change.forget:
            gone = {k: saved[k] for k in change.forget if k in saved}
            if not gone:
                return "There was nothing saved to forget."
            self._preferences.put(self._owner, manifest.name, {k: v for k, v in saved.items() if k not in gone})
            return f"Forgotten: {spec.describe(gone)}."
        if not change.values:
            return (
                "I couldn't tell what to remember. Try for example \"remember my city is Chennai\", "
                "\"remember I like the back rows\" or \"remember my theatre is Galaxy Cinemas\", "
                "or set it under Preferences."
            )
        try:
            merged = spec.model.model_validate({**saved, **change.values}).model_dump(mode="json", exclude_none=True)
        except ValidationError as exc:
            reasons = "; ".join(str(e["msg"]).removeprefix("Value error, ") for e in exc.errors())
            return f"I can't save that: {reasons}."
        self._preferences.put(self._owner, manifest.name, merged)
        changed = {k: merged[k] for k in change.values if k in merged}
        return (
            f"Saved: {spec.describe(changed)}. I'll use this whenever a request leaves it out; "
            "anything you say in a request wins."
        )

    # -------------------------------------------------------------- watches
    def _can_watch(self) -> bool:
        return any(m.conversation is not None and m.conversation.watch is not None for m in self._manifests())

    def _watch_view(self, task: Task, manifest: Optional[PluginManifest]) -> Optional[dict[str, Any]]:
        if task.kind != "watch" or self._watches is None:
            return None
        watch = self._watches.for_task(task.id)
        if watch is None:
            return None
        spec = manifest.conversation.watch if manifest and manifest.conversation else None
        return {**watch.to_dict(), "description": spec.describe(watch.input) if spec else None}

    def _start_watch(
        self, task: Task, manifest: PluginManifest, validated: dict[str, Any], draft: dict[str, Any], today: date
    ) -> Task:
        from app.core.config import settings

        assert manifest.conversation is not None and manifest.conversation.watch is not None
        spec = manifest.conversation.watch
        if self._watches is None or self._owner is None:
            raise TaskRejected("Watching needs a signed-in user.")
        active = self._watches.list(self._owner, active=True)
        if len(active) >= settings.WATCH_MAX_PER_USER:
            raise TaskRejected(
                f"You are already watching {len(active)} requests, the most I keep at once. Stop one first."
            )
        until = spec.until(validated)
        if until < today:
            raise TaskRejected("That date has already passed.")
        now = datetime.now(timezone.utc)
        expires = min(
            datetime.combine(until + timedelta(days=1), time.min, tzinfo=timezone.utc),
            now + timedelta(days=settings.WATCH_MAX_DAYS),
        )
        self._watches.create(
            str(uuid4()), owner=self._owner, plugin=manifest.name, task_id=task.id, input=validated,
            interval_seconds=settings.WATCH_INTERVAL_SECONDS, next_check_at=now, expires_at=expires,
        )
        minutes = settings.WATCH_INTERVAL_SECONDS // 60
        reply = (
            f"I'll check every {minutes} minutes and tell you here as soon as tickets for "
            f"{spec.describe(validated)} are open; then I'll look up the shows for you to choose from. "
            "Nothing is booked without you."
        )
        logger.info("Conversation %s watches %s", task.id, manifest.name)
        return self._save(
            task, draft=draft, question=None, outcome="watching", reply=reply,
            messages=[*task.messages, {"role": "assistant", "text": reply}],
        )

    def _stop_watch(self, task: Task) -> None:
        if self._watches is None:
            return
        for _ in range(3):
            watch = self._watches.for_task(task.id)
            if watch is None or watch.status.is_final:
                return
            if watch.check_job_id:
                try:
                    cancel_job(self._jobs, watch.check_job_id)
                except (JobConflict, KeyError):
                    pass  # already finished
            try:
                self._watches.update(watch.id, watch.version, status=WatchStatus.CANCELLED, check_job_id=None)
                return
            except StaleWatch:
                continue  # the scheduler changed it: read again

    async def _pick_plugin(self, text: str, question: dict[str, Any]) -> Optional[str]:
        choices = [Choice.model_validate(c) for c in question.get("choices") or []]
        value, _ = pick_choice(text, choices)
        if value is not None:
            return value
        offered = {c.value for c in choices}
        decision = await PluginRouter([m for m in self._manifests() if m.name in offered]).route(text)
        return decision.plugin if decision.outcome == "routed" else None

    async def _understand(
        self,
        task: Task,
        manifest: PluginManifest,
        message: str,
        *,
        draft: Optional[dict[str, Any]],
        expecting: Optional[str],
    ) -> tuple[Task, list[str]]:
        spec = manifest.conversation
        if spec is None:
            reply = (
                f"The {manifest.name} plugin cannot take a request in words yet. "
                "Start it with its input instead."
            )
            task = self._save(task, outcome="unsupported", reply=reply,
                              messages=[*task.messages, {"role": "assistant", "text": reply}])
            return task, []
        today = date.fromisoformat(task.today) if task.today else date.today()
        try:
            if spec.preferences is not None:
                understood = await spec.understand(message, draft, expecting, today, self.profile(manifest))
            else:
                understood = await spec.understand(message, draft, expecting, today)
        except InputRejected as exc:
            raise TaskRejected(str(exc)) from exc
        if understood.profile_used and spec.preferences is not None:
            note = f"Using your saved preferences: {spec.preferences.describe(understood.profile_used)}."
            task = self._save(task, messages=[*task.messages, {"role": "assistant", "text": note}])
        if not understood.complete:
            question = understood.question or {"slot": None, "text": "Could you say more?", "choices": []}
            task = self._save(
                task, draft=understood.draft, question=question,
                messages=[*task.messages, {"role": "assistant", "text": question["text"]}],
            )
            return task, []
        validated = self._validated(manifest, understood.input or {})
        if task.kind == "watch" and spec.watch is not None:
            return self._start_watch(task, manifest, validated, understood.draft, today), []
        job_id = str(uuid4())
        task = self._save(task, draft=understood.draft, question=None, explore_job_id=job_id)
        self._create_job(job_id, manifest, manifest.default_workflow, validated, dry_run=True)
        return task, [job_id]

    # ------------------------------------------------------------ choosing
    def choose(self, task_id: str, option_id: str, choice: list[str], dry_run: bool) -> tuple[Task, list[str]]:
        task = self.require(task_id)
        stage = self.stage(task)
        if stage is not Stage.CHOOSING:
            raise TaskConflict(f"The task is {stage.value}; there is nothing to choose.")
        manifest = self._require_plugin(task.plugin)
        spec = manifest.conversation
        assert spec is not None and spec.commit_workflow and spec.build_commit_input
        explore = self._jobs.require(task.explore_job_id)
        try:
            commit_input = spec.build_commit_input(
                explore.input, spec.options(explore.result), option_id, list(choice), dry_run
            )
        except ChoiceRejected as exc:
            raise TaskRejected(str(exc)) from exc
        job_id = str(uuid4())
        # Claim the commit first: of two racing choices only one gets here.
        task = self._save(
            task, commit_job_id=job_id,
            chosen={"option_id": option_id, "choice": list(choice), "dry_run": dry_run},
        )
        self._create_job(job_id, manifest, spec.commit_workflow, commit_input, dry_run=dry_run)
        return task, [job_id]

    # ---------------------------------------------------- approve, cancel
    def approve(self, task_id: str) -> tuple[Task, list[str]]:
        task = self.require(task_id)
        stage = self.stage(task)
        if task.commit_job_id is None or stage not in (Stage.COMMITTING, Stage.AWAITING_APPROVAL):
            raise TaskConflict(f"The task is {stage.value}; there is nothing to approve.")
        try:
            _, start = approve_job(self._jobs, task.commit_job_id)
        except JobConflict as exc:
            raise TaskConflict(str(exc)) from exc
        return self._tasks.require(task_id), [task.commit_job_id] if start else []

    def cancel(self, task_id: str) -> Task:
        """Cancel now; a running job stops at its next step boundary."""
        task = self.require(task_id)
        stage = self.stage(task)
        if stage.is_final:
            raise TaskConflict(f"The task is already {stage.value}.")
        if stage is Stage.WATCHING:
            self._stop_watch(task)
            return self._save(task, outcome="cancelled", reply="Stopped watching.")
        job_id = current_job_id(task)
        job = self._jobs.get(job_id) if job_id else None
        if job is not None and not job.state.is_final:
            try:
                cancel_job(self._jobs, job.id)
            except JobConflict as exc:
                raise TaskConflict(str(exc)) from exc
            return self._tasks.require(task_id)
        return self._save(task, outcome="cancelled")

    # ------------------------------------------------------------- helpers
    def _require_plugin(self, name: Optional[str]) -> PluginManifest:
        manifest = self._manifest(name)
        if manifest is None:
            raise TaskNotFound(f"No plugin named '{name}' is installed.")
        return manifest

    @staticmethod
    def _validated(manifest: PluginManifest, data: dict[str, Any]) -> dict[str, Any]:
        try:
            return manifest.input_model.model_validate(data).model_dump(mode="json")
        except ValidationError as exc:
            raise TaskRejected(
                [{"loc": list(e["loc"]), "msg": e["msg"]} for e in exc.errors()]
            ) from exc

    def _create_job(
        self, job_id: str, manifest: PluginManifest, workflow: str, data: dict[str, Any], *, dry_run: bool
    ) -> None:
        if workflow == manifest.default_workflow:
            item = manifest.workflow(workflow)
            if item is None or not item.read_only:  # the loader checks this too
                raise TaskConflict("The plugin's default workflow is not read-only.")
            dry_run = True
        self._jobs.create(
            job_id, input=data, dry_run=dry_run, plugin=manifest.name, workflow=workflow, owner=self._owner
        )

    def _save(self, task: Task, **fields: Any) -> Task:
        try:
            return self._tasks.update(task.id, task.version, **fields)
        except StaleTask as exc:
            raise TaskConflict("The task changed while this request was handled; read it again.") from exc
