import asyncio
import sys
import os

backend_dir = r"E:\projrcts\AI_project\backend"
if backend_dir not in sys.path:
    sys.path.insert(0, backend_dir)

from app.browser_engine.managers.browser_manager import BrowserManager
from app.browser_engine.models.browser_options import BrowserOptions
from app.browser_engine.models.viewport import Viewport

async def main():
    print("BROWSER_STARTED")
    print(f"PYTHON_PID={os.getpid()}")
    
    browser_options = BrowserOptions(
        headless=False,
        viewport=Viewport(width=1920, height=1080),
        user_agent=(
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/120.0.0.0 Safari/537.36"
        ),
    )
    
    manager = BrowserManager(browser_options)
    await manager.start()
    
    session_mgr = await manager.create_session()
    page = await session_mgr.new_page()
    
    await page.goto("https://in.bookmyshow.com")
    print(f"PAGE_URL={page.url}")
    print("BROWSER_VISIBLE_TEST_PASSED")
    print("Browser is open. Waiting for 60 seconds...")
    
    # Keep open for 60 seconds without closing automatically
    await asyncio.sleep(60)
    
    print("Closing browser.")

if __name__ == "__main__":
    asyncio.run(main())
