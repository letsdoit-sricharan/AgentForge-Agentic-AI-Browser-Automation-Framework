import asyncio
import datetime
from app.browser_engine.factory.browser_factory import BrowserFactory
from app.browser_engine.models.browser_options import BrowserOptions
from app.browser_engine.managers.browser_manager import BrowserManager
from app.plugin_framework.workflow.workflow_context import WorkflowContext
from app.plugins.bookmyshow.models.booking_request import BookingRequest
from app.plugins.bookmyshow.workflows.booking_workflow import BookingWorkflow

async def main():
    options = BrowserOptions(headless=False)
    browser_manager = BrowserManager(options)
    await browser_manager.start()
    
    session = await browser_manager.create_session()
    page = await session.new_page()

    from app.plugins.interfaces import PluginContext
    plugin_context = PluginContext(None, None, None, None, None)
    context = WorkflowContext(
        plugin_context=plugin_context,
        session=session,
        page=page,
        input_data={
            "booking_request": BookingRequest(
                city="Mumbai",
                movie="The Odyssey",
                show_date=datetime.date(2025, 12, 25)
            ),
            "request_id": "test_m1"
        }
    )

    workflow = BookingWorkflow()
    result = await workflow.execute(context)
    print(f"Workflow result: {result.success}, {result.message}")
    
    await asyncio.sleep(2)
    
    await browser_manager.close_all_sessions()
    await browser_manager.stop()

if __name__ == "__main__":
    asyncio.run(main())
