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
        
        print("Pressing /")
        await page.keyboard.press("/")
        await page.wait_for_timeout(2000)
        if await page.locator('input[placeholder*="Search for"]').is_visible():
            print("Modal opened with /!")
        else:
            print("Pressing Ctrl+K")
            await page.keyboard.press("Control+K")
            await page.wait_for_timeout(2000)
            if await page.locator('input[placeholder*="Search for"]').is_visible():
                print("Modal opened with Ctrl+K!")
            else:
                print("Keyboard shortcuts failed.")
        
        await browser.close()

if __name__ == "__main__":
    asyncio.run(main())
