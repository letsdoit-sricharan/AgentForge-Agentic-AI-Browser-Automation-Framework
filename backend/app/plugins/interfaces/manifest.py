"""
A plugin's manifest: everything the core needs to know about a plugin
without importing anything plugin-specific.

The router reads ``description``, ``keywords`` and ``examples`` to pick a
plugin; the task API validates input against ``input_model`` and starts
``default_workflow``; ``build_input`` turns a job's stored input (validated
against ``input_model`` when the job was created) into the workflow's
``input_data``; ``irreversible_steps`` per workflow are declared
here and checked against the steps' own ``irreversible`` flags, so the
manifest cannot hide a consequential step.

Adding a plugin means adding a package under ``app/plugins/`` whose plugin
class returns a manifest. Nothing in the core changes.

A plugin that can hold a conversation (M12) also gives a
:class:`ConversationSpec`: how to read a message into its input (asking one
question at a time), where the options of a finished default-workflow job
are, and how one chosen option becomes the input of its commit workflow.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import date
from typing import Any, Literal, Optional

from pydantic import BaseModel


@dataclass(frozen=True)
class WorkflowManifest:
    name: str
    description: str
    irreversible_steps: tuple[str, ...] = ()

    @property
    def read_only(self) -> bool:
        return not self.irreversible_steps


@dataclass(frozen=True)
class Understood:
    """What a plugin read from one message of a conversation.

    ``complete`` with ``input`` (valid for the plugin's ``input_model``), or
    not complete with exactly one ``question``: ``{"slot", "text",
    "choices": [{"label", "value"}]}``. ``draft`` is the plugin's own record
    of what is known so far; the core stores it and hands it back unread.
    """

    complete: bool
    draft: dict[str, Any]
    question: Optional[dict[str, Any]] = None
    input: Optional[dict[str, Any]] = None
    source: str = "rules"
    #: Saved preferences this message's reading newly filled in (M18), by
    #: preference name. The conversation tells the user it used them.
    profile_used: dict[str, Any] = field(default_factory=dict)


class ChoiceRejected(ValueError):
    """The chosen option cannot start the commit workflow (the message says why)."""


class InputRejected(ValueError):
    """What the user said cannot make a valid input (the message says why)."""


#: (message, draft or None, the slot the last question asked for, today) -> Understood.
#: A plugin with ``preferences`` also gets the user's saved values as a fifth
#: argument (an empty dict when nothing is saved).
Understand = Callable[..., Awaitable[Understood]]
#: (explore input, options, option_id, seats, dry_run) -> the commit job's input
BuildCommitInput = Callable[[dict[str, Any], list[dict[str, Any]], str, list[str], bool], dict[str, Any]]


def _no_options(result: Optional[dict[str, Any]]) -> list[dict[str, Any]]:
    return []


@dataclass(frozen=True)
class Remembered:
    """What a "remember ..." message asks to change in the saved preferences."""

    values: dict[str, Any] = field(default_factory=dict)
    forget: tuple[str, ...] = ()


@dataclass(frozen=True)
class WatchCheck:
    """What one check job of a watch found (M19).

    ``open``: what the user waits for is there (the watch fires);
    ``not_yet``: the site answered, it is not there yet (check again later);
    ``error``: the check could not tell (counts towards giving up);
    ``stuck``: the check needs the user (an answer, an approval): stop now.
    """

    outcome: Literal["open", "not_yet", "error", "stuck"]
    reason: str = ""


@dataclass(frozen=True)
class WatchSpec:
    """How a plugin's requests can be watched: "tell me when tickets open" (M19).

    ``check_input``: the default workflow's input for one cheap, read-only
    check, from the watch's (validated) input. ``classify``: (job state, job
    result, job errors) -> WatchCheck. ``until``: the last day worth watching
    for (the watch expires after it). ``describe``: the input as a phrase
    for the user ("Starfall in Chennai on Fri 25 Dec").
    """

    check_input: Callable[[dict[str, Any]], dict[str, Any]]
    classify: Callable[[str, Optional[dict[str, Any]], list[str]], WatchCheck]
    until: Callable[[dict[str, Any]], date]
    describe: Callable[[dict[str, Any]], str]


@dataclass(frozen=True)
class PreferenceSpec:
    """The preferences a plugin can remember for a user (M18).

    ``model``: a pydantic model whose fields are the preferences, every one
    optional; it validates what is saved. ``read``: (message, today) -> what a
    "remember ..." or "forget ..." message changes. ``describe``: saved values
    -> a short phrase for the user ("city Chennai, seats at the back").
    """

    model: type[BaseModel]
    read: Callable[[str, date], Remembered]
    describe: Callable[[dict[str, Any]], str]


@dataclass(frozen=True)
class ConversationSpec:
    """How the conversation API drives a plugin (M12).

    ``understand`` turns messages into the default workflow's input.
    ``options`` lists what the finished default-workflow job found for the
    user to choose from. ``commit_workflow`` and ``build_commit_input`` go
    together: a plugin without them ends the conversation with the default
    workflow's result.
    """

    understand: Understand
    options: Callable[[Optional[dict[str, Any]]], list[dict[str, Any]]] = _no_options
    commit_workflow: Optional[str] = None
    build_commit_input: Optional[BuildCommitInput] = None
    preferences: Optional[PreferenceSpec] = None
    watch: Optional[WatchSpec] = None


@dataclass(frozen=True)
class PluginManifest:
    name: str
    description: str
    version: str
    input_model: type[BaseModel]
    workflows: tuple[WorkflowManifest, ...]
    default_workflow: str
    build_input: Callable[[dict[str, Any]], dict[str, Any]]
    keywords: tuple[str, ...] = ()
    examples: tuple[str, ...] = field(default_factory=tuple)
    conversation: Optional[ConversationSpec] = None

    def workflow(self, name: str) -> WorkflowManifest | None:
        return next((w for w in self.workflows if w.name == name), None)

    def input_schema(self) -> dict[str, Any]:
        return self.input_model.model_json_schema()

    def to_dict(self) -> dict[str, Any]:
        """The public description (no callables)."""
        return {
            "name": self.name,
            "description": self.description,
            "version": self.version,
            "default_workflow": self.default_workflow,
            "workflows": [
                {
                    "name": w.name,
                    "description": w.description,
                    "irreversible_steps": list(w.irreversible_steps),
                    "read_only": w.read_only,
                }
                for w in self.workflows
            ],
            "input_schema": self.input_schema(),
            "keywords": list(self.keywords),
            "examples": list(self.examples),
            "conversational": self.conversation is not None,
            "commit_workflow": self.conversation.commit_workflow if self.conversation else None,
            "watchable": bool(self.conversation and self.conversation.watch),
            "preferences": (
                self.conversation.preferences.model.model_json_schema()
                if self.conversation and self.conversation.preferences else None
            ),
        }


def manifest_problems(plugin: Any) -> list[str]:
    """Why ``plugin``'s manifest cannot be trusted; empty when it can."""
    manifest = getattr(plugin, "manifest", None)
    if not isinstance(manifest, PluginManifest):
        return ["plugin has no PluginManifest (property 'manifest')"]
    problems: list[str] = []
    metadata = getattr(plugin, "metadata", None)
    if metadata is not None and getattr(metadata, "name", manifest.name) != manifest.name:
        problems.append(f"manifest name '{manifest.name}' differs from metadata name '{metadata.name}'")
    if not manifest.description.strip():
        problems.append("manifest has no description")
    if not (isinstance(manifest.input_model, type) and issubclass(manifest.input_model, BaseModel)):
        problems.append("input_model is not a pydantic model")
    workflows = getattr(plugin, "workflows", None)
    if not isinstance(workflows, dict):
        return problems + ["plugin has no 'workflows' dict"]
    declared = {w.name for w in manifest.workflows}
    for name in sorted(set(workflows) - declared):
        problems.append(f"workflow '{name}' is not in the manifest")
    for item in manifest.workflows:
        workflow = workflows.get(item.name)
        if workflow is None:
            problems.append(f"manifest lists workflow '{item.name}' that the plugin does not have")
            continue
        flagged = {step.name for step in getattr(workflow, "steps", ()) if getattr(step, "irreversible", False)}
        hidden = flagged - set(item.irreversible_steps)
        if hidden:
            problems.append(f"workflow '{item.name}' has irreversible steps not declared: {sorted(hidden)}")
        unflagged = set(item.irreversible_steps) - flagged
        if unflagged:
            problems.append(
                f"workflow '{item.name}' declares irreversible steps whose steps are not flagged: {sorted(unflagged)}"
            )
    default = manifest.workflow(manifest.default_workflow)
    if default is None:
        problems.append(f"default workflow '{manifest.default_workflow}' is not in the manifest")
    elif not default.read_only:
        problems.append(f"default workflow '{default.name}' is not read-only")
    conversation = manifest.conversation
    if conversation is not None:
        if not callable(conversation.understand):
            problems.append("conversation.understand is not callable")
        commit = conversation.commit_workflow
        if (commit is None) != (conversation.build_commit_input is None):
            problems.append("conversation needs both commit_workflow and build_commit_input, or neither")
        if commit is not None:
            if manifest.workflow(commit) is None:
                problems.append(f"conversation commit workflow '{commit}' is not in the manifest")
            elif commit == manifest.default_workflow:
                problems.append("conversation commit workflow must differ from the default workflow")
        prefs = conversation.preferences
        if prefs is not None:
            if not (isinstance(prefs.model, type) and issubclass(prefs.model, BaseModel)):
                problems.append("conversation.preferences.model is not a pydantic model")
            elif any(f.is_required() for f in prefs.model.model_fields.values()):
                problems.append("every preference must be optional")
            if not callable(prefs.read) or not callable(prefs.describe):
                problems.append("conversation.preferences needs callable read and describe")
        watch = conversation.watch
        if watch is not None and not all(
            callable(f) for f in (watch.check_input, watch.classify, watch.until, watch.describe)
        ):
            problems.append("conversation.watch needs callable check_input, classify, until and describe")
    return problems
