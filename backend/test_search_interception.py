import asyncio
from playwright.async_api import async_playwright

async def main():
    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=False)
        context = await browser.new_context()
        page = await context.new_page()
        
        await page.goto('https://in.bookmyshow.com', timeout=60000)
        await page.locator('input[placeholder="Search for your city"]').wait_for(timeout=15000)
        await page.locator('input[placeholder="Search for your city"]').fill("Mumbai")
        await page.locator('li:has-text("Mumbai")').first.click(force=True)
        await page.wait_for_timeout(5000)
        
        try:
            search_btn = page.locator('div[aria-label*="Search for Movies"]').first
            print("Clicking without force=True...")
            await search_btn.click(timeout=5000)
            print("Click success!")
        except Exception as e:
            print(f"Click failed: {e}")
            
        await browser.close()

if __name__ == "__main__":
    asyncio.run(main())
