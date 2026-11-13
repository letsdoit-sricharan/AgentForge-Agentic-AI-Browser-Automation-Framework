import asyncio
from playwright.async_api import async_playwright
import os

async def main():
    print("BROWSER_STARTED")
    print(f"PYTHON_PID={os.getpid()}")
    
    async with async_playwright() as p:
        # Minimal explicit launch
        browser = await p.chromium.launch(
            headless=False,
            args=["--window-size=1920,1080"]
        )
        context = await browser.new_context(viewport={"width": 1920, "height": 1080})
        page = await context.new_page()
        
        await page.goto("https://example.com")
        print(f"PAGE_URL={page.url}")
        
        print("Browser is open. Waiting for 60 seconds...")
        # Keep open for 60 seconds without closing automatically
        await asyncio.sleep(60)
        
        print("Closing browser.")

if __name__ == "__main__":
    asyncio.run(main())
