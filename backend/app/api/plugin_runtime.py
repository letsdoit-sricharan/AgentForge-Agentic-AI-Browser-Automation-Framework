"""
The shared plugin runtime and the one job executor for every plugin (M10).

``execute_job_in_browser(job, input_data)`` knows nothing about any plugin:
it asks the job's plugin manifest to build the workflow input from the stored
job input, opens a browser, and runs ``job.workflow`` through the
orchestrator. A new plugin needs no change here.
"""

from __future__ import annotations

import logging
from typing import Any

from app.browser_engine.implementations.playwright.playwright_adapter import PlaywrightAdapter
from app.browser_engine.implementations.playwright.playwright_browser import PlaywrightBrowser
from app.browser_engine.models.browser_options import BrowserOptions
from app.core.config import settings
from app.jobs.runner import ExecutionOutcome
from app.jobs.screenshots import ScreenshotRecorder
from app.jobs.store import Job
from app.plugins.interfaces.manifest import PluginManifest
from app.plugins.interfaces.plugin_context import PluginContext
from app.plugins.manager.plugin_manager import PluginManager
from app.plugins.registry.plugin_registry import PluginRegistry
from app.runtime.orchestrator.execution_orchestrator import ExecutionOrchestrator
from app.runtime.events.global_bus import global_bus
from app.runtime.orchestrator.models import OrchestratedRequest

logger = logging.getLogger(__name__)

plugin_registry = PluginRegistry()
plugin_manager = PluginManager(registry=plugin_registry)
plugin_manager.load_all_plugins()
orchestrator = ExecutionOrchestrator(plugin_manager)

_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
)


def manifests() -> list[PluginManifest]:
    """Manifests of every loaded plugin, by name."""
    found = [plugin_manager.get_plugin(name).manifest for name in plugin_manager.list_plugins()]
    return sorted((m for m in found if m is not None), key=lambda m: m.name)


def manifest_for(plugin_name: str) -> PluginManifest | None:
    return next((m for m in manifests() if m.name == plugin_name), None)


async def execute_job_in_browser(job: Job, input_data: dict[str, Any]) -> ExecutionOutcome:
    """
    Run (or resume) ``job.workflow`` of ``job.plugin`` in a fresh browser.

    ``input_data`` comes from the job runner (dry run, approvals, checkpoint,
    answers, cancel hook); the plugin's manifest adds what its workflow needs.
    When resuming, the browser first goes back to the page of the last
    checkpoint.
    """
    manifest = manifest_for(job.plugin)
    if manifest is None:
        return ExecutionOutcome(success=False, output={}, errors=[f"plugin '{job.plugin}' is not installed"])
    workflow_input = manifest.build_input(job.input)
    logger.info("Starting %s/%s job", job.plugin, job.workflow, extra={"request_id": job.id})

    browser = PlaywrightBrowser(PlaywrightAdapter())
    try:
        await browser.launch(BrowserOptions(headless=settings.HEADLESS, user_agent=_USER_AGENT))
        session = await browser.new_session()
        page = await session.new_page()
        if job.next_step and job.page_url:
            logger.info("Resuming job at step %d: restoring %s", job.next_step, job.page_url,
                        extra={"request_id": job.id})
            await page.goto(job.page_url)

        recorder = ScreenshotRecorder(page, job.id)
        global_bus.subscribe(recorder)
        try:
            result = await orchestrator.execute(
                request=OrchestratedRequest(
                    plugin_name=job.plugin,
                    workflow_name=job.workflow,
                    input_data={**input_data, **workflow_input},
                ),
                session=session,
                page=page,
                plugin_context=PluginContext(runtime=None, actions=None, memory=None, configuration=None, logger=None),
            )
        finally:
            global_bus.unsubscribe(recorder)
            await recorder.finish()
        return ExecutionOutcome(
            success=result.success,
            output=result.output or {},
            errors=list(result.errors or []),
        )
    finally:
        await browser.close()
