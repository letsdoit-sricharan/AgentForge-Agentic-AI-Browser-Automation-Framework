"""
Execution Orchestrator

Public entry point for runtime execution.
Coordinates the entire execution lifecycle.

Responsibilities:
    - Accept OrchestratedRequest
    - Orchestrate plugin resolution
    - Orchestrate workflow resolution
    - Create WorkflowContext
    - Execute workflow through plugin
    - Return standardized OrchestratedResult
    - Handle execution failures consistently

Does NOT:
    - Know about specific plugins (BookMyShow, Amazon, etc.)
    - Know about specific workflows
    - Manage browser lifecycle directly
    - Import Playwright
    - Contain business logic
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import TYPE_CHECKING, Any

from app.plugin_framework.workflow.workflow_context import WorkflowContext
from app.plugins.interfaces.plugin_context import PluginContext
from app.runtime.orchestrator.exceptions import (
    OrchestrationPipelineError,
    PluginResolutionError,
    WorkflowContextCreationError,
    WorkflowResolutionError,
)
from app.runtime.orchestrator.execution_pipeline import (
    ExecutionPipeline,
    PipelineContext,
    PipelineStage,
)
from app.runtime.orchestrator.models import OrchestratedRequest, OrchestratedResult
from app.runtime.orchestrator.plugin_resolver import PluginResolver
from app.runtime.orchestrator.workflow_resolver import WorkflowResolver

if TYPE_CHECKING:
    from app.browser_engine.interfaces.page import Page
    from app.browser_engine.interfaces.session import Session
    from app.plugins.manager import PluginManager

logger = logging.getLogger(__name__)


class ExecutionOrchestrator:
    """
    Orchestrates execution from request to result.

    This is the primary entry point for executing plugins in AgentForge.
    It coordinates all the moving parts while remaining plugin-independent.
    """

    def __init__(
        self,
        plugin_manager: PluginManager,
    ) -> None:
        """
        Initialize the execution orchestrator.

        Args:
            plugin_manager: Plugin manager for plugin operations
        """
        self._plugin_manager = plugin_manager
        self._plugin_resolver = PluginResolver(plugin_manager.registry)
        self._workflow_resolver = WorkflowResolver()
        self._pipeline = ExecutionPipeline()
        self._logger = logger

        # Register pipeline stages
        self._setup_pipeline()

    def _setup_pipeline(self) -> None:
        """
        Configure the execution pipeline stages.
        """
        self._pipeline.register_stage(
            PipelineStage.PLUGIN_RESOLUTION,
            self._resolve_plugin_stage,
        )
        self._pipeline.register_stage(
            PipelineStage.WORKFLOW_RESOLUTION,
            self._resolve_workflow_stage,
        )

    async def execute(
        self,
        request: OrchestratedRequest,
        session: Session,
        page: Page,
        plugin_context: PluginContext,
    ) -> OrchestratedResult:
        """
        Execute an orchestrated request.

        Args:
            request: Execution request with plugin and workflow names
            session: Browser session for workflow
            page: Browser page for workflow
            plugin_context: Plugin context with framework services

        Returns:
            OrchestratedResult with execution outcome

        Raises:
            PluginResolutionError: If plugin cannot be resolved
            WorkflowResolutionError: If workflow cannot be resolved
            OrchestrationPipelineError: If execution fails
        """
        self._logger.info(
            f"Executing request {request.request_id}: "
            f"plugin={request.plugin_name}, task={request.workflow_name}"
        )

        started_at = datetime.utcnow()

        try:
            # Create pipeline context
            pipeline_context = PipelineContext(
                request=request,
            )

            # Execute pipeline stages
            pipeline_context = await self._pipeline.execute(pipeline_context)

            # Create workflow context
            workflow_context = self._create_workflow_context(
                request=request,
                plugin_context=plugin_context,
                session=session,
                page=page,
            )

            # Execute the workflow through the plugin with retries for RecoverableError
            from app.browser_engine.exceptions.browser_errors import RecoverableError
            from app.core.metrics import metrics

            max_retries = 3
            workflow_result = None

            for attempt in range(1, max_retries + 1):
                try:
                    workflow_result = await self._execute_workflow(
                        plugin=pipeline_context.plugin,
                        workflow=pipeline_context.workflow,
                        workflow_context=workflow_context,
                    )
                    break  # Success
                except RecoverableError as e:
                    self._logger.warning(f"Recoverable error on attempt {attempt}/{max_retries}: {e}")
                    metrics.increment("orchestrator.execute.retry")
                    if (
                        attempt == max_retries
                        or workflow_context.state.get("consequential_action_taken")
                        or workflow_context.state.get("payment_boundary_reached")
                    ):
                        raise e
                    import asyncio
                    await asyncio.sleep(2 ** attempt) # Exponential backoff

            # Determine success and errors from workflow_result consistently
            workflow_success, errors = self._interpret_workflow_result(workflow_result)

            # Build result
            completed_at = datetime.utcnow()
            execution_time = (completed_at - started_at).total_seconds()

            result = OrchestratedResult(
                request_id=request.request_id,
                plugin_name=request.plugin_name,
                workflow_name=request.workflow_name,
                success=workflow_success,
                output=self._extract_output(workflow_result),
                errors=errors,
                started_at=started_at,
                completed_at=completed_at,
                execution_time=execution_time,
                metadata={
                    "plugin_metadata": pipeline_context.plugin.metadata.__dict__,
                },
            )

            if workflow_success:
                self._logger.info(
                    f"Successfully executed request {request.request_id} "
                    f"in {execution_time:.2f}s"
                )
            else:
                self._logger.warning(
                    f"Workflow finished with failure for request {request.request_id} "
                    f"in {execution_time:.2f}s: {errors}"
                )

            return result

        except (
            PluginResolutionError,
            WorkflowResolutionError,
            OrchestrationPipelineError,
        ) as e:
            # Expected orchestration errors
            completed_at = datetime.utcnow()
            execution_time = (completed_at - started_at).total_seconds()
            from app.core.metrics import metrics
            metrics.increment("orchestrator.execute.error.expected")

            self._logger.error(
                f"Orchestration failed for request {request.request_id}: {e}"
            )

            return OrchestratedResult(
                request_id=request.request_id,
                plugin_name=request.plugin_name,
                workflow_name=request.workflow_name,
                success=False,
                errors=[str(e)],
                started_at=started_at,
                completed_at=completed_at,
                execution_time=execution_time,
            )

        except Exception as e:
            # Unexpected errors
            completed_at = datetime.utcnow()
            execution_time = (completed_at - started_at).total_seconds()

            from app.core.metrics import metrics
            metrics.increment("orchestrator.execute.error.unexpected")

            self._logger.error(
                f"Unexpected error executing request {request.request_id}: {e}",
                exc_info=True,
            )

            # Failure Diagnostics
            try:
                import time

                from app.browser_engine.models.screenshot_options import ScreenshotOptions
                from app.browser_engine.models.screenshot_type import ScreenshotType

                from app.core.artifacts import artifact_path

                diag_dir = artifact_path("diagnostics")
                diag_dir.mkdir(exist_ok=True)
                timestamp = int(time.time())

                shot_path = diag_dir / f"fail_{request.request_id}_{timestamp}.png"
                dom_path = diag_dir / f"fail_{request.request_id}_{timestamp}.html"

                await page.screenshot(ScreenshotOptions(path=shot_path, full_page=True, image_type=ScreenshotType.PNG, quality=None))

                dom = await page.evaluate("document.documentElement.outerHTML")
                with open(dom_path, "w", encoding="utf-8") as f:
                    f.write(str(dom))

                self._logger.info(f"Captured failure diagnostics to {diag_dir}")
            except Exception as diag_e:
                self._logger.error(f"Failed to capture diagnostics: {diag_e}")

            return OrchestratedResult(
                request_id=request.request_id,
                plugin_name=request.plugin_name,
                workflow_name=request.workflow_name,
                success=False,
                errors=[f"Unexpected error: {str(e)}"],
                started_at=started_at,
                completed_at=completed_at,
                execution_time=execution_time,
            )

    async def _resolve_plugin_stage(
        self,
        context: PipelineContext,
    ) -> PipelineContext:
        """
        Pipeline stage: Resolve the plugin.

        Args:
            context: Pipeline context

        Returns:
            Updated context with plugin

        Raises:
            PluginResolutionError: If plugin cannot be resolved
        """
        request = context.request

        resolution = self._plugin_resolver.resolve(request.plugin_name)

        if not resolution.found or resolution.plugin is None:
            raise PluginResolutionError(
                request.plugin_name,
                resolution.error or "Plugin not found",
            )

        context.plugin = resolution.plugin
        return context

    async def _resolve_workflow_stage(
        self,
        context: PipelineContext,
    ) -> PipelineContext:
        """
        Pipeline stage: Resolve the workflow.

        Args:
            context: Pipeline context

        Returns:
            Updated context with workflow

        Raises:
            WorkflowResolutionError: If workflow cannot be resolved
        """
        request = context.request
        plugin = context.plugin

        resolution = self._workflow_resolver.resolve(
            plugin,
            request.workflow_name,
        )

        if not resolution.found or resolution.workflow is None:
            raise WorkflowResolutionError(
                request.workflow_name,
                request.plugin_name,
                resolution.error or "Workflow not found",
            )

        context.workflow = resolution.workflow
        return context

    def _create_workflow_context(
        self,
        request: OrchestratedRequest,
        plugin_context: PluginContext,
        session: Session,
        page: Page,
    ) -> WorkflowContext:
        """
        Create a WorkflowContext for workflow execution.

        Args:
            request: Orchestrated request
            plugin_context: Plugin context
            session: Browser session
            page: Browser page

        Returns:
            WorkflowContext instance

        Raises:
            WorkflowContextCreationError: If context creation fails
        """
        try:
            workflow_context = WorkflowContext(
                plugin_context=plugin_context,
                page=page,
                session=session,
                input_data=request.input_data,
                state={},
            )

            return workflow_context

        except Exception as e:
            raise WorkflowContextCreationError(str(e)) from e

    async def _execute_workflow(
        self,
        plugin: Any,
        workflow: Any,
        workflow_context: WorkflowContext,
    ):
        """
        Execute the workflow.

        Args:
            plugin: Plugin instance
            workflow: Workflow instance
            workflow_context: Workflow context

        Returns:
            Workflow execution result
        """
        # Execute through workflow's execute method
        result = await workflow.execute(workflow_context)
        return result

    def _interpret_workflow_result(
        self,
        workflow_result: Any,
    ) -> tuple[bool, list[str]]:
        """Interpret success/failure and error messages from any workflow result."""
        if workflow_result is None:
            return False, ["Workflow returned no result."]

        errors: list[str] = []
        if hasattr(workflow_result, "success"):
            success = bool(workflow_result.success)
            if not success:
                msg = getattr(workflow_result, "message", None)
                err = getattr(workflow_result, "error", None)
                if msg:
                    errors.append(str(msg))
                if err and str(err) not in errors:
                    errors.append(str(err))
                if not errors:
                    errors.append("Workflow failed without an error message.")
            return success, errors

        if isinstance(workflow_result, dict):
            if "success" in workflow_result:
                success = bool(workflow_result["success"])
            elif "status" in workflow_result:
                status_val = str(workflow_result["status"]).strip().lower()
                success = status_val in {"success", "completed", "ok", "passed"}
            else:
                success = True

            if not success:
                raw_errors = workflow_result.get("errors")
                if isinstance(raw_errors, list):
                    errors.extend(str(item) for item in raw_errors if item)
                for key in ("message", "error"):
                    val = workflow_result.get(key)
                    if val and str(val) not in errors:
                        errors.append(str(val))
                if not errors:
                    errors.append("Workflow failed without an error message.")
            return success, errors

        return True, []

    def _extract_output(
        self,
        workflow_result,
    ) -> dict:
        """
        Extract output from workflow result.

        Args:
            workflow_result: Result from workflow execution

        Returns:
            Dictionary of output data
        """
        # Handle different result types
        if workflow_result is None:
            return {}

        if isinstance(workflow_result, dict):
            out = dict(workflow_result)
            if out.get("error") is not None:
                out["error"] = str(out["error"])
            return out

        # Check if it's a dataclass or object with attributes
        if hasattr(workflow_result, "__dict__"):
            out = dict(workflow_result.__dict__)
            if out.get("error") is not None:
                out["error"] = str(out["error"])
            return out

        # Wrap primitive types
        return {"result": workflow_result}

    def get_available_plugins(self) -> list[str]:
        """
        Get list of available plugin names.

        Returns:
            List of plugin names
        """
        return self._plugin_resolver.get_available_plugins()

    def get_plugin_capabilities(
        self,
        plugin_name: str,
    ) -> tuple[str, ...]:
        """
        Get capabilities of a plugin.

        Args:
            plugin_name: Name of the plugin

        Returns:
            Tuple of capability strings

        Raises:
            PluginResolutionError: If plugin not found
        """
        return self._plugin_resolver.get_plugin_capabilities(plugin_name)

    def find_plugins_by_capability(
        self,
        capability: str,
    ) -> list[str]:
        """
        Find plugins with a specific capability.

        Args:
            capability: Capability to search for

        Returns:
            List of plugin names
        """
        resolutions = self._plugin_resolver.resolve_by_capability(capability)
        return [r.plugin_name for r in resolutions]
