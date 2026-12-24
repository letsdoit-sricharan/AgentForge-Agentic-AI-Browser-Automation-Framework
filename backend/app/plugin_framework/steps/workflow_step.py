"""
Purpose:
    Defines the abstract base class for workflow steps.

Responsibilities:
    - Define the contract for a single workflow step.
    - Execute one unit of work.
    - Return a StepResult.

Does NOT:
    - Execute complete workflows.
    - Import Playwright.
    - Manage retries.
    - Contain website-specific logic.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import TYPE_CHECKING

from app.plugin_framework.steps.recovery_goal import RecoveryGoal
from app.plugin_framework.steps.step_result import StepResult

if TYPE_CHECKING:
    from app.plugin_framework.workflow.workflow_context import WorkflowContext


class WorkflowStep(ABC):
    """
    Abstract base class for all workflow steps.

    Set ``irreversible = True`` on any step that spends money, submits
    personal data or otherwise cannot be undone. Such steps are refused by
    ``app.plugin_framework.safety`` unless the job is approved and not a
    dry run.
    """

    irreversible: bool = False

    #: What the step achieves, in plain words (shown to the recovery agent).
    goal: str = ""

    def recovery_goal(self, context: WorkflowContext) -> RecoveryGoal:
        """The goal and the values the recovery agent may type (M11)."""
        return RecoveryGoal(self.goal or f"Complete the step '{self.name}'.")

    async def goal_reached(self, context: WorkflowContext) -> bool | None:
        """Whether the page shows the step's effect; None if it cannot tell.

        Recovery accepts a repair without rerunning the step only when this
        returns True after the repair and was not True before it. A step
        that records data while it runs must leave this as None, so that a
        repair is always confirmed by rerunning the step.
        """
        return None

    @property
    @abstractmethod
    def name(self) -> str:
        """
        Return the unique step name.
        """

    @abstractmethod
    async def execute(
        self,
        context: WorkflowContext,
    ) -> StepResult:
        """
        Execute this workflow step.

        Args:
            context:
                Workflow execution context.

        Returns:
            StepResult
        """
