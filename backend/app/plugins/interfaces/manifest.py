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
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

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
    return problems
